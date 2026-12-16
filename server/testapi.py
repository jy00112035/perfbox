"""Test-platform HTTP domain: /api/test/*, /test.html, /test.js.

Stage 1 of the test-platform plan. Kept out of app.py on purpose -- app.py only
dispatches by prefix so it does not keep growing. Standard library only:
multipart parsing, Range serving and pagination are handwritten.

Storage lives in storage.Store (same RLock as the sample writers). The Hub is
reached through handler.server.hub; stage 1 never starts a perf session, it
only leaves the fields (runs.session_id / runs.pkg) for stage 3 to fill.
"""

import base64
import csv
import gzip
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import traceback
import uuid
import zipfile
import caseimport
import retention
import report_store
import xlsxout
from report import builder as report_builder
from report import customer as report_customer
from report import data as report_data
from report import names as report_names
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from storage import (BLOCK_TYPES, BUG_BATCH_STATES, BUG_LINK_STATES,
                     BUG_PROBABILITIES, BUG_PROBABILITY_LABELS,
                     BUG_REVIEW_DECISIONS, BUG_REVIEW_REASONS, BUG_SEVERITIES,
                     BUG_SEVERITY_LABELS, BUG_STAGES, BUG_STAGE_LABELS,
                     BUG_STATES, BUG_STATE_LABELS, STAGE_STATE)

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
# 结果页「打包」产物；固定目录便于「打开文件夹」定位，环境变量给自测隔离用。
EXPORTS = Path(os.environ.get("PERFBOX_EXPORTS") or (ROOT / "exports"))
# 同一时间只让一个线程写 zip：大录像复制耗时，两个请求共用 .part 会互相踩。
_PACKAGE_LOCK = threading.Lock()
# 客户 bug 系统单附件 150MB：按 140MB 控，留 10MB 余量。
BUG_PACKAGE_LIMIT = 140 * 1000 * 1000
# 每个分包的目标大小；小于上限，给 ZIP 头、README 和关键帧对齐留余量。
BUG_PACKAGE_TARGET = 125 * 1000 * 1000
# 总包低于这个值仍走原来的单包下载。
BUG_PACKAGE_SINGLE_MAX = 130 * 1000 * 1000
# 单个视频文件超过这个值才用 ffmpeg 切；否则原样放进分包。
VIDEO_SPLIT_THRESHOLD = 130 * 1000 * 1000
FFMPEG_TIMEOUT = 900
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

# ---- self-service access -----------------------------------------------------
# 设备自助接入收敛为唯一入口：工位账号（每工位一个、三端共用）登录换长期
# token。配对码已删除；共享 token 只作内网兼容，不再用于公网接入。
PAIR_PURPOSES = ("collector", "executor", "recorder")
PAIR_PURPOSE_LABELS = {"collector": "采集端", "executor": "执行端",
                       "recorder": "录制端"}
PAIR_DEVICE_SEEN_SECONDS = 30
# 工位账号未绑被测设备时，工位 device 的占位值；agent hello 一上报真实序列号
# 就被覆盖（见 app.py on_agent_message）。
STATION_UNBOUND_PREFIX = "unbound-"
_BUNDLE_CACHE = {}
_BUNDLE_LOCK = threading.Lock()

MAX_UPLOAD = 500 * 1024 * 1024      # single-file cap, --artifact-max-mb
PART_TTL = 24 * 3600                # leftover *.part is a failed upload
VIDEO_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}(?:-[0-9]{2})?\.mp4$")
RUN_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")
# 帮助中心：只认 help/ 下一层的 html 与 json，避免 ../ 穿越到别的静态文件。
HELP_FILE_RE = re.compile(r"^help/[A-Za-z0-9][A-Za-z0-9._-]*\.(html|json)$")
RESULT_STATUSES = ("pass", "fail", "skip", "blocked", "duplicate")
# 重复 bug 弹框：默认两段各列 10 条；搜索最多返回 50 条。
DUP_CANDIDATE_LIMIT = 10
DUP_SEARCH_LIMIT = 50
LOG_STATES = ("none", "pending", "uploaded", "partial", "failed",
              "expired", "deleted", "discarded")
VIDEO_STATES = ("none", "pending", "uploaded", "expired", "deleted", "discarded")
MAX_JSON_BODY = 1024 * 1024
MAX_IMPORT = 5 * 1024 * 1024          # Excel/CSV import cap (design §7)
REPORT_CUSTOMER_MAX = 5 * 1024 * 1024  # 客户清单上限
REPORT_FIELD_MAX = 4000              # perf_modules / long_session_id 文本上限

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

# ---- 工位会话 (V1) ---------------------------------------------------------
# 「登录」和「占工位」拆开：归属只认 workstation_sessions 里进行中的那条。
WS_HEARTBEAT_SECONDS = 20        # 执行端/采集端上报间隔（文案用）
WS_OFFLINE_SECONDS = 60          # 连丢 3 次判离线
WS_STALE_SECONDS = 600           # 离线宽限 10 分钟后转残留
WS_BIND_TTL = 600                # 绑定码 10 分钟
WS_HANDOVER_TTL = 180            # 交接申请 3 分钟
WS_BIND_FAIL_LIMIT = 10          # 同 IP 1 分钟内允许的错误次数
WS_BIND_FAIL_WINDOW = 60
WS_STATE_LABELS = {"ACTIVE": "占用中", "UNVERIFIED": "占用中", "OFFLINE": "离线占用",
                   "STALE": "异常残留", "CLOSED": "已结束", "IDLE": "空闲",
                   "LOCKED": "维修"}
WS_CLOSE_LABELS = {
    "user_logout": "本人结束", "heartbeat_timeout": "心跳超时释放",
    "force_release": "管理员强制释放", "handover": "交接",
    "admin_takeover": "管理员接管", "takeover_after_timeout": "申请超时后接管",
    "abnormal": "残留回收",
}
WS_RELEASE_REASONS = {
    "handover_user": "更换使用者", "device_issue": "设备异常",
    "maintenance": "工位维护", "session_stuck": "会话卡死", "other": "其他",
}
_BIND_FAIL_LOCK = threading.Lock()
_BIND_FAILS = {}                 # client ip -> [失败时间戳]

# ---- accounts / sessions (M1) ---------------------------------------------
# Simple bearer tokens, no cookies (design §4.3): the web page keeps the token
# in sessionStorage, the App in SharedPreferences. Only the SHA-256 of a token
# is stored, so a leaked DB cannot be replayed as a login.
ROLES = ("admin", "lead", "tester")
ROLE_LABELS = {"admin": "管理员", "lead": "测试负责人", "tester": "测试员"}
SESSION_IDLE_SECONDS = 12 * 3600        # sliding idle timeout
SESSION_ABSOLUTE_SECONDS = 30 * 86400   # hard cap regardless of activity
# Browsers keep the session in an HttpOnly cookie; the CSRF cookie is readable
# so the page can echo it back in a header (double-submit). Both get the Secure
# flag only when the request really arrived over TLS, so a plain-HTTP LAN
# install keeps working while the public HTTPS deployment does not leak them.
SESSION_COOKIE = "perfbox_session"
CSRF_COOKIE = "perfbox_csrf"
CSRF_HEADER = "X-CSRF-Token"
UNSAFE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 64
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SECONDS = 300
PBKDF2_ITERATIONS = 240000
# Routes reachable while the account still has to change its first password.
MUST_CHANGE_ALLOWED = ("auth/me", "auth/password", "auth/logout")
# New-domain routes the legacy shared token may never touch (design §4.5).
# Pairing/revocation is explicitly here: a paired device token resolves as a
# legacy principal too, and must never be able to mint codes or revoke peers.
LEGACY_DENY_PREFIXES = ("bugs", "stats", "regressions", "auth/", "pair",
                         "device", "reports")


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt,
                                 PBKDF2_ITERATIONS)
    return "pbkdf2_sha256$%d$%s$%s" % (
        PBKDF2_ITERATIONS, base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"))


def verify_password(password, stored):
    try:
        algo, rounds, salt_b64, hash_b64 = str(stored or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt,
                                     int(rounds))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def session_token_hash(token):
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def password_problem(password):
    """Return an error code for an unacceptable password, else ''."""
    if len(password or "") < PASSWORD_MIN_LENGTH:
        return "password_too_short"
    if len(password or "") > PASSWORD_MAX_LENGTH:
        return "password_too_long"
    if password.strip() != password:
        return "password_trim"
    return ""


def _bearer_token(handler):
    raw = str(handler.headers.get("Authorization") or "").strip()
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


def _cookie_value(handler, name):
    raw = str(handler.headers.get("Cookie") or "")
    for part in raw.split(";"):
        key, _, value = part.partition("=")
        if key.strip() == name:
            return unquote(value.strip())
    return ""


def request_is_https(handler):
    """True when the browser reached us over TLS, directly or through the proxy.

    A reverse proxy terminates TLS and forwards plain HTTP, so the socket alone
    is not enough: X-Forwarded-Proto is the signal nginx sets. Without either
    (a direct LAN http install) the cookies must stay usable, so no Secure.
    """
    if isinstance(getattr(handler, "connection", None), ssl.SSLSocket):
        return True
    proto = str(handler.headers.get("X-Forwarded-Proto") or "")
    return proto.split(",")[0].strip().lower() == "https"


def _set_cookie_headers(handler, token, csrf, max_age=None):
    """HttpOnly session cookie + readable double-submit CSRF cookie."""
    age = int(max_age if max_age is not None else SESSION_ABSOLUTE_SECONDS)
    secure = "; Secure" if request_is_https(handler) else ""
    return [
        "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d%s"
        % (SESSION_COOKIE, token, age, secure),
        "%s=%s; Path=/; SameSite=Strict; Max-Age=%d%s"
        % (CSRF_COOKIE, csrf, age, secure),
    ]


def _clear_cookie_headers(handler):
    secure = "; Secure" if request_is_https(handler) else ""
    return [
        "%s=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0%s"
        % (SESSION_COOKIE, secure),
        "%s=; Path=/; SameSite=Strict; Max-Age=0%s" % (CSRF_COOKIE, secure),
    ]


def _same_origin(handler):
    origin = str(handler.headers.get("Origin") or "").strip()
    if not origin:
        return True
    return urlparse(origin).netloc == str(handler.headers.get("Host") or "")


def csrf_required(handler, principal):
    """True when a cookie-authenticated unsafe request lacks a valid CSRF token.

    Bearer/legacy-token clients (App, agent, scripts) are never asked for a
    CSRF header: they do not ride on ambient browser credentials.
    """
    if not principal or principal.get("via") != "cookie":
        return False
    if handler.command not in UNSAFE_METHODS:
        return False
    if not _same_origin(handler):
        return True
    sent = str(handler.headers.get(CSRF_HEADER) or "")
    expected = _cookie_value(handler, CSRF_COOKIE)
    return not (sent and expected and hmac.compare_digest(sent, expected))


def _client_ip(handler):
    return str(handler.client_address[0] if handler.client_address else "")[:64]


# ---- self-service pairing helpers -----------------------------------------
def paired_device_out(row):
    return {
        "id": int(row.get("id") or 0),
        "purpose": row.get("purpose") or "",
        "purpose_label": PAIR_PURPOSE_LABELS.get(row.get("purpose") or "", ""),
        "station_id": int(row.get("station_id") or 0),
        "station_name": row.get("station_name") or "",
        "station_device": row.get("station_device") or "",
        "name": row.get("name") or "",
        "device_key": row.get("device_key") or "",
        "version": row.get("version") or "",
        "account_id": int(row.get("account_id") or 0),
        "created_at": float(row.get("created_at") or 0),
        "last_seen_at": float(row.get("last_seen_at") or 0),
        "last_ip": row.get("last_ip") or "",
        "revoked_at": float(row.get("revoked_at") or 0),
        "online": False,
    }


def _token_hash(token):
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def device_account_out(row, person=None):
    now = time.time()
    return {
        "id": int(row.get("id") or 0),
        "username": row.get("username") or "",
        "station_id": int(row.get("station_id") or 0),
        "station_name": row.get("station_name") or "",
        "note": row.get("note") or "",
        "default_person_id": int(row.get("default_person_id") or 0),
        "default_person_name": (person or {}).get("name") or "",
        "status": ("revoked" if float(row.get("revoked_at") or 0) > 0
                   else "active"),
        "created_at": float(row.get("created_at") or 0),
        "last_login_at": float(row.get("last_login_at") or 0),
        "revoked_at": float(row.get("revoked_at") or 0),
        "devices": [],
    }


def device_from_token(hub, token):
    """A live paired-device row for `token`, or {} (unknown/revoked)."""
    token = str(token or "").strip()
    if not token:
        return {}
    try:
        row = hub.store.paired_device_by_token(_token_hash(token))
    except Exception:  # noqa: BLE001 - auth must never 500
        return {}
    if not row or float(row.get("revoked_at") or 0) > 0:
        return {}
    return row


def note_device_seen(hub, device, ip="", now=None):
    """Persist "last connected" at most once per PAIR_DEVICE_SEEN_SECONDS."""
    if not device:
        return
    now = time.time() if now is None else float(now)
    did = int(device.get("id") or 0)
    if did <= 0:
        return
    seen = getattr(hub, "device_seen", None)
    if seen is None:
        seen = hub.device_seen = {}
    if now - float(seen.get(did) or 0) < PAIR_DEVICE_SEEN_SECONDS:
        return
    seen[did] = now
    try:
        hub.store.touch_paired_device(did, ip, now)
    except Exception:  # noqa: BLE001
        pass


def _request_origin(handler):
    """(http origin, ws origin) for the domain the browser/device used.

    Behind a TLS reverse proxy X-Forwarded-Proto is https, so the injected
    collector bundle points at wss:// and never at the plain ws:// port.
    """
    host = str(handler.headers.get("Host") or "").strip()
    if not host:
        host = "127.0.0.1"
    proto = str(handler.headers.get("X-Forwarded-Proto") or "").split(",")[0]
    secure = proto.strip().lower() in ("https", "wss")
    ws_host = host
    default = "443" if secure else "80"
    if ws_host.endswith(":" + default):
        ws_host = ws_host[: -len(default) - 1]
    return ("%s://%s" % ("https" if secure else "http", host),
            "%s://%s" % ("wss" if secure else "ws", ws_host))


def _collector_meta():
    """Version (agent code hash) and mtime of the Windows collector bundle."""
    try:
        from common.version import code_hash
        version = code_hash(ROOT.parent / "agent", ROOT.parent / "common")
    except Exception:  # noqa: BLE001
        version = ""
    newest = 0.0
    for folder in ("agent", "common"):
        for path in (ROOT.parent / folder).glob("*.py"):
            try:
                newest = max(newest, path.stat().st_mtime)
            except OSError:
                continue
    return version, newest


def _collector_bundle(http_origin, ws_origin):
    """Build (or reuse) the collector zip with this domain injected, no token."""
    server_url = ws_origin + "/ws?role=agent&token="
    key = (server_url, _collector_meta()[0])
    with _BUNDLE_LOCK:
        hit = _BUNDLE_CACHE.get(key)
        if hit is not None:
            return hit
    tools = str(ROOT.parent / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import make_bundle  # noqa: E402 - stdlib-only build helper in tools/
    blob = make_bundle.build_bundle_bytes(server_url)
    with _BUNDLE_LOCK:
        if len(_BUNDLE_CACHE) > 8:
            _BUNDLE_CACHE.clear()
        _BUNDLE_CACHE[key] = blob
    return blob


def _public_packages(handler):
    """Public catalogue: executor APK, recorder APK, collector Windows bundle.

    No token, no credentials: the page only ever exposes install packages.
    """
    http_origin, ws_origin = _request_origin(handler)
    out = []
    for app, label in (("executor", "执行端 APK"), ("recorder", "录制端 APK")):
        data, policy = _read_manifest(app)
        item = {"kind": app, "label": label, "available": False,
                "version": "", "version_code": 0, "size": 0, "updated_at": 0,
                "url": "/api/public/download/%s" % app, "notes": "",
                "sha256": "", "policy": policy}
        if data:
            latest = data["latest"]
            try:
                mtime = (APK_DIR / app / str(latest["file"])).stat().st_mtime
            except OSError:
                mtime = 0
            item.update({
                "available": True, "version": str(latest["name"]),
                "version_code": int(latest["code"]), "size": int(latest["size"]),
                "updated_at": max(float(latest.get("published_at") or 0), mtime),
                "notes": latest.get("notes") or "",
                "sha256": str(latest["sha256"]).lower(),
            })
        out.append(item)
    version, mtime = _collector_meta()
    size = 0
    try:
        size = len(_collector_bundle(http_origin, ws_origin))
    except Exception:  # noqa: BLE001 - catalogue must stay readable
        size = 0
    out.append({
        "kind": "collector", "label": "采集端 Windows 部署包",
        "available": bool(version), "version": version,
        "version_code": 0, "size": size, "updated_at": mtime,
        "url": "/api/public/download/collector", "notes": "",
        "sha256": "", "policy": "ok",
    })
    handler._json({"packages": out, "server": http_origin,
                   "generated_at": time.time()})


def _public_download(handler, kind):
    """Serve a published APK, or the dynamically built collector bundle."""
    kind = (kind or "").strip().lower()
    if kind in APP_NAMES:
        data, _policy = _read_manifest(kind)
        if not data:
            return _error(handler, 404, "package_not_available")
        return _serve_apk_file(handler, kind, str(data["latest"]["file"]))
    if kind == "collector":
        http_origin, ws_origin = _request_origin(handler)
        blob = _collector_bundle(http_origin, ws_origin)
        handler._send(blob, "application/zip", 200, {
            "Content-Disposition": 'attachment; filename="perfbox-executor.zip"'})
        return
    return _error(handler, 404, "package_not_available")


def _serve_apk_file(handler, app, name):
    """Same Range-aware serving as the authenticated update channel."""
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
    handler.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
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


def _device_login(handler, hub):
    """Device-side account login: 工位账号 + 密码 -> 长期 token（无需配对码）。

    每工位一个账号、采集端/执行端/录制端共用。同一账号同一用途已有活跃设备时
    「踢旧」：旧 token 立即失效、旧 WS 立即断开，新的顶上来；不同用途互不干扰，
    保证三端能同时在线组成工作台。
    """
    body = _json_body(handler)
    username = _text(body.get("username"), 64)
    password = str(body.get("password") or "")
    purpose = str(body.get("purpose") or "").strip().lower()
    if not username or not password:
        raise ApiError(400, "credentials_required", "请输入设备账号和密码")
    if purpose not in PAIR_PURPOSES:
        raise ApiError(400, "purpose_invalid", "用途不合法")
    account = hub.store.device_account(username)
    if not account:
        raise ApiError(401, "invalid_credentials", "账号或密码不正确")
    if float(account.get("revoked_at") or 0) > 0:
        raise ApiError(403, "account_revoked", "设备账号已被吊销，请联系管理员")
    now = time.time()
    locked_until = float(account.get("locked_until") or 0)
    if locked_until > now:
        raise ApiError(423, "account_locked",
                       "连续输错次数过多，请 %d 秒后再试" % int(locked_until - now))
    if not verify_password(password, account.get("password_hash")):
        hub.store.note_device_account_failure(int(account["id"]), now)
        if int(account.get("failed_logins") or 0) + 1 >= LOGIN_MAX_FAILS:
            with hub.store.lock:
                hub.store.db.execute(
                    "UPDATE device_accounts SET locked_until=? WHERE id=?",
                    (now + LOGIN_LOCK_SECONDS, int(account["id"])))
                hub.store.db.commit()
            raise ApiError(423, "account_locked",
                           "连续输错次数过多，请 %d 秒后再试" % LOGIN_LOCK_SECONDS)
        raise ApiError(401, "invalid_credentials", "账号或密码不正确")
    token = "pb_" + secrets.token_urlsafe(30)
    station = {}
    try:
        station = hub.store.get_station(int(account.get("station_id") or 0)) or {}
    except Exception:  # noqa: BLE001
        station = {}
    device_id = 0
    old = hub.store.paired_device_by_account(
        int(account["id"]), purpose)
    if old:
        # 踢旧：先断旧连接（吊销立即生效），再原位轮换 token。
        closer = getattr(hub, "close_paired_device", None)
        if closer:
            closer(int(old["id"]))
        device_id = int(old["id"])
        hub.store.replace_paired_device_token(
            device_id, _token_hash(token),
            str(body.get("name") or "").strip()[:80],
            str(body.get("device_key") or "").strip()[:120],
            str(body.get("version") or "").strip()[:32],
            _client_ip(handler), now)
    else:
        device_id = hub.store.create_paired_device(
            _token_hash(token), purpose, int(account.get("station_id") or 0),
            account.get("station_name") or "", (station or {}).get("device") or "",
            str(body.get("name") or "").strip()[:80],
            str(body.get("device_key") or "").strip()[:120], "",
            str(body.get("version") or "").strip()[:32], now,
            account_id=int(account["id"]))
    hub.store.note_device_account_login(int(account["id"]), now)
    note_device_seen(hub, {"id": device_id}, _client_ip(handler), now)
    person = hub.store.get_person(int(account.get("default_person_id") or 0)) \
        if int(account.get("default_person_id") or 0) else {}
    http_origin, ws_origin = _request_origin(handler)
    handler._json({
        "ok": True,
        "token": token,
        "device_id": device_id,
        "purpose": purpose,
        "purpose_label": PAIR_PURPOSE_LABELS.get(purpose, ""),
        "station_id": int(account.get("station_id") or 0),
        "station_name": account.get("station_name") or "",
        "station_device": (station or {}).get("device") or "",
        "account": device_account_out(account, person),
        "person_id": int(account.get("default_person_id") or 0),
        "person_name": (person or {}).get("name") or "",
        "expires_at": 0,
        "server_base": http_origin,
        "ws_url": ws_origin + "/ws?role=agent&token=" + token,
    })


def _list_device_accounts(handler, hub):
    """Admin view: every device account with its bound devices."""
    accounts = []
    now = time.time()
    for row in hub.store.list_device_accounts():
        pid = int(row.get("default_person_id") or 0)
        person = hub.store.get_person(pid) if pid else {}
        item = device_account_out(row, person)
        item["devices"] = [paired_device_out(d) for d in
                           hub.store.list_paired_devices_by_account(int(row["id"]))]
        for dev in item["devices"]:
            live = int(dev.get("id") or 0) in set(
                getattr(hub, "conn_paired", {}).values())
            recent = now - float(dev.get("last_seen_at") or 0) <= 120
            dev["online"] = (dev.get("revoked_at", 0) <= 0 and (live or recent))
        accounts.append(item)
    handler._json({
        "accounts": accounts,
        "purposes": [{"value": k, "label": v}
                     for k, v in PAIR_PURPOSE_LABELS.items()],
        "password_policy": {"min_length": PASSWORD_MIN_LENGTH,
                            "max_length": PASSWORD_MAX_LENGTH},
    })


def _create_device_account(handler, hub, principal):
    """建工位账号：不选工位就同时自动建一个同名工位（device 留占位，
    等该工位的采集端 hello 上报真实序列号后自动回填）。"""
    body = _json_body(handler)
    username = _text(body.get("username"), 32)
    problem = _username_problem(username)
    if problem:
        raise ApiError(400, problem, "账号需为 3-32 位字母/数字/._-，且以字母或数字开头")
    if hub.store.device_username_taken(username):
        raise ApiError(409, "username_taken", "设备账号已被占用")
    password = str(body.get("password") or "")
    pproblem = password_problem(password)
    if pproblem:
        raise ApiError(400, pproblem, "密码至少 %d 位且不含首尾空格"
                       % PASSWORD_MIN_LENGTH)
    person_id = _int_field(body.get("person_id") or 0, "person_id", 0)
    person = {}
    if person_id:
        person = hub.store.get_person(person_id) or {}
        if not person or not int(person.get("active") or 0):
            raise ApiError(404, "person_not_found", "默认执行人不存在或已停用")
    station_id = _int_field(body.get("station_id") or 0, "station_id", 0)
    station = hub.store.get_station(station_id) if station_id else {}
    if station_id and not station:
        raise ApiError(404, "station_not_found", "工位不存在")
    if not station:
        # 没选工位：账号名即工位名；device 用占位值绕开 UNIQUE，等 agent 回填。
        sid = hub.store.create_station(
            username, STATION_UNBOUND_PREFIX + username.lower(), "")
        station = hub.store.get_station(sid) or {}
        station_id = sid
    aid = hub.store.create_device_account(
        username, hash_password(password), int(station_id),
        station.get("name") or "", _text(body.get("note"), 200),
        int(principal.get("person_id") or 0), person_id)
    account = device_account_out(hub.store.device_account_by_id(aid), person)
    account["station"] = {"id": int(station_id),
                          "name": station.get("name") or "",
                          "device": station.get("device") or ""}
    handler._json({"ok": True, "account": account}, 201)


def _set_device_account_password(handler, hub, account_id):
    """Admin reset: new password invalidates every issued token immediately;
    on a revoked account this is also the way back (改密恢复)."""
    account = hub.store.device_account_by_id(account_id)
    if not account:
        raise ApiError(404, "account_not_found", "设备账号不存在")
    password = str(_json_body(handler).get("password") or "")
    problem = password_problem(password)
    if problem:
        raise ApiError(400, problem, "密码至少 %d 位且不含首尾空格"
                       % PASSWORD_MIN_LENGTH)
    hub.store.set_device_account_password(account_id, hash_password(password))
    for dev in hub.store.list_paired_devices_by_account(account_id):
        closer = getattr(hub, "close_paired_device", None)
        if closer:
            closer(int(dev["id"]))
    handler._json({"ok": True, "account": device_account_out(
        hub.store.device_account_by_id(account_id))})


def _revoke_device_account(handler, hub, account_id):
    """Revoke the account: every issued token dies, live sockets drop."""
    account = hub.store.device_account_by_id(account_id)
    if not account:
        raise ApiError(404, "account_not_found", "设备账号不存在")
    if not hub.store.revoke_device_account(account_id):
        raise ApiError(409, "account_revoked", "设备账号已经吊销")
    closer = getattr(hub, "close_paired_device", None)
    for dev in hub.store.list_paired_devices_by_account(account_id):
        if closer:
            closer(int(dev["id"]))
    handler._json({"ok": True, "account": device_account_out(
        hub.store.device_account_by_id(account_id))})


def _list_paired_devices(handler, hub, query):
    rows = hub.store.list_paired_devices(
        int(_q(query, "station_id", "0") or 0) or None)
    live = set()
    for did in getattr(hub, "conn_paired", {}).values():
        live.add(int(did))
    out = []
    now = time.time()
    for row in rows:
        item = paired_device_out(row)
        recent = now - float(row.get("last_seen_at") or 0) <= 120
        item["online"] = (float(row.get("revoked_at") or 0) <= 0
                          and (int(row.get("id") or 0) in live or recent))
        out.append(item)
    handler._json({"devices": out})


def _revoke_paired_device(handler, hub, device_id):
    row = hub.store.paired_device(device_id)
    if not row:
        raise ApiError(404, "device_not_found", "设备不存在")
    if not hub.store.revoke_paired_device(device_id):
        raise ApiError(409, "device_revoked", "设备已经吊销")
    closer = getattr(hub, "close_paired_device", None)
    if closer:
        closer(device_id)
    item = paired_device_out(hub.store.paired_device(device_id))
    item["online"] = False
    handler._json({"ok": True, "device": item})


def _session_principal(handler, hub, token, via):
    """Validate one session token and build the principal, or return None."""
    token_hash = session_token_hash(token)
    sess = hub.store.auth_session(token_hash)
    if not sess or sess.get("revoked"):
        return None
    now = time.time()
    if float(sess.get("expires_at") or 0) <= now or \
            float(sess.get("absolute_expires_at") or 0) <= now:
        return None
    person = hub.store.get_person(int(sess["person_id"]))
    if not person or not int(person.get("active") or 0):
        return None
    if float(sess.get("created_at") or 0) < float(person.get("password_updated_at") or 0):
        return None
    # Sliding renewal, capped by the absolute deadline.
    expires = min(now + SESSION_IDLE_SECONDS,
                  float(sess["absolute_expires_at"]))
    if expires - float(sess.get("expires_at") or 0) > 60:
        hub.store.touch_auth_session(token_hash, expires, now)
    return {
        "kind": "session", "legacy": False, "via": via,
        "person_id": int(person["id"]),
        "name": person.get("name") or "",
        "username": person.get("username") or "",
        "role": person.get("role") if person.get("role") in ROLES else "tester",
        "must_change": bool(person.get("must_change_password")),
        "session_hash": token_hash,
        "expires_at": expires,
    }


def _authenticate(handler, hub, query, allow_legacy=True):
    """Resolve the caller: bearer token, then session cookie, then shared token.

    Returns a principal dict or None. Session tokens are validated against the
    persons row on every request, so disabling an account or changing its role
    takes effect immediately; sessions created before the last password change
    are rejected, which logs out every other device.
    """
    token = _bearer_token(handler)
    if token:
        return _session_principal(handler, hub, token, "bearer")
    token = _cookie_value(handler, SESSION_COOKIE)
    if token:
        principal = _session_principal(handler, hub, token, "cookie")
        if principal:
            return principal
    if allow_legacy and _q(query, "token") == hub.token:
        pid = _person_id_from_request(handler, hub, query) or 0
        return {
            "kind": "legacy", "legacy": True, "via": "legacy", "person_id": pid,
            "name": "", "username": "", "role": "tester",
            "must_change": False, "session_hash": "", "expires_at": 0,
        }
    if allow_legacy:
        # 配对下发的一次性长期 token：与共享 token 同级，但可单独吊销。
        device = device_from_token(hub, _q(query, "token"))
        if device:
            note_device_seen(hub, device, _client_ip(handler))
            return {
                "kind": "device", "legacy": True, "via": "device", "person_id": 0,
                "name": device.get("name") or "", "username": "", "role": "tester",
                "must_change": False, "session_hash": "", "expires_at": 0,
                "device_id": int(device.get("id") or 0),
                "purpose": device.get("purpose") or "",
            }
    return None


def authenticate(handler, query, allow_legacy=True):
    """Public wrapper for handlers outside this module (old dashboard APIs)."""
    return _authenticate(handler, handler.server.hub, query, allow_legacy)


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


def _bug_filters(hub, query):
    state = _q(query, "state", "")
    if state and state not in BUG_STATES:
        raise ApiError(400, "state_invalid")
    severity = _q(query, "severity", "")
    if severity and severity not in BUG_SEVERITIES:
        raise ApiError(400, "severity_invalid")
    probability = _q(query, "probability", "")
    if probability and probability not in BUG_PROBABILITIES:
        raise ApiError(400, "probability_invalid")
    page = _int_field(_q(query, "page", "1"), "page", 1)
    size = _int_field(_q(query, "page_size", "50"), "page_size", 1, 200)
    regression = _q(query, "regression", "")
    if regression and regression not in ("unassigned", "todo", "doing",
                                         "passed", "failed"):
        raise ApiError(400, "regression_state_invalid")
    stage = _q(query, "stage", "")
    if stage and stage not in BUG_STAGES:
        raise ApiError(400, "stage_invalid")
    order = _q(query, "order", "")
    return {
        "state": state, "severity": severity, "probability": probability,
        "stage": stage,
        "customer_id": _int_field(_q(query, "customer_id", "") or 0,
                                  "customer_id", 0),
        "batch_id": _int_field(_q(query, "batch_id", "") or 0, "batch_id", 0),
        "issue_no": _q(query, "issue_no", "").strip()[:64],
        "overdue": 1 if _q(query, "overdue", "") in ("1", "true", "yes") else 0,
        "order": "stage" if order == "stage" else "created",
        "project_id": _int_field(_q(query, "project_id", "") or 0, "project_id", 0),
        "version_id": _int_field(_q(query, "version_id", "") or 0, "version_id", 0),
        "case_id": _int_field(_q(query, "case_id", "") or 0, "case_id", 0),
        "run_id": _q(query, "run_id", "")[:64],
        "assignee_person_id": _int_field(_q(query, "assignee_person_id", "") or 0,
                                        "assignee_person_id", 0),
        "reporter_person_id": _int_field(_q(query, "reporter_person_id", "") or 0,
                                         "reporter_person_id", 0),
        "source": _q(query, "source", ""),
        "regression": regression,
        "q": _q(query, "q", "").strip()[:100],
        "limit": size, "offset": (page - 1) * size,
        "page": page, "page_size": size,
    }


def _probability_options():
    return [{"value": v, "label": BUG_PROBABILITY_LABELS[v]}
            for v in BUG_PROBABILITIES]


def _bug_probability(value, default=""):
    """出现概率白名单。空串=未标注；非法值按现有风格返回 400。"""
    prob = _text(value, 16)
    if prob and prob not in BUG_PROBABILITIES:
        raise ApiError(400, "probability_invalid",
                       "probability must be one of %s"
                       % "/".join(BUG_PROBABILITIES))
    return prob or default


def _run_environment(hub, run):
    """用一次执行已有信息拼出可编辑的测试环境文本。

    服务端只保存了工位、设备标识、包名、项目版本与执行/录制端版本；
    Android 机型与系统版本从未上报，这里不臆造。
    """
    bits = []
    station_id = int(run.get("station_id") or 0)
    if station_id:
        station = hub.store.get_station(station_id) or {}
        if station.get("name"):
            bits.append("工位：" + station["name"])
    if run.get("device"):
        bits.append("设备：" + str(run["device"]))
    if run.get("pkg"):
        bits.append("包名：" + str(run["pkg"]))
    version_id = int(run.get("version_id") or 0)
    if version_id:
        version = hub.store.get_version(version_id) or {}
        if version.get("name"):
            bits.append("项目版本：" + version["name"])
    if run.get("executor_version"):
        bits.append("执行端：" + str(run["executor_version"]))
    if run.get("recorder_version"):
        bits.append("录制端：" + str(run["recorder_version"]))
    return "\n".join(bits)[:500]


def _bugs(handler, hub, query):
    principal = handler._perfbox_principal
    filters = _bug_filters(hub, query)
    page, size = filters.pop("page"), filters.pop("page_size")
    if principal and not principal.get("legacy") and principal["role"] == "tester":
        filters["person_id"] = int(principal["person_id"] or 0)
    rows, total = hub.store.list_bugs(**filters)
    for row in rows:
        row["regression"] = _regression_summary(hub, row["id"])
    handler._json({"bugs": rows, "total": total, "page": page,
                   "page_size": size, "states": [
                       {"value": s, "label": BUG_STATE_LABELS[s]} for s in BUG_STATES],
                   "stages": [{"value": s, "label": BUG_STAGE_LABELS[s]}
                              for s in BUG_STAGES],
                   "review_reasons": [{"value": k, "label": v}
                                      for k, v in BUG_REVIEW_REASONS.items()],
                   "severities": list(BUG_SEVERITIES),
                   "probabilities": _probability_options()})


BUG_EXPORT_MAX = 10000
_REG_STATE_LABELS = {"none": "未分配", "todo": "待回归", "doing": "回归中",
                     "passed": "回归通过", "failed": "回归不通过",
                     "cancelled": "已取消"}


def _fmt_bug_time(ts):
    try:
        value = float(ts or 0)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")


def _export_bugs(handler, hub, query):
    """导出当前筛选下的全部缺陷（忽略分页），返回 .xlsx 附件。

    列表页的筛选参数原样复用；tester 仍按「自己提交/负责」收敛，和列表
    接口保持同一可见范围。导出只读，不写数据库。
    """
    principal = handler._perfbox_principal
    filters = _bug_filters(hub, query)
    filters.pop("page", None)
    filters.pop("page_size", None)
    filters.pop("limit", None)
    filters.pop("offset", None)
    if principal and not principal.get("legacy") and principal["role"] == "tester":
        filters["person_id"] = int(principal["person_id"] or 0)
    rows, total = hub.store.list_bugs(limit=BUG_EXPORT_MAX, offset=0, **filters)
    if total > BUG_EXPORT_MAX:
        raise ApiError(400, "too_many_bugs",
                       "筛选结果超过 %d 条，请缩小范围后再导出" % BUG_EXPORT_MAX)

    project_names = {int(p["id"]): p.get("name") or ""
                     for p in hub.store.list_projects(active_only=False)}
    headers = ["缺陷编号", "标题", "严重程度", "状态", "项目", "版本",
               "用例编号", "用例标题", "模块", "提交人", "处理人",
               "出现概率", "概率说明", "测试环境", "来源", "关联执行记录",
               "提交时间", "问题描述", "处理结果", "关闭时间", "回归状态"]
    data = []
    for row in rows:
        reg_state = _regression_summary(hub, row["id"]).get("state") or "none"
        data.append([
            row.get("bug_no") or "",
            row.get("title") or "",
            BUG_SEVERITY_LABELS.get(row.get("severity"), row.get("severity") or ""),
            BUG_STATE_LABELS.get(row.get("state"), row.get("state") or ""),
            project_names.get(int(row.get("project_id") or 0), ""),
            row.get("version_name") or "",
            row.get("case_no_snapshot") or "",
            row.get("case_title_snapshot") or "",
            row.get("module_snapshot") or "",
            row.get("reporter_name") or "",
            row.get("assignee_name") or "",
            BUG_PROBABILITY_LABELS.get(row.get("probability") or "", "未标注"),
            row.get("probability_detail") or "",
            row.get("environment") or "",
            "执行端提交" if row.get("source") == "run" else "手工新建",
            row.get("run_id") or "",
            _fmt_bug_time(row.get("created_at")),
            row.get("description") or "",
            row.get("resolution") or "",
            _fmt_bug_time(row.get("closed_at")),
            _REG_STATE_LABELS.get(reg_state, reg_state),
        ])

    blob = xlsxout.build_xlsx(
        headers, data, sheet_name="缺陷清单",
        widths=[14, 44, 10, 10, 16, 12, 18, 42, 24, 10, 10, 10, 18, 32,
                12, 24, 18, 70, 36, 18, 12])
    filename = "PerfBox_缺陷清单_%s.xlsx" % datetime.now().strftime("%Y%m%d_%H%M")
    ascii_name = "perfbox-bugs-%s.xlsx" % datetime.now().strftime("%Y%m%d-%H%M")
    handler._send(blob, xlsxout.XLSX_TYPE, 200, {
        "Content-Disposition":
            'attachment; filename="%s"; filename*=UTF-8\'\'%s'
            % (ascii_name, quote(filename)),
        "X-Content-Type-Options": "nosniff",
    })


def _bug_detail(handler, hub, bug_id):
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found")
    principal = handler._perfbox_principal
    _bug_visible(handler, hub, bug)
    run = hub.store.get_run(bug["run_id"]) if bug.get("run_id") else {}
    if not bug.get("reporter_name"):
        reporter = hub.store.get_person(int(bug.get("reporter_person_id") or 0)) or {}
        bug["reporter_name"] = reporter.get("name") or ""
    if not bug.get("version_name") and bug.get("version_id"):
        bug_version = hub.store.get_version(int(bug["version_id"])) or {}
        bug["version_name"] = bug_version.get("name") or ""
    if run:
        person = hub.store.get_person(int(run.get("person_id") or 0)) or {}
        version = hub.store.get_version(int(run.get("version_id") or 0)) or {}
        run_view = {
            "id": run["id"], "status": run.get("status"),
            "case_id": run.get("case_id"),
            "person_id": run.get("person_id"),
            "person_name": person.get("name") or "",
            "version_name": version.get("name") or "",
            "note": run.get("note") or "",
            "ended_at": run.get("ended_at"),
            "video": (("/api/test/video/" + run["video"])
                      if run.get("video") else ""),
            "video_state": run.get("video_state") or "none",
            "log_state": run.get("log_state") or "none",
            "log_segments": int(run.get("log_segments") or 0),
            "log_bytes": int(run.get("log_bytes") or 0),
            "replay": (("/?token=%s#session=%s" % (hub.token, run["session_id"]))
                       if run.get("session_id") else ""),
        }
    else:
        run_view = None
    state, active = _regression_state(hub, bug_id)
    links = hub.store.bug_links(bug_id)
    batches = []
    for link in links:
        if int(link.get("batch_id") or 0):
            batch = hub.store.get_bug_batch(int(link["batch_id"]))
            if batch and batch.get("id") not in [b.get("id") for b in batches]:
                batches.append(batch)
    handler._json({"bug": bug, "events": hub.store.bug_events(bug_id),
                   "run": run_view,
                   "reviews": hub.store.bug_reviews(bug_id),
                   "links": links, "batches": batches,
                   "stage": bug.get("stage") or "",
                   "stage_label": BUG_STAGE_LABELS.get(bug.get("stage") or "", ""),
                   "regression": _regression_summary(hub, bug_id, state, active),
                   "regression_runs": hub.store.regression_runs(bug_id),
                   "states": [{"value": s, "label": BUG_STATE_LABELS[s]}
                              for s in BUG_STATES],
                   "stages": [{"value": s, "label": BUG_STAGE_LABELS[s]}
                              for s in BUG_STAGES],
                   "review_reasons": [{"value": k, "label": v}
                                      for k, v in BUG_REVIEW_REASONS.items()],
                   "severities": list(BUG_SEVERITIES),
                   "probabilities": _probability_options()})


def _create_bug(handler, hub):
    principal = handler._perfbox_principal
    body = _json_body(handler)
    title = _text(body.get("title"), 200)
    if not title:
        raise ApiError(400, "title_required", "缺陷标题必填")
    severity = _text(body.get("severity"), 16) or "major"
    if severity not in BUG_SEVERITIES:
        raise ApiError(400, "severity_invalid")
    case_id = _int_field(body.get("case_id") or 0, "case_id", 0)
    version_id = _int_field(body.get("version_id") or 0, "version_id", 0)
    version = hub.store.get_version(version_id) if version_id else {}
    if version_id and not version:
        raise ApiError(404, "version_not_found")
    fields = {
        "title": title,
        "description": str(body.get("description") or "")[:8000],
        "severity": severity,
        "source": "manual",
        "case_id": case_id,
        "version_id": version_id,
        "project_id": int(version.get("project_id") or 0) if version else 0,
        "run_id": _text(body.get("run_id"), 64),
        "assignee_person_id": _int_field(body.get("assignee_person_id") or 0,
                                         "assignee_person_id", 0),
        "probability": _bug_probability(body.get("probability")),
        "probability_detail": _text(body.get("probability_detail"), 200),
        "environment": _text(body.get("environment"), 500),
        "reporter_person_id": (int(principal["person_id"] or 0)
                               if principal else 0),
    }
    if not fields["environment"] and fields["run_id"]:
        run = hub.store.get_run(fields["run_id"])
        if run:
            fields["environment"] = _run_environment(hub, run)
    if case_id:
        case = hub.store.get_case(case_id)
        if not case:
            raise ApiError(404, "case_not_found")
        fields.update({
            "case_no_snapshot": case.get("case_no") or "",
            "case_title_snapshot": case.get("title") or "",
            "module_snapshot": " / ".join(
                [x for x in (case.get("module_l1"), case.get("module_l2"),
                             case.get("module_l3")) if x]),
        })
        if not version_id:
            fields["version_id"] = int(case.get("version_id") or 0)
            fields["project_id"] = int(case.get("project_id") or 0)
    if fields["run_id"]:
        run = hub.store.get_run(fields["run_id"])
        if not run:
            raise ApiError(404, "run_not_found")
    bug = hub.store.create_bug(fields, actor_person_id=int(
        principal["person_id"] or 0) if principal else 0)
    handler._json({"ok": True, "bug": bug}, 201)


def _update_bug(handler, hub, bug_id):
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found")
    principal = handler._perfbox_principal
    role = (principal or {}).get("role")
    if principal and not principal.get("legacy") and role == "tester":
        # tester 只能改自己「待审核 / 审核驳回」的缺陷，且只能改正文类字段。
        if int(bug.get("reporter_person_id") or 0) != int(
                principal.get("person_id") or 0):
            raise ApiError(403, "forbidden", "只能修改自己提交的缺陷")
        if bug.get("stage") not in ("pending_review", "review_rejected"):
            raise ApiError(403, "forbidden",
                           "只有「待审核 / 审核驳回」的缺陷可以修改")
    body = _json_body(handler)
    fields = {}
    if "title" in body:
        title = _text(body["title"], 200)
        if not title:
            raise ApiError(400, "title_required")
        fields["title"] = title
    if "description" in body:
        fields["description"] = str(body["description"] or "")[:8000]
    if "severity" in body:
        severity = _text(body["severity"], 16)
        if severity not in BUG_SEVERITIES:
            raise ApiError(400, "severity_invalid")
        fields["severity"] = severity
    if "assignee_person_id" in body:
        pid = _int_field(body["assignee_person_id"] or 0, "assignee_person_id", 0)
        if pid and not hub.store.get_person(pid):
            raise ApiError(404, "person_not_found")
        fields["assignee_person_id"] = pid
    if "resolution" in body:
        fields["resolution"] = str(body["resolution"] or "")[:2000]
    if "probability" in body:
        fields["probability"] = _bug_probability(body["probability"])
    if "probability_detail" in body:
        fields["probability_detail"] = _text(body["probability_detail"], 200)
    if "environment" in body:
        fields["environment"] = _text(body["environment"], 500)
    if "version_id" in body:
        vid = _int_field(body["version_id"] or 0, "version_id", 0)
        version = hub.store.get_version(vid) if vid else {}
        if vid and not version:
            raise ApiError(404, "version_not_found")
        fields["version_id"] = vid
        fields["project_id"] = int(version.get("project_id") or 0) if version else 0
    if principal and not principal.get("legacy") and \
            principal["role"] == "tester":
        allowed = {"title", "description", "severity", "probability",
                   "probability_detail", "environment"}
        fields = {k: v for k, v in fields.items() if k in allowed}
    if fields:
        hub.store.update_bug(bug_id, fields)
    handler._json({"ok": True, "bug": hub.store.get_bug(bug_id)})


def _bug_state(handler, hub, bug_id):
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found")
    principal = handler._perfbox_principal
    if principal and not principal.get("legacy") and \
            principal.get("role") != "admin":
        raise ApiError(403, "forbidden",
                       "强制改状态已收敛为管理员的高级操作")
    body = _json_body(handler)
    to_state = _text(body.get("state"), 20)
    if to_state not in BUG_STATES:
        raise ApiError(400, "state_invalid")
    allowed = {
        "pending": ("confirmed", "rejected"),
        "confirmed": ("fixing", "rejected"),
        "fixing": ("verifying", "rejected"),
        "verifying": ("closed", "fixing"),
        "closed": ("confirmed",),
        "rejected": ("pending",),
    }
    current = bug.get("state") or "pending"
    if to_state != current and to_state not in allowed.get(current, ()):
        raise ApiError(409, "state_transition_invalid",
                       "不能从「%s」直接改为「%s」"
                       % (BUG_STATE_LABELS.get(current, current),
                          BUG_STATE_LABELS.get(to_state, to_state)))
    principal = handler._perfbox_principal
    comment = str(body.get("comment") or "")[:2000]
    resolution = str(body.get("resolution") or "")[:2000]
    if resolution:
        hub.store.update_bug(bug_id, {"resolution": resolution})
    result = hub.store.change_bug_state(
        bug_id, to_state, int(principal["person_id"] or 0) if principal else 0,
        comment)
    handler._json({"ok": True, "duplicate": bool(result.get("duplicate")),
                   "bug": result.get("bug") or hub.store.get_bug(bug_id)})


def _delete_bug(handler, hub, bug_id):
    if not hub.store.get_bug(bug_id):
        raise ApiError(404, "bug_not_found")
    with hub.store.lock:
        hub.store.db.execute("UPDATE bugs SET deleted_at=?, updated_at=? WHERE id=?",
                             (time.time(), time.time(), bug_id))
        hub.store.db.commit()
    handler._json({"ok": True, "id": bug_id})


# ---- defect flow V1: review / send-customer / external ----------------------
def _bug_for_update(hub, bug_id):
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found")
    return bug


def _stage_api_error(code):
    mapping = {
        "stage_invalid": (400, "stage_invalid"),
        "stage_transition_invalid": (409, "stage_transition_invalid"),
        "review_reason_required": (400, "review_reason_required"),
        "not_reviewable": (409, "not_reviewable"),
        "batch_empty": (400, "batch_empty"),
        "batch_not_found": (404, "batch_not_found"),
        "batch_not_editable": (409, "batch_not_editable"),
        "batch_not_exported": (409, "batch_not_exported"),
        "bug_already_submitted": (409, "bug_already_submitted"),
        "issue_no_required": (400, "issue_no_required"),
        "issue_no_conflict": (409, "issue_no_conflict"),
        "issue_no_invalid": (400, "issue_no_invalid"),
        "bug_link_exists": (409, "bug_link_exists"),
        "customer_not_found": (404, "customer_not_found"),
        "customer_required": (400, "customer_required"),
        "reason_required": (400, "reason_required"),
        "note_required": (400, "note_required"),
        "status_invalid": (400, "status_invalid"),
        "bug_not_found": (404, "bug_not_found"),
        "no_change": (400, "no_change"),
    }
    if code == "batch_not_exported":
        raise ApiError(409, "batch_not_exported", "请先导出批次表，再标记已送出")
    if code == "not_reviewable":
        raise ApiError(409, "not_reviewable",
                       "该缺陷已被其他人审核或已不在待审核，请刷新后重试")
    status, code = mapping.get(code, (400, code))
    raise ApiError(status, code)


def _bug_stages(handler, hub, query):
    principal = handler._perfbox_principal
    project_id = _int_field(_q(query, "project_id", "") or 0, "project_id", 0)
    version_id = _int_field(_q(query, "version_id", "") or 0, "version_id", 0)
    person_id = 0
    if principal and not principal.get("legacy") and principal["role"] == "tester":
        person_id = int(principal["person_id"] or 0)
    counts = hub.store.bug_stage_counts(project_id, version_id, person_id)
    overdue = 0
    if any(k in ("pending_review", "to_send", "sent", "to_regress")
           for k, v in counts.items() if v):
        filters = {"project_id": project_id, "version_id": version_id,
                   "person_id": person_id, "overdue": 1, "limit": 1, "offset": 0}
        _, overdue = hub.store.list_bugs(**filters)
    handler._json({"counts": counts, "total": counts.get("total", 0),
                   "overdue": int(overdue),
                   "stages": [{"value": s, "label": BUG_STAGE_LABELS[s]}
                              for s in BUG_STAGES]})


def _bug_timeline(handler, hub, bug_id):
    bug = _bug_for_update(hub, bug_id)
    _bug_visible(handler, hub, bug)
    events = hub.store.bug_events(bug_id)
    reviews = hub.store.bug_reviews(bug_id)
    links = hub.store.bug_links(bug_id)
    timeline = []
    for ev in events:
        timeline.append({
            "kind": ev.get("event_type") or "state",
            "at": ev.get("created_at") or 0,
            "actor_name": ev.get("actor_name") or "",
            "text": ev.get("comment") or "",
            "stage": ev.get("stage") or "",
            "ref_type": ev.get("ref_type") or "",
            "ref_id": int(ev.get("ref_id") or 0),
            "from_state": ev.get("from_state") or "",
            "to_state": ev.get("to_state") or "",
        })
    for rev in reviews:
        timeline.append({
            "kind": "review", "at": rev.get("created_at") or 0,
            "actor_name": rev.get("reviewer_name") or "",
            "text": ("审核通过" if rev.get("decision") == "approve"
                     else "审核驳回") +
                    ("：" + (rev.get("reason") or "") if rev.get("reason") else ""),
            "ref_type": "review", "ref_id": int(rev.get("id") or 0),
            "severity_before": rev.get("severity_before") or "",
            "severity_after": rev.get("severity_after") or "",
        })
    for link in links:
        timeline.append({
            "kind": "link", "at": link.get("updated_at") or 0,
            "actor_name": "",
            "text": ("批次 %s · 单号 %s · %s" %
                     (link.get("batch_no") or "—",
                      link.get("issue_no") or "未回填",
                      link.get("state") or "")),
            "ref_type": "link", "ref_id": int(link.get("id") or 0),
        })
    timeline.sort(key=lambda item: (float(item.get("at") or 0),
                                    str(item.get("ref_type") or "")))
    handler._json({"bug_id": int(bug_id), "events": events, "reviews": reviews,
                   "links": links, "runs": hub.store.regression_runs(bug_id),
                   "timeline": timeline})


def _review_bug(handler, hub, bug_id):
    principal = handler._perfbox_principal
    bug = _bug_for_update(hub, bug_id)
    body = _json_body(handler)
    decision = _text(body.get("decision"), 16)
    if decision not in BUG_REVIEW_DECISIONS:
        raise ApiError(400, "review_decision_invalid")
    reason_code = _text(body.get("reason_code"), 32)
    if reason_code and reason_code not in BUG_REVIEW_REASONS:
        raise ApiError(400, "review_reason_invalid")
    reason = str(body.get("reason") or "")[:2000]
    if decision == "reject" and not reason.strip():
        raise ApiError(400, "review_reason_required", "驳回必须填写原因")
    severity = _text(body.get("severity"), 16)
    if severity and severity not in BUG_SEVERITIES:
        raise ApiError(400, "severity_invalid")
    probability = _bug_probability(body.get("probability")) \
        if "probability" in body else ""
    expected = body.get("expected_updated_at", body.get("updated_at"))
    result = hub.store.review_bug(
        bug_id, int(principal["person_id"] or 0), decision,
        reason_code=reason_code, reason=reason, severity=severity,
        probability=probability, expected_updated_at=expected)
    if result.get("error"):
        _stage_api_error(result["error"])
    handler._json({"ok": True, "bug": result.get("bug") or
                   hub.store.get_bug(bug_id),
                   "review_id": int(result.get("review_id") or 0)})


def _review_bugs(handler, hub):
    principal = handler._perfbox_principal
    body = _json_body(handler)
    ids = body.get("ids")
    if not isinstance(ids, list) or not ids:
        raise ApiError(400, "ids_required")
    decision = _text(body.get("decision"), 16)
    if decision not in BUG_REVIEW_DECISIONS:
        raise ApiError(400, "review_decision_invalid")
    reason_code = _text(body.get("reason_code"), 32)
    if reason_code and reason_code not in BUG_REVIEW_REASONS:
        raise ApiError(400, "review_reason_invalid")
    reason = str(body.get("reason") or "")[:2000]
    if decision == "reject" and not reason.strip():
        raise ApiError(400, "review_reason_required", "驳回必须填写原因")
    ok, conflicts = [], []
    for raw in ids[:200]:
        try:
            bug_id = int(raw)
        except (TypeError, ValueError):
            conflicts.append({"id": raw, "error": "bug_not_found"})
            continue
        result = hub.store.review_bug(
            bug_id, int(principal["person_id"] or 0), decision,
            reason_code=reason_code, reason=reason)
        if result.get("error"):
            conflicts.append({"id": bug_id, "error": result["error"]})
        else:
            ok.append({"id": bug_id, "bug_no": (result.get("bug") or {}).get("bug_no")})
    handler._json({"ok": True, "reviewed": ok, "conflicts": conflicts,
                   "count": len(ok)})


def _submit_bug(handler, hub, bug_id):
    principal = handler._perfbox_principal
    bug = _bug_for_update(hub, bug_id)
    me = int((principal or {}).get("person_id") or 0)
    role = (principal or {}).get("role")
    if role != "admin" and int(bug.get("reporter_person_id") or 0) != me:
        raise ApiError(403, "forbidden", "只能重新提交自己创建的缺陷")
    if bug.get("stage") != "review_rejected":
        raise ApiError(409, "stage_transition_invalid",
                       "只有「审核驳回」的缺陷可以修改后重新提交")
    body = _json_body(handler) if _has_unread_body(handler, "POST") else {}
    fields = {}
    for key in ("title", "description", "severity", "probability",
                "probability_detail", "environment"):
        if key in body:
            fields[key] = body[key]
    if not fields:
        raise ApiError(400, "no_change", "请先修改缺陷内容再重新提交")
    clean = {}
    if "title" in fields:
        title = _text(fields["title"], 200)
        if not title:
            raise ApiError(400, "title_required")
        clean["title"] = title
    if "description" in fields:
        clean["description"] = str(fields["description"] or "")[:8000]
    if "severity" in fields:
        severity = _text(fields["severity"], 16)
        if severity not in BUG_SEVERITIES:
            raise ApiError(400, "severity_invalid")
        clean["severity"] = severity
    if "probability" in fields:
        clean["probability"] = _bug_probability(fields["probability"])
    if "probability_detail" in fields:
        clean["probability_detail"] = _text(fields["probability_detail"], 200)
    if "environment" in fields:
        clean["environment"] = _text(fields["environment"], 500)
    if not any(str(clean.get(k) or "") != str(bug.get(k) or "")
               for k in clean):
        raise ApiError(400, "no_change", "请先修改缺陷内容再重新提交")
    hub.store.update_bug(bug_id, clean)
    result = hub.store.set_bug_stage(
        bug_id, "pending_review", me,
        str(body.get("note") or "修改后重新提交")[:2000],
        event_type="resubmit", extra={"review_state": "pending"})
    handler._json({"ok": True, "bug": result.get("bug") or
                   hub.store.get_bug(bug_id)})


def _bug_external(handler, hub, bug_id):
    principal = handler._perfbox_principal
    _bug_for_update(hub, bug_id)
    body = _json_body(handler)
    result = hub.store.set_bug_external(
        bug_id, issue_no=_text(body.get("issue_no"), 64),
        status=_text(body.get("status"), 16), note=str(body.get("note") or "")[:2000],
        customer_id=_int_field(body.get("customer_id") or 0, "customer_id", 0),
        batch_id=_int_field(body.get("batch_id") or 0, "batch_id", 0),
        replace=bool(body.get("replace")), no_issue=bool(body.get("no_issue")),
        actor=int((principal or {}).get("person_id") or 0))
    if result.get("error"):
        if result.get("error") == "bug_link_exists" and result.get("message"):
            raise ApiError(409, "bug_link_exists", result["message"])
        _stage_api_error(result["error"])
    handler._json({"ok": True, "bug": result.get("bug"),
                   "link": result.get("link")})


def _reopen_bug(handler, hub, bug_id):
    principal = handler._perfbox_principal
    bug = _bug_for_update(hub, bug_id)
    body = _json_body(handler)
    reason = str(body.get("reason") or "").strip()[:2000]
    if not reason:
        raise ApiError(400, "reason_required", "重开必须填写原因")
    target = _text(body.get("to"), 20) or "to_send"
    if target not in ("to_send", "to_regress"):
        raise ApiError(400, "stage_invalid")
    if bug.get("stage") != "closed":
        raise ApiError(409, "stage_transition_invalid", "只有已关闭的缺陷可以重开")
    result = hub.store.set_bug_stage(
        bug_id, target, int((principal or {}).get("person_id") or 0), reason,
        event_type="reopen",
        extra={"reopened_count": int(bug.get("reopened_count") or 0) + 1})
    handler._json({"ok": True, "bug": result.get("bug") or
                   hub.store.get_bug(bug_id)})


def _cancel_bug(handler, hub, bug_id):
    principal = handler._perfbox_principal
    bug = _bug_for_update(hub, bug_id)
    body = _json_body(handler)
    reason = str(body.get("reason") or "").strip()[:2000]
    if not reason:
        raise ApiError(400, "reason_required", "作废必须填写原因")
    if bug.get("stage") in ("closed", "cancelled"):
        raise ApiError(409, "stage_transition_invalid", "已关闭/已作废的缺陷不能再作废")
    active = hub.store.active_regression(bug_id)
    if active:
        hub.store.delete_assignment(int(active["id"]))
    hub.store.update_bug(bug_id, {"resolution": reason})
    result = hub.store.set_bug_stage(
        bug_id, "cancelled", int((principal or {}).get("person_id") or 0), reason,
        event_type="cancel")
    handler._json({"ok": True, "bug": result.get("bug") or
                   hub.store.get_bug(bug_id)})


def _bug_customer_view(row):
    out = {k: row.get(k) for k in
           ("id", "name", "code", "project_id", "active", "api_enabled",
            "api_kind", "note", "created_at", "updated_at")}
    out["api_token_set"] = bool(row.get("api_token"))
    return out


def _bug_customers(handler, hub, query):
    rows = hub.store.list_bug_customers(
        active_only=_q(query, "active", "") == "1")
    handler._json({"customers": [_bug_customer_view(r) for r in rows]})


def _save_bug_customer(handler, hub, customer_id=0):
    body = _json_body(handler)
    fields = {}
    if "name" in body:
        name = _text(body["name"], 120)
        if not name:
            raise ApiError(400, "name_required", "客户名称必填")
        fields["name"] = name
    if "code" in body:
        fields["code"] = _text(body["code"], 32).upper()
    if "project_id" in body:
        fields["project_id"] = _int_field(body["project_id"] or 0,
                                          "project_id", 0)
    if "active" in body:
        fields["active"] = 1 if body["active"] else 0
    if "note" in body:
        fields["note"] = str(body["note"] or "")[:500]
    if customer_id:
        if not hub.store.get_bug_customer(customer_id):
            raise ApiError(404, "customer_not_found")
        row = hub.store.update_bug_customer(customer_id, fields)
    else:
        if not fields.get("name"):
            raise ApiError(400, "name_required", "客户名称必填")
        row = hub.store.create_bug_customer(fields)
    handler._json({"ok": True, "customer": _bug_customer_view(row)}, 200
                  if customer_id else 201)


def _bug_batches(handler, hub, query):
    customer_id = _int_field(_q(query, "customer_id", "") or 0,
                             "customer_id", 0)
    state = _q(query, "state", "")
    if state and state not in BUG_BATCH_STATES:
        raise ApiError(400, "batch_state_invalid")
    page = _int_field(_q(query, "page", "1"), "page", 1)
    size = _int_field(_q(query, "page_size", "50"), "page_size", 1, 200)
    rows, total = hub.store.list_bug_batches(
        customer_id=customer_id, state=state, limit=size,
        offset=(page - 1) * size)
    handler._json({"batches": rows, "total": total, "page": page,
                   "page_size": size,
                   "states": [{"value": s, "label": s} for s in BUG_BATCH_STATES]})


def _bug_batch_create(handler, hub):
    principal = handler._perfbox_principal
    body = _json_body(handler)
    customer_id = _int_field(body.get("customer_id") or 0, "customer_id", 1)
    ids = body.get("bug_ids")
    if not isinstance(ids, list):
        raise ApiError(400, "bug_ids_required")
    version_id = _int_field(body.get("version_id") or 0, "version_id", 0)
    project_id = _int_field(body.get("project_id") or 0, "project_id", 0)
    if version_id:
        version = hub.store.get_version(version_id)
        if not version:
            raise ApiError(404, "version_not_found")
        project_id = project_id or int(version.get("project_id") or 0)
    try:
        batch = hub.store.create_bug_batch(
            customer_id, ids, project_id=project_id, version_id=version_id,
            actor=int(principal["person_id"] or 0) if principal else 0,
            note=str(body.get("note") or "")[:500])
    except ValueError as exc:
        code = str(exc)
        if code.startswith("stage_transition_invalid:"):
            raise ApiError(409, "stage_transition_invalid",
                           "缺陷 %s 当前阶段不能送客户"
                           % hub.store.get_bug(int(code.split(":")[1])).get("bug_no", ""))
        if code.startswith("bug_link_exists:"):
            raise ApiError(409, "bug_link_exists",
                           "缺陷 %s 已有未关闭的客户单"
                           % hub.store.get_bug(int(code.split(":")[1])).get("bug_no", ""))
        _stage_api_error(code)
    handler._json({"ok": True, "batch": batch,
                   "items": hub.store.bug_batch_items(int(batch["id"]))}, 201)


def _bug_batch_detail(handler, hub, bid):
    batch = hub.store.get_bug_batch(bid)
    if not batch:
        raise ApiError(404, "batch_not_found")
    handler._json({"batch": batch,
                   "items": hub.store.bug_batch_items(bid)})


def _bug_batch_export(handler, hub, bid, query):
    batch = hub.store.get_bug_batch(bid)
    if not batch:
        raise ApiError(404, "batch_not_found")
    items = hub.store.bug_batch_items(bid)
    if not items:
        raise ApiError(400, "batch_empty")
    fmt = (_q(query, "format", "xlsx") or "xlsx").lower()
    if fmt not in ("xlsx", "csv"):
        raise ApiError(400, "format_invalid")
    headers = ["客户单号", "缺陷标题", "问题描述", "严重程度", "出现概率",
               "所属模块", "项目版本", "测试环境", "期望结果", "提交人",
               "提交时间", "PerfBox 编号"]
    rows = []
    for item in items:
        case = hub.store.get_case(int(item.get("bug_case_id") or 0)) \
            if int(item.get("bug_case_id") or 0) else {}
        prob = BUG_PROBABILITY_LABELS.get(item.get("bug_probability") or "",
                                          "未标注")
        if item.get("probability_detail"):
            prob += "（%s）" % item["probability_detail"]
        version_name = (batch.get("version_name") or item.get("version_name")
                        or "未指定版本")
        rows.append([
            "",
            str(item.get("bug_title") or "").strip() or "（未填写标题）",
            str(item.get("bug_description") or "") or "（未填写描述）",
            BUG_SEVERITY_LABELS.get(item.get("bug_severity"), "一般"),
            prob,
            item.get("bug_module") or "未分类",
            version_name,
            item.get("bug_environment") or "未填写环境",
            (case.get("expected") or "") if case else "",
            item.get("reporter_name") or "未知",
            _fmt_bug_time(item.get("bug_created_at")),
            item.get("bug_no") or "",
        ])
    if any(not row[-1] for row in rows):
        raise ApiError(400, "bug_no_required", "批次里有缺陷缺少 PerfBox 编号")
    code = batch.get("customer_code") or ("CUST%d" % int(batch["customer_id"]))
    ver_part = (str(batch.get("version_name") or "").strip() + "_") \
        if batch.get("version_name") else ""
    reprint = "_reprint" if batch.get("exported_at") else ""
    filename = "%s_%s%s%s.%s" % (code, ver_part, batch["batch_no"], reprint, fmt)
    filename = re.sub(r'[\\/:*?"<>|\s]+', "_", filename)
    if fmt == "xlsx":
        blob = xlsxout.build_xlsx(headers, rows, sheet_name="缺陷清单")
        ctype = xlsxout.XLSX_TYPE
    else:
        text = io.StringIO()
        writer = csv.writer(text, lineterminator="\r\n")
        writer.writerow(headers)
        writer.writerows(rows)
        blob = text.getvalue().encode("utf-8-sig")
        ctype = "text/csv; charset=utf-8"
    hub.store.batch_set_exported(bid, int(
        (handler._perfbox_principal or {}).get("person_id") or 0), filename)
    handler._send(blob, ctype, 200, {
        "Content-Disposition":
            'attachment; filename="%s"; filename*=UTF-8\'\'%s'
            % (filename.encode("ascii", "ignore").decode("ascii") or "batch.%s" % fmt,
               quote(filename)),
        "X-Content-Type-Options": "nosniff",
    })


def _bug_batch_submit(handler, hub, bid):
    principal = handler._perfbox_principal
    try:
        batch = hub.store.batch_submit(
            bid, int((principal or {}).get("person_id") or 0))
    except ValueError as exc:
        code = str(exc)
        if code.startswith("stage_transition_invalid:"):
            bug = hub.store.get_bug(int(code.split(":")[1]))
            raise ApiError(409, "stage_transition_invalid",
                           "缺陷 %s 当前阶段不能标记送出" % bug.get("bug_no", ""))
        _stage_api_error(code)
    handler._json({"ok": True, "batch": batch,
                   "items": hub.store.bug_batch_items(bid)})


def _parse_issue_pairs(body):
    pairs = body.get("pairs")
    out = []
    if isinstance(pairs, list):
        for item in pairs[:500]:
            if isinstance(item, dict):
                out.append((str(item.get("bug_no") or item.get("id") or ""),
                            str(item.get("issue_no") or "")))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                out.append((str(item[0]), str(item[1])))
    text = str(body.get("text") or "")
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        bits = re.split(r"[\s,，;；\t]+", line)
        if len(bits) >= 2:
            out.append((bits[0], bits[1]))
    raw = body.get("file_b64")
    if raw:
        try:
            blob = base64.b64decode(raw)
        except (ValueError, TypeError):
            raise ApiError(400, "file_invalid")
        name = str(body.get("file_name") or "")
        try:
            if name.lower().endswith(".csv"):
                rows, _ = caseimport._read_csv(blob)
            else:
                rows, _ = caseimport._read_xlsx(blob)
        except Exception:
            raise ApiError(400, "file_invalid", "无法解析回填文件")
        header = [str(c).strip() for c in (rows[0] if rows else [])]
        bug_idx = issue_idx = None
        for i, cell in enumerate(header):
            if cell in ("PerfBox 编号", "PerfBox编号", "缺陷编号", "编号"):
                bug_idx = i
            if cell in ("客户单号", "客户编号", "单号"):
                issue_idx = i
        for row in rows[1:]:
            if bug_idx is None or issue_idx is None:
                if len(row) >= 2:
                    out.append((str(row[0]), str(row[1])))
                continue
            if bug_idx < len(row) and issue_idx < len(row):
                out.append((str(row[bug_idx]), str(row[issue_idx])))
    return out


def _bug_batch_issues(handler, hub, bid):
    batch = hub.store.get_bug_batch(bid)
    if not batch:
        raise ApiError(404, "batch_not_found")
    if batch.get("state") == "cancelled":
        raise ApiError(409, "batch_not_editable")
    if batch.get("state") == "draft":
        raise ApiError(409, "batch_not_sent", "批次还没标记送出，不能回填")
    body = _json_body(handler)
    status = _text(body.get("status"), 16) or "sent"
    if status not in ("sent", "fixed", "rejected"):
        raise ApiError(400, "status_invalid")
    items = {str(it.get("bug_no") or ""): it
             for it in hub.store.bug_batch_items(bid)}
    pairs = _parse_issue_pairs(body)
    updated, skipped, not_found, conflicts = 0, 0, [], []
    for bug_no, issue_no in pairs:
        bug_no = bug_no.strip().upper()
        issue_no = issue_no.strip()
        if not issue_no:
            skipped += 1
            continue
        bug = hub.store.get_bug_by_no(bug_no)
        if not bug and bug_no.isdigit():
            bug = hub.store.get_bug(int(bug_no))
        if not bug or str(bug.get("bug_no") or "") not in items:
            not_found.append(bug_no)
            continue
        result = hub.store.set_bug_external(
            int(bug["id"]), issue_no=issue_no, status=status,
            note=str(body.get("note") or "")[:2000],
            customer_id=int(batch["customer_id"]), batch_id=int(bid),
            actor=int((handler._perfbox_principal or {}).get("person_id") or 0))
        if result.get("error"):
            conflicts.append({"bug_no": bug_no, "error": result["error"],
                              "message": result.get("message") or ""})
        else:
            updated += 1
    handler._json({"ok": True, "updated": updated, "skipped": skipped,
                   "not_found": not_found, "conflicts": conflicts,
                   "batch": hub.store.get_bug_batch(bid)})


def _bug_batch_cancel(handler, hub, bid):
    body = _json_body(handler)
    reason = str(body.get("reason") or "").strip()[:2000]
    batch = hub.store.get_bug_batch(bid)
    if not batch:
        raise ApiError(404, "batch_not_found")
    if batch.get("state") != "draft" and not reason:
        raise ApiError(400, "reason_required", "已送出的批次作废必须填写原因")
    try:
        batch = hub.store.batch_cancel(
            bid, int((handler._perfbox_principal or {}).get("person_id") or 0),
            reason)
    except ValueError as exc:
        _stage_api_error(str(exc))
    handler._json({"ok": True, "batch": batch})


def _bug_metrics(handler, hub, query):
    project_id = _int_field(_q(query, "project_id", "") or 0, "project_id", 0)
    version_id = _int_field(_q(query, "version_id", "") or 0, "version_id", 0)
    date_from = date_to = None
    if _q(query, "date_from", ""):
        date_from, _ = _day_range(_q(query, "date_from"))
    if _q(query, "date_to", ""):
        start, _ = _day_range(_q(query, "date_to"))
        date_to = start + 86400
    data = hub.store.bug_flow_metrics(project_id, version_id, date_from, date_to)
    data["scope"] = {"project_id": project_id, "version_id": version_id,
                     "date_from": _q(query, "date_from", ""),
                     "date_to": _q(query, "date_to", "")}
    handler._json(data)


# ---- defect regression (P1) ------------------------------------------------
REGRESSION_MIN_CLIENT = "0.3.16"


def _client_version_tuple(text):
    parts = re.findall(r"\d+", str(text or ""))
    return tuple(int(p) for p in parts[:3]) or (0,)


def _client_supports_regression(text):
    """旧版执行端（低于首个支持回归的版本/未上报版本）不下发回归任务。"""
    return _client_version_tuple(text) >= _client_version_tuple(REGRESSION_MIN_CLIENT)


def _regression_state(hub, bug_id):
    """none / todo / doing / passed / failed。"""
    active = hub.store.active_regression(bug_id)
    if active:
        return ("todo" if int(active.get("state") or 0) == 0 else "doing"), active
    event = hub.store.last_regression_event(bug_id)
    if event:
        return ("passed" if event.get("to_state") == "closed" else "failed"), {}
    return "none", {}


def _regression_summary(hub, bug_id, state=None, active=None):
    state, active = (state, active) if state is not None else \
        _regression_state(hub, bug_id)
    return {
        "state": state,
        "assignment_id": int(active.get("id") or 0),
        "id": int(active.get("id") or 0),
        "person_id": int(active.get("person_id") or 0),
        "person_name": active.get("person_name") or "",
        "station_id": int(active.get("station_id") or 0),
        "station_name": active.get("station_name") or "",
        "due_at": active.get("due_at"),
    }


def _bug_visible(handler, hub, bug):
    """tester 只能看自己提交/负责的缺陷，以及分配给自己回归的缺陷。"""
    principal = handler._perfbox_principal
    if principal and not principal.get("legacy") and principal["role"] == "tester":
        pid = int(principal["person_id"] or 0)
        if pid in (int(bug.get("reporter_person_id") or 0),
                   int(bug.get("assignee_person_id") or 0)):
            return
        if hub.store.regression_assigned_to(int(bug["id"]), pid):
            return
        raise ApiError(403, "forbidden", "只能查看自己提交或负责的缺陷")


def _bugs_mine(handler, hub, query):
    principal = handler._perfbox_principal
    pid = int((principal or {}).get("person_id") or 0)
    if not pid:
        raise ApiError(403, "person_required", "账号未绑定测试员")
    state = _q(query, "state", "")
    if state and state not in BUG_STATES:
        raise ApiError(400, "state_invalid")
    page = _int_field(_q(query, "page", "1"), "page", 1)
    size = _int_field(_q(query, "page_size", "50"), "page_size", 1, 200)
    project_id = _int_field(_q(query, "project_id", "") or 0, "project_id", 0)
    version_id = _int_field(_q(query, "version_id", "") or 0, "version_id", 0)
    module = _q(query, "module", "").strip()[:120]
    rows, total = hub.store.list_bugs(
        state=state, project_id=project_id, version_id=version_id,
        module=module, reporter_person_id=pid,
        limit=size, offset=(page - 1) * size)
    for row in rows:
        row["case"] = ({"id": int(row.get("case_id") or 0),
                        "case_no": row.get("case_no_snapshot") or "",
                        "title": row.get("case_title_snapshot") or ""}
                       if int(row.get("case_id") or 0) else None)
        row["regression"] = _regression_summary(hub, row["id"])
        row["is_mine"] = True
    handler._json({"bugs": rows, "total": total, "page": page, "page_size": size,
                   "modules": hub.store.bug_modules(
                       reporter_person_id=pid, project_id=project_id,
                       version_id=version_id),
                   "states": [{"value": s, "label": BUG_STATE_LABELS[s]}
                              for s in BUG_STATES]})


def _bug_regression(handler, hub, bug_id):
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found")
    _bug_visible(handler, hub, bug)
    state, active = _regression_state(hub, bug_id)
    task = None
    if active:
        active["assignment_id"] = int(active.get("id") or 0)
        task = active
    handler._json({
        "bug_id": int(bug["id"]),
        "bug": bug,
        "regression": _regression_summary(hub, bug_id, state, active),
        "task": task,           # 契约：任务本体，标识统一用 assignment_id
        "active": task,         # 兼容别名
        "runs": hub.store.regression_runs(bug_id),
        "history": [e for e in hub.store.bug_events(bug_id)
                    if e.get("event_type") == "regression"],
    })


def _assign_regression(handler, hub, bug_id):
    principal = handler._perfbox_principal
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found")
    if bug.get("stage") not in ("to_regress", "regress_failed", "sent"):
        raise ApiError(400, "bug_state_invalid",
                       "只有「待回归 / 回归不通过」的缺陷可以分配回归")
    body = _json_body(handler)
    role = (principal or {}).get("role")
    person_id = body.get("person_id")
    if person_id in (None, ""):
        # 甲方定：默认回归人 = 缺陷提交人。
        person_id = int(bug.get("reporter_person_id") or 0)
    else:
        person_id = _int_field(person_id, "person_id", 1)
    if not person_id:
        raise ApiError(400, "person_required", "缺陷没有提交人，请指定回归人")
    if role == "tester":
        # 甲方定：测试员不能派活，也不能自行领取；只能做已派到自己名下的回归。
        raise ApiError(403, "forbidden", "测试员不能分配回归任务")
    # 不允许并行回归：已有 active 任务时，必须显式 reassign 才能改派。
    if hub.store.active_regression(bug_id) and not body.get("reassign"):
        raise ApiError(409, "regression_exists",
                       "该缺陷已有进行中的回归任务，请改派或先取消")
    person = hub.store.get_person(person_id)
    if not person:
        raise ApiError(404, "subject_not_found")
    if not person.get("active"):
        raise ApiError(400, "person_inactive")
    # 待回归只选人：新分配的 station_id 允许为 0，实际工位开工时由
    # runs.station_id 记录；历史已带工位的 assignment 保持不动。
    station_id = _int_field(body.get("station_id") or 0, "station_id", 0)
    if station_id and not hub.store.get_station(station_id):
        raise ApiError(404, "station_not_found")
    due_at = body.get("due_at")
    due_at = float(due_at) if isinstance(due_at, (int, float)) else None
    assignment, moved = hub.store.create_regression_task(
        bug, person_id, station_id=station_id, due_at=due_at)
    assignment["assignment_id"] = int(assignment.get("id") or 0)
    handler._json({"ok": True, "assignment": assignment, "moved": moved,
                   "bug": hub.store.get_bug(bug_id)}, 201)


def _assign_regression_batch(handler, hub):
    """批量分配回归：只选人，不写工位（design v1.2 §4.5.1）。"""
    principal = handler._perfbox_principal
    body = _json_body(handler)
    ids = body.get("bug_ids")
    if not isinstance(ids, list) or not ids:
        raise ApiError(400, "bug_ids_required")
    person_id = _int_field(body.get("person_id") or 0, "person_id", 1)
    person = hub.store.get_person(person_id)
    if not person:
        raise ApiError(404, "subject_not_found")
    if not person.get("active"):
        raise ApiError(400, "person_inactive")
    due_at = body.get("due_at")
    due_at = float(due_at) if isinstance(due_at, (int, float)) else None
    assigned, conflicts = [], []
    for raw in ids[:200]:
        try:
            bug_id = int(raw)
        except (TypeError, ValueError):
            conflicts.append({"id": raw, "error": "bug_not_found"})
            continue
        bug = hub.store.get_bug(bug_id)
        if not bug:
            conflicts.append({"id": bug_id, "error": "bug_not_found"})
            continue
        if bug.get("stage") not in ("to_regress", "regress_failed", "sent"):
            conflicts.append({"id": bug_id, "bug_no": bug.get("bug_no"),
                              "error": "bug_state_invalid"})
            continue
        if hub.store.active_regression(bug_id) and not body.get("reassign"):
            conflicts.append({"id": bug_id, "bug_no": bug.get("bug_no"),
                              "error": "regression_exists"})
            continue
        assignment, moved = hub.store.create_regression_task(
            bug, person_id, station_id=0, due_at=due_at)
        assignment["assignment_id"] = int(assignment.get("id") or 0)
        assigned.append({"id": bug_id, "bug_no": bug.get("bug_no"),
                         "assignment": assignment, "moved": moved})
    handler._json({"ok": True, "assigned": assigned, "conflicts": conflicts,
                   "count": len(assigned)}, 201 if assigned else 200)


def _regression_result(handler, hub, bug_id):
    principal = handler._perfbox_principal
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found")
    body = _json_body(handler)
    result = _text(body.get("result"), 16)
    if result not in ("pass", "fail"):
        raise ApiError(400, "result_invalid", "result must be pass or fail")
    if bug.get("state") != "verifying" or \
            bug.get("stage") not in ("to_regress", "regressing"):
        raise ApiError(400, "bug_state_invalid",
                       "只有「待回归 / 回归中」的缺陷可以回写回归结论")
    assignment_id = _int_field(body.get("assignment_id") or 0, "assignment_id", 0)
    assignment = hub.store.get_assignment(assignment_id) if assignment_id else {}
    if not assignment or assignment.get("kind") != "regression" \
            or int(assignment.get("bug_id") or 0) != int(bug["id"]):
        raise ApiError(404, "assignment_not_found")
    me = int((principal or {}).get("person_id") or 0)
    role = (principal or {}).get("role")
    if role == "tester" and int(assignment.get("person_id") or 0) != me:
        raise ApiError(403, "forbidden", "这条回归不是分配给你的")
    comment = str(body.get("comment") or "")[:2000]
    if result == "fail" and not comment.strip():
        raise ApiError(400, "comment_required", "回归不通过必须填写原因")
    run_id = _text(body.get("run_id") or "", 64)
    if run_id:
        run = hub.store.get_run(run_id)
        if not run or run.get("kind") != "regression" \
                or int(run.get("assignment_id") or 0) != assignment_id:
            raise ApiError(400, "run_not_regression")
        # 关联的回归执行若还开着，随结论一起收尾，避免工位长期被占用。
        if run.get("status") == "running":
            hub.store.finish_run(run_id, "pass" if result == "pass" else "fail",
                                 note=comment)
    updated, event_id = hub.store.regression_result(
        bug, assignment_id, result, comment, actor_person_id=me, run_id=run_id)
    handler._json({"ok": True, "bug": updated, "event_id": event_id,
                   "result": result})


def _list_regressions(handler, hub, query):
    state = _q(query, "state", "")
    if state and state not in ("todo", "doing", "active", "cancelled"):
        raise ApiError(400, "regression_state_invalid")
    person_id = _q(query, "person_id", "")
    person_id = _int_field(person_id, "person_id", 1) if person_id else 0
    project_id = _int_field(_q(query, "project_id", "") or 0, "project_id", 0)
    version_id = _int_field(_q(query, "version_id", "") or 0, "version_id", 0)
    page = _int_field(_q(query, "page", "1"), "page", 1)
    size = _int_field(_q(query, "page_size", "50"), "page_size", 1, 200)
    rows, total = hub.store.list_regressions(
        state=state, person_id=person_id, project_id=project_id,
        version_id=version_id, limit=size, offset=(page - 1) * size)
    for row in rows:
        if int(row.get("state") or 0) == 0:
            row["regression_state"] = "todo"
        elif int(row.get("state") or 0) == 1:
            row["regression_state"] = "doing"
        elif row.get("finish_kind") == "cancelled":
            row["regression_state"] = "cancelled"
        elif row.get("last_reg_state") == "closed":
            row["regression_state"] = "passed"
        elif row.get("last_reg_state") == "fixing":
            row["regression_state"] = "failed"
        else:
            row["regression_state"] = "cancelled"
    handler._json({"regressions": rows, "total": total, "page": page,
                   "page_size": size})


def _stats_summary(handler, hub, query):
    project_id = _int_field(_q(query, "project_id", "") or 0, "project_id", 0)
    version_id = _int_field(_q(query, "version_id", "") or 0, "version_id", 0)
    date_from = date_to = None
    if _q(query, "date_from", ""):
        date_from, _ = _day_range(_q(query, "date_from"))
    if _q(query, "date_to", ""):
        start, _ = _day_range(_q(query, "date_to"))
        date_to = start + 86400
    summary = hub.store.stats_summary(project_id, version_id, date_from, date_to)
    summary["today"] = hub.store.today_counts(*_day_range(
        time.strftime("%Y-%m-%d")))
    summary["scope"] = {"project_id": project_id, "version_id": version_id,
                        "date_from": _q(query, "date_from", ""),
                        "date_to": _q(query, "date_to", "")}
    handler._json(summary)


# ---- 报错看板（方案 v3）-----------------------------------------------------
# 权限只校验 view_board，并且**不做 _scope_query 的人员过滤**：口径是
# 「全车间可见」，测试员也能看全部工位。以后不要照 results 的写法加
# person_id 过滤，否则数字与页面口径会对不上。
ERROR_LEVELS = ("ef", "w", "all")
ERROR_ORIGINS = ("app", "sys", "all")
ERROR_KINDS = ("", "crash", "anr", "exc", "line", "other")
ERROR_MAX_SPAN = 90 * 86400
ERROR_EXPORT_MAX = 5000


def _keep_window(store):
    """服务端实际保留窗口；keep_days=0 表示永久，min_date 留空。"""
    keep = int(getattr(store, "keep_days", 0) or 0)
    min_date = ""
    if keep > 0:
        min_date = (datetime.now() - timedelta(days=keep - 1)).strftime("%Y-%m-%d")
    return {"keep_days": keep, "min_date": min_date}


def _error_scope(store, query):
    """解析报错看板的时间窗口与筛选；窗口读服务端实际 --keep-days。

    keep_days=0 表示永久保留：不做日期下夹，只限制单次跨度 90 天。
    """
    window = _keep_window(store)
    keep = window["keep_days"]
    min_date = window["min_date"]
    today = time.strftime("%Y-%m-%d")
    date_from = _text(_q(query, "date_from", ""), 20) or today
    date_to = _text(_q(query, "date_to", ""), 20) or today
    start, _ = _day_range(date_from)
    end_start, _ = _day_range(date_to)
    if end_start < start:
        date_from, date_to = date_to, date_from
        start, end_start = end_start, start
    truncated = False
    if min_date and date_from < min_date:
        date_from = min_date
        start, _ = _day_range(min_date)
        truncated = True
        if date_to < date_from:
            # 起止都早于窗口：整体抬到窗口起点，别留一个倒置的空区间。
            date_to = date_from
            end_start = start
    ts_from, ts_to = start, end_start + 86400
    if ts_to - ts_from > ERROR_MAX_SPAN:
        ts_from = ts_to - ERROR_MAX_SPAN
        date_from = datetime.fromtimestamp(ts_from).strftime("%Y-%m-%d")
        truncated = True
    level = _text(_q(query, "level", "ef"), 8) or "ef"
    if level not in ERROR_LEVELS:
        level = "ef"
    origin = _text(_q(query, "origin", "app"), 8) or "app"
    if origin not in ERROR_ORIGINS:
        origin = "app"
    kind = _text(_q(query, "kind", ""), 12)
    if kind not in ERROR_KINDS:
        kind = ""
    raw_station = _text(_q(query, "station_id", ""), 12)
    station_id = None
    if raw_station != "":
        try:
            station_id = int(raw_station)
        except (TypeError, ValueError):
            raise ApiError(400, "station_id_invalid", "station_id must be an integer")
    return {
        "keep_days": keep, "min_date": min_date, "truncated": truncated,
        "date_from": date_from, "date_to": date_to,
        "ts_from": ts_from, "ts_to": ts_to,
        "level": level, "origin": origin, "kind": kind,
        "station_id": station_id,
        "pkg": _text(_q(query, "pkg", ""), 120), "q": _text(_q(query, "q", ""), 100),
    }


def _error_filters(scope):
    return {"level": scope["level"], "origin": scope["origin"],
            "station_id": scope["station_id"], "pkg": scope["pkg"],
            "kind": scope["kind"], "q": scope["q"]}


def _error_scope_out(scope):
    out = {k: scope[k] for k in ("date_from", "date_to", "level", "origin",
                                 "kind", "pkg", "q")}
    out["station_id"] = scope["station_id"]
    return out


def _error_window(scope):
    return {"keep_days": scope["keep_days"], "min_date": scope["min_date"],
            "truncated": scope["truncated"]}


def _error_board(handler, hub, query):
    scope = _error_scope(hub.store, query)
    data = hub.store.error_board(scope["ts_from"], scope["ts_to"],
                                 **_error_filters(scope))
    data["scope"] = _error_scope_out(scope)
    data["window"] = _error_window(scope)
    handler._json(data)


def _error_groups(handler, hub, query):
    scope = _error_scope(hub.store, query)
    group_by = _text(_q(query, "group_by", "fingerprint"), 20) or "fingerprint"
    if group_by not in ("fingerprint", "station_pkg"):
        group_by = "fingerprint"
    page = _int_field(_q(query, "page", "1") or 1, "page", 1)
    page_size = _int_field(_q(query, "page_size", "50") or 50,
                           "page_size", 1, 200)
    data = hub.store.error_groups(
        scope["ts_from"], scope["ts_to"], group_by=group_by, page=page,
        page_size=page_size, **_error_filters(scope))
    data["window"] = _error_window(scope)
    handler._json(data)


def _error_fingerprint(handler, hub, query):
    fp = _text(_q(query, "fp", ""), 200)
    if not fp:
        raise ApiError(400, "fingerprint_required", "缺少 fp 参数")
    scope = _error_scope(hub.store, query)
    data = hub.store.error_fingerprint(fp, scope["ts_from"], scope["ts_to"],
                                       **_error_filters(scope))
    data["window"] = _error_window(scope)
    handler._json(data)


def _error_pkgs(handler, hub, query):
    scope = _error_scope(hub.store, query)
    handler._json({"pkgs": hub.store.error_pkgs(scope["ts_from"],
                                                scope["ts_to"]),
                   "window": _error_window(scope)})


def _error_csv_time(ts):
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return ""


def _error_export(handler, hub, query):
    """导出当前筛选（不分页）；列与页面当前视图一致，数字来自同一套 SQL。"""
    scope = _error_scope(hub.store, query)
    group_by = _text(_q(query, "group_by", "fingerprint"), 20) or "fingerprint"
    if group_by not in ("fingerprint", "station_pkg"):
        group_by = "fingerprint"
    data = hub.store.error_groups(
        scope["ts_from"], scope["ts_to"], group_by=group_by, page=1,
        page_size=ERROR_EXPORT_MAX, max_page_size=ERROR_EXPORT_MAX,
        **_error_filters(scope))
    if data["total"] > ERROR_EXPORT_MAX or data.get("truncated"):
        raise ApiError(400, "too_many_rows",
                       "筛选结果超过 %d 条，请缩小范围后再导出" % ERROR_EXPORT_MAX)
    if group_by == "station_pkg":
        headers = ["工位", "包名", "报错数", "崩溃", "ANR", "会话数", "指纹数",
                   "Top 指纹", "最近"]
    else:
        headers = ["类型", "级别", "来源", "TAG", "消息", "次数", "涉及会话",
                   "涉及工位", "首次", "最近", "指纹"]
    kind_text = {"crash": "崩溃", "anr": "ANR", "exc": "异常", "line": "普通"}
    rows = []
    for row in data["rows"]:
        if group_by == "station_pkg":
            if row.get("state") == "not_captured":
                rows.append([row.get("station_name") or "未关联工位", "未采集",
                             "未采集", "", "", row.get("sessions_total") or 0,
                             "", "", _error_csv_time(row.get("last_ts"))])
                continue
            top = ((row.get("top_tag") or "") + " " +
                   (row.get("top_msg") or "")).strip()
            rows.append([
                row.get("station_name") or "未关联工位",
                row.get("pkg") or "未标注", row.get("count"), row.get("crash"),
                row.get("anr"), row.get("sessions"), row.get("fingerprints"),
                top, _error_csv_time(row.get("last_ts")),
            ])
        else:
            rows.append([
                kind_text.get(row.get("kind"), "普通"),
                row.get("level") or "", "系统" if row.get("origin") == "sys" else "应用",
                row.get("tag") or "", row.get("message") or "", row.get("n"),
                row.get("sessions"), row.get("stations"),
                _error_csv_time(row.get("first_ts")),
                _error_csv_time(row.get("last_ts")), row.get("fingerprint") or "",
            ])
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\r\n")
    writer.writerow(headers)
    writer.writerows(rows)
    blob = text.getvalue().encode("utf-8-sig")
    filename = "errors-board-%s_%s.csv" % (scope["date_from"], scope["date_to"])
    handler._send(blob, "text/csv; charset=utf-8", 200, {
        "Content-Disposition":
            'attachment; filename="%s"; filename*=UTF-8\'\'%s'
            % (filename.encode("ascii", "ignore").decode("ascii") or "errors.csv",
               quote(filename)),
        "X-Content-Type-Options": "nosniff",
    })



def _serve_help_file(handler, name):
    """帮助中心的指导书与清单：只放行 help/ 下的 html、json，挡掉路径穿越。"""
    if not HELP_FILE_RE.match(name):
        return _error(handler, 404, "not_found")
    ctype = ("application/json; charset=utf-8" if name.endswith(".json")
             else "text/html; charset=utf-8")
    try:
        handler._send((STATIC / name).read_bytes(), ctype)
    except OSError:
        _error(handler, 404, "missing_static_file")


def _serve_static(handler, path):
    name = path.lstrip("/")
    if name in ("", "download"):
        name = "download.html"
    if name.startswith("help/"):
        return _serve_help_file(handler, name)
    if name not in ("test.html", "test.js", "login.html", "login.js",
                    "download.html", "download.js", "pair.html", "pair.js",
                    "help.html", "help.js", "sidebar.css", "sidebar.js"):
        return _error(handler, 404, "not_found")
    ctype = ("text/html; charset=utf-8" if name.endswith(".html")
             else "text/css; charset=utf-8" if name.endswith(".css")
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
        # 录制端据此决定 rec_stop 后上传还是删除本地段：只有 fail 才 keep。
        # Fail 点击即停录时 run 还是 running，靠 rec_keep 显式标记保留；
        # 这个值会落库，录制端离线重放时也不会丢。
        "status": run.get("status") or "",
        "keep": action == "stop" and (
            bool(run.get("rec_keep") or 0)
            or (run.get("status") or "") == "fail"),
        "server_time": time.time(),
    }


def recorder_command(hub, run, action, keep=None):
    """Relay start/stop/cancel to the run's recorder APK over WS.

    A run that picked a recorder is sent to that exact connection (recorders
    may be unbound and float between stations). Only legacy rows without a
    uid fall back to the old station/device match.

    `keep` is only meaningful for stop: the executor app's fail click uses
    keep=True before the defect form is submitted, so the video is uploaded
    while the run is still running. It is persisted on the run for replay.

    The run flow never blocks on the recorder: the command is marked pending
    in the DB and replayed by Hub.replay_rec() when the APK reconnects.
    Returns whether a recorder was online at call time."""
    if action == "stop" and keep is not None:
        hub.store.set_run_rec_keep(run["id"], bool(keep))
        run = hub.store.get_run(run["id"]) or run
    elif action in ("start", "cancel"):
        hub.store.set_run_rec_keep(run["id"], False)
        run = hub.store.get_run(run["id"]) or run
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
    open_sessions = hub.store.open_sessions_by_station()
    ws_summary = {"pending_requests": 0, "stale": 0, "locked": 0,
                  "occupied": 0, "offline": 0}
    rows = []
    for st in hub.store.list_stations():
        sid = st["id"]
        links = _station_links(hub, now, st)
        run = running.get(sid)
        last = latest.get(sid)
        sess = open_sessions.get(sid)
        pending = hub.store.pending_handover_for_station(sid) if sess else {}
        locked = (st.get("status") or "NORMAL") == "LOCKED"
        if locked:
            ws_summary["locked"] += 1
        if sess:
            ws_summary["occupied"] += 1
            if sess.get("state") == "STALE":
                ws_summary["stale"] += 1
            elif sess.get("state") == "OFFLINE":
                ws_summary["offline"] += 1
        if pending:
            ws_summary["pending_requests"] += 1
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
        ws_state = "locked" if locked and not sess else (
            (sess.get("state") or "idle").lower() if sess else "idle")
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
            "locked": locked,
            "lock_note": st.get("lock_note") or "",
            "ws_state": ws_state,
            "ws_state_text": WS_STATE_LABELS.get(
                "LOCKED" if ws_state == "locked" else ws_state.upper(), ws_state),
            "session": _ws_out(hub, sess, now, st) if sess else None,
            "request": ({"id": int(pending["id"]),
                         "to_user_id": int(pending.get("to_user_id") or 0),
                         "expires_at": float(pending.get("expires_at") or 0)}
                        if pending else None),
        })
    handler._json({"now": now, "today": hub.store.today_counts(day_start, day_end),
                   "rules": _connection_rules(), "stations": rows,
                   "workstation": ws_summary,
                   "release_reasons": [{"value": k, "label": v}
                                       for k, v in WS_RELEASE_REASONS.items()],
                   "candidates": _ws_candidates(hub),
                   "online_devices": _online_devices(hub)})


# ---- handlers: persons / stations ----------------------------------------
def _list_persons(handler, hub, query):
    active = _q(query, "active", "")
    active = None if active == "" else active not in ("0", "false")
    handler._json({"persons": [_person_brief(p)
                               for p in hub.store.list_persons(active)]})


def _create_person(handler, hub):
    body = _json_body(handler)
    name = _text(body.get("name"), 60)
    if not name:
        raise ApiError(400, "name_required")
    try:
        pid = hub.store.create_person(name, _text(body.get("code"), 60))
    except sqlite3.IntegrityError:
        raise ApiError(409, "person_exists", "name already used")
    handler._json({"id": pid, "person": _person_brief(hub.store.get_person(pid))}, 201)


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
    if hub.store.station_by_name(name):
        raise ApiError(409, "station_name_exists",
                       "工位名「%s」已经被使用了，换一个名字再添加" % name)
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
    person_id = _person_id_from_request(handler, hub, query)
    principal = handler._perfbox_principal or {}
    if person_id and not principal.get("legacy") and \
            int(principal.get("person_id") or 0) != int(person_id):
        person_id = int(principal.get("person_id") or 0)
    # V1：心跳就是执行端的「在线证明」，先让会话判定说了算。被拦下的心跳
    # 不写在线记录、也不把人员记到新工位，否则看板会把这个人算到别人工位上。
    session = _ws_attach_from_exec(hub, sid, person_id, device)
    blocked = _ws_beat_blocked(hub, sid, session)
    if blocked:
        status, code, message = blocked
        handler._json({"ok": False, "error": code, "message": message,
                       "station_id": sid, "workstation": session}, status)
        return
    hub.note_app_seen(sid, person_id=person_id, device=device, source="app")
    beat = hub.station_heartbeat(sid)
    handler._json({"ok": True, "station_id": sid,
                   "last_beat": beat.get("last_beat"),
                   "source": beat.get("source") or "",
                   "beat_count": int(beat.get("beat_count") or 0),
                   "online_seconds": APP_ONLINE_SECONDS,
                   "workstation": session})


def _ws_beat_blocked(hub, station_id, session):
    """心跳被会话判定拦下时返回 (HTTP 状态, 错误码, 文案)。

    旧 App 不看心跳响应，但服务端不再把这个人和这个工位算成在线；
    新版 App 可以直接按 workstation 里的字段弹冲突页。
    """
    if not session:
        return None
    station = hub.store.get_station(int(station_id)) or {}
    if session.get("occupied_elsewhere"):
        other = session["occupied_elsewhere"]
        return (409, "40906", "你当前在 %s 使用中，一个账号同时只能占一个工位"
                % (other.get("station_name") or other.get("station_id") or ""))
    if session.get("conflict"):
        sess = session.get("session") or {}
        return (409, "40901", "%s 当前由 %s 使用中"
                % (station.get("name") or station_id, sess.get("user_name") or "他人"))
    if session.get("locked"):
        return (423, "42301", "该工位正在维修，暂不可用，请联系管理员")
    return None


# ---- 工位会话 (V1) ---------------------------------------------------------
def _ws_person_id(principal):
    pid = int((principal or {}).get("person_id") or 0)
    if pid <= 0:
        raise ApiError(403, "person_required", "该操作需要人员账号，请联系管理员")
    return pid


def _ws_station_arg(handler, hub, body=None, query=None):
    """工位参数：body.station_id 优先，其次请求头/query，与现有 App 一致。"""
    raw = (body or {}).get("station_id")
    if raw is None:
        raw = _q(query or {}, "station_id", "")
    if raw in (None, ""):
        raw = handler.headers.get(APP_STATION_HEADER) or ""
    try:
        sid = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ApiError(400, "station_required", "缺少工位编号")
    if sid <= 0:
        raise ApiError(400, "station_required", "缺少工位编号")
    station = hub.store.get_station(sid)
    if not station:
        raise ApiError(404, "station_not_found", "工位不存在")
    return sid, station


def _ws_reason_text(reason):
    return WS_CLOSE_LABELS.get(str(reason or ""), str(reason or ""))


def _ws_out(hub, row, now=None, station=None):
    """会话对外视图。agent_online 以「这台工位的采集端 WS 连接」为准。"""
    if not row:
        return None
    now = time.time() if now is None else float(now)
    station_id = int(row.get("station_id") or 0)
    if station is None:
        station = hub.store.get_station(station_id) or {}
    state = row.get("state") or "CLOSED"
    # 采集端绑定码入口已下线：没有 agent 绑定的会话也按正常占用处理，
    # 历史 UNVERIFIED 行统一按 ACTIVE 输出（离线/残留状态照旧）。
    if state == "UNVERIFIED":
        state = "ACTIVE"
    agent_bound = bool(row.get("agent_device_id"))
    agent_online = bool(row.get("agent_online"))
    if agent_bound:
        try:
            st = hub.device_state(str(station.get("device") or ""))
            if st is not None:
                agent_online = bool(st.online)
        except Exception:  # noqa: BLE001 - 展示字段，绝不因连接状态报错
            pass
    started = float(row.get("started_at") or 0)
    closed = float(row.get("closed_at") or 0)
    grace = 0
    if state == "OFFLINE":
        since = float(row.get("offline_since") or 0) or now
        grace = max(0, int(WS_STALE_SECONDS - (now - since)))
    return {
        "id": int(row.get("id") or 0),
        "code": "S-%d" % int(row.get("id") or 0),
        "station_id": station_id,
        "station_name": row.get("station_name") or station.get("name") or "",
        "user_id": int(row.get("user_id") or 0),
        "user_name": row.get("user_name") or "",
        "team_name": row.get("team_name") or "",
        "state": state,
        "state_text": WS_STATE_LABELS.get(state, state),
        "is_open": bool(row.get("open_flag")),
        "agent_bound": agent_bound,
        "agent_online": agent_online,
        "agent_device_id": row.get("agent_device_id") or "",
        "task_running": bool(row.get("task_running")),
        "exec_device_id": row.get("exec_device_id") or "",
        "started_at": started,
        "used_seconds": max(0, int((closed or now) - started)) if started else 0,
        "exec_heartbeat_at": float(row.get("exec_heartbeat_at") or 0),
        "agent_heartbeat_at": float(row.get("agent_heartbeat_at") or 0),
        "offline_since": float(row.get("offline_since") or 0),
        "grace_left": grace,
        "closed_at": closed,
        "close_reason": row.get("close_reason") or "",
        "close_reason_text": _ws_reason_text(row.get("close_reason")),
        "handover_to": int(row.get("handover_to") or 0),
        "operator_id": int(row.get("operator_id") or 0),
        "operator_note": row.get("operator_note") or "",
        "data_quality": row.get("data_quality") or "",
        "station_locked": (station.get("status") or "NORMAL") == "LOCKED",
        "lock_note": station.get("lock_note") or "",
    }


def _ws_notify(hub, target_type, target_id, kind, title, body="", related=""):
    try:
        hub.store.add_notify(target_type, str(target_id), kind, title, body,
                             related)
    except Exception:  # noqa: BLE001 - 通知失败不影响主流程
        pass


def _ws_clear_side_effects(hub, session_id, station_id, status="AUTO_CLEARED"):
    """会话结束后清理：未用的绑定码作废、PENDING 申请结清。"""
    try:
        hub.store.clear_pending_handovers(station_id, status)
    except Exception:  # noqa: BLE001
        pass


def _ws_attach_from_exec(hub, station_id, person_id, device="", now=None):
    """执行端心跳顺带续会话：没会话且工位空闲就建；别人的会话只返回不覆盖。

    这就是现有 App（不改代码）也能享受到「不再覆盖占用」的接入点：同一个工位
    谁的心跳先到谁占住，后来者的心跳不会改写归属。
    """
    now = time.time() if now is None else float(now)
    store = hub.store
    station = store.get_station(int(station_id)) or {}
    if not station:
        return None
    sess = store.open_workstation_session(int(station_id))
    if sess:
        if person_id and int(sess.get("user_id") or 0) and \
                int(sess["user_id"]) != int(person_id):
            return {"conflict": True, "session": _ws_out(hub, sess, now, station)}
        state = None
        if sess.get("state") == "OFFLINE":
            state = "ACTIVE"
        store.touch_ws_exec_heartbeat(int(sess["id"]), now, state=state,
                                      clear_offline=bool(state))
        fresh = store.get_workstation_session(int(sess["id"]))
        return {"conflict": False, "session": _ws_out(hub, fresh, now, station)}
    if not person_id:
        return None
    if (station.get("status") or "NORMAL") == "LOCKED":
        return {"locked": True, "station_id": int(station_id)}
    other = store.open_workstation_session_for_user(int(person_id))
    if other:
        return {"occupied_elsewhere": _ws_out(hub, other, now)}
    person = store.get_person(int(person_id)) or {}
    try:
        sid = store.create_workstation_session(
            int(station_id), station.get("name") or "", int(person_id),
            person.get("name") or "", device, "ACTIVE", now)
    except sqlite3.IntegrityError:
        return None
    fresh = store.get_workstation_session(sid)
    return {"conflict": False, "created": True,
            "session": _ws_out(hub, fresh, now, station)}


def _ws_login(handler, hub):
    """执行端登录：人不合格返回 ALREADY_OCCUPIED / RESIDUAL_ELSEWHERE，
    工位不合格返回 CONFLICT / STALE。校验顺序按 V1 §5.2 ①，不能换。"""
    principal = handler._perfbox_principal or {}
    pid = _ws_person_id(principal)
    body = _json_body(handler)
    station_id, station = _ws_station_arg(handler, hub, body)
    device = _text(body.get("device_id") or
                   handler.headers.get(APP_DEVICE_HEADER), 120)
    now = time.time()
    store = hub.store
    if (station.get("status") or "NORMAL") == "LOCKED":
        raise ApiError(423, "42301", "该工位正在维修，暂不可用，请联系管理员")
    # ② 这个账号在别的工位有效占用 → 拦掉，原工位一个字节都不动
    mine = store.open_workstation_session_for_user(pid)
    if mine and int(mine.get("station_id") or 0) != station_id:
        if mine.get("state") in store.WS_OPEN_STATES:
            return handler._json({
                "result": "ALREADY_OCCUPIED", "code": "40906",
                "occupied": {"workstation_id": int(mine["station_id"]),
                             "workstation_name": mine.get("station_name") or "",
                             "used_seconds": int(now - float(
                                 mine.get("started_at") or now)),
                             "state": mine.get("state"),
                             "session_id": int(mine["id"])}})
        # ③ 只剩残留 → 让用户先确认回收
        if mine.get("state") == "STALE":
            since = float(mine.get("offline_since") or 0) or \
                float(mine.get("exec_heartbeat_at") or 0) or \
                float(mine.get("started_at") or now)
            return handler._json({
                "result": "RESIDUAL_ELSEWHERE",
                "residual": {"workstation_id": int(mine["station_id"]),
                             "workstation_name": mine.get("station_name") or "",
                             "session_id": int(mine["id"]),
                             "disconnected_minutes": int((now - since) / 60)}})
    # ④ 本工位进行中会话
    sess = store.open_workstation_session(station_id)
    if sess:
        if int(sess.get("user_id") or 0) == pid:
            # 换机器不换工位：同一条会话迁移设备，不新建
            store.update_workstation_session(int(sess["id"]), {
                "exec_device_id": device,
                "exec_heartbeat_at": now,
                "state": "ACTIVE",
                "offline_since": 0})
            store.add_ws_event(int(sess["id"]), station_id, "设备切换", pid,
                               device, now)
            fresh = store.get_workstation_session(int(sess["id"]))
            return handler._json({"result": "OK",
                                  "session": _ws_out(hub, fresh, now, station)})
        if sess.get("state") == "STALE":
            since = float(sess.get("offline_since") or 0) or \
                float(sess.get("exec_heartbeat_at") or 0) or \
                float(sess.get("started_at") or now)
            return handler._json({
                "result": "STALE",
                "residual": {"user_name": sess.get("user_name") or "",
                             "disconnected_minutes": int((now - since) / 60),
                             "session_id": int(sess["id"]),
                             "user_id": int(sess.get("user_id") or 0),
                             "can_reclaim": int(sess.get("user_id") or 0) == pid}})
        pending = store.pending_handover_for_station(station_id)
        return handler._json({
            "result": "CONFLICT", "code": "40901",
            "occupant": {"user_name": sess.get("user_name") or "",
                         "user_id": int(sess.get("user_id") or 0),
                         "used_seconds": int(now - float(
                             sess.get("started_at") or now)),
                         "state": sess.get("state"),
                         "task_running": bool(sess.get("task_running")),
                         "can_request": True},
            "request_id": int(pending["id"]) if pending else None,
            "session_id": int(sess["id"])})
    # ⑤ 建会话；唯一索引再兜一次
    person = hub.store.get_person(pid) or {}
    try:
        sid = store.create_workstation_session(
            station_id, station.get("name") or "", pid,
            person.get("name") or principal.get("name") or "", device,
            "ACTIVE", now)
    except sqlite3.IntegrityError:
        raise ApiError(409, "40906", "你已经在其他工位使用中，请先结束那边的使用")
    fresh = store.get_workstation_session(sid)
    return handler._json({"result": "OK",
                          "session": _ws_out(hub, fresh, now, station)})


def _ws_heartbeat(handler, hub):
    principal = handler._perfbox_principal or {}
    pid = _ws_person_id(principal)
    body = _json_body(handler)
    session_id = _int_field(body.get("session_id") or 0, "session_id", 1)
    now = time.time()
    sess = hub.store.get_workstation_session(session_id)
    if not sess or not sess.get("open_flag"):
        raise ApiError(404, "40401", "会话已结束，请重新登录")
    if int(sess.get("user_id") or 0) != pid and principal.get("role") != "admin":
        raise ApiError(403, "40301", "不能给别人的会话发心跳")
    state = None
    if sess.get("state") == "OFFLINE":
        state = "ACTIVE"
    task = body.get("task_running")
    hub.store.touch_ws_exec_heartbeat(
        session_id, now, task_running=task, state=state,
        clear_offline=bool(state))
    fresh = hub.store.get_workstation_session(session_id)
    hub.note_app_seen(int(sess.get("station_id") or 0), now, person_id=pid,
                      source="app")
    handler._json({"ok": True, "server_time": now,
                   "state": fresh.get("state"),
                   "agent_bound": bool(fresh.get("agent_device_id")),
                   "notice": "",
                   "session": _ws_out(hub, fresh, now)})


def _ws_logout(handler, hub):
    principal = handler._perfbox_principal or {}
    pid = _ws_person_id(principal)
    body = _json_body(handler) if _has_unread_body(handler, "POST") else {}
    now = time.time()
    sess = {}
    if body.get("session_id"):
        sess = hub.store.get_workstation_session(
            _int_field(body.get("session_id"), "session_id", 1))
        if sess and int(sess.get("user_id") or 0) != pid:
            raise ApiError(403, "40301", "不能结束别人的会话")
    if not sess or not sess.get("open_flag"):
        sess = hub.store.open_workstation_session_for_user(pid)
    if not sess or not sess.get("open_flag"):
        return handler._json({"ok": True, "closed": False})
    closed = hub.store.close_workstation_session(
        int(sess["id"]), "user_logout", operator_id=pid, note="本人退出", now=now)
    if closed:
        _ws_clear_side_effects(hub, int(sess["id"]),
                               int(sess.get("station_id") or 0))
        _ws_notify(hub, "ADMIN", "", "SESSION_CLOSED", "工位会话结束",
                   "%s 在 %s 结束了使用" % (sess.get("user_name") or "",
                                          sess.get("station_name") or ""),
                   str(sess["id"]))
    handler._json({"ok": True, "closed": closed})


def _ws_reclaim(handler, hub, session_id):
    principal = handler._perfbox_principal or {}
    pid = _ws_person_id(principal)
    body = _json_body(handler) if _has_unread_body(handler, "POST") else {}
    if body.get("confirmed") is not True:
        raise ApiError(400, "confirm_required", "请先确认回收残留会话")
    now = time.time()
    sess = hub.store.get_workstation_session(session_id)
    if not sess:
        raise ApiError(404, "40401", "会话不存在或已结束")
    if int(sess.get("user_id") or 0) != pid:
        raise ApiError(403, "40301", "只能回收自己的残留会话")
    if sess.get("state") != "STALE":
        raise ApiError(409, "40904", "会话状态已变化，请刷新后重试")
    if not hub.store.close_workstation_session(
            session_id, "abnormal", operator_id=pid, note="本人回收残留", now=now):
        raise ApiError(409, "40904", "会话状态已变化，请刷新后重试")
    _ws_clear_side_effects(hub, session_id, int(sess.get("station_id") or 0))
    _ws_notify(hub, "ADMIN", "", "SESSION_RECLAIMED", "残留会话已回收",
               "%s 回收了 %s 的残留会话" % (sess.get("user_name") or "",
                                        sess.get("station_name") or ""),
               str(session_id))
    handler._json({"ok": True, "session_id": session_id})


def _ws_bind_code(handler, hub):
    principal = handler._perfbox_principal or {}
    pid = _ws_person_id(principal)
    now = time.time()
    sess = hub.store.open_workstation_session_for_user(pid)
    if not sess:
        raise ApiError(404, "40401", "会话已结束，请重新登录")
    code = ""
    for _ in range(20):
        candidate = "%06d" % secrets.randbelow(1000000)
        if not hub.store.bind_code_exists(candidate):
            code = candidate
            break
    if not code:
        raise ApiError(500, "code_exhausted", "绑定码生成失败，请重试")
    hub.store.create_agent_bind_code(
        code, pid, int(sess.get("station_id") or 0), int(sess["id"]),
        WS_BIND_TTL, now)
    handler._json({"ok": True, "code": code,
                   "expires_at": now + WS_BIND_TTL,
                   "ttl": WS_BIND_TTL,
                   "session_id": int(sess["id"]),
                   "station_name": sess.get("station_name") or ""})


def _bind_failed(ip, now):
    with _BIND_FAIL_LOCK:
        arr = [t for t in _BIND_FAILS.get(ip, []) if now - t < WS_BIND_FAIL_WINDOW]
        arr.append(now)
        _BIND_FAILS[ip] = arr


def _bind_limited(ip, now):
    with _BIND_FAIL_LOCK:
        arr = [t for t in _BIND_FAILS.get(ip, []) if now - t < WS_BIND_FAIL_WINDOW]
        _BIND_FAILS[ip] = arr
        return len(arr) >= WS_BIND_FAIL_LIMIT


def _ws_agent_bind(handler, hub):
    """采集端提交 6 位码。设备 token 也能调（设备认证，不是人员认证）。"""
    ip = _client_ip(handler)
    now = time.time()
    if _bind_limited(ip, now):
        raise ApiError(429, "42901", "操作太频繁，请稍后再试")
    try:
        body = _json_body(handler)
        code = _text(body.get("code"), 12)
        agent_device = _text(body.get("agent_device_id") or
                             body.get("device_id"), 120)
        if not code:
            raise ApiError(400, "code_required", "请输入 6 位绑定码")
        row = hub.store.agent_bind_code(code)
        if not row or row.get("status") == "EXPIRED" or \
                float(row.get("expires_at") or 0) <= now:
            raise ApiError(400, "41001", "绑定码已过期，请在执行端重新生成")
        if row.get("status") == "USED" or float(row.get("used_at") or 0) > 0:
            raise ApiError(409, "41002", "该绑定码已被使用")
        if row.get("status") != "VALID":
            raise ApiError(400, "41001", "绑定码已失效，请在执行端重新生成")
        session_id = int(row.get("session_id") or 0)
        sess = hub.store.get_workstation_session(session_id)
        if not sess or not sess.get("open_flag"):
            raise ApiError(404, "40401", "会话已结束，请重新登录")
        if not agent_device:
            agent_device = "agent-%d" % int(sess.get("station_id") or 0)
        # 这台采集端当前挂在别人的会话上 → 先解绑
        for open_sess in hub.store.open_workstation_sessions():
            if open_sess.get("agent_device_id") == agent_device and \
                    int(open_sess["id"]) != session_id:
                raise ApiError(409, "40905",
                               "该采集端当前属于 %s，需先解绑"
                               % (open_sess.get("user_name") or "他人"))
        if not hub.store.use_agent_bind_code(code, agent_device, now):
            raise ApiError(409, "41002", "该绑定码已被使用")
        hub.store.bind_agent_to_session(session_id, agent_device, now)
        _ws_notify(hub, "EXEC", str(sess.get("user_id") or 0), "SESSION_BOUND",
                   "采集端绑定成功",
                   "已绑定 %s · 工位 %s · 会话 S-%d" % (
                       sess.get("user_name") or "", sess.get("station_name") or "",
                       session_id), str(session_id))
        fresh = hub.store.get_workstation_session(session_id)
        handler._json({"ok": True, "session": _ws_out(hub, fresh, now)})
    except ApiError:
        _bind_failed(ip, now)
        raise


def _ws_agent_heartbeat(handler, hub):
    body = _json_body(handler)
    now = time.time()
    session_id = 0
    if body.get("session_id"):
        session_id = _int_field(body.get("session_id"), "session_id", 1)
    else:
        agent_device = _text(body.get("agent_device_id") or
                             body.get("device_id"), 120)
        for sess in hub.store.open_workstation_sessions():
            if agent_device and sess.get("agent_device_id") == agent_device:
                session_id = int(sess["id"])
                break
    if not session_id:
        raise ApiError(404, "40401", "该采集端还没有绑定会话")
    sess = hub.store.get_workstation_session(session_id)
    if not sess or not sess.get("open_flag"):
        raise ApiError(404, "40401", "会话已结束，数据不再归属")
    hub.store.touch_ws_agent_heartbeat(session_id, now)
    handler._json({"ok": True, "server_time": now, "session_id": session_id,
                   "state": sess.get("state"),
                   "station_id": int(sess.get("station_id") or 0)})


def _ws_agent_unbind(handler, hub):
    body = _json_body(handler) if _has_unread_body(handler, "POST") else {}
    now = time.time()
    principal = handler._perfbox_principal or {}
    session_id = 0
    if body.get("session_id"):
        session_id = _int_field(body.get("session_id"), "session_id", 1)
    agent_device = _text(body.get("agent_device_id") or
                         body.get("device_id") or principal.get("name"), 120)
    if not session_id:
        for sess in hub.store.open_workstation_sessions():
            if agent_device and sess.get("agent_device_id") == agent_device:
                session_id = int(sess["id"])
                break
        if not session_id and principal.get("person_id"):
            own = hub.store.open_workstation_session_for_user(
                int(principal["person_id"]))
            session_id = int(own.get("id") or 0) if own else 0
    if not session_id:
        raise ApiError(404, "40401", "没有可解绑的会话")
    sess = hub.store.get_workstation_session(session_id)
    if not sess or not sess.get("open_flag"):
        raise ApiError(404, "40401", "会话已结束")
    is_admin = principal.get("role") == "admin"
    is_owner = principal.get("person_id") and \
        int(principal["person_id"]) == int(sess.get("user_id") or 0)
    is_agent = agent_device and agent_device == (sess.get("agent_device_id") or "")
    if not (is_admin or is_owner or is_agent):
        raise ApiError(403, "40301", "没有权限解绑这台采集端")
    hub.store.unbind_agent_from_session(session_id, now,
                                        actor_id=int(principal.get("person_id") or 0),
                                        note=agent_device)
    handler._json({"ok": True, "session": _ws_out(
        hub, hub.store.get_workstation_session(session_id), now)})


def _ws_request(handler, hub, station_id):
    principal = handler._perfbox_principal or {}
    pid = _ws_person_id(principal)
    now = time.time()
    station = hub.store.get_station(station_id)
    if not station:
        raise ApiError(404, "station_not_found", "工位不存在")
    sess = hub.store.open_workstation_session(station_id)
    if not sess:
        raise ApiError(409, "40904", "该工位当前没有会话，直接登录即可")
    if int(sess.get("user_id") or 0) == pid:
        raise ApiError(409, "already_yours", "这个工位本来就是你在用")
    if sess.get("state") == "STALE":
        raise ApiError(409, "40904", "该工位是异常残留，请联系管理员释放")
    mine = hub.store.open_workstation_session_for_user(pid)
    if mine and int(mine.get("station_id") or 0) != station_id:
        raise ApiError(409, "40906", "你已在「%s」使用中，请先结束那边的使用"
                       % (mine.get("station_name") or "其他工位"))
    pending = hub.store.pending_handover_for_station(station_id)
    if pending:
        return handler._json({"ok": True, "request_id": int(pending["id"]),
                              "expires_at": float(pending.get("expires_at") or 0),
                              "idempotent": True})
    rid = hub.store.create_handover_request(
        int(sess["id"]), station_id, int(sess.get("user_id") or 0), pid,
        WS_HANDOVER_TTL, now)
    person = hub.store.get_person(pid) or {}
    _ws_notify(hub, "EXEC", str(sess.get("user_id") or 0), "HANDOVER_REQUEST",
               "有人想接手你的工位",
               "%s 申请使用 %s，请在执行端同意或拒绝（3 分钟内有效）" % (
                   person.get("name") or principal.get("name") or "",
                   station.get("name") or ""), str(rid))
    handler._json({"ok": True, "request_id": rid,
                   "expires_at": now + WS_HANDOVER_TTL,
                   "ttl": WS_HANDOVER_TTL})


def _ws_handover(handler, hub, request_id, action):
    principal = handler._perfbox_principal or {}
    pid = _ws_person_id(principal)
    now = time.time()
    req = hub.store.handover_request(request_id)
    if not req:
        raise ApiError(404, "40401", "申请不存在")
    if req.get("status") != "PENDING":
        raise ApiError(409, "40904", "申请状态已变化，请刷新后重试")
    if _ws_request_expired(now, req):
        hub.store.update_handover_request(request_id, {"status": "EXPIRED"})
        raise ApiError(409, "40904", "申请已超时，可以让对方直接接管")
    if action == "revoke":
        if int(req.get("to_user_id") or 0) != pid:
            raise ApiError(403, "40301", "只能撤回自己提的申请")
        hub.store.update_handover_request(request_id, {"status": "REVOKED"})
        return handler._json({"ok": True, "status": "REVOKED"})
    if int(req.get("from_user_id") or 0) != pid and \
            principal.get("role") != "admin":
        raise ApiError(403, "40301", "只有被申请的人可以处理这条申请")
    if action == "reject":
        hub.store.update_handover_request(
            request_id, {"status": "REJECTED", "responded_at": now})
        _ws_notify(hub, "EXEC", str(req.get("to_user_id") or 0),
                   "HANDOVER_RESULT", "交接被拒绝",
                   "%s 拒绝了这次申请，你可以稍后再试或换工位"
                   % (principal.get("name") or ""), str(request_id))
        return handler._json({"ok": True, "status": "REJECTED"})
    # 同意：先校验申请人此刻是否已在别的工位用着（V1 §6.3 第 3 步）
    sess = hub.store.get_workstation_session(int(req.get("session_id") or 0))
    if not sess or not sess.get("open_flag"):
        hub.store.update_handover_request(request_id, {"status": "EXPIRED"})
        raise ApiError(409, "40904", "工位状态已变化，请刷新后重试")
    to_user = int(req.get("to_user_id") or 0)
    applicant = hub.store.open_workstation_session_for_user(to_user)
    if applicant and int(applicant.get("station_id") or 0) != int(req["station_id"]):
        hub.store.update_handover_request(
            request_id, {"status": "REJECTED", "responded_at": now})
        _ws_notify(hub, "EXEC", str(to_user), "HANDOVER_RESULT", "交接未完成",
                   "交接未完成：你已在其他工位使用中", str(request_id))
        _ws_notify(hub, "EXEC", str(req.get("from_user_id") or 0),
                   "HANDOVER_RESULT", "交接未完成",
                   "交接未完成：对方已在其他工位使用中", str(request_id))
        raise ApiError(409, "40906", "交接未完成：对方已在其他工位使用中")
    station = hub.store.get_station(int(req["station_id"])) or {}
    if not hub.store.close_workstation_session(
            int(sess["id"]), "handover", operator_id=pid,
            note="交接给 %s" % to_user, handover_to=to_user, now=now):
        raise ApiError(409, "40904", "工位状态已变化，请刷新后重试")
    person = hub.store.get_person(to_user) or {}
    new_id = hub.store.create_workstation_session(
        int(req["station_id"]), station.get("name") or "", to_user,
        person.get("name") or "", "", "ACTIVE", now)
    hub.store.update_handover_request(
        request_id, {"status": "ACCEPTED", "responded_at": now,
                     "result_session_id": new_id})
    hub.store.clear_pending_handovers(int(req["station_id"]), "AUTO_CLEARED")
    _ws_notify(hub, "EXEC", str(to_user), "HANDOVER_RESULT", "工位已到手",
               "%s 已同意把 %s 交接给你，登录后绑定采集端即可" % (
                   principal.get("name") or "",
                   station.get("name") or ""), str(new_id))
    _ws_notify(hub, "EXEC", str(req.get("from_user_id") or 0),
               "HANDOVER_RESULT", "已完成交接",
               "%s 已接手 %s，你的旧会话已结束" % (
                   person.get("name") or "", station.get("name") or ""),
               str(new_id))
    handler._json({"ok": True, "status": "ACCEPTED", "session_id": new_id,
                   "session": _ws_out(hub, hub.store.get_workstation_session(new_id),
                                      now, station)})


def _ws_request_expired(now, req):
    return float(req.get("expires_at") or 0) <= now


def _ws_takeover_after_timeout(handler, hub, station_id):
    principal = handler._perfbox_principal or {}
    pid = _ws_person_id(principal)
    now = time.time()
    req = hub.store.pending_handover_for_station(station_id)
    if not req:
        raise ApiError(404, "40401", "没有可用的交接申请")
    if int(req.get("to_user_id") or 0) != pid:
        raise ApiError(403, "40301", "只能接管自己申请的工位")
    if not _ws_request_expired(now, req):
        raise ApiError(409, "40904", "对方还在响应时间内，请稍等")
    sess = hub.store.open_workstation_session(station_id)
    if not sess:
        hub.store.update_handover_request(int(req["id"]), {"status": "AUTO_CLEARED"})
        raise ApiError(409, "40904", "工位已空出，请直接登录")
    if sess.get("task_running"):
        raise ApiError(409, "40903", "该工位有任务在跑，需等完成或联系管理员")
    mine = hub.store.open_workstation_session_for_user(pid)
    if mine and int(mine.get("station_id") or 0) != station_id:
        raise ApiError(409, "40906", "你已在「%s」使用中，请先结束那边的使用"
                       % (mine.get("station_name") or "其他工位"))
    station = hub.store.get_station(station_id) or {}
    if not hub.store.close_workstation_session(
            int(sess["id"]), "takeover_after_timeout", operator_id=pid,
            note="申请超时后接管", handover_to=pid, now=now):
        raise ApiError(409, "40904", "工位状态已变化，请刷新后重试")
    person = hub.store.get_person(pid) or {}
    new_id = hub.store.create_workstation_session(
        station_id, station.get("name") or "", pid,
        person.get("name") or principal.get("name") or "", "", "ACTIVE", now)
    hub.store.update_handover_request(
        int(req["id"]), {"status": "EXPIRED", "responded_at": now,
                         "result_session_id": new_id})
    hub.store.clear_pending_handovers(station_id, "AUTO_CLEARED")
    _ws_notify(hub, "EXEC", str(sess.get("user_id") or 0), "SESSION_CLOSED",
               "工位已被接管",
               "%s 在申请超时后接管了 %s" % (
                   person.get("name") or "", station.get("name") or ""),
               str(sess["id"]))
    handler._json({"ok": True, "session_id": new_id,
                   "session": _ws_out(hub, hub.store.get_workstation_session(new_id),
                                      now, station)})


def _ws_require_admin(handler):
    principal = handler._perfbox_principal or {}
    if principal.get("legacy") or principal.get("role") != "admin":
        raise ApiError(403, "forbidden", "只有管理员可以执行该操作")
    return principal


def _ws_admin_release(handler, hub, station_id):
    principal = _ws_require_admin(handler)
    body = _json_body(handler)
    if body.get("confirmed") is not True:
        raise ApiError(400, "confirm_required", "请先勾选确认")
    reason = _text(body.get("reason"), 32) or "other"
    note = _text(body.get("note"), 200)
    now = time.time()
    sess = hub.store.open_workstation_session(station_id)
    if not sess:
        raise ApiError(409, "40904", "会话已经结束，请刷新")
    if not hub.store.close_workstation_session(
            int(sess["id"]), "force_release", operator_id=int(principal["person_id"]),
            note="%s %s" % (WS_RELEASE_REASONS.get(reason, reason), note), now=now):
        raise ApiError(409, "40904", "会话已经结束，请刷新")
    hub.store.clear_pending_handovers(station_id, "AUTO_CLEARED")
    _ws_notify(hub, "EXEC", str(sess.get("user_id") or 0), "SESSION_CLOSED",
               "工位已被管理员释放",
               "该工位已被管理员释放，当前采集结果不再归属到你",
               str(sess["id"]))
    handler._json({"ok": True, "session_id": int(sess["id"])})


def _ws_admin_takeover(handler, hub, station_id):
    principal = _ws_require_admin(handler)
    body = _json_body(handler)
    if body.get("confirmed") is not True:
        raise ApiError(400, "confirm_required", "请先勾选确认")
    to_user = _int_field(body.get("to_user_id") or 0, "to_user_id", 1)
    person = hub.store.get_person(to_user)
    if not person or not int(person.get("active") or 0):
        raise ApiError(404, "person_not_found", "接管人不存在或已停用")
    now = time.time()
    other = hub.store.open_workstation_session_for_user(to_user)
    if other and int(other.get("station_id") or 0) != station_id:
        raise ApiError(409, "40906", "%s 已在「%s」使用中，需先释放"
                       % (person.get("name") or "", other.get("station_name") or ""))
    sess = hub.store.open_workstation_session(station_id)
    if not sess:
        raise ApiError(409, "40904", "会话已经结束，请刷新")
    station = hub.store.get_station(station_id) or {}
    if not hub.store.close_workstation_session(
            int(sess["id"]), "admin_takeover",
            operator_id=int(principal["person_id"]),
            note=_text(body.get("note"), 200) or "管理员接管",
            handover_to=to_user, now=now):
        raise ApiError(409, "40904", "会话已经结束，请刷新")
    new_id = hub.store.create_workstation_session(
        station_id, station.get("name") or "", to_user,
        person.get("name") or "", "", "ACTIVE", now)
    hub.store.clear_pending_handovers(station_id, "AUTO_CLEARED")
    _ws_notify(hub, "EXEC", str(sess.get("user_id") or 0), "SESSION_CLOSED",
               "工位已被接管",
               "%s 被管理员接管给了 %s" % (station.get("name") or "",
                                       person.get("name") or ""),
               str(sess["id"]))
    _ws_notify(hub, "EXEC", str(to_user), "SESSION_CLOSED", "你被指派了工位",
               "%s 已接管给你，登录后绑定采集端即可" % (station.get("name") or ""),
               str(new_id))
    handler._json({"ok": True, "session_id": new_id,
                   "session": _ws_out(hub, hub.store.get_workstation_session(new_id),
                                      now, station)})


def _ws_admin_lock(handler, hub, station_id):
    principal = _ws_require_admin(handler)
    body = _json_body(handler)
    locked = bool(body.get("locked", True))
    note = _text(body.get("lock_note") or body.get("note"), 200)
    now = time.time()
    if locked:
        sess = hub.store.open_workstation_session(station_id)
        if sess:
            raise ApiError(409, "40904", "工位还有进行中的会话，请先释放再设维修")
    hub.store.set_station_status(station_id, "LOCKED" if locked else "NORMAL",
                                 note if locked else "")
    station = hub.store.get_station(station_id) or {}
    handler._json({"ok": True, "station": station})
    if locked:
        hub.broadcast({"type": "station_locked", "station_id": station_id,
                       "operator_id": int(principal["person_id"])})


def _ws_candidates(hub):
    """接管人选：已被占用的提前标灰，别等提交才报错（V1 §5.2 ⑤）。"""
    out = []
    for person in hub.store.list_persons(True):
        mine = hub.store.open_workstation_session_for_user(int(person["id"]))
        out.append({
            "id": int(person["id"]), "name": person.get("name") or "",
            "occupied": bool(mine and mine.get("state") in hub.store.WS_OPEN_STATES),
            "workstation_name": (mine or {}).get("station_name") or "",
            "state": (mine or {}).get("state") or ""})
    return out


def _ws_board(handler, hub):
    """看板数据：会话状态 + 待处理摘要 + 接管人选（已被占用的标灰）。"""
    now = time.time()
    open_map = hub.store.open_sessions_by_station()
    rows = []
    summary = {"pending_requests": 0, "stale": 0, "locked": 0,
               "occupied": 0, "offline": 0}
    for station in hub.store.list_stations():
        sid = int(station["id"])
        sess = open_map.get(sid)
        pending = hub.store.pending_handover_for_station(sid) if sess else {}
        locked = (station.get("status") or "NORMAL") == "LOCKED"
        ws_state = "LOCKED" if locked and not sess else (
            (sess.get("state") or "").lower() if sess else "idle")
        item = {"station_id": sid, "name": station.get("name") or "",
                "device": station.get("device") or "",
                "locked": locked, "lock_note": station.get("lock_note") or "",
                "state": ws_state,
                "state_text": WS_STATE_LABELS.get(ws_state.upper(), ws_state),
                "session": _ws_out(hub, sess, now, station) if sess else None,
                "request": ({"id": int(pending["id"]),
                             "to_user_id": int(pending.get("to_user_id") or 0),
                             "expires_at": float(pending.get("expires_at") or 0)}
                            if pending else None)}
        rows.append(item)
        if locked:
            summary["locked"] += 1
        if sess:
            summary["occupied"] += 1
            if sess.get("state") == "STALE":
                summary["stale"] += 1
            elif sess.get("state") == "OFFLINE":
                summary["offline"] += 1
        if pending:
            summary["pending_requests"] += 1
    candidates = _ws_candidates(hub)
    principal = handler._perfbox_principal or {}
    if principal.get("role") not in ("admin", "lead") and \
            not principal.get("legacy"):
        # 普通用户只读摘要（V1 §5.1 #16）：不给全员工位占用与候选名单。
        rows = [{"station_id": r["station_id"], "name": r["name"],
                 "state": r["state"], "state_text": r["state_text"],
                 "locked": r["locked"]} for r in rows]
        handler._json({"now": now, "stations": rows, "summary": summary,
                       "rules": {"offline_seconds": WS_OFFLINE_SECONDS,
                                 "stale_seconds": WS_STALE_SECONDS,
                                 "bind_ttl": WS_BIND_TTL,
                                 "handover_ttl": WS_HANDOVER_TTL}})
        return
    handler._json({"now": now, "stations": rows, "summary": summary,
                   "candidates": candidates,
                   "release_reasons": [{"value": k, "label": v}
                                       for k, v in WS_RELEASE_REASONS.items()],
                   "rules": {"offline_seconds": WS_OFFLINE_SECONDS,
                             "stale_seconds": WS_STALE_SECONDS,
                             "bind_ttl": WS_BIND_TTL,
                             "handover_ttl": WS_HANDOVER_TTL}})


def _ws_current(handler, hub):
    """执行端启动/恢复时问一句：我现在占着哪个工位？"""
    pid = _ws_person_id(handler._perfbox_principal or {})
    sess = hub.store.open_workstation_session_for_user(pid)
    now = time.time()
    handler._json({"server_time": now,
                   "session": _ws_out(hub, sess, now) if sess else None})


def _ws_session_detail(handler, hub, session_id):
    principal = handler._perfbox_principal or {}
    sess = hub.store.get_workstation_session(session_id)
    if not sess:
        raise ApiError(404, "40401", "会话不存在")
    pid = int(principal.get("person_id") or 0)
    if principal.get("role") not in ("admin", "lead") and \
            pid != int(sess.get("user_id") or 0):
        raise ApiError(403, "40301", "只能查看自己的会话")
    now = time.time()
    station = hub.store.get_station(int(sess.get("station_id") or 0)) or {}
    return handler._json({
        "now": now, "session": _ws_out(hub, sess, now, station),
        "events": hub.store.ws_events(session_id),
        "station": {"id": int(station.get("id") or 0),
                    "name": station.get("name") or "",
                    "device": station.get("device") or "",
                    "status": station.get("status") or "NORMAL"},
        "pending_request": hub.store.pending_handover_for_station(
            int(sess.get("station_id") or 0)) if sess.get("open_flag") else {},
    })


def _ws_notify_poll(handler, hub):
    principal = handler._perfbox_principal or {}
    pid = int(principal.get("person_id") or 0)
    if pid <= 0:
        return handler._json({"messages": [], "server_time": time.time()})
    rows = hub.store.unread_notifications("EXEC", str(pid))
    hub.store.mark_notifications_read([int(r["id"]) for r in rows])
    handler._json({"messages": [{"id": int(r["id"]), "type": r["type"],
                                 "title": r["title"], "body": r["body"],
                                 "related_id": r["related_id"],
                                 "created_at": r["created_at"]} for r in rows],
                   "server_time": time.time()})


def patrol_workstation_sessions(store, now=None, batch=200):
    """后台巡检（幂等）：离线 → 残留 → 无任务释放；申请超时；码过期。

    由 app.py 的守护线程每 10 秒调用一次；单次批量上限 200 条，避免长锁表。
    """
    now = time.time() if now is None else float(now)
    closed = []
    try:
        rows = store.open_workstation_sessions()[:batch]
    except Exception:  # noqa: BLE001
        rows = []
    for sess in rows:
        state = sess.get("state")
        last_beat = float(sess.get("exec_heartbeat_at") or 0)
        sid = int(sess["id"])
        if state in ("ACTIVE", "UNVERIFIED"):
            if last_beat and now - last_beat > WS_OFFLINE_SECONDS:
                store.update_workstation_session(sid, {
                    "state": "OFFLINE", "offline_since": now})
                store.add_ws_event(sid, int(sess.get("station_id") or 0),
                                   "心跳超时，转离线", 0, "", now)
            continue
        if state == "OFFLINE":
            since = float(sess.get("offline_since") or 0) or last_beat or now
            if now - since <= WS_STALE_SECONDS:
                continue
            if sess.get("task_running"):
                store.update_workstation_session(sid, {"state": "STALE"})
                store.add_ws_event(sid, int(sess.get("station_id") or 0),
                                   "宽限到期，转异常残留", 0, "", now)
                store.add_notify("ADMIN", "", "SESSION_STALE", "工位异常待处理",
                                 "%s 超时未结束且有任务在跑，需要人工处理" %
                                 (sess.get("station_name") or ""), str(sid), now)
            else:
                if store.close_workstation_session(sid, "heartbeat_timeout",
                                                   note="心跳超时自动释放", now=now):
                    closed.append(sid)
                    store.clear_pending_handovers(
                        int(sess.get("station_id") or 0), "AUTO_CLEARED")
    try:
        store.expire_handover_requests(now)
    except Exception:  # noqa: BLE001
        pass
    try:
        store.expire_bind_codes(now)
    except Exception:  # noqa: BLE001
        pass
    return closed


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
    fetch_all = _q(query, "all", "") in ("1", "true")
    if fetch_all:
        # 用例树要按整版勾选/计数，200 条的分页默认值不能静默截断。
        limit, offset = -1, 0
    elif page_size:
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


# ---- test reports ----------------------------------------------------------
def _report_multipart(handler):
    """Collect report fields plus one optional customer xlsx into memory."""
    ctype = handler.headers.get("Content-Type", "")
    if not ctype.lower().startswith("multipart/form-data"):
        raise ApiError(415, "expected_multipart", "请使用表单提交报告参数")
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        raise ApiError(411, "content_length_required")
    if length <= 0:
        raise ApiError(411, "content_length_required")
    if length > REPORT_CUSTOMER_MAX + 1024 * 1024:
        raise ApiError(413, "file_too_large", "客户清单最大 5 MB")
    state = {"fields": {}, "filename": "", "chunks": [], "size": 0,
             "file_seen": 0}

    def on_part_start(field, filename):
        if field == "customer_file":
            if state["file_seen"]:
                raise MultipartError("only one customer file is accepted")
            state["file_seen"] = 1
            state["filename"] = filename or ""
            state["chunks"] = []

            def sink(chunk):
                state["size"] += len(chunk)
                if state["size"] > REPORT_CUSTOMER_MAX:
                    raise UploadTooLarge("客户清单最大 5 MB")
                state["chunks"].append(chunk)
            return sink
        buf = state["fields"].setdefault(field, [])

        def sink(chunk):
            buf.append(chunk)
            if sum(len(part) for part in buf) > REPORT_FIELD_MAX:
                raise MultipartError("field too large")
        return sink

    try:
        parse_multipart(handler.rfile, ctype, length, on_part_start)
        handler._testapi_body_read = True
    except UploadTooLarge as exc:
        raise ApiError(413, "file_too_large", str(exc))
    except MultipartError as exc:
        raise ApiError(400, "upload_failed", str(exc))
    fields = {key: b"".join(parts).decode("utf-8", "replace").strip()
              for key, parts in state["fields"].items()}
    return fields, state["filename"], b"".join(state["chunks"])


def _report_params(fields):
    project_id = _int_field(fields.get("project_id"), "project_id", 1)
    version_id = _int_field(fields.get("version_id"), "version_id", 1)
    date_from = fields.get("date_from") or ""
    date_to = fields.get("date_to") or ""
    if not date_from or not date_to:
        raise ApiError(400, "date_required", "请选择开始和结束日期")
    mode = fields.get("defect_mode") or "system"
    if mode not in ("system", "customer"):
        raise ApiError(400, "defect_mode_invalid")
    raw_modules = fields.get("perf_modules") or "[]"
    try:
        modules = json.loads(raw_modules)
    except ValueError:
        raise ApiError(400, "perf_modules_invalid")
    if not isinstance(modules, list):
        raise ApiError(400, "perf_modules_invalid")
    modules = [str(item).strip() for item in modules if str(item).strip()]
    modules = list(dict.fromkeys(modules))
    if len(modules) > 2:
        raise ApiError(409, "perf_modules_limit", "最多选择 2 个玩法")
    return {
        "project_id": project_id, "version_id": version_id,
        "date_from": date_from, "date_to": date_to,
        "cutoff": fields.get("cutoff") or "",
        "defect_mode": mode, "perf_modules": modules,
        "long_session_id": (fields.get("long_session_id") or "")[:64],
    }


def _report_options(handler, hub, principal, query):
    report_store.require_admin(principal)
    project_id = _int_field(_q(query, "project_id", ""), "project_id", 1)
    version_id = _int_field(_q(query, "version_id", ""), "version_id", 1)
    project = hub.store.get_project(project_id)
    version = hub.store.get_version(version_id)
    if not project:
        raise ApiError(404, "project_not_found")
    if not version or int(version.get("project_id") or 0) != project_id:
        raise ApiError(404, "version_not_found")
    today = datetime.now()
    end_dt = parse_day_or_default(_q(query, "date_to", ""),
                                 today.replace(hour=0, minute=0, second=0,
                                               microsecond=0))
    start_dt = parse_day_or_default(_q(query, "date_from", ""),
                                    end_dt - timedelta(days=6))
    cutoff_dt = report_names.parse_cutoff(_q(query, "cutoff", ""), end_dt)
    start_ts = float(start_dt.timestamp())
    end_ts = float((end_dt + timedelta(days=1)).timestamp())
    effective_end = min(end_ts, float(cutoff_dt.timestamp()))
    _, total = hub.store.version_case_rows(version_id, enabled=1, limit=1)
    with hub.store.lock:
        modules = [r[0] for r in hub.store.db.execute(
            "SELECT DISTINCT c.module_l1 FROM runs r "
            "JOIN cases c ON c.id=r.case_id WHERE r.kind='case' "
            "AND r.version_id=? AND r.ended_at>=? AND r.ended_at<? "
            "AND COALESCE(c.module_l1,'')<>'' ORDER BY c.module_l1",
            (version_id, start_ts, effective_end)).fetchall()]
        sessions = [dict(r) for r in hub.store.db.execute(
            "SELECT s.id,s.device,s.pkg,s.started_at,s.ended_at,"
            "(SELECT COUNT(*) FROM samples x WHERE x.session_id=s.id "
            " AND x.ts<=?) AS samples FROM sessions s "
            "WHERE s.started_at<? AND COALESCE(s.ended_at,s.updated_at,0)>? "
            "AND (COALESCE(s.ended_at,0)-COALESCE(s.started_at,0))>=7200 "
            "AND EXISTS (SELECT 1 FROM runs r WHERE r.session_id=s.id "
            " AND r.version_id=?) "
            "AND EXISTS (SELECT 1 FROM samples x WHERE x.session_id=s.id) "
            "ORDER BY s.started_at DESC",
            (effective_end, effective_end, start_ts, version_id)).fetchall()]
    return handler._json({
        "project": {"id": project_id, "name": project.get("name") or ""},
        "version": {"id": version_id, "name": version.get("name") or "",
                    "pkg": version.get("pkg") or ""},
        "effective_cases": int(total),
        "perf_modules": modules,
        "long_sessions": sessions,
        "default_cutoff": cutoff_dt.strftime("%Y-%m-%d %H:%M"),
        "date_from": start_dt.strftime("%Y-%m-%d"),
        "date_to": end_dt.strftime("%Y-%m-%d"),
    })


def parse_day_or_default(text, default):
    raw = str(text or "").strip()
    if not raw:
        return default
    return report_names.parse_day(raw)


def _report_list(handler, hub, principal, query):
    limit = _int_field(_q(query, "limit", "100") or 100, "limit", 1, 200)
    offset = _int_field(_q(query, "offset", "0") or 0, "offset", 0)
    project_id = _int_field(_q(query, "project_id", "") or 0, "project_id", 0)
    version_id = _int_field(_q(query, "version_id", "") or 0, "version_id", 0)
    result = report_store.list_reports(hub.store, principal, project_id,
                                       version_id, limit, offset)
    return handler._json(result)


def _report_create(handler, hub, principal):
    report_store.require_admin(principal)
    fields, filename, blob = _report_multipart(handler)
    params = _report_params(fields)
    if params["defect_mode"] == "customer":
        if not blob:
            raise ApiError(400, "customer_file_required", "请上传客户清单")
        if not filename.lower().endswith(".xlsx"):
            raise ApiError(400, "customer_file_type", "客户清单只接受 .xlsx")
        rows = report_customer.parse_workbook(blob, hub.store,
                                              params["project_id"])
    else:
        rows = None
    data = report_data.collect(hub.store, params, rows)
    report_id = report_store.create_report(hub.store, {
        "project_id": params["project_id"],
        "version_id": params["version_id"],
        "project_name": data["project"].get("name") or "",
        "version_name": data["version"].get("name") or "",
        "period_start": data["date_from"],
        "period_end": data["date_to"],
        "cutoff_at": data["cutoff"],
        "defect_mode": params["defect_mode"],
        "perf_modules": params["perf_modules"],
        "long_session_id": params["long_session_id"],
        "created_by": int(principal.get("person_id") or 0),
        "created_by_name": principal.get("name") or "",
        "created_at": time.time(),
        "params": params,
    })
    target = None
    try:
        if params["defect_mode"] == "customer":
            source = report_store.save_customer_source(report_id, blob)
            report_store.update_report(hub.store, report_id, source)
        stamp = datetime.strptime(data["cutoff"], "%Y-%m-%d %H:%M")
        filename = report_names.report_filename(
            data["project"].get("name") or "project",
            data["version"].get("name") or "version", stamp, report_id)
        target = report_store.reports_dir() / filename
        part = target.with_name(target.name + ".part.xlsx")
        report_builder.build(data, part)
        os.replace(part, target)
        report_store.update_report(hub.store, report_id, {
            "filename": filename, "file_size": target.stat().st_size})
    except Exception:
        if target is not None:
            try:
                part = target.with_name(target.name + ".part.xlsx")
                if part.exists():
                    part.unlink()
                if target.exists():
                    target.unlink()
            except OSError:
                pass
        with hub.store.lock:
            hub.store.db.execute("DELETE FROM test_reports WHERE id=?",
                                 (report_id,))
            hub.store.db.commit()
        raise
    report = report_store.get_report(hub.store, report_id)
    return handler._json({"report": report}, 201)


def _send_report_file(handler, path, filename):
    if not path.exists():
        raise ApiError(404, "report_file_missing", "报告文件不存在")
    blob = path.read_bytes()
    ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "-", filename).strip("-") \
        or "report.xlsx"
    handler._send(blob, xlsxout.XLSX_TYPE, 200, {
        "Content-Disposition": 'attachment; filename="%s"; filename*=UTF-8\'\'%s'
        % (ascii_name, quote(filename)),
        "X-Content-Type-Options": "nosniff",
    })


def _report_download(handler, hub, principal, report_id):
    report = report_store.require_view(hub.store, principal, report_id)
    path = report_store.reports_dir() / Path(report["filename"]).name
    _send_report_file(handler, path, report["filename"])


def _report_source(handler, hub, principal, report_id):
    report_store.require_admin(principal)
    report = report_store.get_report(hub.store, report_id)
    if not report or report.get("defect_mode") != "customer" \
            or not report.get("source_filename"):
        raise ApiError(404, "source_not_found", "该报告没有客户源文件")
    path = report_store.reports_dir() / Path(report["source_filename"]).name
    _send_report_file(handler, path, report["source_filename"])


def _report_delete(handler, hub, principal, report_id):
    return handler._json(report_store.delete_report(hub.store, principal,
                                                   report_id))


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
# 口径：只有 fail 保留日志。pass/skip/blocked 结单瞬间丢弃（服务端删段 + 通知
# 采集端删本地）；采集端平时照常采集，保证 fail 时能回溯到当时的现场。
# 取消/删除/过期同样不再接收迟到段。
LOG_DISCARD_STATUSES = ("pass", "skip", "blocked", "duplicate")


def log_enabled(hub, device):
    """--run-logcat-devices 口径的唯一实现（'*' = 全部设备）。

    建会话时用它写 sessions.err_capture，报错看板才知道工位有没有采过。
    """
    allowed = getattr(hub, "log_devices", ())
    return bool(device) and ("*" in allowed or device in allowed)


def log_start_message(run, hub=None):
    return {
        "type": "log_start",
        "run_id": run["id"],
        "device": run.get("device") or "",
        "pkg": run.get("pkg") or "",
        "segment_seconds": LOG_SEGMENT_SECONDS,
        "max_segment_bytes": LOG_MAX_UPLOAD,
        "full": bool(getattr(hub, "log_full", False)),
        "max_total_bytes": int(getattr(hub, "log_max_total_bytes", 0) or 0),
        "server_time": time.time(),
    }


def log_stop_message(run, discard=False):
    return {"type": "log_stop", "run_id": run["id"],
            "device": run.get("device") or "",
            "discard": bool(discard), "status": run.get("status") or "",
            "server_time": time.time()}


def maybe_start_log(hub, run):
    """Decide and, when allowed, send log_start. Never raises: a log problem
    must not block or fail the run itself."""
    if not log_enabled(hub, run.get("device") or ""):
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
        sent = hub.send_agent(run.get("device") or "",
                              log_start_message(run, hub))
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
               recorder_uid="", recorder_name="", rec_reason="", kind="case"):
    """Create the run row, open its perf session and start the recorder.

    Shared by the first execution (POST /runs) and a rerun so both paths
    answer the exact same payload; rerun only adds rerun_of / attempt.
    `kind='regression'` marks a defect regression run: it is excluded from
    case statistics and from the "latest execution" of a case.
    """
    case_id = int((case or {}).get("id") or 0)
    rid = new_run_id()
    hub.store.create_run(rid, case_id, person["id"], station["id"], station["device"],
                         assignment_id=assignment_id, pkg=pkg, version_id=version_id,
                         executor_version=exec_ver, executor_code=exec_code,
                         recorder_version=rec_ver, recorder_code=rec_code,
                         rerun_of=rerun_of, recorder_uid=recorder_uid,
                         recorder_name=recorder_name, kind=kind)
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
    # 紧急模式（磁盘 ≥95% 或剩余 <10GB）只停新录像，日志与打点照常。
    recorder_online = False
    if recorder_uid:
        try:
            retention.guard_new_recording(hub.store)
            recorder_online = recorder_command(hub, run, "start")
        except retention.EmergencyPause:
            hub.store.set_run_rec(rid, "blocked", "emergency_paused")
            rec_reason = "emergency_paused"
    # Stage 5: optional log capture. Empty --run-logcat-devices means this is a
    # no-op and exactly zero log_* frames are sent.
    log_state = maybe_start_log(hub, hub.store.get_run(rid) or run)
    stat = hub.store.run_stats([case_id]).get(rid) or {} if case_id else {}
    return {
        "run_id": rid,
        "kind": "regression" if kind == "regression" else "case",
        "case": _case_out(case) if case else None,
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


def _ensure_run_session(hub, person, station, device="", app_identified=False):
    """开跑前对齐工位会话（V1）：一个人只能在自己占的工位上开跑。

    旧 App 换工位只是改本地配置，开跑照样能发到新工位；这里补上服务端闸门，
    避免数据记到别人（或空档）工位名下。已经占到别的工位的一律 40906。

    只有带工位身份头的执行端请求才顺手补一条会话；管理脚本
    / 自测这类不带身份头的调用保持原样，不凭空制造占用，否则同一工位连续换人
    跑会被自己刚建的会话挡住。
    """
    sid = int(station["id"])
    if (station.get("status") or "NORMAL") == "LOCKED":
        raise ApiError(423, "42301", "该工位正在维修，暂不可用，请联系管理员")
    pid = int(person["id"])
    sess = hub.store.open_workstation_session_for_user(pid)
    if sess:
        if int(sess.get("station_id") or 0) != sid:
            raise ApiError(409, "40906",
                           "该账号已在工位 %s 使用中，请先结束那边的使用"
                           % (sess.get("station_name") or sess.get("station_id")))
        return sess
    sess = hub.store.open_workstation_session(sid)
    if sess:
        if int(sess.get("user_id") or 0) == pid:
            return sess
        # 工位被别人占着、这个人自己又没有会话：老流程（同一工位连续换人跑）
        # 仍然放行，只是不新建第二条会话；有会话的换工位已在上面拦掉。
        return {}
    if not app_identified:
        return {}
    try:
        new_id = hub.store.create_workstation_session(
            sid, station.get("name") or "", pid, person.get("name") or "",
            device, "ACTIVE")
    except sqlite3.IntegrityError:
        other = hub.store.open_workstation_session_for_user(pid)
        if other and int(other.get("station_id") or 0) != sid:
            raise ApiError(409, "40906",
                           "该账号已在工位 %s 使用中，请先结束那边的使用"
                           % (other.get("station_name") or other.get("station_id")))
        return {}
    return hub.store.get_workstation_session(new_id)


def _create_run(handler, hub):
    body = _json_body(handler)
    case_id = _int_field(body.get("case_id"), "case_id", 1)
    person_id = _int_field(body.get("person_id"), "person_id", 1)
    station_id = _int_field(body.get("station_id"), "station_id", 1)
    principal = getattr(handler, "_perfbox_principal", None)
    if principal and principal["role"] == "tester" and not principal.get("legacy") \
            and int(principal["person_id"] or 0) != person_id:
        raise ApiError(403, "forbidden", "只能以自己的身份开始执行")
    assignment_id = body.get("assignment_id")
    assignment = {}
    kind = "case"
    if assignment_id not in (None, ""):
        assignment_id = _int_field(assignment_id, "assignment_id", 1)
        assignment = hub.store.get_assignment(assignment_id)
        if not assignment:
            raise ApiError(404, "assignment_not_found")
        if assignment.get("kind") == "regression":
            # 回归执行：用例以任务上的来源用例为准（手工缺陷可能为 0）。
            kind = "regression"
            case_id = int(assignment.get("case_id") or 0)
            if int(assignment.get("person_id") or 0) != person_id:
                raise ApiError(400, "assignment_mismatch")
            if assignment["state"] == 2:
                raise ApiError(400, "assignment_cancelled")
        else:
            if assignment["case_id"] != case_id or assignment["person_id"] != person_id:
                raise ApiError(400, "assignment_mismatch")
            if assignment["state"] == 2:
                raise ApiError(400, "assignment_cancelled")
    else:
        assignment_id = None
    case = hub.store.get_case(case_id) if case_id else {}
    if case_id and not case:
        raise ApiError(404, "case_not_found")
    if case and not case.get("enabled") and kind != "regression":
        raise ApiError(400, "case_disabled", "case is soft-deleted")
    person = hub.store.get_person(person_id)
    if not person:
        raise ApiError(404, "person_not_found")
    if not person.get("active"):
        raise ApiError(400, "person_inactive")
    station = hub.store.get_station(station_id)
    if not station:
        raise ApiError(404, "station_not_found")
    _ensure_run_session(hub, person, station,
                        str(handler.headers.get(APP_DEVICE_HEADER) or "").strip()[:120],
                        app_identified=bool(
                            handler.headers.get(APP_STATION_HEADER)))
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
        if ver["kind"] != "baseline" and case_id and int(case_id) not in set(
                hub.store.case_ids_filtered(version_id)):
            raise ApiError(400, "case_not_in_version")
    rec_uid, rec_name, _rec_online, rec_reason = _resolve_recorder(
        hub, body, person, station)
    handler._json(_start_run(hub, case, person, station, assignment_id, version_id, pkg,
                             exec_ver, exec_code, rec_ver, rec_code,
                             recorder_uid=rec_uid, recorder_name=rec_name,
                             rec_reason=rec_reason, kind=kind), 201)


def _rerun_assignment(handler, hub, aid):
    """复测：对已跑完的分配再开一次 run，旧 run 原样保留。

    回归任务复用这条路径新建「回归执行记录」：不要求有历史 run，
    run.kind 记 regression，避免污染用例的最新执行。
    """
    assignment = hub.store.get_assignment(aid)
    if not assignment:
        raise ApiError(404, "assignment_not_found")
    if assignment["state"] == 2:
        raise ApiError(400, "assignment_cancelled")
    is_regression = assignment.get("kind") == "regression"
    case = hub.store.get_case(assignment["case_id"]) if assignment["case_id"] else {}
    if not is_regression and not case:
        raise ApiError(404, "case_not_found")
    if case and not case.get("enabled") and not is_regression:
        raise ApiError(400, "case_disabled", "case is soft-deleted")
    person = hub.store.get_person(assignment["person_id"])
    if not person:
        raise ApiError(404, "person_not_found")
    if not person.get("active"):
        raise ApiError(400, "person_inactive")
    if hub.store.running_run_for_assignment(aid):
        raise ApiError(409, "run_running", "assignment already has a running run")
    last = hub.store.last_assignment_run(aid)
    if not last and not is_regression:
        raise ApiError(400, "rerun_not_ready", "assignment has no finished run yet")
    last = last or {}
    body = _json_body(handler) if _has_unread_body(handler, "POST") else {}
    station_id = int(body.get("station_id") or last.get("station_id")
                     or assignment.get("station_id") or 0)
    if not station_id:
        # 回归任务本身不再带工位；实际工位由执行端开工时选/确认后必填。
        raise ApiError(400, "station_id_required", "请指定执行工位")
    station = hub.store.get_station(station_id)
    if not station:
        raise ApiError(404, "station_not_found")
    _ensure_run_session(hub, person, station,
                        str(handler.headers.get(APP_DEVICE_HEADER) or "").strip()[:120],
                        app_identified=bool(
                            handler.headers.get(APP_STATION_HEADER)))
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
        if ver["kind"] != "baseline" and case and int(case["id"]) not in set(
                hub.store.case_ids_filtered(version_id)):
            raise ApiError(400, "case_not_in_version")
    exec_ver = _text(body.get("executor_version"), 32)
    exec_code = _int_field(body.get("executor_code") or 0, "executor_code", 0)
    rec_ver = _text(body.get("recorder_version"), 32)
    rec_code = _int_field(body.get("recorder_code") or 0, "recorder_code", 0)
    rec_uid, rec_name, _rec_online, rec_reason = _resolve_recorder(
        hub, body, person, station)
    out = _start_run(hub, case or None, person, station, aid, version_id, pkg,
                     exec_ver, exec_code, rec_ver, rec_code,
                     rerun_of=last.get("id") or "",
                     recorder_uid=rec_uid, recorder_name=rec_name,
                     rec_reason=rec_reason,
                     kind="regression" if is_regression else "case")
    if case:
        out["history_url"] = "/api/test/results/history?case_id=%d" % case["id"]
    handler._json(out, 201)


def _run_result(handler, hub, run_id):
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    body = _json_body(handler)
    status = str(body.get("status") or "")
    if status not in RESULT_STATUSES:
        raise ApiError(400, "status_invalid",
                       "status must be pass/fail/skip/blocked/duplicate")
    note = str(body.get("note") or "")[:2000]
    block_type = _text(body.get("block_type"), 40)
    skip_reason = str(body.get("skip_reason") or "")[:1000]
    client_version = _text(body.get("client_version"), 32)
    bugs = body.get("bugs")
    if bugs is None:
        bugs = []
    if not isinstance(bugs, list):
        raise ApiError(400, "bugs_invalid", "bugs must be a JSON array")
    # 已结单的 run 先按幂等/冲突应答，再校验本次提交内容：否则一条迟到的
    # fail（缺缺陷）会被 400 bug_required 掩盖真实的 409 run_finished。
    if run["status"] != "running":
        if run["status"] == status:
            handler._json({"ok": True, "duplicate": True, "run_id": run_id,
                           "expect_video": run["video_state"] == "pending",
                           "dup_bug_id": int(run.get("dup_bug_id") or 0),
                           "dup_bug_no": run.get("dup_bug_no") or "",
                           "bugs": [{"id": b["id"], "bug_no": b["bug_no"]}
                                    for b in hub.store.bugs_for_run(run_id)]})
            return
        raise ApiError(409, "run_finished",
                       "run already finished as %s" % run["status"])
    # Fail hard-block (design §3.3): a fail must carry at least one defect.
    if status == "fail":
        if not bugs:
            raise ApiError(400, "bug_required",
                           "提交「失败」必须至少填写一条缺陷")
        if len(bugs) > 20:
            raise ApiError(400, "too_many_bugs", "一次最多提交 20 条缺陷")
        cleaned = []
        for idx, item in enumerate(bugs, 1):
            if not isinstance(item, dict):
                raise ApiError(400, "bug_invalid", "第 %d 条缺陷格式不正确" % idx)
            title = _text(item.get("title"), 200)
            if not title:
                raise ApiError(400, "bug_title_required",
                               "第 %d 条缺陷缺少标题" % idx)
            severity = _text(item.get("severity"), 16) or "major"
            if severity not in BUG_SEVERITIES:
                severity = "major"
            cleaned.append({
                "title": title,
                "description": str(item.get("description") or "")[:8000],
                "severity": severity,
                "client_uid": _text(item.get("client_uid"), 100),
                "probability": _bug_probability(item.get("probability")),
                "probability_detail": _text(item.get("probability_detail"), 200),
                "environment": _text(item.get("environment"), 500),
            })
        # 「测试环境」留空时用该次执行已有信息补一份，App 不传也能直接看。
        for item in cleaned:
            if not item["environment"]:
                item["environment"] = _run_environment(hub, run)
        bugs = cleaned
    elif bugs:
        raise ApiError(400, "bugs_not_allowed",
                       "只有「失败」可以携带缺陷")
    if status == "blocked":
        if block_type not in BLOCK_TYPES:
            raise ApiError(400, "block_type_required",
                           "请选择阻塞类型")
        if not note.strip():
            raise ApiError(400, "block_note_required",
                           "阻塞必须填写说明")
    # 重复 bug：只能关联当前项目里已存在的缺陷。不新建、不回写原缺陷，
    # 只在 runs 上记录关联编号；找不到 / 跨项目直接拒绝，不存中间态。
    dup_bug_id = _int_field(body.get("dup_bug_id") or 0, "dup_bug_id", 0)
    dup_bug_no = ""
    if status == "duplicate":
        if dup_bug_id <= 0:
            raise ApiError(400, "dup_bug_required",
                           "提交「重复」必须关联一条已存在的缺陷")
        bug = hub.store.get_bug(dup_bug_id)
        if not bug or int(bug.get("deleted_at") or 0):
            raise ApiError(400, "dup_bug_not_found",
                           "关联的缺陷不存在或已删除")
        case = hub.store.get_case(int(run["case_id"])) or {}
        run_project = int(case.get("project_id") or 0)
        if int(bug.get("project_id") or 0) != run_project:
            raise ApiError(400, "dup_bug_project_mismatch",
                           "只能关联当前项目的缺陷，不能跨项目")
        dup_bug_no = bug.get("bug_no") or ""
    elif dup_bug_id:
        raise ApiError(400, "dup_bug_not_allowed",
                       "只有「重复」可以关联已有缺陷")
    # 只有 fail 保留录像与日志；pass/skip/blocked/duplicate 结单即丢。
    keep_media = status == "fail"
    video_state = "pending" if keep_media else "none"
    outcome = hub.store.finish_run_with_bugs(
        run_id, status, note, video_state, bugs=bugs, block_type=block_type,
        skip_reason=skip_reason, client_version=client_version,
        dup_bug_id=dup_bug_id, dup_bug_no=dup_bug_no,
        actor_person_id=int(run.get("person_id") or 0))
    if not outcome.get("ok"):  # raced with another submit
        run = hub.store.get_run(run_id)
        if run["status"] == status:
            handler._json({"ok": True, "duplicate": True, "run_id": run_id,
                           "expect_video": run["video_state"] == "pending",
                           "dup_bug_id": int(run.get("dup_bug_id") or 0),
                           "dup_bug_no": run.get("dup_bug_no") or "",
                           "bugs": [{"id": b["id"], "bug_no": b["bug_no"]}
                                    for b in hub.store.bugs_for_run(run_id)]})
            return
        raise ApiError(409, "run_finished")
    # Close the perf session opened at run start (stage 3) and tell the
    # recorder to stop. Duplicate submits return above, so stop is sent once.
    st = hub.device_state(run.get("device") or "")
    if st and st.running and run.get("session_id") and st.session_id == run["session_id"]:
        hub.stop_session(st)
    finished = hub.store.get_run(run_id)
    rec_state = str(finished.get("rec_state") or "")
    if rec_state in ("stopped", "cancelled", "failed"):
        # Fail 点击时已经停过录像（或录制端已报停），不要再发一次 stop：
        # 重复 stop 会把 rec_state 打回 stop_pending，且可能重复入队上传。
        recorder_online = hub.recorder_online_uid(
            str(finished.get("recorder_uid") or ""))
    else:
        recorder_online = recorder_command(hub, finished, "stop")
    if not keep_media:
        # 非 fail 不保留录像：已上传的段整组删掉，迟到上传由 _upload 拒收，
        # 录制端收到 409 后会自行删除本地文件。
        _purge_run_artifacts(run_id)
        hub.store.discard_video_group(run_id)
    discard = (status in LOG_DISCARD_STATUSES
               and (finished.get("log_state") or "none") != "none")
    stop_run_log(hub, finished, discard=discard)
    if discard:
        # 非 fail 不留日志：结单即整组删除，并把状态钉在 discarded；
        # 之后迟到的段由 _log_upload / upsert_log_segment 拒收。
        _purge_log_group(hub, run_id, "discarded")
    handler._json({"ok": True, "duplicate": False, "run_id": run_id,
                   "status": status, "expect_video": video_state == "pending",
                   "dup_bug_id": dup_bug_id, "dup_bug_no": dup_bug_no,
                   "recorder_online": recorder_online,
                   "rec_state": hub.store.get_run(run_id)["rec_state"],
                   "bugs": [{"id": b["id"], "bug_no": b["bug_no"],
                             "severity": b.get("severity"), "state": b.get("state")}
                            for b in outcome.get("bugs") or []],
                   "duplicates": outcome.get("duplicates", 0),
                   # skip 是暂缓：分配回到待执行，客户端刷新任务列表即可。
                   "assignment_state": (0 if status == "skip" else 1),
                   "skip_deferred": status == "skip"})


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
    keep = body.get("keep", None)
    if keep is not None and not isinstance(keep, bool):
        raise ApiError(400, "keep_invalid", "keep must be true or false")
    if action == "cancel":
        info = _cancel_run(hub, run)
        handler._json({"ok": True, "run_id": run_id, "action": action,
                       "duplicate": info["duplicate"],
                       "recorder_online": info["recorder_online"],
                       "rec_state": hub.store.get_run(run_id)["rec_state"]})
        return
    if run["status"] == "cancelled":
        raise ApiError(409, "run_cancelled", "run was cancelled")
    if action == "start":
        try:
            retention.guard_new_recording(hub.store)
        except retention.EmergencyPause:
            raise ApiError(409, "emergency_recording_paused",
                           "磁盘空间不足（≥95% 或剩余 <10GB），已暂停新录像；"
                           "日志和性能打点继续采集")
    online = recorder_command(hub, run, action,
                              keep=keep if action == "stop" else None)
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


def _recording_owner(hub, row):
    """录制归属（V1 §3.4）：只用 station_id + video_started_at 单点匹配。

    结束时间不可靠，所以不用时间窗。命中为「哪次会话」，找不到就归未知，
    不往回猜。跨会话靠区间内会话数判断，不依赖精确停止时间。
    """
    started = float(row.get("video_started_at") or 0)
    if not started:
        return None
    station_id = int(row.get("station_id") or 0)
    sess = hub.store.ws_session_at(station_id, started) if station_id else {}
    end = (float(row.get("video_stopped_at") or 0)
           or float(row.get("rec_updated_at") or 0) or started)
    cross = bool(station_id and
                 hub.store.ws_sessions_overlapping(station_id, started, end) > 1)
    if sess:
        return {"session_id": int(sess["id"]),
                "code": "S-%d" % int(sess["id"]),
                "user_id": int(sess.get("user_id") or 0),
                "user_name": sess.get("user_name") or "",
                "unknown": False, "cross_session": cross,
                "approx_seconds": int(max(0, end - started))}
    return {"session_id": 0, "code": "", "user_id": 0,
            "user_name": "未知使用者（无人使用时段）", "unknown": True,
            "cross_session": False,
            "approx_seconds": int(max(0, end - started))}


def _result_row(hub, row, stats=None):
    stat = (stats or {}).get(row["id"]) or {}
    duration = None
    if row.get("ended_at") and row.get("started_at"):
        duration = round(float(row["ended_at"]) - float(row["started_at"]), 1)
    out = {
        "run_id": row["id"],
        "kind": row.get("kind") or "case",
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
        "block_type": row.get("block_type") or "",
        "skip_reason": row.get("skip_reason") or "",
        "dup_bug_id": int(row.get("dup_bug_id") or 0),
        "dup_bug_no": row.get("dup_bug_no") or "",
        "client_version": row.get("client_version") or "",
        "bug_count": int(row.get("bug_count") or 0),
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
        "evidence_pin": int(row.get("evidence_pin") or 0),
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
    recording = _recording_owner(hub, row)
    if recording is not None:
        out["recording"] = recording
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
    # kind 默认只看用例执行；回归 run 只在 kind=regression/all 时出现，
    # 避免回归覆盖同一用例的「最新一次」。
    kind = _q(query, "kind", "")
    if kind and kind not in ("case", "regression", "all"):
        raise ApiError(400, "kind_invalid")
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
        latest=latest, q=q, kind=kind or None)
    stats = hub.store.run_stats([r["case_id"] for r in rows])
    counts = hub.store.bug_counts_by_run([r["id"] for r in rows])
    for row in rows:
        row["bug_count"] = counts.get(row["id"], 0)
    handler._json({"results": _attach_match([_result_row(hub, r, stats) for r in rows], q),
                   "total": total, "page": page, "page_size": size,
                   "latest": latest, "kind": kind or "case", "q": q})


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
    counts = hub.store.bug_counts_by_run([r["id"] for r in rows])
    for row in rows:
        row["bug_count"] = counts.get(row["id"], 0)
    handler._json({"case": {"id": case_id, "case_no": case.get("case_no") or "",
                            "title": case.get("title") or ""},
                   "results": _attach_match([_result_row(hub, r, stats) for r in rows], q),
                   "total": total, "page": page, "page_size": size,
                   "include_voided": include_voided, "q": q})


def _run_duplicate_bugs(handler, hub, run_id, query):
    """重复 bug 的候选缺陷：先本用例历史，再同模块近期；有 q 时全项目模糊搜。

    只返回当前项目、未删除的缺陷；不会创建或修改任何缺陷。
    """
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    if run.get("status") != "running":
        raise ApiError(409, "run_finished", "本次执行已结单，不能再关联缺陷")
    case = hub.store.get_case(int(run["case_id"])) or {}
    project_id = int(case.get("project_id") or 0)
    if not project_id:
        raise ApiError(400, "project_required", "当前用例没有关联项目，无法选择缺陷")
    q = _q(query, "q", "").strip()[:100]
    if q:
        rows, _ = hub.store.list_bugs(project_id=project_id, q=q,
                                      limit=DUP_SEARCH_LIMIT)
        handler._json({"mode": "search", "q": q,
                       "bugs": [_dup_bug_row(r) for r in rows]})
        return
    case_rows, _ = hub.store.list_bugs(
        project_id=project_id, case_id=int(run["case_id"]),
        limit=DUP_CANDIDATE_LIMIT)
    module = " / ".join(
        [x for x in (case.get("module_l1"), case.get("module_l2"),
                     case.get("module_l3")) if x])
    module_rows = []
    if module:
        rows, _ = hub.store.list_bugs(
            project_id=project_id, module=module,
            limit=DUP_CANDIDATE_LIMIT * 2)
        seen = {int(r["id"]) for r in case_rows}
        module_rows = [r for r in rows if int(r["id"]) not in seen][:DUP_CANDIDATE_LIMIT]
    handler._json({
        "mode": "suggest", "project_id": project_id,
        "case_bugs": [_dup_bug_row(r) for r in case_rows],
        "module_bugs": [_dup_bug_row(r) for r in module_rows],
    })


def _dup_bug_row(row):
    return {
        "id": int(row["id"]),
        "bug_no": row.get("bug_no") or "",
        "title": row.get("title") or "",
        "severity": row.get("severity") or "",
        "state": row.get("state") or "",
        "module": row.get("module_snapshot") or "",
    }


_RESULT_STATUS_LABELS = {"pass": "通过", "fail": "失败", "skip": "跳过",
                         "blocked": "阻塞", "duplicate": "重复",
                         "error": "异常", "running": "执行中",
                         "cancelled": "已作废"}
RESULTS_EXPORT_MAX = 10000


def _results_export(handler, hub, query):
    """导出当前筛选下的执行结果（不分页），返回 .xlsx 附件。"""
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
    latest = _q(query, "latest", "1") not in ("0", "false", "no")
    kind = _q(query, "kind", "")
    if kind and kind not in ("case", "regression", "all"):
        raise ApiError(400, "kind_invalid")
    day_start = day_end = None
    date_text = _q(query, "date", "")
    if date_text:
        day_start, day_end = _day_range(date_text)
    rows, total = hub.store.list_results(
        case_id=_int_field(case_id, "case_id", 1) if case_id else None,
        person_id=_int_field(person_id, "person_id", 1) if person_id else None,
        status=status or None,
        ended_start=None if (not day_start or status == "running") else day_start,
        ended_end=None if (not day_start or status == "running") else day_end,
        limit=RESULTS_EXPORT_MAX, offset=0,
        version_id=_int_field(version_id, "version_id", 0) if version_id else 0,
        project_id=_int_field(project_id, "project_id", 0) if project_id else 0,
        station_id=_int_field(station_id, "station_id", 1) if station_id else 0,
        log_state=log_state or "", video_state=video_state or "",
        latest=latest, q=q, kind=kind or None)
    if total > RESULTS_EXPORT_MAX:
        raise ApiError(400, "too_many_results",
                       "筛选结果超过 %d 条，请缩小范围后再导出" % RESULTS_EXPORT_MAX)
    counts = hub.store.bug_counts_by_run([r["id"] for r in rows])
    headers = ["开始时间", "结束时间", "用例编号", "用例标题", "模块",
               "执行人", "工位", "结果", "关联缺陷编号", "缺陷数", "备注",
               "版本", "耗时(秒)", "执行端版本", "录制端版本"]
    data = []
    for row in rows:
        duration = ""
        if row.get("ended_at") and row.get("started_at"):
            duration = round(float(row["ended_at"]) - float(row["started_at"]), 1)
        module = " / ".join(
            [x for x in (row.get("module_l1"), row.get("module_l2"),
                         row.get("module_l3")) if x])
        data.append([
            _fmt_bug_time(row.get("started_at")),
            _fmt_bug_time(row.get("ended_at")),
            row.get("case_no") or "",
            row.get("case_title") or "",
            module,
            row.get("person_name") or "",
            row.get("station_name") or "",
            _RESULT_STATUS_LABELS.get(row["status"], row["status"]),
            row.get("dup_bug_no") or "",
            counts.get(row["id"], 0),
            row.get("note") or "",
            row.get("version_name") or "",
            duration,
            row.get("executor_version") or "",
            row.get("recorder_version") or "",
        ])
    blob = xlsxout.build_xlsx(
        headers, data, sheet_name="执行结果",
        widths=[18, 18, 16, 44, 24, 10, 16, 10, 16, 8, 40, 14, 10, 14, 14])
    filename = "PerfBox_执行结果_%s.xlsx" % datetime.now().strftime("%Y%m%d_%H%M")
    ascii_name = "perfbox-results-%s.xlsx" % datetime.now().strftime("%Y%m%d-%H%M")
    handler._send(blob, xlsxout.XLSX_TYPE, 200, {
        "Content-Disposition":
            'attachment; filename="%s"; filename*=UTF-8\'\'%s'
            % (ascii_name, quote(filename)),
        "X-Content-Type-Options": "nosniff",
    })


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
        "dup_bug_id": int(row.get("dup_bug_id") or 0),
        "dup_bug_no": row.get("dup_bug_no") or "",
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
    recording = _recording_owner(hub, row)
    if recording is not None:
        out["recording"] = recording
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
    # 旧版执行端不认识 kind='regression'，会把回归卡当普通用例渲染，
    # 因此按上报的 client_version 过滤：低于首个支持回归的版本不下发。
    client_version = _q(query, "client_version", "")
    allow_regression = _client_supports_regression(client_version)
    # 执行端只拿本工位的待办；用例按 case_id 去重（新分配优先），
    # 回归按 assignment 去重（同一用例可能有多条不同缺陷的回归）。
    # 回归任务允许没工位（station_id=0）：那种任务下发给本人，不受工位过滤。
    todo, seen_cases, seen_reg = [], set(), set()
    for a in hub.store.list_assignments(
            person_id, 0, station_id=station_id if station_id else None,
            station_lenient=True):
        if a.get("kind") == "regression":
            if not allow_regression or int(a.get("bug_id") or 0) in seen_reg:
                continue
            seen_reg.add(int(a.get("bug_id") or 0))
            bug = hub.store.get_bug(int(a.get("bug_id") or 0))
            if not bug:
                continue
            a["bug_id"] = int(bug["id"])
            ver = hub.store.get_version(int(bug.get("version_id") or 0))
            bug["version_name"] = (ver or {}).get("name") or ""
            a["bug"] = bug
            a["case"] = _run_case(hub, a["case_id"])
            a["regression"] = _regression_summary(hub, int(bug["id"]))
            todo.append(a)
            continue
        if a["case_id"] in seen_cases:
            continue
        seen_cases.add(a["case_id"])
        a["case"] = _run_case(hub, a["case_id"])
        todo.append(a)
    running, _ = hub.store.list_results(person_id=person_id, status="running",
                                        limit=20, kind="all")
    running_out = []
    for r in running:
        run = hub.store.get_run(r["id"])
        running_out.append({"run_id": r["id"], "case": _run_case(hub, r["case_id"]),
                            "kind": run.get("kind") or "case",
                            "station": r.get("station_name") or "",
                            "station_id": r["station_id"],
                            "started_at": r.get("started_at"),
                            "pkg": run.get("pkg") or "",
                            "session": run.get("session_id") or ""})
    start, end = _day_range(time.strftime("%Y-%m-%d"))
    handler._json({
        "person": _person_brief(hub.store.get_person(person_id)),
        "todo": todo,
        "running": running_out,
        "done_today": hub.store.count_finished_runs(person_id, start, end),
        "regression_done_today": hub.store.count_regression_runs(person_id, start, end),
        "client_version": client_version,
        "regression_enabled": allow_regression,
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
        "persons": [_person_brief(p) for p in hub.store.list_persons(True)],
        "stations": stations,
        "devices": _device_rows(hub),
        "online_devices": _online_devices(hub),
        "projects": hub.store.list_projects(),
        "versions": hub.store.version_overview(state="active"),
        "server_time": time.time(),
        "upload": {"max_bytes": MAX_UPLOAD, "field": "file"},
        "data_window": _keep_window(hub.store),
    })


# ---- upload ---------------------------------------------------------------
def _upload(handler, hub, query):
    run_id = _q(query, "run", "")
    if not run_id or not RUN_RE.match(run_id):
        raise ApiError(400, "run_required", "run id is invalid")
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    # 只有 fail 保留录像；其余状态的分段在结单时已删，迟到上传直接拒收。
    if run["status"] not in ("running", "fail"):
        raise ApiError(409, "video_discarded", "只有失败执行保留录像")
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
    # seg 0 是 fail 结单时补采的全量快照（<run>-00.log.gz），与普通分段一起保留。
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


def _captured_at(store, run_id, fallback):
    """保留期按采集时间（run.started_at）算，文件时间只在查不到 run 时兜底。"""
    try:
        row = store.get_run(run_id) or {}
        ts = float(row.get("started_at") or 0)
    except Exception:  # noqa: BLE001 - 保留期计算不能因单行异常中断
        ts = 0.0
    return ts or fallback


def purge_logs(store, days=0, limit_gb=0, logs_dir=None, now=None, budget=None):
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
    newest = {k: _captured_at(store, k, max(st.st_mtime for _, st in v))
              for k, v in groups.items()}
    pinned = store.pinned_run_ids()
    total = sum(st.st_size for v in groups.values() for _, st in v)
    order = sorted(groups, key=lambda k: newest[k])
    for run_id in order:
        if budget is not None and budget.exhausted():
            break
        if run_id in pinned:
            continue
        if days and now - newest[run_id] > float(days) * 86400:
            size = sum(st.st_size for _, st in groups[run_id])
            result["freed_bytes"] += size
            for p, _ in groups[run_id]:
                try:
                    p.unlink()
                    result["removed"].append(p.name)
                except OSError:
                    pass
            store.expire_log_group(run_id)
            if budget is not None:
                budget.spend(size)
            result["groups_removed"] += 1
            groups[run_id] = []
    total -= result["freed_bytes"]
    limit = int(float(limit_gb) * 1024 ** 3)
    for run_id in order:
        if not limit or total <= limit:
            break
        if budget is not None and budget.exhausted():
            break
        if not groups[run_id] or run_id in pinned:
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
        if budget is not None:
            budget.spend(size)
        result["groups_removed"] += 1
    result["remaining_bytes"] = max(0, total)
    return result


# ---- artifact retention ---------------------------------------------------
def purge_artifacts(store, days=0, limit_gb=0, artifacts=None, now=None,
                    budget=None):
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
    newest = {rid: _captured_at(store, rid, max(st.st_mtime for _, st in items))
              for rid, items in groups.items()}
    pinned = store.pinned_run_ids()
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
        if budget is not None:
            budget.spend(freed)
        result["groups_removed"] += 1
        return freed

    if days and float(days) > 0:
        cutoff = now - float(days) * 86400
        for run_id in [r for r, stamp in newest.items() if stamp < cutoff]:
            if budget is not None and budget.exhausted():
                break
            if run_id in pinned:
                continue
            total -= drop_group(run_id)
            groups.pop(run_id, None)
            newest.pop(run_id, None)
    if limit_gb and float(limit_gb) > 0:
        limit = int(float(limit_gb) * 1024 ** 3)
        for run_id in sorted(newest, key=lambda r: newest[r]):
            if total <= limit:
                break
            if budget is not None and budget.exhausted():
                break
            if run_id in pinned:
                continue
            total -= drop_group(run_id)
    result["remaining_bytes"] = max(0, total)
    return result


# ---- storage warnings -----------------------------------------------------
# 预警档位（一期只做只读展示）：容量占用 70% 提醒 / 85% 预警 / 95% 严重；
# 磁盘剩余 20GB 提醒 / 10GB 预警。70/85/95 只对设了容量上限的日志、录像生效。
STORAGE_LEVELS = (70, 85, 95)
DISK_FREE_NOTICE_GB = 20.0
DISK_FREE_DANGER_GB = 10.0
# 「性能打点」卡的统计口径：这些表的页数（dbstat）不算进数据库卡。
POINTS_TABLES = ("samples", "events", "errors", "session_stats")
# dbstat 不可用（SQLite 未编译该虚拟表）时按行数粗估每行字节。
POINTS_ROW_BYTES = {"samples": 128, "events": 64, "errors": 512,
                    "session_stats": 96}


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


def _points_bytes(db_path, db_bytes):
    """性能打点表的占用：优先 dbstat 精确页统计，退化时按行数估算。

    返回 (bytes, estimated)。dbstat 只在 SQLite 编译了 SQLITE_ENABLE_DBSTAT_VTAB
    时存在；没有就走 count(*) × 每行常量，界面上标「约」。
    """
    if not db_path or not Path(db_path).is_file():
        return 0, False
    names = ", ".join("'%s'" % t for t in POINTS_TABLES)
    try:
        db_uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    except ValueError:
        return 0, True
    try:
        con = sqlite3.connect(db_uri, uri=True)
        try:
            row = con.execute("SELECT sum(pgsize) FROM dbstat WHERE name IN (%s)"
                              % names).fetchone()
            return int(row[0] or 0) if row else 0, False
        finally:
            con.close()
    except sqlite3.Error:
        pass
    try:
        con = sqlite3.connect(db_uri, uri=True)
        try:
            counts = {t: int(con.execute("SELECT count(*) FROM %s" % t
                                         ).fetchone()[0] or 0)
                      for t in POINTS_TABLES}
        finally:
            con.close()
    except sqlite3.Error:
        return 0, True
    estimate = sum(counts[t] * POINTS_ROW_BYTES.get(t, 128) for t in counts)
    return min(estimate, int(db_bytes or 0)), True


def _retention_brief(label, days, gb):
    """一条清理口径：天数、容量上限都来自启动参数，没开就是「不自动删除」。"""
    parts = []
    if days > 0:
        parts.append("保留 %.0f 天" % days)
    if gb > 0:
        parts.append("总量上限 %.1f GB（超出按最旧优先删）" % gb)
    return "%s：%s" % (label, "；".join(parts) if parts else "不自动删除")


def _storage_level(used, cap):
    """按占用/上限算出 70/85/95 档位；没有上限的卡不评级。"""
    if not cap or cap <= 0:
        return ""
    pct = float(used) * 100.0 / float(cap)
    if pct >= STORAGE_LEVELS[2]:
        return "danger"
    if pct >= STORAGE_LEVELS[1]:
        return "warn"
    if pct >= STORAGE_LEVELS[0]:
        return "notice"
    return ""


def _storage_warn_line(explicit, cap):
    """预警条的线：显式 --warn-* 与容量 85% 取较小值；0 = 不按容量预警。"""
    values = [v for v in (explicit, cap * STORAGE_LEVELS[1] / 100.0 if cap else 0)
              if v and v > 0]
    return min(values) if values else 0


def storage_report(hub, now=None):
    """Read-only sizes plus the warning state; nothing here deletes a file.

    Phase 2: retention numbers come from the stored policy (界面配置 / 启动参数),
    and the emergency state is reported alongside so the page can show a banner
    before the next 6-hour cleanup runs.
    """
    now = time.time() if now is None else now
    videos = _dir_bytes(ARTIFACTS, "*.mp4")
    logs = _dir_bytes(LOG_DIR, "*.log.gz")
    db_path = Path(getattr(hub.store, "path", "") or "")
    try:
        db_bytes = db_path.stat().st_size if db_path.is_file() else 0
    except OSError:
        db_bytes = 0
    points_bytes, points_estimated = _points_bytes(db_path, db_bytes)
    try:
        usage = shutil.disk_usage(str(ARTIFACTS))
        disk_total, disk_free = usage.total, usage.free
    except OSError:
        disk_total = disk_free = 0
    video_warn = float(getattr(hub, "warn_video_bytes", 0) or 0)
    log_warn = float(getattr(hub, "warn_log_bytes", 0) or 0)
    free_warn = float(getattr(hub, "warn_free_bytes", 0) or 0)
    policy = retention.effective(hub.store)
    sources = retention.policy_sources(hub.store)
    keep_days = float(policy.get("keep_days") or 0)
    video_days = float(policy.get("video_days") or 0)
    video_gb = float(policy.get("video_gb") or 0)
    log_days = float(policy.get("log_days") or 0)
    log_gb = float(policy.get("log_gb") or 0)
    log_keep = int(policy.get("log_keep") or 0)
    video_keep = int(policy.get("video_keep") or 0)

    def source_text(*keys):
        labels = {retention.SOURCE_LABELS.get(sources.get(k, ""), "默认值")
                  for k in keys}
        return " / ".join(sorted(labels)) if labels else "默认值"

    video_cap = int(video_gb * 1024 ** 3) if video_gb > 0 else 0
    log_cap = int(log_gb * 1024 ** 3) if log_gb > 0 else 0
    video_level = _storage_level(videos, video_cap)
    log_level = _storage_level(logs, log_cap)
    free_gb = (disk_free / 1024 ** 3) if disk_total else 0.0
    if disk_total and free_gb < DISK_FREE_DANGER_GB:
        disk_level = "danger"
    elif disk_total and free_gb < DISK_FREE_NOTICE_GB:
        disk_level = "notice"
    else:
        disk_level = ""
    retention_rows = {
        "points": {"enabled": bool(keep_days > 0), "days": keep_days, "gb": 0,
                   "label": "性能打点 / 错误 / 事件",
                   "source": source_text("keep_days")},
        "videos": {"enabled": bool(video_days > 0 or video_gb > 0),
                   "days": video_days, "gb": video_gb,
                   "label": "失败用例录像",
                   "keep": video_keep,
                   "source": source_text("video_days", "video_gb")},
        "logs": {"enabled": bool(log_days > 0 or log_gb > 0),
                 "days": log_days, "gb": log_gb,
                 "label": "运行日志",
                 "keep": log_keep,
                 "source": source_text("log_days", "log_gb")},
    }
    auto_delete = any(cfg["enabled"] for cfg in retention_rows.values())
    hint = ("；".join([
        _retention_brief("性能打点", keep_days, 0),
        _retention_brief("录像", video_days, video_gb),
        _retention_brief("日志", log_days, log_gb),
    ]) + "。每 6 小时检查一轮，单轮最多释放 5 GB；未结单与证据标记永不删除。")
    cards = [
        {"key": "database", "label": "数据库", "bytes": db_bytes,
         "cap_bytes": 0, "level": "", "estimated": False,
         "path": str(db_path),
         "detail": "SQLite 主库文件（会话、结果、用例等元数据）"},
        {"key": "points", "label": "性能打点", "bytes": points_bytes,
         "cap_bytes": 0, "level": "", "estimated": points_estimated,
         "path": str(db_path),
         "detail": "samples / events / errors / session_stats 表"},
        {"key": "logs", "label": "日志", "bytes": logs,
         "cap_bytes": log_cap, "level": log_level, "estimated": False,
         "path": str(LOG_DIR),
         "detail": "logs/*.log.gz，仅失败用例上传"},
        {"key": "videos", "label": "录像", "bytes": videos,
         "cap_bytes": video_cap, "level": video_level, "estimated": False,
         "path": str(ARTIFACTS),
         "detail": "artifacts/*.mp4，仅失败用例上传"},
    ]
    video_line = _storage_warn_line(video_warn, video_cap)
    log_line = _storage_warn_line(log_warn, log_cap)
    items = [
        {"key": "videos", "label": "测试视频", "bytes": videos,
         "warn_bytes": video_line,
         "warn": bool(video_line and videos >= video_line),
         "action": "在「结果」页逐条下载视频，或在下方清理与导出里预览后清理"},
        {"key": "logs", "label": "性能日志", "bytes": logs,
         "warn_bytes": log_line,
         "warn": bool(log_line and logs >= log_line),
         "action": "在「结果」页打开日志弹层下载，或在下方预览后整组清理"},
        {"key": "disk_free", "label": "磁盘剩余", "bytes": disk_free,
         "warn_bytes": free_warn, "lower_better": True,
         "warn": bool(disk_total and (
             (free_warn and disk_free < free_warn) or disk_level == "danger")),
         "action": "导出后在本机手动删除 server/artifacts 与 server/logs 里的旧文件"},
    ]
    return {
        "ok": True,
        "warn": any(i["warn"] for i in items),
        "items": items,
        "cards": cards,
        "database_bytes": db_bytes,
        "points_bytes": points_bytes,
        "points_estimated": points_estimated,
        "disk_total": disk_total,
        "disk_free": disk_free,
        "disk_level": disk_level,
        "paths": {"videos": str(ARTIFACTS), "logs": str(LOG_DIR),
                  "database": str(db_path)},
        "auto_delete": auto_delete,
        "retention": retention_rows,
        "policy": retention.policy_view(hub.store),
        "emergency": retention.emergency_state(hub.store, now=now),
        "last_cleanup": retention.last_cleanup(hub.store),
        "archive": retention.archive_status(hub.store),
        "recycle": {"batches": retention.recycle_batches(hub.store),
                    "keep_days": retention.RECYCLE_KEEP_DAYS},
        "thresholds": {"levels": list(STORAGE_LEVELS),
                       "disk_free_notice_gb": DISK_FREE_NOTICE_GB,
                       "disk_free_danger_gb": DISK_FREE_DANGER_GB},
        "hint": hint,
    }


# ---- storage phase 2 handlers ---------------------------------------------
def _actor(principal):
    p = principal or {}
    return {"person_id": int(p.get("person_id") or 0),
            "name": p.get("name") or p.get("username") or ""}


def _epoch(value):
    """Query/body 里既接受 2026-12-01 也接受 epoch 秒；空返回 0。"""
    raw = str(value or "").strip()
    if not raw:
        return 0.0
    try:
        return float(raw)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).timestamp()
        except ValueError:
            continue
    raise ApiError(400, "date_invalid", "时间格式应为 YYYY-MM-DD")


def _purge_criteria(query, body=None):
    source = body if isinstance(body, dict) else {}

    def pick(key):
        if key in source and source.get(key) not in (None, ""):
            return source.get(key)
        return _q(query, key, "")

    kind = str(pick("kind") or "all")
    if kind not in ("all", "video", "log"):
        raise ApiError(400, "kind_invalid", "kind must be all/video/log")
    return {"project_id": int(_epoch(pick("project_id")) or 0),
            "version_id": int(_epoch(pick("version_id")) or 0),
            "before": _epoch(pick("before")),
            "kind": kind}


def _storage_policy(handler, hub, method):
    if method == "GET":
        handler._json(retention.policy_view(hub.store))
        return
    body = _json_body(handler)
    actor = _actor(handler._perfbox_principal)
    try:
        result = retention.save_policy(hub.store, body, actor)
    except ValueError as exc:
        raise ApiError(400, str(exc))
    retention.refresh_hub_policy(hub)
    handler._json(result)


def _storage_policy_preview(handler, hub, query):
    values = {key: _q(query, key, "") for key in retention.POLICY_SPEC
              if _q(query, key, "") != ""}
    handler._json(retention.preview_policy(hub.store, values))


def _storage_purge_preview(handler, hub, query):
    handler._json(retention.manual_preview(hub.store, _purge_criteria(query)))


def _storage_purge(handler, hub):
    body = _json_body(handler)
    if str(body.get("confirm") or "") != "清理":
        raise ApiError(400, "confirm_required", "请输入「清理」两个字再确认")
    token = str(body.get("token") or "")
    criteria = _purge_criteria({}, body)
    try:
        result = retention.manual_execute(
            hub.store, token, criteria, _actor(handler._perfbox_principal))
    except ValueError as exc:
        raise ApiError(409, str(exc))
    handler._json(result)


def _storage_recycle(handler, hub):
    handler._json({"ok": True, "batches": retention.recycle_batches(hub.store),
                   "keep_days": retention.RECYCLE_KEEP_DAYS})


def _storage_restore(handler, hub, batch):
    try:
        result = retention.restore_batch(
            hub.store, batch, _actor(handler._perfbox_principal))
    except ValueError as exc:
        raise ApiError(404, str(exc))
    handler._json(result)


def _storage_exports(handler, hub, method):
    if method == "GET":
        handler._json({"ok": True, "jobs": hub.store.export_list(),
                       "max_bytes": retention.EXPORT_MAX_BYTES,
                       "keep_days": retention.EXPORT_KEEP_DAYS,
                       "archive": retention.archive_status(hub.store)})
        return
    body = _json_body(handler)
    date_to = _epoch(body.get("date_to"))
    # 日期选择器给的是当天 00:00；包含结束当天，跨到次日 00:00。
    if date_to and len(str(body.get("date_to") or "").strip()) == 10:
        date_to += 86400
    criteria = retention.export_criteria({
        "project_id": body.get("project_id"),
        "version_id": body.get("version_id"),
        "date_from": _epoch(body.get("date_from")),
        "date_to": date_to})
    try:
        job = retention.create_export(
            hub, criteria, _actor(handler._perfbox_principal))
    except ValueError as exc:
        if str(exc) == "export_too_large":
            raise ApiError(413, "export_too_large",
                           "本次导出超过 20GB 上限，请缩小项目/版本或时间范围")
        raise ApiError(400, str(exc))
    handler._json({"ok": True, "job": job})


def _serve_export(handler, path):
    size = path.stat().st_size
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
    handler.send_header("Content-Type", "application/zip")
    handler.send_header("Content-Length", str(length))
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("Content-Disposition",
                        'attachment; filename="%s"' % path.name)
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


def _storage_export_download(handler, hub, job_id):
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", job_id):
        return _error(handler, 404, "export_not_found")
    try:
        job, path = retention.export_download(hub.store, job_id)
    except ValueError as exc:
        raise ApiError(404 if str(exc) == "export_not_found" else 409, str(exc))
    _serve_export(handler, path)


def _storage_audit(handler, hub, query):
    limit = _int_field(_q(query, "limit", "100"), "limit", 100, 500)
    handler._json({"ok": True, "items": hub.store.audit_list(limit)})


def _run_evidence(handler, hub, run_id):
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found")
    body = _json_body(handler)
    pin = bool(body.get("pin"))
    hub.store.set_run_evidence(run_id, pin)
    hub.store.audit_add(
        "evidence", run_id, "证据标记：%s" % ("永久保留" if pin else "取消"),
        actor_id=int((handler._perfbox_principal or {}).get("person_id") or 0),
        actor_name=(handler._perfbox_principal or {}).get("name") or "")
    handler._json({"ok": True, "run_id": run_id, "evidence_pin": 1 if pin else 0})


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


def _replay_history(handler, hub, session_id):
    """回放数据走 HTTP，便于结果页在前端渲染打包快照。"""
    info = hub.store.session_info(session_id)
    if not info:
        raise ApiError(404, "session_not_found", "该回放会话不存在")
    samples, events = hub.store.history(session_id)
    handler._json({"session_id": session_id, "info": info,
                   "samples": samples, "events": events})


def _package_name(run, case):
    raw = (case or {}).get("case_no") or ("case%s" % run["case_id"])
    label = re.sub(r'[\\/:*?"<>|\s]+', "-", str(raw)).strip("-.")[:60] or "case"
    ts = time.strftime("%Y%m%d-%H%M%S",
                       time.localtime(float(run.get("started_at") or time.time())))
    return "%s_run%s_%s.zip" % (label, run["id"], ts)


def _package_file(run_id):
    """同一个 run 只保留一个包：固定命名，重复打包覆盖更新。"""
    if not EXPORTS.is_dir():
        return None
    hits = [p for p in EXPORTS.glob("*_run%s_*.zip" % run_id) if p.is_file()]
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def _ffmpeg_path():
    """Find the bundled static ffmpeg without touching the result-page path."""
    candidates = (
        os.environ.get("PERFBOX_FFMPEG"),
        "/data/tools/ffmpeg",
        str(ROOT.parent.parent / "data" / "tools" / "ffmpeg"),
        shutil.which("ffmpeg") or "",
    )
    for candidate in candidates:
        if not candidate:
            continue
        try:
            path = Path(candidate)
            if path.is_file() and os.access(str(path), os.X_OK):
                return str(path)
        except OSError:
            pass
    return ""


def _media_duration(path, ffmpeg):
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ApiError(500, "ffmpeg_failed", "无法读取视频：%s" % exc)
    text = (proc.stderr or b"").decode("utf-8", "replace")
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not match:
        raise ApiError(500, "ffmpeg_probe_failed",
                       "无法读取视频时长：%s" % path.name)
    return (int(match.group(1)) * 3600 + int(match.group(2)) * 60
            + float(match.group(3)))


def _split_video_for_package(path, out_dir, target=BUG_PACKAGE_TARGET):
    """Split one mp4 into playable, keyframe-aligned parts under target bytes."""
    size = path.stat().st_size
    if size <= target:
        return [path]
    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        raise ApiError(500, "ffmpeg_missing",
                       "服务器缺少 ffmpeg，无法拆分超大视频")
    duration = _media_duration(path, ffmpeg)
    if duration <= 0:
        raise ApiError(500, "ffmpeg_probe_failed",
                       "视频时长无效：%s" % path.name)
    seconds = max(5, int(duration * target / size * 0.92))
    out_dir.mkdir(parents=True, exist_ok=True)
    for _attempt in range(3):
        for old in out_dir.glob("part*.mp4"):
            try:
                old.unlink()
            except OSError:
                pass
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(path), "-c", "copy", "-map", "0",
            "-f", "segment", "-segment_time", str(seconds),
            "-reset_timestamps", "1", "-movflags", "+faststart",
            str(out_dir / "part%03d.mp4"),
        ]
        try:
            proc = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=FFMPEG_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ApiError(500, "ffmpeg_split_failed",
                           "视频切分失败：%s" % exc)
        if proc.returncode != 0:
            tail = (proc.stderr or b"").decode("utf-8", "replace")[-500:]
            raise ApiError(500, "ffmpeg_split_failed",
                           "视频切分失败：%s" % tail.strip())
        parts = sorted(out_dir.glob("part*.mp4"))
        if not parts:
            raise ApiError(500, "ffmpeg_split_failed",
                           "视频切分后没有生成文件：%s" % path.name)
        if max(p.stat().st_size for p in parts) <= target:
            return parts
        seconds = max(5, int(seconds * 0.8))
    raise ApiError(500, "ffmpeg_split_failed",
                   "视频切分后仍超过 %d MB：%s"
                   % (target // 1000000, path.name))


def _write_merged_log(log_files, dst):
    """Write decompressed segments into an open binary stream."""
    for _seg, path, _st in log_files:
        dst.write(("\n===== %s =====\n" % path.name).encode("utf-8"))
        try:
            with gzip.open(path, "rb") as src:
                shutil.copyfileobj(src, dst)
        except OSError as exc:
            dst.write(("[PerfBox] 无法解压该日志段：%s\n" % exc).encode("utf-8"))


def _send_zip_attachment(handler, path, name):
    """Stream a zip with an RFC 5987 Content-Disposition filename."""
    try:
        if EXPORTS.resolve() not in path.resolve().parents:
            raise ApiError(404, "not_packaged", "压缩包不存在，请重新打包")
        size = path.stat().st_size
    except OSError:
        raise ApiError(404, "not_packaged", "压缩包不存在，请重新打包")
    ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") \
        or "perfbox-package.zip"
    disposition = ('attachment; filename="%s"; filename*=UTF-8\'\'%s'
                   % (ascii_name, quote(name, safe="")))
    handler.send_response(200)
    handler.send_header("Content-Type", "application/zip")
    handler.send_header("Content-Length", str(size))
    handler.send_header("Content-Disposition", disposition)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    if handler.command == "HEAD":
        return
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                handler.wfile.write(chunk)
    except OSError:
        handler.close_connection = True


def _build_run_package(hub, run_id, shot=""):
    """Build one zip for a run and return (path, name, contents).

    Kept separate from the HTTP handler so the defect-detail route can reuse it
    without parsing/answering a request. Videos are already compressed, so they
    are stored as-is; deflating a 1 GB mp4 only burns CPU.
    """
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found", "该执行记录不存在")
    shot = str(shot or "").strip()
    case = hub.store.get_case(run["case_id"]) or {}
    person = hub.store.get_person(run["person_id"]) or {}
    station = hub.store.get_station(run["station_id"]) or {}
    EXPORTS.mkdir(parents=True, exist_ok=True)
    name = _package_name(run, case)
    final = EXPORTS / name
    part = EXPORTS / (name + ".part")
    added = {"logs": [], "video": [], "replay": False, "merged_log": ""}
    with _PACKAGE_LOCK:
        try:
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
                seg_meta = {}
                try:
                    seg_meta = {int(r["seg"]): r
                                for r in hub.store.get_log_segments(run_id)}
                except Exception:  # noqa: BLE001 - 元数据缺失时只影响说明文字
                    seg_meta = {}
                log_files = _log_files(run_id)
                log_rows = []
                for _seg, path, _st in log_files:
                    zf.write(path, "logs/" + path.name,
                             compress_type=zipfile.ZIP_DEFLATED)
                    added["logs"].append(path.name)
                    log_rows.append((_seg, path.name))
                if log_files:
                    merged = "logs/run.log"
                    with zf.open(merged, "w") as dst:
                        _write_merged_log(log_files, dst)
                    added["merged_log"] = merged
                for _seg, path, _st in _run_group_files(run_id):
                    zf.write(path, "video/" + path.name,
                             compress_type=zipfile.ZIP_STORED)
                    added["video"].append(path.name)
                if shot:
                    raw = shot.split(",", 1)[-1] if shot.startswith("data:") else shot
                    try:
                        blob = base64.b64decode(raw, validate=True)
                    except Exception:
                        blob = b""
                    if blob:
                        zf.writestr("replay.png", blob)
                        added["replay"] = True
                if not (added["logs"] or added["video"] or added["replay"]):
                    raise ApiError(400, "nothing_to_package",
                                   "该执行没有日志、视频或回放截图可打包")
                lines = [
                    "PerfBox 执行打包",
                    "用例：%s %s" % (case.get("case_no") or "", case.get("title") or ""),
                    "run：%s" % run_id,
                    "执行人：%s  工位：%s" % (person.get("name") or "",
                                            station.get("name") or ""),
                    "设备：%s" % (run.get("device") or ""),
                    "日志：%d 个（口径：main/system/crash/events，目标进程 V~F 全留、系统关键 tag 留 W+，起点回溯 10 秒）"
                    % len(added["logs"]),
                    "合并日志：%s" % (added["merged_log"] or "无"),
                    "日志保留：仅失败/阻塞/跳过保留，pass 结单即丢",
                    "视频：%d 段" % len(added["video"]),
                    "回放截图：%s" % ("有" if added["replay"] else "无"),
                    "CPU 占用率：cpu_app（应用进程，多核按单核 100% 计，可超过 100%）",
                    "内存占用率：PSS/设备总内存；该 run 未采到总内存时按 "
                    "PSS/(PSS+可用内存) 估算，截图里会标注“估算”",
                ]
                for _seg, _name in log_rows:
                    meta = seg_meta.get(_seg) or {}
                    lines.append("  · 日志段 %02d：%s ~ %s（%s 行）"
                                 % (_seg, meta.get("started_at") or "-",
                                    meta.get("ended_at") or "-",
                                    meta.get("lines") or "-"))
                zf.writestr("README.txt", "\n".join(lines) + "\n")
            os.replace(str(part), str(final))
            # 用例编号改过时旧名字的包也算同一个 run：只留最新这一个。
            for old in list(EXPORTS.glob("*_run%s_*.zip" % run_id)):
                if old.name != name:
                    try:
                        old.unlink()
                    except OSError:
                        pass
        except Exception:
            try:
                part.unlink()
            except OSError:
                pass
            raise
    return final, name, added


def _package_run(handler, hub, run_id):
    body = _json_body(handler) if _has_unread_body(handler, "POST") else {}
    shot = str(body.get("screenshot") or "").strip()
    final, name, added = _build_run_package(hub, run_id, shot)
    handler._json({"ok": True, "path": str(final), "name": name,
                   "bytes": final.stat().st_size, "contents": added})


def _bug_prefix(bug):
    raw = str(bug.get("bug_no") or ("bug%d" % int(bug["id"])))
    return re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-") or ("bug%d" % int(bug["id"]))


def _bug_part_dir(run_id):
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", str(run_id))[:100] or "run"
    return EXPORTS / ("bugpkg-" + safe)


def _build_bug_parts(hub, bug, run_id):
    """Build <=140MB independent zips for one defect's linked run."""
    run = hub.store.get_run(run_id)
    if not run:
        raise ApiError(404, "run_not_found", "该执行记录不存在")
    case = hub.store.get_case(run["case_id"]) or {}
    person = hub.store.get_person(run["person_id"]) or {}
    station = hub.store.get_station(run["station_id"]) or {}
    bug_id = int(bug["id"])
    prefix = _bug_prefix(bug)
    pkg_dir = _bug_part_dir(run_id)
    pkg_dir.mkdir(parents=True, exist_ok=True)
    for old in list(pkg_dir.glob("part*.zip")) + list(pkg_dir.glob("part*.zip.part")):
        try:
            old.unlink()
        except OSError:
            pass
    try:
        (pkg_dir / "manifest.json").unlink()
    except OSError:
        pass
    tmp_root = pkg_dir / ".tmp"
    shutil.rmtree(tmp_root, ignore_errors=True)
    tmp_root.mkdir(parents=True, exist_ok=True)
    try:
        log_files = _log_files(run_id)
        merged = None
        if log_files:
            merged = tmp_root / "run.log"
            with merged.open("wb") as dst:
                _write_merged_log(log_files, dst)
        video_assets = []
        for index, (_seg, path, _st) in enumerate(_run_group_files(run_id)):
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > VIDEO_SPLIT_THRESHOLD:
                split_dir = tmp_root / ("split-%02d" % index)
                for part_index, part in enumerate(
                        _split_video_for_package(path, split_dir), 1):
                    video_assets.append(
                        ("%s-part%02d.mp4" % (path.stem, part_index), part))
            else:
                video_assets.append((path.name, path))
        groups = []
        current = []
        current_bytes = 0
        for name, path in video_assets:
            size = path.stat().st_size
            if size > BUG_PACKAGE_LIMIT:
                raise ApiError(500, "part_too_large",
                               "视频分段仍超过 %d MB：%s"
                               % (BUG_PACKAGE_LIMIT // 1000000, name))
            if current and current_bytes + size + 2_000_000 > BUG_PACKAGE_TARGET:
                groups.append(current)
                current = []
                current_bytes = 0
            current.append((name, path))
            current_bytes += size
        if current:
            groups.append(current)

        part_kinds = ([("logs", None)] if log_files else []) + \
            [("video", group) for group in groups]
        if not part_kinds:
            raise ApiError(400, "nothing_to_package",
                           "该执行没有日志或视频可打包")
        total_parts = len(part_kinds)
        all_names = ["%s_part%02d.zip" % (prefix, i)
                     for i in range(1, total_parts + 1)]
        parts = []
        for index, (kind, group) in enumerate(part_kinds, 1):
            stored = "part%02d.zip" % index
            final = pkg_dir / stored
            part = pkg_dir / (stored + ".part")
            display = all_names[index - 1]
            contents = []
            lines = [
                "PerfBox 缺陷日志/录像分包",
                "缺陷：%s %s" % (bug.get("bug_no") or "",
                                str(bug.get("title") or "")[:200]),
                "run：%s" % run_id,
                "用例：%s %s" % (case.get("case_no") or "",
                                case.get("title") or ""),
                "执行人：%s  工位：%s" % (person.get("name") or "",
                                        station.get("name") or ""),
                "设备：%s" % (run.get("device") or ""),
                "这是第 %d / %d 个压缩包。" % (index, total_parts),
                "视频按关键帧无损切分，每段可直接播放；"
                "请把全部 %d 个包上传到 bug 单。" % total_parts,
                "分包清单：",
            ]
            lines.extend("  %d. %s%s" % (i, name,
                                         "（本包）" if i == index else "")
                         for i, name in enumerate(all_names, 1))
            lines.append("本包内容：")
            if kind == "logs":
                lines.extend("  - logs/" + path.name
                             for _seg, path, _st in log_files)
                if merged is not None:
                    lines.append("  - logs/run.log")
            else:
                lines.extend("  - video/" + name for name, _path in group)
            try:
                if kind == "logs":
                    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
                        for _seg, path, _st in log_files:
                            arc = "logs/" + path.name
                            zf.write(path, arc, compress_type=zipfile.ZIP_DEFLATED)
                            contents.append(arc)
                        if merged is not None:
                            zf.write(merged, "logs/run.log",
                                     compress_type=zipfile.ZIP_DEFLATED)
                            contents.append("logs/run.log")
                        zf.writestr("README.txt", "\n".join(lines) + "\n")
                else:
                    with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED) as zf:
                        for name, path in group:
                            arc = "video/" + name
                            zf.write(path, arc, compress_type=zipfile.ZIP_STORED)
                            contents.append(arc)
                        zf.writestr("README.txt", "\n".join(lines) + "\n")
                os.replace(str(part), str(final))
            except Exception:
                try:
                    part.unlink()
                except OSError:
                    pass
                raise
            size = final.stat().st_size
            if size > BUG_PACKAGE_LIMIT:
                raise ApiError(500, "part_too_large",
                               "%s 打包后 %.1f MB，超过 %d MB"
                               % (display, size / 1000000.0,
                                  BUG_PACKAGE_LIMIT // 1000000))
            parts.append({
                "index": index,
                "name": display,
                "stored": stored,
                "bytes": size,
                "contents": contents,
                "download_url": "/api/test/bugs/%d/package/parts/%d/download"
                                % (bug_id, index),
            })
        total_bytes = sum(item["bytes"] for item in parts)
        manifest = {
            "bug_id": bug_id,
            "bug_no": bug.get("bug_no") or "",
            "run_id": run_id,
            "total_parts": total_parts,
            "total_bytes": total_bytes,
            "parts": parts,
        }
        (pkg_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return parts, total_bytes
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def _package_bug(handler, hub, bug_id):
    """Package the run linked to one defect, for the defect-detail download."""
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found", "该缺陷不存在")
    _bug_visible(handler, hub, bug)
    run_id = str(bug.get("run_id") or "").strip()
    if not run_id:
        raise ApiError(400, "no_run", "该缺陷没有关联执行记录，无法打包日志和录像")
    source_bytes = 0
    for _seg, path, _st in _log_files(run_id):
        try:
            source_bytes += path.stat().st_size
        except OSError:
            pass
    for _seg, path, _st in _run_group_files(run_id):
        try:
            source_bytes += path.stat().st_size
        except OSError:
            pass
    if source_bytes <= BUG_PACKAGE_SINGLE_MAX:
        final, name, added = _build_run_package(hub, run_id)
        handler._json({
            "ok": True,
            "split": False,
            "name": name,
            "bytes": final.stat().st_size,
            "contents": added,
            "download_url": "/api/test/bugs/%d/package/download" % bug_id,
        })
        return
    parts, total_bytes = _build_bug_parts(hub, bug, run_id)
    handler._json({
        "ok": True,
        "split": True,
        "parts": parts,
        "package_count": len(parts),
        "total_bytes": total_bytes,
    })


def _download_bug_package(handler, hub, bug_id):
    """Stream the latest single package for the defect's run as a zip."""
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found", "该缺陷不存在")
    _bug_visible(handler, hub, bug)
    run_id = str(bug.get("run_id") or "").strip()
    if not run_id:
        raise ApiError(400, "no_run", "该缺陷没有关联执行记录，无法打包日志和录像")
    path = _package_file(run_id)
    if not path:
        raise ApiError(404, "not_packaged",
                       "该缺陷已拆成多个分包，请使用分包下载")
    _send_zip_attachment(handler, path, path.name)


def _download_bug_part(handler, hub, bug_id, part_no):
    """Stream one <=140MB part for a split defect package."""
    bug = hub.store.get_bug(bug_id)
    if not bug:
        raise ApiError(404, "bug_not_found", "该缺陷不存在")
    _bug_visible(handler, hub, bug)
    run_id = str(bug.get("run_id") or "").strip()
    if not run_id:
        raise ApiError(400, "no_run", "该缺陷没有关联执行记录，无法打包日志和录像")
    if part_no < 1 or part_no > 999:
        raise ApiError(404, "part_not_found", "分包不存在")
    path = _bug_part_dir(run_id) / ("part%02d.zip" % part_no)
    if not path.is_file():
        raise ApiError(404, "part_not_found", "分包不存在，请重新打包")
    _send_zip_attachment(handler, path,
                         "%s_part%02d.zip" % (_bug_prefix(bug), part_no))


def _reveal_package(handler, hub, run_id):
    if os.name != "nt":
        raise ApiError(400, "unsupported_platform", "打开文件夹仅支持 Windows 服务端")
    if not hub.store.get_run(run_id):
        raise ApiError(404, "run_not_found", "该执行记录不存在")
    path = _package_file(run_id)
    if not path:
        raise ApiError(404, "not_packaged", "还没有打包，请先点「打包」")
    try:
        subprocess.Popen(["explorer", "/select,%s" % path])
    except OSError as exc:
        raise ApiError(500, "explorer_failed", "无法打开资源管理器：%s" % exc)
    handler._json({"ok": True, "path": str(path), "message": "已在资源管理器中选中压缩包"})


def _role_permissions(role):
    """What the web UI may show for this role (design §5 matrix)."""
    admin = role == "admin"
    lead = role in ("admin", "lead")
    return {
        "role": role,
        "manage_accounts": admin,
        "manage_persons": admin,
        "manage_stations": admin,
        "manage_projects": admin,
        "manage_versions": admin,
        "manage_cases": lead,
        "assign_tasks": lead,
        "view_all_results": lead,
        # 报错看板口径：全车间可见，测试员也能看全部工位（不按人过滤）。
        # 首页与统计报表共用这个开关，因此测试员也能看到首页地图。
        "view_board": True,
        "manage_bugs_state": admin,
        "report_bug": True,
        "review_bugs": lead,
        "send_bugs": lead,
        "fill_external": lead,
        "assign_regression": lead,
        "manage_customers": admin,
        "delete_bugs": admin,
        "execute": role in ("admin", "lead", "tester"),
    }


def _username_problem(username):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{2,31}", username or ""):
        return "username_invalid"
    return ""


def _auto_username(store, person):
    base = re.sub(r"[^a-z0-9._-]+", "",
                  str(person.get("code") or "").strip().lower())[:24]
    if len(base) < 3:
        base = "p%d" % int(person["id"])
    candidate, n = base, 2
    while store.username_taken(candidate, int(person["id"])):
        candidate = "%s%d" % (base[:28], n)
        n += 1
    return candidate


def _person_public(person):
    return {
        "id": int(person["id"]),
        "name": person.get("name") or "",
        "code": person.get("code") or "",
        "username": person.get("username") or "",
        "role": person.get("role") if person.get("role") in ROLES else "tester",
        "active": bool(person.get("active")),
        "must_change_password": bool(person.get("must_change_password")),
        "last_login_at": person.get("last_login_at") or 0,
    }


def _person_brief(person):
    """共享 token 可见的人员视图：只给界面要用的标签，不带账号状态。

    /api/test/* 用共享 token 就能访问，所以密码哈希、锁定计数、会话版本、
    登录名/上次登录这类账号字段绝不能顺带返回；需要它们的地方走
    _person_public（本人会话）或 Store.account_view（管理员）。
    """
    return {
        "id": int(person["id"]),
        "name": person.get("name") or "",
        "code": person.get("code") or "",
        "role": person.get("role") if person.get("role") in ROLES else "tester",
        "active": bool(person.get("active")),
    }


def bootstrap_admin(store, username="admin", password="", person_name="管理员"):
    """Create the first administrator (CLI `--init-admin`). Idempotent.

    Returns {"created": bool, "username", "password"} where password is the
    generated one and is only returned once. Safe to call on every start.
    """
    username = (username or "admin").strip()
    problem = _username_problem(username)
    if problem:
        return {"created": False, "error": problem}
    existing = store.person_by_username(username)
    if existing:
        return {"created": False, "username": username, "password": ""}
    password = password or ("Pb-" + secrets.token_urlsafe(9))
    problem = password_problem(password)
    if problem:
        return {"created": False, "error": problem}
    pid = store.create_person(person_name, "admin")
    store.set_account(int(pid), {
        "username": username,
        "password_hash": hash_password(password),
        "role": "admin",
        "must_change_password": 1,
        "password_updated_at": time.time(),
        "session_version": 1,
    })
    return {"created": True, "username": username, "password": password,
            "person_id": int(pid)}


def _login(handler, hub, query):
    # Even a forced login must not be possible from another site.
    if not _same_origin(handler):
        raise ApiError(403, "csrf_required", "请求来源校验失败，请刷新页面后重试")
    body = _json_body(handler)
    username = _text(body.get("username"), 64)
    password = str(body.get("password") or "")
    client = _text(body.get("client"), 16) or "web"
    if not username or not password:
        raise ApiError(400, "credentials_required", "请输入账号和密码")
    person = hub.store.person_by_username(username)
    now = time.time()
    # Same generic answer for unknown user and wrong password.
    if not person:
        raise ApiError(401, "invalid_credentials", "账号或密码不正确")
    if not int(person.get("active") or 0):
        raise ApiError(403, "account_disabled", "账号已停用，请联系管理员")
    locked_until = float(person.get("locked_until") or 0)
    if locked_until > now:
        raise ApiError(423, "account_locked",
                       "连续输错次数过多，请 %d 秒后再试" % int(locked_until - now))
    if not verify_password(password, person.get("password_hash")):
        hub.store.note_login_result(int(person["id"]), False, now)
        fails = int(person.get("failed_logins") or 0) + 1
        if fails >= LOGIN_MAX_FAILS:
            with hub.store.lock:
                hub.store.db.execute(
                    "UPDATE persons SET locked_until=? WHERE id=?",
                    (now + LOGIN_LOCK_SECONDS, int(person["id"])))
                hub.store.db.commit()
            raise ApiError(423, "account_locked",
                           "连续输错次数过多，请 %d 秒后再试" % LOGIN_LOCK_SECONDS)
        raise ApiError(401, "invalid_credentials", "账号或密码不正确")
    hub.store.note_login_result(int(person["id"]), True, now)
    token = secrets.token_urlsafe(32)
    expires = now + SESSION_IDLE_SECONDS
    absolute = now + SESSION_ABSOLUTE_SECONDS
    hub.store.create_auth_session(
        session_token_hash(token), int(person["id"]), expires, absolute,
        client=client, user_agent=str(handler.headers.get("User-Agent") or ""),
        ip=_client_ip(handler), now=now)
    csrf = secrets.token_urlsafe(32)
    handler._json({
        "ok": True, "token": token, "token_type": "Bearer",
        "expires_at": expires, "absolute_expires_at": absolute,
        "person": _person_public(person),
        "role": person.get("role") if person.get("role") in ROLES else "tester",
        "must_change_password": bool(person.get("must_change_password")),
        "permissions": _role_permissions(
            person.get("role") if person.get("role") in ROLES else "tester"),
        "password_policy": {"min_length": PASSWORD_MIN_LENGTH,
                            "max_length": PASSWORD_MAX_LENGTH},
        "server_time": now,
    }, extra={"Set-Cookie": _set_cookie_headers(handler, token, csrf)})


def _logout(handler, hub, principal):
    if principal.get("session_hash"):
        hub.store.revoke_auth_session(principal["session_hash"])
    handler._json({"ok": True},
                  extra={"Set-Cookie": _clear_cookie_headers(handler)})


def _me(handler, hub, principal):
    person = hub.store.get_person(principal["person_id"]) if principal["person_id"] else {}
    payload = {
        "ok": True,
        "authenticated": True,
        "legacy": bool(principal.get("legacy")),
        "role": principal["role"],
        "person": _person_public(person) if person else None,
        "must_change_password": bool(principal["must_change"]),
        "permissions": _role_permissions(principal["role"]),
        "session": {"expires_at": principal.get("expires_at") or 0},
        "password_policy": {"min_length": PASSWORD_MIN_LENGTH,
                            "max_length": PASSWORD_MAX_LENGTH},
        "skip_cutoff": float(getattr(hub.store, "skip_cutoff", 0) or 0),
    }
    handler._json(payload)


def _change_password(handler, hub, principal):
    if principal.get("legacy") or not principal["person_id"]:
        raise ApiError(403, "login_required", "请先登录再修改密码")
    body = _json_body(handler)
    old = str(body.get("old_password") or "")
    new = str(body.get("new_password") or "")
    person = hub.store.get_person(principal["person_id"])
    if not person:
        raise ApiError(404, "person_not_found")
    if not verify_password(old, person.get("password_hash")):
        raise ApiError(400, "old_password_invalid", "当前密码不正确")
    problem = password_problem(new)
    if problem:
        raise ApiError(400, problem, {
            "password_too_short": "密码至少 %d 位" % PASSWORD_MIN_LENGTH,
            "password_too_long": "密码最多 %d 位" % PASSWORD_MAX_LENGTH,
            "password_trim": "密码首尾不能有空格",
        }.get(problem, problem))
    if new == old:
        raise ApiError(400, "password_unchanged", "新密码不能与当前密码相同")
    now = time.time()
    hub.store.set_account(int(person["id"]), {
        "password_hash": hash_password(new),
        "must_change_password": 0,
        "password_updated_at": now,
        "failed_logins": 0,
        "locked_until": 0,
    })
    # Every other device is invalidated by password_updated_at; this device gets
    # a fresh token so the user does not have to log in again.
    hub.store.revoke_person_sessions(int(person["id"]))
    token = secrets.token_urlsafe(32)
    expires = now + SESSION_IDLE_SECONDS
    hub.store.create_auth_session(
        session_token_hash(token), int(person["id"]), expires,
        now + SESSION_ABSOLUTE_SECONDS, client="web",
        user_agent=str(handler.headers.get("User-Agent") or ""),
        ip=_client_ip(handler), now=now)
    fresh = hub.store.get_person(int(person["id"]))
    csrf = secrets.token_urlsafe(32)
    handler._json({"ok": True, "token": token, "token_type": "Bearer",
                   "expires_at": expires, "person": _person_public(fresh),
                   "must_change_password": False,
                   "permissions": _role_permissions(fresh.get("role"))},
                  extra={"Set-Cookie": _set_cookie_headers(handler, token, csrf)})


def _accounts(handler, hub, method, route, query):
    """GET /api/auth/accounts, POST /accounts, POST /accounts/batch..."""
    store = hub.store
    if method in ("GET", "HEAD") and route == "accounts":
        return handler._json({
            "accounts": store.list_accounts(),
            "roles": [{"value": r, "label": ROLE_LABELS[r]} for r in ROLES],
            "password_policy": {"min_length": PASSWORD_MIN_LENGTH,
                                "max_length": PASSWORD_MAX_LENGTH},
        })
    if method == "POST" and route == "accounts":
        return _save_account(handler, hub)
    if method == "POST" and route == "accounts/batch":
        return _batch_accounts(handler, hub)
    m = re.fullmatch(r"accounts/(\d+)", route)
    if m and method == "PUT":
        return _update_account(handler, hub, int(m.group(1)))
    m = re.fullmatch(r"accounts/(\d+)/reset", route)
    if m and method == "POST":
        return _reset_account(handler, hub, int(m.group(1)))
    return _error(handler, 404, "not_found")


def _account_fields(body, require_password=True):
    role = _text(body.get("role"), 10) or "tester"
    if role not in ROLES:
        raise ApiError(400, "role_invalid", "role must be admin/lead/tester")
    password = str(body.get("password") or "")
    if require_password or password:
        problem = password_problem(password)
        if problem:
            raise ApiError(400, problem, "初始密码至少 %d 位且不含首尾空格"
                           % PASSWORD_MIN_LENGTH)
    return role, password, bool(body.get("must_change_password", True))


def _save_account(handler, hub):
    """Create a person (or attach a login to an existing one)."""
    store = hub.store
    body = _json_body(handler)
    role, password, must_change = _account_fields(body)
    username = _text(body.get("username"), 32)
    problem = _username_problem(username)
    if problem:
        raise ApiError(400, problem, "账号需为 3-32 位字母/数字/._-，且以字母或数字开头")
    pid = _int_field(body.get("person_id") or 0, "person_id", 0)
    if pid:
        person = store.get_person(pid)
        if not person:
            raise ApiError(404, "person_not_found")
        if store.username_taken(username, pid):
            raise ApiError(409, "username_taken", "账号已被占用")
        if person.get("username") and person.get("username") != username:
            raise ApiError(409, "account_exists", "该人员已有账号，请使用重置密码")
    else:
        name = _text(body.get("name"), 60)
        if not name:
            raise ApiError(400, "name_required")
        if store.username_taken(username):
            raise ApiError(409, "username_taken", "账号已被占用")
        try:
            pid = store.create_person(name, _text(body.get("code"), 60))
        except sqlite3.IntegrityError:
            raise ApiError(409, "person_exists", "同名人员已存在")
    store.set_account(pid, {
        "username": username,
        "password_hash": hash_password(password),
        "role": role,
        "must_change_password": 1 if must_change else 0,
        "password_updated_at": time.time(),
        "failed_logins": 0,
        "locked_until": 0,
    })
    store.revoke_person_sessions(pid)
    handler._json({"ok": True, "account": store.account_view(store.get_person(pid))})


def _batch_accounts(handler, hub):
    """Batch-open accounts for existing persons with one shared password."""
    store = hub.store
    body = _json_body(handler)
    role, password, must_change = _account_fields(body)
    ids = body.get("person_ids")
    if ids is None:
        persons = [p for p in store.list_persons(True)
                   if not p.get("username")]
    else:
        if not isinstance(ids, list):
            raise ApiError(400, "person_ids_invalid")
        persons = []
        for raw in ids[:500]:
            person = store.get_person(int(_int_field(raw, "person_id", 1)))
            if person:
                persons.append(person)
    created, skipped = [], []
    for person in persons:
        pid = int(person["id"])
        if person.get("username"):
            skipped.append({"person_id": pid, "name": person.get("name") or "",
                            "reason": "already_has_account",
                            "username": person.get("username")})
            continue
        if not int(person.get("active") or 0):
            skipped.append({"person_id": pid, "name": person.get("name") or "",
                            "reason": "inactive"})
            continue
        username = _auto_username(store, person)
        store.set_account(pid, {
            "username": username,
            "password_hash": hash_password(password),
            "role": role,
            "must_change_password": 1 if must_change else 0,
            "password_updated_at": time.time(),
            "failed_logins": 0,
            "locked_until": 0,
        })
        created.append({"person_id": pid, "name": person.get("name") or "",
                        "username": username, "role": role})
    handler._json({"ok": True, "created": created, "skipped": skipped,
                   "password": password,
                   "must_change_password": 1 if must_change else 0})


def _other_active_admins(store, pid):
    return [a for a in store.list_accounts()
            if a.get("role") == "admin" and a.get("active")
            and int(a["id"]) != int(pid)]


def _update_account(handler, hub, pid):
    store = hub.store
    person = store.get_person(pid)
    if not person:
        raise ApiError(404, "person_not_found")
    body = _json_body(handler)
    fields = {}
    if "role" in body:
        role = _text(body["role"], 10)
        if role not in ROLES:
            raise ApiError(400, "role_invalid")
        if person.get("role") == "admin" and role != "admin" \
                and not _other_active_admins(store, pid):
            raise ApiError(409, "last_admin", "必须至少保留一个启用状态的管理员")
        fields["role"] = role
    if "active" in body:
        active = 1 if body["active"] else 0
        if not active and person.get("role") == "admin" \
                and not _other_active_admins(store, pid):
            raise ApiError(409, "last_admin", "必须至少保留一个启用状态的管理员")
        fields["active"] = active
        if not active:
            store.revoke_person_sessions(pid)
    if "name" in body:
        name = _text(body["name"], 60)
        if not name:
            raise ApiError(400, "name_required")
        fields["name"] = name
    if "code" in body:
        fields["code"] = _text(body["code"], 60)
    if body.get("password"):
        _, password, _ = _account_fields(body, require_password=True)
        fields["password_hash"] = hash_password(password)
        fields["password_updated_at"] = time.time()
        fields["must_change_password"] = 1 if body.get("must_change_password", True) else 0
        fields["failed_logins"] = 0
        fields["locked_until"] = 0
        store.revoke_person_sessions(pid)
    if fields:
        try:
            store.set_account(pid, fields)
        except sqlite3.IntegrityError:
            raise ApiError(409, "person_exists")
    handler._json({"ok": True, "account": store.account_view(store.get_person(pid))})


def _reset_account(handler, hub, pid):
    store = hub.store
    person = store.get_person(pid)
    if not person:
        raise ApiError(404, "person_not_found")
    if not person.get("username"):
        raise ApiError(400, "no_account", "该人员还没有账号")
    body = _json_body(handler)
    role, password, must_change = _account_fields(body)
    store.set_account(pid, {
        "password_hash": hash_password(password),
        "role": role,
        "must_change_password": 1 if must_change else 0,
        "password_updated_at": time.time(),
        "failed_logins": 0,
        "locked_until": 0,
    })
    store.revoke_person_sessions(pid)
    handler._json({"ok": True, "account": store.account_view(store.get_person(pid))})


def _auth_handle(handler, hub, method, route, query):
    """Unified entry for /api/auth/*; login needs no prior session."""
    if method == "POST" and route == "login":
        return _login(handler, hub, query)
    principal = _authenticate(handler, hub, query)
    if not principal:
        raise ApiError(401, "auth_required", "请先登录")
    if csrf_required(handler, principal):
        raise ApiError(403, "csrf_required", "请求来源校验失败，请刷新页面后重试")
    if method == "POST" and route == "logout":
        return _logout(handler, hub, principal)
    if route == "me":
        return _me(handler, hub, principal)
    if method == "POST" and route == "password":
        return _change_password(handler, hub, principal)
    if principal.get("legacy"):
        raise ApiError(403, "login_required", "该操作需要登录账号")
    if principal["must_change"]:
        raise ApiError(403, "password_change_required", "请先修改初始密码")
    if principal["role"] != "admin":
        raise ApiError(403, "forbidden", "只有管理员可以管理账号")
    return _accounts(handler, hub, method, route, query)


_TESTER_GET = ("bootstrap", "cases", "cases/tree", "cases/types", "cases/ids",
               "projects", "versions", "tasks", "results", "results/history",
               "results/export",
               "persons", "stations", "app/version", "bugs/mine",
               "bugs/export", "bugs/stages", "bug-customers", "regressions",
               "workstation/board",
               "workstation/session/current",
               "workstation/notify/poll", "exec/notify/poll",
               # 报错看板：全车间可见（包括 tester），只校验 view_board 口径。
               "home", "errors/board", "errors/groups", "errors/fingerprint",
               "errors/pkgs", "errors/export")
_TESTER_POST = ("runs", "upload", "log/upload", "stations/heartbeat",
                "app/report", "bugs",
                "workstation/login", "workstation/heartbeat",
                "workstation/logout", "workstation/bind-code",
                "workstation/agent/bind", "workstation/agent/heartbeat",
                "workstation/agent/unbind")
_TESTER_GET_RE = (r"cases/\d+", r"projects/\d+/versions", r"runs/completed",
                  r"runs/[^/]+/duplicate-bugs",
                  r"history/[0-9A-Za-z._-]+", r"app/download/.+",
                  r"video/.+", r"log/.+", r"bugs(/\d+)?",
                  r"bugs/\d+/timeline",
                  r"bugs/\d+/package/download",
                  r"bugs/\d+/package/parts/\d+/download",
                  r"bugs/\d+/regression", r"recorders",
                  r"workstation/session/\d+",
                  r"reports", r"reports/\d+/download")
_TESTER_POST_RE = (r"runs/[^/]+/(result|cancel|rec)",
                   r"bugs/\d+/package",
                   r"bugs/\d+/submit",
                   r"bugs/\d+/regression/result",
                   r"workstation/\d+/(request|takeover-after-timeout)",
                   r"workstation/handover/\d+/(accept|reject|revoke)",
                   r"workstation/session/\d+/reclaim")


def _permission_problem(principal, method, route):
    if principal.get("legacy"):
        return "forbidden" if route.startswith(LEGACY_DENY_PREFIXES) else ""
    role = principal["role"]
    if role == "admin":
        return ""
    # 存储策略、手动清理、回收站恢复、导出都只允许管理员写；负责人只读。
    if route.startswith("storage") and method != "GET":
        return "forbidden"
    if role == "lead":
        # 配对码、设备与设备账号只允许管理员；负责人可以查看列表（GET 放行）。
        managed = ("persons", "stations", "projects", "versions", "pair",
                   "device")
        if method in ("PUT", "DELETE", "POST") and \
                route.split("/")[0] in managed:
            return "forbidden"
        # 客户维护只给管理员；删除缺陷也从负责人手里收回。
        if route.startswith("bug-customers") and method in ("POST", "PUT",
                                                            "DELETE"):
            return "forbidden"
        if method == "DELETE" and re.fullmatch(r"bugs/\d+", route):
            return "forbidden"
        return ""
    if method == "GET":
        ok = route in _TESTER_GET or any(re.fullmatch(p, route)
                                          for p in _TESTER_GET_RE)
        return "" if ok else "forbidden"
    if method == "POST":
        ok = route in _TESTER_POST or any(re.fullmatch(p, route)
                                          for p in _TESTER_POST_RE)
        return "" if ok else "forbidden"
    if method == "PUT" and re.fullmatch(r"bugs/\d+", route):
        return ""
    return "forbidden"


def _scope_query(handler, hub, principal, method, route, query):
    """Tighten tester reads/writes to their own person id."""
    if principal.get("legacy") or principal["role"] != "tester":
        return
    pid = int(principal["person_id"] or 0)
    if not pid:
        raise ApiError(403, "person_required", "账号未绑定测试员，请联系管理员")
    if method != "GET":
        return
    if route in ("tasks", "runs/completed", "results", "results/history",
                 "results/export", "regressions"):
        current = _q(query, "person_id", "")
        if current and _int_field(current, "person_id", 0) != pid:
            raise ApiError(403, "forbidden", "只能查看自己的数据")
        query["person_id"] = [str(pid)]
    m = re.fullmatch(r"history/([0-9A-Za-z._-]+)", route)
    if m:
        run = hub.store.get_run(m.group(1))
        if run and int(run.get("person_id") or 0) != pid:
            raise ApiError(403, "forbidden", "只能查看自己的执行记录")


def _scope_run(handler, hub, principal, route):
    """A tester may only submit/cancel/record their own runs."""
    if principal.get("legacy") or principal["role"] != "tester":
        return
    m = re.fullmatch(r"runs/([^/]+)/(result|cancel|rec|duplicate-bugs)", route)
    if not m:
        return
    run = hub.store.get_run(m.group(1))
    if run and int(run.get("person_id") or 0) != int(principal["person_id"] or 0):
        raise ApiError(403, "forbidden", "只能操作自己的执行记录")


def handle(handler, method, path, query):
    hub = handler.server.hub
    handler._testapi_body_read = False
    handler._perfbox_principal = None
    try:
        if path in ("/test.html", "/test.js", "/login.html", "/login.js",
                    "/download", "/download.html", "/download.js",
                    "/pair.html", "/pair.js", "/help.html", "/help.js",
                    "/sidebar.css", "/sidebar.js") \
                or path.startswith("/help/"):
            return _serve_static(handler, path)
        # Public (no login, no token): download catalogue + install packages.
        if method in ("GET", "HEAD") and path == "/api/public/packages":
            return _public_packages(handler)
        m = re.fullmatch(r"/api/public/download/([a-z]+)", path)
        if m and method in ("GET", "HEAD"):
            return _public_download(handler, m.group(1))
        # Device-side account login; the account is the credential (no login).
        if method == "POST" and path == "/api/device/login":
            return _device_login(handler, hub)
        if path.startswith("/api/auth/"):
            route = path[len("/api/auth/"):].strip("/")
            return _auth_handle(handler, hub, method, route, query)
        if not path.startswith("/api/test/"):
            return _error(handler, 404, "not_found")
        principal = _authenticate(handler, hub, query)
        if not principal:
            return _error(handler, 401, "auth_required", "请先登录")
        if csrf_required(handler, principal):
            return _error(handler, 403, "csrf_required",
                          "请求来源校验失败，请刷新页面后重试")
        route = path[len("/api/test/"):].strip("/")
        problem = _permission_problem(principal, method, route)
        if problem:
            return _error(handler, 403, problem,
                          "当前账号没有该操作的权限")
        if principal["must_change"] and route not in MUST_CHANGE_ALLOWED:
            return _error(handler, 403, "password_change_required",
                          "请先修改初始密码")
        _scope_query(handler, hub, principal, method, route, query)
        _scope_run(handler, hub, principal, route)
        handler._perfbox_principal = principal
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
            if route == "results/export":
                return _results_export(handler, hub, query)
            m = re.fullmatch(r"runs/([^/]+)/duplicate-bugs", route)
            if m:
                return _run_duplicate_bugs(handler, hub, m.group(1), query)
            m = re.fullmatch(r"history/([0-9A-Za-z._-]+)", route)
            if m:
                return _replay_history(handler, hub, m.group(1))
            if route == "results/history":
                return _results_history(handler, hub, query)
            if route == "bugs":
                return _bugs(handler, hub, query)
            if route == "bugs/export":
                return _export_bugs(handler, hub, query)
            if route == "bugs/mine":
                return _bugs_mine(handler, hub, query)
            if route == "bugs/stages":
                return _bug_stages(handler, hub, query)
            if route == "bug-customers":
                return _bug_customers(handler, hub, query)
            if route == "bug-batches":
                return _bug_batches(handler, hub, query)
            if route == "bug-metrics":
                return _bug_metrics(handler, hub, query)
            m = re.fullmatch(r"bug-batches/(\d+)", route)
            if m:
                return _bug_batch_detail(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bug-batches/(\d+)/export", route)
            if m:
                return _bug_batch_export(handler, hub, int(m.group(1)), query)
            if route == "regressions":
                return _list_regressions(handler, hub, query)
            m = re.fullmatch(r"bugs/(\d+)/timeline", route)
            if m:
                return _bug_timeline(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/package/parts/(\d+)/download", route)
            if m:
                return _download_bug_part(handler, hub, int(m.group(1)),
                                          int(m.group(2)))
            m = re.fullmatch(r"bugs/(\d+)/package/download", route)
            if m:
                return _download_bug_package(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/regression", route)
            if m:
                return _bug_regression(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)", route)
            if m:
                return _bug_detail(handler, hub, int(m.group(1)))
            if route == "stats/summary":
                return _stats_summary(handler, hub, query)
            if route == "errors/board":
                return _error_board(handler, hub, query)
            if route == "errors/groups":
                return _error_groups(handler, hub, query)
            if route == "errors/fingerprint":
                return _error_fingerprint(handler, hub, query)
            if route == "errors/pkgs":
                return _error_pkgs(handler, hub, query)
            if route == "errors/export":
                return _error_export(handler, hub, query)
            if route == "runs/completed":
                return _runs_completed(handler, hub, query)
            if route == "persons":
                return _list_persons(handler, hub, query)
            if route == "stations":
                return _list_stations(handler, hub)
            if route == "workstation/board":
                return _ws_board(handler, hub)
            if route == "workstation/session/current":
                return _ws_current(handler, hub)
            if route in ("workstation/notify/poll", "exec/notify/poll"):
                return _ws_notify_poll(handler, hub)
            m = re.fullmatch(r"workstation/session/(\d+)", route)
            if m:
                return _ws_session_detail(handler, hub, int(m.group(1)))
            if route == "connections":
                return _connections(handler, hub)
            if route == "recorders":
                return _list_recorders(handler, hub, query)
            if route == "pair/devices":
                return _list_paired_devices(handler, hub, query)
            if route == "device/accounts":
                return _list_device_accounts(handler, hub)
            if route == "home":
                return _home(handler, hub)
            if route == "storage":
                return handler._json(storage_report(hub))
            if route == "storage/policy":
                return _storage_policy(handler, hub, "GET")
            if route == "storage/policy/preview":
                return _storage_policy_preview(handler, hub, query)
            if route == "storage/purge/preview":
                return _storage_purge_preview(handler, hub, query)
            if route == "storage/recycle":
                return _storage_recycle(handler, hub)
            if route == "storage/exports":
                return _storage_exports(handler, hub, "GET")
            if route == "storage/audit":
                return _storage_audit(handler, hub, query)
            m = re.fullmatch(r"storage/exports/([^/]+)/download", route)
            if m:
                return _storage_export_download(handler, hub, m.group(1))
            if route == "app/version":
                return _app_version(handler, query)
            if route == "reports/options":
                return _report_options(handler, hub, principal, query)
            if route == "reports":
                return _report_list(handler, hub, principal, query)
            m = re.fullmatch(r"reports/(\d+)/download", route)
            if m:
                return _report_download(handler, hub, principal, int(m.group(1)))
            m = re.fullmatch(r"reports/(\d+)/source", route)
            if m:
                return _report_source(handler, hub, principal, int(m.group(1)))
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
            if route == "reports":
                return _report_create(handler, hub, principal)
            if route == "app/report":
                return _app_report(handler, hub)
            m = re.fullmatch(r"pair/devices/(\d+)/revoke", route)
            if m:
                return _revoke_paired_device(handler, hub, int(m.group(1)))
            if route == "device/accounts":
                return _create_device_account(handler, hub, principal)
            m = re.fullmatch(r"device/accounts/(\d+)/revoke", route)
            if m:
                return _revoke_device_account(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"device/accounts/(\d+)/password", route)
            if m:
                return _set_device_account_password(handler, hub, int(m.group(1)))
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
            if route == "bugs":
                return _create_bug(handler, hub)
            if route == "bugs/review":
                return _review_bugs(handler, hub)
            if route == "regressions/assign":
                return _assign_regression_batch(handler, hub)
            if route == "bug-customers":
                return _save_bug_customer(handler, hub)
            if route == "bug-batches":
                return _bug_batch_create(handler, hub)
            m = re.fullmatch(r"bugs/(\d+)/review", route)
            if m:
                return _review_bug(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/submit", route)
            if m:
                return _submit_bug(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/external", route)
            if m:
                return _bug_external(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/reopen", route)
            if m:
                return _reopen_bug(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/cancel", route)
            if m:
                return _cancel_bug(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bug-batches/(\d+)/submit", route)
            if m:
                return _bug_batch_submit(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bug-batches/(\d+)/issues", route)
            if m:
                return _bug_batch_issues(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bug-batches/(\d+)/cancel", route)
            if m:
                return _bug_batch_cancel(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/package", route)
            if m:
                return _package_bug(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/state", route)
            if m:
                return _bug_state(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/regression/result", route)
            if m:
                return _regression_result(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)/regression", route)
            if m:
                return _assign_regression(handler, hub, int(m.group(1)))
            if route == "stations":
                return _create_station(handler, hub)
            if route == "stations/heartbeat":
                return _station_heartbeat(handler, hub, query)
            # ---- 工位会话 (V1) ------------------------------------------------
            if route == "workstation/login":
                return _ws_login(handler, hub)
            if route == "workstation/heartbeat":
                return _ws_heartbeat(handler, hub)
            if route == "workstation/logout":
                return _ws_logout(handler, hub)
            if route == "workstation/bind-code":
                return _ws_bind_code(handler, hub)
            if route == "workstation/agent/bind":
                return _ws_agent_bind(handler, hub)
            if route == "workstation/agent/heartbeat":
                return _ws_agent_heartbeat(handler, hub)
            if route == "workstation/agent/unbind":
                return _ws_agent_unbind(handler, hub)
            m = re.fullmatch(r"workstation/(\d+)/request", route)
            if m:
                return _ws_request(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"workstation/handover/(\d+)/(accept|reject|revoke)",
                             route)
            if m:
                return _ws_handover(handler, hub, int(m.group(1)), m.group(2))
            m = re.fullmatch(r"workstation/(\d+)/takeover-after-timeout", route)
            if m:
                return _ws_takeover_after_timeout(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"workstation/session/(\d+)/reclaim", route)
            if m:
                return _ws_reclaim(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"workstation/(\d+)/release", route)
            if m:
                return _ws_admin_release(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"workstation/(\d+)/takeover", route)
            if m:
                return _ws_admin_takeover(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"workstation/(\d+)/lock", route)
            if m:
                return _ws_admin_lock(handler, hub, int(m.group(1)))
            if route == "upload":
                return _upload(handler, hub, query)
            if route == "storage/purge":
                return _storage_purge(handler, hub)
            if route == "storage/exports":
                return _storage_exports(handler, hub, "POST")
            m = re.fullmatch(r"storage/recycle/([^/]+)/restore", route)
            if m:
                return _storage_restore(handler, hub, m.group(1))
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
            m = re.fullmatch(r"runs/([^/]+)/package", route)
            if m:
                return _package_run(handler, hub, m.group(1))
            m = re.fullmatch(r"runs/([^/]+)/reveal", route)
            if m:
                return _reveal_package(handler, hub, m.group(1))
            return _error(handler, 404, "not_found")

        if method in ("PUT", "DELETE"):
            if method == "DELETE" and re.fullmatch(r"reports/(\d+)", route):
                return _report_delete(handler, hub, principal,
                                      int(route.split("/")[1]))
            if method == "PUT" and route == "storage/policy":
                return _storage_policy(handler, hub, "PUT")
            m = re.fullmatch(r"runs/([^/]+)/evidence", route)
            if m and method == "PUT":
                return _run_evidence(handler, hub, m.group(1))
            m = re.fullmatch(r"bug-customers/(\d+)", route)
            if m and method == "PUT":
                return _save_bug_customer(handler, hub, int(m.group(1)))
            m = re.fullmatch(r"bugs/(\d+)", route)
            if m and method == "PUT":
                return _update_bug(handler, hub, int(m.group(1)))
            if m and method == "DELETE":
                return _delete_bug(handler, hub, int(m.group(1)))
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
                    return handler._json({"ok": True, "person": _person_brief(getter(rid))})
                fields = {}
                if "name" in body:
                    name = _text(body["name"], 60)
                    if not name:
                        raise ApiError(400, "name_required")
                    same = hub.store.station_by_name(name)
                    if same and int(same.get("id") or 0) != rid:
                        raise ApiError(409, "station_name_exists",
                                       "工位名「%s」已经被使用了，换一个名字" % name)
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
    except report_names.ReportError as exc:
        if not handler._testapi_body_read and _has_unread_body(handler, method):
            if not _drain_body(handler):
                handler.close_connection = True
        return _error(handler, exc.status, exc.code, exc.message)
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
