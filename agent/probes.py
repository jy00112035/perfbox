"""Independent sampling probes.

FPS comes from SurfaceFlinger --latency (Unity / Unreal games render into a
SurfaceView, so gfxinfo framestats is empty for them). CPU comes from
/proc/stat, memory from dumpsys meminfo, temperature from thermal_zone nodes.
Each probe has its own long-lived adb shell and its own cadence; the reporter
aligns whatever is currently known onto a 1 s grid.
"""

import heapq
import math
import random
import re
import sys
import threading
import time
from array import array
from collections import deque

from adb_shell import AdbShell, AdbShellError

METRIC_KEYS = [
    "fps", "jank", "frame_p95_ms", "frame_max_ms",
    "cpu_app", "cpu_total", "mem_pss_mb", "mem_avail_mb", "mem_total_mb", "temp_c",
    # dumpsys meminfo 分项（与 PSS 同一条命令，3 s 周期）
    "java_heap_mb", "native_heap_mb", "graphics_mb", "code_mb", "stack_mb",
    "private_other_mb", "system_mb", "swap_pss_mb", "views", "activities",
    "mem_free_mb", "mem_cached_mb", "swap_used_mb",
    # 整机视角，单独 10 s 探针
    "sys_total_ram_mb", "sys_free_ram_mb", "sys_used_ram_mb", "sys_lost_ram_mb",
    "zram_used_mb", "psi_some_avg10", "psi_full_avg10",
]

# Session-level frame-interval accumulation for 1% Low / P99. Long stalls must
# survive here even though the per-second window metrics discard >500 ms gaps.
ACC_MAX_MS = 60000.0


def frame_stats(intervals):
    """Tail stats from frame intervals (ms), PerfDog-style.

    p99_frame_ms: 99th percentile, nearest-rank.
    low1_fps: frame rate of the slowest 1% of frames taken together, i.e.
              k frames / their summed duration (harmonic mean of those frame
              rates), not the reciprocal of the average frame time.
    """
    n = len(intervals)
    if n <= 0:
        return None, None, 0, 0
    slow_k = max(1, int(math.ceil(n * 0.01)))
    p99_rank = max(1, int(math.ceil(n * 0.99)))
    from_top = n - p99_rank + 1
    take = max(slow_k, from_top)
    # nlargest keeps this O(n log k) instead of a full sort of a long session.
    top = heapq.nlargest(min(n, take), intervals)
    slow = top[:slow_k]
    total_ms = sum(slow)
    low1 = round(1000.0 * len(slow) / total_ms, 1) if total_ms > 0 else None
    p99 = round(top[from_top - 1], 1)
    return p99, low1, n, slow_k


def _mb(kb):
    """kB -> MB，缺值保持 None（页面显示 N/A，不做估算）。"""
    return None if kb is None else round(kb / 1024.0, 1)


class Snapshot:
    def __init__(self):
        self.lock = threading.Lock()
        self.data = {k: None for k in METRIC_KEYS}

    def set(self, key, value):
        with self.lock:
            self.data[key] = value

    def get(self):
        with self.lock:
            return dict(self.data)


class Probe(threading.Thread):
    name = "probe"
    interval = 1.0
    keys = ()

    def __init__(self, cfg, snap, adb, serial):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.snap = snap
        self.adb = adb
        self.serial = serial
        self.pkg = cfg.get("package", "")
        self.stop_event = threading.Event()
        self.shell = None
        self.last_error = ""
        self.failures = 0

    def set_pkg(self, pkg):
        self.pkg = pkg

    def ensure_shell(self):
        if self.shell and self.shell.ok:
            return self.shell
        if self.shell:
            self.shell.close()
        self.shell = AdbShell(self.adb, self.serial, self.name)
        return self.shell

    def clear_values(self):
        for key in self.keys:
            self.snap.set(key, None)

    def run(self):
        while not self.stop_event.is_set():
            t0 = time.monotonic()
            try:
                self.tick(self.ensure_shell(), self.pkg)
                self.failures = 0
                self.last_error = ""
            except (AdbShellError, OSError, ValueError) as exc:
                self.failures += 1
                self.last_error = str(exc)
                self.clear_values()
                if self.shell:
                    self.shell.close()
                self.shell = None
            self.stop_event.wait(max(0.2, self.interval - (time.monotonic() - t0)))

    def tick(self, shell, pkg):
        raise NotImplementedError

    def stop(self):
        self.stop_event.set()
        if self.shell:
            self.shell.close()


class FrameProbe(Probe):
    """Frame timing with two channels.

    Primary: SurfaceFlinger --latency (the only reliable source for
    SurfaceView-based games). Fallback: gfxinfo <pkg> framestats, which covers
    ordinary View-based apps. Both are ring buffers, so we de-duplicate by the
    largest timestamp / frame id seen so far and only count genuinely new
    frames.

    The Jank threshold adapts to the measured median frame interval:
    --latency may report a 60 Hz vsync period while a 120 Hz / VRR panel
    actually renders at 8.3 ms, which would otherwise make Jank too lax.
    """

    name = "frame"
    interval = 0.5
    keys = ("fps", "jank", "frame_p95_ms", "frame_max_ms")

    def __init__(self, cfg, snap, adb, serial):
        super().__init__(cfg, snap, adb, serial)
        self.user_layer = str(cfg.get("layer", "") or "").strip()
        self.layer = self.user_layer
        self.layer_pkg = None
        self.no_layer = False
        self.baseline = True
        self.last_ts_ns = 0
        self.last_frame_ts = 0
        self.refresh_ns = int(cfg.get("refresh_ns") or 16666666)
        self.user_refresh = bool(cfg.get("refresh_ns"))
        self.gfx_last_id = 0
        self.gfx_last_vsync = 0
        self.gfx_baseline = True
        self.last_gfx_wall = 0.0
        self.no_frame_ticks = 0
        self.buckets = deque()
        self.frame_window = deque()   # (local monotonic, device frame ts in ns)
        self.source = "surfaceflinger"
        # Per-session, per-package frame intervals for 1% Low / P99. Kept out
        # of the 1.25 s window so long hangs are not clipped.
        self.acc_lock = threading.Lock()
        self.acc_active = False
        self.acc = {}                 # pkg -> array('f') of intervals (ms)
        self.acc_sf_prev = None
        self.acc_prev_pkg = ""

    # Container/helper layers are listed by SurfaceFlinger but have no frame
    # history (--latency returns all-zero rows for them).
    _NON_RENDER = (
        "Bounds for", "Background for", "ActivityRecord", "InputSink",
        "Task=", "Surface(name=", "Wallpaper", "animation-leash",
        "animationLayer", "splitScreen", "homeAnimationLayer",
    )

    def _resolve_layer(self, shell, pkg):
        """Pick the real render layer for the foreground package.

        Android 11 boxes list literally "SurfaceView - <pkg>/<activity>#0";
        that is the layer with real frame timestamps. Android 16+ instead
        prints RequestedLayerState{...} records, which are not valid --latency
        arguments at all. When neither is available we return "" and the probe
        deliberately degrades to gfxinfo instead of using the argument-less
        --latency (which on some ROMs is just the display vsync grid, i.e. a
        fake constant 60 fps).
        """
        if self.user_layer:
            return self.user_layer
        try:
            out = shell.run("dumpsys SurfaceFlinger --list", timeout=6)
        except AdbShellError:
            return ""
        names = [s for s in (l.strip() for l in out)
                 if s and "{" not in s and "}" not in s
                 and not any(b in s for b in self._NON_RENDER)]
        surface = [n for n in names if "SurfaceView" in n]
        if pkg:
            for name in reversed(surface):
                if pkg in name:
                    return name
            for name in reversed(names):
                if pkg in name:
                    return name
        if surface:
            return surface[-1]
        return ""

    def _latency_cmd(self, action):
        if not self.layer:
            return "dumpsys SurfaceFlinger --%s" % action
        # Real layer names contain spaces and a trailing '#0', so they must be
        # quoted or the shell would split them into several arguments.
        layer = self.layer.replace("'", "'\\''")
        return "dumpsys SurfaceFlinger --%s '%s'" % (action, layer)

    def _parse_latency(self, out):
        frames, refresh = [], None
        for idx, line in enumerate(out):
            parts = line.split()
            if not parts:
                continue
            if idx == 0 and len(parts) == 1 and parts[0].isdigit():
                value = int(parts[0])
                if 1000000 < value < 500000000:
                    refresh = value
                continue
            if len(parts) < 2:
                continue
            try:
                ts = int(parts[1])
            except ValueError:
                continue
            if ts <= 0 or ts >= (1 << 62):
                continue
            if ts > self.last_ts_ns:
                frames.append(ts)
        frames.sort()
        return frames, refresh

    def _read_gfxinfo(self, shell, pkg):
        """Return (new_frame_count, intervals_ms) from framestats CSV rows."""
        try:
            out = shell.run("dumpsys gfxinfo %s framestats" % pkg, timeout=10)
        except AdbShellError:
            return 0, []
        inside = False
        rows = []
        for line in out:
            s = line.strip()
            if s.startswith("---PROFILEDATA---"):
                inside = not inside
                continue
            if not inside or not s or s.startswith("Flags,"):
                continue
            cols = s.split(",")
            if len(cols) < 12:
                continue
            try:
                vid, vsync = int(cols[1]), int(cols[2])
            except ValueError:
                continue
            if vid > 0 and vsync > 0:
                rows.append((vid, vsync))
        rows.sort()
        new = [(vid, vsync) for vid, vsync in rows if vid > self.gfx_last_id]
        if new:
            self.gfx_last_id = new[-1][0]
        if self.gfx_baseline:
            if new:
                self.gfx_last_vsync = new[-1][1]
            self.gfx_baseline = False
            return 0, []
        intervals = []
        prev = self.gfx_last_vsync
        for _, vsync in new:
            if prev and 0 < vsync - prev < ACC_MAX_MS * 1e6:
                intervals.append((vsync - prev) / 1e6)
            prev = vsync
        if new:
            self.gfx_last_vsync = new[-1][1]
        return len(new), intervals

    def tick(self, shell, pkg):
        # The render layer is per-package. auto_package can switch games at any
        # time, so re-resolve (and re-baseline) whenever the foreground app
        # changes; otherwise FPS would keep reading the previous game's layer.
        if self.layer_pkg is None or (pkg != self.layer_pkg and not self.user_layer):
            self.layer_pkg = pkg
            self.layer = self._resolve_layer(shell, pkg)
            self.no_layer = not self.layer
            self.baseline = True
            self.last_ts_ns = 0
            self.last_frame_ts = 0
            self.gfx_last_id = 0
            self.gfx_last_vsync = 0
            self.gfx_baseline = True
            self.last_gfx_wall = 0.0
            self.no_frame_ticks = 0
            self.buckets.clear()
            self.frame_window.clear()
            # A new layer/package has a different timestamp domain; never let
            # the session accumulator bridge the gap with a bogus interval.
            with self.acc_lock:
                self.acc_sf_prev = None
                self.acc_prev_pkg = ""
            self.clear_values()
            if self.layer:
                try:
                    shell.run(self._latency_cmd("latency-clear"), timeout=6)
                except AdbShellError:
                    pass
            sys.stdout.write("[frame] pkg=%s layer=%s\n" %
                              (pkg or "-", self.layer or "NONE -> gfxinfo fallback"))
            return

        now = time.monotonic()

        if self.no_layer:
            # Never use the argument-less --latency as a fallback: on several
            # ROMs it returns the display vsync grid (constant 60 fps) instead
            # of real application frames. An honest N/A beats a fake curve.
            count, intervals = 0, []
            if now - self.last_gfx_wall >= 0.9:
                self.last_gfx_wall = now
                count, intervals = self._read_gfxinfo(shell, pkg)
                if count:
                    self.source = "gfxinfo"
            self._emit_gfx(count, intervals, now)
            return

        out = shell.run(self._latency_cmd("latency"), timeout=6)
        frames, refresh = self._parse_latency(out)
        if refresh and not self.user_refresh:
            self.refresh_ns = refresh
        if self.baseline:
            if frames:
                self.last_ts_ns = frames[-1]
                self.last_frame_ts = frames[-1]
            self.baseline = False
            self.clear_values()
            return
        new_frames = [ts for ts in frames if ts > self.last_ts_ns]
        if new_frames:
            self.last_ts_ns = new_frames[-1]
            self.last_frame_ts = new_frames[-1]
            self.no_frame_ticks = 0
            self.source = "surfaceflinger"
        else:
            self.no_frame_ticks += 1
            if self.no_frame_ticks >= 2 and now - self.last_gfx_wall >= 0.9:
                self.last_gfx_wall = now
                count, intervals = self._read_gfxinfo(shell, pkg)
                if count:
                    self.source = "gfxinfo"
                self._emit_gfx(count, intervals, now)
                return
        self._emit_sf(new_frames, now)

    def _emit_sf(self, frames, now):
        """FPS is derived from the device's own frame timestamps, not from how
        often we happened to poll adb. The earlier bucket-count / elapsed-time
        formula under-counted the denominator by one sampling period and
        reported ~79 fps for a game actually running at ~55 fps.
        """
        self._acc_frames(frames)
        w = self.frame_window
        for ts in frames:
            w.append((now, ts))
        cutoff = now - 1.25
        while w and w[0][0] < cutoff:
            w.popleft()
        items = list(w)
        if len(items) >= 2:
            span = (items[-1][1] - items[0][1]) / 1e9
            intervals = [(b[1] - a[1]) / 1e6 for a, b in zip(items, items[1:])]
            intervals = [x for x in intervals if 0 < x < 500]
            fps = (len(items) - 1) / span if span > 0 else None
        else:
            span, intervals, fps = 0.0, [], None
        self._write(intervals, span, fps)

    def _emit_gfx(self, count, intervals, now):
        self._acc_gfx(intervals)
        self.buckets.append((now, count, intervals))
        cutoff = now - 1.25
        while self.buckets and self.buckets[0][0] < cutoff:
            self.buckets.popleft()
        span = (max(0.5, now - self.buckets[0][0] + self.interval)
                if self.buckets else 1.0)
        total = sum(b[1] for b in self.buckets)
        all_iv = [x for b in self.buckets for x in b[2]]
        self._write(all_iv, span, total / span)

    def _write(self, intervals, span, fps):
        if self.user_refresh:
            jank_limit_ms = max(8.0, 2 * self.refresh_ns / 1e6)
        elif len(intervals) >= 5:
            ordered = sorted(intervals)
            median = ordered[len(ordered) // 2]
            jank_limit_ms = max(8.0, min(66.0, 2 * median))
        else:
            jank_limit_ms = max(8.0, 2 * self.refresh_ns / 1e6)
        jank = (sum(1 for x in intervals if x > jank_limit_ms) / span
                if span > 0 else 0.0)
        if intervals:
            ordered = sorted(intervals)
            p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
            fmax = max(intervals)
        else:
            p95 = fmax = None
        # No frames with a working channel is a real zero; with no channel at
        # all, report N/A rather than a misleading flat line.
        self.snap.set("fps", round(fps, 1) if fps is not None
                      else (None if self.no_layer else 0.0))
        self.snap.set("jank", round(jank, 1))
        self.snap.set("frame_p95_ms", round(p95, 1) if p95 else None)
        self.snap.set("frame_max_ms", round(fmax, 1) if fmax else None)

    # ---- per-session tail stats (1% Low / P99) -----------------------------
    def begin_session(self, session_id=""):
        """Reset the per-package frame-interval histograms for a new session."""
        with self.acc_lock:
            self.acc_active = True
            self.acc = {}
            self.acc_sf_prev = None
            self.acc_prev_pkg = ""

    def end_session(self):
        """Flush session tail stats, split per package seen during the run."""
        with self.acc_lock:
            self.acc_active = False
            buckets = [(pkg, buf) for pkg, buf in self.acc.items() if len(buf)]
            self.acc = {}
            self.acc_sf_prev = None
            self.acc_prev_pkg = ""
        items = []
        for pkg, buf in buckets:
            p99, low1, n, slow = frame_stats(buf)
            if n:
                items.append({"pkg": pkg, "p99_frame_ms": p99,
                              "low1_fps": low1, "frame_count": n,
                              "slow_frame_count": slow})
        items.sort(key=lambda it: it["frame_count"], reverse=True)
        return items

    def _acc_buf(self, pkg):
        # caller holds acc_lock
        buf = self.acc.get(pkg)
        if buf is None:
            buf = array("f")
            self.acc[pkg] = buf
        return buf

    def _acc_frames(self, frames):
        if not frames or not self.acc_active:
            return
        with self.acc_lock:
            if not self.acc_active:
                return
            pkg = self.pkg
            if not pkg:
                return
            if pkg != self.acc_prev_pkg:
                # Package switch: the previous package's last timestamp is not
                # a valid predecessor for this one, so drop that pair instead
                # of charging the gap to the new app.
                self.acc_prev_pkg = pkg
                self.acc_sf_prev = None
            buf = self._acc_buf(pkg)
            prev = self.acc_sf_prev
            for ts in frames:
                if prev is not None:
                    ms = (ts - prev) / 1e6
                    if 0 < ms < ACC_MAX_MS:
                        buf.append(ms)
                prev = ts
            self.acc_sf_prev = prev

    def _acc_gfx(self, intervals):
        if not intervals or not self.acc_active:
            return
        with self.acc_lock:
            if not self.acc_active:
                return
            pkg = self.pkg
            if not pkg:
                return
            buf = self._acc_buf(pkg)
            for ms in intervals:
                if 0 < ms < ACC_MAX_MS:
                    buf.append(ms)
            # gfxinfo and SurfaceFlinger use different clocks; the next SF
            # batch must not be paired with an old gfxinfo timestamp.
            self.acc_sf_prev = None


class CpuProbe(Probe):
    name = "cpu"
    interval = 1.0
    keys = ("cpu_app", "cpu_total")

    def __init__(self, cfg, snap, adb, serial):
        super().__init__(cfg, snap, adb, serial)
        self.prev = None

    def tick(self, shell, pkg):
        cmd = ("echo __PB_TOTAL__; cat /proc/stat; echo __PB_PROC__; "
               "for p in $(pidof %s); do cat /proc/$p/stat; done" % pkg)
        out = shell.run(cmd, timeout=6)
        parts = {"TOTAL": [], "PROC": []}
        cur = None
        for line in out:
            s = line.strip()
            if s == "__PB_TOTAL__":
                cur = "TOTAL"
                continue
            if s == "__PB_PROC__":
                cur = "PROC"
                continue
            if cur:
                parts[cur].append(line)

        total_line = next((l for l in parts["TOTAL"] if l.startswith("cpu ")), None)
        if not total_line:
            raise ValueError("no /proc/stat cpu line")
        values = [int(x) for x in total_line.split()[1:] if x.isdigit()]
        if len(values) < 5:
            raise ValueError("short /proc/stat cpu line")
        total = sum(values)
        busy = total - values[3] - values[4]
        ncpu = max(1, sum(1 for l in parts["TOTAL"] if re.match(r"cpu\d+\s", l)))

        ticks = []
        for line in parts["PROC"]:
            if ")" not in line:
                continue
            tail = line[line.rfind(")") + 1:].split()
            if len(tail) < 13:
                continue
            try:
                ticks.append(int(tail[11]) + int(tail[12]))
            except ValueError:
                continue
        found = bool(ticks)
        proc = sum(ticks) if found else None

        if self.prev is None:
            self.prev = (total, busy, proc, ncpu)
            self.clear_values()
            return
        dt = total - self.prev[0]
        if dt <= 0:
            return
        db = busy - self.prev[1]
        dp = (proc - self.prev[2]) if (found and self.prev[2] is not None) else None
        cpu_total = max(0.0, min(100.0, 100.0 * db / dt))
        cpu_app = None
        if dp is not None and 0 <= dp < 100000:
            cpu_app = round(100.0 * dp * ncpu / dt, 1)
            if cpu_app > 1000:
                cpu_app = None
        self.prev = (total, busy, proc, ncpu)
        self.snap.set("cpu_total", round(cpu_total, 1))
        self.snap.set("cpu_app", cpu_app)


class MemProbe(Probe):
    name = "mem"
    interval = 3.0
    keys = ("mem_pss_mb", "mem_avail_mb", "mem_total_mb",
            "java_heap_mb", "native_heap_mb", "graphics_mb", "code_mb",
            "stack_mb", "private_other_mb", "system_mb", "swap_pss_mb",
            "views", "activities", "mem_free_mb", "mem_cached_mb", "swap_used_mb")

    # App Summary / Objects 分项。明细表里的同名行不带冒号，所以这些正则都以
    # ":" 收尾，避免把 MEMINFO in pid 的明细误当成分项。
    SUMMARY = (
        ("java_heap_mb", re.compile(r"^\s*(?:Java|Dalvik) Heap:\s+(\d+)")),
        ("native_heap_mb", re.compile(r"^\s*Native Heap:\s+(\d+)")),
        ("graphics_mb", re.compile(r"^\s*(?:Graphics|Gfx dev):\s+(\d+)")),
        ("code_mb", re.compile(r"^\s*Code:\s+(\d+)")),
        ("stack_mb", re.compile(r"^\s*Stack:\s+(\d+)")),
        ("private_other_mb", re.compile(r"^\s*Private Other:\s+(\d+)")),
        ("system_mb", re.compile(r"^\s*System:\s+(\d+)")),
        ("swap_pss_mb", re.compile(r"TOTAL SWAP PSS:\s+(\d+)")),
        ("views", re.compile(r"^\s*Views:\s+(\d+)")),
        ("activities", re.compile(r"(?:^|\s)Activities:\s+(\d+)")),
    )
    MB_KEYS = ("java_heap_mb", "native_heap_mb", "graphics_mb", "code_mb",
               "stack_mb", "private_other_mb", "system_mb", "swap_pss_mb")

    def tick(self, shell, pkg):
        out = shell.run(
            "dumpsys meminfo %s; echo __PB_SPLIT__; cat /proc/meminfo" % pkg,
            timeout=12,
        )
        try:
            cut = next(i for i, l in enumerate(out) if l.strip() == "__PB_SPLIT__")
        except StopIteration:
            raise ValueError("meminfo output missing split marker")
        head, tail = out[:cut], out[cut + 1:]

        found = {}
        for line in head:
            for key, pat in self.SUMMARY:
                if key not in found:
                    m = pat.search(line)
                    if m:
                        found[key] = int(m.group(1))

        pss_kb = None
        for line in head:
            m = re.match(r"^\s*TOTAL:?\s+(\d+)", line)
            if m:
                pss_kb = int(m.group(1))
                break
        if pss_kb is None:
            for line in head:
                m = re.search(r"TOTAL PSS:\s+(\d+)", line)
                if m:
                    pss_kb = int(m.group(1))
                    break

        mem = {}
        for line in tail:
            for name in ("MemAvailable", "MemTotal", "MemFree", "Cached",
                         "SwapTotal", "SwapFree"):
                if name in mem:
                    continue
                m = re.match(r"^%s:\s+(\d+)\s+kB" % name, line)
                if m:
                    mem[name] = int(m.group(1))

        swap_used = None
        if "SwapTotal" in mem and "SwapFree" in mem:
            swap_used = max(0, mem["SwapTotal"] - mem["SwapFree"])

        self.snap.set("mem_pss_mb", _mb(pss_kb))
        self.snap.set("mem_avail_mb", _mb(mem.get("MemAvailable")))
        self.snap.set("mem_total_mb", _mb(mem.get("MemTotal")))
        self.snap.set("mem_free_mb", _mb(mem.get("MemFree")))
        self.snap.set("mem_cached_mb", _mb(mem.get("Cached")))
        self.snap.set("swap_used_mb", _mb(swap_used))
        for key in self.MB_KEYS:
            self.snap.set(key, _mb(found.get(key)))
        self.snap.set("views", found.get("views"))
        self.snap.set("activities", found.get("activities"))


class SystemMemProbe(Probe):
    """整机内存水位，单独慢跑（10 s）。

    `dumpsys meminfo`（不带包名）在 TV 盒子上要 1~2 s，放进 3 s 的 MemProbe
    会拖慢应用 PSS，所以单独一条低频探针；PSI 与它在同一个 adb shell 往返里
    取回，老系统没有 /proc/pressure/memory 时留空。
    """

    name = "sysmem"
    interval = 10.0
    keys = ("sys_total_ram_mb", "sys_free_ram_mb", "sys_used_ram_mb",
            "sys_lost_ram_mb", "zram_used_mb",
            "psi_some_avg10", "psi_full_avg10")
    ROWS = (
        ("sys_total_ram_mb", r"^\s*Total RAM:\s+([\d,]+)K"),
        ("sys_free_ram_mb", r"^\s*Free RAM:\s+([\d,]+)K"),
        ("sys_used_ram_mb", r"^\s*Used RAM:\s+([\d,]+)K"),
        ("sys_lost_ram_mb", r"^\s*Lost RAM:\s+([\d,]+)K"),
        ("zram_used_mb", r"^\s*ZRAM:\s+([\d,]+)K physical used"),
    )

    def tick(self, shell, pkg):
        out = shell.run(
            "dumpsys meminfo; echo __PB_SPLIT__; "
            "cat /proc/pressure/memory 2>/dev/null",
            timeout=20,
        )
        try:
            cut = next(i for i, l in enumerate(out) if l.strip() == "__PB_SPLIT__")
        except StopIteration:
            raise ValueError("meminfo output missing split marker")

        vals = {key: None for key, _ in self.ROWS}
        for line in out[:cut]:
            for key, pat in self.ROWS:
                if vals[key] is not None:
                    continue
                m = re.match(pat, line)
                if m:
                    vals[key] = round(int(m.group(1).replace(",", "")) / 1024.0, 1)

        psi = {"some": None, "full": None}
        for line in out[cut + 1:]:
            m = re.match(r"^(some|full)\s+avg10=([\d.]+)", line.strip())
            if m:
                psi[m.group(1)] = round(float(m.group(2)), 2)

        for key, value in vals.items():
            self.snap.set(key, value)
        self.snap.set("psi_some_avg10", psi["some"])
        self.snap.set("psi_full_avg10", psi["full"])


class ThermalProbe(Probe):
    """Temperature in Celsius, vendor-neutral.

    Source priority (measured on a ColorOS 17 phone and a Youdoo Android 11
    TV box):

    1. dumpsys thermalservice -> "Current temperatures from HAL". Values are
       already Celsius, typed, and named. Prefer battery/skin sensors, else
       the SoC sensor. Phone: battery 39.3 C, box: soc_thermal 54.5 C.
    2. thermal_zone*/temp -- only as a fallback, with mixed units normalised.
       Taking their max produced a bogus 103 C on the phone, so never do that.
    3. dumpsys battery -- meaningless on battery-less TV boxes (it reports a
       fake 4.0 C), kept only as a last resort.

    If nothing sane is available the metric is N/A, never an estimate.
    """

    name = "thermal"
    interval = 2.0
    keys = ("temp_c",)

    _TEMP_RE = re.compile(
        r"Temperature\{mValue=([-\d.]+),\s*mType=(\d+),\s*mName=([^,}]+)")

    def _from_thermalservice(self, shell):
        try:
            out = shell.run("dumpsys thermalservice", timeout=8)
        except AdbShellError:
            return None
        section = ""
        candidates = []
        for line in out:
            s = line.strip()
            if "Current temperatures from HAL" in s:
                section = "hal"
            elif "Cached temperatures" in s:
                section = "cached"
            elif (s.startswith("Current cooling devices")
                  or s.startswith("Thermal Status")
                  or s.startswith("HAL ")):
                section = ""
            if not section:
                continue
            m = self._TEMP_RE.search(s)
            if not m:
                continue
            try:
                value = float(m.group(1))
                mtype = int(m.group(2))
            except ValueError:
                continue
            if not (0 < value <= 120):
                continue
            name = m.group(3).lower()
            # mType 2 = battery, 0 = CPU/SoC, 1 = GPU; skin sensors matter
            # more than CPU junction temps for a "device temperature" chart.
            rank = (3 if section == "hal" else 0)
            if mtype == 2 or "battery" in name or "skin" in name:
                rank += 3
            elif mtype == 0 or "soc" in name:
                rank += 2
            elif mtype == 1:
                rank += 1
            candidates.append((rank, value))
        if not candidates:
            return None
        candidates.sort()
        return candidates[-1][1]

    def _from_zones(self, shell):
        try:
            out = shell.run(
                'for f in /sys/class/thermal/thermal_zone*/temp; do '
                '[ -f "$f" ] && cat "$f"; done', timeout=6)
        except AdbShellError:
            return None
        values = []
        for line in out:
            try:
                value = float(line.strip())
            except ValueError:
                continue
            if value > 1000:
                value /= 1000.0
            if 0 < value <= 90:
                values.append(value)
        if not values:
            return None
        values.sort()
        return values[len(values) // 2]

    def _from_battery(self, shell):
        try:
            out = shell.run("dumpsys battery | grep -i temperature", timeout=6)
        except AdbShellError:
            return None
        for line in out:
            m = re.search(r"temperature:\s*(-?\d+)", line, re.I)
            if m:
                value = int(m.group(1)) / 10.0
                # TV boxes emulate a battery service; 40 (= 4.0 C) is bogus.
                if 10 < value <= 100:
                    return value
        return None

    def tick(self, shell, pkg):
        temp = self._from_thermalservice(shell)
        if temp is None:
            temp = self._from_zones(shell)
        if temp is None:
            temp = self._from_battery(shell)
        self.snap.set("temp_c", round(temp, 1) if temp else None)


class MockProbe(threading.Thread):
    """No-device smoke test: generates plausible curves at the configured hz."""

    def __init__(self, snap, hz=1):
        super().__init__(daemon=True)
        self.snap = snap
        self.hz = max(0.2, float(hz))
        self.stop_event = threading.Event()
        self._pkg = ""
        self._stats_active = False

    def set_pkg(self, pkg):
        self._pkg = pkg

    def begin_session(self, session_id=""):
        self._stats_active = True

    def end_session(self):
        if not self._stats_active:
            return []
        self._stats_active = False
        return [{"pkg": self._pkg or "mock", "p99_frame_ms": 16.9,
                 "low1_fps": 47.5, "frame_count": 600,
                 "slow_frame_count": 6}]

    def run(self):
        t0 = time.monotonic()
        while not self.stop_event.is_set():
            t = time.monotonic() - t0
            dip = 1 if int(t) % 19 in (0, 1) else 0
            fps = 58.0 + 1.8 * math.sin(t / 6) - 13 * dip + random.uniform(-0.7, 0.7)
            self.snap.set("fps", round(max(5.0, min(120.0, fps)), 1))
            self.snap.set("jank", round(3.0 * dip + random.uniform(0, 0.6), 1))
            self.snap.set("frame_p95_ms", round(16.8 + 19 * dip + random.uniform(0, 1.5), 1))
            self.snap.set("frame_max_ms", round(18.0 + 32 * dip + random.uniform(0, 3), 1))
            self.snap.set("cpu_app", round(43 + 11 * math.sin(t / 11) + 13 * dip, 1))
            self.snap.set("cpu_total", round(36 + 8 * math.sin(t / 9) + 7 * dip, 1))
            self.snap.set("mem_pss_mb", round(520 + t * 0.35 + 6 * math.sin(t / 20), 1))
            self.snap.set("mem_avail_mb", round(1850 - t * 0.2, 1))
            self.snap.set("mem_total_mb", 3900.0)
            self.snap.set("java_heap_mb", round(180 + 4 * math.sin(t / 17), 1))
            self.snap.set("native_heap_mb", round(320 + 6 * math.sin(t / 23) + 4 * dip, 1))
            self.snap.set("graphics_mb", 110.0)
            self.snap.set("code_mb", 85.0)
            self.snap.set("stack_mb", 3.2)
            self.snap.set("private_other_mb", 70.0)
            self.snap.set("system_mb", 42.0)
            self.snap.set("swap_pss_mb", 0.0)
            self.snap.set("views", 48 + int(4 * math.sin(t / 15)))
            self.snap.set("activities", 1)
            self.snap.set("mem_free_mb", round(940 - t * 0.1, 1))
            self.snap.set("mem_cached_mb", 1180.0)
            self.snap.set("swap_used_mb", 128.0)
            self.snap.set("sys_total_ram_mb", 3900.0)
            self.snap.set("sys_free_ram_mb", round(1850 - t * 0.2, 1))
            self.snap.set("sys_used_ram_mb", round(1900 + t * 0.2, 1))
            self.snap.set("sys_lost_ram_mb", 150.0)
            self.snap.set("zram_used_mb", 128.0)
            self.snap.set("psi_some_avg10", round(0.4 + 0.3 * math.sin(t / 13), 2))
            self.snap.set("psi_full_avg10", round(max(0.0, 0.1 * math.sin(t / 13)), 2))
            self.snap.set("temp_c", round(41.0 + 2.0 * math.sin(t / 40), 1))
            self.stop_event.wait(1.0 / self.hz)

    def stop(self):
        self.stop_event.set()


def build_probes(cfg, snap, adb, serial, mock=False):
    if mock:
        return [MockProbe(snap, cfg.get("hz", 1))]
    return [
        FrameProbe(cfg, snap, adb, serial),
        CpuProbe(cfg, snap, adb, serial),
        MemProbe(cfg, snap, adb, serial),
        SystemMemProbe(cfg, snap, adb, serial),
        ThermalProbe(cfg, snap, adb, serial),
    ]
