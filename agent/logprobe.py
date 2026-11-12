"""Streaming logcat error capture with fingerprint clustering.

Why a separate channel: logcat is a stream, not a poll. This probe owns a
dedicated `adb shell logcat` process and parses lines as they arrive, plus a
small interactive shell used only to refresh the target app's pid (it changes
on every app restart; auto_package tells us the package, pidof gives the pid).

Noise control, in order:
  1. level filter (default E and up; W optional via config)
  2. scope filter: the app's own pid, plus a small whitelist of system tags
     whose lines explain "why the game died" (lowmemorykiller, ANR, native
     crash) -- and, when the app pid is unknown, nothing else; libc is further
     gated to crash signals because its other lines are ROM noise (SELinux
     property denials) the app cannot act on
  3. fingerprint clustering: identical errors (same exception class + first
     frame, or same tag + digit/hex-normalised message) collapse into one
     cluster; only the first occurrence keeps the full stack, later ones
     just increment the count
  4. rate limit on upload: clusters drain every ~2 s, so a crash storm costs
     one record per cluster per drain, not one per line

Accepted raw lines are also appended to a rolling local file (errors_raw.log,
2 MB x 2) so the full text survives for post-mortem.
"""

import os
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from adb_shell import AdbShell, AdbShellError

LEVEL_RANK = {"V": 0, "D": 1, "I": 2, "W": 3, "E": 4, "F": 5, "A": 6}

# Logcat `-v time` header:
#   11-10 16:38:59.123 E/AndroidRuntime( 1234): message
# Some ROMs pad differently or omit the space before the pid.
_LINE_RE = re.compile(
    r"^(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\s+"
    r"([VDIWEF])/?\s*([^(]{1,40}?)\s*\(\s*(\d+)\s*\)\s*:\s?(.*)$"
)

# System tags that may not belong to the app process but explain its death.
# ActivityManager carries "ANR in ..." / "has died" / "Force stopping";
# AndroidRuntime carries Java crash stacks (FATAL EXCEPTION) whose pid is the
# app pid but which must still be captured even before pidof has caught up.
_SYS_TAGS = {"ActivityManager", "AndroidRuntime", "DEBUG", "libc", "tombstoned",
             "lowmemorykiller", "am_anr"}

# How many raw lines to remember for replay de-duplication. logcat without a
# -T marker replays its whole ring buffer on every stream restart, so without
# this the same crash would be counted again after each reconnect.
_DEDUP_MAX = 8000
_AM_RE = re.compile(r"ANR in|ANR detected|died|Kill|Force stopping|Process .* has died")

# libc is mostly ROM noise on TV boxes ("Access denied finding property …" and
# friends are SELinux denials the app cannot act on); only its crash signals
# carry diagnostic value, so libc lines are gated on this pattern.
_LIBC_CRASH_RE = re.compile(r"Fatal signal|SIGSEGV|SIGABRT|SIGBUS|SIGFPE|SIGILL", re.I)

_HEX_RE = re.compile(r"\b0x[0-9a-fA-F]{3,}\b|\b[0-9a-fA-F]{8,}\b")
# Only numbers that are NOT part of an identifier are volatile.  Collapsing
# every digit (the old behaviour) merged obfuscated class names f123/f456 into
# one fingerprint and erased which frame actually differed.
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_$.])\d+")
_FRAME_RE = re.compile(r"at\s+([A-Za-z0-9_.$]+)\.")
# A non-fatal exception logged by the app is also followed by stack records.
_EXC_HEAD_RE = re.compile(r"(?:^|[\s:])([A-Za-z_$][\w.$]*(?:Exception|Error))(?::|\s|$)")
_FRAME_LINE_RE = re.compile(r"^\s*(?:at\s|Caused by:|Suppressed:|\.\.\.\s+\d+\s+more\b)")


def normalize(message):
    """Collapse volatile parts so 500 identical errors share one fingerprint."""
    s = _HEX_RE.sub("<h>", str(message))
    s = _NUM_RE.sub("<n>", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:160]


class LogCapture(threading.Thread):
    """Owns the logcat stream; the agent drains clustered errors from it."""

    name = "errlog"

    def __init__(self, cfg, adb, serial, base_dir, mock=False):
        super().__init__(daemon=True)
        self.adb = adb
        self.serial = serial
        self.mock = mock
        self.pkg = cfg.get("package", "")
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.last_error = ""

        rank = LEVEL_RANK.get(str(cfg.get("log_level", "E")).upper(), 4)
        self.min_rank = rank
        # Custom keyword regexes: app lines matching any of them are captured
        # regardless of level (e.g. "[YD-ERR-" markers).
        self.keywords = [re.compile(k) for k in (cfg.get("log_keywords") or [])
                         if isinstance(k, str) and k]

        self.proc = None
        self.pid_shell = None
        self.app_pids = {4242} if mock else set()

        self.clusters = {}      # fp -> dict(level, tag, pid, msg, count, ...)
        self._stack_buf = None  # crash collector while it lasts
        self._exc_buf = None    # ordinary exception stack while it lasts
        self.lines_seen = 0
        self.uploaded = 0
        self._recent = deque()  # raw lines already processed (replay guard)
        self._recent_set = set()

        raw = str(cfg.get("log_raw_path", "errors_raw.log") or "")
        path = Path(raw) if raw else Path("errors_raw.log")
        if not path.is_absolute():
            path = Path(base_dir) / path
        self.raw_path = path
        # crash evidence packs live next to the raw log (agent/crashlogs/)
        self.ev_dir = path.parent / "crashlogs"

    # ---- public API --------------------------------------------------------
    def set_pkg(self, pkg):
        with self.lock:
            self.pkg = pkg or ""
            if not self.mock:
                # pid changes on restart; force a re-poll on the next tick
                self.app_pids = set()

    def drain(self):
        """Return the accumulated (fingerprint, count) increments and reset them."""
        # A crash stack that never met its terminating record is still a
        # crash: finalise it once no continuation arrived for a while.
        if self._stack_buf is not None and time.time() - self._stack_wall > 2.0:
            self._finish_crash(time.time())
        if self._exc_buf is not None and time.time() - self._exc_buf["wall"] > 1.5:
            self._finish_exc()
        with self.lock:
            items = []
            for fp, c in self.clusters.items():
                if not c["pending"]:
                    continue
                # hold the item while the evidence pack is being written so
                # its file name lands on the first upload (max ~10 s)
                if c.get("ev_state") == "pending" and time.time() - c.get("ev_wait", 0) < 10:
                    continue
                item = {"ts": c["first_pending"], "level": c["level"], "tag": c["tag"],
                        "pid": c["pid"], "fp": fp, "msg": c["msg"][:300],
                        "count": c["pending"]}
                if c["stack"] and not c["stack_sent"]:
                    item["stack"] = "\n".join(c["stack"][:40])[:4000]
                    c["stack_sent"] = True
                if c.get("evidence"):
                    item["evidence"] = str(c["evidence"])[:120]
                c["pending"] = 0
                c["first_pending"] = None
                items.append(item)
            self.uploaded += sum(i["count"] for i in items)
        if items:
            self.log("[errlog] %d clusters / %d lines this batch" %
                     (len(items), sum(i["count"] for i in items)))
        return items

    def log(self, line):
        print(line)

    # ---- stream lifecycle --------------------------------------------------
    def _spawn_stream(self):
        spec = "*:%s" % ("W" if self.min_rank <= 3 else "E")
        cmd = "logcat -v time -b main -b system -b crash %s" % spec
        self.proc = subprocess.Popen(
            [self.adb, "-s", self.serial, "shell", cmd],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def _poll_pid(self):
        if self.mock or not self.pkg:
            if self.mock:
                self.app_pids = {4242}
            return
        try:
            if self.pid_shell is None or not self.pid_shell.ok:
                if self.pid_shell:
                    self.pid_shell.close()
                self.pid_shell = AdbShell(self.adb, self.serial, "logpid")
            out = self.pid_shell.run("pidof %s" % self.pkg, timeout=5)
            # compare against the int pid parsed in handle_line; storing str
            # here silently made `pid in self.app_pids` always False on device.
            pids = {int(p) for p in " ".join(out).split() if p.strip().isdigit()}
            if pids:
                self.app_pids = pids
        except (AdbShellError, OSError, ValueError) as exc:
            self.last_error = str(exc)
            if self.pid_shell:
                self.pid_shell.close()
            self.pid_shell = None

    # ---- main loop ---------------------------------------------------------
    def run(self):
        if self.mock:
            self._run_mock()
            return
        while not self.stop_event.is_set():
            self._poll_pid()
            try:
                self._spawn_stream()
                self.log("[errlog] stream started (level >= %s, pkg=%s)"
                         % ("W" if self.min_rank <= 3 else "E", self.pkg or "-"))
                for raw in iter(self.proc.stdout.readline, b""):
                    if self.stop_event.is_set():
                        break
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line:
                        self.handle_line(line, time.time())
                if not self.stop_event.is_set():
                    self.last_error = "logcat stream closed"
                    self.log("[errlog] stream closed, reconnecting")
            except OSError as exc:
                self.last_error = str(exc)
            if self.proc:
                try:
                    self.proc.kill()
                except OSError:
                    pass
                self.proc = None
            self.stop_event.wait(3)
        if self.pid_shell:
            self.pid_shell.close()

    def _run_mock(self):
        """Synthetic logcat lines so the whole error path is testable offline.
        Lines must carry the `-v time` header or the parser drops them."""
        def head():
            return time.strftime("%m-%d %H:%M:%S") + ".%03d" % (
                int(time.time() * 1000) % 1000)
        n = 0
        crash = [
            "E/AndroidRuntime( 4242): FATAL EXCEPTION: main",
            "E/AndroidRuntime( 4242): Process: com.example.game, PID: 4242",
            "E/AndroidRuntime( 4242): java.lang.NullPointerException: score is null",
            "E/AndroidRuntime( 4242):     at com.example.game.Round.add(Round.java:42)",
            "E/AndroidRuntime( 4242):     at com.example.game.Game.loop(Game.java:17)",
        ]
        for line in crash:
            self.handle_line("%s %s" % (head(), line), time.time())
        # Ordinary (non-fatal) exception with its stack: frames must collapse
        # onto the exception head instead of becoming separate errors.
        exc = [
            "E/Lobby:LobbyRepository( 4242): java.net.SocketTimeoutException: timeout",
            "E/Lobby:LobbyRepository( 4242):     at com.example.game.Net.get(Net.java:42)",
            "E/Lobby:LobbyRepository( 4242):     at com.example.game.Game.loop(Game.java:17)",
        ]
        for line in exc:
            self.handle_line("%s %s" % (head(), line), time.time())
        # libc gate: the noise line below must be dropped, the crash signal kept.
        self.handle_line("%s E/libc(  921): Fatal signal 11 (SIGSEGV) in tid 4242 (game)" % head(),
                         time.time())
        while not self.stop_event.wait(1):
            n += 1
            now = time.time()
            if n % 3 == 0:
                self.handle_line("%s E/ActivityManager(  921): ANR in com.example.game "
                                 "(com.example.game/.MainActivity)" % head(), now)
            elif n % 4 == 0:
                self.handle_line("%s E/libc(  921): Access denied finding property "
                                 "\"media.omx.width\"" % head(), now)
            else:
                self.handle_line("%s E/GameEngine( 4242): Failed to load texture %d"
                                 % (head(), 1000 + n), now)

    # ---- parsing -----------------------------------------------------------
    def handle_line(self, line, wall):
        # logcat replays its whole ring buffer whenever the stream restarts
        # (see _spawn_stream), so the same physical line would otherwise be
        # counted again after every reconnect. Timestamped lines are unique
        # per event, so dropping exact repeats only removes genuine replays.
        if line in self._recent_set:
            return
        if len(self._recent) >= _DEDUP_MAX:
            self._recent_set.discard(self._recent.popleft())
        self._recent.append(line)
        self._recent_set.add(line)
        self.lines_seen += 1
        m = _LINE_RE.match(line)
        if m:
            level, tag, pid, msg = m.group(2), m.group(3).strip(), int(m.group(4)), m.group(5)
            ts_text = m.group(1)
        else:
            # Continuation of a multi-line record (no logcat header).
            if self._stack_buf is not None:
                self._stack_buf.append(line)
            elif self._exc_buf is not None:
                self._exc_buf["lines"].append(line)
            return
        rank = LEVEL_RANK.get(level, 0)
        if self._stack_buf is not None:
            # A crash stack is a run of same-tag/same-pid E+ records. Anything
            # else ends the stack; the line is then processed on its own.
            keep = (tag == self._stack_tag and pid == self._stack_pid
                    and rank >= 4 and "FATAL EXCEPTION" not in msg)
            if keep:
                self._stack_buf.append(msg)
                if len(self._stack_buf) >= 60:
                    self._finish_crash(wall)
                return
            self._finish_crash(wall)  # fall through and process this line anew
        if self._exc_buf is not None:
            # Non-fatal exception stacks are also emitted as same-tag/pid
            # records (at ... / Caused by: / ... n more). Keep them on the
            # exception head instead of counting every frame as an error.
            b = self._exc_buf
            same = tag == b["tag"] and pid == b["pid"]
            if same and _FRAME_LINE_RE.match(msg):
                b["lines"].append(msg)
                if len(b["lines"]) >= 40:
                    self._finish_exc()
                return
            self._finish_exc()
        take = False
        if pid in self.app_pids:
            take = rank >= self.min_rank or any(k.search(msg) for k in self.keywords)
        elif tag in _SYS_TAGS:
            if tag == "libc":
                take = rank >= self.min_rank and _LIBC_CRASH_RE.search(msg)
            else:
                take = rank >= self.min_rank and (
                    tag not in ("lowmemorykiller", "ActivityManager")
                    or not self.pkg or self.pkg in msg or _AM_RE.search(msg))
        if not take:
            return

        self._write_raw(line)
        if self._exc_buf is not None and ("FATAL EXCEPTION" in msg or "ANR in" in msg):
            self._finish_exc()
        # A frame without its exception head carries no standalone meaning
        # (and the head may have been below the capture threshold). It stays
        # in errors_raw.log, but is not uploaded as its own error.
        if self._exc_buf is None and _FRAME_LINE_RE.match(msg):
            return
        if ("FATAL EXCEPTION" in msg or tag == "DEBUG" and "Fatal signal" in msg):
            self._stack_buf = [msg]
            self._stack_tag = tag
            self._stack_pid = pid
            self._stack_level = "F" if level == "F" else "E"
            self._stack_wall = wall
            return
        if "ANR in" in msg:
            fp = "anr:" + normalize(msg.split("ANR in", 1)[1].split("(")[0])
            self._cluster(fp, "E", tag, pid, "ANR " + msg, None, wall)
            self._request_evidence(fp, "anr")
            return
        if pid in self.app_pids and rank >= 4 and _EXC_HEAD_RE.search(msg):
            self._exc_buf = {"lines": [msg], "tag": tag, "pid": pid,
                             "level": level, "wall": wall}
            return
        self._cluster("line:" + normalize(level + tag + msg), level, tag, pid, msg, None, wall)

    def _finish_exc(self):
        buf, self._exc_buf = self._exc_buf, None
        if not buf:
            return
        lines = buf["lines"]
        head = lines[0]
        body = lines[1:]
        frame = ""
        for l in body:
            m = _FRAME_RE.search(l)
            if m:
                frame = m.group(1)
                if frame.startswith("com.") or frame.startswith("org."):
                    break
        fp = "exc:%s@%s" % (normalize(head)[:120], frame or "-")
        self._cluster(fp, buf["level"], buf["tag"], buf["pid"], head, body, buf["wall"])

    def _finish_crash(self, wall):
        buf, self._stack_buf = self._stack_buf, None
        if not buf:
            return
        header = buf[0]
        body = buf[1:]
        if "Fatal signal" in header:
            cls = normalize(header)[:80]
        else:
            # The first "…Exception/Error" line carries the class; digits in
            # its message are normalised away so re-runs still match.
            cls = next((normalize(l)[:80] for l in body
                        if "Exception" in l or "Error" in l), normalize(header)[:80])
        frame = next((_FRAME_RE.search(l).group(1)
                      for l in body if _FRAME_RE.search(l)), "")
        pkg_frame = next((f for f in (frame, "")
                          if not f or f.startswith("com.") or f.startswith("org.")), frame)
        fp = "crash:%s@%s" % (cls, pkg_frame or "-")
        self._cluster(fp, self._stack_level, self._stack_tag, self._stack_pid,
                      " ".join([header] + body[:3]), body, wall)
        self._request_evidence(fp, "crash")

    # ---- crash evidence packs ----------------------------------------------
    def _request_evidence(self, fp, kind):
        """First sighting of a crash/ANR fingerprint: snapshot the phone.

        The live stream only keeps scoped lines; the full logcat dump, meminfo
        and ANR traces/tombstones are what actually let a dev find the root
        cause. Runs off the parsing thread; drain() holds the item a few
        seconds so the pack's file name rides the first upload."""
        if self.mock or not self.adb:
            return
        with self.lock:
            c = self.clusters.get(fp)
            if not c or c.get("ev_state"):
                return
            c["ev_state"] = "pending"
            c["ev_wait"] = time.time()
        threading.Thread(target=self._collect_evidence, args=(fp, kind),
                         daemon=True).start()

    def _collect_evidence(self, fp, kind):
        import crashkit
        name = None
        try:
            name = crashkit.collect(
                crashkit.adb_runner(self.adb, self.serial, timeout=20),
                self.pkg, kind, fp, self.ev_dir, log=self.log)
        except Exception as exc:  # noqa: BLE001 - evidence is best-effort
            self.last_error = "evidence: %s" % exc
        with self.lock:
            c = self.clusters.get(fp)
            if c is not None:
                c["ev_state"] = "done"
                c["evidence"] = name or ""

    def _cluster(self, fp, level, tag, pid, msg, stack, wall):
        with self.lock:
            c = self.clusters.get(fp)
            if c is None:
                c = self.clusters[fp] = {
                    "level": level, "tag": tag, "pid": pid, "msg": normalize(msg),
                    "count": 0, "pending": 0, "first": wall, "last": wall,
                    "first_pending": None, "stack": stack or [], "stack_sent": False,
                }
            c["count"] += 1
            c["pending"] += 1
            c["last"] = wall
            if c["first_pending"] is None:
                c["first_pending"] = wall

    def _write_raw(self, line):
        try:
            if self.raw_path.exists() and self.raw_path.stat().st_size > 2 * 1024 * 1024:
                self.raw_path.replace(self.raw_path.with_suffix(".log.1"))
            with self.raw_path.open("a", encoding="utf-8", errors="replace") as fh:
                fh.write("%s %s\n" % (time.strftime("%m-%d %H:%M:%S"), line))
        except OSError:
            pass

    # ---- shutdown ----------------------------------------------------------
    def stop(self):
        self.stop_event.set()
        if self.proc:
            try:
                self.proc.kill()
            except OSError:
                pass
        if self.pid_shell:
            self.pid_shell.close()


def build_log_capture(cfg, adb, serial, base_dir, mock=False):
    """None when disabled by config; the mock path never touches adb."""
    if mock:
        return LogCapture(cfg, adb or "adb", serial or "MOCK-DEVICE",
                          base_dir, mock=True)
    if not bool(cfg.get("log_capture", True)):
        return None
    return LogCapture(cfg, adb, serial, base_dir, mock=False)
