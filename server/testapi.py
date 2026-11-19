"""Test-platform HTTP domain: /api/test/*, /test.html, /test.js.

Stage 1 of the test-platform plan. Kept out of app.py on purpose -- app.py only
dispatches by prefix so it does not keep growing. Standard library only:
multipart parsing, Range serving and pagination are handwritten.

Storage lives in storage.Store (same RLock as the sample writers). The Hub is
reached through handler.server.hub; stage 1 never starts a perf session, it
only leaves the fields (runs.session_id / runs.pkg) for stage 3 to fill.
"""

import json
import os
import re
import shutil
import sqlite3
import sys
import time
import traceback
import uuid
import caseimport
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
# Videos stay outside SQLite; PERFBOX_ARTIFACTS lets the selftest point a
# throwaway instance at its own temp dir instead of the real library.
ARTIFACTS = Path(os.environ.get("PERFBOX_ARTIFACTS") or (ROOT / "artifacts"))
# APKs live outside artifacts on purpose: purge_artifacts() rewrites the *.mp4
# library, an install package must never be swept by retention. `--apk-dir`
# in app.py overrides this after import; the env var keeps selftest isolated.
APK_DIR = Path(os.environ.get("PERFBOX_APKS") or (ROOT / "apks"))
# Run logs (stage 5, optional) live outside SQLite in their own directory with
# their own quota; PERFBOX_LOGS keeps the selftest away from the real library.
LOG_DIR = Path(os.environ.get("PERFBOX_LOGS") or (ROOT / "logs"))
LOG_MAX_UPLOAD = 50 * 1024 * 1024   # --log-max-mb
LOG_SEGMENT_SECONDS = 900           # 15-minute slices, agent-timed from log_start
LOG_PART_TTL = 24 * 3600            # leftover *.part is a failed upload
LOG_FILE_RE = re.compile(
    r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}(?:-[0-9]{2})?\.log\.gz$")
LOG_FAIL_REASONS = ("app_not_running", "logcat_unavailable", "pkg_unknown",
                    "agent_offline", "upload_lost", "segment_too_large")
APP_NAMES = ("executor", "recorder")
APK_FILE_RE = re.compile(r"^[a-z]+-\d+-\d+\.\d+\.\d+\.apk$")
APK_TYPE = "application/vnd.android.package-archive"

MAX_UPLOAD = 500 * 1024 * 1024      # single-file cap, --artifact-max-mb
PART_TTL = 24 * 3600                # leftover *.part is a failed upload
VIDEO_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}(?:-[0-9]{2})?\.mp4$")
RUN_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")
RESULT_STATUSES = ("pass", "fail", "skip", "blocked")
LOG_STATES = ("none", "pending", "uploaded", "partial", "failed",
              "expired", "deleted", "discarded")
VIDEO_STATES = ("none", "pending", "uploaded", "expired", "deleted")
MAX_JSON_BODY = 1024 * 1024
MAX_IMPORT = 5 * 1024 * 1024          # Excel/CSV import cap (design §7)

# Connection overview. The executor app only talks HTTP, so its liveness comes
# from a persisted heartbeat record (`station_heartbeats`), not from guessing
# at request recency; agent/recorder are judged by their WS connection alone.
APP_ONLINE_SECONDS = 60
# How far back a device may have appeared and still be offered for binding.
# Older entries (retired boxes, old Wi-Fi adb addresses) are history only.
RECENT_DEVICE_SECONDS = 7 * 86400
APP_HEARTBEAT_PATH = "/api/test/stations/heartbeat"
APP_STATION_HEADER = "X-PerfBox-Station"
APP_DEVICE_HEADER = "X-PerfBox-Device"
APP_PERSON_HEADER = "X-PerfBox-Person"


class ApiError(Exception):
    def __init__(self, status, code, message=""):
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code


# ---- small helpers --------------------------------------------------------
def new_run_id():
    """Same shape as session ids: sortable prefix + 4 hex chars."""
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def _json_body(handler):
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        raise ApiError(400, "bad_content_length")
    if length <= 0:
        raise ApiError(400, "empty_body")
    if length > MAX_JSON_BODY:
        raise ApiError(413, "body_too_large")
    raw = handler.rfile.read(length)
    if len(raw) < length:
        raise ApiError(400, "bad_body")
    handler._testapi_body_read = True
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "bad_json")
    if not isinstance(data, dict):
        raise ApiError(400, "bad_json", "expected a JSON object")
    return data


def _q(query, name, default=""):
    value = query.get(name)
    return value[0] if value else default


def _int_field(value, name, minimum=None, maximum=None):
    try:
        out = int(value)
    except (TypeError, ValueError):
        raise ApiError(400, "%s_invalid" % name, "%s must be an integer" % name)
    if minimum is not None and out < minimum:
        raise ApiError(400, "%s_invalid" % name, "%s must be >= %d" % (name, minimum))
    if maximum is not None and out > maximum:
        raise ApiError(400, "%s_invalid" % name, "%s must be <= %d" % (name, maximum))
    return out


def _text(value, limit=500):
    return str(value or "").strip()[:limit]


def _day_range(date_text):
    """Local calendar day -> [start, end) epoch seconds."""
    try:
        day = datetime.strptime(date_text, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise ApiError(400, "date_invalid", "date must be YYYY-MM-DD")
    start = time.mktime(day.timetuple())
    return start, start + 86400


def _case_payload(body):
    title = _text(body.get("title"), 200)
    if not title:
        raise ApiError(400, "title_required")
    steps = body.get("steps")
    if not isinstance(steps, list):
        raise ApiError(400, "steps_required", "steps must be a JSON array")
    steps = [_text(s, 500) for s in steps if _text(s, 500)]
    if not steps:
        raise ApiError(400, "steps_required")
    if len(steps) > 100:
        raise ApiError(400, "too_many_steps", "at most 100 steps")
    priority = body.get("priority", 2)
    try:
        priority = int(priority)
    except (TypeError, ValueError):
        priority = 2
    if priority not in (1, 2, 3):
        priority = 2
    case_no = _text(body.get("case_no"), 64)
    project_id = _int_field(body.get("project_id") or 0, "project_id", 0)
    version_id = _int_field(body.get("version_id") or 0, "version_id", 0)
    return {
        "suite": _text(body.get("suite"), 100),
        "title": title,
        "precondition": str(body.get("precondition") or "")[:2000],
        "steps": json.dumps(steps, ensure_ascii=False),
        "expected": str(body.get("expected") or "")[:2000],
        "priority": priority,
        "case_no": case_no,
        "project_id": project_id,
        "version_id": version_id,
        "case_type": _text(body.get("case_type"), 20),
        "case_type_raw": _text(body.get("case_type_raw"), 100),
        "module_l1": _text(body.get("module_l1"), 64),
        "module_l2": _text(body.get("module_l2"), 64),
        "module_l3": _text(body.get("module_l3"), 64),
        "test_item": _text(body.get("test_item"), 200),
        "design_method": _text(body.get("design_method"), 100),
        "coverage": str(body.get("coverage") or "")[:2000],
        "body_action": str(body.get("body_action") or "")[:2000],
        "test_data": str(body.get("test_data") or "")[:2000],
        "overlap_refs": _text(body.get("overlap_refs"), 500),
        "requirement_ref": _text(body.get("requirement_ref"), 500),
    }


def _case_out(row):
    out = dict(row)
    try:
        steps = json.loads(out.get("steps") or "[]")
    except ValueError:
        steps = []
    out["steps"] = steps if isinstance(steps, list) else []
    return out


def _online_devices(hub):
    """Device ids whose executor agent is connected right now."""
    return [d["device"] for d in hub.devices_status() if d.get("agent_online")]


def _require_bindable_device(hub, device):
    """Only a device the agent is connected to *now* may be bound to a station.

    The server remembers every device id it has ever seen, and that history is
    full of retired Wi-Fi adb addresses (e.g. 192.168.20.91:5555). Binding one
    of those produces a station whose lamp is red forever, so both create and
    rebind refuse anything that is not currently online.
    """
    info = {d["device"]: d for d in hub.devices_status()}.get(device)
    if info and info.get("agent_online"):
        return
    if info:
        raise ApiError(400, "device_offline",
                       "设备 %s 现在不在线（采集端刚断开），暂时不能绑定；"
                       "等执行端重新连上、下拉里显示“在线”后再绑。" % device)
    if device in set(hub.store.known_devices()):
        raise ApiError(400, "device_offline",
                       "设备 %s 是历史记录里的旧设备，现在不在线，不能绑定；"
                       "请在下拉里选一台带“在线”的设备。" % device)
    raise ApiError(400, "unknown_device",
                   "服务端没见过设备 %s，请确认执行端的采集已经连上这台设备。" % device)


def _device_rows(hub):
    """Bindable devices first, then devices merely seen lately (offline).

    Only live agents and devices that appeared in the last RECENT_DEVICE_SECONDS
    are listed; long-dead history stays in the database but never shows up here.
    """
    live = {d["device"]: d for d in hub.devices_status()}
    recent = hub.store.recent_device_seen(time.time() - RECENT_DEVICE_SECONDS)
    rows = []
    for device in sorted(set(live) | set(recent)):
        info = live.get(device, {})
        rows.append({"device": device,
                     "agent_online": bool(info.get("agent_online")),
                     "pkg": info.get("pkg", ""),
                     "app_label": info.get("app_label", ""),
                     "agent_id": info.get("agent_id", ""),
                     "last_seen": recent.get(device) or 0})
    rows.sort(key=lambda r: (not r["agent_online"], r["device"]))
    return rows


# ---- multipart streaming parser ------------------------------------------
class MultipartError(Exception):
    pass


class UploadTooLarge(MultipartError):
    pass


class _BodyReader:
    """Bounded reader over handler.rfile that can stream up to a delimiter."""

    def __init__(self, rfile, length, chunk=65536):
        self.rfile = rfile
        self.left = int(length)
        self.buf = b""
        self.chunk = chunk

    def _fill(self, want=None):
        if self.left <= 0:
            return False
        n = min(self.chunk if want is None else max(want, 1), self.left)
        chunk = self.rfile.read(n)
        if not chunk:
            self.left = 0
            return False
        self.left -= len(chunk)
        self.buf += chunk
        return True

    def read_line(self, limit=16384):
        while b"\r\n" not in self.buf:
            if len(self.buf) > limit:
                raise MultipartError("header line too long")
            if not self._fill():
                raise MultipartError("unexpected end of multipart body")
        line, _, self.buf = self.buf.partition(b"\r\n")
        return line

    def read_exact(self, n):
        while len(self.buf) < n:
            if not self._fill(n - len(self.buf)):
                raise MultipartError("unexpected end of multipart body")
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def copy_until(self, delim, sink):
        """Stream bytes up to delim (exclusive) into sink; delim stays consumed."""
        while True:
            idx = self.buf.find(delim)
            if idx >= 0:
                if idx:
                    sink(self.buf[:idx])
                self.buf = self.buf[idx + len(delim):]
                return
            keep = len(delim) - 1
            if len(self.buf) > keep:
                cut = len(self.buf) - keep
                sink(self.buf[:cut])
                self.buf = self.buf[cut:]
            if not self._fill():
                raise MultipartError("unexpected end of part body")


def _cd_param(header, name):
    m = re.search(r'(?:^|;)\s*%s="([^"]*)"' % name, header)
    if not m:
        m = re.search(r"(?:^|;)\s*%s=([^;]+)" % name, header)
    return m.group(1).strip() if m else ""


def parse_multipart(rfile, content_type, content_length, on_part_start):
    """Hand-written streaming parser (cgi is deprecated / gone in 3.13).

    on_part_start(name, filename) must return a sink(bytes); each part body is
    fed to the sink in chunks and never buffered whole in memory.
    """
    m = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type or "")
    if not m:
        raise MultipartError("missing boundary")
    boundary = (m.group(1) or m.group(2)).strip()
    if not boundary:
        raise MultipartError("missing boundary")
    delim = b"--" + boundary.encode("latin1")
    body = _BodyReader(rfile, content_length)
    if body.read_line().strip() != delim:
        raise MultipartError("bad multipart preamble")
    while True:
        headers = {}
        while True:
            line = body.read_line()
            if not line:
                break
            name, _, value = line.partition(b":")
            headers[name.strip().lower().decode("latin1")] = \
                value.strip().decode("latin1")
            if len(headers) > 32:
                raise MultipartError("too many part headers")
        cd = headers.get("content-disposition", "")
        sink = on_part_start(_cd_param(cd, "name"), _cd_param(cd, "filename"))
        body.copy_until(b"\r\n" + delim, sink)
        tail = body.read_exact(2)
        if tail == b"--":
            return
        if tail != b"\r\n":
            raise MultipartError("bad multipart boundary suffix")


# ---- HTTP writes ----------------------------------------------------------
def _error(handler, status, code, message=""):
    handler._json({"error": code, "message": message or code}, status)


def _serve_static(handler, path):
    name = "test.html" if path == "/test.html" else "test.js"
    ctype = ("text/html; charset=utf-8" if name.endswith(".html")
             else "application/javascript; charset=utf-8")
    try:
        handler._send((STATIC / name).read_bytes(), ctype)
    except OSError:
        _error(handler, 404, "missing_static_file")


def _parse_range(header, size):
    """Single byte range -> (start, end) or None (serve 200) / 'invalid'."""
    if not header:
        return None
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not m:
        return None
    first, last = m.group(1), m.group(2)
    if not first and not last:
        return None
    if not first:
        suffix = int(last)
        if suffix <= 0:
            return "invalid"
        return max(0, size - suffix), size - 1
    start = int(first)
    if start >= size:
        return "invalid"
    end = int(last) if last else size - 1
    if end < start:
        return "invalid"
    return start, min(end, size - 1)


def _serve_video(handler, name):
    if not VIDEO_RE.match(name):
        return _error(handler, 404, "video_not_found")
    path = (ARTIFACTS / name)
    try:
        if path.resolve().parent != ARTIFACTS.resolve():
            return _error(handler, 404, "video_not_found")
        size = path.stat().st_size
    except OSError:
        return _error(handler, 404, "video_not_found")
    rng = _parse_range(handler.headers.get("Range"), size)
    if rng == "invalid":
        handler.send_response(416)
        handler.send_header("Content-Range", "bytes */%d" % size)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return
    start, end = rng if rng else (0, size - 1)
    length = max(0, end - start + 1)
    handler.send_response(206 if rng else 200)
    handler.send_header("Content-Type", "video/mp4")
    handler.send_header("Content-Length", str(length))
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Cache-Control", "no-store")
    if rng:
        handler.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
    handler.end_headers()
    if handler.command == "HEAD":
        return
    try:
        with path.open("rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                chunk = fh.read(min(262144, left))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                left -= len(chunk)
    except OSError:
        handler.close_connection = True


# ---- app update (installed executor / recorder packages) -------------------
def _read_manifest(app):
    """Load server/apks/<app>/index.json.

    Returns (manifest, policy). policy is "ok", "no_release" (never published)
    or "degraded" (unreadable/incomplete manifest). Never raises: the client
    contract says any server-side problem must turn into "stay put", so a
    half-broken manifest must not become an update instruction.
    """
    base = APK_DIR / app
    try:
        raw = (base / "index.json").read_text("utf-8")
    except FileNotFoundError:
        return None, "no_release"
    except OSError:
        return None, "degraded"
    try:
        data = json.loads(raw)
    except ValueError:
        return None, "degraded"
    latest = data.get("latest") if isinstance(data, dict) else None
    if not isinstance(latest, dict):
        return None, "no_release"
    try:
        code = int(latest.get("code") or 0)
        size = int(latest.get("size") or 0)
        name = str(latest.get("name") or "")
        filename = str(latest.get("file") or "")
        sha = str(latest.get("sha256") or "").lower()
    except (TypeError, ValueError):
        return None, "degraded"
    if (code <= 0 or size <= 0 or not re.fullmatch(r"\d+\.\d+\.\d+", name)
            or not APK_FILE_RE.match(filename)
            or not filename.startswith(app + "-")
            or not re.fullmatch(r"[0-9a-f]{64}", sha)):
        return None, "degraded"
    try:
        path = base / filename
        if path.resolve().parent != base.resolve() or path.stat().st_size != size:
            return None, "degraded"
    except OSError:
        return None, "degraded"
    return data, "ok"


def _app_version(handler, query):
    app = (_q(query, "app") or "").strip().lower()
    if app not in APP_NAMES:
        return _error(handler, 404, "unknown_app")
    try:
        code = int(_q(query, "code", "0") or 0)
    except ValueError:
        raise ApiError(400, "bad_code")
    if code < 0:
        raise ApiError(400, "bad_code")
    data, policy = _read_manifest(app)
    out = {"app": app, "code": code, "policy": policy,
           "update": False, "mandatory": False, "latest": None,
           "min_supported": {"code": 0}, "url": "", "size": 0,
           "sha256": "", "notes": "", "server_time": int(time.time())}
    if data:
        latest = data["latest"]
        try:
            min_code = int((data.get("min_supported") or {}).get("code") or 0)
        except (TypeError, ValueError):
            min_code = 0
        lcode = int(latest["code"])
        update = lcode > code
        out.update({
            "latest": {"code": lcode, "name": latest["name"],
                       "size": int(latest["size"]),
                       "sha256": str(latest["sha256"]).lower(),
                       "notes": latest.get("notes") or "",
                       "mandatory": bool(latest.get("mandatory")),
                       "published_at": int(latest.get("published_at") or 0)},
            "update": update,
            "mandatory": bool(update and (latest.get("mandatory") or code < min_code)),
            "min_supported": {"code": min_code},
            "url": "/api/test/app/download/%s/%s" % (app, latest["file"]),
            "size": int(latest["size"]),
            "sha256": str(latest["sha256"]).lower(),
            "notes": latest.get("notes") or "",
        })
    handler._json(out)


def _app_download(handler, app, filename):
    if app not in APP_NAMES:
        return _error(handler, 404, "download_not_found")
    name = unquote(filename)
    if not APK_FILE_RE.match(name) or not name.startswith(app + "-"):
        return _error(handler, 404, "download_not_found")
    base = APK_DIR / app
    path = base / name
    try:
        if path.resolve().parent != base.resolve():
            return _error(handler, 404, "download_not_found")
        size = path.stat().st_size
    except OSError:
        return _error(handler, 404, "download_not_found")
    rng = _parse_range(handler.headers.get("Range"), size)
    if rng == "invalid":
        handler.send_response(416)
        handler.send_header("Content-Range", "bytes */%d" % size)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return
    start, end = rng if rng else (0, size - 1)
    length = max(0, end - start + 1)
    handler.send_response(206 if rng else 200)
    handler.send_header("Content-Type", APK_TYPE)
    handler.send_header("Content-Length", str(length))
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Disposition",
                        'attachment; filename="%s"' % name)
    handler.send_header("Cache-Control", "no-store")
    if rng:
        handler.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
    handler.end_headers()
    if handler.command == "HEAD":
        return
    try:
        with path.open("rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                chunk = fh.read(min(262144, left))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                left -= len(chunk)
    except OSError:
        handler.close_connection = True


def _app_report(handler, hub):
    body = _json_body(handler)
    app = str(body.get("app") or "").strip().lower()
    if app not in APP_NAMES:
        raise ApiError(400, "bad_app")
    event = str(body.get("event") or "").strip()[:40]
    if not event:
        raise ApiError(400, "bad_event")
    line = {"ts": int(time.time()), "app": app,
            "code": int(body.get("code") or 0), "event": event,
            "file": str(body.get("file") or "")[:120],
            "detail": str(body.get("detail") or "")[:500],
            "remote": str(handler.client_address[0] if handler.client_address else "")}
    try:
        base = APK_DIR / app
        base.mkdir(parents=True, exist_ok=True)
        with (base / "report.log").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass  # reporting must never fail the caller
    handler._json({"ok": True}, status=202)


# ---- recordings control channel (executor APP -> Server -> recorder APK) ---
REC_STATES = {"start": "start_pending", "stop": "stop_pending",
              "cancel": "cancel_pending"}
REC_ID_INVALID = "recorder_id_invalid"
REC_NOT_FOUND = "recorder_not_found"
REC_OFFLINE = "recorder_offline"
REC_NONE = "no_recorder"


def rec_command_message(store, run, action):
    """One frame serves both formats: `type=rec_start` and `action=start`.

    The recorder APK accepts either the flat `rec_start` message or the
    design-doc `{"type":"rec","action":...}` shape, so every field both
    sides might read is present in the same frame."""
    case = store.get_case(run["case_id"]) or {}
    return {
        "type": "rec_" + action,
        "action": action,
        "run_id": run["id"],
        "case_id": run["case_id"],
        "case_title": case.get("title") or "",
        "station_id": run.get("station_id"),
        "device": run.get("device") or "",
        "pkg": run.get("pkg") or "",
        "server_time": time.time(),
    }


def recorder_command(hub, run, action):
    """Relay start/stop/cancel to the run's recorder APK over WS.

    A run that picked a recorder is sent to that exact connection (recorders
    may be unbound and float between stations). Only legacy rows without a
    uid fall back to the old station/device match.

    The run flow never blocks on the recorder: the command is marked pending
    in the DB and replayed by Hub.replay_rec() when the APK reconnects.
    Returns whether a recorder was online at call time."""
    hub.store.set_run_rec(run["id"], REC_STATES[action])
    msg = rec_command_message(hub.store, run, action)
    uid = str(run.get("recorder_uid") or "")
    if uid:
        return hub.send_to_recorder(uid, msg)
    return hub.send_recorder(run.get("station_id"), run.get("device") or "", msg)


def _recorder_out(hub, row, now=None):
    """Public shape of one recorder (read-time online, names resolved live)."""
    now = time.time() if now is None else now
    uid = row.get("uid") or ""
    online = hub.recorder_online_uid(uid)
    seen = float(row.get("last_seen") or 0)
    if online:
        seen = now
    return {
        "id": uid,
        "name": row.get("name") or "",
        "model": row.get("model") or "",
        "online": online,
        "last_seen_ago_s": (-1 if not seen else max(0, int(now - seen))),
        "station_id": int(row.get("station_id") or 0),
        "station_name": row.get("station_name") or "",
        "legacy": bool(row.get("legacy")),
    }


def _recorder_part(hub, row):
    """recorder{} for run rows; None for old runs that never had one."""
    uid = str((row or {}).get("recorder_uid") or "")
    if not uid:
        return None
    info = hub.store.get_recorder(uid) or {}
    return {"name": info.get("name") or row.get("recorder_name") or "",
            "online": hub.recorder_online_uid(uid)}


def _resolve_recorder(hub, body, person, station):
    """Pick the recorder for one run. Never raises: a bad pick only means
    this run won't record, and the reason is stored on the run."""
    raw = body.get("recorder_id", None)
    if raw is None:
        # Default: this person's last recorder on this station first, then
        # any online recorder bound to the station.
        last_uid = (hub.store.last_recorder_for(person["id"], station["id"]) or {})
        candidates = []
        if last_uid.get("recorder_uid"):
            candidates.append(hub.store.get_recorder(last_uid["recorder_uid"]))
        bound = hub.store.list_recorders(station["id"])
        if bound:
            candidates.append(bound[0])
        found = [row for row in candidates if row]
        for row in found:
            if hub.recorder_online_uid(row["uid"]):
                return row["uid"], row.get("name") or "", True, ""
        if found:
            # Remember the pick even while offline: the pending command is
            # replayed once that recorder reconnects.
            return (found[0]["uid"], found[0].get("name") or "", False,
                    REC_OFFLINE)
        return "", "", False, REC_NONE
    if not isinstance(raw, str):
        return "", "", False, REC_ID_INVALID
    uid = raw.strip()
    if not uid:
        return "", "", False, ""
    row = hub.store.get_recorder(uid)
    if not row:
        return "", "", False, REC_NOT_FOUND
    online = hub.recorder_online_uid(uid)
    return uid, row.get("name") or "", online, ("" if online else REC_OFFLINE)


# ---- handlers: connection overview ---------------------------------------
def _station_id_from_request(handler, hub, query):
    """Executors identify themselves by header; query/device are fallbacks so
    an older build still lights up instead of looking dead."""
    raw = handler.headers.get(APP_STATION_HEADER)
    if raw:
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            pass
    raw = _q(query, "station_id", "")
    if raw:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    device = str(handler.headers.get(APP_DEVICE_HEADER) or "").strip()[:120]
    if device:
        row = hub.store.station_by_device(device)
        if row:
            return row["id"]
    return None


def _person_id_from_request(handler, hub, query):
    """执行 App 上报「哪位测试员在用」：请求头优先，query 兜底，名字一律读时再取。"""
    raw = handler.headers.get(APP_PERSON_HEADER)
    if not raw:
        raw = _q(query, "person_id", "")
    if not raw:
        return None
    try:
        pid = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if pid <= 0 or not hub.store.get_person(pid):
        return None
    return pid


def _note_app_identity(handler, hub, query):
    sid = _station_id_from_request(handler, hub, query)
    if sid:
        device = str(handler.headers.get(APP_DEVICE_HEADER) or "").strip()[:120]
        hub.note_app_seen(sid, person_id=_person_id_from_request(handler, hub, query),
                          device=device, source="request")


def _conn_part(now, online, seen):
    seen = float(seen or 0)
    if online:
        return {"online": True, "last_seen": now, "ago_s": 0, "never": False}
    return {"online": False,
            "last_seen": seen or None,
            "ago_s": int(now - seen) if seen else None,
            "never": not seen}


def _connection_rules():
    return {
        "app_online_seconds": APP_ONLINE_SECONDS,
        "app_basis": "heartbeat",
        "app_heartbeat_path": APP_HEARTBEAT_PATH,
        "agent_basis": "ws",
        "recorder_basis": "ws",
        "app_station_header": APP_STATION_HEADER,
        "app_device_header": APP_DEVICE_HEADER,
        "app_person_header": APP_PERSON_HEADER,
        "note": ("执行 App：%d 秒内有过一次工位心跳算在线（心跳落 station_heartbeats 表，"
                 "来源见每行的 beat_source）；旧版 App 的任意带工位身份请求会记成 "
                 "source=request 的兼容心跳。采集端、录制端：WebSocket 连接在就算在线，"
                 "不看心跳时间。执行 App 被系统冻结或没上报工位身份时，这里会显示离线。"
                 % APP_ONLINE_SECONDS),
    }


def _app_part(hub, now, sid):
    """执行 App 那一路：在线判定只看持久化心跳 + 最近上报的人员（存 id，名字读时再取）。"""
    beat = hub.station_heartbeat(sid)
    seen = float(beat.get("last_beat") or 0)
    part = _conn_part(now, now - seen < APP_ONLINE_SECONDS, seen)
    pid = hub.app_person_id(sid)
    person = hub.store.get_person(pid) if pid else None
    part.update({"person_id": pid,
                 "person_name": (person or {}).get("name") or "",
                 "person_recorded": bool(pid),
                 "beat_source": beat.get("source") or "",
                 "beat_count": int(beat.get("beat_count") or 0)})
    return part


def _station_links(hub, now, station):
    sid = station["id"]
    device = station.get("device") or ""
    agent = hub.device_state(device)
    info = hub.recorder_info(sid)
    rec = _conn_part(now, bool(info.get("online")),
                     hub.recorder_last_seen_uid(info.get("uid")) if info else 0)
    rec.update({"uid": info.get("uid") or "",
                "name": info.get("name") or "",
                "model": info.get("model") or "",
                "station_name": info.get("station_name") or ""})
    agent_part = _conn_part(now, bool(agent and agent.online),
                            agent.last_seen if agent else 0)
    # 机器名/IP：优先用每条连接自己上报的 agent_id，配上服务端看到的来源 IP；
    # 同一个设备有多条连接时全部列出，不挑一条装作唯一。
    links = hub.agent_links(device)
    online_link = next((l for l in links if l.get("online")), links[0] if links else {})
    agent_part.update({"agent_id": online_link.get("agent_id") or "",
                       "remote": online_link.get("remote") or "",
                       "links": links})
    return {
        "agent": agent_part,
        "app": _app_part(hub, now, sid),
        "recorder": rec,
    }


def _list_recorders(handler, hub, query):
    online_only = _q(query, "online", "") not in ("", "0", "false", "no")
    station_text = _q(query, "station_id", "")
    station_id = _int_field(station_text, "station_id", 0) if station_text else None
    now = time.time()
    rows = []
    for row in hub.store.list_recorders(station_id):
        item = _recorder_out(hub, row, now)
        if online_only and not item["online"]:
            continue
        rows.append(item)
    handler._json({"recorders": rows})


def _rename_recorder(handler, hub, uid):
    body = _json_body(handler)
    name = _text(body.get("name"), 80)
    if not name:
        raise ApiError(400, "name_required")
    if not hub.store.rename_recorder(uid, name):
        raise ApiError(404, "recorder_not_found")
    handler._json(_recorder_out(hub, hub.store.get_recorder(uid)))


def _connections(handler, hub):
    now = time.time()
    rows = []
    for st in hub.store.list_stations():
        row = {"station_id": st["id"], "name": st.get("name") or "",
               "device": st.get("device") or ""}
        row.update(_station_links(hub, now, st))
        rows.append(row)
    handler._json({"now": now, "rules": _connection_rules(), "rows": rows})


def _home_run(run):
    return {
        "run_id": run.get("id"),
        "case_title": run.get("case_title") or "",
        "case_no": run.get("case_no") or "",
        "person_name": run.get("person_name") or "",
        "started_at": run.get("started_at"),
        "session_id": run.get("session_id") or "",
        "video": run.get("video") or "",
        "rec_status": run.get("rec_state") or "",
    }


def _home_latest(run):
    return {
        "run_id": run.get("id"),
        "case_title": run.get("case_title") or "",
        "person_name": run.get("person_name") or "",
        "status": run.get("status") or "",
        "ended_at": run.get("ended_at"),
        "session_id": run.get("session_id") or "",
        "video": run.get("video") or "",
        "video_state": run.get("video_state") or "none",
    }


HOME_STATE_TEXT = {"idle": "空闲", "running": "正在跑", "recording": "在录但没在采集",
                   "offline": "掉线", "error": "最近一次异常"}


def _home(handler, hub):
    """车间地图：一台工位一个方块的数据源。"""
    now = time.time()
    day_start, day_end = _day_range(time.strftime("%Y-%m-%d"))
    running = {r["station_id"]: r for r in hub.store.running_runs()}
    latest = {r["station_id"]: r for r in hub.store.latest_runs_by_station()}
    rows = []
    for st in hub.store.list_stations():
        sid = st["id"]
        links = _station_links(hub, now, st)
        run = running.get(sid)
        last = latest.get(sid)
        if run:
            # 在跑：采集端在=蓝；只剩录制端在=橙（录到了但没数据）；都不在=红
            if links["agent"]["online"]:
                state = "running"
            elif links["recorder"]["online"]:
                state = "recording"
            else:
                state = "offline"
        elif not links["agent"]["online"]:
            state = "offline"
        elif last and last.get("status") == "error":
            state = "error"
        else:
            state = "idle"
        seen = [p["last_seen"] or 0 for p in links.values()]
        rec = links["recorder"]
        rows.append({
            "station_id": sid,
            "name": st.get("name") or "",
            "device": st.get("device") or "",
            "state": state,
            "state_text": HOME_STATE_TEXT[state],
            "agent": links["agent"],
            "app": links["app"],
            "recorder": links["recorder"],
            "recorder_name": rec.get("name") or "",
            "recorder_model": rec.get("model") or "",
            "recorder_station_name": rec.get("station_name") or "",
            "run": _home_run(run) if run else None,
            "latest": _home_latest(last) if last else None,
            "last_activity": max(seen) or None,
        })
    handler._json({"now": now, "today": hub.store.today_counts(day_start, day_end),
                   "rules": _connection_rules(), "stations": rows,
                   "online_devices": _online_devices(hub)})


# ---- handlers: persons / stations ----------------------------------------
def _list_persons(handler, hub, query):
    active = _q(query, "active", "")
    active = None if active == "" else active not in ("0", "false")
    handler._json({"persons": hub.store.list_persons(active)})


def _create_person(handler, hub):
    body = _json_body(handler)
    name = _text(body.get("name"), 60)
    if not name:
        raise ApiError(400, "name_required")
    try:
        pid = hub.store.create_person(name, _text(body.get("code"), 60))
    except sqlite3.IntegrityError:
        raise ApiError(409, "person_exists", "name already used")
    handler._json({"id": pid, "person": hub.store.get_person(pid)}, 201)


def _list_stations(handler, hub):
    live = {d["device"]: d for d in hub.devices_status()}
    stations = []
    for row in hub.store.list_stations():
        info = live.get(row["device"], {})
        row["agent_online"] = bool(info.get("agent_online"))
        row["pkg"] = info.get("pkg", "")
        row["app_label"] = info.get("app_label", "")
        row["session_id"] = info.get("session_id", "")
        stations.append(row)
    handler._json({"stations": stations, "devices": _device_rows(hub),
                   "online_devices": _online_devices(hub)})


def _create_station(handler, hub):
    body = _json_body(handler)
    name = _text(body.get("name"), 60)
    device = _text(body.get("device"), 120)
    if not name:
        raise ApiError(400, "name_required")
    if not device:
        raise ApiError(400, "device_required")
    _require_bindable_device(hub, device)
    try:
        sid = hub.store.create_station(name, device, _text(body.get("agent_id"), 120))
    except sqlite3.IntegrityError:
        other = hub.store.station_by_device(device)
        raise ApiError(409, "station_device_exists",
                       "这台设备已经绑在工位「%s」上了，请先在那个工位「改绑设备」或删除它"
                       % ((other or {}).get("name") or ""))
    handler._json({"id": sid, "station": hub.store.get_station(sid)}, 201)


def _station_heartbeat(handler, hub, query):
    """执行 App 主动心跳：在线判定只看这条落库记录。

    身份沿用请求头 X-PerfBox-Station / X-PerfBox-Person（旧版可用
    station_id / person_id 参数），不另造一套。
    """
    sid = _station_id_from_request(handler, hub, query)
    if not sid:
        raise ApiError(400, "station_required",
                       "send X-PerfBox-Station or station_id")
    if not hub.store.get_station(sid):
        raise ApiError(404, "station_not_found")
    device = str(handler.headers.get(APP_DEVICE_HEADER) or "").strip()[:120]
    # The beat carries no data; swallow the body so keep-alive stays in sync.
    _drop_body(handler)
    hub.note_app_seen(sid, person_id=_person_id_from_request(handler, hub, query),
                      device=device, source="app")
    beat = hub.station_heartbeat(sid)
    handler._json({"ok": True, "station_id": sid,
                   "last_beat": beat.get("last_beat"),
                   "source": beat.get("source") or "",
                   "beat_count": int(beat.get("beat_count") or 0),
                   "online_seconds": APP_ONLINE_SECONDS})


# ---- handlers: cases ------------------------------------------------------
def _enabled_arg(query):
    enabled = _q(query, "enabled", "")
    return None if enabled == "" else enabled not in ("0", "false")


def _nodes_arg(query):
    """nodes=[["L1","",""],["L1","L2",""]] -> list of triples (multi-select)."""
    raw = _q(query, "nodes", "")
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        raise ApiError(400, "nodes_invalid", "nodes must be a JSON array")
    if not isinstance(data, list):
        raise ApiError(400, "nodes_invalid")
    out = []
    for item in data[:50]:
        if not isinstance(item, (list, tuple)):
            continue
        out.append([_text(item[i] if len(item) > i else "", 64) for i in range(3)])
    return out


def _scope_args(query):
    project_id = _q(query, "project_id", "")
    version_id = _q(query, "version_id", "")
    return (_int_field(project_id, "project_id", 0) if project_id else 0,
            _int_field(version_id, "version_id", 0) if version_id else 0)


def _list_cases(handler, hub, query):
    enabled = _enabled_arg(query)
    page_size = _q(query, "page_size", "")
    page = _int_field(_q(query, "page", "1"), "page", 1)
    if page_size:
        limit = min(_int_field(page_size, "page_size", 1, 200), 200)
        offset = (page - 1) * limit
    else:
        limit = min(_int_field(_q(query, "limit", "200"), "limit", 1, 500), 500)
        offset = _int_field(_q(query, "offset", "0"), "offset", 0)
    project_id, version_id = _scope_args(query)
    include_dropped = _q(query, "include_dropped", "") in ("1", "true")
    rows, total = hub.store.list_cases(
        _q(query, "suite"), _q(query, "q"), enabled, limit, offset,
        project_id=project_id, version_id=version_id, case_no=_q(query, "case_no"),
        case_type=_q(query, "case_type"), nodes=_nodes_arg(query),
        include_dropped=include_dropped,
        unassigned=_q(query, "unassigned", "") in ("1", "true"),
        assigned=_q(query, "assigned", "") in ("1", "true"))
    handler._json({"cases": [_case_out(r) for r in rows], "total": total,
                   "page": page, "page_size": limit if page_size else 0})


def _case_tree(handler, hub, query):
    _, version_id = _scope_args(query)
    if not version_id:
        raise ApiError(400, "version_id_required")
    handler._json(hub.store.case_tree(
        version_id, case_type=_q(query, "case_type"), q=_q(query, "q"),
        enabled=_enabled_arg(query),
        unassigned=_q(query, "unassigned", "") in ("1", "true"),
        assigned=_q(query, "assigned", "") in ("1", "true")))


def _case_types(handler, hub, query):
    _, version_id = _scope_args(query)
    if not version_id:
        raise ApiError(400, "version_id_required")
    handler._json(hub.store.case_type_counts(
        version_id, nodes=_nodes_arg(query), q=_q(query, "q"),
        enabled=_enabled_arg(query), suite=_q(query, "suite"),
        unassigned=_q(query, "unassigned", "") in ("1", "true"),
        assigned=_q(query, "assigned", "") in ("1", "true")))


def _case_ids(handler, hub, query):
    _, version_id = _scope_args(query)
    if not version_id:
        raise ApiError(400, "version_id_required")
    handler._json({"ids": hub.store.case_ids_filtered(
        version_id, suite=_q(query, "suite"), q=_q(query, "q"),
        enabled=_enabled_arg(query), case_type=_q(query, "case_type"),
        nodes=_nodes_arg(query),
        unassigned=_q(query, "unassigned", "") in ("1", "true"),
        assigned=_q(query, "assigned", "") in ("1", "true"))})


def _case_impact(handler, hub, cid):
    if not hub.store.get_case(cid):
        raise ApiError(404, "case_not_found")
    handler._json({"versions": hub.store.affected_versions(cid)})


def _create_case(handler, hub):
    fields = _case_payload(_json_body(handler))
    try:
        cid = hub.store.create_case(fields["suite"], fields["title"],
                                    fields["precondition"], fields["steps"],
                                    fields["expected"], fields["priority"],
                                    project_id=fields["project_id"],
                                    version_id=fields["version_id"],
                                    case_no=fields["case_no"],
                                    case_type=fields["case_type"],
                                    case_type_raw=fields["case_type_raw"],
                                    module_l1=fields["module_l1"],
                                    module_l2=fields["module_l2"],
                                    module_l3=fields["module_l3"],
                                    test_item=fields["test_item"],
                                    design_method=fields["design_method"],
                                    coverage=fields["coverage"],
                                    body_action=fields["body_action"],
                                    test_data=fields["test_data"],
                                    overlap_refs=fields["overlap_refs"],
                                    requirement_ref=fields["requirement_ref"])
    except ValueError as exc:
        raise ApiError(409, str(exc))
    handler._json({"id": cid, "case": _case_out(hub.store.get_case(cid))}, 201)


# ---- handlers: Excel / CSV import (P3) ------------------------------------
def _import_problem(handler, exc):
    payload = {"error": exc.code, "message": exc.message}
    payload.update(exc.details or {})
    handler._json(payload, 400)


def _import_blob(handler):
    """Read one <=5 MB multipart file part into memory (design §6/§7)."""
    ctype = handler.headers.get("Content-Type", "")
    if not ctype.lower().startswith("multipart/form-data"):
        raise ApiError(415, "expected_multipart")
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        raise ApiError(411, "content_length_required")
    if length <= 0:
        raise ApiError(411, "content_length_required")
    if length > MAX_IMPORT + 1024 * 1024:
        raise ApiError(413, "file_too_large", "导入文件最大 5 MB")
    state = {"filename": "", "files": 0, "size": 0}
    chunks = []

    def on_part_start(field, filename):
        if field != "file":
            return lambda chunk: None
        if state["files"]:
            raise MultipartError("only one file part is accepted")
        state["files"] = 1
        state["filename"] = filename or ""

        def sink(chunk):
            state["size"] += len(chunk)
            if state["size"] > MAX_IMPORT:
                raise UploadTooLarge("导入文件最大 5 MB")
            chunks.append(chunk)
        return sink

    try:
        parse_multipart(handler.rfile, ctype, length, on_part_start)
        handler._testapi_body_read = True
    except UploadTooLarge as exc:
        raise ApiError(413, "file_too_large", str(exc))
    except MultipartError as exc:
        raise ApiError(400, "upload_failed", str(exc))
    if not state["files"] or not state["size"]:
        raise ApiError(400, "file_required", "请选择要上传的 Excel/CSV 文件")
    return state["filename"], b"".join(chunks)


def _import_cases(handler, hub, query):
    filename, blob = _import_blob(handler)
    filename = filename or _q(query, "filename", "")
    mode = _q(query, "mode", "skip") or "skip"
    dry_run = _q(query, "dry_run", "0") not in ("0", "false")
    project_arg = _q(query, "project_id", "")
    project_id = _int_field(project_arg, "project_id", 0) if project_arg else 0
    try:
        parsed = caseimport.parse_file(filename, blob)
        plan = caseimport.plan_import(hub.store, project_id, parsed, mode)
    except caseimport.ImportProblem as exc:
        return _import_problem(handler, exc)
    version = hub.store.baseline_version(project_id)
    preview = {key: value for key, value in plan.items() if not key.startswith("_")}
    preview["project_id"] = int(version.get("project_id") or project_id)
    preview["version_id"] = int(version.get("id") or 0)
    preview["version_name"] = version.get("name") or ""
    if dry_run:
        return handler._json(preview)

    digest = _q(query, "digest", "")
    if not digest:
        raise ApiError(400, "digest_required", "先预览，再带 digest 提交")
    if digest != plan["digest"]:
        raise ApiError(409, "import_changed", "文件内容已变化，请重新预览")
    if plan["errors"]:
        preview["error"] = "import_invalid"
        preview["message"] = "存在 %d 处错误，整批未导入" % len(plan["errors"])
        return handler._json(preview, 400)
    try:
        applied = hub.store.apply_case_import(project_id, plan["_creates"],
                                              plan["_updates"])
    except sqlite3.Error as exc:
        raise ApiError(500, "import_failed", "写入失败，已整体回滚：%s" % exc)
    result = dict(preview)
    result.update({"ok": True, "dry_run": False,
                   "created": applied["created"], "updated": applied["updated"],
                   "skipped": plan["to_skip"], "unchanged": plan["unchanged"],
                   "baseline_version_id": applied["version_id"]})
    return handler._json(result)


def _import_template(handler):
    data = caseimport.build_template()
    handler._send(data,
                  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                  200, {"Content-Disposition":
                        'attachment; filename="perfbox-cases-template.xlsx"'})


# ---- handlers: versions ---------------------------------------------------
def _create_version(handler, hub):
    body = _json_body(handler)
    project_id = _int_field(body.get("project_id") or 0, "project_id", 0)
    name = _text(body.get("name"), 60)
    if not name:
        raise ApiError(400, "name_required")
    case_ids = body.get("case_ids") or []
    if not isinstance(case_ids, list):
        raise ApiError(400, "case_ids_invalid")
    case_ids = [_int_field(cid, "case_id", 1) for cid in case_ids]
    source = _int_field(body.get("source_version_id") or 0, "source_version_id", 0)
    try:
        vid = hub.store.create_version(project_id, name, source_version_id=source,
                                       case_ids=case_ids,
                                       note=_text(body.get("note"), 200))
    except sqlite3.IntegrityError:
        raise ApiError(409, "version_exists")
    except ValueError as exc:
        raise ApiError(400, str(exc))
    handler._json({"id": vid, "version": hub.store.get_version(vid),
                   "diff": hub.store.version_diff(vid)}, 201)


def _version_pull(handler, hub, vid, append=False):
    if not hub.store.get_version(vid):
        raise ApiError(404, "version_not_found")
    body = _json_body(handler)
    case_ids = body.get("case_ids")
    if not isinstance(case_ids, list) or not case_ids:
        raise ApiError(400, "case_ids_required")
    case_ids = [_int_field(cid, "case_id", 1) for cid in case_ids]
    try:
        result = hub.store.pull_cases(vid, case_ids)
    except ValueError as exc:
        raise ApiError(400, str(exc))
    result["diff"] = hub.store.version_diff(vid)
    result["append"] = bool(append)
    handler._json(result)


def _version_unpulled(handler, hub, vid):
    try:
        handler._json(hub.store.unpulled_cases(vid))
    except ValueError as exc:
        raise ApiError(404, str(exc))


def _version_diff(handler, hub, vid):
    try:
        handler._json(hub.store.version_diff(vid))
    except ValueError as exc:
        raise ApiError(404, str(exc))


# ---- handlers: projects (management page) --------------------------------
def _list_projects(handler, hub, query):
    include_inactive = _q(query, "all", "") in ("1", "true", "yes")
    handler._json({"projects": hub.store.projects_overview(
        active_only=not include_inactive)})


def _create_project(handler, hub):
    body = _json_body(handler)
    name = _text(body.get("name"), 60)
    if not name:
        raise ApiError(400, "name_required")
    try:
        created = hub.store.create_project(name)
    except sqlite3.IntegrityError:
        raise ApiError(409, "project_exists", "project name already used")
    handler._json(created, 201)


def _update_project(handler, hub, pid):
    if not hub.store.get_project(pid):
        raise ApiError(404, "project_not_found")
    body = _json_body(handler)
    fields = {}
    if "name" in body:
        name = _text(body["name"], 60)
        if not name:
            raise ApiError(400, "name_required")
        fields["name"] = name
    if "active" in body:
        fields["active"] = 1 if body["active"] else 0
    if "code" in body:
        fields["code"] = _text(body["code"], 40)
    if "note" in body:
        fields["note"] = str(body["note"] or "")[:200]
    try:
        hub.store.update_project(pid, fields)
    except sqlite3.IntegrityError:
        raise ApiError(409, "project_exists", "project name already used")
    handler._json({"ok": True, "project": hub.store.get_project(pid)})


def _project_versions(handler, hub, pid, query):
    if not hub.store.get_project(pid):
        raise ApiError(404, "project_not_found")
    state = _q(query, "state", "")
    handler._json({"project": hub.store.get_project(pid),
                   "versions": hub.store.version_overview(pid, state=state)})


def _list_versions(handler, hub, query):
    project_text = _q(query, "project_id", "")
    project_id = _int_field(project_text, "project_id", 0) if project_text else 0
    handler._json({"versions": hub.store.version_overview(
        project_id, state=_q(query, "state", ""))})


def _update_version(handler, hub, vid):
    if not hub.store.get_version(vid):
        raise ApiError(404, "version_not_found")
    body = _json_body(handler)
    fields = {}
    for key in ("name", "note", "state"):
        if key in body:
            fields[key] = body[key]
    try:
        hub.store.update_version(vid, fields)
    except sqlite3.IntegrityError:
        raise ApiError(409, "version_exists")
    except ValueError as exc:
        raise ApiError(400, str(exc))
    handler._json({"ok": True, "version": hub.store.get_version(vid)})


# ---- handlers: assignments ------------------------------------------------
def _list_assignments(handler, hub, query):
    person_id = _q(query, "person_id", "")
    person_id = _int_field(person_id, "person_id", 1) if person_id else None
    state = _q(query, "state", "")
    state = _int_field(state, "state", 0, 2) if state != "" else None
    version_id = _q(query, "version_id", "")
    version_id = _int_field(version_id, "version_id", 0) if version_id else 0
    limit = _q(query, "limit", "")
    limit = _int_field(limit, "limit", 1, 5000) if limit != "" else 1000
    total = hub.store.count_assignments(person_id, state, version_id=version_id)
    handler._json({
        "assignments": hub.store.list_assignments(
            person_id, state, limit=limit, version_id=version_id),
        "total": total,
        "limit": limit,
    })


def _assignment_targets(handler, hub):
    body = _json_body(handler)
    person_id = _int_field(body.get("person_id"), "person_id", 1)
    if not hub.store.get_person(person_id):
        raise ApiError(404, "person_not_found")
    case_ids = body.get("case_ids")
    if not isinstance(case_ids, list) or not case_ids:
        raise ApiError(400, "case_ids_required")
    case_ids = [_int_field(cid, "case_id", 1) for cid in case_ids]
    version_id = _int_field(body.get("version_id") or 0, "version_id", 0)
    if not version_id:
        raise ApiError(400, "version_id_required", "assignments always target a version")
    station_id = _int_field(body.get("station_id") or 0, "station_id", 0)
    return body, person_id, case_ids, version_id, station_id


def _assignment_preview(handler, hub):
    _, person_id, case_ids, version_id, station_id = _assignment_targets(handler, hub)
    try:
        data = hub.store.assignment_preview(version_id, case_ids, person_id, station_id)
    except ValueError as exc:
        raise ApiError(400, str(exc))
    handler._json(data)


def _create_assignments(handler, hub):
    body, person_id, case_ids, version_id, station_id = _assignment_targets(handler, hub)
    if station_id and not hub.store.get_station(station_id):
        raise ApiError(404, "station_not_found")
    due_at = body.get("due_at")
    if due_at in (None, ""):
        due_at = None
    elif isinstance(due_at, (int, float)):
        due_at = float(due_at)
    else:
        try:
            start, _ = _day_range(str(due_at)[:10])
            due_at = start + 86399  # end of that local day
        except ApiError:
            raise ApiError(400, "due_at_invalid", "due_at must be epoch or YYYY-MM-DD")
    try:
        created, skipped, invalid, conflicts, moved = hub.store.create_assignments(
            case_ids, person_id, due_at, version_id=version_id, station_id=station_id)
    except ValueError as exc:
        raise ApiError(400, str(exc))
    handler._json({"ids": created, "skipped": skipped, "invalid": invalid,
                   "conflicts": conflicts, "moved": moved,
                   "assignments": hub.store.list_assignments(
                       person_id, 0, version_id=version_id)}, 201)


# ---- handlers: runs -------------------------------------------------------
def _run_case(hub, case_id):
    row = hub.store.get_case(case_id)
    return _case_out(row) if row else None


# ---- run logs (stage 5, optional; --run-logcat-devices defaults to empty) --
# 口径：只保留 fail 的日志。pass 在结单瞬间丢弃（服务端删段 + 通知采集端删本地）；
# 取消/删除/过期同样不再接收迟到段。
LOG_DISCARD_STATUSES = ("pass",)


def _log_enabled(hub, device):
    return bool(device) and device in getattr(hub, "log_devices", ())


def log_start_message(run):
    return {
        "type": "log_start",
        "run_id": run["id"],
        "device": run.get("device") or "",
        "pkg": run.get("pkg") or "",
        "segment_seconds": LOG_SEGMENT_SECONDS,
        "max_segment_bytes": LOG_MAX_UPLOAD,
        "server_time": time.time(),
    }


def log_stop_message(run, discard=False):
    return {"type": "log_stop", "run_id": run["id"],
            "discard": bool(discard), "server_time": time.time()}


def maybe_start_log(hub, run):
    """Decide and, when allowed, send log_start. Never raises: a log problem
    must not block or fail the run itself."""
    if not _log_enabled(hub, run.get("device") or ""):
        return "none"
    if not run.get("pkg"):
        hub.store.set_run_log_state(run["id"], "none")
        return "none"
    st = hub.device_state(run.get("device") or "")
    if not st or not st.online or not st.conn:
        hub.store.set_run_log_state(run["id"], "failed", "agent_offline")
        return "failed"
    hub.store.set_run_log_state(run["id"], "pending")
    try:
        sent = hub.send_agent(run.get("device") or "", log_start_message(run))
    except Exception:  # noqa: BLE001 - log capture is best effort
        sent = False
    if not sent:
        hub.store.set_run_log_state(run["id"], "failed", "agent_offline")
        return "failed"
    return "pending"


def stop_run_log(hub, run, discard=False):
    """Send log_stop only when the run actually started collecting."""
    if (run.get("log_state") or "none") != "pending":
        return False
    try:
        return hub.send_agent(run.get("device") or "",
                              log_stop_message(run, discard))
    except Exception:  # noqa: BLE001
        return False


def handle_log_event(hub, msg):
    """Lifecycle reports from the agent. Unknown/invalid data is ignored."""
    run_id = str(msg.get("run_id") or "")
    if not RUN_RE.match(run_id):
        return
    run = hub.store.get_run(run_id)
    if not run:
        return
    # 已按口径丢弃（pass）/手动删除/过期的 run 不再接受任何日志事件，
    # 否则一次迟到的 stopped 会把状态改回 uploaded。
    if (run.get("log_state") or "none") in ("discarded", "deleted", "expired"):
        return
    kind = str(msg.get("kind") or "")
    if kind == "started":
        pkg = str(msg.get("pkg") or "")
        if pkg:
            hub.store.set_run_log_pkg(run_id, pkg)
    elif kind == "failed":
        reason = str(msg.get("reason") or "")
        if reason not in LOG_FAIL_REASONS:
            reason = "app_not_running"
        if (run.get("log_state") or "none") in ("none", "pending", "failed"):
            hub.store.set_run_log_state(run_id, "failed", reason)
    elif kind == "stopped":
        try:
            total = int(msg.get("seg_total") or 0)
        except (TypeError, ValueError):
            total = 0
        hub.store.finish_log(run_id, total, str(msg.get("error") or ""))


def _log_files(run_id):
    """Existing segment files of one run, ordered by segment number."""
    files = []
    if not LOG_DIR.is_dir():
        return files
    pattern = re.compile(r"^%s-(\d{2})\.log\.gz$" % re.escape(run_id))
    for path in LOG_DIR.glob(run_id + "-*.log.gz"):
        m = pattern.match(path.name)
        if not m:
            continue
        try:
            files.append((int(m.group(1)), path, path.stat()))
        except OSError:
            pass
    files.sort(key=lambda item: item[0])
    return files


def _purge_log_group(hub, run_id, state="deleted"):
    removed = 0
    for _, path, _ in _log_files(run_id):
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    if state == "deleted":
        hub.store.delete_log_group(run_id)
    elif state == "discarded":
        hub.store.discard_log_group(run_id)
    else:
        hub.store.expire_log_group(run_id)
    return removed


def _log_part(hub, row):
    """logs{} for one result row; urls only point at files that exist."""
    state = row.get("log_state") or "none"
    detail = []
    if state == "none":
        # Default-off path: no per-row DB query, no directory scan.
        return {"state": state, "segments": 0, "bytes": 0, "error": "",
                "segments_detail": detail}
    metas = {int(r["seg"]): r for r in hub.store.get_log_segments(row["id"])}
    for seg, path, st in _log_files(row["id"]):
        meta = metas.get(seg, {})
        detail.append({
            "seg": seg,
            "pkg": meta.get("pkg") or "",
            "bytes": st.st_size,
            "lines": int(meta.get("lines") or 0),
            "started_at": meta.get("started_at") or "",
            "ended_at": meta.get("ended_at") or "",
            "url": "/api/test/log/" + path.name,
        })
    return {"state": state,
            "segments": int(row.get("log_segments") or 0),
            "bytes": int(row.get("log_bytes") or 0),
            "error": row.get("log_error") or "",
            "segments_detail": detail}


def _start_run(hub, case, person, station, assignment_id, version_id, pkg,
               exec_ver="", exec_code=0, rec_ver="", rec_code=0, rerun_of="",
               recorder_uid="", recorder_name="", rec_reason=""):
    """Create the run row, open its perf session and start the recorder.

    Shared by the first execution (POST /runs) and a rerun so both paths
    answer the exact same payload; rerun only adds rerun_of / attempt.
    """
    rid = new_run_id()
    hub.store.create_run(rid, case["id"], person["id"], station["id"], station["device"],
                         assignment_id=assignment_id, pkg=pkg, version_id=version_id,
                         executor_version=exec_ver, executor_code=exec_code,
                         recorder_version=rec_ver, recorder_code=rec_code,
                         rerun_of=rerun_of, recorder_uid=recorder_uid,
                         recorder_name=recorder_name)
    # Stage 3: a run owns a fresh perf session. The agent already understands
    # the server "session" frame, so no agent-side change is needed; the
    # session row carries case_run_id so results can join back to the run.
    st = hub.device_state(station["device"])
    perf = bool(st and st.online)
    session_id = ""
    if perf:
        msg = hub.new_session(st, pkg or st.pkg or "", case_run_id=rid)
        session_id = msg["session_id"]
        pkg = msg.get("pkg") or pkg
        hub.store.set_run_session(rid, session_id, pkg)
    run = hub.store.get_run(rid)
    # 只有真的选到录制机才发命令；"本次不录" 不能回退到工位上的任意录制机。
    recorder_online = recorder_command(hub, run, "start") if recorder_uid else False
    # Stage 5: optional log capture. Empty --run-logcat-devices means this is a
    # no-op and exactly zero log_* frames are sent.
    log_state = maybe_start_log(hub, hub.store.get_run(rid) or run)
    stat = hub.store.run_stats([case["id"]]).get(rid) or {}
    return {
        "run_id": rid,
        "case": _case_out(case),
        "person": {"id": person["id"], "name": person["name"]},
        "station": {"id": station["id"], "name": station["name"],
                    "device": station["device"]},
        "perf": perf,
        "perf_reason": "" if perf else "agent_offline",
        "session_id": session_id,
        "recorder": ({"name": recorder_name, "online": recorder_online}
                     if recorder_uid else None),
        "recorder_online": recorder_online,
        "rec_reason": rec_reason or "",
        "rec_state": hub.store.get_run(rid)["rec_state"],
        "log_state": log_state,
        "pkg": pkg,
        "started_at": run["started_at"],
        "assignment_id": assignment_id or 0,
        "version_id": int(version_id or 0),
        "rerun_of": rerun_of or "",
        "attempt": stat.get("attempt", 1),
    }


def _create_run(handler, hub):
    body = _json_body(handler)
    case_id = _int_field(body.get("case_id"), "case_id", 1)
    person_id = _int_field(body.get("person_id"), "person_id", 1)
    station_id = _int_field(body.get("station_id"), "station_id", 1)
    case = hub.store.get_case(case_id)
    if not case:
        raise ApiError(404, "case_not_found")
    if not case.get("enabled"):
        raise ApiError(400, "case_disabled", "case is soft-deleted")
    person = hub.store.get_person(person_id)
    if not person:
        raise ApiError(404, "person_not_found")
    if not person.get("active"):
        raise ApiError(400, "person_inactive")
    station = hub.store.get_station(station_id)
    if not station:
        raise ApiError(404, "station_not_found")
    assignment_id = body.get("assignment_id")
    if assignment_id not in (None, ""):
        assignment_id = _int_field(assignment_id, "assignment_id", 1)
        assignment = hub.store.get_assignment(assignment_id)
        if not assignment:
            raise ApiError(404, "assignment_not_found")
        if assignment["case_id"] != case_id or assignment["person_id"] != person_id:
            raise ApiError(400, "assignment_mismatch")
        if assignment["state"] == 2:
            raise ApiError(400, "assignment_cancelled")
    else:
        assignment_id = None
    busy = hub.store.running_run_on_station(station_id)
    if busy:
        raise ApiError(409, "station_busy",
                       "station already has a running run: %s" % busy["id"])
    pkg = _text(body.get("pkg"), 120)
    if pkg and not re.match(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$", pkg):
        raise ApiError(400, "pkg_invalid")
    # App 版本对账：两个 App 各自上报，旧版不带这两个字段时按空值落库。
    exec_ver = _text(body.get("executor_version"), 32)
    exec_code = _int_field(body.get("executor_code") or 0, "executor_code", 0)
    rec_ver = _text(body.get("recorder_version"), 32)
    rec_code = _int_field(body.get("recorder_code") or 0, "recorder_code", 0)
    version_id = _int_field(body.get("version_id") or 0, "version_id", 0)
    if not version_id and assignment_id:
        version_id = int(assignment.get("version_id") or 0)
    if version_id:
        ver = hub.store.get_version(version_id)
        if not ver:
            raise ApiError(404, "version_not_found")
        if ver["kind"] != "baseline" and int(case_id) not in set(
                hub.store.case_ids_filtered(version_id)):
            raise ApiError(400, "case_not_in_version")
    rec_uid, rec_name, _rec_online, rec_reason = _resolve_recorder(
        hub, body, person, station)
    handler._json(_start_run(hub, case, person, station, assignment_id, version_id, pkg,
                             exec_ver, exec_code, rec_ver, rec_code,
                             recorder_uid=rec_uid, recorder_name=rec_name,
                             rec_reason=rec_reason), 201)


def _rerun_assignment(handler, hub, aid):
    """复测：对已跑完的分配再开一次 run，旧 run 原样保留。"""
    assignment = hub.store.get_assignment(aid)
    if not assignment:
        raise ApiError(404, "assignment_not_found")
    if assignment["state"] == 2:
        raise ApiError(400, "assignment_cancelled")
    case = hub.store.get_case(assignment["case_id"])
    if not case:
        raise ApiError(404, "case_not_found")
    if not case.get("enabled"):
        raise ApiError(400, "case_disabled", "case is soft-deleted")
    person = hub.store.get_person(assignment["person_id"])
    if not person:
        raise ApiError(404, "person_not_found")
    if not person.get("active"):
        raise ApiError(400, "person_inactive")
    if hub.store.running_run_for_assignment(aid):
        raise ApiError(409, "run_running", "assignment already has a running run")
    last = hub.store.last_assignment_run(aid)
    if not last:
        raise ApiError(400, "rerun_not_ready", "assignment has no finished run yet")
    body = _json_body(handler) if _has_unread_body(handler, "POST") else {}
    station_id = _int_field(body.get("station_id") or last.get("station_id") or 0,
                            "station_id", 1)
    station = hub.store.get_station(station_id)
    if not station:
        raise ApiError(404, "station_not_found")
    busy = hub.store.running_run_on_station(station_id)
    if busy:
        raise ApiError(409, "station_busy",
                       "station already has a running run: %s" % busy["id"])
    pkg = _text(body.get("pkg"), 120) or (last.get("pkg") or "")
    if pkg and not re.match(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$", pkg):
        raise ApiError(400, "pkg_invalid")
    version_id = _int_field(body.get("version_id") or assignment.get("version_id")
                            or last.get("version_id") or 0, "version_id", 0)
    if version_id:
        ver = hub.store.get_version(version_id)
        if not ver:
            raise ApiError(404, "version_not_found")
        if ver["kind"] != "baseline" and int(case["id"]) not in set(
                hub.store.case_ids_filtered(version_id)):
            raise ApiError(400, "case_not_in_version")
    exec_ver = _text(body.get("executor_version"), 32)
    exec_code = _int_field(body.get("executor_code") or 0, "executor_code", 0)
    rec_ver = _text(body.get("recorder_version"), 32)
    rec_code = _int_field(body.get("recorder_code") or 0, "recorder_code", 0)
    rec_uid, rec_name, _rec_online, rec_reason = _resolve_recorder(
        hub, body, person, station)
    out = _start_run(hub, case, person, station, aid, version_id, pkg,
                     exec_ver, exec_code, rec_ver, rec_code, rerun_of=last["id"],
                     recorder_uid=rec_uid, recorder_name=rec_name,
                     rec_reason=rec_reason)
    out["history_url"] = "/api/test/results/history?case_id=%d" % case["id"]
    handler._json(out, 201)


def _run_result(handler, hub, run_id):
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    body = _json_body(handler)
    status = str(body.get("status") or "")
    if status not in RESULT_STATUSES:
        raise ApiError(400, "status_invalid", "status must be pass/fail/skip/blocked")
    note = str(body.get("note") or "")[:2000]
    if run["status"] != "running":
        if run["status"] == status:
            handler._json({"ok": True, "duplicate": True, "run_id": run_id,
                           "expect_video": run["video_state"] == "pending"})
            return
        raise ApiError(409, "run_finished",
                       "run already finished as %s" % run["status"])
    video_state = "pending" if status in ("pass", "fail") else "none"
    ok = hub.store.finish_run(run_id, status, note, video_state)
    if not ok:  # raced with another submit
        run = hub.store.get_run(run_id)
        if run["status"] == status:
            handler._json({"ok": True, "duplicate": True, "run_id": run_id,
                           "expect_video": run["video_state"] == "pending"})
            return
        raise ApiError(409, "run_finished")
    # Close the perf session opened at run start (stage 3) and tell the
    # recorder to stop. Duplicate submits return above, so stop is sent once.
    st = hub.device_state(run.get("device") or "")
    if st and st.running and run.get("session_id") and st.session_id == run["session_id"]:
        hub.stop_session(st)
    finished = hub.store.get_run(run_id)
    recorder_online = recorder_command(hub, finished, "stop")
    discard = (status in LOG_DISCARD_STATUSES
               and (finished.get("log_state") or "none") != "none")
    stop_run_log(hub, finished, discard=discard)
    if discard:
        # pass 不留日志：结单即整组删除，并把状态钉在 discarded；
        # 之后迟到的段由 _log_upload / upsert_log_segment 拒收。
        _purge_log_group(hub, run_id, "discarded")
    handler._json({"ok": True, "duplicate": False, "run_id": run_id,
                   "status": status, "expect_video": video_state == "pending",
                   "recorder_online": recorder_online,
                   "rec_state": hub.store.get_run(run_id)["rec_state"]})


def _purge_run_artifacts(run_id):
    """Drop every segment of a voided run (seg 0 + -NN) and stale .part files."""
    removed = 0
    for path in ARTIFACTS.glob(run_id + "*.mp4*"):
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _void_run(hub, run, reason="cancelled"):
    """Cancel == the run never happened.

    Voids the row, releases its assignment, closes the perf session through
    the normal stop path (so it leaves the board) and drops uploaded video."""
    if not hub.store.cancel_run(run["id"], reason):
        return False
    st = hub.device_state(run.get("device") or "")
    if st and st.running and run.get("session_id") \
            and st.session_id == run["session_id"]:
        hub.stop_session(st)
    _purge_run_artifacts(run["id"])
    # A voided run keeps no logs: tell the agent to discard what it has, then
    # drop the whole group so late retries cannot resurrect it.
    stop_run_log(hub, run, discard=True)
    _purge_log_group(hub, run["id"])
    return True


def _cancel_run(hub, run):
    """Shared cancel path for /runs/<id>/cancel and /runs/<id>/rec action=cancel.

    Cancel voids the run (see _void_run) and relays rec_cancel to the phone.
    Already-voided runs answer duplicate so a retry is harmless."""
    if run["status"] == "cancelled":
        return {"duplicate": True,
                "recorder_online": hub.recorder_online(
                    run.get("station_id"), run.get("device") or "")}
    if run["status"] != "running":
        raise ApiError(409, "run_finished",
                       "run already finished as %s" % run["status"])
    _void_run(hub, run)
    return {"duplicate": False,
            "recorder_online": recorder_command(hub, run, "cancel")}


def _run_cancel(handler, hub, run_id):
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    info = _cancel_run(hub, run)
    fresh = hub.store.get_run(run_id)
    handler._json({"ok": True, "run_id": run_id, "status": fresh["status"],
                   "duplicate": info["duplicate"],
                   "recorder_online": info["recorder_online"],
                   "rec_state": fresh["rec_state"]})


def _run_rec(handler, hub, run_id):
    """Recording control relay (executor APP -> Server -> recorder APK).

    Accepts both shapes: {"action":"start"} and the design-doc
    {"type":"rec","action":"start"} / {"type":"rec_start"}."""
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    body = _json_body(handler)
    action = str(body.get("action") or "")
    kind = str(body.get("type") or "")
    if not action and kind.startswith("rec_"):
        action = kind[4:]
    if action not in ("start", "stop", "cancel"):
        raise ApiError(400, "action_invalid", "action must be start/stop/cancel")
    if action == "cancel":
        info = _cancel_run(hub, run)
        handler._json({"ok": True, "run_id": run_id, "action": action,
                       "duplicate": info["duplicate"],
                       "recorder_online": info["recorder_online"],
                       "rec_state": hub.store.get_run(run_id)["rec_state"]})
        return
    if run["status"] == "cancelled":
        raise ApiError(409, "run_cancelled", "run was cancelled")
    online = recorder_command(hub, run, action)
    handler._json({"ok": True, "run_id": run_id, "action": action,
                   "recorder_online": online,
                   "rec_state": hub.store.get_run(run_id)["rec_state"]})


# ---- handlers: results / tasks / bootstrap --------------------------------
def _attach_match(rows, q):
    """q 命中备注时给出片段，命中标题/编号时标出字段，前端据此显示命中原因。"""
    needle = (q or "").strip().lower()
    if not needle:
        return rows
    for row in rows:
        note = str(row.get("note") or "")
        title = str(row.get("title") or (row.get("case") or {}).get("title") or "")
        case_no = str(row.get("case_no") or (row.get("case") or {}).get("case_no") or "")
        low = note.lower()
        if needle in low:
            pos = low.find(needle)
            start = max(0, pos - 18)
            end = min(len(note), pos + len(needle) + 18)
            row["match"] = {
                "field": "note",
                "text": ("…" if start else "") + note[start:end] +
                        ("…" if end < len(note) else ""),
            }
        elif needle in title.lower():
            row["match"] = {"field": "title", "text": ""}
        elif needle in case_no.lower():
            row["match"] = {"field": "case_no", "text": ""}
    return rows


def _result_row(hub, row, stats=None):
    stat = (stats or {}).get(row["id"]) or {}
    duration = None
    if row.get("ended_at") and row.get("started_at"):
        duration = round(float(row["ended_at"]) - float(row["started_at"]), 1)
    out = {
        "run_id": row["id"],
        "case": {"id": row["case_id"], "case_no": row.get("case_no") or "",
                 "title": row.get("case_title") or "",
                 "suite": row.get("case_suite") or "",
                 "module_l1": row.get("module_l1") or "",
                 "module_l2": row.get("module_l2") or "",
                 "module_l3": row.get("module_l3") or "",
                 "priority": row.get("case_priority")},
        "person": row.get("person_name") or "",
        "person_id": row["person_id"],
        "station": row.get("station_name") or "",
        "station_id": row["station_id"],
        "device": row.get("device") or "",
        "status": row["status"], "note": row.get("note") or "",
        "started_at": row.get("started_at"), "ended_at": row.get("ended_at"),
        "duration_s": duration,
        "session": row.get("session_id") or "",
        "pkg": row.get("pkg") or "",
        "executor_version": row.get("executor_version") or "",
        "executor_code": int(row.get("executor_code") or 0),
        "recorder_version": row.get("recorder_version") or "",
        "recorder_code": int(row.get("recorder_code") or 0),
        "video": ("/api/test/video/" + row["video"]) if row.get("video") else "",
        "video_state": row.get("video_state") or "none",
        "uploaded_bytes": int(row.get("uploaded_bytes") or 0),
        "perf": hub.store.session_perf_summary(row.get("session_id")),
        "rec_state": row.get("rec_state") or "",
        "replay": (("/?token=%s#session=%s" % (hub.token, row["session_id"]))
                   if row.get("session_id") else ""),
        "assignment_id": row.get("assignment_id") or 0,
        "version_id": int(row.get("version_id") or 0),
        "version_name": row.get("version_name") or "",
        "rerun_of": row.get("rerun_of") or "",
        "attempt": stat.get("attempt"),
        "attempts": stat.get("attempts", 0),
        "is_latest": bool(stat.get("is_latest")),
    }
    rec = _recorder_part(hub, row)
    if rec is not None:
        out["recorder"] = rec
    out["rec_reason"] = row.get("rec_reason") or ""
    out["logs"] = _log_part(hub, row)
    return out


def session_video(store, session_id):
    """Video metadata for one replay session, used by the dashboard.

    `anchor_ts` is the wall-clock time (same axis as samples.ts) that video
    t=0 maps to. It is exact for runs recorded after video_started_at existed;
    older runs fall back to run start and are flagged `estimated`.
    Segments are read from disk so deleted/expired runs simply show none."""
    run = store.run_for_session(session_id)
    if not run:
        return {"state": "none", "reason": "no_run", "segments": []}
    rid = run["id"]
    state = (run.get("video_state") or "none")
    anchor = float(run.get("video_started_at") or 0)
    estimated = False
    if anchor <= 0:
        anchor = float(run.get("started_at") or 0)
        estimated = anchor > 0
    segments = []
    try:
        for seg in range(100):
            name = rid + (".mp4" if seg == 0 else "-%02d.mp4" % seg)
            path = ARTIFACTS / name
            if path.is_file():
                segments.append({"seg": seg, "file": name,
                                 "bytes": path.stat().st_size,
                                 "url": "/api/test/video/" + name})
    except OSError:
        segments = []
    out = {
        "state": "ready" if segments else state,
        "run_id": rid,
        "session_id": session_id,
        "anchor_ts": anchor,
        "estimated": estimated,
        "segments": segments,
        "started_at": run.get("started_at"),
        "ended_at": run.get("ended_at"),
    }
    if not segments and state in ("none", ""):
        out["state"] = "none"
    return out


def _results(handler, hub, query):
    case_id = _q(query, "case_id", "")
    person_id = _q(query, "person_id", "")
    version_id = _q(query, "version_id", "")
    project_id = _q(query, "project_id", "")
    status = _q(query, "status", "")
    station_id = _q(query, "station_id", "")
    log_state = _q(query, "log_state", "")
    video_state = _q(query, "video_state", "")
    q = _q(query, "q", "").strip()[:100]
    if status and status not in RESULT_STATUSES + ("running", "error", "cancelled"):
        raise ApiError(400, "status_invalid")
    if log_state and log_state not in LOG_STATES:
        raise ApiError(400, "log_state_invalid")
    if video_state and video_state not in VIDEO_STATES:
        raise ApiError(400, "video_state_invalid")
    # latest 默认 1：同一用例 + 同一执行人只显示最新一次（不同人各一行）。
    latest = _q(query, "latest", "1") not in ("0", "false", "no")
    page = _int_field(_q(query, "page", "1"), "page", 1)
    size = _int_field(_q(query, "page_size", "50"), "page_size", 1, 200)
    day_start = day_end = None
    date_text = _q(query, "date", "")
    if date_text:
        day_start, day_end = _day_range(date_text)
    # 已定口径：按结束时间落天，跨零点只算一天；只有专门查「执行中」时才看开始时间。
    rows, total = hub.store.list_results(
        case_id=_int_field(case_id, "case_id", 1) if case_id else None,
        person_id=_int_field(person_id, "person_id", 1) if person_id else None,
        status=status or None,
        day_start=day_start if (day_start and status == "running") else None,
        day_end=day_end if (day_start and status == "running") else None,
        ended_start=None if (not day_start or status == "running") else day_start,
        ended_end=None if (not day_start or status == "running") else day_end,
        limit=size, offset=(page - 1) * size,
        version_id=_int_field(version_id, "version_id", 0) if version_id else 0,
        project_id=_int_field(project_id, "project_id", 0) if project_id else 0,
        station_id=_int_field(station_id, "station_id", 1) if station_id else 0,
        log_state=log_state or "", video_state=video_state or "",
        latest=latest, q=q)
    stats = hub.store.run_stats([r["case_id"] for r in rows])
    handler._json({"results": _attach_match([_result_row(hub, r, stats) for r in rows], q),
                   "total": total, "page": page, "page_size": size,
                   "latest": latest, "q": q})


def _results_history(handler, hub, query):
    """按用例翻历史：所有有效执行都在，作废 run 默认不出现。"""
    case_text = _q(query, "case_id", "")
    if not case_text:
        raise ApiError(400, "case_id_required")
    case_id = _int_field(case_text, "case_id", 1)
    case = hub.store.get_case(case_id)
    if not case:
        raise ApiError(404, "case_not_found")
    person_text = _q(query, "person_id", "")
    person_id = _int_field(person_text, "person_id", 1) if person_text else None
    version_text = _q(query, "version_id", "")
    version_id = _int_field(version_text, "version_id", 0) if version_text else 0
    include_voided = _q(query, "include_voided", "0") not in ("0", "false", "no", "")
    q = _q(query, "q", "").strip()[:100]
    page = _int_field(_q(query, "page", "1"), "page", 1)
    size = _int_field(_q(query, "page_size", "50"), "page_size", 1, 200)
    rows, total = hub.store.list_results(
        case_id=case_id, person_id=person_id, version_id=version_id,
        include_voided=include_voided, limit=size, offset=(page - 1) * size, q=q)
    stats = hub.store.run_stats([case_id])
    handler._json({"case": {"id": case_id, "case_no": case.get("case_no") or "",
                            "title": case.get("title") or ""},
                   "results": _attach_match([_result_row(hub, r, stats) for r in rows], q),
                   "total": total, "page": page, "page_size": size,
                   "include_voided": include_voided, "q": q})


def _completed_row(hub, row, stats):
    stat = (stats or {}).get(row["id"]) or {}
    duration = None
    if row.get("ended_at") and row.get("started_at"):
        duration = round(float(row["ended_at"]) - float(row["started_at"]), 1)
    out = {
        "run_id": row["id"],
        "assignment_id": row.get("assignment_id") or 0,
        "case_id": row["case_id"],
        "case_no": row.get("case_no") or "",
        "title": row.get("case_title") or "",
        "suite": row.get("case_suite") or "",
        "priority": row.get("case_priority"),
        "status": row["status"], "note": row.get("note") or "",
        "started_at": row.get("started_at"), "ended_at": row.get("ended_at"),
        "duration_s": duration,
        "attempt": stat.get("attempt"),
        "attempts": stat.get("attempts", 0),
        "is_latest": bool(stat.get("is_latest")),
        "rerun_of": row.get("rerun_of") or "",
        "version_id": int(row.get("version_id") or 0),
        "version_name": row.get("version_name") or "",
        "station_id": row["station_id"],
        "station": row.get("station_name") or "",
        "video_state": row.get("video_state") or "none",
        "has_video": bool(row.get("video")),
    }
    rec = _recorder_part(hub, row)
    if rec is not None:
        out["recorder"] = rec
    out["rec_reason"] = row.get("rec_reason") or ""
    out["logs"] = _log_part(hub, row)
    return out


def _runs_completed(handler, hub, query):
    """执行端问「某测试员今天跑完了哪些」：按结束时间落在当天。"""
    person_text = _q(query, "person_id", "")
    if not person_text:
        raise ApiError(400, "person_id_required")
    person_id = _int_field(person_text, "person_id", 1)
    person = hub.store.get_person(person_id)
    if not person:
        raise ApiError(404, "person_not_found")
    date_text = _q(query, "date", "") or time.strftime("%Y-%m-%d")
    day_start, day_end = _day_range(date_text)
    case_text = _q(query, "case_id", "")
    version_text = _q(query, "version_id", "")
    include_voided = _q(query, "include_voided", "0") not in ("0", "false", "no", "")
    q = _q(query, "q", "").strip()[:100]
    page = _int_field(_q(query, "page", "1"), "page", 1)
    size = _int_field(_q(query, "page_size", "50"), "page_size", 1, 200)
    rows, total = hub.store.list_results(
        person_id=person_id,
        case_id=_int_field(case_text, "case_id", 1) if case_text else None,
        version_id=_int_field(version_text, "version_id", 0) if version_text else 0,
        include_voided=include_voided,
        ended_start=day_start, ended_end=day_end,
        limit=size, offset=(page - 1) * size, q=q)
    stats = hub.store.run_stats([r["case_id"] for r in rows])
    handler._json({"date": date_text,
                   "person": {"id": person_id, "name": person["name"]},
                   "total": total, "page": page, "page_size": size, "q": q,
                   "runs": _attach_match([_completed_row(hub, r, stats) for r in rows], q)})


def _tasks(handler, hub, query):
    person_id = _int_field(_q(query, "person_id", ""), "person_id", 1)
    station_id = _q(query, "station_id", "")
    station_id = _int_field(station_id, "station_id", 1) if station_id else 0
    if not hub.store.get_person(person_id):
        raise ApiError(404, "person_not_found")
    # 执行端只拿本工位的待办；同一用例只出现一次（新分配优先），
    # 这样换工位后残留的旧待办不会在列表里重复出现。
    todo, seen = [], set()
    for a in hub.store.list_assignments(
            person_id, 0, station_id=station_id if station_id else None):
        if a["case_id"] in seen:
            continue
        seen.add(a["case_id"])
        a["case"] = _run_case(hub, a["case_id"])
        todo.append(a)
    running, _ = hub.store.list_results(person_id=person_id, status="running", limit=20)
    running_out = []
    for r in running:
        run = hub.store.get_run(r["id"])
        running_out.append({"run_id": r["id"], "case": _run_case(hub, r["case_id"]),
                            "station": r.get("station_name") or "",
                            "station_id": r["station_id"],
                            "started_at": r.get("started_at"),
                            "pkg": run.get("pkg") or "",
                            "session": run.get("session_id") or ""})
    start, end = _day_range(time.strftime("%Y-%m-%d"))
    handler._json({
        "person": hub.store.get_person(person_id),
        "todo": todo,
        "running": running_out,
        "done_today": hub.store.count_finished_runs(person_id, start, end),
        "server_time": time.time(),
        "station_id": station_id or None,
    })


def _bootstrap(handler, hub):
    live = {d["device"]: d for d in hub.devices_status()}
    stations = []
    for row in hub.store.list_stations():
        info = live.get(row["device"], {})
        row["agent_online"] = bool(info.get("agent_online"))
        row["pkg"] = info.get("pkg", "")
        row["app_label"] = info.get("app_label", "")
        row["recorder_online"] = hub.recorder_online(row["id"], row["device"])
        stations.append(row)
    handler._json({
        "persons": hub.store.list_persons(True),
        "stations": stations,
        "devices": _device_rows(hub),
        "online_devices": _online_devices(hub),
        "projects": hub.store.list_projects(),
        "versions": hub.store.version_overview(state="active"),
        "server_time": time.time(),
        "upload": {"max_bytes": MAX_UPLOAD, "field": "file"},
    })


# ---- upload ---------------------------------------------------------------
def _upload(handler, hub, query):
    run_id = _q(query, "run", "")
    if not run_id or not RUN_RE.match(run_id):
        raise ApiError(400, "run_required", "run id is invalid")
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    seg = _int_field(_q(query, "seg", "0"), "seg", 0, 99)
    ctype = handler.headers.get("Content-Type", "")
    if not ctype.lower().startswith("multipart/form-data"):
        raise ApiError(415, "expected_multipart")
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        raise ApiError(411, "content_length_required")
    if length <= 0:
        raise ApiError(411, "content_length_required")
    if length > MAX_UPLOAD + 1024 * 1024:
        raise ApiError(413, "file_too_large",
                       "single upload is capped at %d MB" % (MAX_UPLOAD // (1024 * 1024)))
    name = run_id + ("" if seg == 0 else "-%02d" % seg) + ".mp4"
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    part = ARTIFACTS / (name + ".part")
    final = ARTIFACTS / name
    state = {"written": 0, "files": 0, "handles": []}

    def on_part_start(field, filename):
        if field != "file":
            return lambda chunk: None
        if state["files"]:
            raise MultipartError("only one file part is accepted")
        state["files"] = 1
        fh = open(part, "wb")
        state["handles"].append(fh)

        def sink(chunk):
            state["written"] += len(chunk)
            if state["written"] > MAX_UPLOAD:
                raise UploadTooLarge("file exceeds %d MB" % (MAX_UPLOAD // (1024 * 1024)))
            fh.write(chunk)
        return sink

    try:
        parse_multipart(handler.rfile, ctype, length, on_part_start)
        handler._testapi_body_read = True
        if not state["files"] or not state["written"]:
            raise MultipartError("missing file field")
        _close_handles(state)
        os.replace(str(part), str(final))
    except UploadTooLarge as exc:
        _cleanup_part(part, state)
        raise ApiError(413, "file_too_large", str(exc))
    except (MultipartError, OSError) as exc:
        _cleanup_part(part, state)
        raise ApiError(400, "upload_failed", str(exc))
    files = _run_group_files(run_id)
    total = sum(st.st_size for _, _, st in files)
    if files:
        hub.store.set_run_video(run_id, files[0][1].name, total)
    handler._json({"ok": True, "file": name, "bytes": state["written"],
                   "seg": seg, "segments": len(files), "total_bytes": total}, 200)


def _run_group_files(run_id):
    """All segments of one run ordered by segment number.

    Naming: <run_id>.mp4 for segment 0, <run_id>-NN.mp4 for slices, so the
    shared prefix is the run id and a group can be rebuilt from the dir alone.
    """
    pattern = re.compile(r"^%s(?:-(\d{2}))?\.mp4$" % re.escape(run_id))
    files = []
    for path in ARTIFACTS.glob(run_id + "*.mp4"):
        match = pattern.match(path.name)
        if not match:
            continue
        try:
            files.append((int(match.group(1) or 0), path, path.stat()))
        except OSError:
            pass
    files.sort(key=lambda item: item[0])
    return files


def _close_handles(state):
    for fh in state.get("handles") or []:
        try:
            fh.close()
        except OSError:
            pass
    state["handles"] = []


def _cleanup_part(part, state):
    _close_handles(state)
    try:
        if part.exists():
            part.unlink()
    except OSError:
        pass


# ---- run log segments (stage 5) --------------------------------------------
def _log_upload(handler, hub, query):
    run_id = _q(query, "run", "")
    if not run_id or not RUN_RE.match(run_id):
        raise ApiError(400, "run_required", "run id is invalid")
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    if run["status"] == "cancelled":
        raise ApiError(409, "run_cancelled", "run was cancelled; logs are discarded")
    if run["status"] in LOG_DISCARD_STATUSES:
        raise ApiError(409, "log_discarded", "pass runs keep no logs")
    log_state = run.get("log_state") or "none"
    if log_state == "discarded":
        raise ApiError(409, "log_discarded", "pass runs keep no logs")
    if log_state in ("deleted", "expired"):
        raise ApiError(409, "log_closed", "logs of this run were already removed")
    seg = _int_field(_q(query, "seg", "0"), "seg", 0, 99)
    if seg < 1:
        raise ApiError(400, "seg_invalid", "log segments start at 1")
    name = "%s-%02d.log.gz" % (run_id, seg)
    final = LOG_DIR / name
    if final.exists():
        raise ApiError(409, "already_uploaded", "this segment was already uploaded")
    ctype = handler.headers.get("Content-Type", "")
    if not ctype.lower().startswith("multipart/form-data"):
        raise ApiError(415, "expected_multipart")
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        raise ApiError(411, "content_length_required")
    if length <= 0:
        raise ApiError(411, "content_length_required")
    if length > LOG_MAX_UPLOAD + 1024 * 1024:
        raise ApiError(413, "file_too_large",
                       "single log segment is capped at %d MB"
                       % (LOG_MAX_UPLOAD // (1024 * 1024)))
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    part = LOG_DIR / (name + ".part")
    state = {"written": 0, "files": 0, "handles": [], "fields": {}}

    def on_part_start(field, filename):
        if field != "file" or not filename:
            buf = bytearray()

            def collect(chunk):
                if len(buf) < 4096:
                    buf.extend(chunk[:4096 - len(buf)])
            state["fields"][field] = buf
            return collect
        if state["files"]:
            raise MultipartError("only one file part is accepted")
        state["files"] = 1
        fh = open(part, "wb")
        state["handles"].append(fh)

        def sink(chunk):
            state["written"] += len(chunk)
            if state["written"] > LOG_MAX_UPLOAD:
                raise UploadTooLarge("file exceeds %d MB"
                                     % (LOG_MAX_UPLOAD // (1024 * 1024)))
            fh.write(chunk)
        return sink

    def field(name_, default=""):
        raw = state["fields"].get(name_)
        if not raw:
            return default
        return raw.decode("utf-8", "replace").strip()[:120]

    try:
        parse_multipart(handler.rfile, ctype, length, on_part_start)
        handler._testapi_body_read = True
        if not state["files"] or not state["written"]:
            raise MultipartError("missing file field")
        _close_handles(state)
        if final.exists():
            raise ApiError(409, "already_uploaded")
        os.replace(str(part), str(final))
    except UploadTooLarge as exc:
        _cleanup_part(part, state)
        raise ApiError(413, "file_too_large", str(exc))
    except ApiError:
        _cleanup_part(part, state)
        raise
    except (MultipartError, OSError) as exc:
        _cleanup_part(part, state)
        raise ApiError(400, "upload_failed", str(exc))
    try:
        lines = int(field("lines", "0") or 0)
    except ValueError:
        lines = 0
    kept = hub.store.upsert_log_segment(
        run_id, seg, field("pkg", run.get("pkg") or ""), state["written"],
        lines, field("started_at"), field("ended_at"))
    if not kept:
        # 与结单竞速：文件落盘时 run 已转为 pass/discarded，立刻删掉。
        try:
            final.unlink()
        except OSError:
            pass
        raise ApiError(409, "log_discarded", "pass runs keep no logs")
    handler._json({"ok": True, "file": name, "seg": seg,
                   "bytes": state["written"], "lines": lines}, 200)


def _serve_log(handler, name):
    if not LOG_FILE_RE.match(name):
        return _error(handler, 404, "log_not_found")
    path = LOG_DIR / name
    try:
        if path.resolve().parent != LOG_DIR.resolve():
            return _error(handler, 404, "log_not_found")
        data = path.read_bytes()
    except OSError:
        return _error(handler, 404, "log_not_found")
    handler.send_response(200)
    handler.send_header("Content-Type", "application/gzip")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    if handler.command == "HEAD":
        return
    try:
        handler.wfile.write(data)
    except OSError:
        handler.close_connection = True


def _delete_logs(handler, hub, run_id):
    if not RUN_RE.match(run_id):
        raise ApiError(400, "run_required", "run id is invalid")
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    removed = _purge_log_group(hub, run_id)
    handler._json({"ok": True, "run_id": run_id, "removed": removed}, 200)


def _delete_run_video(handler, hub, run_id):
    """Delete every segment of one run from the results page.

    Manual cleanup of long-idle recordings: the whole group goes at once so
    a single segment can never be left behind as an orphan. 409 means the
    file is still open somewhere (usually the player modal).
    """
    if not RUN_RE.match(run_id):
        raise ApiError(400, "run_required", "run id is invalid")
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    files = _run_group_files(run_id)
    parts = list(ARTIFACTS.glob(run_id + "*.mp4.part"))
    if not files and not parts:
        raise ApiError(404, "video_not_found")
    total = 0
    removed = 0
    for _, _, st in files:
        total += st.st_size
    for _, path, _ in files:
        try:
            path.unlink()
            removed += 1
        except FileNotFoundError:
            pass
        except OSError:
            raise ApiError(409, "video_busy", "video is in use; close the player first")
    for path in parts:
        try:
            path.unlink()
        except OSError:
            pass
    hub.store.delete_video_group(run_id)
    handler._json({"ok": True, "run_id": run_id, "files": removed,
                   "bytes": total}, 200)


def purge_logs(store, days=0, limit_gb=0, logs_dir=None, now=None):
    """Log files follow the video rules: age first, then total size, and a
    run's segments are always removed as one group.

    Called with 0/0 (the default) it deletes nothing at all -- not even
    leftover *.part uploads -- because automatic cleanup is opt-in now.
    """
    root = Path(logs_dir) if logs_dir else LOG_DIR
    now = time.time() if now is None else now
    result = {"removed": [], "freed_bytes": 0, "remaining_bytes": 0,
              "parts_removed": 0, "groups_removed": 0}
    if not root.is_dir():
        return result
    if float(days or 0) <= 0 and float(limit_gb or 0) <= 0:
        return result
    for p in root.glob("*.part"):
        try:
            if now - p.stat().st_mtime > LOG_PART_TTL:
                p.unlink()
                result["parts_removed"] += 1
        except OSError:
            pass
    groups = {}
    pattern = re.compile(
        r"^([0-9]{8}-[0-9]{6}-[0-9a-f]{4})(?:-\d{2})?\.log\.gz$")
    for p in root.glob("*.log.gz"):
        m = pattern.match(p.name)
        if not m:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        groups.setdefault(m.group(1), []).append((p, st))
    if not groups:
        return result
    newest = {k: max(st.st_mtime for _, st in v) for k, v in groups.items()}
    total = sum(st.st_size for v in groups.values() for _, st in v)
    order = sorted(groups, key=lambda k: newest[k])
    for run_id in order:
        if days and now - newest[run_id] > float(days) * 86400:
            result["freed_bytes"] += sum(st.st_size for _, st in groups[run_id])
            for p, _ in groups[run_id]:
                try:
                    p.unlink()
                    result["removed"].append(p.name)
                except OSError:
                    pass
            store.expire_log_group(run_id)
            result["groups_removed"] += 1
            groups[run_id] = []
    total -= result["freed_bytes"]
    limit = int(float(limit_gb) * 1024 ** 3)
    for run_id in order:
        if not limit or total <= limit:
            break
        if not groups[run_id]:
            continue
        size = sum(st.st_size for _, st in groups[run_id])
        for p, _ in groups[run_id]:
            try:
                p.unlink()
                result["removed"].append(p.name)
            except OSError:
                pass
        store.expire_log_group(run_id)
        total -= size
        result["freed_bytes"] += size
        result["groups_removed"] += 1
    result["remaining_bytes"] = max(0, total)
    return result


# ---- artifact retention ---------------------------------------------------
def purge_artifacts(store, days=0, limit_gb=0, artifacts=None, now=None):
    """Double cap: delete by age first, then oldest-first until under the size.

    Videos of one run are one group: a group is removed whole, never leaving
    later segments behind, and the run row keeps its history with
    video_state=expired.

    Called with 0/0 (the default) it deletes nothing at all -- not even
    leftover *.part uploads -- because automatic cleanup is opt-in now.
    """
    root = Path(artifacts) if artifacts else ARTIFACTS
    now = time.time() if now is None else now
    result = {"removed": [], "freed_bytes": 0, "remaining_bytes": 0,
              "parts_removed": 0, "groups_removed": 0}
    if not root.is_dir():
        return result
    if float(days or 0) <= 0 and float(limit_gb or 0) <= 0:
        return result
    for p in root.glob("*.part"):
        try:
            if now - p.stat().st_mtime > PART_TTL:
                p.unlink()
                result["parts_removed"] += 1
        except OSError:
            pass
    groups = {}
    for path in root.glob("*.mp4"):
        if not VIDEO_RE.match(path.name):
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        run_id = re.sub(r"(?:-\d{2})?\.mp4$", "", path.name)
        groups.setdefault(run_id, []).append((path, st))
    if not groups:
        return result
    newest = {rid: max(st.st_mtime for _, st in items)
              for rid, items in groups.items()}
    total = sum(st.st_size for items in groups.values() for _, st in items)

    def drop_group(run_id):
        freed = 0
        for path, st in groups[run_id]:
            try:
                path.unlink()
            except OSError:
                continue
            freed += st.st_size
            result["removed"].append(path.name)
        store.expire_video_group(run_id)
        result["freed_bytes"] += freed
        result["groups_removed"] += 1
        return freed

    if days and float(days) > 0:
        cutoff = now - float(days) * 86400
        for run_id in [r for r, stamp in newest.items() if stamp < cutoff]:
            total -= drop_group(run_id)
            groups.pop(run_id, None)
            newest.pop(run_id, None)
    if limit_gb and float(limit_gb) > 0:
        limit = int(float(limit_gb) * 1024 ** 3)
        for run_id in sorted(newest, key=lambda r: newest[r]):
            if total <= limit:
                break
            total -= drop_group(run_id)
    result["remaining_bytes"] = max(0, total)
    return result


# ---- storage warnings -----------------------------------------------------
def _dir_bytes(root, pattern):
    total = 0
    try:
        for p in Path(root).glob(pattern):
            try:
                total += p.stat().st_size
            except OSError:
                continue
    except OSError:
        pass
    return total


def storage_report(hub, now=None):
    """Read-only sizes plus the warning state; nothing here deletes a file.

    The warning lines are the old automatic-deletion quotas: crossing them
    only tells the operator to export and delete by hand.
    """
    videos = _dir_bytes(ARTIFACTS, "*.mp4")
    logs = _dir_bytes(LOG_DIR, "*.log.gz")
    db_path = Path(getattr(hub.store, "path", "") or "")
    try:
        db_bytes = db_path.stat().st_size if db_path.is_file() else 0
    except OSError:
        db_bytes = 0
    try:
        usage = shutil.disk_usage(str(ARTIFACTS))
        disk_total, disk_free = usage.total, usage.free
    except OSError:
        disk_total = disk_free = 0
    video_warn = float(getattr(hub, "warn_video_bytes", 0) or 0)
    log_warn = float(getattr(hub, "warn_log_bytes", 0) or 0)
    free_warn = float(getattr(hub, "warn_free_bytes", 0) or 0)
    items = [
        {"key": "videos", "label": "测试视频", "bytes": videos,
         "warn_bytes": video_warn, "warn": bool(video_warn and videos >= video_warn),
         "action": "在「结果」页逐条下载视频，导出后手动删除"},
        {"key": "logs", "label": "性能日志", "bytes": logs,
         "warn_bytes": log_warn, "warn": bool(log_warn and logs >= log_warn),
         "action": "在「结果」页打开日志弹层下载，导出后整组删除"},
        {"key": "disk_free", "label": "磁盘剩余", "bytes": disk_free,
         "warn_bytes": free_warn, "lower_better": True,
         "warn": bool(free_warn and disk_total and disk_free < free_warn),
         "action": "导出后在本机手动删除 server/artifacts 与 server/logs 里的旧文件"},
    ]
    return {
        "ok": True,
        "warn": any(i["warn"] for i in items),
        "items": items,
        "database_bytes": db_bytes,
        "disk_total": disk_total,
        "paths": {"videos": str(ARTIFACTS), "logs": str(LOG_DIR),
                  "database": str(db_path)},
        "auto_delete": False,
        "hint": "自动清理已关闭：达到预警线不会删除任何文件，请导出后手动删除。",
    }


# ---- dispatch -------------------------------------------------------------
def _has_unread_body(handler, method):
    if method not in ("POST", "PUT", "PATCH"):
        return False
    try:
        return int(handler.headers.get("Content-Length") or 0) > 0
    except ValueError:
        return True


def _drain_body(handler):
    """Swallow a small unread body so the client can still read our error.

    Closing with unread bytes pending turns into a TCP reset on Windows and
    the caller sees ConnectionAborted instead of the JSON error; a huge body
    (a rejected 500 MB upload) is still cheapest to abort.
    """
    try:
        left = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        return False
    if left <= 0:
        return True
    if left > 8 * 1024 * 1024:
        return False
    while left > 0:
        chunk = handler.rfile.read(min(65536, left))
        if not chunk:
            return False
        left -= len(chunk)
    handler._testapi_body_read = True
    return True


def _drop_body(handler):
    """Consume and discard a request body the handler does not need.

    HTTP/1.1 keeps the socket open, so any unread byte is parsed as the next
    request line (`{}GET /api/test/bootstrap` -> 501). Handlers that ignore
    the body must call this; handle() also calls it as a safety net.
    """
    try:
        left = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        handler.close_connection = True
        return
    if left <= 0:
        handler._testapi_body_read = True
        return
    if left > MAX_JSON_BODY:
        # A body this large that the handler ignored is not worth slurping.
        handler.close_connection = True
        return
    while left > 0:
        chunk = handler.rfile.read(min(65536, left))
        if not chunk:
            handler.close_connection = True
            return
        left -= len(chunk)
    handler._testapi_body_read = True


def handle(handler, method, path, query):
    hub = handler.server.hub
    handler._testapi_body_read = False
    try:
        if path in ("/test.html", "/test.js"):
            return _serve_static(handler, path)
        if not path.startswith("/api/test/"):
            return _error(handler, 404, "not_found")
        if _q(query, "token") != hub.token:
            return _error(handler, 401, "bad_token")
        route = path[len("/api/test/"):].strip("/")
        # Every authenticated call may carry the executor's station identity.
        # The dedicated heartbeat route records its own beat as source="app";
        # skipping the generic hook here avoids counting one beat twice.
        if not (method == "POST" and route == "stations/heartbeat"):
            _note_app_identity(handler, hub, query)
        store = hub.store

        if method in ("GET", "HEAD"):
            if route == "bootstrap":
                return _bootstrap(handler, hub)
            if route == "cases":
                return _list_cases(handler, hub, query)
            if route == "cases/tree":
                return _case_tree(handler, hub, query)
            if route == "cases/types":
                return _case_types(handler, hub, query)
            if route == "cases/ids":
                return _case_ids(handler, hub, query)
            if route == "cases/import/template":
                return _import_template(handler)
            m = re.fullmatch(r"cases/(\d+)", route)
            if m:
                row = store.get_case(int(m.group(1)))
                if not row:
                    return _error(handler, 404, "case_not_found")
                return handler._json({"case": _case_out(row)})
            m = re.fullmatch(r"cases/(\d+)/impact", route)
            if m:
                return _case_impact(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"versions/(\d+)/(diff|unpulled)", route)
            if m:
                if m.group(2) == "diff":
                    return _version_diff(handler, hub, int(m.group(1)))
                return _version_unpulled(handler, hub, int(m.group(1)))
            if route == "projects":
                return _list_projects(handler, hub, query)
            m = re.fullmatch(r"projects/(\d+)/versions", route)
            if m:
                return _project_versions(handler, hub, int(m.group(1)), query)
            if route == "versions":
                return _list_versions(handler, hub, query)
            if route == "assignments":
                return _list_assignments(handler, hub, query)
            if route == "assignments/summary":
                _, version_id = _scope_args(query)
                if not version_id:
                    raise ApiError(400, "version_id_required")
                try:
                    return handler._json(hub.store.assignment_summary(version_id))
                except ValueError as exc:
                    raise ApiError(400, str(exc))
            if route == "tasks":
                return _tasks(handler, hub, query)
            if route == "results":
                return _results(handler, hub, query)
            if route == "results/history":
                return _results_history(handler, hub, query)
            if route == "runs/completed":
                return _runs_completed(handler, hub, query)
            if route == "persons":
                return _list_persons(handler, hub, query)
            if route == "stations":
                return _list_stations(handler, hub)
            if route == "connections":
                return _connections(handler, hub)
            if route == "recorders":
                return _list_recorders(handler, hub, query)
            if route == "home":
                return _home(handler, hub)
            if route == "storage":
                return handler._json(storage_report(hub))
            if route == "app/version":
                return _app_version(handler, query)
            m = re.fullmatch(r"app/download/([^/]+)/(.+)", route)
            if m:
                return _app_download(handler, m.group(1).lower(), m.group(2))
            m = re.fullmatch(r"video/(.+)", route)
            if m:
                return _serve_video(handler, unquote(m.group(1)))
            m = re.fullmatch(r"log/(.+)", route)
            if m:
                return _serve_log(handler, unquote(m.group(1)))
            return _error(handler, 404, "not_found")

        if method == "POST":
            if route == "app/report":
                return _app_report(handler, hub)
            if route == "cases":
                return _create_case(handler, hub)
            if route == "cases/import":
                return _import_cases(handler, hub, query)
            if route == "assignments/preview":
                return _assignment_preview(handler, hub)
            if route == "assignments":
                return _create_assignments(handler, hub)
            m = re.fullmatch(r"assignments/(\d+)/rerun", route)
            if m:
                return _rerun_assignment(handler, hub, int(m.group(1)))
            if route == "versions":
                return _create_version(handler, hub)
            if route == "projects":
                return _create_project(handler, hub)
            m = re.fullmatch(r"versions/(\d+)/(pull|append)", route)
            if m:
                return _version_pull(handler, hub, int(m.group(1)),
                                     append=m.group(2) == "append")
            m = re.fullmatch(r"cases/(\d+)/restore", route)
            if m:
                body = _json_body(handler) if _has_unread_body(handler, method) else {}
                vid = _int_field(body.get("version_id") or 0, "version_id", 1)
                try:
                    return handler._json(hub.store.restore_case(vid, int(m.group(1))))
                except ValueError as exc:
                    raise ApiError(400, str(exc))
            if route == "runs":
                return _create_run(handler, hub)
            if route == "persons":
                return _create_person(handler, hub)
            if route == "stations":
                return _create_station(handler, hub)
            if route == "stations/heartbeat":
                return _station_heartbeat(handler, hub, query)
            if route == "upload":
                return _upload(handler, hub, query)
            if route == "log/upload":
                return _log_upload(handler, hub, query)
            m = re.fullmatch(r"runs/([^/]+)/result", route)
            if m:
                return _run_result(handler, hub, m.group(1))
            m = re.fullmatch(r"runs/([^/]+)/cancel", route)
            if m:
                return _run_cancel(handler, hub, m.group(1))
            m = re.fullmatch(r"runs/([^/]+)/rec", route)
            if m:
                return _run_rec(handler, hub, m.group(1))
            return _error(handler, 404, "not_found")

        if method in ("PUT", "DELETE"):
            m = re.fullmatch(r"logs/([^/]+)", route)
            if m and method == "DELETE":
                return _delete_logs(handler, hub, unquote(m.group(1)))
            m = re.fullmatch(r"runs/([^/]+)/video", route)
            if m and method == "DELETE":
                return _delete_run_video(handler, hub, unquote(m.group(1)))
            m = re.fullmatch(r"recorders/([^/]+)", route)
            if m and method == "PUT":
                return _rename_recorder(handler, hub, unquote(m.group(1)))
            m = re.fullmatch(r"projects/(\d+)", route)
            if m and method == "PUT":
                return _update_project(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"versions/(\d+)", route)
            if m and method == "PUT":
                return _update_version(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"cases/(\d+)", route)
            if m and method in ("PUT", "DELETE"):
                rid = int(m.group(1))
                row = store.get_case(rid)
                if not row:
                    return _error(handler, 404, "case_not_found")
                version_arg = _q(query, "version_id", "")
                if method == "DELETE":
                    vid = _int_field(version_arg, "version_id", 0) if version_arg else 0
                    ver = store.get_version(vid) if vid else None
                    if ver and ver["kind"] != "baseline":
                        try:
                            return handler._json(dict(
                                hub.store.drop_case(vid, rid), ok=True, dropped=True))
                        except ValueError as exc:
                            # 本版新增的用例没有基线来源，只能整条删除
                            if str(exc) != "drop_added_not_allowed" or \
                                    int(row.get("version_id") or 0) != vid:
                                raise ApiError(400, str(exc))
                            affected = store.affected_versions(rid)
                            store.delete_case(rid)
                            return handler._json({"ok": True, "id": rid, "dropped": False,
                                                  "affected_versions": affected})
                    affected = store.affected_versions(rid)
                    store.delete_case(rid)
                    return handler._json({"ok": True, "id": rid, "dropped": False,
                                          "affected_versions": affected})
                body = _json_body(handler)
                fields = {}
                if "title" in body:
                    title = _text(body["title"], 200)
                    if not title:
                        raise ApiError(400, "title_required")
                    fields["title"] = title
                if "suite" in body:
                    fields["suite"] = _text(body["suite"], 100)
                if "precondition" in body:
                    fields["precondition"] = str(body["precondition"] or "")[:2000]
                if "expected" in body:
                    fields["expected"] = str(body["expected"] or "")[:2000]
                if "steps" in body:
                    merged = dict(body)
                    merged.setdefault("title", row["title"] or "x")
                    fields["steps"] = _case_payload(merged)["steps"]
                if "priority" in body:
                    try:
                        fields["priority"] = int(body["priority"])
                    except (TypeError, ValueError):
                        raise ApiError(400, "priority_invalid")
                    if fields["priority"] not in (1, 2, 3):
                        raise ApiError(400, "priority_invalid")
                if "enabled" in body:
                    fields["enabled"] = 1 if body["enabled"] else 0
                for key in ("case_no", "case_type", "case_type_raw",
                            "module_l1", "module_l2", "module_l3"):
                    if key in body:
                        fields[key] = _text(body[key], 100)
                for key, limit in (("test_item", 200), ("design_method", 100),
                                   ("coverage", 2000), ("body_action", 2000),
                                   ("test_data", 2000), ("overlap_refs", 500),
                                   ("requirement_ref", 500)):
                    if key in body:
                        fields[key] = str(body[key] or "")[:limit]
                vid = _int_field(body.get("version_id") or version_arg or 0,
                                 "version_id", 0)
                try:
                    result = store.update_case(rid, fields, version_id=vid)
                except ValueError as exc:
                    raise ApiError(409, str(exc))
                case = store.get_case(result["case_id"])
                affected = store.affected_versions(result["case_id"])
                return handler._json({"ok": True, "case": _case_out(case),
                                      "result": result,
                                      "affected_versions": affected})
            for entity, getter, updater, deleter in (
                    ("persons", store.get_person, store.update_person, store.delete_person),
                    ("stations", store.get_station, store.update_station,
                     store.delete_station)):
                m = re.fullmatch(r"%s/(\d+)" % entity, route)
                if not m:
                    continue
                rid = int(m.group(1))
                if not getter(rid):
                    return _error(handler, 404, "%s_not_found" % entity[:-1])
                if method == "DELETE":
                    if entity == "stations":
                        if not deleter(rid):
                            return _error(handler, 409, "station_in_use",
                                          "runs reference this station")
                    else:
                        deleter(rid)
                    return handler._json({"ok": True, "id": rid})
                body = _json_body(handler)
                if entity == "persons":
                    fields = {}
                    if "name" in body:
                        name = _text(body["name"], 60)
                        if not name:
                            raise ApiError(400, "name_required")
                        fields["name"] = name
                    if "code" in body:
                        fields["code"] = _text(body["code"], 60)
                    if "active" in body:
                        fields["active"] = 1 if body["active"] else 0
                    try:
                        updater(rid, fields)
                    except sqlite3.IntegrityError:
                        raise ApiError(409, "person_exists")
                    return handler._json({"ok": True, "person": getter(rid)})
                fields = {}
                if "name" in body:
                    name = _text(body["name"], 60)
                    if not name:
                        raise ApiError(400, "name_required")
                    fields["name"] = name
                if "device" in body:
                    device = _text(body["device"], 120)
                    if not device:
                        raise ApiError(400, "device_required")
                    current = getter(rid) or {}
                    if device != (current.get("device") or ""):
                        _require_bindable_device(hub, device)
                    fields["device"] = device
                if "agent_id" in body:
                    fields["agent_id"] = _text(body["agent_id"], 120)
                try:
                    updater(rid, fields)
                except sqlite3.IntegrityError:
                    other = hub.store.station_by_device(device) if "device" in fields else {}
                    raise ApiError(409, "station_device_exists",
                                   "这台设备已经绑在工位「%s」上了，请先在那个工位「改绑设备」或删除它"
                                   % ((other or {}).get("name") or ""))
                return handler._json({"ok": True, "station": getter(rid)})
            m = re.fullmatch(r"assignments/(\d+)", route)
            if m and method == "DELETE":
                outcome = store.delete_assignment(int(m.group(1)))
                if not outcome:
                    return _error(handler, 404, "assignment_not_found")
                return handler._json({"ok": True, "result": outcome})
            return _error(handler, 404, "not_found")

        return _error(handler, 405, "method_not_allowed")
    except ApiError as exc:
        if not handler._testapi_body_read and _has_unread_body(handler, method):
            if not _drain_body(handler):
                handler.close_connection = True
        return _error(handler, exc.status, exc.code, exc.message)
    except (BrokenPipeError, ConnectionResetError):
        handler.close_connection = True
    except Exception as exc:  # noqa: BLE001 - never kill the shared server
        sys.stderr.write("[testapi] %s %s failed: %s\n%s\n" %
                         (method, path, exc, traceback.format_exc()))
        try:
            _error(handler, 500, "internal_error", str(exc))
        except OSError:
            handler.close_connection = True
    finally:
        # Successful handlers that ignore the body (heartbeat, cancel, ...)
        # must not leave bytes behind, or the next keep-alive request on this
        # socket starts with `{}GET ...` and the server answers 501.
        if (not handler._testapi_body_read and not handler.close_connection
                and _has_unread_body(handler, method)):
            _drop_body(handler)
