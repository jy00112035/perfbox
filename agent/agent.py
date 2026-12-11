#!/usr/bin/env python3
"""PerfBox agent, runs on the Windows PC that the Android device is attached to.

    python agent.py --config config.json            # real device over adb
    python agent.py --config config.json --mock     # no device, smoke test

Deploy to the executor PC by copying the agent/ and common/ folders together.
"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from adb_shell import AdbShell, AdbShellError  # noqa: E402
from apk_label import AppLabelResolver, valid_pkg  # noqa: E402
from common.ws import WSClient  # noqa: E402
from logprobe import build_log_capture  # noqa: E402
from logrun import RunLogManager  # noqa: E402
from probes import METRIC_KEYS, Snapshot, build_probes  # noqa: E402
from spool import Spool  # noqa: E402
from update import check_and_update, local_code_hash, reexec  # noqa: E402


def spool_path_for(raw, base, device):
    """Allow spool_path to contain {device} so two agents on one executor PC
    never share a seq file. Cross-PC deployments are already isolated by disk.
    """
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", device or "default")
    path = Path(str(raw).replace("{device}", slug))
    if not path.is_absolute():
        path = base / path
    return path


def resolve_adb(raw):
    """Prefer the adb.exe shipped beside the agent (bundle/bin/adb.exe) so an
    executor PC needs no platform-tools install and no PATH setup. An explicit
    path or a bare command falls back to the system PATH behaviour.
    """
    text = str(raw or "adb").strip() or "adb"
    given = Path(text)
    if given.is_absolute() or given.parent != Path("."):
        return text
    exe_name = "adb.exe" if os.name == "nt" else "adb"
    for base in (HERE.parent / "bin", HERE / "bin"):
        candidate = base / exe_name
        if candidate.exists():
            return str(candidate)
    return text


ADB_CONNECT_TIMEOUT = 6


def _is_network_addr(addr):
    """192.168.20.91:5555 -> True; a USB serial like 3EP7N18B16035382 -> False."""
    head = addr.split(":")[0]
    return ":" in addr and head.replace(".", "").isdigit()


def _adb_connect(adb, addr):
    """Best-effort adb connect. Returns True only when adb reports success.

    A hung connect must never look like "the program does nothing": it is
    capped at ADB_CONNECT_TIMEOUT seconds and the raw adb answer is printed.
    """
    print("[adb] connect %s" % addr)
    try:
        result = subprocess.run([adb, "connect", addr], capture_output=True,
                                text=True, timeout=ADB_CONNECT_TIMEOUT)
    except subprocess.TimeoutExpired:
        print("[adb] connect %s timed out after %ds" % (addr, ADB_CONNECT_TIMEOUT))
        return False
    text = ((result.stdout or "") + (result.stderr or "")).strip()
    print("[adb] connect %s -> %s" % (addr, text or "(no output)"))
    return "connected to" in text.lower()


def _first_adb_device(adb):
    result = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=15)
    for line in (result.stdout or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            return parts[0]
    return ""


def resolve_device(adb, cfg):
    """Pick the device to collect from.

    'device' (the 被测设备 box) is authoritative; a USB serial there is used
    as-is and never sent to 'adb connect'. A WiFi address that cannot be
    reached only degrades: a USB-attached device is used instead of dying at
    startup, and the reason stays in the log.
    """
    target = str(cfg.get("device", "")).strip()
    connect = str(cfg.get("adb_connect", "")).strip()
    if connect and not _is_network_addr(connect):
        connect = ""  # a USB serial is not an adb connect target
    wanted = target or connect
    if wanted and _is_network_addr(wanted):
        if _adb_connect(adb, wanted):
            return wanted
        print("[adb] %s unreachable, falling back to a locally attached device" % wanted)
    elif wanted:
        return wanted
    fallback = _first_adb_device(adb)
    if not fallback:
        raise RuntimeError(
            ("no usable adb device: %s unreachable and no USB device attached" % wanted)
            if wanted else
            "no adb device; plug in USB or set 'device' in config.json")
    if wanted:
        print("[adb] using attached device %s instead of %s" % (fallback, wanted))
    return fallback


class Agent:
    def __init__(self, cfg, mock=False):
        self.cfg = cfg
        self.mock = mock
        self.hz = max(0.2, float(cfg.get("hz", 1)))
        self.adb_path = resolve_adb(cfg.get("adb_path", "adb"))
        self.auto_package = bool(cfg.get("auto_package", True)) and not mock
        self.snap = Snapshot()
        self.spool_tpl = cfg.get("spool_path", "spool_{device}.jsonl")
        # 0 = keep every unacked sample; dropping is opt-in via max_spool.
        self.max_spool = int(cfg.get("max_spool", 0) or 0)
        self.spool = None          # created once the real device serial is known
        self.seq = 0
        self.seq_lock = threading.Lock()
        self.lock = threading.Lock()
        self.session_id = ""
        self.running = True
        self.pkg = cfg.get("package", "")
        if self.pkg and not valid_pkg(self.pkg):
            print("[warn] ignoring invalid package name in config: %r" % self.pkg)
            self.pkg = ""
        self.device = cfg.get("device", "") or ("MOCK-DEVICE" if mock else "")
        self.agent_id = cfg.get("agent_id") or socket.gethostname()
        # Reported in hello so the dashboard can flag executors running stale code.
        self.code_hash = local_code_hash()
        self.time_offset = 0.0
        self.ws = None
        self.probes = []
        self.stats_probe = None    # FrameProbe/MockProbe, for session tail stats
        self.stats_session = ""
        self.logcap = None
        self.runlog = None
        self.labels_enabled = bool(cfg.get("app_labels", True)) and not mock
        self.label_resolver = None
        self.label_force = False
        self.stop_event = threading.Event()
        self.sent = 0
        self.acked = 0

    def _apply_pkg(self, pkg):
        """Propagate a package change to every consumer (probes + logcat).
        Caller must already hold self.lock; LogCapture has its own lock."""
        # pkg is interpolated into adb shell commands by the probes, so a
        # malformed value is a command-injection sink. Empty means "clear".
        if pkg and not valid_pkg(pkg):
            print("[warn] rejecting invalid package name: %r" % pkg)
            return
        self.pkg = pkg
        for probe in self.probes:
            probe.set_pkg(pkg)
        if self.logcap:
            self.logcap.set_pkg(pkg)
        if self.runlog:
            self.runlog.set_pkg(pkg)

    def next_seq(self):
        with self.seq_lock:
            self.seq += 1
            return self.seq

    def _for_me(self, msg):
        """Server broadcasts device-tagged control messages to every agent."""
        target = msg.get("device")
        return not target or target == self.device

    def on_open(self, client):
        print("[net] connected to server")
        self.label_force = True  # re-publish the app name after a reconnect
        client.send_json({
            "type": "hello", "agent_id": self.agent_id,
            "device": self.device, "pkg": self.pkg, "agent_time": time.time(),
            "code_hash": self.code_hash,
        })
        if self.label_resolver and self.labels_enabled:
            known = self.label_resolver.all_labels()
            if known:
                print("[label] syncing %d cached app names" % len(known))
                client.send_json({"type": "labels", "labels": known})
        pending = self.spool.pending()
        if pending:
            print("[net] replaying %d buffered samples" % len(pending))
            for rec in pending:
                if not client.send_json(rec):
                    break

    def on_close(self, client):
        print("[net] disconnected (%s), will retry" % (client.last_error or "closed"))

    def on_message(self, client, msg):
        kind = msg.get("type")
        if kind == "session":
            if not self._for_me(msg):
                return
            with self.lock:
                if msg.get("session_id"):
                    self.session_id = msg["session_id"]
                self.running = bool(msg.get("running", True))
                if msg.get("pkg") and not self.auto_package:
                    self._apply_pkg(msg["pkg"])
                st = msg.get("server_time")
                if isinstance(st, (int, float)):
                    self.time_offset = st - time.time()
                running, sid, pkg = self.running, self.session_id, self.pkg
            print("[ctrl] session=%s running=%s pkg=%s" %
                  (sid, running, pkg))
            if running:
                self._start_frame_stats(sid)
            else:
                self._finish_frame_stats(pkg)
        elif kind == "ack":
            self.spool.ack(int(msg.get("seq", 0)))
            with self.lock:
                self.acked += 1
        elif kind in ("log_start", "log_stop"):
            if not self._for_me(msg) or not self.runlog:
                return
            if kind == "log_start":
                self.runlog.start(msg)
            else:
                self.runlog.stop(msg.get("run_id"), bool(msg.get("discard")),
                                 str(msg.get("status") or ""))
        elif kind == "command":
            if not self._for_me(msg):
                return
            cmd = msg.get("cmd")
            if cmd == "pkg":
                pkg = str(msg.get("pkg", ""))[:120]
                if pkg and not valid_pkg(pkg):
                    print("[ctrl] ignoring invalid package name: %r" % pkg)
                    return
                with self.lock:
                    self._apply_pkg(pkg)
                print("[ctrl] package -> %s" % pkg)
            elif cmd == "start":
                with self.lock:
                    self.running = True
                    sid = self.session_id
                self._start_frame_stats(sid)
            elif cmd == "stop":
                with self.lock:
                    self.running = False
                    pkg = self.pkg
                self._finish_frame_stats(pkg)

    def _send_log_event(self, payload):
        """Best-effort lifecycle report for run logs (never blocks capture)."""
        if self.ws:
            self.ws.send_json(payload)

    def _start_frame_stats(self, session_id):
        """Start accumulating frame intervals for a new session.

        Called on every `session running=true`, but only the first one per
        session id resets the histograms (a reconnect replays the same id).
        """
        if not self.stats_probe or not session_id:
            return
        with self.lock:
            if self.stats_session == session_id:
                return
            self.stats_session = session_id
        self.stats_probe.begin_session(session_id)
        print("[stats] frame tail stats start session=%s" % session_id)

    def _finish_frame_stats(self, pkg=""):
        """Report per-package P99 / 1% Low for the finished session.

        Uses the same spool+ack channel as samples so a dropped link cannot
        lose the one-shot summary; the server upserts by session+device+pkg,
        making a replay idempotent.
        """
        with self.lock:
            sid = self.stats_session
            self.stats_session = ""
        if not sid or not self.stats_probe:
            return
        try:
            items = self.stats_probe.end_session()
        except Exception as exc:  # noqa: BLE001 - stats must never break capture
            print("[stats] frame stats failed: %s" % exc)
            return
        if not items:
            return
        rec = {
            "type": "session_stats",
            "session": sid,
            "device": self.device,
            "agent": self.agent_id,
            "pkg": pkg or self.pkg,
            "ts": round(time.time() + self.time_offset, 3),
            "seq": self.next_seq(),
            "items": items,
        }
        self.spool.append(rec)
        if self.ws:
            self.ws.send_json(rec)
        print("[stats] session=%s segments=%s" %
              (sid, ",".join("%s:%d" % (it.get("pkg", "-"), it.get("frame_count", 0))
                             for it in items)))

    def label_loop(self):
        """Resolve the foreground APK's display name and publish it.

        Runs in its own thread because reading resources.arsc over adb can take
        a fraction of a second; it must never stall the 1 Hz sample pipeline.
        """
        last_pkg = None
        while not self.stop_event.wait(1.5):
            if not self.labels_enabled or self.mock or not self.label_resolver:
                return
            if self.label_force:
                last_pkg = None
                self.label_force = False
            pkg = self.pkg
            if not pkg or pkg == last_pkg:
                continue
            last_pkg = pkg
            label = self.label_resolver.resolve(pkg)
            print("[label] %s -> %s" % (pkg, label or "(unresolved)"))
            if self.ws:
                self.ws.send_json({"type": "label", "device": self.device,
                                   "pkg": pkg, "label": label})

    def reporter_loop(self):
        period = 1.0 / self.hz
        while not self.stop_event.is_set():
            t0 = time.monotonic()
            if self.running and self.session_id:
                metrics = self.snap.get()
                rec = {
                    "type": "sample",
                    "session": self.session_id,
                    "device": self.device,
                    "agent": self.agent_id,
                    "pkg": self.pkg,
                    "ts": round(time.time() + self.time_offset, 3),
                    "seq": self.next_seq(),
                    "metrics": {k: metrics.get(k) for k in METRIC_KEYS},
                }
                self.spool.append(rec)
                if self.ws:
                    self.ws.send_json(rec)
                self.sent += 1
            self.stop_event.wait(max(0.05, period - (time.monotonic() - t0)))

    def error_reporter_loop(self):
        """Drain clustered logcat errors every ~2 s into the same reliable
        spool + ack channel as samples, so a crash record survives a network
        blip and replay after a restart stays idempotent (same seq)."""
        while not self.stop_event.is_set():
            t0 = time.monotonic()
            try:
                if self.running and self.session_id and self.logcap:
                    items = self.logcap.drain()
                    if items:
                        rec = {
                            "type": "errors",
                            "session": self.session_id,
                            "device": self.device,
                            "agent": self.agent_id,
                            "ts": round(time.time() + self.time_offset, 3),
                            "seq": self.next_seq(),
                            "items": items,
                        }
                        self.spool.append(rec)
                        if self.ws:
                            self.ws.send_json(rec)
            except Exception as exc:  # noqa: BLE001 - never kill the loop
                print("[errlog] flush failed: %s" % exc)
            self.stop_event.wait(max(0.1, 2.0 - (time.monotonic() - t0)))

    def stats_loop(self):
        while not self.stop_event.wait(10):
            errors = [p.name + ":" + p.last_error[:40] for p in self.probes
                      if hasattr(p, "last_error") and p.last_error]
            sources = [p.source for p in self.probes if hasattr(p, "source")]
            layer = next((p.layer for p in self.probes
                          if getattr(p, "name", "") == "frame"), "")
            print("[stat] sent=%d acked=%d pending=%d frame=%s layer=%s%s" %
                  (self.sent, self.acked, len(self.spool.pending()),
                   ",".join(sources) or "mock", (layer or "none")[:64],
                   (" probe_errors=" + ",".join(errors)) if errors else ""))

    @staticmethod
    def _parse_pkg(lines):
        for line in lines:
            m = re.search(r"u0\s+([A-Za-z0-9_.]+)/", line)
            if m:
                return m.group(1)
        return ""

    def foreground_loop(self):
        """Follow the app on screen so launching a game needs no config edit."""
        shell = None
        while not self.stop_event.is_set():
            try:
                if shell is None or not shell.ok:
                    shell = AdbShell(self.adb_path, self.device, "foreground")
                out = shell.run(
                    "dumpsys activity activities | grep -m 2 -E 'topResumedActivity|mResumedActivity'",
                    timeout=8,
                )
                pkg = self._parse_pkg(out)
                if not pkg:
                    out = shell.run(
                        "dumpsys window | grep -m 3 -E 'mCurrentFocus|mFocusedApp'",
                        timeout=8,
                    )
                    pkg = self._parse_pkg(out)
                if pkg and pkg != self.pkg:
                    with self.lock:
                        self._apply_pkg(pkg)
                    sys.stdout.write("[fg] package -> %s\n" % pkg)
            except (AdbShellError, OSError, ValueError):
                if shell:
                    shell.close()
                shell = None
            if self.stop_event.wait(3):
                break
        if shell:
            shell.close()

    def run(self):
        adb = resolve_adb(self.cfg.get("adb_path", "adb"))
        if not self.mock:
            print("[adb] using %s" % adb)
        if self.mock:
            print("[mock] generating synthetic samples, no adb needed")
        else:
            try:
                self.device = resolve_device(adb, self.cfg)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                print("[adb] device resolution failed: %s" % exc)
                sys.exit(1)
            state = subprocess.run([adb, "-s", self.device, "get-state"],
                                    capture_output=True, text=True, timeout=10)
            print("[adb] device=%s state=%s" % (self.device, (state.stdout or "").strip() or "?"))
        self.spool = Spool(spool_path_for(self.spool_tpl, HERE, self.device),
                           self.max_spool)
        self.seq = self.spool.last_seq()
        print("[spool] path=%s seq=%d" % (self.spool.path, self.seq))
        if self.labels_enabled and not self.mock:
            self.label_resolver = AppLabelResolver(
                adb, self.device, HERE / self.cfg.get("label_cache", "labels.json"))
            print("[label] cache=%s" % self.label_resolver.path)
        self.probes = build_probes(self.cfg, self.snap, adb, self.device, self.mock)
        self.stats_probe = next(
            (p for p in self.probes
             if hasattr(p, "begin_session") and hasattr(p, "end_session")), None)
        for probe in self.probes:
            probe.start()
        print("[probe] started: %s" % ", ".join(
            p.name if hasattr(p, "last_error") else "mock" for p in self.probes))
        self.logcap = build_log_capture(self.cfg, adb, self.device, HERE, self.mock)
        if self.logcap:
            self.logcap.start()
            print("[errlog] capture enabled (level>=%s keywords=%d raw=%s)" %
                  (self.cfg.get("log_level", "E"),
                   len(self.logcap.keywords), self.logcap.raw_path.name))
        self.runlog = RunLogManager(self.cfg, adb, self.device, HERE,
                                    self._send_log_event, mock=self.mock)
        print("[runlog] per-run logcat capture ready (spool=%s)"
              % self.runlog.spool_dir)
        url = self.cfg["server"]
        print("[net] server=%s device=%s agent_id=%s" %
              (url, self.device, self.agent_id))
        self.ws = WSClient(url, on_message=self.on_message,
                           on_open=self.on_open, on_close=self.on_close)
        threading.Thread(target=self.reporter_loop, daemon=True).start()
        threading.Thread(target=self.error_reporter_loop, daemon=True).start()
        threading.Thread(target=self.stats_loop, daemon=True).start()
        if self.auto_package:
            threading.Thread(target=self.foreground_loop, daemon=True).start()
            print("[fg] auto-follow foreground app enabled")
        if self.labels_enabled and not self.mock:
            threading.Thread(target=self.label_loop, daemon=True).start()
            print("[label] APK application-label resolver enabled")
        try:
            self.ws.run(retry=2.0)
        except KeyboardInterrupt:
            print("stopping")
        finally:
            self.stop_event.set()
            for probe in self.probes:
                if hasattr(probe, "stop"):
                    probe.stop()
            if self.logcap:
                self.logcap.stop()
            if self.runlog:
                self.runlog.shutdown()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--server", help="override ws://... agent url")
    ap.add_argument("--device", help="adb serial or ip:5555")
    ap.add_argument("--package", help="target app package name")
    ap.add_argument("--hz", type=float, help="samples per second")
    ap.add_argument("--mock", action="store_true", help="no adb, synthetic curves")
    ap.add_argument("--no-update", action="store_true",
                    help="skip the startup self-update (debugging)")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    # Environment overrides make a single deployment bundle reusable across
    # executor PCs without editing config.json on each one.
    for env, key in (("PERFBOX_SERVER", "server"),
                     ("PERFBOX_DEVICE", "device"),
                     ("PERFBOX_AGENT_ID", "agent_id"),
                     ("PERFBOX_PACKAGE", "package")):
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    if args.server:
        cfg["server"] = args.server
    if args.device:
        cfg["device"] = args.device
    if args.package:
        cfg["package"] = args.package
        cfg["auto_package"] = False
    if args.hz:
        cfg["hz"] = args.hz
    # 下载页生成的部署包不含凭据：必须先在图形界面里用配对码换 token。
    if str(cfg.get("server") or "").rstrip().endswith("token="):
        print("[pair] 这台机器还没有配对：请双击 start.bat，在「配对码」里输入管理员"
              "生成的码后再启动采集。")
        raise SystemExit(3)
    # Self-update once at startup: compare local code hash with the server's
    # and adopt the newer files before any capture work begins. Mock runs and
    # --no-update stay hermetic (the selftest server is a scratch instance).
    if (not args.no_update
            and not (args.mock or cfg.get("mock", False))
            and cfg.get("auto_update", True)):
        if check_and_update(cfg["server"]):
            reexec()
    Agent(cfg, mock=args.mock or bool(cfg.get("mock", False))).run()


if __name__ == "__main__":
    main()
