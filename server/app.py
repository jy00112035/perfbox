#!/usr/bin/env python3
"""PerfBox local server: HTTP + WebSocket hub + SQLite, stdlib only.

Run on your own PC:
    python server/app.py --port 8765 --token perfbox
Then open http://127.0.0.1:8765/ and point every executor PC's agent at
    ws://<this-pc-lan-ip>:8765/ws?role=agent&token=perfbox

Each adb device gets its own session / sample buffer / control channel.
"""

import argparse
import io
import json
import re
import socket
import sys
import threading
import time
import uuid
import zipfile
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from common.version import code_hash  # noqa: E402
from common.ws import WSConnection, accept_key  # noqa: E402
from storage import FIELDS, Store  # noqa: E402

STATIC = ROOT / "static"

# The server is the source of truth for agent code: executors hash-compare
# against this and pull /api/update. Content hash, no version numbers.
CODE_ROOT = ROOT.parent
_UPDATE_ZIP = None
_UPDATE_ZIP_HASH = None


def agent_hash():
    """Hash of the agent/common .py currently on disk.

    Computed per request on purpose. The server normally keeps running while
    agent code is being edited, so a startup-time snapshot either hides the
    new code from executors forever or advertises a hash that can never match
    what /api/update actually ships -- which makes every executor re-download
    and restart once on every launch.
    """
    return code_hash(CODE_ROOT / "agent", CODE_ROOT / "common")


def update_zip():
    global _UPDATE_ZIP, _UPDATE_ZIP_HASH
    h = agent_hash()
    if _UPDATE_ZIP is None or _UPDATE_ZIP_HASH != h:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for folder, prefix in ((CODE_ROOT / "agent", "agent"),
                                   (CODE_ROOT / "common", "common")):
                for p in sorted(Path(folder).glob("*.py")):
                    z.write(p, "%s/%s" % (prefix, p.name))
        _UPDATE_ZIP = buf.getvalue()
        _UPDATE_ZIP_HASH = h
    return _UPDATE_ZIP
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


PKG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")


def valid_pkg(pkg):
    """Reject junk label keys (truncated CJK names, empty strings, ...)."""
    return bool(PKG_RE.match(str(pkg or "")))


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def new_session_id():
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


# How long an offline device keeps its card on the dashboard. Sessions restored
# from the database after a restart stay hidden until their executor reconnects,
# otherwise old test runs pile up as grey cards forever.
OFFLINE_VISIBLE_SEC = 10 * 60


class DeviceState:
    """Everything that used to be a single global on Hub, scoped to one device."""

    def __init__(self, device):
        self.device = device
        self.agent_id = ""
        self.code_hash = ""
        self.pkg = ""
        self.session_id = ""
        self.running = True
        self.recent = deque(maxlen=3600)
        self.events = deque(maxlen=200)
        self.conn = None
        self.online = False
        self.last_seen = time.time()

    def status(self, labels, primary=False, server_hash=""):
        return {
            "device": self.device,
            "agent_id": self.agent_id,
            "agent_online": self.online,
            "code_hash": self.code_hash,
            "server_hash": server_hash,
            "session_id": self.session_id,
            "running": self.running,
            "pkg": self.pkg,
            "app_label": labels.get(self.pkg, ""),
            "sample_count": len(self.recent),
            "last_seen": self.last_seen,
            "primary": primary,
        }


class Hub:
    def __init__(self, store, token):
        self.store = store
        self.token = token
        self.lock = threading.RLock()
        self.agents = set()
        self.viewers = set()
        self.devices = {}          # device key -> DeviceState
        self.conn_device = {}      # agent conn -> device key
        self.viewer_focus = {}     # viewer conn -> device key
        self.primary = ""          # default device for HTTP APIs / new viewers
        self.labels_path = ROOT / "labels.json"
        self.labels = {}
        if self.labels_path.exists():
            try:
                loaded = json.loads(self.labels_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.labels = {str(k): str(v) for k, v in loaded.items()
                                   if valid_pkg(k) and str(v).strip()}
            except (ValueError, OSError):
                self.labels = {}
        self.restore_sessions()

    # ---- labels -------------------------------------------------------------
    def save_labels(self):
        with self.lock:
            data = dict(self.labels)
        # Unique temp name: concurrent saves from several agent threads must
        # not clobber each other's half-written file. os.replace is atomic.
        tmp = self.labels_path.with_name(
            "%s.%d.tmp" % (self.labels_path.name, threading.get_ident()))
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(self.labels_path)
        except OSError:
            pass

    # ---- device / session state ---------------------------------------------
    def restore_sessions(self):
        """Resume the most recent open session per device after a restart."""
        try:
            rows = self.store.active_sessions()
        except Exception:
            rows = []
        now = time.time()
        for row in rows:
            device = str(row.get("device") or "").strip()
            if not device or device in self.devices:
                continue
            sid = row["id"]
            samples, events = self.store.history(sid, limit=3600)
            restored = 0.0
            for r in samples:
                restored = max(restored, float(r.get("ts") or 0))
            # Age by the last sample, not by when the session opened: a
            # long-running run that started >12h ago is still current.
            last_ts = restored or float(row.get("started_at") or 0)
            if now - last_ts > 12 * 3600:
                continue  # ignore stale leftovers from an old run
            st = self._state(device)
            st.session_id = sid
            st.pkg = row.get("pkg") or ""
            st.agent_id = row.get("agent") or ""
            st.running = True
            for r in samples:
                st.recent.append(self._row_to_msg(r))
            # Use the real last-sample time, not "now": a device whose executor
            # has been off for hours must not look freshly seen.
            st.last_seen = last_ts
            for ev in events:
                st.events.append({"type": "event", "ts": ev.get("ts", 0),
                                  "label": ev.get("label", ""), "device": device,
                                  "session_id": st.session_id})

    @staticmethod
    def _row_to_msg(r):
        return {"type": "sample", "session": r.get("session_id", ""),
                "device": r.get("device", ""), "pkg": r.get("pkg", ""),
                "ts": r.get("ts", 0), "seq": r.get("seq", 0),
                "metrics": {k: r.get(k) for k in FIELDS},
                "srv_ts": r.get("ts", 0)}

    def _state(self, device, create=True):
        key = device or ""
        st = self.devices.get(key)
        if st is None and create:
            st = DeviceState(key)
            self.devices[key] = st
        return st

    def _ensure_session(self, st):
        if st.session_id:
            return
        sid = new_session_id()
        self.store.create_session(sid, st.device, st.pkg, st.agent_id)
        st.session_id = sid
        st.running = True

    def _visible_unlocked(self, now=None):
        now = time.time() if now is None else now
        return [(k, v) for k, v in self.devices.items()
                if k and (v.online or now - v.last_seen < OFFLINE_VISIBLE_SEC)]

    def _primary_unlocked(self):
        visible = [k for k, _ in self._visible_unlocked()]
        online = [k for k in visible if self.devices[k].online]
        pool = online or visible
        if self.primary in pool:
            return self.primary
        return pool[0] if pool else ""

    def devices_status(self):
        now = time.time()
        with self.lock:
            primary = self._primary_unlocked()
            visible = sorted(self._visible_unlocked(now),
                             key=lambda kv: (not kv[1].online, kv[0]))
            server_hash = agent_hash()
            return [st.status(self.labels, key == primary, server_hash)
                    for key, st in visible]

    def session_for_device(self, device):
        with self.lock:
            st = self.devices.get(device) if device else None
            return st.session_id if st else self.session_id

    # Compatibility views for the single-device HTTP API and old clients.
    @property
    def device(self):
        with self.lock:
            return self._primary_unlocked()

    @property
    def session_id(self):
        with self.lock:
            st = self.devices.get(self._primary_unlocked())
            return st.session_id if st else ""

    @property
    def running(self):
        with self.lock:
            st = self.devices.get(self._primary_unlocked())
            return st.running if st else True

    @property
    def pkg(self):
        with self.lock:
            st = self.devices.get(self._primary_unlocked())
            return st.pkg if st else ""

    @property
    def agent_id(self):
        with self.lock:
            st = self.devices.get(self._primary_unlocked())
            return st.agent_id if st else ""

    @property
    def recent(self):
        with self.lock:
            st = self.devices.get(self._primary_unlocked())
            return st.recent if st else deque()

    @property
    def events(self):
        with self.lock:
            st = self.devices.get(self._primary_unlocked())
            return st.events if st else deque()

    # ---- session management -------------------------------------------------
    def new_session(self, st, pkg=None):
        with self.lock:
            sid = new_session_id()
            if pkg and valid_pkg(pkg):
                st.pkg = pkg
            self.store.create_session(sid, st.device, st.pkg, st.agent_id)
            st.session_id = sid
            st.running = True
            st.recent.clear()
            st.events.clear()
            conn = st.conn
            msg = {"type": "session", "session_id": sid, "running": True,
                   "pkg": st.pkg, "device": st.device, "server_time": time.time()}
        self.broadcast(msg)
        if conn:
            conn.send_json(msg)
        return msg

    def stop_session(self, st):
        with self.lock:
            st.running = False
            self.store.end_session(st.session_id)
            conn = st.conn
            msg = {"type": "session", "session_id": st.session_id,
                   "running": False, "pkg": st.pkg, "device": st.device,
                   "server_time": time.time()}
        self.broadcast(msg)
        if conn:
            conn.send_json(msg)

    # ---- connection registry ----------------------------------------------
    def all_targets(self):
        with self.lock:
            return list(self.agents) + list(self.viewers)

    def broadcast(self, obj, targets=None):
        with self.lock:
            conns = list(targets) if targets is not None else list(self.viewers)
        for conn in conns:
            conn.send_json(obj)

    def status_message(self):
        with self.lock:
            primary = self._primary_unlocked()
            st = self.devices.get(primary)
            return {
                "type": "status",
                "agent_online": bool(self.agents),
                "agent_id": st.agent_id if st else "",
                "device": primary,
                "session_id": st.session_id if st else "",
                "running": st.running if st else True,
                "pkg": st.pkg if st else "",
                "app_label": self.labels.get(st.pkg, "") if st else "",
                "sample_count": len(st.recent) if st else 0,
                "devices": self.devices_status(),
            }

    def push_status(self):
        self.broadcast(self.status_message())

    def add_agent(self, conn):
        with self.lock:
            self.agents.add(conn)
        self.push_status()

    def remove_agent(self, conn):
        with self.lock:
            self.agents.discard(conn)
            key = self.conn_device.pop(conn, None)
            st = self.devices.get(key) if key else None
            if st and st.conn is conn:
                st.conn = None
                st.online = False
        self.push_status()

    def add_viewer(self, conn):
        with self.lock:
            self.viewers.add(conn)
            primary = self._primary_unlocked()
            # None means "follow whichever device is primary"; an explicit
            # select command pins this viewer to one device.
            self.viewer_focus[conn] = None
            st = self.devices.get(primary)
            snap = {"type": "snapshot",
                    "session_id": st.session_id if st else "",
                    "running": st.running if st else True,
                    "pkg": st.pkg if st else "", "device": primary,
                    "samples": list(st.recent) if st else [],
                    "events": list(st.events) if st else [],
                    "errors": (self.store.error_items(st.session_id, 800)
                               if st and st.session_id else []),
                    "labels": dict(self.labels),
                    "devices": self.devices_status()}
        conn.send_json(snap)
        self.push_status()

    def remove_viewer(self, conn):
        with self.lock:
            self.viewers.discard(conn)
            self.viewer_focus.pop(conn, None)

    # ---- inbound messages --------------------------------------------------
    def on_agent_message(self, conn, msg):
        kind = msg.get("type")
        if kind == "labels":
            incoming = msg.get("labels")
            if not isinstance(incoming, dict):
                return
            with self.lock:
                for key, value in incoming.items():
                    pkg = str(key)[:120]
                    if valid_pkg(pkg) and str(value).strip():
                        self.labels[pkg] = str(value)[:120]
                snapshot = dict(self.labels)
            self.save_labels()
            self.broadcast({"type": "labels", "labels": snapshot})
            return
        if kind == "label":
            pkg = str(msg.get("pkg", ""))[:120]
            if not valid_pkg(pkg):
                return
            label = str(msg.get("label", ""))[:120]
            with self.lock:
                if label.strip():
                    self.labels[pkg] = label
                else:
                    self.labels.pop(pkg, None)
            self.save_labels()
            self.broadcast({"type": "label", "pkg": pkg, "label": label})
            return
        if kind == "hello":
            device = str(msg.get("device") or "").strip() or "unknown-device"
            with self.lock:
                self.conn_device[conn] = device
                st = self._state(device)
                st.conn = conn
                st.online = True
                st.last_seen = time.time()
                if msg.get("agent_id"):
                    st.agent_id = str(msg["agent_id"])[:120]
                code_hash = str(msg.get("code_hash") or "").strip().lower()
                st.code_hash = code_hash if re.fullmatch(r"[0-9a-f]{6,32}", code_hash) else ""
                pkg_in = str(msg.get("pkg") or "")[:120]
                if pkg_in and valid_pkg(pkg_in):
                    st.pkg = pkg_in
                self._ensure_session(st)
                self.store.bind_session(st.session_id, st.device, st.pkg, st.agent_id)
                self.primary = device
                sid, running, pkg = st.session_id, st.running, st.pkg
            conn.send_json({"type": "session", "session_id": sid,
                            "running": running, "pkg": pkg, "device": device,
                            "server_time": time.time()})
            self.push_status()
            return
        if kind == "sample":
            seq = msg.get("seq")
            if not isinstance(seq, int):
                return
            with self.lock:
                device = str(msg.get("device") or self.conn_device.get(conn) or "").strip()
                if not device:
                    device = self._primary_unlocked() or "unknown-device"
                st = self._state(device)
                st.online = True
                st.last_seen = time.time()
                self._ensure_session(st)
                if not msg.get("session"):
                    msg["session"] = st.session_id
                pkg_in = str(msg.get("pkg") or "")[:120]
                if pkg_in and valid_pkg(pkg_in) and pkg_in != st.pkg:
                    st.pkg = pkg_in
                    self.store.set_pkg(st.session_id, st.pkg)
                msg["pkg"] = st.pkg
                msg["device"] = device
                msg["srv_ts"] = time.time()
                current = st.session_id
                match = (msg["session"] == current)
            self.store.insert_sample(msg)
            if match:
                with self.lock:
                    st.recent.append(msg)
                self.broadcast({"type": "sample", **msg})
            conn.send_json({"type": "ack", "seq": seq, "session": msg["session"]})
            return
        if kind == "errors":
            seq = msg.get("seq")
            items = msg.get("items")
            if not isinstance(seq, int) or not isinstance(items, list) or not items:
                return
            with self.lock:
                device = str(msg.get("device")
                             or self.conn_device.get(conn) or "").strip() or "unknown-device"
                st = self._state(device)
                st.online = True
                st.last_seen = time.time()
                self._ensure_session(st)
                sid = str(msg.get("session") or "")[:64] or st.session_id
                agent = str(msg.get("agent") or st.agent_id or "")[:120]
            # insert_errors is UNIQUE(session,device,rec_seq,idx) so a spool
            # replay after a reconnect is a no-op; only new rows broadcast.
            added = self.store.insert_errors(sid, device, agent, seq, items)
            if added:
                live = [{"ts": r[3], "level": r[4], "tag": r[5], "pid": r[6],
                         "fp": r[7], "msg": r[8],
                         "stack": "\n".join((r[9] or "").splitlines()[:15]),
                         "evidence": r[10] or "",
                         "count": r[11]} for r in added]
                self.broadcast({"type": "errors", "device": device,
                                "session": sid, "items": live})
            conn.send_json({"type": "ack", "seq": seq, "session": sid})
            return
        if kind == "status":
            with self.lock:
                key = self.conn_device.get(conn, "")
                st = self.devices.get(key)
                if st:
                    st.last_seen = time.time()
                    if msg.get("agent_id"):
                        st.agent_id = str(msg["agent_id"])[:120]
            self.push_status()

    def on_viewer_message(self, conn, msg):
        if msg.get("type") != "command":
            return
        cmd = msg.get("cmd")
        with self.lock:
            device = str(msg.get("device") or self.viewer_focus.get(conn)
                         or self._primary_unlocked() or "")
            st = self._state(device)
            # Every control command needs a real device; acting on an empty
            # key would create a phantom session with no device attached.
            if cmd != "select" and device:
                self._ensure_session(st)
            conn_agent = st.conn
            sid = st.session_id
        if cmd != "select" and not device:
            return
        if cmd == "select":
            with self.lock:
                self.viewer_focus[conn] = device
                st = self._state(device)
                focus = {"type": "focus", "device": device,
                         "session_id": st.session_id, "running": st.running,
                         "pkg": st.pkg, "samples": list(st.recent),
                         "events": list(st.events),
                         "errors": (self.store.error_items(st.session_id, 800)
                                    if st.session_id else []),
                         "labels": dict(self.labels)}
            conn.send_json(focus)
            return
        if cmd == "start":
            self.new_session(st, pkg=str(msg.get("pkg") or "")[:120] or None)
            self.push_status()
        elif cmd == "stop":
            self.stop_session(st)
            self.push_status()
        elif cmd == "pkg":
            pkg = str(msg.get("pkg", ""))[:120]
            if pkg and not valid_pkg(pkg):
                return
            with self.lock:
                st.pkg = pkg
                self.store.set_pkg(st.session_id, pkg)
            out = {"type": "command", "cmd": "pkg", "pkg": pkg, "device": device}
            self.broadcast(out)
            if conn_agent:
                conn_agent.send_json(out)
            self.push_status()
        elif cmd == "tag":
            label = str(msg.get("label", "mark"))[:80]
            ts = time.time()
            self.store.add_event(sid, ts, label, device)
            ev = {"type": "event", "ts": ts, "label": label, "device": device,
                  "session_id": sid}
            with self.lock:
                st.events.append(ev)
            self.broadcast(ev)
        elif cmd == "load":
            sid_req = str(msg.get("session") or sid)[:64]
            samples, events = self.store.history(sid_req)
            info = self.store.session_info(sid_req)
            keep = self.store.keep_days or 0
            started = float(info.get("started_at") or 0) if info else 0
            archived = bool(keep > 0 and info and not samples
                            and started and started < time.time() - keep * 86400)
            conn.send_json({"type": "history", "session_id": sid_req,
                            "samples": samples, "events": events,
                            "errors": self.store.error_items(sid_req, 2000),
                            "device": info.get("device", device),
                            "pkg": info.get("pkg", ""), "replay": True,
                            "archived": archived, "keep_days": keep})


def _pump(conn, dispatch, on_close, ping=15.0, timeout=45.0):
    """Run the receive loop with a ping watchdog.

    A client that vanishes without a FIN (Wi-Fi drop, box power-off) would
    otherwise stay "online" until the OS gives up on the TCP socket. Pinging
    keeps last_rx fresh; a stale last_rx forces the connection closed.
    """
    stop = threading.Event()

    def watchdog():
        while not stop.wait(ping):
            if not conn.alive:
                return
            if time.time() - conn.last_rx > timeout:
                conn.close()
                return
            conn.send_ping()

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        conn.recv_loop(dispatch)
    finally:
        stop.set()
        on_close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "PerfBox/0.2"

    @property
    def hub(self):
        return self.server.hub

    def handle(self):
        # A client killed mid-request raises WSAECONNABORTED on Windows;
        # that is normal for a LAN tool and should not spam the console.
        try:
            super().handle()
        except OSError:
            pass

    def log_message(self, fmt, *args):
        if self.path.startswith("/ws"):
            return
        sys.stderr.write("[http] %s\n" % (fmt % args))

    # ---- plain HTTP ---------------------------------------------------------
    def _send(self, data, ctype, status=200, extra=None):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, status=200):
        self._send(json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8", status)

    def _resolve_session(self, q):
        sid = (q.get("session") or [None])[0]
        if sid:
            return sid
        device = (q.get("device") or [""])[0]
        return self.hub.session_for_device(device) or self.hub.session_id

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path
        if p == "/ws":
            return self._upgrade(q)
        if p in STATIC_FILES:
            name, ctype = STATIC_FILES[p]
            try:
                self._send((STATIC / name).read_bytes(), ctype)
            except OSError:
                self._json({"error": "missing static file"}, 404)
            return
        if p == "/api/health":
            self._json({"ok": True, "session": self.hub.session_id,
                        "running": self.hub.running, "version": "0.2",
                        "devices": self.hub.devices_status()})
            return
        if p == "/api/devices":
            self._json({"devices": self.hub.devices_status()})
            return
        if p == "/api/sessions":
            self._json({"sessions": self.hub.store.list_sessions(),
                        "current": self.hub.session_id,
                        "devices": self.hub.devices_status()})
            return
        if p == "/api/labels":
            with self.hub.lock:
                self._json({"labels": dict(self.hub.labels)})
            return
        if p == "/api/history":
            sid = self._resolve_session(q)
            samples, events = self.hub.store.history(sid)
            self._json({"session_id": sid, "samples": samples, "events": events,
                        "errors": self.hub.store.error_items(sid, 2000)})
            return
        if p == "/api/errors":
            sid = self._resolve_session(q)
            self._json({"session_id": sid,
                        "total": self.hub.store.error_total(sid),
                        "summary": self.hub.store.error_summary(sid),
                        "series": self.hub.store.error_rate_series(sid)})
            return
        if p == "/api/version":
            self._json({"hash": agent_hash(), "ts": time.time()})
            return
        if p == "/api/update":
            self._send(update_zip(), "application/zip", 200,
                       {"Content-Disposition": 'attachment; filename="perfbox-agent.zip"'})
            return
        if p == "/api/csv":
            sid = self._resolve_session(q)
            data = "\ufeff" + self.hub.store.export_csv(sid)
            safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(sid)) or "session"
            self._send(data, "text/csv; charset=utf-8", 200,
                       {"Content-Disposition": 'attachment; filename="perfbox_%s.csv"' % safe})
            return
        if p == "/favicon.ico":
            self._send(b"", "image/x-icon", 204)
            return
        self._json({"error": "not found"}, 404)

    # ---- websocket upgrade --------------------------------------------------
    def _upgrade(self, q):
        token = q.get("token", [""])[0]
        if token != self.hub.token:
            self._json({"error": "bad token"}, 401)
            return
        key = self.headers.get("Sec-WebSocket-Key", "")
        if not key or self.headers.get("Upgrade", "").lower() != "websocket":
            self._json({"error": "expected websocket upgrade"}, 400)
            return
        role = q.get("role", ["viewer"])[0]
        response = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Accept: %s\r\n\r\n" % accept_key(key)
        ).encode("ascii")
        self.connection.sendall(response)
        self.close_connection = True
        conn = WSConnection(self.connection, self.rfile, mask=False)
        if role == "agent":
            self.hub.add_agent(conn)
            _pump(conn, lambda msg: self.hub.on_agent_message(conn, msg),
                  lambda: self.hub.remove_agent(conn))
        else:
            self.hub.add_viewer(conn)
            _pump(conn, lambda msg: self.hub.on_viewer_message(conn, msg),
                  lambda: self.hub.remove_viewer(conn))
        conn.alive = False


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, store, token):
        super().__init__(addr, handler)
        self.hub = Hub(store, token)


def _retention_loop(store, days, every=6 * 3600):
    """Strip rows past the retention window on a long-running server.

    VACUUM is left to startup only: freed pages go straight to SQLite's
    freelist and are reused by new samples, so the file plateaus instead of
    growing forever. Running a full VACUUM while agents are writing would
    stall their inserts.
    """
    while True:
        time.sleep(every)
        try:
            n = store.purge_older_than(days)
            if n:
                print("[retention] purged %d rows older than %d days" % (n, days))
        except Exception as exc:  # noqa: BLE001 - retention must never kill the server
            print("[retention] failed: %s" % exc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--token", default="perfbox")
    ap.add_argument("--db", default=str(ROOT / "perfbox.db"))
    ap.add_argument("--keep-days", type=int, default=30,
                    help="retention window for samples/errors/events; 0 disables")
    args = ap.parse_args()

    store = Store(args.db)
    store.keep_days = args.keep_days
    purged = store.purge_older_than(args.keep_days)
    if purged:
        store.vacuum()  # startup only: nothing else is writing yet
    if args.keep_days > 0:
        threading.Thread(target=_retention_loop, args=(store, args.keep_days),
                         daemon=True).start()
    srv = Server((args.host, args.port), Handler, store, args.token)
    ip = lan_ip()
    print("PerfBox server listening on %s:%d" % (args.host, args.port))
    print("  dashboard : http://127.0.0.1:%d/?token=%s" % (args.port, args.token))
    print("  agent url : ws://%s:%d/ws?role=agent&token=%s" % (ip, args.port, args.token))
    print("             (put this exact url in config.json on EVERY executor PC)")
    print("  agent code: %s (executors auto-update against this hash)" % agent_hash())
    print("  database  : %s" % args.db)
    print("  retention : %s" % (
        "keep %d days (startup purge removed %d rows)" % (args.keep_days, purged)
        if args.keep_days > 0 else "disabled"))
    print("  firewall  : allow inbound TCP %d on this PC" % args.port)
    print("  devices   : %s" % (", ".join(d["device"] for d in srv.hub.devices_status())
                                  or "none yet (waiting for agents)"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("stopped")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
