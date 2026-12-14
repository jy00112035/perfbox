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
import testapi  # noqa: E402  (test-platform domain; app.py only dispatches)

STATIC = ROOT / "static"

# Access logs keep the path but never the shared token that travels in the
# query string (legacy agent/App channel) -- those lines end up in files.
_REDACT_TOKEN = re.compile(r"(?i)(token=)[^&\s\"']*")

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
        # Peer address of the last agent that said hello for this device. Kept
        # after disconnect so the connection overview can say which machine it
        # was instead of leaving a bare "刚刚还在".
        self.last_remote = ""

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
        self.recorders = set()     # recorder conns (APK on the recording phone)
        self.recorder_station = {} # recorder conn -> station_id
        self.recorder_device = {}  # recorder conn -> device serial
        self.recorder_uid = {}     # recorder conn -> stable recorder id
        self.rec_uid_conn = {}     # stable recorder id -> current conn
        self.devices = {}          # device key -> DeviceState
        self.conn_device = {}      # agent conn -> device key
        self.conn_agent_id = {}    # agent conn -> the agent_id that conn reported
        self.agent_peer = {}       # agent conn -> peer IP the server accepted
        self.conn_paired = {}      # conn -> paired device id (revocable identity)
        self.device_seen = {}      # paired device id -> last persisted last_seen
        self.viewer_focus = {}     # viewer conn -> device key
        self.app_seen = {}         # station id -> last executor-app HTTP request
        self.app_person = {}       # station id -> person id the app last reported
        self._app_seen_write = {}  # station id -> last value persisted
        self.station_beats = {}    # station id -> heartbeat row (online source of truth)
        self._beat_write = {}      # station id -> last heartbeat value persisted
        self.rec_seen = {}         # "s:<station>" / "d:<device>" / "u:<uid>" -> last ws activity
        self._rec_write = {}       # "u:<uid>" -> last persisted last_seen
        self.primary = ""          # default device for HTTP APIs / new viewers
        # Stage 5: devices allowed to capture run logs. Empty (the default)
        # means the feature is completely off and no log_* frame is ever sent.
        self.log_devices = set()
        # Storage warnings only: these numbers never delete anything. They are
        # the old automatic-deletion quotas, reused as "export then delete by
        # hand" lines shown on the dashboard.
        self.warn_video_bytes = 300 * 1024 ** 3
        self.warn_log_bytes = 30 * 1024 ** 3
        self.warn_free_bytes = 10 * 1024 ** 3
        # 存储页展示用的实际清理参数（--keep-days 等），main() 启动时注入。
        self.keep_days = 0
        self.artifact_days = 0
        self.artifact_gb = 0
        self.log_days = 0
        self.log_gb = 0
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
        try:
            loaded_seen = self.store.station_app_seen()
        except Exception:
            loaded_seen = {}
        self.app_seen = {int(k): float(v) for k, v in loaded_seen.items()}
        try:
            loaded_people = self.store.station_app_people()
        except Exception:
            loaded_people = {}
        self.app_person = {int(k): int(v) for k, v in loaded_people.items()}
        try:
            loaded_beats = self.store.station_heartbeats()
        except Exception:
            loaded_beats = {}
        self.station_beats = {int(k): dict(v) for k, v in loaded_beats.items()}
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

    def device_state(self, device):
        with self.lock:
            return self.devices.get(device) if device else None

    def send_agent(self, device, payload):
        """Send one frame to the agent connection owning `device`.

        Returns False when nobody is connected; never raises into the caller
        (run logs are best effort and must not fail a run).
        """
        with self.lock:
            st = self.devices.get(device) if device else None
            conn = st.conn if st else None
            if conn is None:
                return False
            try:
                conn.send_json(payload)
                return True
            except OSError:
                return False
            except Exception:  # noqa: BLE001 - broken frame must not break runs
                return False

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
    def new_session(self, st, pkg=None, case_run_id=""):
        with self.lock:
            sid = new_session_id()
            if pkg and valid_pkg(pkg):
                st.pkg = pkg
            self.store.create_session(sid, st.device, st.pkg, st.agent_id,
                                      case_run_id=case_run_id)
            st.session_id = sid
            st.running = True
            st.recent.clear()
            st.events.clear()
            conn = st.conn
            msg = {"type": "session", "session_id": sid, "running": True,
                   "pkg": st.pkg, "device": st.device,
                   "case_run_id": case_run_id, "server_time": time.time()}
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

    def add_agent(self, conn, remote=""):
        with self.lock:
            self.agents.add(conn)
            if remote:
                self.agent_peer[conn] = str(remote)[:120]
        self.push_status()

    def remove_agent(self, conn):
        with self.lock:
            self.agents.discard(conn)
            self.agent_peer.pop(conn, None)
            self.conn_agent_id.pop(conn, None)
            self.conn_paired.pop(conn, None)
            key = self.conn_device.pop(conn, None)
            st = self.devices.get(key) if key else None
            if st and st.conn is conn:
                st.conn = None
                st.online = False
        self.push_status()

    def bind_paired(self, conn, device, remote=""):
        """Remember which revocable device identity owns this WS connection."""
        did = int((device or {}).get("id") or 0)
        if did <= 0:
            return
        with self.lock:
            self.conn_paired[conn] = did
        testapi.note_device_seen(self, device, remote or "")

    def close_paired_device(self, device_id):
        """Drop every live WS connection belonging to a revoked device now."""
        did = int(device_id or 0)
        victims = []
        with self.lock:
            for conn, owner in list(self.conn_paired.items()):
                if owner == did:
                    victims.append(conn)
                    self.conn_paired.pop(conn, None)
        for conn in victims:
            try:
                conn.close()
            except OSError:
                pass
        return len(victims)

    def _autofill_station_device(self, paired_id, device):
        """工位账号建位时 device 只是占位值；这台采集端 hello 一上报真实
        adb 序列号就回填，管理员从建号到设备就绪全程零手工绑定。"""
        try:
            paired = self.store.paired_device(int(paired_id)) or {}
            sid = int(paired.get("station_id") or 0)
            if sid and self.store.fill_station_device(sid, device):
                self.push_status()
        except Exception:  # noqa: BLE001 - 填不上不影响采集链路
            pass

    def agent_links(self, device):
        """Every agent connection attached to `device` right now.

        A station binds one device, but nothing stops two executors from both
        reporting the same serial (a box reconnecting before the old socket
        times out, or one machine pointed at the wrong phone). The overview
        lists them all instead of pretending there is exactly one.
        """
        with self.lock:
            links = []
            for conn in self.agents:
                if not device or self.conn_device.get(conn) != device:
                    continue
                links.append({"agent_id": self.conn_agent_id.get(conn, ""),
                              "remote": self.agent_peer.get(conn, ""),
                              "online": True})
            if links:
                return links
            st = self.devices.get(device) if device else None
            if st:
                return [{"agent_id": st.agent_id or "",
                         "remote": st.last_remote or "",
                         "online": bool(st.online)}]
            return []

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

    # ---- recorder role (APK running on the recording phone) ----------------
    def add_recorder(self, conn):
        with self.lock:
            self.recorders.add(conn)

    def remove_recorder(self, conn):
        now = time.time()
        with self.lock:
            # Remember when the connection went away: the overview keeps
            # showing "last seen Ns ago" instead of "never".
            self._touch_recorder(conn, now)
            uid = self.recorder_uid.pop(conn, "")
            if uid and self.rec_uid_conn.get(uid) is conn:
                self.rec_uid_conn.pop(uid, None)
            self.conn_paired.pop(conn, None)
            self.recorders.discard(conn)
            self.recorder_station.pop(conn, None)
            self.recorder_device.pop(conn, None)
        if uid:
            try:
                self.store.touch_recorder(uid, now)
            except Exception:
                pass

    def _rec_keys(self, conn):
        keys = []
        uid = self.recorder_uid.get(conn)
        if uid:
            keys.append("u:%s" % uid)
        sid = self.recorder_station.get(conn)
        if sid:
            keys.append("s:%d" % sid)
        dev = self.recorder_device.get(conn)
        if dev:
            keys.append("d:%s" % dev)
        return keys

    def _touch_recorder(self, conn, now=None):
        """Called under self.lock; recorder liveness is WS-only, no heartbeat."""
        now = time.time() if now is None else now
        for key in self._rec_keys(conn):
            self.rec_seen[key] = now
        # Persist at most once every 2 s per recorder so a chatty event stream
        # does not hammer SQLite.
        uid = self.recorder_uid.get(conn)
        if uid and now - float(self._rec_write.get("u:" + uid) or 0) >= 2.0:
            self._rec_write["u:" + uid] = now
            try:
                self.store.touch_recorder(uid, now)
            except Exception:
                pass

    def recorder_last_seen(self, station_id=None, device=""):
        """Epoch of the last WS activity, or 0 when this recorder never connected.
        While the connection is up we report "now" so the UI can say 刚刚还在."""
        with self.lock:
            if self._recorder_conn(station_id, device) is not None:
                return time.time()
            best = 0.0
            if station_id is not None:
                best = max(best, float(self.rec_seen.get("s:%d" % station_id) or 0))
            if device:
                best = max(best, float(self.rec_seen.get("d:%s" % device) or 0))
            return best

    def recorder_last_seen_uid(self, uid):
        with self.lock:
            if uid and self.rec_uid_conn.get(uid) is not None:
                return time.time()
            seen = float(self.rec_seen.get("u:%s" % uid) or 0)
        if not seen and uid:
            row = self.store.get_recorder(uid)
            seen = float(row.get("last_seen") or 0)
        return seen

    # ---- executor app (HTTP polling) ----------------------------------------
    def note_app_seen(self, station_id, ts=None, person_id=None, device="",
                      source="request"):
        """A request that carries a station identity proves the app is alive.

        This always writes a station heartbeat; `source` says whether it was
        the dedicated heartbeat call ("app") or just a normal API request from
        an older build ("request"). person_id, when given, is which tester is
        using the app right now; it is kept as an id (names are resolved at
        read time) and persisted at once so swapping testers shows up
        immediately.
        """
        if not station_id:
            return
        ts = time.time() if ts is None else ts
        persist = False
        person_changed = False
        with self.lock:
            self.app_seen[int(station_id)] = ts
            if person_id is not None:
                person_id = int(person_id)
                if person_id != self.app_person.get(int(station_id), 0):
                    self.app_person[int(station_id)] = person_id
                    person_changed = True
            last = self._app_seen_write.get(int(station_id), 0)
            if person_changed or ts - last >= 2.0:
                self._app_seen_write[int(station_id)] = ts
                persist = True
            person_now = self.app_person.get(int(station_id), 0)
        if persist:
            try:
                self.store.note_station_app_seen(
                    int(station_id), ts,
                    person_id=person_now if person_changed else None)
            except Exception:
                pass
        self.note_station_heartbeat(int(station_id), ts, source=source,
                                    device=device, person_id=person_now)

    def app_person_id(self, station_id):
        with self.lock:
            return int(self.app_person.get(int(station_id)) or 0)

    def note_station_heartbeat(self, station_id, ts=None, source="app",
                               device="", person_id=0):
        """Record one heartbeat. Memory updates on every beat; SQLite follows
        at most every 2 s for request-sourced beats (an old build polls often)
        and immediately for dedicated ones (at most one every 20 s)."""
        sid = int(station_id)
        ts = time.time() if ts is None else ts
        persist = False
        with self.lock:
            row = dict(self.station_beats.get(sid) or {})
            row.update({
                "station_id": sid,
                "last_beat": max(float(row.get("last_beat") or 0), ts),
                "first_beat": float(row.get("first_beat") or ts),
                "beat_count": int(row.get("beat_count") or 0) + 1,
                "source": str(source or "")[:20],
                "device": str(device or "")[:120],
                "person_id": int(person_id or 0),
                "updated_at": ts,
            })
            self.station_beats[sid] = row
            last = self._beat_write.get(sid, 0)
            if source != "request" or ts - last >= 2.0:
                self._beat_write[sid] = ts
                persist = True
        if persist:
            try:
                self.store.note_station_heartbeat(
                    sid, ts, source=source, device=device, person_id=person_id)
            except Exception:
                pass
        return row

    def station_heartbeat(self, station_id):
        """Latest heartbeat row for a station ({} = it never reported one)."""
        with self.lock:
            return dict(self.station_beats.get(int(station_id)) or {})

    def _recorder_conn(self, station_id=None, device=""):
        with self.lock:
            for conn in self.recorders:
                if station_id is not None and \
                        self.recorder_station.get(conn) == station_id:
                    return conn
                if device and self.recorder_device.get(conn) == device:
                    return conn
        return None

    def recorder_online(self, station_id=None, device=""):
        return self._recorder_conn(station_id, device) is not None

    def recorder_online_uid(self, uid):
        if not uid:
            return False
        with self.lock:
            conn = self.rec_uid_conn.get(uid)
            return conn is not None and conn in self.recorders

    def send_recorder(self, station_id, device, payload):
        conn = self._recorder_conn(station_id, device)
        if not conn:
            return False
        return conn.send_json(payload)

    def send_to_recorder(self, uid, payload):
        """Send to exactly one recorder id; unbound recorders rely on this."""
        if not uid:
            return False
        with self.lock:
            conn = self.rec_uid_conn.get(uid)
        if not conn or conn not in self.recorders:
            return False
        return conn.send_json(payload)

    def recorder_info(self, station_id=None):
        """Best recorder for a station: an online one first, then the most
        recently seen bound one. Returns {} when the station has none."""
        rows = self.store.list_recorders(station_id)
        online = {}
        with self.lock:
            for row in rows:
                conn = self.rec_uid_conn.get(row["uid"])
                online[row["uid"]] = conn is not None and conn in self.recorders
        for row in rows:
            if online.get(row["uid"]):
                row["online"] = True
                return row
        if rows:
            rows[0]["online"] = False
            return rows[0]
        return {}

    def on_recorder_message(self, conn, msg):
        kind = msg.get("type")
        if kind == "hello":
            sid = msg.get("station_id")
            try:
                sid = int(sid)
            except (TypeError, ValueError):
                sid = None
            if sid is not None and sid <= 0:
                sid = 0  # 未绑工位 / 可跨工位
            device = str(msg.get("device") or "").strip()[:120]
            model = str(msg.get("model") or "").strip()[:80]
            name = str(msg.get("name") or "").strip()[:80]
            station_name = str(msg.get("station_name") or "").strip()[:80]
            version = str(msg.get("version") or "").strip()[:32]
            try:
                version_code = int(msg.get("version_code") or 0)
            except (TypeError, ValueError):
                version_code = 0
            # 旧 APK 不上报 recorder_id：用工位+设备号拼一个稳定 id，仍可收命令。
            uid = str(msg.get("recorder_id") or "").strip()[:120]
            legacy = not uid
            if legacy:
                uid = "legacy:%d:%s" % (sid or 0, device or ("conn%d" % id(conn)))
            now = time.time()
            try:
                self.store.upsert_recorder(
                    uid, name=name, model=model, station_id=sid or 0,
                    station_name=station_name, device=device, version=version,
                    version_code=version_code, legacy=legacy, seen_at=now)
            except Exception:
                pass
            with self.lock:
                old = self.recorder_uid.get(conn)
                if old and old != uid and self.rec_uid_conn.get(old) is conn:
                    self.rec_uid_conn.pop(old, None)
                # 同一台录制机换连接时顶掉旧连接，命令只发最新那条。
                prev = self.rec_uid_conn.get(uid)
                if prev is not None and prev is not conn:
                    self.recorders.discard(prev)
                    self.recorder_station.pop(prev, None)
                    self.recorder_device.pop(prev, None)
                    self.recorder_uid.pop(prev, None)
                self.recorders.add(conn)
                self.recorder_uid[conn] = uid
                self.rec_uid_conn[uid] = conn
                self.recorder_station[conn] = sid if sid is not None else 0
                if device:
                    self.recorder_device[conn] = device
                self._touch_recorder(conn, now)
            row = self.store.get_recorder(uid) or {}
            conn.send_json({
                "type": "rec_hello_ack",
                "name": row.get("name") or name,
                "recorder_id": uid,
                "legacy": legacy,
                "station_id": sid,
                "device": device,
                "server_time": now,
            })
            if sid:
                self.replay_rec(conn, sid)
            return
        with self.lock:
            self._touch_recorder(conn)
        if kind in ("rec_event", "rec"):
            run_id = str(msg.get("run_id") or "").strip()
            event = str(msg.get("event") or msg.get("action") or "").strip()
            reason = str(msg.get("reason") or "")[:200]
            state = {"started": "started", "stopped": "stopped",
                     "failed": "failed"}.get(event)
            if not run_id or not state:
                return
            run = self.store.get_run(run_id)
            if not run:
                return
            self.store.set_run_rec(run_id, state, reason)
            if state == "started":
                # V1 §3.4 E30：录制端自报工位与注册表不符只告警，不改归属。
                uid = self.recorder_uid.get(conn)
                rec = self.store.get_recorder(uid) if uid else {}
                run_station = int(run.get("station_id") or 0)
                rec_station = int((rec or {}).get("station_id") or 0)
                if uid and run_station and rec_station and \
                        run_station != rec_station and not self.store.has_notify(
                            "ADMIN", "RECORDER_STATION_MISMATCH", run_id):
                    self.store.add_notify(
                        "ADMIN", "", "RECORDER_STATION_MISMATCH",
                        "录制工位不一致",
                        "录制端 %s 注册在 %s，本次录制属于 %s，请核对工位号"
                        % ((rec or {}).get("name") or uid,
                           (rec or {}).get("station_name") or rec_station,
                           (self.store.get_station(run_station) or {}).get("name")
                           or run_station),
                        run_id)
            self.broadcast({"type": "rec_event", "run_id": run_id,
                            "event": event, "reason": reason,
                            "station_id": run.get("station_id")})
            return

    def replay_rec(self, conn, station_id):
        """Re-send unacknowledged commands once the recorder reconnects.

        A finished run whose start was never acknowledged turns into stop:
        the phone may have started recording before the ack was lost. Only
        pending states are replayed, so a stop already acknowledged is never
        sent twice."""
        if station_id is None:
            return
        for run in self.store.pending_rec_runs(station_id):
            if run["rec_state"] == "cancel_pending":
                action = "cancel"
            elif run["status"] != "running":
                action = "stop"
                if run["rec_state"] != "stop_pending":
                    self.store.set_run_rec(run["id"], "stop_pending")
            else:
                action = {"start_pending": "start", "stop_pending": "stop",
                          "cancel_pending": "cancel"}[run["rec_state"]]
            conn.send_json(testapi.rec_command_message(self.store, run, action))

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
                self.conn_agent_id[conn] = st.agent_id
                peer = self.agent_peer.get(conn, "")
                if peer:
                    st.last_remote = peer
                code_hash = str(msg.get("code_hash") or "").strip().lower()
                st.code_hash = code_hash if re.fullmatch(r"[0-9a-f]{6,32}", code_hash) else ""
                pkg_in = str(msg.get("pkg") or "")[:120]
                if pkg_in and valid_pkg(pkg_in):
                    st.pkg = pkg_in
                self._ensure_session(st)
                self.store.bind_session(st.session_id, st.device, st.pkg, st.agent_id)
                self.primary = device
                sid, running, pkg = st.session_id, st.running, st.pkg
                paired_id = self.conn_paired.get(conn)
            if paired_id:
                self._autofill_station_device(paired_id, device)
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
        if kind == "session_stats":
            # One-shot frame-tail summary (P99 / 1% Low) sent when the agent
            # stops a session. Acked like samples so an offline agent can
            # replay it; storage upserts by session+device+pkg, so replays are
            # idempotent.
            seq = msg.get("seq")
            items = msg.get("items")
            if not isinstance(seq, int) or not isinstance(items, list):
                return
            with self.lock:
                device = str(msg.get("device")
                             or self.conn_device.get(conn) or "").strip()
                if not device:
                    device = self._primary_unlocked() or "unknown-device"
                st = self._state(device)
                st.online = True
                st.last_seen = time.time()
                sid = str(msg.get("session") or "")[:64] or st.session_id
            for item in items:
                if isinstance(item, dict):
                    self.store.set_session_stats(sid, device, item)
            conn.send_json({"type": "ack", "seq": seq, "session": sid})
            return
        if kind == "log_event":
            # Stage 5 lifecycle reports; validation lives in testapi and an
            # invalid event is ignored without affecting the sampling channel.
            try:
                testapi.handle_log_event(self, msg)
            except Exception:  # noqa: BLE001
                pass
            return
        if kind == "status":
            with self.lock:
                key = self.conn_device.get(conn, "")
                st = self.devices.get(key)
                if st:
                    st.last_seen = time.time()
                    if msg.get("agent_id"):
                        st.agent_id = str(msg["agent_id"])[:120]
                        self.conn_agent_id[conn] = st.agent_id
            self.push_status()

    def on_viewer_message(self, conn, msg):
        if msg.get("type") != "command":
            return
        cmd = msg.get("cmd")
        with self.lock:
            device = str(msg.get("device") or self.viewer_focus.get(conn)
                         or self._primary_unlocked() or "")
            st = self._state(device)
            # Control commands need a live device, but `load` only reads
            # history and must work after a restart when no device is online.
            if cmd != "select" and device:
                self._ensure_session(st)
            conn_agent = st.conn
            sid = st.session_id
        if cmd not in ("select", "load") and not device:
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
                            "archived": archived, "keep_days": keep,
                            "video": testapi.session_video(self.store, sid_req)})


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
        # Request lines carry ?token=... for the legacy agent/App channel; the
        # console log is kept on disk and shipped around, so never write it.
        sys.stderr.write("[http] %s\n"
                         % _REDACT_TOKEN.sub(r"\1***", fmt % args))

    # ---- plain HTTP ---------------------------------------------------------
    def _send(self, data, ctype, status=200, extra=None):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            if isinstance(value, (list, tuple)):
                for item in value:   # e.g. two Set-Cookie headers
                    self.send_header(key, item)
            else:
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, obj, status=200, extra=None):
        self._send(json.dumps(obj, ensure_ascii=False),
                   "application/json; charset=utf-8", status, extra)

    def _resolve_session(self, q):
        sid = (q.get("session") or [None])[0]
        if sid:
            return sid
        device = (q.get("device") or [""])[0]
        return self.hub.session_for_device(device) or self.hub.session_id

    def _maybe_test(self, method, path, query):
        """All /api/test/*, /api/auth/*, /api/device/*, /api/public/* and the
        management / public pages live in testapi.py."""
        if path.startswith("/api/test/") or path.startswith("/api/auth/") \
                or path.startswith("/api/device/") \
                or path.startswith("/api/public/") \
                or path in ("/test.html", "/test.js", "/login.html", "/login.js",
                            "/download", "/download.html", "/download.js",
                            "/pair.html", "/pair.js", "/help.html", "/help.js",
                            "/sidebar.css", "/sidebar.js") \
                or path.startswith("/help/"):
            testapi.handle(self, method, path, query)
            return True
        return False

    def _require_auth(self, q):
        """Session cookie / bearer / legacy shared token; 401 when none match."""
        principal = testapi.authenticate(self, q)
        if not principal:
            self._json({"error": "auth_required", "message": "请先登录"}, 401)
        return principal

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path
        if self._maybe_test("GET", p, q):
            return
        if p == "/ws":
            return self._upgrade(q)
        if p in STATIC_FILES:
            name, ctype = STATIC_FILES[p]
            try:
                self._send((STATIC / name).read_bytes(), ctype)
            except OSError:
                self._json({"error": "missing static file"}, 404)
            return
        # Legacy dashboard APIs. They used to be world-readable to anyone who
        # could reach the port; now they accept the session cookie, a bearer
        # token, or the shared token the agent/GUI/App still sends.
        # /api/version + /api/update stay open on purpose: executors that are
        # still running the old code call them without a token, and locking
        # them would block the very update that teaches them to send one.
        if p in ("/api/health", "/api/devices", "/api/sessions", "/api/labels",
                 "/api/history", "/api/errors", "/api/csv"):
            if not self._require_auth(q):
                return
        if p == "/api/health":
            self._json({"ok": True, "session": self.hub.session_id,
                        "running": self.hub.running, "version": "0.2",
                        "devices": self.hub.devices_status(),
                        "run_log": {
                            "devices": sorted(getattr(self.hub, "log_devices", ())),
                            "full": bool(getattr(self.hub, "log_full", False)),
                            "max_total_mb": int(getattr(
                                self.hub, "log_max_total_bytes", 0)) // (1024 * 1024)}})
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
                        "errors": self.hub.store.error_items(sid, 2000),
                        "video": testapi.session_video(self.hub.store, sid)})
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

    # ---- test platform (handled by server/testapi.py) -----------------------
    def do_HEAD(self):
        """HEAD stays available for media players/proxies probing /api/test/video."""
        u = urlparse(self.path)
        if not self._maybe_test("HEAD", u.path, parse_qs(u.query)):
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        if not self._maybe_test("POST", u.path, parse_qs(u.query)):
            self._json({"error": "not found"}, 404)

    def do_PUT(self):
        u = urlparse(self.path)
        if not self._maybe_test("PUT", u.path, parse_qs(u.query)):
            self._json({"error": "not found"}, 404)

    def do_DELETE(self):
        u = urlparse(self.path)
        if not self._maybe_test("DELETE", u.path, parse_qs(u.query)):
            self._json({"error": "not found"}, 404)

    # ---- websocket upgrade --------------------------------------------------
    def _upgrade(self, q):
        role = q.get("role", ["viewer"])[0]
        token = q.get("token", [""])[0]
        # A paired device holds its own long-lived token; revoking it drops the
        # identity wherever it is used, without rotating the shared token.
        paired = testapi.device_from_token(self.hub, token) if role != "viewer" else {}
        authorized = token == self.hub.token or bool(paired)
        # Browsers cannot set headers on the WS handshake but do send cookies.
        # Only viewers may use a session cookie: agents/recorders are services
        # and must present the shared token.
        if not authorized and role == "viewer":
            authorized = bool(testapi.authenticate(self, q, allow_legacy=False))
        if not authorized:
            self._json({"error": "bad token"}, 401)
            return
        key = self.headers.get("Sec-WebSocket-Key", "")
        if not key or self.headers.get("Upgrade", "").lower() != "websocket":
            self._json({"error": "expected websocket upgrade"}, 400)
            return
        response = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Accept: %s\r\n\r\n" % accept_key(key)
        ).encode("ascii")
        self.connection.sendall(response)
        self.close_connection = True
        conn = WSConnection(self.connection, self.rfile, mask=False)
        remote = str(self.client_address[0]) if self.client_address else ""
        if role == "agent":
            self.hub.add_agent(conn, remote=remote)
            if paired:
                self.hub.bind_paired(conn, paired, remote)
            _pump(conn, lambda msg: self.hub.on_agent_message(conn, msg),
                  lambda: self.hub.remove_agent(conn))
        elif role == "recorder":
            self.hub.add_recorder(conn)
            if paired:
                self.hub.bind_paired(conn, paired, remote)
            _pump(conn, lambda msg: self.hub.on_recorder_message(conn, msg),
                  lambda: self.hub.remove_recorder(conn))
        else:
            self.hub.add_viewer(conn)
            _pump(conn, lambda msg: self.hub.on_viewer_message(conn, msg),
                  lambda: self.hub.remove_viewer(conn))
        conn.alive = False


def _port_listening(host, port):
    """True when something already accepts connections on this port.

    Windows SO_REUSEADDR lets a second server bind the same port and then
    receive a random share of requests, which looks like data loss. Probe
    before touching the database so a second instance exits loudly instead
    of silently coexisting.
    """
    if port <= 0:
        return False
    targets = ["127.0.0.1"]
    if host and host not in ("0.0.0.0", "127.0.0.1", "localhost"):
        targets.append(host)
    for target in targets:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            if sock.connect_ex((target, port)) == 0:
                return True
    return False


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, handler, store, token):
        super().__init__(addr, handler)
        self.hub = Hub(store, token)


def _retention_policy(days, gb):
    """Print-friendly summary of the flags actually in effect (0 = disabled)."""
    bits = []
    if days and float(days) > 0:
        bits.append("keep %g days" % float(days))
    if gb and float(gb) > 0:
        bits.append("cap %g GB" % float(gb))
    return ", ".join(bits) if bits else "OFF"


def _retention_loop(store, days, artifact_days=0, artifact_gb=0,
                    log_days=0, log_gb=0, every=6 * 3600):
    """Strip rows past the retention window on a long-running server.

    VACUUM is left to startup only: freed pages go straight to SQLite's
    freelist and are reused by new samples, so the file plateaus instead of
    growing forever. Running a full VACUUM while agents are writing would
    stall their inserts.

    Artifacts (test videos) get their own double cap: age first, then total
    size oldest-first; the DB row keeps its history and marks video expired.
    """
    while True:
        time.sleep(every)
        try:
            n = store.purge_older_than(days)
            if n:
                print("[retention] purged %d rows older than %d days" % (n, days))
        except Exception as exc:  # noqa: BLE001 - retention must never kill the server
            print("[retention] failed: %s" % exc)
        try:
            gone = testapi.purge_artifacts(store, artifact_days, artifact_gb)
            if gone["removed"] or gone["parts_removed"]:
                print("[retention] artifacts: %d videos, %d .part leftovers, "
                      "%.1f MB freed" % (len(gone["removed"]), gone["parts_removed"],
                                         gone["freed_bytes"] / 1048576.0))
        except Exception as exc:  # noqa: BLE001
            print("[retention] artifact cleanup failed: %s" % exc)
        try:
            gone = testapi.purge_logs(store, log_days, log_gb)
            if gone["removed"] or gone["parts_removed"]:
                print("[retention] logs: %d segments, %d .part leftovers, "
                      "%.1f MB freed" % (len(gone["removed"]), gone["parts_removed"],
                                         gone["freed_bytes"] / 1048576.0))
        except Exception as exc:  # noqa: BLE001
            print("[retention] log cleanup failed: %s" % exc)


def _workstation_patrol_loop(store, every=10.0):
    """V1 工位会话巡检：离线判定、宽限到期、申请超时、绑定码过期。

    幂等，允许重复执行；单次批量上限由 patrol_workstation_sessions 控制。
    """
    while True:
        time.sleep(every)
        try:
            closed = testapi.patrol_workstation_sessions(store)
            if closed:
                print("[workstation] auto-released %d stale session(s)"
                      % len(closed))
        except Exception as exc:  # noqa: BLE001 - 巡检绝不能杀服务
            print("[workstation] patrol failed: %s" % exc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--token", default="perfbox")
    ap.add_argument("--db", default=str(ROOT / "perfbox.db"))
    ap.add_argument("--keep-days", type=int, default=30,
                    help="delete samples/errors/events older than N days at startup "
                         "and every 6 h; default 30, 0 keeps them forever")
    ap.add_argument("--artifact-days", type=float, default=14,
                    help="按采集时间清理 fail 录像的天数，默认 14；0 关闭")
    ap.add_argument("--artifact-gb", type=float, default=80,
                    help="delete oldest test videos above N GB; default 80, "
                         "0 disables automatic deletion")
    ap.add_argument("--run-logcat-devices", default="*",
                    help="comma-separated devices allowed to capture run logs; "
                         "'*' (default here) means all devices")
    ap.add_argument("--log-days", type=float, default=14,
                    help="按采集时间清理 fail 运行日志的天数，默认 14；0 关闭")
    ap.add_argument("--log-gb", type=float, default=20,
                    help="delete oldest run logs above N GB; default 20, "
                         "0 disables automatic deletion")
    ap.add_argument("--warn-video-gb", type=float, default=300,
                    help="warn on the dashboard when test videos exceed this size "
                         "(warning only, nothing is deleted)")
    ap.add_argument("--warn-log-gb", type=float, default=30,
                    help="warn when run logs exceed this size (warning only)")
    ap.add_argument("--warn-disk-free-gb", type=float, default=10,
                    help="warn when the disk holding server/artifacts has less free "
                         "space than this (warning only)")
    ap.add_argument("--log-max-mb", type=int, default=50,
                    help="max size of one uploaded log segment in MB")
    ap.add_argument("--log-full", action="store_true", default=True,
                    help="capture ALL processes and levels (-b all '*:V'); "
                         "logs are only kept for failed runs (default on)")
    ap.add_argument("--log-filtered", dest="log_full", action="store_false",
                    help="opt out of full capture: target app + system I+ only")
    ap.add_argument("--log-max-total-mb", type=int, default=2048,
                    help="local spool cap per run in MB (0 = unlimited); "
                         "oldest segments are dropped first (default 2048)")
    ap.add_argument("--apk-dir", default="",
                    help="where app install packages + index.json live "
                         "(default server/apks, or PERFBOX_APKS; never touched "
                         "by artifact retention)")
    ap.add_argument("--init-admin", action="store_true",
                    help="create the first administrator account if none exists, "
                         "then exit (safe to run repeatedly)")
    ap.add_argument("--init-admin-password", default="",
                    help="initial password for --init-admin; empty prints a "
                         "generated one once (user must change it at first login)")
    ap.add_argument("--admin-username", default="admin")
    ap.add_argument("--admin-name", default="管理员")
    args = ap.parse_args()

    store = Store(args.db)
    if not args.init_admin and _port_listening(args.host, args.port):
        sys.stderr.write(
            "PerfBox: cannot start, port %d already has a listener on this "
            "machine.\nAnother PerfBox instance (or another program) is using "
            "it; two servers on one port would silently split requests.\n"
            % args.port)
        sys.stderr.flush()
        raise SystemExit(2)

    if args.init_admin:
        outcome = testapi.bootstrap_admin(
            store, args.admin_username, args.init_admin_password, args.admin_name)
        if outcome.get("error"):
            print("[init-admin] failed: %s" % outcome["error"])
            raise SystemExit(1)
        if outcome.get("created"):
            print("[init-admin] created %s / %s (must change password on first login)"
                  % (outcome["username"], outcome["password"]))
        else:
            print("[init-admin] account %s already exists, nothing changed"
                  % outcome.get("username", args.admin_username))
        return
    if args.apk_dir:
        testapi.APK_DIR = Path(args.apk_dir)
    testapi.LOG_MAX_UPLOAD = max(1, args.log_max_mb) * 1024 * 1024
    log_devices = {d.strip() for d in args.run_logcat_devices.split(",") if d.strip()}
    store.keep_days = args.keep_days
    purged = store.purge_older_than(args.keep_days)
    if purged:
        store.vacuum()  # startup only: nothing else is writing yet
    gone = testapi.purge_artifacts(store, args.artifact_days, args.artifact_gb)
    if gone["removed"] or gone["parts_removed"]:
        print("[retention] startup artifacts: %d videos, %d .part leftovers"
              % (len(gone["removed"]), gone["parts_removed"]))
    for rid in store.stale_pending_logs(24):
        store.set_run_log_state(rid, "failed", "upload_lost")
    if args.keep_days > 0 or args.artifact_days > 0 or args.artifact_gb > 0 \
            or args.log_days > 0 or args.log_gb > 0:
        threading.Thread(target=_retention_loop,
                         args=(store, args.keep_days, args.artifact_days,
                               args.artifact_gb, args.log_days, args.log_gb),
                         daemon=True).start()
    srv = Server((args.host, args.port), Handler, store, args.token)
    threading.Thread(target=_workstation_patrol_loop, args=(store,),
                     daemon=True).start()
    srv.hub.log_devices = log_devices
    srv.hub.log_full = bool(args.log_full)
    srv.hub.log_max_total_bytes = max(0, int(args.log_max_total_mb)) * 1024 * 1024
    srv.hub.warn_video_bytes = max(0.0, args.warn_video_gb) * 1024 ** 3
    srv.hub.warn_log_bytes = max(0.0, args.warn_log_gb) * 1024 ** 3
    srv.hub.warn_free_bytes = max(0.0, args.warn_disk_free_gb) * 1024 ** 3
    # 存储页要按实际参数显示清理状态，别再把「自动清理关闭」写死。
    srv.hub.keep_days = max(0, int(args.keep_days))
    srv.hub.artifact_days = max(0.0, float(args.artifact_days))
    srv.hub.artifact_gb = max(0.0, float(args.artifact_gb))
    srv.hub.log_days = max(0.0, float(args.log_days))
    srv.hub.log_gb = max(0.0, float(args.log_gb))
    print("[retention] effective: points %s; videos %s; run logs %s"
          % (_retention_policy(args.keep_days, 0),
             _retention_policy(args.artifact_days, args.artifact_gb),
             _retention_policy(args.log_days, args.log_gb)))
    ip = lan_ip()
    print("PerfBox server listening on %s:%d" % (args.host, args.port))
    # The banner is pasted into chats and tickets, so it shows <token> as a
    # placeholder instead of the real secret.
    print("  dashboard : http://127.0.0.1:%d/?token=<token>" % args.port)
    print("  test page : http://127.0.0.1:%d/login.html" % args.port)
    print("  agent url : ws://%s:%d/ws?role=agent&token=<token>" % (ip, args.port))
    print("             (put this exact url in config.json on EVERY executor PC;"
          " behind TLS use wss:// and no port)")
    print("  token     : the --token value (or the one in agent/config.json)")
    print("  agent code: %s (executors auto-update against this hash)" % agent_hash())
    print("  database  : %s" % args.db)
    print("  retention : %s" % (
        "keep %d days (startup purge removed %d rows)" % (args.keep_days, purged)
        if args.keep_days > 0 else "auto-delete OFF (samples kept forever)"))
    print("  artifacts : %s (auto-delete %s, %d MB per upload)" % (
        testapi.ARTIFACTS,
        ("days %.0f, cap %.0f GB" % (args.artifact_days, args.artifact_gb))
        if args.artifact_days > 0 or args.artifact_gb > 0 else "OFF",
        testapi.MAX_UPLOAD // (1024 * 1024)))
    print("  warn at   : videos %.0f GB, run logs %.0f GB, disk free %.0f GB "
          "(warning only)" % (args.warn_video_gb, args.warn_log_gb,
                              args.warn_disk_free_gb))
    print("  apks      : %s (app auto-update, no retention)" % testapi.APK_DIR)
    print("  run logs  : %s" % (
        ("on for %s -> %s (%s, auto-delete %s, %d MB per segment)"
         % (", ".join(sorted(log_devices)), testapi.LOG_DIR,
            ("FULL all-process/all-level, local cap %d MB" % args.log_max_total_mb)
            if args.log_full else "filtered (target app + system I+)",
            ("days %.0f, cap %.0f GB" % (args.log_days, args.log_gb))
            if args.log_days > 0 or args.log_gb > 0 else "OFF",
            testapi.LOG_MAX_UPLOAD // (1024 * 1024)))
        if log_devices else "disabled (--run-logcat-devices is empty)"))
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
