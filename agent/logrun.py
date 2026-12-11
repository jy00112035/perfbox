"""Per-run log capture: logcat -> 15-minute gzip segments -> server HTTP.

Driven by two server messages (protocol.md v1.1):
  log_start {run_id, device, pkg, segment_seconds, max_segment_bytes, server_time}
  log_stop  {run_id, discard, server_time}

Design points:
  - two streams: main/system/crash at *:V, plus the events buffer for
    ANR/crash/kill tags -- those are I level and would be lost by *:W;
    _keep() then keeps every level of the target pid and only W+ for the
    key system tags (other processes stay out of the segment),
    so engine/business Info/Debug lines survive without flooding the segment;
  - capture starts LOOKBACK_SECONDS before the device clock at log_start
    (logcat -T), so a stale ring buffer is not replayed as "this run's log";
  - every segment opens with a "# PerfBox run log | ..." header carrying
    model/android/build/apk, so a log is self-describing for developers;
  - a fail/cancel run appends one diagnostic segment (dumpsys audio +
    gfxinfo) after the run's own segments;
  - segments roll every segment_seconds (agent-timed from log_start) or when
    max_segment_bytes of text has been written; each is gzipped on close;
  - a finished segment is uploaded as multipart POST to
    /api/test/log/upload?run=&seg=&token= ; 30 s x 10 retries, 4xx is final;
  - log_stop{discard:true} (pass/cancel) deletes the local spool and aborts
    retries; nothing is uploaded or reported for that run;
  - everything runs on this module's threads: capture never blocks sampling.
"""

import gzip
import heapq
import os
import queue
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from common.ws import http_base

LEVEL_RANK = {"V": 0, "D": 1, "I": 2, "W": 3, "E": 4, "F": 5, "A": 6}
# 系统侧 tag 放宽到 I（信息级）：卡顿/ANR/输入/合成链路的上下文多在 I；
# 目标进程仍是全级别，其他无关进程照旧丢掉。
MIN_RANK = 2
LOOKBACK_SECONDS = 10.0           # 抓取起点回溯，避免漏掉 run 开始前后几秒
DIAG_TIMEOUT = 12.0
UPLOAD_BACKOFF = 30.0             # 失败后首次等待
UPLOAD_MAX_BACKOFF = 300.0        # 之后按指数退避，封顶 5 分钟，一直重试
UPLOAD_TIMEOUT = 60.0
RECONNECT_BACKOFF = 3.0           # adb 断线后重整 logcat 的间隔
PID_POLL_SECONDS = 3.0
PID_FAST_SECONDS = 1.0            # pid 还没解析到时加快轮询
MISSING_PID_SECONDS = 20.0        # app_not_running report threshold
MISSING_GIVEUP_SECONDS = 600.0    # still no process after 10 min: stop capture
MAX_SEGMENTS = 400                # 硬上限；真正的磁盘控制靠 max_total_bytes
SNAPSHOT_SEG = 0                  # 0 号段：fail 结单时补采的全量 logcat 快照
SNAPSHOT_TIMEOUT = 30.0
SNAPSHOT_MAX_BYTES = 256 * 1024 * 1024
RUN_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")
SPOOL_RE = re.compile(r"^([0-9]{8}-[0-9]{6}-[0-9a-f]{4})-(\d{2})\.log\.gz$")

# threadtime: `11-10 16:38:59.123  1234  1300 I ActivityManager: message`
_LINE_TT_RE = re.compile(
    r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\s+"
    r"(\d+)\s+(\d+)\s+([VDIWEF])\s+([^:]{1,40}?)\s*:\s?(.*)$"
)
# time: `11-10 16:38:59.123 E/Tag( 1234): message`（旧格式，保留兼容）
_LINE_RE = re.compile(
    r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\s+"
    r"([VDIWEF])/?\s*([^(]{1,40}?)\s*\(\s*(\d+)\s*\)\s*:\s?(.*)$"
)


def parse_line(line):
    """logcat 行 -> (level, tag, pid, message)；非日志行返回 None。"""
    m = _LINE_TT_RE.match(line)
    if m:
        return m.group(4), m.group(5).strip(), int(m.group(2)), m.group(6)
    m = _LINE_RE.match(line)
    if m:
        return m.group(2), m.group(3).strip(), int(m.group(4)), m.group(5)
    return None

# System tags kept even when their pid differs from the app's.
# Input / window / surface / binder are the usual root-cause carriers for
# jank and ANR, so they are captured at I and above instead of W+.
_SYS_TAGS = {"ActivityManager", "ActivityTaskManager", "AndroidRuntime",
             "DEBUG", "tombstoned", "lowmemorykiller", "am_anr", "am_crash",
             "am_proc_died", "am_kill", "am_wtf", "WindowManager",
             "InputDispatcher", "InputReader", "SurfaceFlinger", "hwui",
             "Binder", "lmkd", "StrictMode"}
# 体感/引擎/音频链路：日志可能落在伴生进程或系统进程，按 tag 兜底保留。
_ENGINE_TAGS = {"SdtGameCamera", "NnsdkYoloPose", "Unity", "Tuanjie",
                "AudioFlinger", "AudioTrack", "MediaPlayer", "libEGL",
                "OpenGLRenderer", "Choreographer"}
# 伴生包：体感识别跑在独立进程里，只按主包 pid 过滤会把关键日志丢掉。
COMPANION_PKGS = ("com.sdt.game.service",)
# Events-buffer tags (I level by design, so they need their own stream).
_EVENT_TAGS = {"am_anr", "am_crash", "am_proc_died", "am_kill", "am_wtf",
               "am_low_memory", "am_proc_start"}
_LIBC_CRASH_RE = re.compile(r"Fatal signal|SIGSEGV|SIGABRT|SIGBUS|SIGFPE|SIGILL", re.I)
_STACK_START_RE = re.compile(r"FATAL EXCEPTION|Fatal signal|ANR in|has died|Force stopping")

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _now_text(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def build_multipart(fields, path):
    """(body, boundary) for one gzip file plus its metadata fields."""
    boundary = "----PerfBox" + uuid.uuid4().hex
    head = []
    for name, value in fields:
        head.append(
            '--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
            % (boundary, name, value))
    data = Path(path).read_bytes()
    body = ("".join(head)).encode("utf-8")
    body += ('--%s\r\nContent-Disposition: form-data; name="file"; '
             'filename="%s"\r\nContent-Type: application/gzip\r\n\r\n'
             % (boundary, Path(path).name)).encode("utf-8")
    body += data
    body += ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    return body, boundary


class RunLogCapture(threading.Thread):
    """One run's logcat capture, spool and uploader."""

    def __init__(self, run_id, pkg, adb, serial, spool_dir, upload_base,
                 token, segment_seconds, max_segment_bytes, send_event,
                 mock=False, upload_cb=None, full=False, max_total_bytes=0):
        super().__init__(daemon=True)
        self.run_id = run_id
        self.pkg = pkg
        self.adb = adb
        self.serial = serial
        self.spool_dir = Path(spool_dir)
        self.upload_base = upload_base
        self.token = token
        self.upload_cb = upload_cb   # 段关闭后交给 manager 的常驻上传队列
        self.segment_seconds = max(60.0, float(segment_seconds or 900))
        self.max_segment_bytes = max(1024 * 1024, int(max_segment_bytes or 50 * 1024 * 1024))
        self.full = bool(full)      # True: 所有进程、所有级别（-b all '*:V'）
        self.max_total_bytes = max(0, int(max_total_bytes or 0))  # 0 = 不限制
        self.spool_disk_bytes = 0
        self.dropped_segments = 0
        self.send_event = send_event
        self.mock = mock
        self.header = []            # 段首注释行：设备/版本/抓取口径
        self.device_info = {}
        self.capture_window = ""
        self.status = ""            # fail / pass / skip / blocked，来自 log_stop

        self.stop_event = threading.Event()
        self.discard_event = threading.Event()
        self.discard = False
        self.stopping = False
        self.lock = threading.Lock()

        self.fh = None
        self.part_path = None
        self.seg_no = 1
        self.seg_start = time.time()
        self.seg_bytes = 0
        self.seg_lines = 0
        self.seg_pkg = pkg
        self._stack_ok = False

        self.app_pids = set()
        self.pid_wake = threading.Event()
        self.started_sent = False
        self.reported_missing = False

        self.streams = {}           # name -> {spec, proc, last_try}
        self.gap_open = {}          # name -> (start_ts, start_text)
        self.gaps = 0
        self.gap_seconds = 0.0
        self._last_supervise = 0.0
        self.q = queue.Queue()
        self.pending_items = []     # 结单确认 fail 后才交给上传队列
        self.closed_segments = 0
        self.total_lines = 0
        self.total_bytes = 0
        self.uploaded_segments = 0
        self.upload_errors = 0
        self.last_error = ""

    # ---- public API --------------------------------------------------------
    def finish(self, discard, status=""):
        """Ask the capture to stop; returns immediately (WS thread safe)."""
        self.discard = bool(discard)
        self.status = str(status or "")
        if self.discard:
            self.discard_event.set()
            self._delete_local_group()
        self.stop_event.set()

    def set_pkg(self, pkg):
        pkg = str(pkg or "")
        with self.lock:
            if pkg == self.pkg:
                return
            self.pkg = pkg
            self.app_pids = set()
            self.reported_missing = False
            self.started_sent = False
            self.pid_wake.set()
            if self.fh:
                self._rotate_locked(force=True)

    def shutdown(self):
        self.finish(discard=False)
        self.join(timeout=20)

    def stats(self):
        return {"run_id": self.run_id, "segments": self.closed_segments,
                "uploaded": self.uploaded_segments}

    # ---- lifecycle ---------------------------------------------------------
    def run(self):
        try:
            if self.mock:
                self._run_mock()
            else:
                self._capture()
        except Exception as exc:  # noqa: BLE001 - capture must never kill the agent
            self.last_error = str(exc)
            print("[runlog] %s stopped: %s" % (self.run_id, exc))
        finally:
            self._finalize()

    def _capture(self):
        self.device_info = self._probe_device()
        start = self._start_window()
        self.capture_window = start or "未启用（取设备时间失败）"
        self.header = self._header_lines()
        with self.lock:
            self._open_segment_locked()
        # 全缓冲区 + 全级别：目标包与伴生进程的 D/V 都要留，否则引擎与业务日志全被砍掉。
        # 整条命令作为字符串下发：-T 的时间戳带空格，拆成 argv 会被设备 shell 截断。
        main_spec = "logcat -v threadtime " + (
            ("-T '%s' " % start) if start else "") + (
            self.FULL_SPEC if self.full else self.MAIN_SPEC)
        # 先起 events 流（不需要 -T 校验），避免校验 main 的那 1 秒漏掉崩溃事件。
        self._start_stream("events", "logcat -v threadtime " + self.EVENTS_SPEC)
        self._start_stream("main", main_spec, validate=True)
        threading.Thread(target=self._pid_loop, daemon=True).start()
        if not any(st.get("proc") for st in self.streams.values()):
            self._event({"kind": "failed", "reason": "logcat_unavailable"})
            with self.lock:
                self._close_segment_locked()
            return
        print("[runlog] %s started (pkg=%s seg=%ss)"
              % (self.run_id, self.pkg, int(self.segment_seconds)))
        while not self.stop_event.is_set():
            try:
                item = self.q.get(timeout=0.5)
            except queue.Empty:
                self._maybe_rotate()
                self._supervise()
                continue
            if item is None:
                continue
            self._supervise()
            self._maybe_rotate()
            self._consume(item[0], item[1])
        self.stopping = True
        self._kill_procs()
        self._drain_queue()
        with self.lock:
            self._close_gaps_locked("run 结束")
            self._close_segment_locked()

    MAIN_SPEC = "-b main -b system -b crash '*:V'"
    FULL_SPEC = "-b all '*:V'"          # 所有缓冲区、所有进程、所有级别
    EVENTS_SPEC = ("-b events am_anr:V am_crash:V am_proc_died:V am_kill:V "
                   "am_wtf:V am_low_memory:V am_proc_start:V '*:S'")

    def _start_stream(self, name, remote, validate=False):
        """启动一条 logcat 流；旧盒子不认 -T 时退回不带起点。"""
        proc = self._spawn(name, remote)
        if proc is None:
            return False
        if validate and self.capture_window:
            time.sleep(1.0)
            if proc.poll() not in (None, 0):
                # 老盒子 logcat 不认 -T：退回不带起点，宁可带回历史也别不采
                self._kill_one(name)
                fallback = "logcat -v threadtime " + (
                    self.FULL_SPEC if self.full else self.MAIN_SPEC)
                print("[runlog] %s logcat -T unsupported, fallback" % self.run_id)
                proc = self._spawn(name, fallback)
                if proc is None:
                    return False
        self._close_gap(name)
        return True

    def _spawn(self, name, remote):
        cmd = [self.adb, "-s", self.serial, "shell", remote]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
        except OSError as exc:
            self.last_error = "logcat %s: %s" % (name, exc)
            print("[runlog] %s %s unavailable: %s" % (self.run_id, name, exc))
            return None
        st = self.streams.setdefault(name, {})
        st.update({"spec": remote, "proc": proc, "last_try": time.time()})

        def pump(p=proc, stream=name):
            try:
                for raw in iter(p.stdout.readline, b""):
                    self.q.put((stream, raw.decode("utf-8", "replace")))
            except (OSError, ValueError):
                pass
            finally:
                with self.lock:
                    cur = self.streams.get(stream)
                    if cur is not None and cur.get("proc") is p:
                        cur["proc"] = None      # 标记断开，交给 _supervise 重连
                self.q.put(None)
        threading.Thread(target=pump, daemon=True).start()
        return proc

    def _kill_one(self, name):
        st = self.streams.get(name) or {}
        proc = st.get("proc")
        st["proc"] = None
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass

    def _kill_procs(self):
        for name in list(self.streams):
            self._kill_one(name)

    def _supervise(self):
        """每 0.5 s 检查各流是否还活着：断了就重拉，并在段里标出空档。"""
        if self.stopping:
            return
        now = time.time()
        if now - self._last_supervise < 0.5:
            return
        self._last_supervise = now
        for name, st in list(self.streams.items()):
            if st.get("proc") is not None:
                continue
            if name not in self.gap_open:
                self.gap_open[name] = (now, _now_text(now))
                self.gaps += 1
                print("[runlog] %s %s stream lost, reconnecting"
                      % (self.run_id, name))
            if now - float(st.get("last_try") or 0) < RECONNECT_BACKOFF:
                continue
            spec = st.get("spec") or ""
            if name == "main":
                start = self._start_window()
                spec = "logcat -v threadtime " + (
                    ("-T '%s' " % start) if start else "") + self.MAIN_SPEC
            if self._spawn(name, spec) is not None:
                self._close_gap(name)

    def _close_gap(self, name):
        opened = self.gap_open.pop(name, None)
        if not opened:
            return
        started, text = opened
        seconds = max(0, int(time.time() - started))
        self.gap_seconds += seconds
        with self.lock:
            if self.fh:
                self._write_locked(
                    "# GAP %s ~ %s 采集断档 %d 秒（%s 流重连，adb 断开期间无日志）"
                    % (text, _now_text(time.time()), seconds, name))

    def _close_gaps_locked(self, reason):
        self._last_supervise = 0.0
        for name in list(self.gap_open):
            started, text = self.gap_open.pop(name)
            seconds = max(0, int(time.time() - started))
            self.gap_seconds += seconds
            if self.fh:
                self._write_locked(
                    "# GAP %s ~ %s 采集断档 %d 秒（%s，%s 流未恢复）"
                    % (text, _now_text(time.time()), seconds, reason, name))

    def _drain_queue(self):
        """停止后多等一会儿：adb 管道里可能还有崩溃尾巴没读出来。"""
        idle_until = time.time() + 1.0
        deadline = time.time() + 5.0
        while time.time() < deadline:
            try:
                item = self.q.get(timeout=0.2)
            except queue.Empty:
                if time.time() > idle_until:
                    break
                continue
            idle_until = time.time() + 1.0
            if item is not None:
                self._consume(item[0], item[1])

    def _run_mock(self):
        """Synthetic W/E lines so a dev server can exercise the upload path."""
        with self.lock:
            self._open_segment_locked()
        n = 0
        while not self.stop_event.wait(1.0):
            n += 1
            stamp = time.strftime("%m-%d %H:%M:%S") + ".%03d" % (
                int(time.time() * 1000) % 1000)
            self._maybe_rotate()
            with self.lock:
                if self.fh:
                    self._write_locked("%s E/GameEngine( 4242): mock failure %d"
                                       % (stamp, n))
        with self.lock:
            self._close_segment_locked()

    # ---- pid / app_not_running --------------------------------------------
    def _pid_loop(self):
        missing_since = time.time()
        while not self.stop_event.is_set():
            pkg = self.pkg
            if pkg:
                pids = self._resolve_pids(pkg)
                if pids:
                    with self.lock:
                        changed = bool(self.app_pids) and pids != self.app_pids
                        first = not self.started_sent
                        self.app_pids = pids
                    if changed:
                        with self.lock:
                            if self.fh:
                                self._rotate_locked(force=True)
                    if first and not self.started_sent:
                        self.started_sent = True
                        self._event({"kind": "started", "pkg": pkg,
                                     "pid": min(pids)})
                    missing_since = time.time()
                    self.reported_missing = False
                elif (time.time() - missing_since > MISSING_PID_SECONDS
                      and not self.reported_missing):
                    self.reported_missing = True
                    self._event({"kind": "failed", "reason": "app_not_running"})
                    print("[runlog] %s app_not_running (%s)"
                          % (self.run_id, pkg))
                elif time.time() - missing_since > MISSING_GIVEUP_SECONDS:
                    # The server does not send log_stop for a failed run, so the
                    # capture must end itself instead of streaming forever.
                    print("[runlog] %s no process after %ds, stopping"
                          % (self.run_id, int(MISSING_GIVEUP_SECONDS)))
                    self.stop_event.set()
                    return
            # 首查立即做；pid 还没解析到时 1 秒一轮，events 的 am_proc_start
            # / am_proc_died 会立刻唤醒，避免重启后 3 秒内的 I/D 被过滤掉。
            delay = PID_POLL_SECONDS if self.app_pids else PID_FAST_SECONDS
            self.pid_wake.wait(delay)
            self.pid_wake.clear()

    def _resolve_pids(self, pkg):
        """主包 + 伴生包的 pid。`ps` 的 NAME 会被截到 15 字符，pidof 兜底。"""
        pkgs = [pkg] + [p for p in COMPANION_PKGS if p and p != pkg]
        pids = self._pids_matching(tuple(pkgs))
        out = self._shell("pidof " + " ".join(pkgs), timeout=6)
        pids |= {int(p) for p in out.split() if p.isdigit()}
        return pids

    def _pids_matching(self, prefixes):
        out = self._shell("ps -A -o PID,NAME", timeout=6)
        pids = set()
        for line in out.splitlines():
            parts = line.split(None, 1)
            if len(parts) != 2 or not parts[0].isdigit():
                continue
            name = parts[1].strip()
            if any(name == p or name.startswith(p + ":") for p in prefixes):
                pids.add(int(parts[0]))
        return pids

    # ---- device info / capture window --------------------------------------
    def _shell(self, cmd, timeout=DIAG_TIMEOUT):
        try:
            done = subprocess.run(
                [self.adb, "-s", self.serial, "shell", cmd],
                capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            return ""
        return (done.stdout or "").strip()

    def _probe_device(self):
        """段首头信息：机型/系统版本/构建号/APK 版本，开发拿到不用再问。"""
        info = {"device": self.serial}
        for key, prop in (("model", "ro.product.model"),
                          ("brand", "ro.product.brand"),
                          ("android", "ro.build.version.release"),
                          ("sdk", "ro.build.version.sdk"),
                          ("build", "ro.build.display.id")):
            value = self._shell("getprop %s" % prop, timeout=5)
            if value:
                info[key] = value.splitlines()[0].strip()
        if self.pkg:
            dump = self._shell("dumpsys package %s" % self.pkg, timeout=8)
            m = re.search(r"versionName=(\S+)", dump)
            if m:
                info["apk"] = m.group(1)
        return info

    def _start_window(self):
        """设备本地时间 - LOOKBACK_SECONDS；拿不到就返回空，退回不带 -T。"""
        text = self._shell("date +'%m-%d %H:%M:%S'", timeout=5)
        now = time.localtime()
        for line in text.splitlines():
            try:
                t = time.strptime(line.strip(), "%m-%d %H:%M:%S")
                # strptime 缺年份会给 1900，Windows 上 mktime 直接越界
                ts = time.mktime((now.tm_year, t.tm_mon, t.tm_mday,
                                  t.tm_hour, t.tm_min, t.tm_sec, 0, 0, -1))
            except (ValueError, OverflowError, OSError):
                continue
            if ts - time.time() > 86400:      # 跨年：设备 1 月、主机 12 月
                ts -= 366 * 86400
            return (time.strftime("%m-%d %H:%M:%S",
                                  time.localtime(ts - LOOKBACK_SECONDS)) + ".000")
        return ""

    def _header_lines(self):
        d = self.device_info
        meta = [
            "run=%s" % self.run_id,
            "pkg=%s" % (self.pkg or "?"),
            "model=%s" % d.get("model", "?"),
            "brand=%s" % d.get("brand", "?"),
            "android=%s(sdk %s)" % (d.get("android", "?"), d.get("sdk", "?")),
            "build=%s" % d.get("build", "?"),
            "apk=%s" % d.get("apk", "?"),
            "device=%s" % self.serial,
            "window=%s" % (self.capture_window or "-"),
            "capture=%s" % (
                "ALL buffers (all) + ALL processes + ALL levels (V~F), fail-only retention"
                if self.full else
                "main+system+crash+events; 目标包及伴生进程 V~F 全留，引擎/音频/系统关键 tag 兜底"),
            "started=%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
        ]
        return ["# PerfBox run log | " + " | ".join(meta),
                "# 时间均为设备本地时间；本行起以 # 开头的是注释，可直接忽略"]

    def _collect_diag(self):
        """fail/cancel 保留时补一诊断段：音频与渲染状态，便于按问题类型定位。"""
        pkg = self.pkg or self.seg_pkg
        if not pkg or self.seg_no >= MAX_SEGMENTS:
            return
        blocks = []
        for label, cmd in (("dumpsys audio", "dumpsys audio"),
                           ("gfxinfo", "dumpsys gfxinfo %s" % pkg)):
            out = self._shell(cmd)
            if out:
                blocks.append("# ---- %s ----\n%s" % (label, out[:200000]))
        if not blocks:
            return
        with self.lock:
            self.seg_no += 1
            self._open_segment_locked()
            for line in "\n".join(blocks).splitlines():
                if self.fh:
                    self._write_locked(line)
            self._close_segment_locked()

    # ---- parsing / filtering ----------------------------------------------
    def _consume(self, stream, line):
        line = line.rstrip("\r\n")
        if not line:
            return
        parsed = parse_line(line)
        if parsed is None:
            # continuation of a crash stack (some ROMs omit the header)
            with self.lock:
                if self._stack_ok and self.fh:
                    self._write_locked(line)
            return
        level, tag, pid, msg = parsed
        if stream == "events":
            if tag in ("am_proc_start", "am_proc_died") and self.pkg \
                    and self.pkg in msg:
                self.pid_wake.set()
            keep = tag in _EVENT_TAGS
        else:
            keep = self._keep(level, tag, pid, msg)
        with self.lock:
            self._stack_ok = bool(keep and (LEVEL_RANK.get(level, 0) >= 4
                                            or _STACK_START_RE.search(msg)))
            if keep and self.fh:
                self._write_locked(line)

    def _keep(self, level, tag, pid, msg):
        if self.full:
            return True
        rank = LEVEL_RANK.get(level, 0)
        if tag == "libc":
            return bool(_LIBC_CRASH_RE.search(msg))
        known = self.app_pids
        if known and pid in known:
            # 目标进程全级别保留：引擎 Info/Debug 与业务日志往往就在这里
            return True
        if tag in _ENGINE_TAGS:
            # 体感识别/音频在伴生进程里打，pid 命中不了也要留
            return True
        if tag in _SYS_TAGS:
            return rank >= MIN_RANK
        if not known:
            # pid unknown (app still starting / just restarted): keep the app's
            # own W+ lines by package hint instead of everything.
            return rank >= MIN_RANK and bool(self.pkg and self.pkg in msg)
        return False

    # ---- segments ----------------------------------------------------------
    def _maybe_rotate(self):
        with self.lock:
            if not self.fh:
                return
            too_big = self.seg_bytes >= self.max_segment_bytes
            too_old = time.time() - self.seg_start >= self.segment_seconds
            if too_big or (too_old and not self.stop_event.is_set()):
                self._rotate_locked(force=too_big)

    def _rotate_locked(self, force=False):
        self._close_segment_locked()
        if self.stop_event.is_set() or self.discard:
            return
        if self.seg_no >= MAX_SEGMENTS:
            print("[runlog] %s reached %d segments, stopping"
                  % (self.run_id, MAX_SEGMENTS))
            self.stop_event.set()
            return
        self.seg_no += 1
        self._open_segment_locked()

    def _open_segment_locked(self):
        self.seg_pkg = self.pkg
        name = "%s-%02d.log.gz" % (self.run_id, self.seg_no)
        self.part_path = self.spool_dir / (name + ".part")
        try:
            self.spool_dir.mkdir(parents=True, exist_ok=True)
            self.fh = gzip.open(str(self.part_path), "wb", compresslevel=6)
        except OSError as exc:
            self.fh = None
            self.last_error = "spool: %s" % exc
            return
        self.seg_start = time.time()
        self.seg_bytes = 0
        self.seg_lines = 0
        for line in self.header:
            self._write_locked(line)
        if self.dropped_segments:
            self._write_locked(
                "# 已丢弃最早 %d 段（本地上限 %.1f GB），更早的日志不再保留"
                % (self.dropped_segments,
                   self.max_total_bytes / 1073741824.0))

    def _write_locked(self, line):
        try:
            self.fh.write((line + "\n").encode("utf-8", "replace"))
            self.seg_bytes += len(line) + 1
            self.seg_lines += 1
        except (OSError, ValueError) as exc:
            self.last_error = "write: %s" % exc
            self.fh = None

    def _close_segment_locked(self):
        fh, part = self.fh, self.part_path
        self.fh = None
        self.part_path = None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        if not part or self.seg_lines == 0:
            self._unlink(part)
            return
        if self.discard:
            self._unlink(part)
            return
        final = Path(str(part)[:-5])  # drop ".part"
        try:
            os.replace(str(part), str(final))
        except OSError as exc:
            self.last_error = "spool rename: %s" % exc
            self._unlink(part)
            return
        item = {"run_id": self.run_id, "seg": self.seg_no, "pkg": self.seg_pkg,
                "lines": self.seg_lines, "bytes": self.seg_bytes,
                "started_at": _now_text(self.seg_start),
                "ended_at": _now_text(time.time()),
                "path": final}
        self.closed_segments += 1
        self.total_lines += self.seg_lines
        self.total_bytes += self.seg_bytes
        try:
            self.spool_disk_bytes += final.stat().st_size
        except OSError:
            pass
        # 先留在本地：结单时只有 fail 才上传；pass/skip/blocked 直接删掉。
        self.pending_items.append(item)
        self._enforce_spool_cap_locked()

    def _enforce_spool_cap_locked(self):
        """全量采集时限制本地占用：超过上限先丢最旧的已关闭段。"""
        if not self.max_total_bytes:
            return
        while (self.spool_disk_bytes > self.max_total_bytes
               and len(self.pending_items) > 1):
            old = self.pending_items.pop(0)
            path = Path(str(old.get("path") or ""))
            size = 0
            try:
                size = path.stat().st_size
                path.unlink()
            except OSError:
                pass
            self.spool_disk_bytes = max(0, self.spool_disk_bytes - size)
            self.dropped_segments += 1
            print("[runlog] %s spool cap reached, dropped seg %s"
                  % (self.run_id, old.get("seg")))

    def _unlink(self, path):
        if not path:
            return
        try:
            Path(path).unlink()
        except OSError:
            pass

    def _delete_local_group(self):
        try:
            for p in self.spool_dir.glob(self.run_id + "-*.log.gz*"):
                self._unlink(p)
        except OSError:
            pass

    # ---- snapshot ----------------------------------------------------------
    def _dump_logcat(self):
        """全缓冲区 dump；老设备没有 -b all 时退回显式缓冲区。"""
        for spec in ("logcat -d -v threadtime -b all",
                     "logcat -d -v threadtime -b main -b system -b crash"):
            try:
                done = subprocess.run(
                    [self.adb, "-s", self.serial, "shell", spec],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=SNAPSHOT_TIMEOUT)
            except (OSError, subprocess.SubprocessError):
                continue
            if done.stdout:
                return done.stdout
        return b""

    def _collect_snapshot(self):
        """fail 结单时补一份全量 logcat 快照（seg 0），作为兜底证据。"""
        blob = self._dump_logcat()
        if not blob:
            return
        name = "%s-%02d.log.gz" % (self.run_id, SNAPSHOT_SEG)
        part = self.spool_dir / (name + ".part")
        final = self.spool_dir / name
        head = "\n".join(self.header + [
            "# 全量快照：fail 结单时 logcat -d（全部进程、全部级别）",
            "# 与分段日志互为兜底；时间均为设备本地时间"]) + "\n"
        lines = 0
        written = 0
        try:
            with gzip.open(str(part), "wb", compresslevel=6) as fh:
                data = head.encode("utf-8", "replace")
                fh.write(data)
                written = len(data)
                for raw in blob.splitlines(keepends=True):
                    if written + len(raw) > SNAPSHOT_MAX_BYTES:
                        break
                    fh.write(raw)
                    written += len(raw)
                    lines += 1
            os.replace(str(part), str(final))
        except OSError as exc:
            self.last_error = "snapshot: %s" % exc
            self._unlink(part)
            return
        self.pending_items.append(
            {"run_id": self.run_id, "seg": SNAPSHOT_SEG,
             "pkg": self.seg_pkg or self.pkg, "lines": lines, "bytes": written,
             "started_at": _now_text(time.time()),
             "ended_at": _now_text(time.time()),
             "path": final, "snapshot": True})
        print("[runlog] %s snapshot %d bytes" % (self.run_id, written))

    # ---- events ------------------------------------------------------------
    def _event(self, payload):
        if self.send_event is None:
            return
        payload = dict(payload)
        payload["type"] = "log_event"
        payload["run_id"] = self.run_id
        try:
            self.send_event(payload)
        except Exception:  # noqa: BLE001 - reporting is best effort
            pass

    def _finalize(self):
        with self.lock:
            self._close_gaps_locked("run 结束")
            self._close_segment_locked()
        # 只有 fail 结单才保留并上传；状态未知（如 agent 被关掉）也不留。
        keep = (not self.discard) and self.status == "fail"
        if not keep:
            self._delete_local_group()
            self.pending_items = []
            print("[runlog] %s status=%s, local logs dropped"
                  % (self.run_id, self.status or "-"))
            return
        try:
            self._collect_diag()
        except Exception as exc:  # noqa: BLE001 - 诊断段失败不影响主日志
            self.last_error = "diag: %s" % exc
        try:
            self._collect_snapshot()
        except Exception as exc:  # noqa: BLE001 - 快照失败不影响分段日志
            self.last_error = "snapshot: %s" % exc
        items, self.pending_items = self.pending_items, []
        for item in items:
            try:
                if self.upload_cb:
                    self.upload_cb(item)
            except Exception:  # noqa: BLE001
                pass
        error = self.last_error[:120]
        self._event({"kind": "stopped", "seg_total": self.closed_segments,
                     "dropped": self.dropped_segments,
                     "lines": self.total_lines, "bytes": self.total_bytes,
                     "gaps": self.gaps, "gap_seconds": int(self.gap_seconds),
                     "error": error})
        print("[runlog] %s stopped seg=%d lines=%d gaps=%d%s"
              % (self.run_id, self.closed_segments, self.total_lines,
                 self.gaps, (" error=" + error) if error else ""))


class RunLogManager:
    """Owns the active captures of this agent (typically zero or one)."""

    def __init__(self, cfg, adb, serial, base_dir, send_event, mock=False):
        self.adb = adb
        self.serial = serial
        self.pkg = str(cfg.get("package", "") or "")
        self.spool_dir = Path(base_dir) / "runlogs"
        self.send_event = send_event
        self.mock = mock
        self.captures = {}
        self.lock = threading.Lock()
        server = str(cfg.get("server", "") or "")
        # wss:// -> https://, ws:// -> http:// (retries and the spool replay
        # both go through this base).
        self.upload_base = http_base(server)
        self.token = parse_qs(urlparse(server).query).get("token", [""])[0]
        # 常驻上传队列：失败一直重试；agent 重启后先扫 spool 补传。
        self.upload_q = queue.Queue()
        self.upload_stop = threading.Event()
        self.discarded_runs = set()
        self.remaining = 0
        self.remaining_lock = threading.Lock()
        self.uploader = threading.Thread(target=self._upload_loop, daemon=True)
        self.uploader.start()
        self._resume_spooled()

    def _resume_spooled(self):
        """把上次没传完的分段重新排队；服务端已丢弃/已存在的段会被 409 拒收。"""
        try:
            files = sorted(self.spool_dir.glob("*.log.gz"))
        except OSError:
            return
        resumed = 0
        for path in files:
            m = SPOOL_RE.match(path.name)
            if not m:
                continue
            self._enqueue({"run_id": m.group(1), "seg": int(m.group(2)),
                           "pkg": "", "lines": 0, "bytes": 0,
                           "started_at": "", "ended_at": "",
                           "path": path, "resumed": True})
            resumed += 1
        if resumed:
            print("[runlog] resume %d spooled segment(s) from %s"
                  % (resumed, self.spool_dir))

    def _enqueue(self, item):
        run_id = str(item.get("run_id") or "")
        if not self.upload_base or not RUN_RE.match(run_id):
            return
        if run_id in self.discarded_runs:
            try:
                Path(item["path"]).unlink()
            except OSError:
                pass
            return
        with self.remaining_lock:
            self.remaining += 1
        self.upload_q.put(item)

    def start(self, msg):
        run_id = str(msg.get("run_id") or "")
        if not RUN_RE.match(run_id):
            return
        device = str(msg.get("device") or "")
        if device and device != self.serial:
            return
        with self.lock:
            if run_id in self.captures:
                return
        pkg = str(msg.get("pkg") or self.pkg or "")
        if not pkg:
            self._report(run_id, "failed", reason="pkg_unknown")
            return
        if not self.upload_base:
            self._report(run_id, "failed", reason="logcat_unavailable")
            return
        try:
            segment_seconds = float(msg.get("segment_seconds") or 900)
        except (TypeError, ValueError):
            segment_seconds = 900
        try:
            max_bytes = int(msg.get("max_segment_bytes") or 50 * 1024 * 1024)
        except (TypeError, ValueError):
            max_bytes = 50 * 1024 * 1024
        try:
            max_total = int(msg.get("max_total_bytes") or 0)
        except (TypeError, ValueError):
            max_total = 0
        cap = RunLogCapture(run_id, pkg, self.adb, self.serial, self.spool_dir,
                            self.upload_base, self.token, segment_seconds,
                            max_bytes, self.send_event, mock=self.mock,
                            upload_cb=self._enqueue, full=bool(msg.get("full")),
                            max_total_bytes=max_total)
        with self.lock:
            self.captures[run_id] = cap
        cap.start()

    def stop(self, run_id, discard, status=""):
        run_id = str(run_id or "")
        with self.lock:
            cap = self.captures.pop(run_id, None)
        if discard:
            self.discarded_runs.add(run_id)
        if cap:
            cap.finish(discard, status)
            print("[runlog] %s stop discard=%s status=%s"
                  % (run_id, bool(discard), status or "-"))

    def set_pkg(self, pkg):
        self.pkg = str(pkg or "")
        with self.lock:
            caps = list(self.captures.values())
        for cap in caps:
            cap.set_pkg(self.pkg)

    def shutdown(self):
        with self.lock:
            caps = list(self.captures.values())
            self.captures.clear()
        for cap in caps:
            cap.finish(discard=False, status=cap.status)
        for cap in caps:
            cap.join(timeout=15)
        # 给队列一点时间把已排队的段传完；传不完的文件留在本地，下次启动补传。
        deadline = time.time() + 20
        while time.time() < deadline:
            with self.remaining_lock:
                if self.remaining <= 0:
                    break
            time.sleep(0.2)
        self.upload_stop.set()
        self.upload_q.put(None)
        self.uploader.join(timeout=5)

    # ---- upload loop -------------------------------------------------------
    def _upload_one(self, item):
        """单次尝试；返回 (是否终结, 错误文本)。"""
        path = Path(item.get("path") or "")
        if not path.is_file():
            return True, ""
        try:
            body, boundary = build_multipart(
                [("pkg", item.get("pkg") or ""),
                 ("lines", item.get("lines") or 0),
                 ("started_at", item.get("started_at") or ""),
                 ("ended_at", item.get("ended_at") or "")], path)
        except OSError as exc:
            return True, str(exc)
        url = "%s/api/test/log/upload?run=%s&seg=%d&token=%s" % (
            self.upload_base, quote(item["run_id"]), int(item["seg"]),
            quote(self.token))
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Content-Type":
                     "multipart/form-data; boundary=%s" % boundary})
        try:
            with _NO_PROXY.open(req, timeout=UPLOAD_TIMEOUT) as resp:
                resp.read()
            try:
                path.unlink()
            except OSError:
                pass
            return True, ""
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:120]
            except OSError:
                pass
            error = "HTTP %s %s" % (exc.code, detail)
            if exc.code in (401, 403):
                return False, error        # 鉴权恢复后还能再传
            if 400 <= exc.code < 500:
                # 已存在 / 已丢弃 / 太大：重试没有意义
                try:
                    path.unlink()
                except OSError:
                    pass
                return True, error
            return False, error
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return False, str(exc)

    def _upload_loop(self):
        pending = []       # heap: (due, seq, item)
        seq = 0
        while True:
            if self.upload_stop.is_set() and not pending:
                return
            now = time.time()
            if pending and pending[0][0] <= now:
                _, _, item = heapq.heappop(pending)
                if item["run_id"] in self.discarded_runs:
                    try:
                        Path(item["path"]).unlink()
                    except OSError:
                        pass
                    final, error = True, ""
                else:
                    final, error = self._upload_one(item)
                if final:
                    with self.remaining_lock:
                        self.remaining = max(0, self.remaining - 1)
                    if error:
                        print("[runlog] %s seg %s uploaded/final: %s"
                              % (item["run_id"], item["seg"], error))
                    continue
                attempts = int(item.get("attempts") or 0) + 1
                item["attempts"] = attempts
                delay = min(UPLOAD_BACKOFF * (2 ** min(attempts - 1, 4)),
                            UPLOAD_MAX_BACKOFF)
                if attempts in (1, 5) or attempts % 20 == 0:
                    print("[runlog] %s seg %s upload failed (%s), retry in %ds"
                          % (item["run_id"], item["seg"], error, int(delay)))
                heapq.heappush(pending, (now + delay, seq, item))
                seq += 1
                continue
            wait = 0.5 if not pending else min(0.5, max(0.05,
                                                      pending[0][0] - now))
            try:
                item = self.upload_q.get(timeout=wait)
            except queue.Empty:
                continue
            if item is None:
                if not pending:
                    return
                continue
            heapq.heappush(pending, (time.time(), seq, item))
            seq += 1

    def stats(self):
        with self.lock:
            caps = list(self.captures.values())
        return ", ".join("%s(seg=%d)" % (c.run_id, c.closed_segments)
                         for c in caps)

    def _report(self, run_id, kind, **fields):
        if self.send_event is None:
            return
        payload = {"type": "log_event", "run_id": run_id, "kind": kind}
        payload.update(fields)
        try:
            self.send_event(payload)
        except Exception:  # noqa: BLE001
            pass
