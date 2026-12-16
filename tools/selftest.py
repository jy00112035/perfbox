#!/usr/bin/env python3
"""End-to-end smoke test with a synthetic (mock) device.

Starts the local server, a mock agent and a viewer WebSocket client, then
verifies real-time fan-out, SQLite persistence, CSV export, scene markers,
control commands and spool acknowledgement. No adb or real device required.

    python tools/selftest.py
"""

import base64
import collections
import csv
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "agent"))
from common.ws import WSClient, _tls_context, client_target, http_base  # noqa: E402
from storage import Store  # noqa: E402
from logprobe import normalize  # noqa: E402
from logrun import RunLogCapture, RunLogManager, build_multipart, parse_line  # noqa: E402
from update import server_http_base  # noqa: E402
import gui  # noqa: E402
import testapi  # noqa: E402
import retention  # noqa: E402
import caseimport  # noqa: E402

# Filled in by main(): a fixed port let two concurrent selftest runs bind the
# same number on Windows (SO_REUSEADDR allows it) and silently answer each
# other's requests, which looked like lost samples after the restart step.
PORT = 0
TOKEN = "selftest"
BASE = ""
# 缺陷接口拒绝旧共享 token（403），自测用真实会话跑这部分。
AUTH = {"token": ""}


def api_auth(method, path, body=None):
    """Call an endpoint with the admin session bearer token."""
    return api(method, path, body,
               headers={"Authorization": "Bearer " + AUTH["token"]})


def pick_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def api(method, path, body=None, headers=None, raw=None, timeout=10):
    """Call /api/test/* with the token; 4xx is returned, not raised."""
    url = BASE + path + ("&" if "?" in path else "?") + "token=" + TOKEN
    hdrs = dict(headers or {})
    data = raw
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.getheaders()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def legacy_url(path):
    """Dashboard/agent endpoints now also require the shared token."""
    return BASE + path + ("&" if "?" in path else "?") + "token=" + TOKEN


def public(method, path, body=None, headers=None, timeout=15):
    """Call a no-auth endpoint (download page / station-account login)."""
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.getheaders()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def open_ws(url, wait=4.0):
    """Open a WSClient and return (handshake_ok, client) without closing it."""
    opened = []
    client = WSClient(url, on_open=lambda c: opened.append(True), timeout=2)
    threading.Thread(target=client.run, daemon=True).start()
    end = time.time() + wait
    while time.time() < end and not opened:
        time.sleep(0.05)
    return bool(opened and client.is_connected()), client


def ws_opens(url, wait=4.0):
    """True when the WSClient completes the handshake within `wait` seconds."""
    ok, client = open_ws(url, wait)
    client.stop()
    client._stop.set()
    return ok


def ws_closed(client, wait=4.0):
    """True when the peer (or client) dropped the connection within `wait`."""
    end = time.time() + wait
    while time.time() < end and client.is_connected():
        time.sleep(0.05)
    return not client.is_connected()


def multipart(field, filename, blob, boundary):
    return b"".join([
        ("--%s\r\n" % boundary).encode(),
        ('Content-Disposition: form-data; name="%s"; filename="%s"\r\n' %
         (field, filename)).encode(),
        b"Content-Type: video/mp4\r\n\r\n", blob, b"\r\n",
        ("--%s--\r\n" % boundary).encode(),
    ])


def upload_import(filename, blob, mode="skip", dry_run=True, digest=""):
    """POST one file to the P3 import endpoint (multipart, no dependencies)."""
    boundary = "----selftest" + hashlib.md5(blob).hexdigest()[:10]
    path = "/api/test/cases/import?" + urllib.parse.urlencode({
        "mode": mode, "dry_run": "1" if dry_run else "0",
        **({"digest": digest} if digest else {})})
    return api("POST", path, raw=multipart("file", filename, blob, boundary),
               headers={"Content-Type": "multipart/form-data; boundary=" + boundary})


def wait_health(timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(legacy_url("/api/health"), timeout=1) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def _post_multipart(path, body, ctype):
    """Raw multipart POST (the JSON api() helper cannot carry a file part)."""
    url = BASE + path + ("&" if "?" in path else "?") + "token=" + TOKEN
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read()


def _log_multipart(run_id, seg, pkg, blob, boundary="----perfboxselftest"):
    fields = {"pkg": pkg, "lines": "1",
              "started_at": "2026-11-16 10:00:00",
              "ended_at": "2026-11-16 10:15:00"}
    chunks = []
    for name, value in fields.items():
        chunks.append(("--%s\r\n" % boundary).encode())
        chunks.append(('Content-Disposition: form-data; name="%s"\r\n\r\n' % name).encode())
        chunks.append(value.encode() + b"\r\n")
    chunks.append(("--%s\r\n" % boundary).encode())
    chunks.append(('Content-Disposition: form-data; name="file"; filename="%s-%02d.log.gz"'
                   '\r\n' % (run_id, seg)).encode())
    chunks.append(b"Content-Type: application/gzip\r\n\r\n" + blob + b"\r\n")
    chunks.append(("--%s--\r\n" % boundary).encode())
    return b"".join(chunks), "multipart/form-data; boundary=" + boundary


def first_client_bytes(url, timeout=3.0):
    """What a WSClient sends to a dumb listener: proves which protocol it picks.

    ws://  -> the HTTP upgrade line; wss:// -> a TLS ClientHello (0x16 0x03).
    """
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    seen = {}
    ready = threading.Event()

    def serve():
        try:
            conn, _ = listener.accept()
            conn.settimeout(timeout)
            seen["data"] = conn.recv(64)
            conn.close()
        except OSError:
            pass
        finally:
            ready.set()

    threading.Thread(target=serve, daemon=True).start()
    client = WSClient(url % port, timeout=2)
    threading.Thread(target=client.run, daemon=True).start()
    try:
        ready.wait(timeout)
        return seen.get("data") or b""
    finally:
        client.stop()
        client._stop.set()
        listener.close()


AUTH_LOGIN = {}


def login_cookie_headers(extra_headers=None):
    """Set-Cookie values of one /api/auth/login call (both cookies, in order)."""
    body = json.dumps(AUTH_LOGIN).encode("utf-8")
    req = urllib.request.Request(
        BASE + "/api/auth/login?token=" + TOKEN, data=body, method="POST",
        headers={"Content-Type": "application/json", **(extra_headers or {})})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.headers.get_all("Set-Cookie") or []


def shared_navigation_check():
    """五个页面必须共用 sidebar.js 的同一份入口集，不允许页面各自写导航。"""
    static = ROOT / "server" / "static"
    source = (static / "sidebar.js").read_text(encoding="utf-8")
    match = re.search(r"var NAV = (\[.*?\n\s*\]);", source, re.S)
    if not match:
        return False, "sidebar.js 里找不到 NAV 定义"
    try:
        nav = json.loads(match.group(1))
    except ValueError as exc:
        return False, "NAV 不是合法 JSON：%s" % exc

    leaves = []
    for item in nav:
        if item.get("group"):
            leaves.extend(item["group"])
        elif not item.get("divider"):
            leaves.append(item)
    keys = [item["key"] for item in leaves]
    expected = ["home", "cases", "assign", "results", "bugs", "regressions",
                "stats", "reports", "stations", "pair", "download", "help",
                "accounts", "storage", "monitor"]
    if sorted(keys) != sorted(expected) or len(set(keys)) != len(keys):
        return False, "入口集不一致：%s" % keys

    expect_roles = {
        "admin": set(expected),
        "lead": set(expected) - {"stations", "accounts"},
        # 报错看板口径：全车间可见，测试员也能看首页与统计报表。
        "tester": {"home", "stats", "results", "bugs", "regressions", "reports",
                   "pair", "download", "help", "monitor"},
    }
    for role, want in expect_roles.items():
        perms = testapi._role_permissions(role)
        got = {item["key"] for item in leaves
               if not (item.get("roles") and role not in item["roles"])
               and (not item.get("perm") or perms.get(item["perm"]))}
        if got != want:
            return False, "%s 可见入口不一致：%s" % (role, sorted(got))

    pages = ("index.html", "test.html", "pair.html", "download.html",
             "help.html")
    for name in pages:
        html = (static / name).read_text(encoding="utf-8")
        if html.count("data-sidebar-nav") != 1:
            return False, "%s 的共享导航容器数量不对" % name
        if "/sidebar.js" not in html:
            return False, "%s 没有加载 sidebar.js" % name
        if "class=\"tab side-link" in html or "class=\"side-link" in html:
            return False, "%s 还留着写死的导航项" % name
        if not re.search(r"<nav[^>]*data-sidebar-nav[^>]*>\s*</nav>", html):
            return False, "%s 的导航容器不是空的" % name
    return True, "pages=%d admin=%d lead=%d tester=%d" % (
        len(pages), len(expect_roles["admin"]), len(expect_roles["lead"]),
        len(expect_roles["tester"]))


def check_bug_flow_migration():
    """老库增量迁移：补列 + stage 回填 + stage/state 巡检，不重建表。"""
    tmp = Path(tempfile.mkdtemp(prefix="perfbox-migrate-"))
    path = tmp / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE bugs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT, description TEXT, severity TEXT, state TEXT,
        source TEXT, run_id TEXT, case_id INTEGER, version_id INTEGER,
        project_id INTEGER, case_no_snapshot TEXT, case_title_snapshot TEXT,
        module_snapshot TEXT, reporter_person_id INTEGER,
        assignee_person_id INTEGER, client_uid TEXT, resolution TEXT,
        probability TEXT, probability_detail TEXT, environment TEXT,
        created_at REAL, updated_at REAL, closed_at REAL DEFAULT 0,
        deleted_at REAL DEFAULT 0, bug_no TEXT
    );
    """)
    conn.execute("INSERT INTO bugs(title,state,created_at,updated_at,closed_at,"
                 "deleted_at) VALUES('修复中','fixing',100,100,0,0)")
    conn.execute("INSERT INTO bugs(title,state,created_at,updated_at,closed_at,"
                 "deleted_at) VALUES('已关闭','closed',300,300,200,0)")
    conn.execute("INSERT INTO bugs(title,state,created_at,updated_at,closed_at,"
                 "deleted_at) VALUES('已拒绝','rejected',400,400,0,0)")
    conn.commit()
    conn.close()
    store = Store(path)
    rows = {r["title"]: dict(r) for r in store.db.execute(
        "SELECT * FROM bugs").fetchall()}
    ok = (rows["修复中"]["stage"] == "sent"
          and rows["已关闭"]["stage"] == "closed"
          and abs(float(rows["已关闭"]["stage_since"]) - 200) < 0.01
          and rows["已拒绝"]["stage"] == "review_rejected"
          and rows["修复中"]["state"] == "fixing")
    # stage 是真相：手工把 state 改脏后重启应被巡检改回。
    store.db.execute("UPDATE bugs SET stage='closed', state='fixing' "
                     "WHERE title='修复中'")
    store.db.commit()
    store.db.close()
    store2 = Store(path)
    fixed = store2.get_bug(rows["修复中"]["id"])
    ok = ok and fixed.get("state") == "closed"
    store2.db.close()
    return ok, "rows=%s" % rows


def check_error_board_migration():
    """老库增量迁移：errors.pkg/origin、sessions.err_capture、索引、一次性回填。"""
    tmp = Path(tempfile.mkdtemp(prefix="perfbox-errboard-"))
    path = tmp / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE sessions (
        id TEXT PRIMARY KEY, device TEXT, pkg TEXT, agent TEXT,
        started_at REAL, updated_at REAL, ended_at REAL
    );
    CREATE TABLE errors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL, device TEXT, agent TEXT,
        ts REAL NOT NULL, level TEXT, tag TEXT, pid INTEGER,
        fingerprint TEXT NOT NULL, message TEXT, stack TEXT, evidence TEXT,
        count INTEGER NOT NULL DEFAULT 1,
        rec_seq INTEGER NOT NULL, item_idx INTEGER NOT NULL,
        UNIQUE(session_id, device, rec_seq, item_idx)
    );
    """)
    conn.execute("INSERT INTO sessions(id,device,pkg,started_at,updated_at) "
                 "VALUES('s-legacy','dev','com.yd.game',100,100)")
    legacy_rows = [
        ("am_anr", "ANR in com.yd.game (com.yd.game/.Main)", "anr:own"),
        ("am_anr", "ANR in com.android.systemui", "anr:sys"),
        ("DEBUG", "FATAL EXCEPTION: main Process: com.other.app, PID: 7",
         "crash:other"),
        ("ActivityManager", "Force stopping com.x", "line:am"),
        ("Game", "game boom", "line:game"),
    ]
    for idx, (tag, msg, fp) in enumerate(legacy_rows):
        conn.execute(
            "INSERT INTO errors(session_id,device,agent,ts,level,tag,pid,"
            "fingerprint,message,stack,evidence,count,rec_seq,item_idx) "
            "VALUES('s-legacy','dev','a',100,?,?,0,?,?,'','',1,1,?)",
            ("E", tag, fp, msg, idx))
    conn.commit()
    conn.close()
    store = Store(path)
    got = {r["fingerprint"]: dict(r) for r in store.db.execute(
        "SELECT * FROM errors").fetchall()}
    blank = store.db.execute(
        "SELECT COUNT(*) FROM errors WHERE origin=''").fetchone()[0]
    cols = {r[1] for r in store.db.execute("PRAGMA table_info(errors)")}
    scols = {r[1] for r in store.db.execute("PRAGMA table_info(sessions)")}
    idx = {r[1] for r in store.db.execute("PRAGMA index_list('errors')")}
    ok = (blank == 0
          and {"pkg", "origin"} <= cols and "err_capture" in scols
          and {"idx_errors_ts", "idx_errors_pkg_ts"} <= idx
          and all(r["pkg"] == "com.yd.game" for r in got.values())
          and got["anr:own"]["origin"] == "app"
          and got["anr:sys"]["origin"] == "sys"
          and got["crash:other"]["origin"] == "app"
          and got["line:am"]["origin"] == "sys"
          and got["line:game"]["origin"] == "app")
    store.db.close()
    store2 = Store(path)   # 幂等：再开一次不应重复回填
    again = store2.db.execute(
        "SELECT COUNT(*) FROM errors WHERE origin=''").fetchone()[0]
    ok = ok and again == 0
    store2.db.close()
    return ok, "blank=%s idx=%s origins=%s" % (
        blank, sorted(idx), {k: v["origin"] for k, v in got.items()})


EB_PKG = "com.eb.game"


def _eb_day(offset):
    return time.strftime("%Y-%m-%d", time.localtime(time.time() + offset * 86400))


def check_error_board(db_path, tag, check):
    """报错看板：默认 E+ / 仅 W / 仅系统 / 全部、未采集、窗口、权限、导出。"""
    today = time.strftime("%Y-%m-%d")
    # 用 3 天前做隔离窗口：别的自测步骤都在今天写数据，避免混在一起算数。
    board_day = _eb_day(-3)
    yesterday = _eb_day(-4)
    old_day = _eb_day(-40)
    future_day = _eb_day(5)
    noon = time.mktime(time.strptime(board_day + " 10:00", "%Y-%m-%d %H:%M"))
    dev1, dev2 = "EB-DEV-1-" + tag, "EB-DEV-2-" + tag
    dev0 = "EB-DEV-X-" + tag
    s1, s2, s0 = "EB-S1-" + tag, "EB-S2-" + tag, "EB-S0-" + tag
    conn = sqlite3.connect(str(db_path))
    try:
        st1 = conn.execute(
            "INSERT INTO stations(name,device,status) VALUES(?,?, 'NORMAL')",
            ("看板工位一" + tag, dev1)).lastrowid
        st2 = conn.execute(
            "INSERT INTO stations(name,device,status) VALUES(?,?, 'NORMAL')",
            ("看板工位二" + tag, dev2)).lastrowid
        for rid, sid_, stid, dev, cap in (
                ("EB-RUN-1-" + tag, s1, st1, dev1, 1),
                ("EB-RUN-2-" + tag, s2, st2, dev2, 0)):
            conn.execute(
                "INSERT INTO runs(id,case_id,person_id,station_id,device,"
                "session_id,pkg,status,started_at,ended_at,version_id,kind) "
                "VALUES(?,0,0,?,?,?,?, 'pass', ?,?,0,'case')",
                (rid, stid, dev, sid_, EB_PKG, noon, noon))
            conn.execute(
                "INSERT INTO sessions(id,device,pkg,agent,started_at,updated_at,"
                "ended_at,case_run_id,err_capture) VALUES(?,?,?,?,?,?,?,?,?)",
                (sid_, dev, EB_PKG, "selftest", noon, noon, noon, rid, cap))
        conn.execute(
            "INSERT INTO sessions(id,device,pkg,agent,started_at,updated_at,"
            "ended_at,case_run_id,err_capture) VALUES(?,?,?,?,?,?,?,?,?)",
            (s0, dev0, EB_PKG, "selftest", noon, noon, noon, "", 1))
        seed = [
            (noon, "E", "Game", "java.lang.NullPointerException", "crash:eb1",
             2, s1, dev1, "app"),
            (noon, "E", "am_anr", "ANR in " + EB_PKG, "anr:eb1",
             3, s1, dev1, "app"),
            (noon, "E", "ActivityManager", "ANR in com.android.systemui",
             "line:sys1", 4, s1, dev1, "sys"),
            (noon, "W", "Game", "slow warning", "line:w1", 5, s1, dev1, "app"),
            (noon, "F", "DEBUG", "FATAL EXCEPTION: main Process: " + EB_PKG,
             "crash:eb2", 1, s1, dev1, "app"),
            (noon, "E", "Game", "    at android.os.Handler.dispatchMessage",
             "line:frame", 9, s1, dev1, "app"),
            (noon, "F", "AndroidRuntime",
             "FATAL EXCEPTION: main Process: com.other", "crash:sys1",
             7, s1, dev1, "sys"),
            (noon, "E", "Game", "unmatched station error", "line:s0",
             8, s0, dev0, "app"),
            (noon - 86400, "E", "Game", "yesterday error", "line:y1",
             6, s1, dev1, "app"),
            (noon - 40 * 86400, "E", "Game", "old error", "line:old",
             11, s1, dev1, "app"),
        ]
        for idx, (ts, lvl, tg, msg, fp, cnt, sid_, dev, origin) in enumerate(seed):
            conn.execute(
                "INSERT INTO errors(session_id,device,agent,ts,level,tag,pid,"
                "fingerprint,message,stack,evidence,count,rec_seq,item_idx,pkg,"
                "origin) VALUES(?,?,?,?,?,?,0,?,?,'','',?,?,?,?,?)",
                (sid_, dev, "selftest", ts, lvl, tg, fp, msg, cnt, idx, idx,
                 EB_PKG, origin))
        conn.commit()
    finally:
        conn.close()

    def board(**params):
        qs = {"date_from": board_day, "date_to": board_day}
        qs.update(params)
        url = "/api/test/errors/board?" + urllib.parse.urlencode(qs)
        st, _, body = api_auth("GET", url)
        return st, (json.loads(body) if body else {})

    def groups(group_by, **params):
        qs = {"date_from": board_day, "date_to": board_day,
              "group_by": group_by}
        qs.update(params)
        st, _, body = api_auth("GET", "/api/test/errors/groups?" +
                               urllib.parse.urlencode(qs))
        return st, (json.loads(body) if body else {})

    st, data = board()
    k = data.get("kpis") or {}
    check("error board default counts E+ and app only",
          st == 200 and k.get("total") == 14 and k.get("crash") == 3
          and k.get("anr") == 3 and k.get("sessions") == 2
          and k.get("stations") == 1 and k.get("fingerprints") == 4,
          "status=%s kpis=%s" % (st, k))
    win = data.get("window") or {}
    check("error board window follows the server --keep-days",
          win.get("keep_days") == 30 and win.get("min_date") == _eb_day(-29),
          "window=%s" % (win,))

    _, wdata = board(level="w")
    check("W level is filtered separately and not in the default total",
          (wdata.get("kpis") or {}).get("total") == 5
          and (wdata.get("kpis") or {}).get("crash") == 0,
          "kpis=%s" % (wdata.get("kpis"),))
    _, sysdata = board(origin="sys")
    check("system noise is hidden by default and visible on demand",
          (sysdata.get("kpis") or {}).get("total") == 11,
          "kpis=%s" % (sysdata.get("kpis"),))
    _, alldata = board(level="all", origin="all")
    check("all/all adds W and system rows back",
          (alldata.get("kpis") or {}).get("total") == 30
          and (alldata.get("kpis") or {}).get("crash") == 10,
          "kpis=%s" % (alldata.get("kpis"),))

    _, ydata = board(date_from=yesterday, date_to=yesterday)
    check("date range narrows the board to the chosen day",
          (ydata.get("kpis") or {}).get("total") == 6,
          "kpis=%s" % (ydata.get("kpis"),))
    st_old, olddata = board(date_from=old_day, date_to=old_day)
    check("dates before the retention window are clamped, not silently empty",
          st_old == 200 and olddata.get("window", {}).get("truncated") is True
          and (olddata.get("scope") or {}).get("date_from") == _eb_day(-29),
          "window=%s scope=%s" % (olddata.get("window"),
                                  olddata.get("scope")))
    _, futuredata = board(date_from=future_day, date_to=future_day)
    check("empty window returns zero and no coverage",
          (futuredata.get("kpis") or {}).get("total") == 0
          and not futuredata.get("coverage"),
          "kpis=%s cov=%s" % (futuredata.get("kpis"),
                              futuredata.get("coverage")))
    st_bad, _, badbody = api_auth(
        "GET", "/api/test/errors/board?date_from=2026-13-01&date_to=2026-12-16")
    check("invalid date is rejected with date_invalid",
          st_bad == 400 and b"date_invalid" in badbody,
          "status=%s body=%s" % (st_bad, badbody[:60]))

    _, stdata = board(station_id=st1)
    _, zdata = board(station_id=st2)
    cov = {int(c.get("station_id")): c for c in (stdata.get("coverage") or [])}
    check("station filter uses the run station and marks capture coverage",
          (stdata.get("kpis") or {}).get("total") == 6
          and cov.get(st2, {}).get("state") == "not_captured"
          and cov.get(st1, {}).get("state") == "captured",
          "station=%s cov=%s" % ((stdata.get("kpis") or {}).get("total"), cov))
    check("uncaptured station has no error rows and no fake zero",
          (zdata.get("kpis") or {}).get("total") == 0
          and (zdata.get("kpis") or {}).get("sessions") == 0,
          "kpis=%s" % (zdata.get("kpis"),))
    _, unm = board(station_id=0)
    check("sessions without a run roll up as unlinked station",
          (unm.get("kpis") or {}).get("total") == 8
          and (unm.get("unmatched") or {}).get("sessions") == 1,
          "kpis=%s unmatched=%s" % (unm.get("kpis"), unm.get("unmatched")))

    st_g, gdata = groups("fingerprint")
    check("fingerprint view aggregates within the same filters",
          st_g == 200 and gdata.get("total") == 4
          and sum(r.get("n") or 0 for r in (gdata.get("rows") or [])) == 14,
          "status=%s total=%s" % (st_g, gdata.get("total")))
    st_sp, spdata = groups("station_pkg")
    sp_rows = spdata.get("rows") or []
    uncap_rows = [r for r in sp_rows if r.get("state") == "not_captured"]
    check("station x pkg view shows uncaptured as its own row, not zero",
          st_sp == 200 and len(uncap_rows) == 1
          and uncap_rows[0].get("count") is None
          and uncap_rows[0].get("station_id") == st2,
          "status=%s rows=%s" % (st_sp, sp_rows))
    check("station x pkg row totals match the board total",
          sum(r.get("count") or 0 for r in sp_rows) == 14,
          "sum=%s" % sum(r.get("count") or 0 for r in sp_rows))
    _, sp1 = groups("station_pkg", station_id=st1)
    check("drill from station x pkg keeps the same number",
          (sp1.get("rows") or [{}])[0].get("count") == 6,
          "rows=%s" % (sp1.get("rows"),))

    st_fp, _, fpbody = api_auth(
        "GET", "/api/test/errors/fingerprint?" + urllib.parse.urlencode(
            {"fp": "anr:eb1", "date_from": board_day, "date_to": board_day}))
    fpdata = json.loads(fpbody) if fpbody else {}
    check("fingerprint drilldown lists sessions with their station",
          st_fp == 200 and len(fpdata.get("sessions") or []) == 1
          and (fpdata.get("sessions") or [{}])[0].get("station_id") == st1
          and (fpdata.get("sessions") or [{}])[0].get("n") == 3,
          "sessions=%s" % (fpdata.get("sessions"),))
    st_pkg, _, pkgbody = api_auth(
        "GET", "/api/test/errors/pkgs?date_from=%s&date_to=%s"
        % (board_day, board_day))
    pkgs = {p.get("pkg"): p.get("count") for p in
            (json.loads(pkgbody).get("pkgs") or [])}
    check("package dropdown lists packages with counts",
          st_pkg == 200 and pkgs.get(EB_PKG) == 39,
          "pkgs=%s" % (pkgs,))

    _, deep = board(station_id=st1, pkg=EB_PKG, kind="crash",
                    level="ef", origin="app")
    check("deep-link filters combine (station + pkg + kind + level + origin)",
          (deep.get("kpis") or {}).get("total") == 3,
          "kpis=%s" % (deep.get("kpis"),))

    _, _, csv_body = api_auth(
        "GET", "/api/test/errors/export?" + urllib.parse.urlencode(
            {"date_from": board_day, "date_to": board_day,
             "group_by": "fingerprint"}))
    text = csv_body.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(text)))
    total_csv = sum(int(r[5]) for r in rows[1:] if len(r) > 5 and r[5].isdigit())
    check("CSV export of the fingerprint view matches the board total",
          rows and rows[0][0] == "类型" and len(rows) - 1 == 4
          and total_csv == 14,
          "cols=%s rows=%s sum=%s" % (rows[0][:3] if rows else None,
                                      len(rows) - 1, total_csv))
    _, _, csv_sp = api_auth(
        "GET", "/api/test/errors/export?" + urllib.parse.urlencode(
            {"date_from": board_day, "date_to": board_day,
             "group_by": "station_pkg"}))
    sp_csv = list(csv.reader(io.StringIO(csv_sp.decode("utf-8-sig"))))
    sum_sp = sum(int(r[2]) for r in sp_csv[1:]
                 if len(r) > 2 and r[2].isdigit())
    check("CSV export of the station view matches the board total",
          sum_sp == 14 and any(r[1] == "未采集" for r in sp_csv[1:]),
          "sum=%s rows=%s" % (sum_sp, sp_csv[1:]))

    # tester 也能看全部工位：真实账号登录后调用同一接口。
    tuser = "ebtester" + tag
    tpass = "Eb-ts-" + tag
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("INSERT INTO persons(name,code,active,created_at) "
                     "VALUES(?,?,1,?)", ("看板测试员" + tag, "EBT" + tag,
                                         time.time()))
        pid = conn.execute("SELECT id FROM persons WHERE code=?",
                           ("EBT" + tag,)).fetchone()[0]
        conn.execute(
            "UPDATE persons SET username=?, password_hash=?, role='tester', "
            "must_change_password=0, session_version=1 WHERE id=?",
            (tuser, testapi.hash_password(tpass), pid))
        conn.commit()
    finally:
        conn.close()
    st_tlogin, _, tlogin = api(
        "POST", "/api/auth/login", {"username": tuser, "password": tpass})
    ttoken = (json.loads(tlogin) if tlogin else {}).get("token") or ""
    st_tb, _, tbody = api(
        "GET", "/api/test/errors/board?date_from=%s&date_to=%s"
        % (board_day, board_day),
        headers={"Authorization": "Bearer " + ttoken})
    tdata = json.loads(tbody) if tbody else {}
    check("tester sees every station on the error board (no person filter)",
          st_tlogin == 200 and bool(ttoken) and st_tb == 200
          and (tdata.get("kpis") or {}).get("total") == 14,
          "login=%s status=%s total=%s" % (st_tlogin, st_tb,
                                           (tdata.get("kpis") or {}).get("total")))

    # 写入侧：live 落库必须已经带 origin；开启采集的会话 err_capture=1。
    conn = sqlite3.connect(str(db_path))
    try:
        blank = conn.execute(
            "SELECT COUNT(*) FROM errors WHERE origin=''").fetchone()[0]
        captured = conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE device='MOCK-LOG' "
            "AND err_capture=1").fetchone()[0]
        pkg_rows = conn.execute(
            "SELECT COUNT(*) FROM errors WHERE pkg=? AND origin<>''",
            (EB_PKG,)).fetchone()[0]
    finally:
        conn.close()
    check("error rows written live always carry origin (no blank left)",
          blank == 0, "blank=%s" % blank)
    check("logcat-enabled session records err_capture=1",
          captured >= 1, "captured=%s" % captured)
    check("error rows keep the package captured at write time",
          pkg_rows == 10, "rows=%s" % pkg_rows)


def main():
    global PORT, TOKEN, BASE
    PORT = pick_port()
    TOKEN = "selftest-%d" % PORT  # unique per run: a stray server answers 401
    BASE = "http://127.0.0.1:%d" % PORT
    tmp = Path(tempfile.mkdtemp(prefix="perfbox-selftest-"))
    testapi.LOG_DIR = tmp / "logs"  # module-level default was server/logs
    db = tmp / "test.db"
    spool = tmp / "spool.jsonl"
    cfg = tmp / "agent.json"
    cfg.write_text(json.dumps({
        "server": "ws://127.0.0.1:%d/ws?role=agent&token=%s" % (PORT, TOKEN),
        "agent_id": "selftest-agent",
        "package": "com.example.game",
        "hz": 2,
        "spool_path": str(spool),
        "log_raw_path": str(tmp / "raw1.log"),
        "mock": True,
    }), encoding="utf-8")

    def pump(proc, sink):
        """Drain stdout in a thread: an unread PIPE fills up and then the
        server blocks inside log_message(), which looks like a hung request."""
        def run():
            try:
                for line in proc.stdout:
                    sink.append(line.rstrip("\n"))
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    server_log = collections.deque(maxlen=200)
    agent_log = collections.deque(maxlen=200)
    agent2_log = collections.deque(maxlen=200)

    def start_server():
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server" / "app.py"),
             "--host", "127.0.0.1", "--port", str(PORT), "--token", TOKEN, "--db", str(db),
             "--run-logcat-devices", "MOCK-LOG", "--log-days", "14", "--log-gb", "1"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env=dict(os.environ, PERFBOX_ARTIFACTS=str(tmp / "artifacts"),
                     PERFBOX_APKS=str(tmp / "apks"),
                     PERFBOX_EXPORTS=str(tmp / "exports"),
                     PERFBOX_RECYCLE=str(tmp / "recycle"),
                     PERFBOX_LOGS=str(tmp / "logs")))
        pump(proc, server_log)
        return proc

    if port_in_use(PORT):
        raise SystemExit("selftest: port %d is already taken; refusing to run "
                         "against a foreign server" % PORT)
    # 先建一个已知密码的管理员：缺陷接口只认真实会话，旧的共享 token 会被 403。
    admin_user, admin_pass = "selftest-admin", "Selftest-" + TOKEN
    seed_store = Store(str(db))
    seeded = testapi.bootstrap_admin(seed_store, admin_user, admin_pass, "自测管理员")
    if seeded.get("person_id"):
        seed_store.set_account(int(seeded["person_id"]),
                               {"must_change_password": 0, "session_version": 1})
    seed_store.db.close()
    server = start_server()
    agent = None
    agent2 = None
    viewer = None
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, bool(ok), detail))
        print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                              (" - " + detail) if detail else ""))

    try:
        mig_ok, mig_msg = check_bug_flow_migration()
        check("legacy DB gets bug flow columns and stage backfill", mig_ok, mig_msg)
        check("server health", wait_health())
        if not checks[-1][1]:
            return 1
        nav_ok, nav_detail = shared_navigation_check()
        check("web pages share one navigation source", nav_ok, nav_detail)
        st_login, _, login_body = api("POST", "/api/auth/login",
                                      {"username": admin_user, "password": admin_pass})
        AUTH["token"] = (json.loads(login_body) or {}).get("token") or ""
        check("admin session login for role-gated endpoints",
              st_login == 200 and bool(AUTH["token"]), "status=%s" % st_login)
        frame = normalize("at f123.a(Unknown Source:42)")
        check("fingerprint keeps obfuscated class names",
              frame != normalize("at f456.a(Unknown Source:42)") and ":<n>" in frame,
              frame)

        # --- 公网 HTTPS 最小集：wss/TLS、反代 cookie、日志脱敏 -----------------
        ws_host, ws_port, ws_path, ws_secure = client_target(
            "wss://perfbox.example.com/ws?role=agent&token=t")
        check("wss:// defaults to the TLS port",
              (ws_host, ws_port, ws_path, ws_secure)
              == ("perfbox.example.com", 443, "/ws?role=agent&token=t", True),
              "%s %s %s %s" % (ws_host, ws_port, ws_path, ws_secure))
        check("explicit port wins over the scheme default",
              client_target("wss://perfbox.example.com:8443/ws")[1] == 8443
              and client_target("ws://perfbox.example.com:8765/ws")[1] == 8765
              and client_target("ws://perfbox.example.com/ws")[1] == 80,
              "%s / %s / %s" % (client_target("wss://h:8443/ws")[1],
                                client_target("ws://h:8765/ws")[1],
                                client_target("ws://h/ws")[1]))
        tls_ctx = _tls_context()
        check("wss:// verifies certificates against the system CA",
              tls_ctx.verify_mode == ssl.CERT_REQUIRED and tls_ctx.check_hostname)
        plain_bytes = first_client_bytes("ws://127.0.0.1:%d/ws?role=viewer")
        tls_bytes = first_client_bytes("wss://127.0.0.1:%d/ws?role=viewer")
        check("ws:// still upgrades in plaintext, wss:// starts TLS",
              plain_bytes.startswith(b"GET /ws") and tls_bytes[:2] == b"\x16\x03",
              "plain=%r tls=%r" % (plain_bytes[:12], tls_bytes[:6]))
        check("http endpoints follow the ws scheme",
              http_base("ws://192.168.1.20:8765/ws?token=x")
              == "http://192.168.1.20:8765"
              and http_base("wss://perfbox.example.com/ws?token=x")
              == "https://perfbox.example.com"
              and http_base("wss://perfbox.example.com:8443/ws")
              == "https://perfbox.example.com:8443",
              http_base("wss://perfbox.example.com/ws?token=x"))
        check("agent update + GUI probes follow the ws scheme",
              server_http_base("wss://perfbox.example.com/ws?role=agent&token=t")
              == "https://perfbox.example.com"
              and gui.http_origin("perfbox.example.com", 443, True)
              == "https://perfbox.example.com:443"
              and gui.ws_url("perfbox.example.com", 443, "t", "viewer", True)
              == "wss://perfbox.example.com:443/ws?role=viewer&token=t"
              and gui.build_url("192.168.1.20", 8765, "perfbox")
              == "ws://192.168.1.20:8765/ws?role=agent&token=perfbox",
              gui.build_url("perfbox.example.com", 443, "t", True))
        gui_host, gui_port, _, gui_secure = gui.split_server(
            "wss://perfbox.example.com/ws?role=agent&token=t", 8765, "perfbox")
        _, _, _, gui_kept = gui.split_server("192.168.20.192:8765", 8765,
                                             "perfbox", True)
        check("GUI keeps a pasted wss scheme and its implicit port",
              (gui_host, gui_port, gui_secure) == ("perfbox.example.com", 443, True)
              and gui_kept,
              "%s:%s secure=%s kept=%s" % (gui_host, gui_port, gui_secure, gui_kept))
        log_cfg = {"server": "wss://perfbox.example.com/ws?role=agent&token=t"}
        log_mgr = RunLogManager(log_cfg, "adb", "DEV", tmp / "logspool", None)
        upload_base = log_mgr.upload_base
        log_mgr.shutdown()
        check("run-log segment uploads use https when the server is wss",
              upload_base == "https://perfbox.example.com", upload_base)
        # 内网 http 直连必须照旧能登录（cookie 不带 Secure），反代 https 才带。
        AUTH_LOGIN.update({"username": admin_user, "password": admin_pass})
        plain_cookies = login_cookie_headers()
        proxy_cookies = login_cookie_headers({"X-Forwarded-Proto": "https"})
        check("session + csrf cookies are Secure only over https",
              len(plain_cookies) == 2
              and not any("Secure" in c for c in plain_cookies)
              and all("Secure" in c for c in proxy_cookies)
              and any(c.startswith(testapi.SESSION_COOKIE + "=") for c in proxy_cookies)
              and any(c.startswith(testapi.CSRF_COOKIE + "=") for c in proxy_cookies),
              "plain=%s proxied=%s" % (plain_cookies, proxy_cookies))
        api("GET", "/api/health")
        time.sleep(0.3)
        leaked = [line for line in server_log if TOKEN in line]
        check("access log and startup banner never print the token",
              not leaked, "leaked=%s" % (leaked[:2],))
        config_kt = (ROOT / "apps" / "executor-app" / "app" / "src" / "main" / "java"
                     / "com" / "youdoo" / "perfbox" / "executor" / "Config.kt")
        kt = config_kt.read_text("utf-8")
        check("executor app fills https for a bare domain, http for a LAN IP",
              '"http://" else "https://"' in kt and "isLanHost" in kt,
              "Config.kt normaliseBase")
        recorder_cfg = (ROOT / "apps" / "recorder-app" / "app" / "src" / "main"
                        / "java" / "com" / "youdoo" / "perfbox" / "recorder"
                        / "AppConfig.kt").read_text("utf-8")
        executor_gradle = (ROOT / "apps" / "executor-app" / "app"
                           / "build.gradle.kts").read_text("utf-8")
        recorder_gradle = (ROOT / "apps" / "recorder-app" / "app"
                           / "build.gradle.kts").read_text("utf-8")
        check("both apps accept a build-time default server address",
              "DEFAULT_SERVER_BASE" in kt and "DEFAULT_SERVER_BASE" in recorder_cfg
              and 'buildConfigField("String", "DEFAULT_SERVER_BASE"' in executor_gradle
              and 'buildConfigField("String", "DEFAULT_SERVER_BASE"' in recorder_gradle
              and "PERFBOX_SERVER_BASE" in executor_gradle
              and "PERFBOX_SERVER_BASE" in recorder_gradle,
              "executor+recorder gradle/Config")
        setup_kt = (ROOT / "apps" / "executor-app" / "app" / "src" / "main"
                    / "java" / "com" / "youdoo" / "perfbox" / "executor"
                    / "SetupActivity.kt").read_text("utf-8")
        recorder_main = (ROOT / "apps" / "recorder-app" / "app" / "src" / "main"
                         / "java" / "com" / "youdoo" / "perfbox" / "recorder"
                         / "MainActivity.kt").read_text("utf-8")
        gui_src = (ROOT / "agent" / "gui.py").read_text("utf-8")
        check("all three endpoints expose station-account login and no pairing UI",
              "def device_login" in gui_src and "Api.deviceLogin(" in setup_kt
              and "fun deviceAccountLogin(" in recorder_main
              and "def pair_device" not in gui_src
              and "Api.pair(" not in setup_kt
              and "fun pairDevice(" not in recorder_main
              and "tokenInput" not in setup_kt
              and "tokenEdit" not in recorder_main,
              "gui=%s/%s executor=%s/%s recorder=%s/%s" %
              ("def device_login" in gui_src,
               "def pair_device" not in gui_src,
               "Api.deviceLogin(" in setup_kt, "Api.pair(" not in setup_kt,
               "fun deviceAccountLogin(" in recorder_main,
               "fun pairDevice(" not in recorder_main))

        # --- retention: old time-series rows go, session metadata stays ---
        ret = Store(str(tmp / "retention.db"))
        now = time.time()
        old_ts, new_ts = now - 40 * 86400, now - 3600
        ret.create_session("old-sess", "DEV-A")
        ret.create_session("new-sess", "DEV-A")
        for sid, ts in (("old-sess", old_ts), ("new-sess", new_ts)):
            for seq in (1, 2):
                ret.insert_sample({"session": sid, "device": "DEV-A", "ts": ts + seq,
                                   "seq": seq, "metrics": {"fps": 60}})
            ret.add_event(sid, ts + 1, "开局", "DEV-A")
            ret.insert_errors(sid, "DEV-A", "a", 1,
                              [{"ts": ts, "msg": sid, "fp": "fp-" + sid, "level": "E"}])
        deleted = ret.purge_older_than(30)
        count = lambda sid: sum(  # noqa: E731
            ret.db.execute("SELECT COUNT(*) FROM %s WHERE session_id=?" % t,
                           (sid,)).fetchone()[0] for t in ("samples", "errors", "events"))
        old_left, new_left = count("old-sess"), count("new-sess")
        sessions_left = ret.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        ret.vacuum()
        ret.db.close()
        check("retention purges old rows, keeps sessions",
              deleted == 4 and old_left == 0 and new_left == 4 and sessions_left == 2,
              "deleted=%d old=%d new=%d sessions=%d" %
              (deleted, old_left, new_left, sessions_left))

        messages = []
        viewer = WSClient("ws://127.0.0.1:%d/ws?role=viewer&token=%s" % (PORT, TOKEN),
                          on_message=lambda c, m: messages.append(m))
        threading.Thread(target=viewer.run, daemon=True).start()
        end = time.time() + 5
        while time.time() < end and not viewer.is_connected():
            time.sleep(0.1)
        check("viewer websocket", viewer.is_connected())

        agent = subprocess.Popen(
            [sys.executable, str(ROOT / "agent" / "agent.py"),
             "--config", str(cfg), "--mock"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        pump(agent, agent_log)

        end = time.time() + 15
        while time.time() < end:
            if sum(1 for m in messages if m.get("type") == "sample") >= 6:
                break
            time.sleep(0.3)
        samples = [m for m in messages if m.get("type") == "sample"]
        check("real-time fan-out (>=6 samples)", len(samples) >= 6, "got %d" % len(samples))

        # A marker belongs to a device session, so send it only once the agent
        # is connected instead of at viewer-connect time.
        viewer.send_json({"type": "command", "cmd": "tag", "label": "selftest-mark"})
        end = time.time() + 3
        while time.time() < end and not any(
                m.get("type") == "event" and m.get("label") == "selftest-mark"
                for m in messages):
            time.sleep(0.1)

        snap = next((m for m in messages if m.get("type") == "snapshot"), None)
        check("snapshot on viewer connect", snap is not None)
        check("agent status broadcast",
              any(m.get("type") == "status" and m.get("agent_online") for m in messages))
        check("scene marker routed to viewers",
              any(m.get("type") == "event" and m.get("label") == "selftest-mark" for m in messages))

        fps_values = [m["metrics"]["fps"] for m in samples if m["metrics"].get("fps") is not None]
        check("metrics populated", len(fps_values) >= 5 and all(v > 0 for v in fps_values),
              "fps=%s" % fps_values[:3])

        # The mock log probe fires one synthetic crash plus periodic errors.
        end = time.time() + 6
        while time.time() < end and not sum(
                len(m.get("items") or []) for m in messages if m.get("type") == "errors") >= 5:
            time.sleep(0.2)
        err_items = [i for m in messages if m.get("type") == "errors"
                     for i in (m.get("items") or [])]
        check("logcat errors fan out to viewers", len(err_items) >= 5,
              "%d items" % len(err_items))
        exc_items = [i for i in err_items if i.get("tag") == "Lobby:LobbyRepository"]
        check("ordinary exception keeps its stack",
              any("com.example.game.Net.get" in str(i.get("stack") or "")
                  for i in exc_items),
              "%d lobby items" % len(exc_items))
        check("stack frames are not separate errors",
              not any(str(i.get("msg") or "").lstrip().startswith("at ")
                      for i in err_items))

        time.sleep(0.6)
        acked_spool_empty = not spool.exists() or not spool.read_text(encoding="utf-8").strip()
        check("spool drained by server ack", acked_spool_empty)

        with urllib.request.urlopen(legacy_url("/api/sessions"), timeout=3) as resp:
            sessions = json.load(resp)["sessions"]
        check("session persisted", len(sessions) >= 1 and sessions[0]["n"] >= 5,
              "rows=%s" % (sessions[0]["n"] if sessions else 0))

        with urllib.request.urlopen(legacy_url("/api/csv?session=" + sessions[0]["id"]), timeout=3) as resp:
            csv_text = resp.read().decode("utf-8-sig")
        rows = [l for l in csv_text.strip().splitlines() if l]
        check("csv export", len(rows) >= 6 and rows[0].startswith("time,ts_ms")
              and "psi_full_avg10" in rows[0] and "java_heap_mb" in rows[0],
              "%d lines" % len(rows))

        with urllib.request.urlopen(legacy_url("/api/errors?session=" + sessions[0]["id"]),
                                    timeout=3) as resp:
            errdata = json.load(resp)
        check("error summary clusters by fingerprint",
              errdata.get("total", 0) >= 5 and
              any(str(s.get("fingerprint", "")).startswith("crash:")
                  for s in errdata.get("summary", [])),
              "total=%s clusters=%d" % (errdata.get("total"),
                                         len(errdata.get("summary", []))))
        check("error summary includes generic exception cluster",
              any(str(s.get("fingerprint", "")).startswith("exc:")
                  for s in errdata.get("summary", [])))

        with urllib.request.urlopen(legacy_url("/api/version"), timeout=3) as resp:
            ver = json.load(resp)
        check("update version endpoint", len(str(ver.get("hash") or "")) == 12,
              str(ver))
        with urllib.request.urlopen(legacy_url("/api/update"), timeout=10) as resp:
            zipdata = resp.read()
        znames = zipfile.ZipFile(io.BytesIO(zipdata)).namelist()
        check("update payload carries agent code",
              zipdata[:2] == b"PK" and "agent/agent.py" in znames
              and "agent/logprobe.py" in znames and "common/version.py" in znames,
              "%d files" % len(znames))

        with urllib.request.urlopen(BASE + "/", timeout=3) as resp:
            html = resp.read().decode("utf-8")
        check("dashboard served", "PerfBox" in html and "app.js" in html)

        # ---- stage 1 test platform ----------------------------------------
        try:
            urllib.request.urlopen(BASE + "/api/test/bootstrap", timeout=3)
            no_token = 0
        except urllib.error.HTTPError as exc:
            no_token = exc.code
        st, _, body = api("GET", "/api/test/bootstrap")
        boot = json.loads(body)
        check("test bootstrap and token gate",
              st == 200 and no_token == 401
              and {"persons", "stations", "server_time", "projects", "versions"} <= set(boot),
              "status=%s no_token=%s" % (st, no_token))

        # Shared-token endpoints must never echo account state. The recorder
        # App additionally reads only the first 4096 chars, so the bootstrap
        # payload has to stay below that or its JSON gets truncated.
        SECRET_PERSON_KEYS = {"password_hash", "password_updated_at",
                              "session_version", "failed_logins", "locked_until"}
        check("test bootstrap persons carry no account secrets",
              not any(SECRET_PERSON_KEYS & set(p) for p in boot.get("persons") or []),
              "%d persons" % len(boot.get("persons") or []))
        st_pp, _, pp_body = api("GET", "/api/test/persons")
        pp = json.loads(pp_body).get("persons") or []
        check("test persons list carries no account secrets",
              st_pp == 200 and not any(SECRET_PERSON_KEYS & set(p) for p in pp),
              "status=%s persons=%d" % (st_pp, len(pp)))
        check("test bootstrap fits recorder client's 4096-char read cap",
              len(body) < 4096, "chars=%d" % len(body))

        projects = boot.get("projects") or []
        versions = boot.get("versions") or []
        pid0 = projects[0].get("id") if projects else 0
        base_ver = next((v for v in versions if v.get("kind") == "baseline"), {})
        first_ver = next((v for v in versions if v.get("name") == "v1.0"), {})
        check("test seed project, baseline and v1.0",
              bool(projects) and projects[0].get("name") == "体感游戏 A"
              and base_ver.get("name") == "基线" and bool(base_ver.get("id"))
              and bool(first_ver.get("id"))
              and first_ver.get("project_id") == pid0,
              "projects=%s versions=%s" % (projects, versions))

        legacy = Store(str(tmp / "legacy.db"))
        legacy.db.execute(
            "INSERT INTO cases(suite,title,precondition,steps,expected,priority,enabled,"
            "created_at,updated_at) VALUES('旧套件','旧用例','','[]','',2,1,0,0)")
        legacy.db.commit()
        legacy.db.close()
        legacy = Store(str(tmp / "legacy.db"))
        legacy_row = legacy.db.execute(
            "SELECT project_id, version_id, owner_kind FROM cases").fetchone()
        legacy_base = legacy.baseline_version_id()
        legacy.db.close()
        check("legacy cases backfilled into the first baseline",
              legacy_row[0] == pid0 and legacy_row[1] == legacy_base
              and legacy_row[2] == "baseline",
              "row=%s baseline=%s" % (tuple(legacy_row), legacy_base))

        tag = str(int(time.time() * 1000))[-6:]
        st, _, body = api("POST", "/api/test/cases", {
            "suite": "自测套件", "title": "自测用例 " + tag,
            "precondition": "已登录", "steps": ["启动应用", "观察首帧"],
            "expected": "无卡顿", "priority": 1})
        cid = json.loads(body).get("id")
        st_list, _, list_body = api("GET", "/api/test/cases?q=" + tag)
        st_upd, _, upd_body = api("PUT", "/api/test/cases/%s" % cid,
                                  {"title": "改名 " + tag, "steps": ["启动", "滑动"]})
        st_del, _, _ = api("DELETE", "/api/test/cases/%s" % cid)
        _, _, gone_body = api("GET", "/api/test/cases?enabled=1&q=" + tag)
        api("PUT", "/api/test/cases/%s" % cid, {"enabled": 1})  # back for the run below
        check("test case CRUD",
              st == 201 and st_list == 200 and json.loads(list_body)["total"] == 1
              and st_upd == 200 and json.loads(upd_body)["case"]["title"].startswith("改名")
              and st_del == 200 and json.loads(gone_body)["total"] == 0,
              "create=%s list=%s update=%s delete=%s" % (st, st_list, st_upd, st_del))

        st_view, _, view_body = api("GET", "/api/test/cases/%s" % cid)
        view = json.loads(view_body).get("case") or {}
        st_view_bad, _, _ = api("GET", "/api/test/cases/99999999")
        check("case detail returns every field for the result page",
              st_view == 200 and view.get("id") == cid
              and view.get("precondition") == "已登录"
              and view.get("steps") == ["启动", "滑动"]
              and view.get("priority") == 1
              and st_view_bad == 404,
              "status=%s bad=%s keys=%s" % (st_view, st_view_bad, len(view)))

        # ---- 缺陷新字段：出现概率 / 具体次数 / 测试环境 -------------------
        st_bug, _, bug_body = api_auth("POST", "/api/test/bugs", {
            "title": "概率字段自测 " + tag, "severity": "major",
            "probability": "always", "probability_detail": "10 次中 3 次",
            "environment": "Pixel 8 / Android 14 / com.example.game 1.2.3",
            "case_id": cid})
        bug = json.loads(bug_body).get("bug") or {}
        check("bug create stores probability/detail/environment",
              st_bug == 201 and bug.get("probability") == "always"
              and bug.get("probability_detail") == "10 次中 3 次"
              and bug.get("environment", "").startswith("Pixel 8"),
              "status=%s probability=%r" % (st_bug, bug.get("probability")))

        st_bad_prob, _, bad_prob_body = api_auth("POST", "/api/test/bugs", {
            "title": "非法概率 " + tag, "probability": "sometimes"})
        check("bug create rejects an unknown probability with 400",
              st_bad_prob == 400
              and json.loads(bad_prob_body).get("error") == "probability_invalid",
              "status=%s body=%s" % (st_bad_prob, bad_prob_body[:80]))

        st_long, _, long_body = api_auth("POST", "/api/test/bugs", {
            "title": "超长字段 " + tag, "probability": "rare",
            "probability_detail": "x" * 250, "environment": "y" * 600})
        long_bug = json.loads(long_body).get("bug") or {}
        check("bug fields truncate at 200/500 chars",
              st_long == 201 and len(long_bug.get("probability_detail") or "") == 200
              and len(long_bug.get("environment") or "") == 500,
              "detail=%d env=%d" % (len(long_bug.get("probability_detail") or ""),
                                    len(long_bug.get("environment") or "")))

        _, _, filtered_body = api_auth("GET", "/api/test/bugs?probability=always")
        filtered = json.loads(filtered_body)
        check("bug list filters by probability and returns the new fields",
              (filtered.get("total") or 0) >= 1
              and any(b.get("id") == bug.get("id") and b.get("probability") == "always"
                      for b in filtered.get("bugs") or [])
              and any(p.get("value") == "always"
                      for p in filtered.get("probabilities") or []),
              "total=%s" % filtered.get("total"))

        st_prob_bad_list, _, prob_bad_list = api_auth(
            "GET", "/api/test/bugs?probability=bogus")
        check("bug list rejects an unknown probability filter",
              st_prob_bad_list == 400
              and json.loads(prob_bad_list).get("error") == "probability_invalid",
              "status=%s" % st_prob_bad_list)
        st_upd_prob, _, upd_prob_body = api_auth(
            "PUT", "/api/test/bugs/%s" % bug.get("id"),
            {"probability": "high", "probability_detail": "5 次中 4 次",
             "environment": "Mi 11 / Android 12"})
        upd_bug = json.loads(upd_prob_body).get("bug") or {}
        st_detail, _, detail_body = api_auth("GET", "/api/test/bugs/%s" % bug.get("id"))
        detail_bug = json.loads(detail_body).get("bug") or {}
        check("bug update + detail round-trip the three new fields",
              st_upd_prob == 200 and st_detail == 200
              and detail_bug.get("probability") == "high"
              and detail_bug.get("probability_detail") == "5 次中 4 次"
              and detail_bug.get("environment") == "Mi 11 / Android 12"
              and any(p.get("value") == "once"
                      for p in json.loads(detail_body).get("probabilities") or []),
              "update=%s detail=%s" % (st_upd_prob, st_detail))

        st_upd_bad, _, _ = api_auth("PUT", "/api/test/bugs/%s" % bug.get("id"),
                                   {"probability": "often"})
        check("bug update rejects an unknown probability",
              st_upd_bad == 400, "status=%s" % st_upd_bad)

        # 缺陷清单导出：当前筛选（这里用唯一标题）→ xlsx，且不受列表分页影响。
        exp_query = urllib.parse.urlencode({"q": "概率字段自测 " + tag})
        st_exp, exp_headers, exp_body = api_auth(
            "GET", "/api/test/bugs/export?" + exp_query)
        exp_rows = []
        if st_exp == 200:
            try:
                exp_rows, _ = caseimport._read_xlsx(exp_body)
            except Exception:
                exp_rows = []
        exp_header = exp_rows[0] if exp_rows else []
        exp_col = {name: i for i, name in enumerate(exp_header)}
        exp_data = exp_rows[1:] if len(exp_rows) > 1 else []
        exp_bug_idx = exp_col.get("缺陷编号")
        exp_row = next((r for r in exp_data
                        if exp_bug_idx is not None and exp_bug_idx < len(r)
                        and r[exp_bug_idx] == bug.get("bug_no")), [])
        check("bug export returns a filtered xlsx with Chinese labels",
              st_exp == 200
              and "spreadsheetml.sheet" in (exp_headers.get("Content-Type") or "")
              and exp_body[:2] == b"PK"
              and exp_col.get("缺陷编号") is not None
              and bool(exp_row)
              and exp_row[exp_col["严重程度"]] == "一般"
              and exp_row[exp_col["出现概率"]] == "高概率"
              and exp_row[exp_col["标题"]] == "概率字段自测 " + tag,
              "status=%s rows=%s" % (st_exp, len(exp_data)))

        st_exp_bad, _, exp_bad_body = api_auth(
            "GET", "/api/test/bugs/export?severity=bogus")
        check("bug export rejects an unknown severity filter",
              st_exp_bad == 400
              and json.loads(exp_bad_body).get("error") == "severity_invalid",
              "status=%s" % st_exp_bad)

        _, _, scoped_body = api("GET", "/api/test/cases?q=%s&version_id=%s" %
                                (tag, base_ver.get("id")))
        scoped = (json.loads(scoped_body).get("cases") or [{}])[0]
        _, _, empty_body = api("GET", "/api/test/cases?version_id=%s" % first_ver.get("id"))
        check("test cases carry project/version; other versions stay empty",
              scoped.get("project_id") == pid0
              and scoped.get("version_id") == base_ver.get("id")
              and scoped.get("owner_kind") == "baseline"
              and json.loads(empty_body).get("total") == 0,
              "version=%s v1.0=%s" % (scoped.get("version_id"),
                                      json.loads(empty_body).get("total")))
        _, _, proj_body = api("GET", "/api/test/projects")
        _, _, ver_body = api("GET", "/api/test/versions?project_id=%s" % pid0)
        check("test project/version endpoints",
              json.loads(proj_body).get("projects")
              and len(json.loads(ver_body).get("versions") or []) >= 2,
              "versions=%s" % len(json.loads(ver_body).get("versions") or []))

        # ---- P5: project / version management --------------------------
        st_proj, _, proj_new = api("POST", "/api/test/projects",
                                   {"name": "自测项目-" + tag})
        created_proj = json.loads(proj_new)
        new_pid = (created_proj.get("project") or {}).get("id")
        new_base = created_proj.get("baseline") or {}
        new_first = created_proj.get("version") or {}
        _, _, all_proj_body = api("GET", "/api/test/projects?all=1")
        proj_row = next((p for p in json.loads(all_proj_body).get("projects", [])
                         if p.get("id") == new_pid), {})
        check("project management: new project seeds baseline and v1.0",
              st_proj == 201 and bool(new_pid)
              and new_base.get("kind") == "baseline"
              and new_first.get("name") == "v1.0"
              and proj_row.get("version_count") == 2
              and proj_row.get("case_count") == 0,
              "id=%s versions=%s cases=%s" % (new_pid, proj_row.get("version_count"),
                                              proj_row.get("case_count")))

        st_ren, _, ren_body = api("PUT", "/api/test/projects/%s" % new_pid,
                                  {"name": "自测项目改名-" + tag})
        st_off, _, off_body = api("PUT", "/api/test/projects/%s" % new_pid,
                                  {"active": 0})
        _, _, boot2_body = api("GET", "/api/test/bootstrap")
        boot_pids = [p["id"] for p in json.loads(boot2_body).get("projects", [])]
        _, _, all2_body = api("GET", "/api/test/projects?all=1")
        row2 = next((p for p in json.loads(all2_body).get("projects", [])
                     if p.get("id") == new_pid), {})
        check("project management: rename and disable keep history addressable",
              st_ren == 200 and st_off == 200
              and (json.loads(ren_body).get("project") or {}).get("name") ==
              "自测项目改名-" + tag
              and new_pid not in boot_pids and row2.get("active") == 0,
              "rename=%s off=%s in_boot=%s" % (st_ren, st_off, new_pid in boot_pids))

        st_nv, _, nv_body = api("POST", "/api/test/versions", {
            "project_id": new_pid, "name": "v1.1-" + tag, "case_ids": []})
        new_ver = json.loads(nv_body)
        st_arch_v, _, arch_v_body = api(
            "PUT", "/api/test/versions/%s" % new_ver.get("id"), {"state": "archived"})
        st_arch_base, _, arch_base_body = api(
            "PUT", "/api/test/versions/%s" % new_base.get("id"), {"state": "archived"})
        _, _, pv_body = api("GET", "/api/test/projects/%s/versions" % new_pid)
        pv_versions = json.loads(pv_body).get("versions") or []
        archived_row = next((v for v in pv_versions
                             if v.get("id") == new_ver.get("id")), {})
        check("project management: version create/archive; baseline protected",
              st_nv == 201 and new_ver.get("id")
              and st_arch_v == 200 and archived_row.get("state") == "archived"
              and st_arch_base == 400
              and json.loads(arch_base_body).get("error") == "baseline_not_archivable",
              "create=%s archive=%s baseline=%s" %
              (st_nv, st_arch_v, st_arch_base))

        st, _, body = api("POST", "/api/test/persons", {"name": "自测张三-" + tag, "code": "ST"})
        pid = json.loads(body).get("id")
        created_keys = set((json.loads(body) or {}).get("person") or {})
        check("test person create response carries no account secrets",
              not (SECRET_PERSON_KEYS & created_keys),
              "keys=%s" % sorted(created_keys))
        _, _, boot_person_body = api("GET", "/api/test/bootstrap")
        check("test bootstrap still fits recorder cap after person create",
              len(boot_person_body) < 4096, "chars=%d" % len(boot_person_body))
        st_pu, _, pu_body = api("PUT", "/api/test/persons/%s" % pid, {"code": "ST2"})
        updated_keys = set((json.loads(pu_body) or {}).get("person") or {})
        check("test person update response carries no account secrets",
              st_pu == 200 and not (SECRET_PERSON_KEYS & updated_keys),
              "status=%s keys=%s" % (st_pu, sorted(updated_keys)))

        # 基线再补两条带三级模块/类型的用例，供 P2 版本内维护断言使用
        st_b, _, b_body = api("POST", "/api/test/cases", {
            "suite": "自测套件", "title": "自测性能 " + tag,
            "case_type": "性能", "module_l1": "冷启动",
            "module_l2": "应用启动", "module_l3": "首帧",
            "steps": ["冷启"], "priority": 1})
        bid = json.loads(b_body).get("id")
        st_c, _, c_body = api("POST", "/api/test/cases", {
            "suite": "自测套件", "title": "自测功能 " + tag,
            "case_type": "功能", "module_l1": "冷启动",
            "module_l2": "登录", "module_l3": "",
            "steps": ["登录"], "priority": 2})
        cid2 = json.loads(c_body).get("id")
        st_d, _, d_body = api("POST", "/api/test/cases", {
            "suite": "自测套件", "title": "版本内覆盖 " + tag,
            "case_type": "功能", "module_l1": "冷启动",
            "module_l2": "账号", "module_l3": "",
            "steps": ["登录"], "priority": 2})
        cov_id = json.loads(d_body).get("id")
        check("P2 extra baseline rows carry module/type",
              st_b == 201 and st_c == 201 and st_d == 201
              and bool(bid) and bool(cid2) and bool(cov_id),
              "b=%s c=%s d=%s" % (bid, cid2, cov_id))

        # ---- P2: version pull / tree / in-version maintenance ------------
        st_ver, _, ver_new = api("POST", "/api/test/versions", {
            "project_id": pid0, "name": "自测版本-" + tag, "case_ids": [cid, cov_id]})
        ver_json = json.loads(ver_new)
        avid = ver_json.get("id") or 0
        new_diff = ver_json.get("diff") or {}
        check("P2 create version from selected baseline rows",
              st_ver == 201 and bool(avid) and new_diff.get("pulled") == 2
              and new_diff.get("case_count") == 2,
              "status=%s version=%s diff=%s" % (st_ver, avid, new_diff))

        _, _, unpulled_body = api("GET", "/api/test/versions/%s/unpulled" % avid)
        unpulled = json.loads(unpulled_body)
        unpulled_ids = [i["id"] for i in unpulled.get("items") or []]
        other_id = bid if bid in unpulled_ids else (unpulled_ids[0] if unpulled_ids else 0)
        st_app, _, app_body = api("POST", "/api/test/versions/%s/append" % avid,
                                  {"case_ids": [other_id]})
        diff_app = json.loads(app_body).get("diff") or {}
        check("P2 unpulled list, append and four counters",
              len(unpulled_ids) >= 2 and st_app == 200
              and json.loads(app_body).get("pulled") == 1
              and diff_app.get("case_count") == 3
              and diff_app.get("diff_total") == 0
              and diff_app.get("unpulled") == diff_app.get("baseline_total") - 3,
              "unpulled=%s diff=%s" % (len(unpulled_ids), diff_app))

        _, _, tree_body = api("GET", "/api/test/cases/tree?version_id=%s&enabled=1" % avid)
        tree = json.loads(tree_body)
        _, _, types_body = api("GET", "/api/test/cases/types?version_id=%s&enabled=1" % avid)
        types = json.loads(types_body)
        tree_nodes = tree.get("tree") or []
        cold = next((n for n in tree_nodes
                     if (n.get("path") or [""])[0] == "冷启动"), {})
        unc = next((n for n in tree_nodes
                    if (n.get("path") or [""])[0] == "未分类"), {})
        _, _, filtered_body = api(
            "GET", "/api/test/cases?version_id=%s&enabled=1&nodes=%s"
            % (avid, urllib.parse.quote(json.dumps([["冷启动", "", ""]]))))
        _, _, unc_body = api(
            "GET", "/api/test/cases?version_id=%s&enabled=1&nodes=%s"
            % (avid, urllib.parse.quote(json.dumps([["未分类", "", ""]]))))
        check("P2 module tree, type counts and AND-ed filter",
              tree.get("total") == 3 and types.get("total") == 3
              and cold.get("count") == 2 and unc.get("count") == 1
              and sum(t["count"] for t in types.get("types") or []
                      if t["key"] != "all") == 3
              and json.loads(filtered_body).get("total") == cold.get("count")
              and json.loads(unc_body).get("total") == unc.get("count"),
              "tree=%s types=%s cold=%s unc=%s filtered=%s"
              % (tree.get("total"), types.get("total"), cold.get("count"),
                 unc.get("count"), json.loads(filtered_body).get("total")))

        st_vedit, _, vedit = api("PUT", "/api/test/cases/%s" % cov_id,
                                 {"version_id": avid, "title": "版本内改名 " + tag,
                                  "steps": ["启动"]})
        ver_edit = json.loads(vedit)
        _, _, base_after = api("GET", "/api/test/cases?version_id=%s&q=%s" %
                               (base_ver.get("id"), tag))
        base_rows = json.loads(base_after).get("cases") or []
        base_cov = next((c for c in base_rows if c.get("id") == cov_id), {})
        _, _, vdiff_body = api("GET", "/api/test/versions/%s/diff" % avid)
        vdiff = json.loads(vdiff_body)
        check("P2 in-version edit copies the row, baseline untouched",
              st_vedit == 200
              and (ver_edit.get("result") or {}).get("owner_kind") == "version"
              and (ver_edit.get("case") or {}).get("id") != cov_id
              and base_cov.get("title") == "版本内覆盖 " + tag
              and vdiff.get("modified") == 1 and vdiff.get("case_count") == 3,
              "edit=%s baseline=%s diff=%s" %
              (st_vedit, base_cov.get("title"), vdiff))

        _, _, impact_body = api("GET", "/api/test/cases/%s/impact" % other_id)
        affected = json.loads(impact_body).get("versions") or []
        check("P2 baseline edit impact lists inheriting versions",
              any(v.get("id") == avid for v in affected),
              "affected=%s" % affected)

        _, _, drop_body = api("DELETE", "/api/test/cases/%s?version_id=%s" % (other_id, avid))
        st_bad_drop, _, _ = api("DELETE", "/api/test/cases/%s?version_id=%s"
                                % (cid2, avid))
        _, _, d_body = api("GET", "/api/test/versions/%s/diff" % avid)
        d_after = json.loads(d_body)
        _, _, restore_body = api("POST", "/api/test/cases/%s/restore" % other_id,
                                 {"version_id": avid})
        check("P2 本版不要 only applies to pulled rows and can be undone",
              json.loads(drop_body).get("dropped") is True and st_bad_drop == 400
              and d_after.get("dropped") == 1 and d_after.get("case_count") == 2
              and json.loads(restore_body).get("baseline_case_id") == other_id,
              "drop=%s bad=%s after=%s" %
              (json.loads(drop_body).get("dropped"), st_bad_drop, d_after))

        st_prev, _, prev_body = api("POST", "/api/test/assignments/preview",
                                    {"version_id": avid, "person_id": pid,
                                     "case_ids": [cid, other_id]})
        st_prev_base, _, _ = api("POST", "/api/test/assignments/preview",
                                 {"version_id": base_ver.get("id"), "person_id": pid,
                                  "case_ids": [cid]})
        check("P2 assignment preview and baseline rejection",
              st_prev == 200 and json.loads(prev_body).get("total") == 2
              and json.loads(prev_body).get("already") == 0
              and st_prev_base == 400,
              "preview=%s base=%s" % (json.loads(prev_body), st_prev_base))

        # ---- P3: Excel / CSV import (baseline only) ----------------------
        st_tpl, tpl_hdr, tpl_blob = api("GET", "/api/test/cases/import/template")
        check("P3 xlsx template downloads",
              st_tpl == 200 and tpl_blob[:2] == b"PK"
              and "spreadsheetml" in tpl_hdr.get("Content-Type", ""),
              "status=%s bytes=%s" % (st_tpl, len(tpl_blob)))

        _, _, base_pre_body = api("GET", "/api/test/cases?version_id=%s"
                                  % base_ver.get("id"))
        base_pre = json.loads(base_pre_body).get("total")
        st_ip, _, ip_body = upload_import("template.xlsx", tpl_blob)
        ip = json.loads(ip_body)
        st_ic, _, ic_body = upload_import("template.xlsx", tpl_blob,
                                          dry_run=False, digest=ip.get("digest", ""))
        ic = json.loads(ic_body)
        _, _, mod_body = api("GET", "/api/test/cases?version_id=%s&case_no=MOD-001"
                             % base_ver.get("id"))
        mod_row = (json.loads(mod_body).get("cases") or [{}])[0]
        _, _, base_post_body = api("GET", "/api/test/cases?version_id=%s"
                                   % base_ver.get("id"))
        base_post = json.loads(base_post_body).get("total")
        check("P3 xlsx import lands in the baseline with module/type fields",
              st_ip == 200 and ip.get("to_create") == 1
              and st_ic == 200 and ic.get("created") == 1
              and base_post == base_pre + 1
              and mod_row.get("module_l1") == "冷启动"
              and mod_row.get("module_l2") == "应用启动"
              and mod_row.get("module_l3") == "首帧"
              and mod_row.get("case_type") == "perf"
              and mod_row.get("test_item") == "性能"
              and mod_row.get("steps") == ["启动应用", "等待首帧渲染", "记录耗时"],
              "preview=%s created=%s fields=%s" %
              (ip.get("to_create"), ic.get("created"),
               {k: mod_row.get(k) for k in ("module_l1", "case_type", "test_item")}))

        _, _, ver_after_body = api("GET", "/api/test/cases?version_id=%s" % avid)
        check("P3 import never writes into a release version",
              json.loads(ver_after_body).get("total") == 3,
              "version_total=%s" % json.loads(ver_after_body).get("total"))

        csv_text = (
            "用例编号,一级模块,二级模块,三级模块,用例名称,优先级,测试项,测试步骤,预期结果,备注\n"
            "MOD-001,冷启动,应用启动,首帧,导入覆盖标题,P2,功能,"
            "\"启动应用\n等待首帧渲染\n记录耗时\",首帧耗时低于 1.5 秒,MOD-002\n"
            "IMP-900,导入模块,启动,冷启,新增用例,P1,,\"一步\n两步\",结果,\n")
        csv_blob = csv_text.encode("gb18030")
        st_cp, _, cp_body = upload_import("cases.csv", csv_blob, mode="overwrite")
        cp = json.loads(cp_body)
        check("P3 csv preview classifies create/update and counts missing test item",
              st_cp == 200 and cp.get("to_create") == 1
              and cp.get("to_update") == 1 and cp.get("to_skip") == 0
              and cp.get("missing_test_item") == 1,
              "preview=%s" % {k: cp.get(k) for k in
                              ("to_create", "to_update", "to_skip", "missing_test_item")})
        st_cc, _, cc_body = upload_import("cases.csv", csv_blob, mode="overwrite",
                                          dry_run=False, digest=cp.get("digest", ""))
        cc = json.loads(cc_body)
        _, _, mod2_body = api("GET", "/api/test/cases?version_id=%s&case_no=MOD-001"
                              % base_ver.get("id"))
        mod2 = (json.loads(mod2_body).get("cases") or [{}])[0]
        check("P3 overwrite updates the baseline row and re-derives its type",
              st_cc == 200 and cc.get("created") == 1 and cc.get("updated") == 1
              and mod2.get("title") == "导入覆盖标题"
              and mod2.get("priority") == 3 and mod2.get("case_type") == "func"
              and mod2.get("test_item") == "功能",
              "commit=%s row=%s" % (cc, {k: mod2.get(k) for k in
                                        ("title", "priority", "case_type")}))

        st_sp, _, sp_body = upload_import("cases.csv", csv_blob)
        sp = json.loads(sp_body)
        check("P3 default is skip for duplicate case numbers",
              st_sp == 200 and sp.get("mode") == "skip" and sp.get("to_skip") == 2
              and sp.get("to_create") == 0 and sp.get("to_update") == 0,
              "preview=%s" % {k: sp.get(k) for k in
                              ("mode", "to_skip", "to_create", "to_update")})

        total_pre_bad = json.loads(api("GET", "/api/test/cases")[2]).get("total")
        bad_blob = ("用例编号,一级模块,用例名称,优先级,测试步骤,预期结果\n"
                    "BAD-001,导入模块,坏用例,P9,一步,结果\n"
                    "BAD-002,导入模块,好用例,P1,一步,结果\n").encode("utf-8")
        st_bp, _, bp_body = upload_import("bad.csv", bad_blob)
        bp = json.loads(bp_body)
        st_bc, _, _ = upload_import("bad.csv", bad_blob, dry_run=False,
                                    digest=bp.get("digest", ""))
        total_post_bad = json.loads(api("GET", "/api/test/cases")[2]).get("total")
        check("P3 a bad row blocks the whole batch (no partial write)",
              st_bp == 200 and bp.get("blocked") and bp.get("errors")
              and st_bc == 400 and total_post_bad == total_pre_bad,
              "errors=%s commit=%s total=%s->%s" %
              (bp.get("errors"), st_bc, total_pre_bad, total_post_bad))

        st_dm, _, _ = upload_import("template.xlsx", tpl_blob, dry_run=False,
                                    digest="deadbeef")
        check("P3 commit rejects a stale preview digest with 409", st_dm == 409,
              "status=%s" % st_dm)

        _, _, p3_tree_body = api("GET", "/api/test/cases/tree?version_id=%s&enabled=1"
                                 % base_ver.get("id"))
        _, _, p3_types_body = api("GET", "/api/test/cases/types?version_id=%s&enabled=1"
                                  % base_ver.get("id"))
        p3_tree = json.loads(p3_tree_body)
        p3_types = json.loads(p3_types_body)
        import_node = next((n for n in p3_tree.get("tree") or []
                            if (n.get("path") or [""])[0] == "导入模块"), {})
        total_now = json.loads(api("GET", "/api/test/cases?version_id=%s&enabled=1"
                                   % base_ver.get("id"))[2]).get("total")
        check("P3 imported rows are visible to the module tree and type counts",
              p3_tree.get("total") == total_now and p3_types.get("total") == total_now
              and import_node.get("count", 0) >= 1,
              "tree=%s types=%s import_node=%s" %
              (p3_tree.get("total"), p3_types.get("total"), import_node.get("count")))

        ua_path = "/api/test/cases?version_id=%s&unassigned=1&page_size=200" % avid
        ua_before_ids = [c["id"] for c in json.loads(api("GET", ua_path)[2]).get("cases") or []]
        st2, _, body2 = api("POST", "/api/test/assignments",
                            {"person_id": pid, "case_ids": [cid], "version_id": avid})
        first = json.loads(body2)
        st3, _, body3 = api("POST", "/api/test/assignments",
                            {"person_id": pid, "case_ids": [cid], "version_id": avid})
        second = json.loads(body3)
        check("test assignment batch",
              st == 201 and st2 == 201 and first.get("ids")
              and st3 == 201 and second.get("skipped") == first.get("ids"),
              "person=%s ids=%s skipped=%s" % (pid, first.get("ids"), second.get("skipped")))
        aid = (first.get("ids") or [None])[0]

        # 分配页只列"当前无人待办"的用例：分配后 cid 从列表消失，树与类型计数同步。
        ua_after = json.loads(api("GET", ua_path)[2])
        ua_after_ids = [c["id"] for c in ua_after.get("cases") or []]
        ua_tree = json.loads(api(
            "GET", "/api/test/cases/tree?version_id=%s&enabled=1&unassigned=1"
            % avid)[2])
        ua_types = json.loads(api(
            "GET", "/api/test/cases/types?version_id=%s&enabled=1&unassigned=1"
            % avid)[2])
        ua_ids = json.loads(api(
            "GET", "/api/test/cases/ids?version_id=%s&enabled=1&unassigned=1"
            % avid)[2]).get("ids") or []
        check("assignment page lists only unassigned cases",
              cid in ua_before_ids and cid not in ua_after_ids
              and ua_after.get("total") == len(ua_after_ids)
              and ua_tree.get("total") == ua_after.get("total")
              and ua_types.get("total") == ua_after.get("total")
              and cid not in ua_ids,
              "before=%s after=%s tree=%s types=%s ids_has_cid=%s" %
              (len(ua_before_ids), ua_after.get("total"),
               ua_tree.get("total"), ua_types.get("total"), cid in ua_ids))

        # ---- 回归：版本用例数超过分页默认值 200 时，树上「全选」要拿到整版 ----
        # 独立项目隔离，避免影响上面按条数写死的断言；测完置为停用。
        pg_tag = "分页" + tag
        _, _, pg_proj_body = api("POST", "/api/test/projects",
                                 {"name": "分页回归项目 " + pg_tag})
        pg_proj = json.loads(pg_proj_body)
        pg_pid = (pg_proj.get("project") or {}).get("id")
        pg_base = (pg_proj.get("baseline") or {}).get("id")
        pg_ids = []
        for idx in range(312):
            _, _, pg_row = api("POST", "/api/test/cases", {
                "suite": "分页模块",
                "title": "分页用例 %03d %s" % (idx + 1, pg_tag),
                "steps": ["打开"], "module_l1": "分页模块",
                "project_id": pg_pid, "version_id": pg_base})
            pg_ids.append(json.loads(pg_row).get("id"))
        _, _, pg_ver_body = api("POST", "/api/test/versions", {
            "project_id": pg_pid, "name": "v1.0.6 " + pg_tag,
            "case_ids": pg_ids})
        pg_vid = json.loads(pg_ver_body).get("id")
        pg_default = json.loads(api(
            "GET", "/api/test/cases?version_id=%s&enabled=1" % pg_vid)[2])
        pg_all = json.loads(api(
            "GET", "/api/test/cases?version_id=%s&enabled=1&all=1" % pg_vid)[2])
        pg_all_ids = json.loads(api(
            "GET", "/api/test/cases/ids?version_id=%s&enabled=1"
            % pg_vid)[2]).get("ids") or []
        _, _, pg_asg_body = api("POST", "/api/test/assignments", {
            "case_ids": pg_all_ids, "person_id": pid, "version_id": pg_vid})
        pg_asg = json.loads(pg_asg_body)
        pg_sum = json.loads(api(
            "GET", "/api/test/assignments/summary?version_id=%s" % pg_vid)[2])
        check("version tree select-all covers all 312 cases, not the first page",
              pg_default.get("total") == 312
              and len(pg_default.get("cases") or []) == 200
              and pg_all.get("total") == 312
              and len(pg_all.get("cases") or []) == 312
              and len({c.get("id") for c in pg_all.get("cases") or []}) == 312
              and len(pg_all_ids) == 312
              and len(pg_asg.get("ids") or []) == 312
              and pg_sum.get("assigned") == 312,
              "default=%s all=%s ids=%s assigned=%s" %
              (len(pg_default.get("cases") or []),
               len(pg_all.get("cases") or []), len(pg_all_ids),
               pg_sum.get("assigned")))
        api("PUT", "/api/test/projects/%s" % pg_pid, {"active": 0})

        with urllib.request.urlopen(legacy_url("/api/devices"), timeout=3) as resp:
            dev0 = json.load(resp)["devices"][0]["device"]
        st, _, body = api("POST", "/api/test/stations", {"name": "自测工位-" + tag, "device": dev0})
        station = json.loads(body)
        sid = station.get("id")
        station_row_id = int(sid or 0)
        st_run, _, body_run = api("POST", "/api/test/runs", {
            "case_id": cid, "person_id": pid, "station_id": sid, "assignment_id": aid,
            "version_id": avid, "executor_version": "1.2.0", "executor_code": 10200})
        started = json.loads(body_run)
        rid = started.get("run_id")
        st_busy, _, busy_body = api("POST", "/api/test/runs", {
            "case_id": cid, "person_id": pid, "station_id": sid})
        _, _, tasks_body = api("GET", "/api/test/tasks?person_id=%s" % pid)
        running_ids = [r["run_id"] for r in json.loads(tasks_body).get("running", [])]
        check("test run lifecycle + station lock",
              st == 201 and st_run == 201 and rid and started.get("perf") is True
              and bool(started.get("session_id"))
              and started.get("recorder_online") is False
              and st_busy == 409
              and json.loads(busy_body).get("error") == "station_busy"
              and rid in running_ids,
              "run=%s station=%s busy=%s" % (rid, sid, st_busy))

        conn = sqlite3.connect(str(db))
        try:
            assign_ver = conn.execute("SELECT version_id FROM assignments WHERE id=?",
                                      (aid,)).fetchone()[0]
            run_ver = conn.execute("SELECT version_id FROM runs WHERE id=?",
                                   (rid,)).fetchone()[0]
        finally:
            conn.close()
        check("test assignments and runs record the case version",
              assign_ver == avid and run_ver == avid,
              "assignment=%s run=%s version=%s" % (assign_ver, run_ver, avid))
        # Let the mock agent feed samples into the session opened by the run.
        time.sleep(3.0)

        # 录像/日志只对 fail 保留：这条基础 run 用 fail 结单，后续录像用例才有意义。
        rid_bugs = [{"title": "基础录像用例缺陷", "severity": "major",
                     "description": "录像上传链路自测"}]
        st_res, _, body_res = api("POST", "/api/test/runs/%s/result" % rid,
                                  {"status": "fail", "bugs": rid_bugs})
        st_dup, _, body_dup = api("POST", "/api/test/runs/%s/result" % rid,
                                  {"status": "fail", "bugs": rid_bugs})
        st_bad, _, body_bad = api("POST", "/api/test/runs/%s/result" % rid, {"status": "pass"})
        check("test result idempotent",
              st_res == 200 and json.loads(body_res).get("expect_video") is True
              and json.loads(body_res).get("recorder_online") is False
              and st_dup == 200 and json.loads(body_dup).get("duplicate") is True
              and st_bad == 409 and json.loads(body_bad).get("error") == "run_finished",
              "first=%s dup=%s conflict=%s" % (st_res, st_dup, st_bad))

        blob = b"\x00\x00\x00\x18ftypmp42" + os.urandom(256 * 1024)
        boundary = "----selftest" + tag
        payload = multipart("file", "rec.mp4", blob, boundary)
        upload_headers = {"Content-Type": "multipart/form-data; boundary=" + boundary}
        st_up, _, body_up = api("POST", "/api/test/upload?run=" + rid,
                                headers=upload_headers, raw=payload)
        st_again, _, body_again = api("POST", "/api/test/upload?run=" + rid,
                                      headers=upload_headers, raw=payload)
        st_seg, _, body_seg = api("POST", "/api/test/upload?run=%s&seg=1" % rid,
                                  headers=upload_headers, raw=payload)
        up, again, seg2 = (json.loads(b) for b in (body_up, body_again, body_seg))
        art_dir = tmp / "artifacts"
        check("test multipart upload, per-segment idempotent",
              st_up == 200 and up.get("bytes") == len(blob) and up.get("segments") == 1
              and st_again == 200 and again.get("total_bytes") == len(blob)
              and st_seg == 200 and seg2.get("segments") == 2
              and seg2.get("total_bytes") == 2 * len(blob)
              and (art_dir / (rid + ".mp4")).exists()
              and (art_dir / (rid + "-01.mp4")).exists()
              and not list(art_dir.glob("*.part")),
              "up=%s again=%s seg=%s" % (st_up, st_again, st_seg))

        st_range, hdr_range, body_range = api(
            "GET", "/api/test/video/%s.mp4" % rid, headers={"Range": "bytes=0-99"})
        st_trav, _, _ = api("GET", "/api/test/video/..%2F..%2Fserver%2Fapp.py")
        check("test video range + filename whitelist",
              st_range == 206 and body_range == blob[:100]
              and hdr_range.get("Content-Range") == "bytes 0-99/%d" % len(blob)
              and hdr_range.get("Accept-Ranges") == "bytes"
              and st_trav == 404,
              "range=%s traversal=%s" % (st_range, st_trav))

        st_suffix, hdr_suffix, body_suffix = api(
            "GET", "/api/test/video/%s.mp4" % rid, headers={"Range": "bytes=-100"})
        st_head, hdr_head, body_head = api("HEAD", "/api/test/video/%s.mp4" % rid)
        check("test video suffix range + HEAD",
              st_suffix == 206 and body_suffix == blob[-100:]
              and hdr_suffix.get("Content-Range") ==
              "bytes %d-%d/%d" % (len(blob) - 100, len(blob) - 1, len(blob))
              and st_head == 200 and body_head == b""
              and hdr_head.get("Content-Type") == "video/mp4"
              and hdr_head.get("Content-Length") == str(len(blob)),
              "suffix=%s head=%s len=%s" %
              (st_suffix, st_head, hdr_head.get("Content-Length")))

        # 结果接口需带上用例编号与三级模块；改在模块树断言之后，避免影响树计数。
        api("PUT", "/api/test/cases/%s" % cid, {
            "case_no": "ST-" + tag, "module_l1": "冷启动",
            "module_l2": "登录", "module_l3": "表单"})
        st_rows, _, body_rows = api("GET", "/api/test/results?case_id=%s" % cid)
        row = (json.loads(body_rows).get("results") or [{}])[0]
        perf = row.get("perf") or {}
        run_session = started.get("session_id") or ""
        case_info = row.get("case") or {}
        check("test results expose case_no and module fields",
              case_info.get("case_no") == "ST-" + tag
              and case_info.get("module_l1") == "冷启动"
              and case_info.get("module_l2") == "登录"
              and case_info.get("module_l3") == "表单",
              str(case_info))
        check("test results expose video and perf fields",
              st_rows == 200 and row.get("run_id") == rid
              and str(row.get("video", "")).endswith(rid + ".mp4")
              and row.get("uploaded_bytes") == 2 * len(blob)
              and row.get("session") == run_session
              and row.get("executor_version") == "1.2.0"
              and row.get("executor_code") == 10200
              and row.get("recorder_version") == ""
              and row.get("recorder_code") == 0
              and perf.get("samples", 0) >= 2,
              "video=%s bytes=%s ver=%s/%s perf_samples=%s" %
              (row.get("video"), row.get("uploaded_bytes"),
               row.get("executor_version"), row.get("executor_code"),
               perf.get("samples")))

        # 第五种执行结果「重复 bug」：必须关联同项目已存在缺陷，不新建/不回写。
        # 用独立的人跑这条，避免污染后面按 pid 统计的「今日完成」列表。
        base_bug = (json.loads(body_res).get("bugs") or [{}])[0]
        _, _, dper_body = api("POST", "/api/test/persons",
                              {"name": "自测重复员-" + tag})
        dpid = json.loads(dper_body).get("id")
        _, _, dv_body = api("GET", "/api/test/cases?version_id=%s&page_size=50" % avid)
        dv_cases = [c for c in json.loads(dv_body).get("cases") or [] if c["id"] != cid]
        dcase_id = dv_cases[0]["id"] if dv_cases else cid
        _, _, drun_body = api("POST", "/api/test/runs", {
            "case_id": dcase_id, "person_id": dpid, "station_id": sid,
            "version_id": avid})
        drid = json.loads(drun_body).get("run_id")
        st_dcan, _, dcan_body = api(
            "GET", "/api/test/runs/%s/duplicate-bugs" % drid)
        dcan = json.loads(dcan_body or "{}")
        st_dsearch, _, dsearch_body = api(
            "GET", "/api/test/runs/%s/duplicate-bugs?q=%s"
            % (drid, urllib.parse.quote(str(base_bug.get("bug_no") or ""))))
        dsearch = json.loads(dsearch_body or "{}")
        st_dneed, _, dneed = api("POST", "/api/test/runs/%s/result" % drid,
                                 {"status": "duplicate"})
        st_dmiss, _, dmiss = api("POST", "/api/test/runs/%s/result" % drid, {
            "status": "duplicate", "dup_bug_id": 99999999})
        st_dok, _, dok = api("POST", "/api/test/runs/%s/result" % drid, {
            "status": "duplicate", "dup_bug_id": base_bug.get("id")})
        dout = json.loads(dok or "{}")
        _, _, dlist_body = api("GET", "/api/test/results?case_id=%s&page_size=10"
                               % dcase_id)
        drow = (json.loads(dlist_body).get("results") or [{}])[0]
        st_dexp, dhdr, dblob = api(
            "GET", "/api/test/results/export?case_id=%s" % dcase_id)
        sheet_xml = ""
        try:
            with zipfile.ZipFile(io.BytesIO(dblob)) as zf:
                sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        except Exception:
            sheet_xml = ""
        conn = sqlite3.connect(str(db))
        try:
            run_row = conn.execute(
                "SELECT dup_bug_id, dup_bug_no, video_state, log_state "
                "FROM runs WHERE id=?", (drid,)).fetchone()
            bug_state = conn.execute("SELECT state FROM bugs WHERE id=?",
                                     (base_bug.get("id"),)).fetchone()
        finally:
            conn.close()
        check("test duplicate result links an existing bug without side effects",
              st_dcan == 200 and dcan.get("mode") == "suggest"
              and st_dsearch == 200
              and any(b.get("id") == base_bug.get("id")
                      for b in dsearch.get("bugs") or [])
              and st_dneed == 400 and json.loads(dneed).get("error") == "dup_bug_required"
              and st_dmiss == 400
              and json.loads(dmiss).get("error") == "dup_bug_not_found"
              and st_dok == 200 and dout.get("status") == "duplicate"
              and dout.get("dup_bug_no") == base_bug.get("bug_no")
              and dout.get("bugs") == []
              and drow.get("status") == "duplicate"
              and drow.get("dup_bug_no") == base_bug.get("bug_no")
              and drow.get("bug_count") == 0
              and run_row and run_row[0] == base_bug.get("id")
              and run_row[1] == base_bug.get("bug_no")
              and run_row[2] in ("none", "discarded") and run_row[3] == "none"
              and bug_state and bug_state[0] == "pending",
              "need=%s miss=%s ok=%s row=%s run=%s" %
              (st_dneed, st_dmiss, st_dok,
               (drow.get("status"), drow.get("dup_bug_no"), drow.get("bug_count")),
               run_row))
        check("test results xlsx export includes duplicate status and bug number",
              st_dexp == 200 and "spreadsheetml" in
              (dhdr.get("Content-Type") or "")
              and "关联缺陷编号" in sheet_xml
              and "重复" in sheet_xml
              and str(base_bug.get("bug_no")) in sheet_xml,
              "status=%s type=%s hit=%s" %
              (st_dexp, dhdr.get("Content-Type"),
               str(base_bug.get("bug_no")) in sheet_xml))

        # 回放数据也能走 HTTP：结果页「打包」靠它在前端重绘快照。
        st_hist, _, body_hist = api("GET", "/api/test/history/%s" % run_session)
        hist = json.loads(body_hist or "{}")
        check("test history endpoint returns samples for a finished run",
              st_hist == 200 and hist.get("session_id") == run_session
              and len(hist.get("samples") or []) >= 2
              and any((s.get("mem_total_mb") or 0) > 0 for s in hist["samples"])
              and any(s.get("java_heap_mb") is not None for s in hist["samples"])
              and any(s.get("sys_used_ram_mb") is not None for s in hist["samples"]),
              "status=%s samples=%s" %
              (st_hist, len(hist.get("samples") or [])))

        # pass 不留录像：采集期可以传，结单后整组删除，迟到上传直接拒收。
        # 单独建用例，避免污染后面「每用例每人只取最新」的断言。
        _, _, pv_case_body = api("POST", "/api/test/cases", {
            "suite": "录像保留自测", "title": "pass 不留录像 " + tag,
            "steps": ["录一段"], "expected": "不保留", "priority": 1})
        pv_cid = json.loads(pv_case_body or "{}").get("id")
        conn = sqlite3.connect(str(db))
        try:
            pv_pid = conn.execute(
                "INSERT INTO persons(name,code,active,created_at) VALUES(?,?,1,?)",
                ("录像保留自测人 " + tag, "", time.time())).lastrowid
            conn.commit()
        finally:
            conn.close()
        st_pr, _, body_pr = api("POST", "/api/test/runs", {
            "case_id": pv_cid, "person_id": pv_pid, "station_id": sid})
        prid = json.loads(body_pr or "{}").get("run_id")
        st_prup, _, _ = api("POST", "/api/test/upload?run=" + prid,
                            headers=upload_headers, raw=payload)
        st_prres, _, _ = api("POST", "/api/test/runs/%s/result" % prid,
                             {"status": "pass"})
        st_prlate, _, body_prlate = api("POST", "/api/test/upload?run=" + prid,
                                        headers=upload_headers, raw=payload)
        prlate = json.loads(body_prlate or "{}")
        _, _, prrbody = api("GET", "/api/test/results?case_id=%s&page_size=100" % pv_cid)
        prrow = next((r for r in (json.loads(prrbody).get("results") or [])
                      if r.get("run_id") == prid), {})
        check("pass run discards its video on submit",
              st_pr == 201 and st_prup == 200 and st_prres == 200
              and not list(art_dir.glob(prid + "*.mp4"))
              and prrow.get("video_state") == "discarded"
              and st_prlate == 409 and prlate.get("error") == "video_discarded",
              "run=%s up=%s res=%s late=%s state=%s" %
              (prid, st_prup, st_prres, st_prlate, prrow.get("video_state")))

        # 打包：还没打过时「打开文件夹」必须明确返回 not_packaged（不弹资源管理器）。
        st_rev0, _, body_rev0 = api("POST", "/api/test/runs/%s/reveal" % rid)
        rev0 = json.loads(body_rev0 or "{}")
        check("test reveal before packaging returns not_packaged",
              st_rev0 == 404 and rev0.get("error") == "not_packaged",
              "status=%s body=%s" % (st_rev0, rev0))

        shot = base64.b64encode(b"fake-png").decode("ascii")
        st_pkg, _, body_pkg = api("POST", "/api/test/runs/%s/package" % rid,
                                  {"screenshot": "data:image/png;base64," + shot})
        pkg = json.loads(body_pkg or "{}")
        pkg_path = Path(pkg.get("path") or "")
        pkg_names = []
        if pkg_path.is_file():
            with zipfile.ZipFile(pkg_path) as zf:
                pkg_names = zf.namelist()
        pkg_contents = pkg.get("contents") or {}
        check("test package bundles video and replay snapshot",
              st_pkg == 200 and pkg.get("ok")
              and pkg_contents.get("video") == [rid + ".mp4", rid + "-01.mp4"]
              and pkg_contents.get("logs") == [] and pkg_contents.get("replay") is True
              and "replay.png" in pkg_names and "README.txt" in pkg_names
              and ("video/" + rid + ".mp4") in pkg_names,
              "status=%s names=%s" % (st_pkg, pkg_names))

        # 重复点击不能生成一堆包：同名覆盖，目录里始终只有一个 zip。
        api("POST", "/api/test/runs/%s/package" % rid, {"screenshot": shot})
        pkg_zips = list((tmp / "exports").glob("*_run%s_*.zip" % rid))
        check("test package is idempotent (one zip per run)",
              len(pkg_zips) == 1 and pkg_zips[0].is_file(),
              "zips=%s" % [p.name for p in pkg_zips])

        # 缺陷详情打包：复用 run 包，并提供 ZIP 附件下载。
        conn = sqlite3.connect(str(db))
        try:
            conn.execute("UPDATE bugs SET run_id=? WHERE id=?", (rid, bug["id"]))
            conn.commit()
        finally:
            conn.close()
        st_bpkg, _, body_bpkg = api_auth(
            "POST", "/api/test/bugs/%s/package" % bug["id"], {})
        bpkg = json.loads(body_bpkg or "{}")
        st_bdl, hdr_bdl, blob_bdl = api_auth(
            "GET", "/api/test/bugs/%s/package/download" % bug["id"])
        check("bug detail package downloads the linked run as a zip",
              st_bpkg == 200 and st_bdl == 200
              and (hdr_bdl.get("Content-Type") or "") == "application/zip"
              and "attachment" in (hdr_bdl.get("Content-Disposition") or "")
              and blob_bdl[:2] == b"PK"
              and bpkg.get("download_url") ==
              "/api/test/bugs/%s/package/download" % bug["id"],
              "package=%s download=%s type=%s bytes=%s" %
              (st_bpkg, st_bdl, hdr_bdl.get("Content-Type"), len(blob_bdl)))
        conn = sqlite3.connect(str(db))
        try:
            conn.execute("UPDATE bugs SET run_id='' WHERE id=?", (bug["id"],))
            conn.commit()
        finally:
            conn.close()

        st_vdel, _, body_vdel = api("DELETE", "/api/test/runs/%s/video" % rid)
        vdel = json.loads(body_vdel)
        st_vdel_again, _, body_vdel_again = api(
            "DELETE", "/api/test/runs/%s/video" % rid)
        _, _, after_body = api("GET", "/api/test/results?case_id=%s&page_size=100" % cid)
        after_row = next((r for r in (json.loads(after_body).get("results") or [])
                          if r.get("run_id") == rid), {})
        st_vgone, _, _ = api("GET", "/api/test/video/%s.mp4" % rid)
        check("test video delete removes the whole run group",
              st_vdel == 200 and vdel.get("files") == 2
              and vdel.get("bytes") == 2 * len(blob)
              and not (art_dir / (rid + ".mp4")).exists()
              and not (art_dir / (rid + "-01.mp4")).exists()
              and st_vdel_again == 404
              and json.loads(body_vdel_again).get("error") == "video_not_found"
              and after_row.get("video") == ""
              and after_row.get("video_state") == "deleted"
              and after_row.get("uploaded_bytes") == 0
              and st_vgone == 404,
              "del=%s files=%s again=%s state=%s gone=%s" %
              (st_vdel, vdel.get("files"), st_vdel_again,
               after_row.get("video_state"), st_vgone))

        # ---- rerun (复测): a finished assignment can start again, old runs stay --
        st_rr, _, body_rr = api("POST", "/api/test/assignments/%s/rerun" % aid, {})
        rerun = json.loads(body_rr or "{}")
        rid2 = rerun.get("run_id")
        check("test rerun starts a new run on the finished assignment",
              st_rr == 201 and bool(rid2) and rid2 != rid
              and rerun.get("rerun_of") == rid
              and rerun.get("attempt") == 2
              and rerun.get("assignment_id") == aid
              and rerun.get("version_id") == avid
              and str(rerun.get("history_url", "")).endswith("case_id=%s" % cid)
              and (rerun.get("station") or {}).get("id") == sid,
              "status=%s run=%s attempt=%s of=%s" %
              (st_rr, rid2, rerun.get("attempt"), rerun.get("rerun_of")))

        st_rr_busy, _, body_rr_busy = api("POST", "/api/test/assignments/%s/rerun" % aid, {})
        check("test rerun refuses while the previous run is still running",
              st_rr_busy == 409
              and json.loads(body_rr_busy).get("error") == "run_running",
              "status=%s body=%s" % (st_rr_busy, body_rr_busy))
        st_fin2, _, _ = api("POST", "/api/test/runs/%s/result" % rid2, {"status": "pass"})
        check("test rerun run finishes", st_fin2 == 200, "status=%s" % st_fin2)

        _, _, latest_body = api("GET", "/api/test/results?case_id=%s" % cid)
        latest_rows = json.loads(latest_body).get("results") or []
        _, _, all_body = api("GET", "/api/test/results?case_id=%s&latest=0" % cid)
        all_rows = json.loads(all_body).get("results") or []
        check("test results default to latest per case+person",
              len(latest_rows) == 1 and latest_rows[0].get("run_id") == rid2
              and latest_rows[0].get("attempt") == 2
              and latest_rows[0].get("attempts") == 2
              and latest_rows[0].get("is_latest") is True
              and len(all_rows) == 2
              and [r.get("attempt") for r in all_rows] == [2, 1]
              and all_rows[1].get("is_latest") is False,
              "latest=%s all=%s" %
              ([(r.get("run_id"), r.get("attempt")) for r in latest_rows],
               [(r.get("run_id"), r.get("attempt")) for r in all_rows]))

        _, _, hist_body = api("GET", "/api/test/results/history?case_id=%s" % cid)
        hist = json.loads(hist_body)
        st_hist_bad, _, hist_bad = api("GET", "/api/test/results/history")
        check("test result history keeps every attempt",
              hist.get("total") == 2
              and [r.get("run_id") for r in hist.get("results") or []] == [rid2, rid]
              and (hist.get("results") or [{}])[0].get("rerun_of") == rid
              and st_hist_bad == 400
              and json.loads(hist_bad).get("error") == "case_id_required",
              "total=%s ids=%s bad=%s" %
              (hist.get("total"),
               [r.get("run_id") for r in hist.get("results") or []], st_hist_bad))

        # 同一用例、不同人各算一行，各自都有“最新”
        _, _, body_p2 = api("POST", "/api/test/persons", {"name": "自测复测员-" + tag})
        pid2 = json.loads(body_p2).get("id")
        _, _, body_a5 = api("POST", "/api/test/assignments",
                            {"case_ids": [cid], "person_id": pid2, "version_id": avid})
        aid5 = (json.loads(body_a5).get("ids") or [None])[0]
        _, _, body_r6 = api("POST", "/api/test/runs",
                            {"case_id": cid, "person_id": pid2, "station_id": sid,
                             "assignment_id": aid5, "version_id": avid})
        rid6 = json.loads(body_r6).get("run_id")
        st_fin6, _, _ = api("POST", "/api/test/runs/%s/result" % rid6, {"status": "pass"})
        _, _, latest2_body = api("GET", "/api/test/results?case_id=%s" % cid)
        latest2 = json.loads(latest2_body).get("results") or []
        by_person = {r.get("person_id"): r for r in latest2}
        check("test latest keeps one row per case+person",
              st_fin6 == 200 and len(latest2) == 2
              and set(by_person) == {pid, pid2}
              and (by_person.get(pid) or {}).get("attempt") == 2
              and (by_person.get(pid) or {}).get("attempts") == 2
              and (by_person.get(pid2) or {}).get("attempt") == 1
              and (by_person.get(pid2) or {}).get("attempts") == 1
              and all(r.get("is_latest") for r in latest2),
              "rows=%s" % [(r.get("person_id"), r.get("attempt"), r.get("attempts"))
                           for r in latest2])

        _, _, comp_body = api("GET", "/api/test/runs/completed?person_id=%s" % pid)
        comp = json.loads(comp_body)
        st_comp_bad, _, comp_bad = api("GET", "/api/test/runs/completed")
        check("test completed list is by ended_at and shaped for the app",
              comp.get("total") == 2
              and [r.get("run_id") for r in comp.get("runs") or []] == [rid2, rid]
              and (comp.get("runs") or [{}])[0].get("ended_at")
              and (comp.get("runs") or [{}])[0].get("attempt") == 2
              and (comp.get("runs") or [{}])[0].get("station_id") == sid
              and st_comp_bad == 400
              and json.loads(comp_bad).get("error") == "person_id_required",
              "total=%s ids=%s bad=%s" %
              (comp.get("total"),
               [r.get("run_id") for r in comp.get("runs") or []], st_comp_bad))

        _, _, asg_body = api("GET", "/api/test/assignments?person_id=%s&version_id=%s"
                             % (pid, avid))
        asg = next((a for a in json.loads(asg_body).get("assignments") or []
                    if a.get("id") == aid), {})
        check("test assignments expose last run info",
              asg.get("last_run_id") == rid2 and asg.get("last_status") == "pass"
              and asg.get("last_ended_at") and asg.get("run_count") == 2,
              "last=%s/%s/%s count=%s" %
              (asg.get("last_run_id"), asg.get("last_status"),
               asg.get("last_ended_at"), asg.get("run_count")))

        _, _, body_p3 = api("POST", "/api/test/persons", {"name": "自测未跑员-" + tag})
        pid3 = json.loads(body_p3).get("id")
        st_a6, _, body_a6 = api("POST", "/api/test/assignments",
                                {"case_ids": [cid], "person_id": pid3, "version_id": avid})
        aid6 = (json.loads(body_a6).get("ids") or [None])[0]
        # v1.1: 同版本一条用例只归一个人；别人还持待办时，再分给第二个人必须被拒。
        st_x, _, body_x = api("POST", "/api/test/assignments",
                              {"case_ids": [cid], "person_id": pid, "version_id": avid})
        xbody = json.loads(body_x)
        st_xp, _, body_xp = api("POST", "/api/test/assignments/preview",
                                {"case_ids": [cid], "person_id": pid, "version_id": avid})
        xp = json.loads(body_xp)
        check("test one case belongs to one person per version",
              st_x == 201 and not xbody.get("ids")
              and len(xbody.get("conflicts") or []) == 1
              and (xbody.get("conflicts") or [{}])[0].get("person_id") == pid3
              and xp.get("taken") == 1 and xp.get("will_assign") == 0,
              "create=%s conflicts=%s preview=%s" %
              (st_x, xbody.get("conflicts"), xp))
        st_rr2, _, body_rr2 = api("POST", "/api/test/assignments/%s/rerun" % aid6, {})
        st_rr3, _, body_rr3 = api("POST", "/api/test/assignments/999999/rerun", {})
        check("test rerun validates readiness and existence",
              st_rr2 == 400 and json.loads(body_rr2).get("error") == "rerun_not_ready"
              and st_rr3 == 404
              and json.loads(body_rr3).get("error") == "assignment_not_found",
              "not_ready=%s missing=%s" % (st_rr2, st_rr3))

        # ---- 分配页双视图：未分配 / 已分配 -------------------------------
        # 口径：本版只要留下过分配记录（含已完成/已取消），就永久归入已分配。
        # 两个视图互斥，且用例数之和等于本版启用用例总数；summary 与列表一致。
        def _scope_ids(scope):
            path = "/api/test/cases/ids?version_id=%s&enabled=1&%s=1" % (avid, scope)
            return json.loads(api("GET", path)[2]).get("ids") or []

        def _scope_total(scope):
            path = ("/api/test/cases?version_id=%s&enabled=1&%s=1&page_size=1"
                    % (avid, scope))
            return json.loads(api("GET", path)[2]).get("total")

        all_total = json.loads(api(
            "GET", "/api/test/cases?version_id=%s&enabled=1&page_size=1"
            % avid)[2]).get("total")
        un_ids, as_ids = _scope_ids("unassigned"), _scope_ids("assigned")
        sum_body = json.loads(api(
            "GET", "/api/test/assignments/summary?version_id=%s" % avid)[2])
        check("assignment board splits unassigned/assigned view exactly",
              st_a6 == 201 and bool(aid6)
              and _scope_total("unassigned") == len(un_ids)
              and _scope_total("assigned") == len(as_ids)
              and not (set(un_ids) & set(as_ids))
              and len(un_ids) + len(as_ids) == all_total
              and cid in as_ids and cid not in un_ids
              and sum_body.get("total") == all_total
              and sum_body.get("assigned") == len(as_ids)
              and sum_body.get("unassigned") == len(un_ids)
              and sum_body.get("assigned") + sum_body.get("unassigned")
              == sum_body.get("total"),
              "all=%s unassigned=%s assigned=%s summary=%s" %
              (all_total, len(un_ids), len(as_ids),
               {k: sum_body.get(k) for k in ("total", "assigned", "unassigned")}))

        check("assignment conflicts name the holder and station",
              (xbody.get("conflicts") or [{}])[0].get("person_name")
              and "station_name" in (xbody.get("conflicts") or [{}])[0]
              and any("station_name" in t and "person_name" in t
                      for t in xp.get("taken_by") or []),
              "conflicts=%s taken_by=%s" %
              (xbody.get("conflicts"), xp.get("taken_by")))

        # 分配记录接口：limit 可调（默认 1000 / 硬上限 5000），并返回同条件总数。
        page = json.loads(api(
            "GET", "/api/test/assignments?version_id=%s&limit=2" % avid)[2])
        all_rows = json.loads(api(
            "GET", "/api/test/assignments?version_id=%s" % avid)[2])
        st_over, _, _ = api("GET", "/api/test/assignments?limit=5001")
        check("assignment list reports total and honours limit",
              page.get("limit") == 2 and len(page.get("assignments") or []) <= 2
              and page.get("total") == all_rows.get("total")
              and all_rows.get("total") == len(all_rows.get("assignments") or [])
              and st_over == 400,
              "limit=%s rows=%s total=%s default_total=%s over=%s" %
              (page.get("limit"), len(page.get("assignments") or []),
               page.get("total"), all_rows.get("total"), st_over))

        # 停用用例的历史分配记录不能再计入看板：总数和已分配同步减 1。
        _, _, dirty_body = api("POST", "/api/test/cases", {
            "suite": "自测套件", "title": "停用脏记录 " + tag,
            "case_type": "功能", "module_l1": "导入模块",
            "steps": ["打开"], "priority": 2, "version_id": avid})
        dirty_id = json.loads(dirty_body).get("id")
        _, _, dirty_a = api("POST", "/api/test/assignments",
                            {"case_ids": [dirty_id], "person_id": pid2,
                             "version_id": avid})
        dirty_aid = (json.loads(dirty_a).get("ids") or [None])[0]
        sum_before = json.loads(api(
            "GET", "/api/test/assignments/summary?version_id=%s" % avid)[2])
        st_off, _, _ = api("PUT", "/api/test/cases/%s" % dirty_id,
                           {"version_id": avid, "enabled": 0})
        sum_after = json.loads(api(
            "GET", "/api/test/assignments/summary?version_id=%s" % avid)[2])
        as_after_ids = _scope_ids("assigned")
        check("disabled cases' assignment rows drop out of board counts",
              bool(dirty_id) and bool(dirty_aid) and st_off == 200
              and sum_before.get("total") == sum_after.get("total") + 1
              and sum_before.get("assigned") == sum_after.get("assigned") + 1
              and sum_after.get("assigned") + sum_after.get("unassigned")
              == sum_after.get("total")
              and dirty_id not in as_after_ids,
              "before=%s after=%s dirty_in_assigned=%s" %
              ({k: sum_before.get(k) for k in ("total", "assigned", "unassigned")},
               {k: sum_after.get(k) for k in ("total", "assigned", "unassigned")},
               dirty_id in as_after_ids))

        # 口径兜底：有 run 但分配记录被物理删除的用例，仍必须算「已分配」。
        _, _, orphan_body = api("POST", "/api/test/cases", {
            "suite": "自测套件", "title": "跑过但分配被删 " + tag,
            "case_type": "功能", "module_l1": "导入模块",
            "steps": ["打开"], "priority": 2, "version_id": avid})
        orphan_id = json.loads(orphan_body).get("id")
        _, _, orphan_a = api("POST", "/api/test/assignments",
                              {"case_ids": [orphan_id], "person_id": pid2,
                               "version_id": avid})
        orphan_aid = (json.loads(orphan_a).get("ids") or [None])[0]
        st_or, _, or_body = api("POST", "/api/test/runs", {
            "case_id": orphan_id, "person_id": pid2, "station_id": sid,
            "assignment_id": orphan_aid, "version_id": avid})
        orphan_rid = json.loads(or_body).get("run_id")
        st_of, _, _ = api("POST", "/api/test/runs/%s/result" % orphan_rid,
                          {"status": "pass"})
        conn = sqlite3.connect(str(db))
        conn.execute("DELETE FROM assignments WHERE id=?", (orphan_aid,))
        conn.commit()
        conn.close()
        sum_orphan = json.loads(api(
            "GET", "/api/test/assignments/summary?version_id=%s" % avid)[2])
        as_ids2, un_ids2 = _scope_ids("assigned"), _scope_ids("unassigned")
        check("run without assignment row still counts as assigned",
              st_or == 201 and st_of == 200 and orphan_id in as_ids2
              and orphan_id not in un_ids2
              and sum_orphan.get("assigned") == len(as_ids2)
              and sum_orphan.get("unassigned") == len(un_ids2)
              and sum_orphan.get("assigned") + sum_orphan.get("unassigned")
              == sum_orphan.get("total"),
              "run=%s assigned_view=%s unassigned_view=%s summary=%s" %
              (orphan_rid, orphan_id in as_ids2, orphan_id in un_ids2,
               {k: sum_orphan.get(k) for k in ("total", "assigned", "unassigned")}))

        # 取消分配（state=2）不再占用已分配：只剩取消记录且没跑过的用例回到未分配。
        _, _, rev_body = api("POST", "/api/test/cases", {
            "suite": "自测套件", "title": "取消后回未分配 " + tag,
            "case_type": "功能", "module_l1": "导入模块",
            "steps": ["打开"], "priority": 2, "version_id": avid})
        rev_id = json.loads(rev_body).get("id")
        _, _, rev_a = api("POST", "/api/test/assignments",
                          {"case_ids": [rev_id], "person_id": pid2,
                           "version_id": avid, "station_id": sid})
        rev_aid = (json.loads(rev_a).get("ids") or [None])[0]
        st_rev_del, _, _ = api("DELETE", "/api/test/assignments/%s" % rev_aid)
        rev_un_ids = _scope_ids("unassigned")
        rev_as_ids = _scope_ids("assigned")
        _, _, rev_a2 = api("POST", "/api/test/assignments",
                           {"case_ids": [rev_id], "person_id": pid3,
                            "version_id": avid, "station_id": 0})
        rev_aid2 = (json.loads(rev_a2).get("ids") or [None])[0]
        sum_rev = json.loads(api(
            "GET", "/api/test/assignments/summary?version_id=%s" % avid)[2])
        check("cancelling an assignment returns the case to unassigned",
              st_rev_del == 200 and rev_id in rev_un_ids
              and rev_id not in rev_as_ids
              and bool(rev_aid2) and rev_id in _scope_ids("assigned")
              and sum_rev.get("assigned") == len(_scope_ids("assigned"))
              and sum_rev.get("assigned") + sum_rev.get("unassigned")
              == sum_rev.get("total"),
              "cancel=%s back_to_unassigned=%s reassign=%s summary=%s" %
              (st_rev_del, rev_id in rev_un_ids, rev_aid2,
               {k: sum_rev.get(k) for k in ("assigned", "unassigned", "total")}))

        # 取消后只要别人还有已执行记录，仍留在已分配。
        _, _, keep_body = api("POST", "/api/test/cases", {
            "suite": "自测套件", "title": "取消但别人已跑 " + tag,
            "case_type": "功能", "module_l1": "导入模块",
            "steps": ["打开"], "priority": 2, "version_id": avid})
        keep_id = json.loads(keep_body).get("id")
        _, _, keep_a = api("POST", "/api/test/assignments",
                           {"case_ids": [keep_id], "person_id": pid2,
                            "version_id": avid, "station_id": sid})
        keep_aid = (json.loads(keep_a).get("ids") or [None])[0]
        _, _, keep_run = api("POST", "/api/test/runs", {
            "case_id": keep_id, "person_id": pid2, "station_id": sid,
            "assignment_id": keep_aid, "version_id": avid})
        keep_rid = json.loads(keep_run).get("run_id")
        api("POST", "/api/test/runs/%s/result" % keep_rid, {"status": "pass"})
        _, _, keep_a3 = api("POST", "/api/test/assignments",
                            {"case_ids": [keep_id], "person_id": pid3,
                             "version_id": avid, "station_id": sid})
        keep_a3_id = (json.loads(keep_a3).get("ids") or [None])[0]
        st_keep_del, _, _ = api("DELETE", "/api/test/assignments/%s" % keep_a3_id)
        keep_as = _scope_ids("assigned")
        check("cancelled case stays assigned while another person has run it",
              st_keep_del == 200 and keep_id in keep_as
              and keep_id not in _scope_ids("unassigned"),
              "cancel=%s stay_assigned=%s" % (st_keep_del, keep_id in keep_as))

        # 取消后只要别人还有待办，也仍留在已分配（构造双待办后取消其中一条）。
        _, _, keep2_body = api("POST", "/api/test/cases", {
            "suite": "自测套件", "title": "取消但别人有待办 " + tag,
            "case_type": "功能", "module_l1": "导入模块",
            "steps": ["打开"], "priority": 2, "version_id": avid})
        keep2_id = json.loads(keep2_body).get("id")
        conn = sqlite3.connect(str(db))
        keep2_a1 = conn.execute(
            "INSERT INTO assignments(case_id,person_id,assigned_at,due_at,state,"
            "version_id,station_id) VALUES(?,?,?,?,0,?,?)",
            (keep2_id, pid2, time.time(), None, avid, sid)).lastrowid
        keep2_a2 = conn.execute(
            "INSERT INTO assignments(case_id,person_id,assigned_at,due_at,state,"
            "version_id,station_id) VALUES(?,?,?,?,0,?,?)",
            (keep2_id, pid3, time.time(), None, avid, sid)).lastrowid
        conn.commit()
        conn.close()
        st_k2_del, _, _ = api("DELETE", "/api/test/assignments/%s" % keep2_a2)
        check("cancelled case stays assigned while another person still has a todo",
              st_k2_del == 200 and keep2_id in _scope_ids("assigned")
              and keep2_id not in _scope_ids("unassigned"),
              "cancel=%s keep_row=%s" % (st_k2_del, keep2_a1))

        # ---- 缺陷回归（P1）：默认人 / 互斥 / 改派 / 回写 / 统计隔离 ----------
        def _bug_verifying(bug_id):
            for step in ("confirmed", "fixing", "verifying"):
                api_auth("POST", "/api/test/bugs/%s/state" % bug_id,
                         {"state": step})

        _bug_verifying(bug["id"])
        # 让缺陷挂上来源 run（工位 sid），用来验证「没指定工位时按来源 run 兜底」。
        conn = sqlite3.connect(str(db))
        try:
            conn.execute("UPDATE bugs SET run_id=? WHERE id=?", (rid, bug["id"]))
            conn.commit()
        finally:
            conn.close()
        st_reg, _, reg_body = api_auth(
            "POST", "/api/test/bugs/%s/regression" % bug["id"], {})
        reg = json.loads(reg_body).get("assignment") or {}
        check("regression defaults to the bug reporter",
              st_reg == 201
              and reg.get("person_id") == bug.get("reporter_person_id")
              and reg.get("kind") == "regression"
              and reg.get("bug_id") == bug["id"]
              and reg.get("assignment_id") == reg.get("id"),
              "status=%s person=%s reporter=%s" %
              (st_reg, reg.get("person_id"), bug.get("reporter_person_id")))
        check("regression assignment only picks a person (station left empty)",
              int(reg.get("station_id") or 0) == 0,
              "station=%s expected=0" % reg.get("station_id"))
        reg_aid = reg.get("id")

        # 「没工位的回归仍下发本人」放到文件末尾验证：带 station_id 的请求
        # 会记成 app 心跳，提前做会污染 connections 的离线断言。

        st_par, _, par_body = api_auth(
            "POST", "/api/test/bugs/%s/regression" % bug["id"],
            {"person_id": pid2})
        check("parallel regression on one bug is refused with 409",
              st_par == 409
              and json.loads(par_body).get("error") == "regression_exists",
              "status=%s body=%s" % (st_par, par_body[:80]))

        st_re, _, re_body = api_auth(
            "POST", "/api/test/bugs/%s/regression" % bug["id"],
            {"person_id": pid2, "reassign": True})
        re = json.loads(re_body)
        new_aid = (re.get("assignment") or {}).get("id")
        conn = sqlite3.connect(str(db))
        try:
            old_state = conn.execute("SELECT state FROM assignments WHERE id=?",
                                     (reg_aid,)).fetchone()[0]
            active_reg = conn.execute(
                "SELECT COUNT(*) FROM assignments WHERE kind='regression' "
                "AND bug_id=? AND state IN (0,1)", (bug["id"],)).fetchone()[0]
        finally:
            conn.close()
        check("reassign cancels the old regression and keeps one active task",
              st_re == 201 and reg_aid in (re.get("moved") or [])
              and old_state == 2 and active_reg == 1
              and new_aid != reg_aid
              and (re.get("assignment") or {}).get("person_id") == pid2,
              "status=%s moved=%s old_state=%s active=%s" %
              (st_re, re.get("moved"), old_state, active_reg))

        st_rr, _, rr_body = api("POST", "/api/test/assignments/%s/rerun" % new_aid,
                                {"station_id": sid})
        reg_rid = json.loads(rr_body).get("run_id")
        check("regression rerun creates a regression run without old history",
              st_rr == 201 and bool(reg_rid)
              and json.loads(rr_body).get("kind") == "regression",
              "status=%s run=%s" % (st_rr, reg_rid))

        stats_before = json.loads(api_auth("GET", "/api/test/stats/summary")[2])
        st_pass, _, pass_body = api_auth(
            "POST", "/api/test/bugs/%s/regression/result" % bug["id"],
            {"assignment_id": new_aid, "run_id": reg_rid,
             "result": "pass", "comment": "复测通过"})
        passed_bug = json.loads(pass_body).get("bug") or {}
        _, _, ev_body = api_auth("GET", "/api/test/bugs/%s" % bug["id"])
        evs = json.loads(ev_body).get("events") or []
        reg_ev = next((e for e in reversed(evs)
                       if e.get("event_type") == "regression"
                       and e.get("to_state") in ("closed", "fixing")), {})
        check("regression pass closes the bug with a regression event + run_id",
              st_pass == 200 and passed_bug.get("state") == "closed"
              and reg_ev.get("to_state") == "closed"
              and reg_ev.get("run_id") == reg_rid,
              "status=%s state=%s event=%s run=%s" %
              (st_pass, passed_bug.get("state"), reg_ev.get("to_state"),
               reg_ev.get("run_id")))

        # ---- V1 缺陷流程：审核 / 批次 / 回填 / 重开 / 作废 ---------------
        st_cust, _, cust_body = api_auth("POST", "/api/test/bug-customers", {
            "name": "自测客户-" + tag, "code": "CUS"})
        cust = (json.loads(cust_body) or {}).get("customer") or {}
        check("V1 customer registry create",
              st_cust == 201 and bool(cust.get("id")),
              "status=%s body=%s" % (st_cust, cust_body[:80]))

        st_fb, _, fb_body = api_auth("POST", "/api/test/bugs", {
            "title": "流程缺陷-" + tag, "severity": "major",
            "description": "V1 手动闭环", "version_id": avid})
        flow_bug = (json.loads(fb_body) or {}).get("bug") or {}
        fid = int(flow_bug.get("id") or 0)
        check("manual bug stores the selected version",
              st_fb == 201 and int(flow_bug.get("version_id") or 0) == avid
              and flow_bug.get("stage") == "pending_review",
              "status=%s version=%s stage=%s" %
              (st_fb, flow_bug.get("version_id"), flow_bug.get("stage")))

        st_rv, _, rv_body = api_auth(
            "POST", "/api/test/bugs/%s/review" % fid,
            {"decision": "approve", "severity": "critical"})
        rv_bug = (json.loads(rv_body) or {}).get("bug") or {}
        check("review approve moves to to_send and corrects severity",
              st_rv == 200 and rv_bug.get("stage") == "to_send"
              and rv_bug.get("severity") == "critical",
              "status=%s stage=%s sev=%s" %
              (st_rv, rv_bug.get("stage"), rv_bug.get("severity")))
        st_rv2, _, _ = api_auth(
            "POST", "/api/test/bugs/%s/review" % fid, {"decision": "approve"})
        check("reviewing the same bug twice returns not_reviewable",
              st_rv2 == 409, "status=%s" % st_rv2)

        st_bt, _, bt_body = api_auth("POST", "/api/test/bug-batches", {
            "customer_id": cust.get("id"), "version_id": avid,
            "bug_ids": [fid]})
        batch = (json.loads(bt_body) or {}).get("batch") or {}
        flow_bid = int(batch.get("id") or 0)
        check("send-customer batch is created as draft",
              st_bt == 201 and flow_bid > 0 and batch.get("state") == "draft"
              and batch.get("item_count") == 1,
              "status=%s body=%s" % (st_bt, bt_body[:100]))

        st_exp, exp_hdr, exp_blob = api_auth(
            "GET", "/api/test/bug-batches/%s/export?format=xlsx" % flow_bid)
        check("batch export returns a real xlsx",
              st_exp == 200 and exp_blob[:2] == b"PK",
              "status=%s bytes=%s" % (st_exp, len(exp_blob)))

        st_sb, _, sb_body = api_auth(
            "POST", "/api/test/bug-batches/%s/submit" % flow_bid, {})
        sb_bug = (json.loads(sb_body) or {}).get("items") or []
        check("batch submit moves its bugs to sent",
              st_sb == 200 and sb_bug
              and sb_bug[0].get("bug_stage") == "sent",
              "status=%s stage=%s" %
              (st_sb, (sb_bug[0] or {}).get("bug_stage") if sb_bug else ""))

        st_ext, _, ext_body = api_auth(
            "POST", "/api/test/bugs/%s/external" % fid,
            {"issue_no": "CUS-1001", "status": "sent"})
        ext_bug = (json.loads(ext_body) or {}).get("bug") or {}
        check("single bug issue number fill keeps sent stage",
              st_ext == 200 and ext_bug.get("external_issue_no") == "CUS-1001"
              and ext_bug.get("stage") == "sent",
              "status=%s issue=%s stage=%s" %
              (st_ext, ext_bug.get("external_issue_no"), ext_bug.get("stage")))

        st_dup, _, dup_body = api_auth(
            "POST", "/api/test/bugs/%s/external" % fid,
            {"issue_no": "CUS-2002", "status": "sent"})
        check("a bug cannot open a second customer issue without replace",
              st_dup == 409
              and (json.loads(dup_body) or {}).get("error") == "bug_link_exists",
              "status=%s body=%s" % (st_dup, dup_body[:100]))

        _, _, flow_detail = api_auth("GET", "/api/test/bugs/%s" % fid)
        flow_bug = (json.loads(flow_detail) or {}).get("bug") or {}
        st_fill, _, fill_body = api_auth(
            "POST", "/api/test/bug-batches/%s/issues" % flow_bid,
            {"pairs": [{"bug_no": flow_bug.get("bug_no"),
                        "issue_no": "CUS-1001"}], "status": "fixed"})
        fill_bug = (json.loads(
            api_auth("GET", "/api/test/bugs/%s" % fid)[2]) or {}).get("bug") or {}
        check("batch fill fixed moves the bug to to_regress",
              st_fill == 200 and (json.loads(fill_body) or {}).get("updated") == 1
              and fill_bug.get("stage") == "to_regress",
              "status=%s stage=%s body=%s" %
              (st_fill, fill_bug.get("stage"), fill_body[:100]))

        st_ro, _, ro_body = api_auth(
            "POST", "/api/test/bugs/%s/reopen" % bug["id"],
            {"reason": "客户又复现", "to": "to_regress"})
        ro_bug = (json.loads(ro_body) or {}).get("bug") or {}
        check("closed bug reopens to to_regress with a reason",
              st_ro == 200 and ro_bug.get("stage") == "to_regress"
              and int(ro_bug.get("reopened_count") or 0) >= 1,
              "status=%s stage=%s reopened=%s" %
              (st_ro, ro_bug.get("stage"), ro_bug.get("reopened_count")))

        st_cn, _, cn_body = api_auth(
            "POST", "/api/test/bugs/%s/cancel" % bug["id"],
            {"reason": "需求取消"})
        cn_bug = (json.loads(cn_body) or {}).get("bug") or {}
        check("bug cancel requires a reason and lands in cancelled",
              st_cn == 200 and cn_bug.get("stage") == "cancelled"
              and cn_bug.get("state") == "rejected",
              "status=%s stage=%s state=%s" %
              (st_cn, cn_bug.get("stage"), cn_bug.get("state")))
        st_cn2, _, _ = api_auth(
            "POST", "/api/test/bugs/%s/cancel" % bug["id"], {"reason": "再次作废"})
        check("cancelled bug cannot be cancelled twice", st_cn2 == 409,
              "status=%s" % st_cn2)

        st_met, _, met_body = api_auth(
            "GET", "/api/test/bug-metrics?project_id=%s" % pid0)
        metrics = json.loads(met_body) or {}
        check("bug flow metrics returns a cutoff and no fabricated averages",
              st_met == 200 and metrics.get("cutoff", 0) > 0
              and "avg_review_hours" in metrics,
              "status=%s body=%s" % (st_met, met_body[:120]))

        tester_principal = {"role": "tester", "person_id": pid,
                            "legacy": False}
        lead_principal = {"role": "lead", "person_id": pid, "legacy": False}
        admin_principal = {"role": "admin", "person_id": pid, "legacy": False}
        perm_cases = [
            (tester_principal, "GET", "bugs/stages", ""),
            (tester_principal, "POST", "bugs/%s/submit" % fid, ""),
            (tester_principal, "PUT", "bugs/%s" % fid, ""),
            (tester_principal, "POST", "bugs/%s/review" % fid, "forbidden"),
            (tester_principal, "POST", "bug-batches", "forbidden"),
            (tester_principal, "POST", "regressions/assign", "forbidden"),
            (lead_principal, "POST", "bugs/%s/review" % fid, ""),
            (lead_principal, "POST", "bug-batches", ""),
            (lead_principal, "POST", "bug-customers", "forbidden"),
            (lead_principal, "DELETE", "bugs/%s" % fid, "forbidden"),
            (admin_principal, "DELETE", "bugs/%s" % fid, ""),
            (admin_principal, "POST", "bug-customers", ""),
        ]
        perm_bad = [(p[0]["role"], p[1], p[2], p[3],
                     testapi._permission_problem(*p[:3]))
                    for p in perm_cases
                    if testapi._permission_problem(*p[:3]) != p[3]]
        check("V1 permissions match design 6.3", not perm_bad, "bad=%s" % perm_bad)

        stats_after = json.loads(api_auth("GET", "/api/test/stats/summary")[2])
        check("regression runs stay out of executed/pass-rate stats",
              stats_after.get("executed") == stats_before.get("executed")
              and stats_after.get("pass") == stats_before.get("pass")
              and stats_after.get("regression_runs", 0) >= 1
              and stats_after.get("regression_pass", 0) >= 1
              and stats_after.get("regression_pass_rate") == 1.0,
              "executed=%s/%s pass=%s/%s reg=%s" %
              (stats_before.get("executed"), stats_after.get("executed"),
               stats_before.get("pass"), stats_after.get("pass"),
               stats_after.get("regression_runs")))

        _, _, latest_body = api("GET", "/api/test/results?case_id=%s" % cid)
        latest_rows = json.loads(latest_body).get("results") or []
        _, _, kind_body = api("GET", "/api/test/results?case_id=%s&kind=regression" % cid)
        kind_rows = json.loads(kind_body).get("results") or []
        check("latest execution never becomes a regression run",
              all(r.get("kind") == "case" for r in latest_rows)
              and reg_rid not in [r.get("run_id") for r in latest_rows]
              and {r.get("person_id") for r in latest_rows} == {pid, pid2}
              and [r.get("run_id") for r in kind_rows] == [reg_rid],
              "latest=%s kind_rows=%s" %
              ([(r.get("person_id"), r.get("run_id"), r.get("kind"))
                for r in latest_rows], [r.get("run_id") for r in kind_rows]))

        # 不建 run 的纯验证回归：fail 直接回「修复中」，原因写事件备注。
        _, _, b2_body = api_auth("POST", "/api/test/bugs", {
            "title": "回归不通过自测 " + tag, "severity": "major", "case_id": cid})
        bug2 = json.loads(b2_body).get("bug") or {}
        _bug_verifying(bug2.get("id"))
        _, _, a2_body = api_auth(
            "POST", "/api/test/bugs/%s/regression" % bug2.get("id"),
            {"person_id": pid3})
        a2 = json.loads(a2_body).get("assignment") or {}
        a2_id = a2.get("id")
        _, _, t_old_body = api(
            "GET", "/api/test/tasks?person_id=%s&client_version=0.3.1" % pid3)
        _, _, t_new_body = api(
            "GET", "/api/test/tasks?person_id=%s&client_version=0.3.16" % pid3)
        old_regs = [t for t in (json.loads(t_old_body).get("todo") or [])
                    if t.get("kind") == "regression"]
        new_regs = [t for t in (json.loads(t_new_body).get("todo") or [])
                    if t.get("kind") == "regression"]
        check("old client versions never receive regression tasks",
              st_reg == 201 and a2_id and not old_regs
              and any(t.get("bug_id") == bug2.get("id")
                      and (t.get("bug") or {}).get("id") == bug2.get("id")
                      and (t.get("bug") or {}).get("bug_no")
                      for t in new_regs),
              "old=%s new=%s" % (len(old_regs), len(new_regs)))

        st_fail, _, fail_body = api_auth(
            "POST", "/api/test/bugs/%s/regression/result" % bug2.get("id"),
            {"assignment_id": a2_id, "result": "fail",
             "comment": "复测 10 次仍出现"})
        failed_bug = json.loads(fail_body).get("bug") or {}
        _, _, ev2_body = api_auth("GET", "/api/test/bugs/%s" % bug2.get("id"))
        ev2 = next((e for e in json.loads(ev2_body).get("events") or []
                    if e.get("event_type") == "regression"), {})
        conn = sqlite3.connect(str(db))
        try:
            a2_state = conn.execute("SELECT state FROM assignments WHERE id=?",
                                    (a2_id,)).fetchone()[0]
        finally:
            conn.close()
        check("regression fail without a run returns the bug to fixing",
              st_fail == 200 and failed_bug.get("state") == "fixing"
              and ev2.get("to_state") == "fixing" and ev2.get("run_id") == ""
              and "复测 10 次" in (ev2.get("comment") or "")
              and a2_state == 2,
              "status=%s state=%s assignment=%s" %
              (st_fail, failed_bug.get("state"), a2_state))

        _, _, mine_body = api_auth("GET", "/api/test/bugs/mine")
        mine = json.loads(mine_body)
        check("bugs/mine uses the bugs wrap key with a regression summary",
              isinstance(mine.get("bugs"), list)
              and any(b.get("id") == bug2.get("id")
                      and isinstance(b.get("regression"), dict)
                      for b in mine.get("bugs") or []),
              "total=%s" % mine.get("total"))

        # 我提的 bug 按项目 / 版本 / 模块筛选（执行端「缺陷管理」筛选条）
        _, _, mb_body = api_auth("POST", "/api/test/bugs", {
            "title": "模块筛选自测 " + tag, "severity": "minor", "case_id": cid2})
        mbug = json.loads(mb_body).get("bug") or {}
        mproj, mver = mbug.get("project_id"), mbug.get("version_id")
        _, _, m_all_body = api_auth(
            "GET", "/api/test/bugs/mine?project_id=%s&version_id=%s" % (mproj, mver))
        m_all = json.loads(m_all_body)
        _, _, m_hit_body = api_auth(
            "GET", "/api/test/bugs/mine?project_id=%s&version_id=%s&module=%s"
            % (mproj, mver, urllib.parse.quote("冷启动")))
        m_hit = json.loads(m_hit_body)
        check("bugs/mine filters by project/version and lists module options",
              m_all.get("total", 0) >= 1
              and "冷启动 / 登录" in (m_all.get("modules") or [])
              and mbug.get("id") in [b.get("id") for b in m_hit.get("bugs") or []]
              and all((b.get("module_snapshot") or "").startswith("冷启动")
                      for b in m_hit.get("bugs") or []),
              "project=%s version=%s modules=%s hit=%s" %
              (mproj, mver, m_all.get("modules"), len(m_hit.get("bugs") or [])))
        _, _, m_miss_body = api_auth(
            "GET", "/api/test/bugs/mine?module=%s" % urllib.parse.quote("不存在的模块"))
        check("bugs/mine module filter excludes non-matching modules",
              json.loads(m_miss_body).get("total") == 0,
              "total=%s" % json.loads(m_miss_body).get("total"))

        # tester 权限：被指派的回归人可以看详情，但不能分配回归。
        tuser = "sttester" + tag
        tpass = "Tester-selftest"
        st_acc, _, _ = api_auth("POST", "/api/auth/accounts", {
            "username": tuser, "password": tpass, "role": "tester",
            "person_id": pid3, "must_change_password": False})
        st_tlogin, _, tlogin = api("POST", "/api/auth/login",
                                   {"username": tuser, "password": tpass})
        ttok = json.loads(tlogin).get("token") or ""
        st_tdetail, _, _ = api("GET", "/api/test/bugs/%s" % bug2.get("id"),
                               headers={"Authorization": "Bearer " + ttok})
        st_tassign, _, _ = api("POST", "/api/test/bugs/%s/regression" % bug2.get("id"),
                               {"person_id": pid3},
                               headers={"Authorization": "Bearer " + ttok})
        check("tester can read an assigned regression bug but cannot assign",
              st_acc in (200, 201) and st_tlogin == 200 and bool(ttok)
              and st_tdetail == 200 and st_tassign == 403,
              "account=%s login=%s detail=%s assign=%s" %
              (st_acc, st_tlogin, st_tdetail, st_tassign))


        conn = sqlite3.connect(str(db))
        linked = conn.execute("SELECT case_run_id FROM sessions WHERE id=?",
                              (run_session,)).fetchone()
        conn.close()
        check("test session carries case_run_id",
              linked is not None and linked[0] == rid,
              "session=%s case_run_id=%s" % (run_session, linked[0] if linked else None))

        with urllib.request.urlopen(legacy_url("/api/csv?session=" + run_session),
                                    timeout=3) as resp:
            csv_rows = len(resp.read().decode("utf-8-sig").strip().splitlines()) - 1
        check("test perf summary matches csv",
              perf.get("samples") == csv_rows and csv_rows >= 2,
              "samples=%s csv=%s" % (perf.get("samples"), csv_rows))

        replay = row.get("replay") or ""
        with urllib.request.urlopen(BASE + "/", timeout=3) as resp:
            dash_html = resp.read().decode("utf-8", "replace")
        check("test dashboard replay link",
              replay.startswith("/?token=") and ("#session=" + run_session) in replay
              and "app.js" in dash_html,
              replay)

        # Artifacts: one run = one group; age/size caps must drop groups whole.
        purge_dir = tmp / "purge-artifacts"
        purge_dir.mkdir(exist_ok=True)
        pstore = Store(str(tmp / "purge.db"))
        now = time.time()
        old_run, new_run = "20260101-010101-aaaa", "20260202-020202-bbbb"
        for run_id in (old_run, new_run):
            pstore.create_run(run_id, 1, 1, 1, "DEV-P")
        # 二期口径：未结单不清理；保留测试先结单。
        pstore.db.execute("UPDATE runs SET status='fail' WHERE id IN (?,?)",
                          (old_run, new_run))
        # 保留期按采集时间（run.started_at）计算，不能只靠文件 mtime。
        pstore.db.execute("UPDATE runs SET started_at=? WHERE id=?",
                          (now - 10 * 86400, old_run))
        pstore.db.execute("UPDATE runs SET started_at=? WHERE id=?",
                          (now - 3600, new_run))
        pstore.db.commit()
        old_files = [old_run + ".mp4", old_run + "-01.mp4", old_run + "-02.mp4"]
        fresh_files = [new_run + ".mp4", new_run + "-01.mp4"]
        for name in old_files + fresh_files:
            path = purge_dir / name
            path.write_bytes(b"x" * 1024)
            if name.startswith(old_run):
                os.utime(path, (now - 10 * 86400, now - 10 * 86400))
        pstore.set_run_video(old_run, old_run + ".mp4", 3 * 1024)
        pstore.set_run_video(new_run, new_run + ".mp4", 2 * 1024)
        by_age = testapi.purge_artifacts(pstore, days=3, limit_gb=0,
                                         artifacts=purge_dir, now=now)
        old_left = [n for n in old_files if (purge_dir / n).exists()]
        fresh_left = [n for n in fresh_files if (purge_dir / n).exists()]
        state_old = pstore.get_run(old_run)["video_state"]
        state_new = pstore.get_run(new_run)["video_state"]
        by_size = testapi.purge_artifacts(pstore, days=0, limit_gb=0.000001,
                                          artifacts=purge_dir, now=now)
        check("test artifact retention drops whole run groups",
              not old_left and fresh_left == fresh_files and state_old == "expired"
              and state_new == "uploaded" and len(by_age["removed"]) == 3
              and by_size["groups_removed"] == 1 and not list(purge_dir.glob("*.mp4")),
              "old_left=%s fresh=%d states=%s/%s" %
              (old_left, len(fresh_left), state_old, state_new))
        # 录制端只有在 rec_stop 明确 keep=true（fail）时才上传，其余结果删本地。
        m_fail = testapi.rec_command_message(
            pstore, {"id": old_run, "case_id": 1, "status": "fail"}, "stop")
        m_pass = testapi.rec_command_message(
            pstore, {"id": old_run, "case_id": 1, "status": "pass"}, "stop")
        check("rec_stop tells the recorder whether to keep footage",
              m_fail.get("keep") is True and m_fail.get("status") == "fail"
              and m_pass.get("keep") is False and m_pass.get("status") == "pass",
              "fail=%s pass=%s" % (m_fail.get("keep"), m_pass.get("keep")))
        pstore.db.close()

        # --- recorder APK channel: hello / rec_start / rec_stop / replay ----
        station_id = station["id"]
        rec_messages = []

        def open_recorder(sink):
            client = WSClient(
                "ws://127.0.0.1:%d/ws?role=recorder&token=%s" % (PORT, TOKEN),
                on_message=lambda c, m: sink.append(m))
            threading.Thread(target=client.run, daemon=True).start()
            end = time.time() + 5
            while time.time() < end and not client.is_connected():
                time.sleep(0.1)
            return client

        def wait_rec(kind, run_id, timeout=4):
            end = time.time() + timeout
            while time.time() < end:
                hit = next((m for m in rec_messages
                            if m.get("type") == kind and m.get("run_id") == run_id), None)
                if hit:
                    return hit
                time.sleep(0.1)
            return None

        recorder = open_recorder(rec_messages)
        recorder.send_json({"type": "hello", "station_id": station_id,
                            "device": dev0})
        end = time.time() + 3
        while time.time() < end and not any(
                m.get("type") == "rec_hello_ack" for m in rec_messages):
            time.sleep(0.1)
        _, _, boot_body = api("GET", "/api/test/bootstrap")
        rec_online = next((s.get("recorder_online")
                           for s in json.loads(boot_body).get("stations", [])
                           if s.get("id") == station_id), None)
        check("test recorder registers station",
              recorder.is_connected() and rec_online is True,
              "station=%s online=%s" % (station_id, rec_online))

        st_r2, _, body_r2 = api("POST", "/api/test/runs",
                                {"case_id": cid, "person_id": pid,
                                 "station_id": station_id, "version_id": avid})
        run2 = json.loads(body_r2)
        rid2 = run2.get("run_id")
        start_msg = wait_rec("rec_start", rid2)
        api("POST", "/api/test/runs/%s/result" % rid2, {"status": "pass"})
        stop_msg = wait_rec("rec_stop", rid2)
        check("test run relays rec_start and rec_stop",
              st_r2 == 201 and run2.get("recorder_online") is True
              and start_msg is not None and start_msg.get("action") == "start"
              and start_msg.get("station_id") == station_id
              and stop_msg is not None and stop_msg.get("action") == "stop",
              "start=%s stop=%s" % (bool(start_msg), bool(stop_msg)))

        # Offline recorder: a finished run keeps stop_pending, replayed on hello.
        recorder.stop()
        time.sleep(0.6)
        st_r3, _, body_r3 = api("POST", "/api/test/runs",
                                {"case_id": cid, "person_id": pid,
                                 "station_id": station_id, "version_id": avid})
        run3 = json.loads(body_r3)
        rid3 = run3.get("run_id")
        api("POST", "/api/test/runs/%s/result" % rid3, {"status": "pass"})
        rec_messages2 = []
        recorder2 = open_recorder(rec_messages2)
        recorder2.send_json({"type": "hello", "station_id": station_id,
                             "device": dev0})
        end = time.time() + 4
        replay_stop = None
        while time.time() < end:
            replay_stop = next((m for m in rec_messages2
                                if m.get("type") == "rec_stop"
                                and m.get("run_id") == rid3), None)
            if replay_stop:
                break
            time.sleep(0.1)
        check("test recorder reconnect replays stop",
              st_r3 == 201 and run3.get("recorder_online") is False
              and replay_stop is not None,
              "run=%s online=%s replay=%s" %
              (rid3, run3.get("recorder_online"), bool(replay_stop)))

        # Acknowledge it, reconnect again: the stop must not be repeated.
        recorder2.send_json({"type": "rec_event", "run_id": rid3,
                             "event": "stopped"})
        time.sleep(0.4)
        recorder2.stop()
        time.sleep(0.6)
        rec_messages3 = []
        recorder3 = open_recorder(rec_messages3)
        recorder3.send_json({"type": "hello", "station_id": station_id,
                             "device": dev0})
        time.sleep(1.2)
        dup_stop = any(m.get("type") == "rec_stop" and m.get("run_id") == rid3
                       for m in rec_messages3)
        check("test acknowledged stop is not repeated", not dup_stop,
              "duplicate=%s" % dup_stop)

        # --- connection overview: app=HTTP window, agent/recorder=WS ---------
        def conn_row(station):
            _, _, body = api("GET", "/api/test/connections")
            data = json.loads(body)
            row = next((r for r in data.get("rows", [])
                        if r.get("station_id") == station), {})
            return data, row

        data_c1, row_c1 = conn_row(station_id)
        rules = data_c1.get("rules") or {}
        check("connections: app offline until it identifies its station",
              row_c1.get("agent", {}).get("online") is True
              and row_c1.get("recorder", {}).get("online") is True
              and row_c1.get("app", {}).get("online") is False
              and row_c1.get("app", {}).get("never") is True
              and rules.get("app_online_seconds") == 60
              and rules.get("agent_basis") == "ws"
              and rules.get("recorder_basis") == "ws",
              "agent=%s recorder=%s app=%s" %
              (row_c1.get("agent", {}).get("online"),
               row_c1.get("recorder", {}).get("online"), row_c1.get("app")))

        api("GET", "/api/test/bootstrap",
            headers={"X-PerfBox-Station": str(station_id)})
        _, row_c2 = conn_row(station_id)
        check("connections: one app request marks it online",
              row_c2.get("app", {}).get("online") is True
              and row_c2.get("app", {}).get("ago_s") == 0
              and row_c2.get("app", {}).get("never") is False,
              "app=%s" % (row_c2.get("app"),))

        # --- 工位心跳：独立落库，在线只看这条记录 ---------------------------
        check("connections: old app request becomes a compatible heartbeat",
              (row_c2.get("app") or {}).get("beat_source") == "request"
              and ((row_c2.get("app") or {}).get("beat_count") or 0) >= 1,
              "app=%s" % (row_c2.get("app"),))
        st_hb, _, body_hb = api(
            "POST", "/api/test/stations/heartbeat",
            headers={"X-PerfBox-Station": str(station_id)})
        hb = json.loads(body_hb)
        check("heartbeat: dedicated app beat is accepted and counted",
              st_hb == 200 and hb.get("ok") is True
              and hb.get("station_id") == station_id
              and hb.get("source") == "app"
              and (hb.get("beat_count") or 0) >= 2
              and hb.get("online_seconds") == 60,
              "status=%s body=%s" % (st_hb, body_hb[:200]))
        _, row_hb = conn_row(station_id)
        app_hb = row_hb.get("app") or {}
        check("connections: app light follows the stored heartbeat",
              app_hb.get("online") is True
              and app_hb.get("beat_source") == "app"
              and (app_hb.get("beat_count") or 0) >= 2,
              "app=%s" % (app_hb,))
        hb_conn = sqlite3.connect(str(db))
        try:
            hbrow = hb_conn.execute(
                "SELECT last_beat,source,beat_count FROM station_heartbeats "
                "WHERE station_id=?", (station_id,)).fetchone()
            app_seen_row = hb_conn.execute(
                "SELECT app_seen FROM stations WHERE id=?",
                (station_id,)).fetchone()
        finally:
            hb_conn.close()
        check("heartbeat: persisted in its own table, not inferred",
              bool(hbrow) and (hbrow[0] or 0) > 0 and hbrow[1] == "app"
              and (hbrow[2] or 0) >= 2,
              "row=%s" % (hbrow,))
        check("heartbeat: legacy stations.app_seen column keeps working",
              bool(app_seen_row) and (app_seen_row[0] or 0) > 0,
              "app_seen=%s" % (app_seen_row,))
        check("heartbeat: rules advertise the heartbeat basis",
              (data_c1.get("rules") or {}).get("app_basis") == "heartbeat"
              and (data_c1.get("rules") or {}).get("app_heartbeat_path")
              == "/api/test/stations/heartbeat",
              "rules=%s" % (data_c1.get("rules"),))
        st_nb, _, body_nb = api("POST", "/api/test/stations/heartbeat")
        check("heartbeat: no station identity is rejected",
              st_nb == 400
              and json.loads(body_nb).get("error") == "station_required",
              "status=%s body=%s" % (st_nb, body_nb[:120]))
        st_ub, _, body_ub = api(
            "POST", "/api/test/stations/heartbeat?station_id=999999")
        check("heartbeat: unknown station is rejected",
              st_ub == 404
              and json.loads(body_ub).get("error") == "station_not_found",
              "status=%s body=%s" % (st_ub, body_ub[:120]))
        # 长连接复现：心跳的 `{}` 体若没被读掉，下一行会变成 `{}GET ...` 而 501。
        parts = urllib.parse.urlsplit(BASE)
        ka = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
        ka_statuses = []
        ka_error = ""
        try:
            token_q = "?token=" + urllib.parse.quote(TOKEN)
            for _ in range(3):
                ka.request("POST", "/api/test/stations/heartbeat" + token_q,
                           body=b"{}",
                           headers={"Content-Type": "application/json",
                                    "X-PerfBox-Station": str(station_id)})
                resp = ka.getresponse()
                resp.read()
                ka_statuses.append(resp.status)
                ka.request("GET", "/api/test/bootstrap" + token_q)
                resp = ka.getresponse()
                resp.read()
                ka_statuses.append(resp.status)
        except Exception as exc:  # noqa: BLE001 - the break itself is the signal
            ka_error = "%s: %s" % (type(exc).__name__, exc)
        finally:
            ka.close()
        check("heartbeat: keep-alive stays in sync after repeated beats",
              not ka_error and ka_statuses == [200] * 6,
              "statuses=%s error=%s" % (ka_statuses, ka_error))
        # 同一条长连接上，任何“handler 不关心 body”的 POST 都不能留下字节。
        ka2 = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
        ka2_statuses = []
        ka2_error = ""
        try:
            ka2.request("POST", "/api/test/no-such-route" + token_q, body=b"{}",
                        headers={"Content-Type": "application/json"})
            resp = ka2.getresponse()
            resp.read()
            ka2_statuses.append(resp.status)
            ka2.request("GET", "/api/test/bootstrap" + token_q)
            resp = ka2.getresponse()
            resp.read()
            ka2_statuses.append(resp.status)
        except Exception as exc:  # noqa: BLE001 - the break itself is the signal
            ka2_error = "%s: %s" % (type(exc).__name__, exc)
        finally:
            ka2.close()
        check("http: ignored POST body does not desync the next request",
              not ka2_error and ka2_statuses == [404, 200],
              "statuses=%s error=%s" % (ka2_statuses, ka2_error))

        # --- 执行 App 人员：存 id、显示时按人员表取名，换人即更新 -------------
        st_pa, _, body_pa = api("POST", "/api/test/persons",
                                {"name": "自测在用员-" + tag})
        pa = json.loads(body_pa).get("id")
        pb = json.loads(api("POST", "/api/test/persons",
                            {"name": "自测换班员-" + tag})[2]).get("id")
        check("connections: no person reported yet stays empty, not 'null'",
              (row_c1.get("app") or {}).get("person_recorded") is False
              and not (row_c1.get("app") or {}).get("person_name"),
              "app=%s" % (row_c1.get("app"),))
        api("GET", "/api/test/bootstrap",
            headers={"X-PerfBox-Station": str(station_id),
                     "X-PerfBox-Person": str(pa)})
        _, row_p1 = conn_row(station_id)
        app_p1 = row_p1.get("app") or {}
        check("connections: app reports who is using it",
              app_p1.get("online") is True and app_p1.get("person_id") == pa
              and app_p1.get("person_name") == "自测在用员-" + tag
              and app_p1.get("person_recorded") is True,
              "pa=%s/%s pb=%s app=%s" % (st_pa, body_pa[:120], pb, app_p1))
        api("GET", "/api/test/bootstrap",
            headers={"X-PerfBox-Station": str(station_id),
                     "X-PerfBox-Person": str(pb)})
        _, row_p2 = conn_row(station_id)
        check("connections: switching tester moves to the newest person",
              (row_p2.get("app") or {}).get("person_id") == pb
              and (row_p2.get("app") or {}).get("person_name") == "自测换班员-" + tag,
              "app=%s" % (row_p2.get("app"),))
        renamed = "自测换班改名-" + tag
        api("PUT", "/api/test/persons/%s" % pb, {"name": renamed})
        _, row_p3 = conn_row(station_id)
        check("connections: person name follows the roster (id stored, name resolved)",
              (row_p3.get("app") or {}).get("person_id") == pb
              and (row_p3.get("app") or {}).get("person_name") == renamed,
              "app=%s" % (row_p3.get("app"),))

        recorder3.stop()
        time.sleep(1.4)
        _, row_c3 = conn_row(station_id)
        rec_c3 = row_c3.get("recorder", {})
        check("connections: recorder drop turns red but keeps last-seen",
              rec_c3.get("online") is False
              and (rec_c3.get("ago_s") or 0) >= 1
              and rec_c3.get("last_seen"),
              "recorder=%s" % (rec_c3,))

        # --- 首页车间地图：状态与今日账都来自真实数据 -----------------------
        _, _, home_body = api("GET", "/api/test/home")
        home = json.loads(home_body)
        hrow = next((s for s in home.get("stations", [])
                     if s.get("station_id") == station_id), {})
        check("home: ledger and rules expose the agreed thresholds",
              (home.get("rules") or {}).get("app_online_seconds") == 60
              and isinstance((home.get("today") or {}).get("done"), int)
              and isinstance((home.get("today") or {}).get("running"), int),
              "today=%s" % (home.get("today"),))
        check("home: idle station keeps three links explicit, no fake run",
              hrow.get("state") == "idle" and hrow.get("state_text") == "空闲"
              and hrow.get("run") is None
              and set(("online", "last_seen", "ago_s", "never")) <= set(hrow.get("agent") or {}),
              "state=%s run=%s" % (hrow.get("state"), hrow.get("run")))
        check("home: recorder drop shows up without inventing progress",
              (hrow.get("recorder") or {}).get("online") is False
              and ((hrow.get("recorder") or {}).get("ago_s") or 0) >= 1,
              "recorder=%s" % (hrow.get("recorder"),))

        recorder3 = open_recorder(rec_messages3)
        recorder3.send_json({"type": "hello", "station_id": station_id,
                             "device": dev0})
        time.sleep(0.8)

        # Cancel == the run is voided ("never executed"): the row flips to
        # cancelled, the assignment goes back to todo, the perf session leaves
        # the board and the results list no longer shows the run.
        # 释放 pid3 那条从未执行的待办，否则同一用例不能再分给 pid（v1.1 一人一条）。
        api("DELETE", "/api/test/assignments/%s" % aid6)
        _, _, body_a4 = api("POST", "/api/test/assignments",
                            {"case_ids": [cid], "person_id": pid, "version_id": avid})
        aid4 = (json.loads(body_a4).get("ids") or [None])[0]
        st_r4, _, body_r4 = api("POST", "/api/test/runs",
                                {"case_id": cid, "person_id": pid,
                                 "station_id": station_id, "assignment_id": aid4,
                                 "version_id": avid})
        run4 = json.loads(body_r4)
        rid4 = run4.get("run_id")
        start4 = None
        end = time.time() + 4
        while time.time() < end and start4 is None:
            start4 = next((m for m in rec_messages3
                           if m.get("type") == "rec_start"
                           and m.get("run_id") == rid4), None)
            time.sleep(0.1)
        _, _, cancel_body = api("POST", "/api/test/runs/%s/cancel" % rid4, {})
        cancel_json = json.loads(cancel_body)
        cancel_msg = None
        end = time.time() + 4
        while time.time() < end and cancel_msg is None:
            cancel_msg = next((m for m in rec_messages3
                               if m.get("type") == "rec_cancel"
                               and m.get("run_id") == rid4), None)
            time.sleep(0.1)
        check("test run relays rec_cancel",
              st_r4 == 201 and start4 is not None and cancel_msg is not None
              and cancel_msg.get("action") == "cancel"
              and cancel_msg.get("station_id") == station_id
              and cancel_json.get("status") == "cancelled"
              and cancel_json.get("rec_state") == "cancel_pending",
              "run=%s start=%s cancel=%s state=%s" %
              (rid4, bool(start4), bool(cancel_msg),
               cancel_json.get("rec_state")))
        recorder3.send_json({"type": "rec_event", "run_id": rid4,
                             "event": "stopped", "reason": "cancelled"})
        time.sleep(0.5)
        _, _, listed = api("GET", "/api/test/results?case_id=%s" % cid)
        listed_ids = [r.get("run_id") for r in json.loads(listed).get("results", [])]
        _, _, voided = api("GET", "/api/test/results?case_id=%s&status=cancelled" % cid)
        voided_rows = json.loads(voided).get("results", [])
        check("test cancelled recorder ack sets stopped",
              bool(voided_rows) and voided_rows[0].get("rec_state") == "stopped",
              "run=%s rec_state=%s" % (rid4, voided_rows[0].get("rec_state")
                                       if voided_rows else None))
        _, _, tasks4 = api("GET", "/api/test/tasks?person_id=%s" % pid)
        tasks4_json = json.loads(tasks4)
        todo4 = [a.get("id") for a in tasks4_json.get("todo", [])]
        running4 = [r.get("run_id") for r in tasks4_json.get("running", [])]
        with urllib.request.urlopen(legacy_url("/api/sessions"), timeout=3) as resp:
            board_ids = [s.get("id") for s in json.load(resp)["sessions"]]
        session4 = run4.get("session_id") or ""
        check("test cancel voids run, releases assignment, leaves board",
              rid4 not in listed_ids
              and [r.get("run_id") for r in voided_rows] == [rid4]
              and voided_rows[0].get("status") == "cancelled"
              and aid4 in todo4 and rid4 not in running4
              and bool(session4) and session4 not in board_ids,
              "run=%s listed=%s todo=%s board_hit=%s" %
              (rid4, rid4 in listed_ids, aid4 in todo4, session4 in board_ids))

        # The voided run must not block the same assignment from starting again.
        st_r5, _, body_r5 = api("POST", "/api/test/runs",
                                {"case_id": cid, "person_id": pid,
                                 "station_id": station_id, "assignment_id": aid4,
                                 "version_id": avid})
        run5 = json.loads(body_r5)
        rid5 = run5.get("run_id")
        _, _, tasks5 = api("GET", "/api/test/tasks?person_id=%s" % pid)
        tasks5_json = json.loads(tasks5)
        todo5 = [a.get("id") for a in tasks5_json.get("todo", [])]
        running5 = [r.get("run_id") for r in tasks5_json.get("running", [])]
        st_fin5, _, _ = api("POST", "/api/test/runs/%s/result" % rid5,
                            {"status": "pass"})
        check("test voided run can be rerun with the same assignment",
              st_r5 == 201 and bool(rid5) and rid5 != rid4
              and rid5 in running5 and aid4 not in todo5 and st_fin5 == 200,
              "run=%s rerun=%s finish=%s" % (rid4, rid5, st_fin5))
        _, _, hist_c_body = api("GET", "/api/test/results/history?case_id=%s" % cid)
        hist_c_ids = [r.get("run_id") for r in json.loads(hist_c_body).get("results", [])]
        conn = sqlite3.connect(str(db))
        try:
            eff_count = conn.execute(
                "SELECT COUNT(*) FROM runs WHERE case_id=? AND status<>'cancelled' "
                "AND kind='case'",
                (cid,)).fetchone()[0]
        finally:
            conn.close()
        check("test voided run does not count as an attempt",
              rid4 not in hist_c_ids and rid5 in hist_c_ids
              and len(hist_c_ids) == eff_count,
              "ids=%s effective=%s" % (hist_c_ids, eff_count))
        recorder3.stop()

        # --- 录制机拆分：独立设备、列表/改名/指定/原因码 --------------------
        rec4_msgs = []
        rec4 = open_recorder(rec4_msgs)
        rec4_id = "selftest-rec-" + tag
        rec4.send_json({"type": "hello", "role": "recorder",
                        "recorder_id": rec4_id, "model": "LIO-AN00",
                        "name": "自测录制机", "station_id": 0,
                        "station_name": "", "device": "rec-dev-" + tag,
                        "recorder": "android", "version": "1.0.0",
                        "version_code": 100})
        ack4 = {}
        end = time.time() + 3
        while time.time() < end and not ack4:
            ack4 = next((m for m in rec4_msgs
                         if m.get("type") == "rec_hello_ack"), {})
            time.sleep(0.1)
        check("recorders: hello ack carries the id and legacy flag",
              ack4.get("recorder_id") == rec4_id and ack4.get("legacy") is False
              and ack4.get("name") == "自测录制机",
              "ack=%s" % (ack4,))

        def rec_list(query=""):
            _, _, body = api("GET", "/api/test/recorders" + query)
            return json.loads(body).get("recorders") or []

        listed = next((r for r in rec_list() if r.get("id") == rec4_id), {})
        check("recorders: list exposes name/model/station/online",
              listed.get("name") == "自测录制机" and listed.get("model") == "LIO-AN00"
              and listed.get("online") is True and listed.get("station_id") == 0
              and listed.get("station_name") == "" and listed.get("legacy") is False
              and listed.get("last_seen_ago_s", -1) >= 0,
              "item=%s" % (listed,))

        online_ids = [r.get("id") for r in rec_list("?online=1")]
        sid_ids = [r.get("id") for r in rec_list("?station_id=%s" % station_id)]
        check("recorders: online and station filters",
              rec4_id in online_ids and rec4_id not in sid_ids,
              "online=%s station=%s" % (online_ids, sid_ids))

        st_rn, _, body_rn = api(
            "PUT", "/api/test/recorders/%s" % urllib.parse.quote(rec4_id, safe=""),
            {"name": "联调录制机"})
        renamed = json.loads(body_rn)
        st_rn_empty, _, _ = api(
            "PUT", "/api/test/recorders/%s" % urllib.parse.quote(rec4_id, safe=""),
            {"name": ""})
        st_rn_miss, _, _ = api(
            "PUT", "/api/test/recorders/%s" % urllib.parse.quote("nope-" + tag, safe=""),
            {"name": "x"})
        check("recorders: rename wins over the APK name; empty/unknown rejected",
              st_rn == 200 and renamed.get("name") == "联调录制机"
              and renamed.get("online") is True
              and st_rn_empty == 400 and st_rn_miss == 404,
              "status=%s/%s/%s name=%s" %
              (st_rn, st_rn_empty, st_rn_miss, renamed.get("name")))

        def rec_run(extra=None):
            payload = {"case_id": cid, "person_id": pid,
                       "station_id": station_id, "version_id": avid}
            payload.update(extra or {})
            st, _, body = api("POST", "/api/test/runs", payload)
            return st, json.loads(body)

        rec5_msgs = []
        rec5 = open_recorder(rec5_msgs)
        rec5_id = "selftest-rec-b-" + tag
        rec5.send_json({"type": "hello", "role": "recorder",
                        "recorder_id": rec5_id, "model": "PGT-AN00",
                        "name": "自测备用录制机", "station_id": 0,
                        "station_name": "", "device": "rec-dev-b-" + tag})
        time.sleep(0.7)

        st_x, run_x = rec_run({"recorder_id": rec4_id})
        rid_x = run_x.get("run_id")
        start_x = None
        end = time.time() + 3
        while time.time() < end and not start_x:
            start_x = next((m for m in rec4_msgs if m.get("type") == "rec_start"
                            and m.get("run_id") == rid_x), None)
            time.sleep(0.1)
        api("POST", "/api/test/runs/%s/result" % rid_x, {"status": "pass"})
        check("recorders: run goes to the requested recorder only",
              st_x == 201 and (run_x.get("recorder") or {}).get("name") == "联调录制机"
              and (run_x.get("recorder") or {}).get("online") is True
              and run_x.get("rec_reason") == "" and start_x is not None
              and not any(m.get("type") == "rec_start" for m in rec5_msgs),
              "run=%s start=%s other=%s" %
              (run_x.get("recorder"), bool(start_x),
               any(m.get("type") == "rec_start" for m in rec5_msgs)))

        _, _, body_res = api("GET", "/api/test/results?case_id=%s&page_size=200" % cid)
        res_row = next((r for r in json.loads(body_res).get("results") or []
                        if r.get("run_id") == rid_x), {})
        _, _, body_done = api("GET", "/api/test/runs/completed?person_id=%s" % pid)
        done_row = next((r for r in json.loads(body_done).get("runs") or []
                         if r.get("run_id") == rid_x), {})
        check("recorders: result and completed rows expose recorder{name,online}",
              (res_row.get("recorder") or {}).get("name") == "联调录制机"
              and (res_row.get("recorder") or {}).get("online") is True
              and (done_row.get("recorder") or {}).get("name") == "联调录制机",
              "result=%s completed=%s" %
              (res_row.get("recorder"), done_row.get("recorder")))

        st_e, run_e = rec_run({"recorder_id": ""})
        api("POST", "/api/test/runs/%s/result" % run_e.get("run_id"),
            {"status": "pass"})
        st_nf, run_nf = rec_run({"recorder_id": "missing-" + tag})
        api("POST", "/api/test/runs/%s/result" % run_nf.get("run_id"),
            {"status": "pass"})
        st_iv, run_iv = rec_run({"recorder_id": 123})
        api("POST", "/api/test/runs/%s/result" % run_iv.get("run_id"),
            {"status": "pass"})
        check("recorders: empty/no-such/invalid ids never block the run",
              st_e == 201 and run_e.get("recorder") is None
              and run_e.get("rec_reason") == ""
              and st_nf == 201 and run_nf.get("recorder") is None
              and run_nf.get("rec_reason") == "recorder_not_found"
              and st_iv == 201 and run_iv.get("recorder") is None
              and run_iv.get("rec_reason") == "recorder_id_invalid",
              "empty=%s/%s nf=%s iv=%s" %
              (st_e, run_e.get("rec_reason"), run_nf.get("rec_reason"),
               run_iv.get("rec_reason")))

        st_d, run_d = rec_run()
        api("POST", "/api/test/runs/%s/result" % run_d.get("run_id"),
            {"status": "pass"})
        check("recorders: default reuses this person's last recorder",
              st_d == 201 and (run_d.get("recorder") or {}).get("name") == "联调录制机"
              and (run_d.get("recorder") or {}).get("online") is True,
              "recorder=%s reason=%s" % (run_d.get("recorder"),
                                         run_d.get("rec_reason")))

        rec4.stop()
        time.sleep(0.7)
        st_off, run_off = rec_run({"recorder_id": rec4_id})
        api("POST", "/api/test/runs/%s/result" % run_off.get("run_id"),
            {"status": "pass"})
        check("recorders: offline pick records the reason and keeps the run",
              st_off == 201 and (run_off.get("recorder") or {}).get("online") is False
              and run_off.get("rec_reason") == "recorder_offline",
              "recorder=%s reason=%s" %
              (run_off.get("recorder"), run_off.get("rec_reason")))
        rec5.stop()

        # --- 记录页：按天筛选 + 关键字 q（结束时间落天，标题/编号/备注） ------
        st_qr, _, body_qr = api("POST", "/api/test/runs",
                                {"case_id": cid, "person_id": pid,
                                 "station_id": station_id, "version_id": avid})
        rid_q = json.loads(body_qr).get("run_id")
        note_q = "回归 验证：开始对局后帧率稳定"
        st_qf, _, _ = api("POST", "/api/test/runs/%s/result" % rid_q,
                          {"status": "pass", "note": note_q})
        today_q = time.strftime("%Y-%m-%d")
        kw_note = urllib.parse.quote("回归 验证")
        _, _, q_day_body = api("GET", "/api/test/results?date=%s&q=%s"
                               % (today_q, kw_note))
        q_day = json.loads(q_day_body)
        q_hit = (q_day.get("results") or [{}])[0]
        check("records: date + q narrows to the finished run and shows the note hit",
              st_qr == 201 and st_qf == 200 and q_day.get("q") == "回归 验证"
              and [r.get("run_id") for r in q_day.get("results") or []] == [rid_q]
              and (q_hit.get("match") or {}).get("field") == "note"
              and "回归 验证" in ((q_hit.get("match") or {}).get("text") or ""),
              "total=%s match=%s" % (q_day.get("total"), q_hit.get("match")))

        kw_comp = urllib.parse.quote("帧率稳定")
        _, _, q_comp_body = api("GET", "/api/test/runs/completed?person_id=%s&date=%s&q=%s"
                                % (pid, today_q, kw_comp))
        q_comp = json.loads(q_comp_body)
        check("records: completed list takes the same q and echoes it",
              q_comp.get("q") == "帧率稳定" and q_comp.get("date") == today_q
              and [r.get("run_id") for r in q_comp.get("runs") or []] == [rid_q],
              "date=%s runs=%s" % (q_comp.get("date"),
                                   [r.get("run_id") for r in q_comp.get("runs") or []]))

        case_no_q = "CQ" + tag
        api("PUT", "/api/test/cases/%s" % cid, {"case_no": case_no_q})
        _, _, q_hist_body = api("GET", "/api/test/results/history?case_id=%s&q=%s"
                                % (cid, tag))
        q_hist = json.loads(q_hist_body)
        _, _, q_no_body = api("GET", "/api/test/results/history?case_id=%s&q=%s"
                              % (cid, urllib.parse.quote(case_no_q)))
        q_no = json.loads(q_no_body)
        check("records: history matches case title and case_no",
              q_hist.get("total", 0) >= 1 and q_hist.get("q") == tag
              and (q_hist.get("results") or [{}])[0].get("match", {}).get("field") == "title"
              and (q_hist.get("case") or {}).get("case_no") == case_no_q
              and q_no.get("total", 0) >= 1
              and (q_no.get("results") or [{}])[0].get("match", {}).get("field") == "case_no",
              "title_hits=%s case_no=%s no_hits=%s" %
              (q_hist.get("total"), case_no_q, q_no.get("total")))

        st_miss, _, miss_body = api("GET", "/api/test/results?q=%s"
                                    % urllib.parse.quote("不存在的关键字xyz"))
        miss = json.loads(miss_body)
        check("records: no match returns an empty list, not an error",
              st_miss == 200 and miss.get("results") == [] and miss.get("total") == 0,
              "status=%s total=%s" % (st_miss, miss.get("total")))

        # --- 表头筛选：工位 / 视频 / 日志状态全部由服务端过滤 -----------------
        _, _, f_st_body = api("GET", "/api/test/results?station_id=%s&page_size=200"
                              % station_id)
        f_st = json.loads(f_st_body)
        _, _, f_empty_body = api("GET", "/api/test/results?station_id=%s&page_size=200"
                                 % (station_id + 9999))
        f_empty = json.loads(f_empty_body)
        st_logbad, _, _ = api("GET", "/api/test/results?log_state=bogus")
        _, _, f_vid_body = api("GET", "/api/test/results?video_state=pending&page_size=200")
        f_vid = json.loads(f_vid_body)
        _, _, f_log_body = api("GET", "/api/test/results?log_state=none&page_size=200")
        f_log = json.loads(f_log_body)
        check("records: header filters narrow by station, video and log state",
              f_st.get("total", 0) >= 1
              and all(r.get("station") == (station.get("station") or {}).get("name")
                      for r in f_st.get("results") or [])
              and f_empty.get("total") == 0
              and st_logbad == 400
              and all((r.get("video_state") or "none") == "pending"
                      for r in f_vid.get("results") or [])
              and all(((r.get("logs") or {}).get("state") or "none") == "none"
                      for r in f_log.get("results") or []),
              "station=%s empty=%s bad=%s video=%s log=%s" %
              (f_st.get("total"), f_empty.get("total"), st_logbad,
               f_vid.get("total"), f_log.get("total")))

        before = len(sessions)
        viewer.send_json({"type": "command", "cmd": "start", "pkg": "com.example.game"})
        time.sleep(1.2)
        check("new-session command",
              any(m.get("type") == "session" and m.get("running") for m in messages))
        with urllib.request.urlopen(legacy_url("/api/sessions"), timeout=3) as resp:
            after = len(json.load(resp)["sessions"])
        check("new session row created", after > before, "%d -> %d" % (before, after))

        # --- LAN outage: kill the server, let the agent buffer, then restart ---
        with urllib.request.urlopen(legacy_url("/api/sessions"), timeout=3) as resp:
            sid = json.load(resp)["sessions"][0]["id"]
        with urllib.request.urlopen(legacy_url("/api/csv?session=" + sid), timeout=3) as resp:
            before_rows = len(resp.read().decode("utf-8-sig").strip().splitlines())
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
        time.sleep(3.0)
        server = start_server()
        check("server restart", wait_health())
        _, row_rs = conn_row(station_id)
        app_rs = row_rs.get("app") or {}
        check("heartbeat: survives a server restart (persisted, not memory-only)",
              app_rs.get("never") is False and bool(app_rs.get("last_seen"))
              and app_rs.get("beat_source") != "",
              "app=%s" % (app_rs,))
        time.sleep(4.0)
        with urllib.request.urlopen(legacy_url("/api/csv?session=" + sid), timeout=3) as resp:
            after_rows = len(resp.read().decode("utf-8-sig").strip().splitlines())
        check("offline samples replayed after reconnect", after_rows >= before_rows + 3,
              "%d -> %d rows" % (before_rows, after_rows))

        # --- multi-device isolation: a second executor PC / device joins ---
        cfg2 = tmp / "agent2.json"
        cfg2.write_text(json.dumps({
            "server": "ws://127.0.0.1:%d/ws?role=agent&token=%s" % (PORT, TOKEN),
            "agent_id": "selftest-agent-2",
            "device": "MOCK-DEVICE-2",
            "package": "com.example.other",
            "hz": 2,
            "spool_path": str(tmp / "spool2.jsonl"),
            "log_raw_path": str(tmp / "raw2.log"),
            "mock": True,
        }), encoding="utf-8")
        agent2 = subprocess.Popen(
            [sys.executable, str(ROOT / "agent" / "agent.py"),
             "--config", str(cfg2), "--mock"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        pump(agent2, agent2_log)
        end = time.time() + 8
        devs = []
        while time.time() < end:
            with urllib.request.urlopen(legacy_url("/api/devices"), timeout=3) as resp:
                devs = json.load(resp)["devices"]
            if len(devs) >= 2 and all(d["sample_count"] > 0 for d in devs):
                break
            time.sleep(0.3)
        check("two devices registered", len(devs) >= 2,
              ", ".join("%s(%s)" % (d["device"], d["sample_count"]) for d in devs))
        sids = {d["device"]: d["session_id"] for d in devs}
        check("per-device session ids", len(sids) >= 2 and len(set(sids.values())) == len(sids),
              str(sids))

        histories = {}
        for dev, sid in sids.items():
            with urllib.request.urlopen(legacy_url("/api/history?session=" + sid), timeout=3) as resp:
                histories[dev] = json.load(resp)["samples"]
        check("samples isolated per device",
              all(rows and all(r["device"] == dev for r in rows)
                  for dev, rows in histories.items()),
              ", ".join("%s=%d" % (d, len(r)) for d, r in histories.items()))

        target = "MOCK-DEVICE-2"
        viewer.send_json({"type": "command", "cmd": "start", "device": target})
        time.sleep(1.0)
        with urllib.request.urlopen(legacy_url("/api/devices"), timeout=3) as resp:
            devs2 = {d["device"]: d["session_id"] for d in json.load(resp)["devices"]}
        check("targeted start affects only that device",
              devs2.get(target) != sids.get(target) and
              all(devs2.get(d) == sid for d, sid in sids.items() if d != target),
              "%s -> %s" % (sids.get(target), devs2.get(target)))

        viewer.send_json({"type": "command", "cmd": "select", "device": target})
        end = time.time() + 3
        while time.time() < end and not any(
                m.get("type") == "focus" and m.get("device") == target for m in messages):
            time.sleep(0.1)
        check("device focus returns its own snapshot",
              any(m.get("type") == "focus" and m.get("device") == target for m in messages))

        # ---- App auto-update channel ---------------------------------------
        apk_dir = tmp / "apks"
        apk_src = tmp / "selftest-executor.apk"
        apk_blob = bytes(range(256)) * 64
        apk_src.write_bytes(apk_blob)
        pub = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "publish_apk.py"),
             "--app", "executor", "--file", str(apk_src), "--version", "1.2.0",
             "--notes", "自测包", "--apk-dir", str(apk_dir)],
            capture_output=True, text=True)
        index_path = apk_dir / "executor" / "index.json"
        index = json.loads(index_path.read_text("utf-8")) if index_path.exists() else {}
        apk_file = apk_dir / "executor" / (index.get("latest") or {}).get("file", "")
        digest = hashlib.sha256(apk_file.read_bytes()).hexdigest() if apk_file.exists() else ""
        check("publish_apk writes index with sha256",
              pub.returncode == 0 and (index.get("latest") or {}).get("code") == 10200
              and digest and (index.get("latest") or {}).get("sha256") == digest,
              (pub.stderr or pub.stdout or "").strip()[-160:])

        st_ver, _, body_ver = api("GET", "/api/test/app/version?app=executor&code=10099")
        ver = json.loads(body_ver)
        check("app version returns latest, update and sha256",
              st_ver == 200 and ver.get("policy") == "ok" and ver.get("update") is True
              and ver.get("mandatory") is False
              and (ver.get("latest") or {}).get("code") == 10200
              and ver.get("sha256") == digest and ver.get("size") == len(apk_blob)
              and ver.get("url", "").endswith(".apk"),
              "status=%s body=%s" % (st_ver, ver))

        _, _, body_same = api("GET", "/api/test/app/version?app=executor&code=10200")
        same = json.loads(body_same)
        st_unknown, _, _ = api("GET", "/api/test/app/version?app=nosuch&code=1")
        _, _, body_none = api("GET", "/api/test/app/version?app=recorder&code=1")
        none = json.loads(body_none)
        no_token = 0
        try:
            urllib.request.urlopen(BASE + "/api/test/app/version?app=executor&code=1",
                                   timeout=5)
        except urllib.error.HTTPError as exc:
            no_token = exc.code
        check("app version same code / unknown app / no release / no token",
              same.get("update") is False and same.get("mandatory") is False
              and st_unknown == 404
              and none.get("policy") == "no_release" and none.get("update") is False
              and none.get("mandatory") is False
              and no_token == 401,
              "same=%s unknown=%s none=%s no_token=%s" %
              (same.get("update"), st_unknown, none.get("policy"), no_token))

        st_down, hdr_down, body_down = api("GET", ver["url"])
        st_rng, hdr_rng, body_rng = api("GET", ver["url"],
                                        headers={"Range": "bytes=10-19"})
        st_head, hdr_head, body_head = api("HEAD", ver["url"])
        st_trav, _, _ = api("GET", "/api/test/app/download/executor/..%2F..%2Fperfbox.db")
        check("app download full/range/HEAD + traversal blocked",
              st_down == 200 and body_down == apk_blob
              and hdr_down.get("Content-Type") == "application/vnd.android.package-archive"
              and hdr_down.get("Accept-Ranges") == "bytes"
              and st_rng == 206 and body_rng == apk_blob[10:20]
              and hdr_rng.get("Content-Range") == "bytes 10-19/%d" % len(apk_blob)
              and st_head == 200 and body_head == b""
              and st_trav == 404,
              "down=%s/%s rng=%s head=%s trav=%s" %
              (st_down, len(body_down), st_rng, st_head, st_trav))

        st_rep, _, _ = api("POST", "/api/test/app/report", {
            "app": "executor", "code": 10200, "event": "install_failed",
            "detail": "selftest"})
        check("app report accepted and non-blocking", st_rep == 202)

        # ---- 公网自助接入：工位账号（唯一设备入口）/ 公开下载页 --------------
        # 配对码已删除：redeem 与配对码管理全部 404。建一个工位账号 = 建一个
        # 工位（device 占位）；登录换 token、绑默认执行人；agent hello 自动
        # 回填被测设备——建位全程零手工绑定。
        _, _, persons_body = api_auth("GET", "/api/test/persons")
        person_list = json.loads(persons_body).get("persons") or []
        pair_person_id = int(person_list[0]["id"]) if person_list else 0
        pair_person_name = (person_list[0].get("name") or "") if person_list else ""
        acct_user = "station-" + tag.lower()
        st_acct, _, acct_body = api_auth("POST", "/api/test/device/accounts", {
            "username": acct_user, "password": "SelftestPw-1",
            "person_id": pair_person_id, "note": "自测工位账号"})
        acct = (json.loads(acct_body) or {}).get("account") or {}
        auto_station = acct.get("station") or {}
        pair_sid = int(auto_station.get("id") or 0)
        pair_station_name = auto_station.get("name") or ""
        check("station account creates the station in one step",
              st_acct == 201 and acct.get("username") == acct_user
              and pair_sid > 0 and pair_station_name == acct_user
              and (auto_station.get("device") or "").startswith("unbound-")
              and acct.get("status") == "active"
              and acct.get("default_person_id") == pair_person_id,
              "status=%s station=%s device=%s person=%s" %
              (st_acct, pair_station_name, auto_station.get("device"),
               acct.get("default_person_id")))
        st_redeem_gone, _, _ = public("POST", "/api/pair/redeem", {
            "code": "ABCD2345", "purpose": "collector"})
        st_codes_gone, _, _ = api_auth("GET", "/api/test/pair/codes")
        check("pair codes are gone (redeem and admin list both 404)",
              st_redeem_gone == 404 and st_codes_gone == 404,
              "redeem=%s codes=%s" % (st_redeem_gone, st_codes_gone))

        st_dup_acct, _, _ = api_auth("POST", "/api/test/device/accounts", {
            "username": acct_user, "password": "SelftestPw-1"})
        st_legacy_acct, _, _ = api("GET", "/api/test/device/accounts")
        check("device account management needs admin (duplicates and shared token refused)",
              st_dup_acct == 409 and st_legacy_acct == 403,
              "dup=%s legacy=%s" % (st_dup_acct, st_legacy_acct))

        dl_login = {"username": acct_user, "password": "SelftestPw-1",
                    "purpose": "collector", "device_key": "acct-pc",
                    "name": "账号采集机"}
        st_dl, _, dl_body = public("POST", "/api/device/login", dl_login)
        dl = json.loads(dl_body) if dl_body else {}
        acct_token = dl.get("token") or ""
        check("device account login issues a long-lived token with default person",
              st_dl == 200 and acct_token.startswith("pb_")
              and dl.get("station_id") == pair_sid
              and dl.get("station_name") == pair_station_name
              and dl.get("person_id") == pair_person_id
              and dl.get("person_name") == pair_person_name,
              "status=%s token=%s station=%s person=%s/%s" %
              (st_dl, acct_token[:10], dl.get("station_name"),
               dl.get("person_id"), dl.get("person_name")))
        st_bad_pw, _, bad_pw_body = public("POST", "/api/device/login", {
            "username": acct_user, "password": "wrong-wrong",
            "purpose": "collector"})
        check("device account wrong password rejected",
              st_bad_pw == 401
              and json.loads(bad_pw_body).get("error") == "invalid_credentials",
              "status=%s" % st_bad_pw)
        # 独立账号验证失败锁定，不打扰上面那个账号的后续流程。
        st_lock_acct, _, _ = api_auth("POST", "/api/test/device/accounts", {
            "username": "lock-" + tag, "password": "LockPw-1",
            "station_id": pair_sid})
        last_locked = 0
        for _ in range(testapi.LOGIN_MAX_FAILS):
            st_l, _, _ = public("POST", "/api/device/login", {
                "username": "lock-" + tag, "password": "bad-bad-bad",
                "purpose": "collector"})
            last_locked = st_l
        st_l_ok, _, l_ok_body = public("POST", "/api/device/login", {
            "username": "lock-" + tag, "password": "LockPw-1",
            "purpose": "collector"})
        check("device account locks after repeated failures",
              st_lock_acct == 201 and last_locked == 423
              and st_l_ok == 423
              and json.loads(l_ok_body).get("error") == "account_locked",
              "create=%s last=%s correct_while_locked=%s" %
              (st_lock_acct, last_locked, st_l_ok))
        st_dl_boot, _, _ = public(
            "GET", "/api/test/bootstrap?token=" + urllib.parse.quote(acct_token))
        check("device account token authenticates the test API",
              st_dl_boot == 200, "status=%s" % st_dl_boot)

        ws_ok1, acct_ws = open_ws("ws://127.0.0.1:%d/ws?role=agent&token=%s"
                                  % (PORT, urllib.parse.quote(acct_token)))
        st_dl2, _, dl2_body = public("POST", "/api/device/login", {
            "username": acct_user, "password": "SelftestPw-1",
            "purpose": "collector", "device_key": "acct-pc2",
            "name": "账号采集机2"})
        acct_token2 = (json.loads(dl2_body) or {}).get("token") or ""
        st_dl_old, _, _ = public(
            "GET", "/api/test/bootstrap?token=" + urllib.parse.quote(acct_token))
        dropped_acct = ws_closed(acct_ws, 3.0)
        acct_ws.stop()
        acct_ws._stop.set()
        check("re-login on the same purpose kicks the old device",
              ws_ok1 and st_dl2 == 200 and acct_token2
              and st_dl_old == 401 and dropped_acct,
              "ws=%s dl2=%s old=%s dropped=%s" %
              (ws_ok1, st_dl2, st_dl_old, dropped_acct))

        st_dl_exec, _, dl_exec_body = public("POST", "/api/device/login", {
            "username": acct_user, "password": "SelftestPw-1",
            "purpose": "executor", "device_key": "acct-phone", "name": "账号执行端"})
        exec_token = (json.loads(dl_exec_body) or {}).get("token") or ""
        st_dl_rec, _, dl_rec_body = public("POST", "/api/device/login", {
            "username": acct_user, "password": "SelftestPw-1",
            "purpose": "recorder", "device_key": "acct-rec", "name": "账号录制端"})
        rec_token = (json.loads(dl_rec_body) or {}).get("token") or ""
        st_col_again, _, _ = public(
            "GET", "/api/test/bootstrap?token=" + urllib.parse.quote(acct_token2))
        st_exec_ok, _, _ = public(
            "GET", "/api/test/bootstrap?token=" + urllib.parse.quote(exec_token))
        st_rec_ok, _, _ = public(
            "GET", "/api/test/bootstrap?token=" + urllib.parse.quote(rec_token))
        check("three purposes on one account coexist (no cross-purpose kick)",
              st_col_again == 200 and st_exec_ok == 200 and st_rec_ok == 200,
              "col=%s exec=%s rec=%s" % (st_col_again, st_exec_ok, st_rec_ok))

        # agent hello 自动回填：工位账号建位时 device 是占位值，采集端第一次
        # hello 上报真实序列号后工位即就绪，全程不需要手工绑设备。
        fill_device = "autofill-" + tag
        ws_fill_ok, fill_ws = open_ws(
            "ws://127.0.0.1:%d/ws?role=agent&token=%s"
            % (PORT, urllib.parse.quote(acct_token2)))
        if ws_fill_ok:
            fill_ws.send_json({"type": "hello", "device": fill_device,
                               "agent_id": "selftest-autofill"})
        station_filled = ""
        for _ in range(20):
            time.sleep(0.15)
            _, _, st_fill_body = api_auth("GET", "/api/test/stations")
            row = next((s for s in json.loads(st_fill_body).get("stations") or []
                        if int(s.get("id") or 0) == pair_sid), {})
            if (row.get("device") or "") == fill_device:
                station_filled = fill_device
                break
        fill_ws.stop()
        fill_ws._stop.set()
        check("agent hello auto-fills the unbound station device",
              ws_fill_ok and station_filled == fill_device,
              "ws=%s device=%s" % (ws_fill_ok, station_filled))

        _, _, acct_list_body = api_auth("GET", "/api/test/device/accounts")
        acct_row = next((a for a in json.loads(acct_list_body).get("accounts") or []
                         if a.get("username") == acct_user), {})
        dev_keys = {d.get("device_key") for d in acct_row.get("devices") or []}
        st_acct_manage, _, _ = public(
            "POST", "/api/test/device/accounts?token=" + urllib.parse.quote(acct_token2),
            {"username": "x" + tag, "password": "SelftestPw-1",
             "station_id": pair_sid})
        check("account list shows bound devices; device token cannot manage accounts",
              {"acct-pc2", "acct-phone", "acct-rec"} <= dev_keys
              and st_acct_manage == 403,
              "keys=%s manage=%s" % (sorted(dev_keys), st_acct_manage))

        st_pwd, _, _ = api_auth(
            "POST", "/api/test/device/accounts/%s/password" % acct.get("id"),
            {"password": "NewSelftestPw-2"})
        st_old_pw, _, _ = public("POST", "/api/device/login", {
            "username": acct_user, "password": "SelftestPw-1",
            "purpose": "collector"})
        st_new_pw, _, new_pw_body = public("POST", "/api/device/login", {
            "username": acct_user, "password": "NewSelftestPw-2",
            "purpose": "collector", "device_key": "acct-pc3"})
        new_tok = (json.loads(new_pw_body) or {}).get("token") or ""
        st_old_tok, _, _ = public(
            "GET", "/api/test/bootstrap?token=" + urllib.parse.quote(acct_token2))
        check("password reset kills old tokens and the old password",
              st_pwd == 200 and st_old_pw == 401 and st_new_pw == 200 and new_tok
              and st_old_tok == 401,
              "pwd=%s old_pw=%s new_pw=%s old_tok=%s" %
              (st_pwd, st_old_pw, st_new_pw, st_old_tok))

        st_rev_acct, _, _ = api_auth(
            "POST", "/api/test/device/accounts/%s/revoke" % acct.get("id"), {})
        st_rev_login, _, rev_login_body = public("POST", "/api/device/login", {
            "username": acct_user, "password": "NewSelftestPw-2",
            "purpose": "collector"})
        st_rev_tok, _, _ = public(
            "GET", "/api/test/bootstrap?token=" + urllib.parse.quote(new_tok))
        check("account revoke blocks login and kills every issued token",
              st_rev_acct == 200 and st_rev_login == 403
              and json.loads(rev_login_body).get("error") == "account_revoked"
              and st_rev_tok == 401,
              "revoke=%s login=%s tok=%s" % (st_rev_acct, st_rev_login, st_rev_tok))

        st_restore, _, restore_body = api_auth(
            "POST", "/api/test/device/accounts/%s/password" % acct.get("id"),
            {"password": "RestoredPw-3"})
        st_restore_login, _, restore_login_body = public("POST", "/api/device/login", {
            "username": acct_user, "password": "RestoredPw-3",
            "purpose": "collector", "device_key": "acct-pc4"})
        check("password reset revives a revoked account",
              st_restore == 200
              and (json.loads(restore_body) or {}).get("account", {}).get("status") == "active"
              and st_restore_login == 200,
              "restore=%s login=%s" % (st_restore, st_restore_login))

        st_pub, _, pub_body = public("GET", "/api/public/packages")
        pub = json.loads(pub_body) if pub_body else {}
        by_kind = {p.get("kind"): p for p in pub.get("packages") or []}
        check("public package catalogue has three kinds, no token",
              st_pub == 200 and set(by_kind) == {"executor", "recorder", "collector"}
              and by_kind["executor"].get("available") is True
              and by_kind["executor"].get("version") == "1.2.0"
              and by_kind["executor"].get("size") == len(apk_blob)
              and by_kind["collector"].get("available") is True
              and int(by_kind["collector"].get("size") or 0) > 0
              and bool(by_kind["collector"].get("version"))
              and TOKEN not in pub_body.decode("utf-8", "replace"),
              "status=%s kinds=%s ver=%s" %
              (st_pub, sorted(by_kind), by_kind.get("executor", {}).get("version")))
        st_dl, hdr_dl, body_dl = public("GET", "/api/public/download/executor")
        st_dl_bad, _, _ = public("GET", "/api/public/download/nope")
        check("public APK download needs no login",
              st_dl == 200 and body_dl == apk_blob
              and hdr_dl.get("Content-Type") == testapi.APK_TYPE
              and st_dl_bad == 404,
              "status=%s bytes=%d bad=%s" % (st_dl, len(body_dl), st_dl_bad))
        st_col, hdr_col, body_col = public("GET", "/api/public/download/collector", timeout=60)
        bundle_cfg = {}
        if st_col == 200 and body_col[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(body_col)) as zf:
                bundle_cfg = json.loads(zf.read("agent/config.json").decode("utf-8"))
        check("collector bundle injects this domain and carries no credentials",
              st_col == 200 and bundle_cfg.get("needs_pair") is True
              and ("127.0.0.1:%d" % PORT) in (bundle_cfg.get("server") or "")
              and (bundle_cfg.get("server") or "").endswith("token=")
              and TOKEN not in (bundle_cfg.get("server") or "")
              and hdr_col.get("Content-Type") == "application/zip",
              "status=%s server=%s" % (st_col, bundle_cfg.get("server")))
        st_page, _, page_body = public("GET", "/download")
        st_pair_page, _, pair_page_body = public("GET", "/pair.html")
        check("public download page and station-account page are served",
              st_page == 200 and b"download.js" in page_body
              and st_pair_page == 200 and b"pair.js" in pair_page_body
              and "工位账号" in pair_page_body.decode("utf-8", "replace"),
              "download=%s pair=%s" % (st_page, st_pair_page))

        # ---- station rebinding + honest lamp text --------------------------
        # 三项一起回归：工位改绑、设备下拉只列“有用”的设备、灯文案能说清
        # “绑的是哪台、现在在线的是哪台”。
        st_pick, _, body_pick = api("GET", "/api/test/stations")
        pick = json.loads(body_pick)
        pick_ids = [d["device"] for d in pick.get("devices") or []]
        online_ids = pick.get("online_devices") or []
        stations_now = pick.get("stations") or []
        selftest_station = next((s for s in stations_now
                                 if s.get("name") == "自测工位-" + tag), {})
        bound = selftest_station.get("device", "")
        used = {s.get("device") for s in stations_now}
        spare = next((d for d in online_ids if d not in used and d != bound), "")
        check("station picker lists live devices and reports online_devices",
              set(online_ids) <= set(pick_ids) and bound in pick_ids and bool(spare),
              "online=%s picker=%s bound=%s spare=%s" %
              (online_ids, pick_ids, bound, spare))

        stale = "192.168.20.91:5555"
        conn = sqlite3.connect(str(db), timeout=10)
        conn.execute(
            "INSERT OR REPLACE INTO sessions(id,device,pkg,agent,started_at,updated_at,"
            "ended_at) VALUES('selftest-stale',?,'com.example.game','old-agent',?,?,?)",
            (stale, time.time() - 120 * 86400, time.time() - 120 * 86400,
             time.time() - 120 * 86400))
        conn.commit()
        conn.close()
        _, _, body_after = api("GET", "/api/test/stations")
        pick_after = [d["device"] for d in json.loads(body_after).get("devices") or []]
        st_stale, _, stale_body = api("PUT", "/api/test/stations/%s"
                                      % selftest_station.get("id"), {"device": stale})
        check("long-dead devices stay in history but leave the picker and cannot be bound",
              stale not in pick_after and st_stale == 400
              and json.loads(stale_body).get("error") == "device_offline"
              and "旧设备" in (json.loads(stale_body).get("message") or ""),
              "picker=%s status=%s body=%s" % (pick_after, st_stale, stale_body))

        st_unknown, _, unknown_body = api("PUT", "/api/test/stations/%s"
                                          % selftest_station.get("id"),
                                          {"device": "MOCK-NOT-THERE"})
        check("unknown device gets a readable refusal",
              st_unknown == 400
              and json.loads(unknown_body).get("error") == "unknown_device"
              and "没见过" in (json.loads(unknown_body).get("message") or ""),
              "status=%s body=%s" % (st_unknown, unknown_body))

        st_rb, _, rb_body = api("PUT", "/api/test/stations/%s"
                                % selftest_station.get("id"), {"device": spare})
        rb_station = json.loads(rb_body).get("station") or {}
        _, _, body_rows = api("GET", "/api/test/stations")
        rb_row = next((s for s in json.loads(body_rows)["stations"]
                       if s.get("id") == selftest_station.get("id")), {})
        st_dup, _, dup_body = api("POST", "/api/test/stations",
                                  {"name": "重复设备-" + tag, "device": spare})
        check("rebind takes effect at once and duplicate binding explains itself",
              st_rb == 200 and rb_station.get("device") == spare
              and rb_row.get("device") == spare and rb_row.get("agent_online") is True
              and st_dup == 409
              and json.loads(dup_body).get("error") == "station_device_exists"
              and "自测工位-" + tag in (json.loads(dup_body).get("message") or ""),
              "rebind=%s row=%s dup=%s body=%s" % (st_rb, rb_row, st_dup, dup_body))

        _, _, home_body = api("GET", "/api/test/home")
        home = json.loads(home_body)
        home_row = next((s for s in home.get("stations") or []
                         if s.get("station_id") == selftest_station.get("id")), {})
        check("home exposes bound device and online_devices for the lamp wording",
              home_row.get("device") == spare
              and (home_row.get("agent") or {}).get("online") is True
              and spare in (home.get("online_devices") or []),
              "row=%s online=%s" % (home_row.get("device"), home.get("online_devices")))
        api("PUT", "/api/test/stations/%s" % selftest_station.get("id"), {"device": bound})

        # 连接总览的「采集端」要能看出是哪台机器：机器名（agent_id）+ 来源 IP，
        # 同一设备多条连接全部列出。
        _, _, body_conn = api("GET", "/api/test/connections")
        conn_rows = json.loads(body_conn).get("rows") or []
        conn_row = next((r for r in conn_rows
                         if r.get("station_id") == selftest_station.get("id")), {})
        live_agent = next((d for d in devs if d["device"] == bound), {})
        agent_part = conn_row.get("agent") or {}
        check("connections name the machine each agent comes from",
              agent_part.get("agent_id") == (live_agent.get("agent_id") or "x")
              and agent_part.get("remote") == "127.0.0.1"
              and len(agent_part.get("links") or []) == 1
              and agent_part["links"][0].get("remote") == "127.0.0.1",
              "agent=%s device=%s" % (agent_part, live_agent.get("agent_id")))

        extra_msgs = []
        extra = WSClient("ws://127.0.0.1:%d/ws?role=agent&token=%s" % (PORT, TOKEN),
                         on_message=lambda c, m: extra_msgs.append(m))
        threading.Thread(target=extra.run, daemon=True).start()
        end = time.time() + 5
        while time.time() < end and not extra.is_connected():
            time.sleep(0.1)
        extra.send_json({"type": "hello", "device": bound,
                         "agent_id": "SELFTEST-SECOND", "pkg": "com.example.game"})
        time.sleep(0.6)
        _, _, body_conn2 = api("GET", "/api/test/connections")
        row2 = next((r for r in json.loads(body_conn2).get("rows") or []
                     if r.get("station_id") == selftest_station.get("id")), {})
        links2 = (row2.get("agent") or {}).get("links") or []
        check("two agent connections on one device are both listed",
              len(links2) == 2
              and "SELFTEST-SECOND" in [l.get("agent_id") for l in links2]
              and all(l.get("remote") == "127.0.0.1" for l in links2),
              "links=%s" % (links2,))
        extra.stop()
        time.sleep(1.5)

        # ---- run log capture (stage 5; only MOCK-LOG is switched on) --------
        # A) 默认关闭：开关里没有的工位，run 与结果行都必须是 none，且不落文件。
        st_off, _, body_off = api("POST", "/api/test/runs", {
            "case_id": cid, "person_id": pid,
            "station_id": selftest_station.get("id")})
        off_run = json.loads(body_off)
        off_id = off_run.get("run_id")
        _, _, res_off = api("GET", "/api/test/results?case_id=%s&page_size=100" % cid)
        off_row = next((r for r in json.loads(res_off).get("results") or []
                        if r.get("run_id") == off_id), {})
        check("log capture stays off for stations not in the switch",
              st_off == 201 and off_run.get("log_state") == "none"
              and (off_row.get("logs") or {}).get("state") == "none"
              and not (tmp / "logs").exists(),
              "status=%s body=%s log=%s dir=%s" % (st_off, body_off[:200],
                                                   off_run.get("log_state"),
                                                   (tmp / "logs").exists()))
        if off_id:
            api("POST", "/api/test/runs/%s/result" % off_id, {"status": "pass"})

        # B) 开关内工位：log_start 必须到达 Agent，状态进入 pending。
        log_msgs = []
        log_agent = WSClient("ws://127.0.0.1:%d/ws?role=agent&token=%s" % (PORT, TOKEN),
                             on_message=lambda c, m: log_msgs.append(m))
        threading.Thread(target=log_agent.run, daemon=True).start()
        wait_agent = time.time() + 5
        while time.time() < wait_agent and not log_agent.is_connected():
            time.sleep(0.1)
        log_agent.send_json({"type": "hello", "device": "MOCK-LOG",
                             "agent_id": "selftest-log", "pkg": "com.example.game"})
        time.sleep(0.6)
        st_ls, _, body_ls = api("POST", "/api/test/stations",
                                {"name": "日志工位-" + tag, "device": "MOCK-LOG"})
        log_sid = (json.loads(body_ls) or {}).get("id")
        st_lr, _, body_lr = api("POST", "/api/test/runs", {
            "case_id": cid, "person_id": pid, "station_id": log_sid})
        log_run = json.loads(body_lr)
        log_rid = log_run.get("run_id")
        start_msg = next((m for m in log_msgs if m.get("type") == "log_start"), {})
        check("log_start reaches the enabled agent",
              st_ls == 201 and st_lr == 201 and log_run.get("log_state") == "pending"
              and start_msg.get("run_id") == log_rid
              and start_msg.get("pkg") == "com.example.game"
              and start_msg.get("segment_seconds") == 900,
              "station=%s log=%s msg=%s" % (st_ls, log_run.get("log_state"), start_msg))

        log_agent.send_json({"type": "log_event", "run_id": log_rid,
                             "kind": "started", "pkg": "com.example.game", "pid": 4242})
        gz1 = gzip.compress(b"11-16 10:00:00.000 E/AndroidRuntime( 1): boom\n")
        gz2 = gzip.compress(b"11-16 15:00:00.000 E/Game: second segment\n")
        body1, ctype1 = _log_multipart(log_rid, 1, "com.example.game", gz1)
        body2, _ = _log_multipart(log_rid, 2, "com.example.game.lite", gz2)
        up1 = _post_multipart("/api/test/log/upload?run=%s&seg=1" % log_rid, body1, ctype1)
        up2 = _post_multipart("/api/test/log/upload?run=%s&seg=2" % log_rid, body2, ctype1)
        _, _, res_l = api("GET", "/api/test/results?case_id=%s&page_size=100" % cid)
        lrow = next((r for r in json.loads(res_l).get("results") or []
                     if r.get("run_id") == log_rid), {})
        llogs = lrow.get("logs") or {}
        detail = llogs.get("segments_detail") or []
        check("log upload stores per-segment pkg and bytes",
              up1[0] == 200 and up2[0] == 200 and llogs.get("state") == "pending"
              and llogs.get("segments") == 2
              and llogs.get("bytes") == len(gz1) + len(gz2)
              and [d.get("pkg") for d in detail] == ["com.example.game",
                                                    "com.example.game.lite"]
              and all(d.get("url") for d in detail),
              "up=%s/%s logs=%s" % (up1[0], up2[0], llogs))

        dup = _post_multipart("/api/test/log/upload?run=%s&seg=1" % log_rid, body1, ctype1)

        # C) 下载必须原样返回 gzip，路径穿越必须 404。
        got_ct, got_bytes, trav = "", b"", 0
        if detail:
            try:
                with urllib.request.urlopen(BASE + detail[0]["url"] + "?token=" + TOKEN,
                                            timeout=5) as resp:
                    got_ct = resp.headers.get("Content-Type", "")
                    got_bytes = resp.read()
            except urllib.error.HTTPError as exc:
                got_ct = "HTTP %s" % exc.code
            try:
                urllib.request.urlopen(BASE + "/api/test/log/..%2F..%2Fperfbox.db?token="
                                       + TOKEN, timeout=5)
            except urllib.error.HTTPError as exc:
                trav = exc.code
        check("log download serves gzip and blocks traversal",
              got_bytes == gz1 and got_ct == "application/gzip" and trav == 404,
              "bytes=%s ct=%s traversal=%s" % (len(got_bytes), got_ct, trav))

        # D) 对账：段数相等 uploaded，少段 partial。
        log_agent.send_json({"type": "log_event", "run_id": log_rid, "kind": "stopped",
                             "seg_total": 2, "lines": 2, "bytes": len(gz1) + len(gz2)})
        time.sleep(0.4)
        _, _, res_up = api("GET", "/api/test/results?case_id=%s&page_size=100" % cid)
        state_ok = next((r.get("logs", {}).get("state")
                         for r in json.loads(res_up).get("results") or []
                         if r.get("run_id") == log_rid), "")
        log_agent.send_json({"type": "log_event", "run_id": log_rid, "kind": "stopped",
                             "seg_total": 3, "lines": 2, "bytes": len(gz1) + len(gz2)})
        time.sleep(0.4)
        _, _, res_part = api("GET", "/api/test/results?case_id=%s&page_size=100" % cid)
        state_part = next((r.get("logs", {}).get("state")
                           for r in json.loads(res_part).get("results") or []
                           if r.get("run_id") == log_rid), "")
        check("log_stop reconciles uploaded vs partial",
              state_ok == "uploaded" and state_part == "partial",
              "uploaded=%s partial=%s" % (state_ok, state_part))

        # 打包必须容纳只有日志的 run：没有视频/截图也照常出包，不报错。
        st_lpkg, _, body_lpkg = api("POST", "/api/test/runs/%s/package" % log_rid, {})
        lpkg = json.loads(body_lpkg or "{}")
        lcontents = lpkg.get("contents") or {}
        lnames = []
        if Path(lpkg.get("path") or "").is_file():
            with zipfile.ZipFile(lpkg.get("path")) as zf:
                lnames = zf.namelist()
        check("test package works for a log-only run",
              st_lpkg == 200 and lcontents.get("logs") == ["%s-01.log.gz" % log_rid,
                                                           "%s-02.log.gz" % log_rid]
              and lcontents.get("video") == [] and lcontents.get("replay") is False
              and lcontents.get("merged_log") == "logs/run.log"
              and ("logs/%s-01.log.gz" % log_rid) in lnames
              and "logs/run.log" in lnames,
              "status=%s contents=%s names=%s" % (st_lpkg, lcontents, lnames))

        # 结束主 run（fail：日志按口径保留），释放工位后验证取消 run 拒收迟到段。
        # 「失败必须带缺陷」是现行规则，缺缺陷的旧写法会在建下一个 run 时
        # 因工位仍被占用而 409，让本组日志用例整体失真。
        # 模拟「仍在采集」：对账用例把状态推到了 partial，这里还原成 pending，
        # 否则 stop_run_log 认为采集已结束，不会下发 log_stop。
        conn = sqlite3.connect(str(db))
        try:
            conn.execute("UPDATE runs SET log_state='pending', log_expected=2 "
                         "WHERE id=?", (log_rid,))
            conn.commit()
        finally:
            conn.close()
        st_fail_log, _, body_fail_log = api("POST", "/api/test/runs/%s/result" % log_rid, {
            "status": "fail", "bugs": [
                {"title": "日志用例自测缺陷", "severity": "major",
                 "probability": "high", "probability_detail": "8 次中 5 次"},
                {"title": "环境自动带入", "severity": "minor"},
            ]})
        fail_bugs = json.loads(body_fail_log).get("bugs") or []
        run_bug_id = (fail_bugs[0] or {}).get("id") if fail_bugs else 0
        _, _, run_bug_body = api_auth("GET", "/api/test/bugs/%s" % run_bug_id)
        run_bug = json.loads(run_bug_body).get("bug") or {}
        _, _, auto_bug_body = api_auth("GET", "/api/test/bugs/%s"
                                      % ((fail_bugs[1] or {}).get("id") if len(fail_bugs) > 1 else 0))
        auto_env = (json.loads(auto_bug_body).get("bug") or {}).get("environment") or ""
        check("run-submitted bugs carry probability and auto-fill environment",
              st_fail_log == 200 and run_bug.get("probability") == "high"
              and run_bug.get("probability_detail") == "8 次中 5 次"
              and ("设备：" in auto_env or "工位：" in auto_env),
              "status=%s probability=%r env=%r" % (st_fail_log, run_bug.get("probability"),
                                                   auto_env[:40]))
        fail_stop = [m for m in log_msgs if m.get("type") == "log_stop"
                     and m.get("run_id") == log_rid]
        check("fail log_stop carries status and keeps logs",
              bool(fail_stop) and fail_stop[-1].get("status") == "fail"
              and fail_stop[-1].get("discard") is False,
              "stop=%s" % (fail_stop[-1] if fail_stop else None))

        # fail 结单补采的全量快照走 seg 0：服务端接受，并把迟到段回填成 uploaded。
        snap_body, snap_ct = _log_multipart(log_rid, 0, "com.example.game", gz1)
        snap = _post_multipart("/api/test/log/upload?run=%s&seg=0" % log_rid,
                               snap_body, snap_ct)
        _, _, res_snap = api("GET", "/api/test/results?case_id=%s&page_size=100" % cid)
        srow = next((r for r in json.loads(res_snap).get("results") or []
                     if r.get("run_id") == log_rid), {})
        slogs = srow.get("logs") or {}
        ssegs = [d.get("seg") for d in slogs.get("segments_detail") or []]
        check("full logcat snapshot (seg 0) is accepted and completes the run",
              snap[0] == 200 and slogs.get("segments") == 3 and 0 in ssegs
              and slogs.get("state") == "uploaded",
              "upload=%s/%s logs=%s segs=%s" %
              (snap[0], snap[2][:80], slogs, ssegs))

        st_cr, _, body_cr = api("POST", "/api/test/runs", {
            "case_id": cid, "person_id": pid, "station_id": log_sid})
        cancel_rid = json.loads(body_cr).get("run_id")
        api("POST", "/api/test/runs/%s/cancel" % cancel_rid, {})
        late_body, _ = _log_multipart(cancel_rid, 1, "com.example.game", gz1)
        late = _post_multipart("/api/test/log/upload?run=%s&seg=1" % cancel_rid,
                               late_body, ctype1)
        check("log upload is idempotent and refuses cancelled runs",
              dup[0] == 409 and json.loads(dup[2]).get("error") == "already_uploaded"
              and late[0] == 409 and json.loads(late[2]).get("error") == "run_cancelled",
              "dup=%s/%s late=%s/%s" % (dup[0], dup[2][:80], late[0], late[2][:80]))

        # E) 手工删除必须整组消失，状态变 deleted。
        st_del, _, _ = api("DELETE", "/api/test/logs/" + log_rid)
        _, _, res_del = api("GET", "/api/test/results?case_id=%s&page_size=100" % cid)
        drow = next((r for r in json.loads(res_del).get("results") or []
                     if r.get("run_id") == log_rid), {})
        dlogs = drow.get("logs") or {}
        left = list((tmp / "logs").glob(log_rid + "-*.log.gz"))
        check("log delete removes the whole run group",
              st_del == 200 and dlogs.get("state") == "deleted"
              and dlogs.get("segments") == 0 and not dlogs.get("segments_detail")
              and not left,
              "status=%s logs=%s left=%s" % (st_del, dlogs, [p.name for p in left]))

        # G) pass 按口径不留：结单即整组丢弃，并向采集端下发 log_stop{discard:true}。
        log_msgs.clear()
        st_pv, _, body_pv = api("POST", "/api/test/runs", {
            "case_id": cid, "person_id": pid, "station_id": log_sid,
            "pkg": "com.example.game"})
        pass_rid = json.loads(body_pv).get("run_id") or ""
        pv_body, pv_ctype = _log_multipart(pass_rid, 1, "com.example.game", gz1)
        pv_up = _post_multipart("/api/test/log/upload?run=%s&seg=1" % pass_rid,
                                pv_body, pv_ctype)
        api("POST", "/api/test/runs/%s/result" % pass_rid, {"status": "pass"})
        time.sleep(0.4)
        _, _, res_pv = api("GET", "/api/test/results?case_id=%s&page_size=100" % cid)
        prow = next((r for r in json.loads(res_pv).get("results") or []
                     if r.get("run_id") == pass_rid), {})
        plogs = prow.get("logs") or {}
        pleft = list((tmp / "logs").glob(pass_rid + "-*.log.gz"))
        late2_body, late2_ct = _log_multipart(pass_rid, 2, "com.example.game", gz2)
        late2 = _post_multipart("/api/test/log/upload?run=%s&seg=2" % pass_rid,
                                late2_body, late2_ct)
        disc_msgs = [m for m in log_msgs if m.get("type") == "log_stop"
                     and m.get("run_id") == pass_rid]
        check("pass runs discard their logs on submit",
              st_pv == 201 and pv_up[0] == 200
              and plogs.get("state") == "discarded" and plogs.get("segments") == 0
              and not plogs.get("segments_detail") and not pleft
              and late2[0] == 409
              and json.loads(late2[2]).get("error") == "log_discarded"
              and bool(disc_msgs) and disc_msgs[-1].get("discard") is True
              and disc_msgs[-1].get("status") == "pass",
              "run=%s up=%s logs=%s left=%s late=%s/%s stop=%s" %
              (pass_rid, pv_up[0], plogs, [p.name for p in pleft],
               late2[0], late2[2][:80], disc_msgs[-1:]))
        log_agent.stop()

        # H) 采集端生成的 gzip 段 + multipart 必须能被服务端解析器原样接收。
        seg_text = b"11-17 16:29:59.123 E/GameEngine( 4242): boom\n"
        seg_path = tmp / "agentlog-01.log.gz"
        seg_path.write_bytes(gzip.compress(seg_text))
        mbody, mb = build_multipart(
            [("pkg", "com.example.game"), ("lines", "1"),
             ("started_at", "2026-11-17 16:14:59"),
             ("ended_at", "2026-11-17 16:29:59")], seg_path)
        parsed = {}

        def _sink(name, filename):
            buf = bytearray()
            parsed[name] = (filename, buf)
            return lambda chunk: buf.extend(chunk)
        testapi.parse_multipart(io.BytesIO(mbody),
                                "multipart/form-data; boundary=" + mb,
                                len(mbody), _sink)
        check("agent log segment multipart is accepted by the server",
              gzip.decompress(bytes(parsed.get("file", ("", b""))[1])) == seg_text
              and bytes(parsed.get("pkg", ("", b""))[1]) == b"com.example.game"
              and bytes(parsed.get("lines", ("", b""))[1]) == b"1"
              and parsed.get("file", ("",))[0] == "agentlog-01.log.gz",
              "parts=%s" % {k: (v[0], bytes(v[1])[:40]) for k, v in parsed.items()})

        # I) 采集端过滤：目标进程的 D/V 必须留下；系统侧白名单放宽到 I，
        #    其他无关进程仍然只放行 W+。
        tt = parse_line("11-21 11:05:56.123  4242  4300 D Unity   : native audio init")
        legacy = parse_line("11-21 11:05:56.123 E/GameEngine( 4242): boom")
        lg = RunLogCapture.__new__(RunLogCapture)
        lg.full = False
        lg.app_pids = {4242}
        lg.pkg = "com.example.game"
        check("run log keeps target-pid verbose lines only",
              tt == ("D", "Unity", 4242, "native audio init")
              and legacy == ("E", "GameEngine", 4242, "boom")
              and lg._keep("D", "Unity", 4242, "native audio init") is True
              and lg._keep("V", "Unity", 4242, "frame") is True
              and lg._keep("D", "SomeOtherApp", 9999, "noise") is False
              and lg._keep("E", "SomeOtherApp", 9999, "noise") is False
              and lg._keep("E", "AndroidRuntime", 9999, "FATAL EXCEPTION") is True
              and lg._keep("D", "NnsdkYoloPose", 2819, "runCost:17") is True
              and lg._keep("I", "ActivityManager", 999, "start com.x") is True
              and lg._keep("I", "ActivityTaskManager", 999, "ANR in com.x") is True
              and lg._keep("I", "InputDispatcher", 999, "timeout") is True,
              "tt=%s legacy=%s" % (tt, legacy))

        # F) 保留策略：年龄与总量两条规则都按 run 整组删。
        rdb = Store(str(tmp / "logret.db"))
        ret_case = rdb.create_case("日志保留", "日志保留", "", json.dumps(["步骤"]), "结果", 2)
        ret_person = rdb.create_person("日志保留人员", "")
        old_id, new_id = "20260101-000001-aaaa", "20260101-000002-bbbb"
        rdb.create_run(old_id, ret_case, ret_person, 0)
        rdb.create_run(new_id, ret_case, ret_person, 0)
        stamp = time.time()
        # 二期口径：未结单（running）永不清理，保留测试必须先把两条 run 结单。
        rdb.db.execute("UPDATE runs SET status='fail' WHERE id IN (?,?)",
                       (old_id, new_id))
        rdb.db.execute("UPDATE runs SET started_at=? WHERE id=?",
                       (stamp - 40 * 86400, old_id))
        rdb.db.execute("UPDATE runs SET started_at=? WHERE id=?",
                       (stamp - 60, new_id))
        rdb.db.commit()
        for rid_ in (old_id, new_id):
            rdb.set_run_log_state(rid_, "pending")
            rdb.upsert_log_segment(rid_, 1, "com.x", 100, 1)
        rdir = tmp / "logret"
        rdir.mkdir()
        old_file = rdir / (old_id + "-01.log.gz")
        new_file = rdir / (new_id + "-01.log.gz")
        old_file.write_bytes(b"x" * 100)
        new_file.write_bytes(b"y" * 100)
        os.utime(old_file, (stamp - 40 * 86400,) * 2)
        os.utime(new_file, (stamp - 60,) * 2)
        age = testapi.purge_logs(rdb, 14, 0, logs_dir=rdir, now=stamp)
        size = testapi.purge_logs(rdb, 0, 1e-9, logs_dir=rdir, now=stamp)
        check("log retention expires a whole group",
              age["groups_removed"] == 1 and not old_file.exists()
              and new_file.exists() is False and size["groups_removed"] == 1
              and rdb.get_run(old_id)["log_state"] == "expired"
              and not rdb.get_log_segments(old_id),
              "age=%s size=%s" % (age, size))

        # ---- P1 cleanup tool: cases/assignments/runs only -------------------
        rdb = Store(str(tmp / "reset.db"))
        try:
            reset_case = rdb.create_case("待清套件", "待清用例", "", json.dumps(["步骤"]),
                                         "结果", 2)
            reset_person = rdb.create_person("待清人员", "")
            rdb.create_assignments([reset_case], reset_person)
            rdb.create_run("20260101-000000-aaaa", reset_case, reset_person, 0)
            rdb.db.execute("INSERT INTO sessions(id,device,agent,started_at,updated_at,"
                           "pkg,case_run_id) VALUES('s-reset','dev','a',0,0,'',"
                           "'20260101-000000-aaaa')")
            rdb.db.execute("INSERT INTO samples(session_id,device,agent,pkg,ts,seq,fps) "
                           "VALUES('s-reset','dev','a','',0,1,60)")
            rdb.db.commit()
        finally:
            rdb.db.close()
        keep_file = tmp / "reset-artifacts" / "20260101-000000-aaaa.mp4"
        keep_file.parent.mkdir(exist_ok=True)
        keep_file.write_bytes(b"keep")
        subprocess.run([sys.executable, str(ROOT / "tools" / "reset_cases.py"),
                        "--db", str(tmp / "reset.db"), "--apply"],
                       check=True, capture_output=True)
        rconn = sqlite3.connect(str(tmp / "reset.db"))
        try:
            left = {table: rconn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
                    for table in ("cases", "assignments", "runs", "sessions", "samples")}
            unlinked = rconn.execute("SELECT case_run_id FROM sessions").fetchone()[0]
        finally:
            rconn.close()
        backups = list(tmp.glob("reset.before-reset-*.db"))
        check("test cleanup clears cases/assignments/runs only",
              left["cases"] == 0 and left["assignments"] == 0 and left["runs"] == 0
              and left["sessions"] == 1 and left["samples"] == 1
              and unlinked == "" and bool(backups) and keep_file.exists(),
              "left=%s backups=%d" % (left, len(backups)))

        st_status, _, st_raw = api("GET", "/api/test/storage")
        st = json.loads(st_raw.decode("utf-8")) if st_status == 200 else {}
        keys = [i.get("key") for i in st.get("items", [])]
        # 清理口径按启动参数返回（一期默认 keep 30 天、录像 14 天、日志 14 天），
        # 不再是写死的 auto_delete=false，也不再出现「自动清理已关闭」。
        check("storage report mirrors real retention flags (4 cards + policy)",
              st.get("auto_delete") is True
              and (st.get("retention") or {}).get("points", {}).get("days") == 30
              and (st.get("retention") or {}).get("videos", {}).get("days") == 14
              and (st.get("retention") or {}).get("logs", {}).get("days") == 14
              and "保留 30 天" in (st.get("hint") or "")
              and "已关闭" not in (st.get("hint") or "")
              and [c.get("key") for c in st.get("cards", [])]
              == ["database", "points", "logs", "videos"]
              and (st.get("thresholds") or {}).get("levels") == [70, 85, 95]
              and keys == ["videos", "logs", "disk_free"],
              "keys=%s cards=%s auto=%s hint=%s" % (
                  keys, [c.get("key") for c in st.get("cards", [])],
                  st.get("auto_delete"), st.get("hint")))

        # ---- 二期：策略入库 / 热生效 / 审计 / 权限 ------------------------
        stp, _, rawp = api_auth("GET", "/api/test/storage/policy")
        pol = json.loads(rawp) if stp == 200 else {}
        pol_keys = {i.get("key") for i in pol.get("items") or []}
        check("storage policy exposes editable + fixed rules",
              stp == 200 and {"keep_days", "video_days", "log_keep",
                              "video_keep"} <= pol_keys
              and {"minute_days", "recycle_days", "round_budget"} <= pol_keys,
              "status=%s keys=%s" % (stp, sorted(pol_keys)))
        st_low, _, raw_low = api_auth("PUT", "/api/test/storage/policy",
                                      {"keep_days": 5})
        low = json.loads(raw_low) if st_low == 200 else {}
        st_tput, _, _ = api(
            "PUT", "/api/test/storage/policy", {"keep_days": 6},
            headers={"Authorization": "Bearer " + ttok})
        st_rep, _, raw_rep = api_auth("GET", "/api/test/storage")
        rep = json.loads(raw_rep) if st_rep == 200 else {}
        audit_body = json.loads(api_auth("GET", "/api/test/storage/audit")[2] or b"{}")
        check("policy save audits, warns under 7 days, tester cannot write",
              st_low == 200 and bool(low.get("warnings"))
              and st_tput == 403
              and (rep.get("retention") or {}).get("points", {}).get("days") == 5
              and "界面配置" in ((rep.get("retention") or {}).get(
                  "points", {}).get("source") or "")
              and any(a.get("action") == "policy"
                      for a in audit_body.get("items") or []),
              "low=%s tester=%s report=%s" % (st_low, st_tput,
                                              rep.get("retention")))
        st_prev, _, raw_prev = api_auth(
            "GET", "/api/test/storage/policy/preview?keep_days=1")
        prev = json.loads(raw_prev) if st_prev == 200 else {}
        check("policy preview reports impact before saving",
              st_prev == 200 and "points_rows" in prev
              and "video_groups" in prev and isinstance(prev.get("warnings"), list),
              "status=%s keys=%s" % (st_prev, sorted(prev)))
        api_auth("PUT", "/api/test/storage/policy", {"keep_days": 30})

        # ---- 二期：证据标记 / 手动清理 + 回收站 --------------------------
        arts = tmp / "artifacts"
        arts.mkdir(exist_ok=True)
        rid_a = "20260102-030405-aa01"
        rid_b = "20260102-030405-bb02"
        cconn = sqlite3.connect(str(db))
        try:
            for rr in (rid_a, rid_b):
                cconn.execute(
                    "INSERT OR REPLACE INTO runs(id,case_id,person_id,station_id,"
                    "device,status,started_at,ended_at,created_at,video,video_state) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (rr, cid, pid3, 0, "MOCK", "fail", time.time() - 3600,
                     time.time(), time.time(), rr + ".mp4", "uploaded"))
            cconn.commit()
        finally:
            cconn.close()
        (arts / (rid_a + ".mp4")).write_bytes(b"a" * 4096)
        (arts / (rid_b + ".mp4")).write_bytes(b"b" * 2048)
        st_ev_t, _, _ = api(
            "PUT", "/api/test/runs/%s/evidence" % rid_a, {"pin": True},
            headers={"Authorization": "Bearer " + ttok})
        st_ev, _, raw_ev = api_auth(
            "PUT", "/api/test/runs/%s/evidence" % rid_a, {"pin": True})
        conn = sqlite3.connect(str(db))
        try:
            pinned = conn.execute("SELECT evidence_pin FROM runs WHERE id=?",
                                  (rid_a,)).fetchone()[0]
        finally:
            conn.close()
        check("evidence pin is admin/lead only and stored on the run",
              st_ev_t == 403 and st_ev == 200 and pinned == 1,
              "tester=%s admin=%s pin=%s" % (st_ev_t, st_ev, pinned))

        st_pv, _, raw_pv = api_auth(
            "GET", "/api/test/storage/purge/preview?kind=video")
        pv = json.loads(raw_pv) if st_pv == 200 else {}
        st_purge, _, raw_purge = api_auth(
            "POST", "/api/test/storage/purge",
            {"token": pv.get("token"), "confirm": "清理", "kind": "video"})
        pured = json.loads(raw_purge) if st_purge == 200 else {}
        st_rec, _, raw_rec = api_auth("GET", "/api/test/storage/recycle")
        rec = json.loads(raw_rec) if st_rec == 200 else {}
        batches = rec.get("batches") or []
        # rid_a 已打证据标记，手动清理也不能动它；只有 rid_b 进回收站。
        moved_away = not (arts / (rid_b + ".mp4")).exists()
        pinned_kept = (arts / (rid_a + ".mp4")).exists()
        st_restore = 0
        if batches:
            st_restore, _, raw_restore = api_auth(
                "POST", "/api/test/storage/recycle/%s/restore" % batches[0]["batch"], {})
        check("manual purge previews, moves to recycle bin and restores",
              st_pv == 200 and (pv.get("groups") or 0) >= 1
              and st_purge == 200 and moved_away and pinned_kept and bool(batches)
              and st_restore == 200 and (arts / (rid_a + ".mp4")).exists()
              and (arts / (rid_b + ".mp4")).exists(),
              "preview=%s purge=%s batches=%s restore=%s" %
              (pv.get("groups"), st_purge, len(batches), st_restore))

        # ---- 二期：导出 zip + manifest / SHA256 --------------------------
        st_exp, _, raw_exp = api_auth("POST", "/api/test/storage/exports",
                                      {"project_id": 0})
        exp = json.loads(raw_exp) if st_exp == 200 else {}
        job = exp.get("job") or {}
        ready = {}
        for _ in range(50):
            time.sleep(0.1)
            lst = json.loads(api_auth("GET", "/api/test/storage/exports")[2] or b"{}")
            ready = next((j for j in lst.get("jobs") or []
                          if j.get("id") == job.get("id")), {})
            if ready.get("status") in ("ready", "failed"):
                break
        zip_ok = False
        if ready.get("status") == "ready":
            dstatus, _, zbody = api_auth(
                "GET", "/api/test/storage/exports/%s/download" % ready["id"])
            try:
                with zipfile.ZipFile(io.BytesIO(zbody)) as zf:
                    names = zf.namelist()
                    manifest = json.loads(zf.read("manifest.json"))
                    zip_ok = (dstatus == 200 and "results.csv" in names
                              and any(n.endswith(".mp4") for n in names)
                              and bool(manifest.get("files"))
                              and all(len(f.get("sha256") or "") == 64
                                      for f in manifest["files"]))
            except (zipfile.BadZipFile, ValueError):
                zip_ok = False
        check("export builds zip with mp4 + CSV + SHA256 manifest",
              st_exp == 200 and zip_ok, "status=%s job=%s" % (
                  ready.get("status"), ready.get("error")))

        st_em = json.loads(api_auth("GET", "/api/test/storage")[2] or b"{}")
        em = st_em.get("emergency") or {}
        check("emergency state is exposed and does not pause on a healthy disk",
              "active" in em and "pause_recordings" in em
              and em.get("thresholds", {}).get("used_pct") == 95.0,
              "emergency=%s" % em)

        # ---- 二期：1 分钟聚合 / 按数量保留 / 证据保护 / 5GB 预算 ----------
        rdb2 = Store(str(tmp / "phase2.db"))
        rcase2 = rdb2.create_case("二期保留", "二期保留", "", json.dumps(["步骤"]), "结果", 2)
        rperson2 = rdb2.create_person("二期人员", "")
        rart2 = tmp / "phase2-art"
        rlog2 = tmp / "phase2-log"
        rart2.mkdir(exist_ok=True)
        rlog2.mkdir(exist_ok=True)
        saved_paths = (testapi.ARTIFACTS, testapi.LOG_DIR,
                       retention.RECYCLE_DIR, retention.EXPORT_DIR)
        testapi.ARTIFACTS = rart2
        testapi.LOG_DIR = rlog2
        retention.RECYCLE_DIR = tmp / "phase2-recycle"
        retention.EXPORT_DIR = tmp / "phase2-export"
        now2 = time.time()
        try:
            old2 = "20260103-000000-cc01"
            pinned2 = "20260103-000000-cc02"
            rdb2.create_run(old2, rcase2, rperson2, 0)
            rdb2.create_run(pinned2, rcase2, rperson2, 0)
            for rid_ in (old2, pinned2):
                rdb2.finish_run_with_bugs(
                    rid_, "fail", "", "pending",
                    bugs=[{"title": "二期缺陷", "severity": "major"}])
                rdb2.db.execute(
                    "UPDATE runs SET started_at=? WHERE id=?",
                    (now2 - 40 * 86400, rid_))
            rdb2.set_run_evidence(pinned2, 1)
            sess2 = "p2-" + old2
            rdb2.db.execute(
                "INSERT INTO sessions(id,device,agent,started_at,updated_at,pkg,"
                "case_run_id) VALUES(?,?,?,?,?,?,?)",
                (sess2, "DEV-P2", "a", now2 - 40 * 86400, now2, "", old2))
            rdb2.db.execute(
                "INSERT INTO samples(session_id,device,agent,pkg,ts,seq,fps) "
                "VALUES(?,?,?,?,?,1,60)", (sess2, "DEV-P2", "a", "", now2 - 40 * 86400))
            rdb2.db.commit()
            (rart2 / (old2 + ".mp4")).write_bytes(b"o" * 1024)
            (rart2 / (pinned2 + ".mp4")).write_bytes(b"p" * 1024)
            (rlog2 / (old2 + "-01.log.gz")).write_bytes(b"l" * 512)
            # 同一用例 5 次 fail 录像：按用例只留最近 3 次。
            count_runs = []
            for i in range(5):
                rr = "2026020%d-000000-dd0%d" % (i, i)
                rdb2.create_run(rr, rcase2, rperson2, 0)
                rdb2.finish_run_with_bugs(
                    rr, "fail", "", "pending",
                    bugs=[{"title": "量", "severity": "major"}])
                rdb2.db.execute("UPDATE runs SET started_at=? WHERE id=?",
                                (now2 - 86400 + i, rr))
                (rart2 / (rr + ".mp4")).write_bytes(b"x" * 100)
                count_runs.append(rr)
            rdb2.db.commit()
            rep2 = retention.run_cleanup(
                type("H", (), {"store": rdb2})(), now=now2, trigger="selftest")
            left = sorted(p.name for p in rart2.glob("*.mp4"))
            minute_rows = rdb2.db.execute(
                "SELECT COUNT(*) FROM samples_minute").fetchone()[0]
            samples_left = rdb2.db.execute(
                "SELECT COUNT(*) FROM samples WHERE session_id=?", (sess2,)).fetchone()[0]
            check("1-minute aggregation replaces raw points, evidence stays",
                  minute_rows >= 1 and samples_left == 0
                  and (rart2 / (pinned2 + ".mp4")).exists()
                  and not (rart2 / (old2 + ".mp4")).exists()
                  and not (rlog2 / (old2 + "-01.log.gz")).exists()
                  and len(left) == 4,  # 3 条数量保留 + 1 条证据
                  "minute=%s samples=%s left=%s" % (minute_rows, samples_left, left))
            check("per-case fail videos keep newest 3 and 5GB round budget is fixed",
                  sorted(left) == sorted([r + ".mp4" for r in count_runs[-3:]]
                                         + [pinned2 + ".mp4"])
                  and retention.ROUND_BUDGET_BYTES == 5 * 1024 ** 3
                  and retention.CLEANUP_EVERY_SECONDS == 6 * 3600
                  and rep2.get("budget_hit") is False,
                  "left=%s report=%s" % (left, rep2))
        finally:
            (testapi.ARTIFACTS, testapi.LOG_DIR,
             retention.RECYCLE_DIR, retention.EXPORT_DIR) = saved_paths
            rdb2.db.close()

        # 放在所有 connections 用例之后：带 station_id 的 tasks 请求会记 app 心跳。
        _, _, b4_body = api_auth("POST", "/api/test/bugs", {
            "title": "无工位回归自测 " + tag, "severity": "major", "case_id": cid})
        bug4 = json.loads(b4_body).get("bug") or {}
        for step in ("confirmed", "fixing", "verifying"):
            api_auth("POST", "/api/test/bugs/%s/state" % bug4.get("id"),
                     {"state": step})
        _, _, a4_body = api_auth(
            "POST", "/api/test/bugs/%s/regression" % bug4.get("id"),
            {"person_id": pid2})
        a4 = json.loads(a4_body).get("assignment") or {}
        a4_id = a4.get("id")
        conn = sqlite3.connect(str(db))
        try:
            conn.execute("UPDATE assignments SET station_id=0 WHERE id=?", (a4_id,))
            conn.commit()
        finally:
            conn.close()
        _, _, t_nostat_body = api(
            "GET", "/api/test/tasks?person_id=%s&station_id=%s&client_version=0.3.16"
            % (pid2, station_id))
        t_nostat = json.loads(t_nostat_body)
        regs_nostat = [t for t in (t_nostat.get("todo") or [])
                       if t.get("kind") == "regression"]
        check("regression without a station still reaches its owner",
              any(t.get("bug_id") == bug4.get("id")
                  and t.get("assignment_id", t.get("id")) == a4_id
                  for t in regs_nostat),
              "reg_todo=%s" % ([t.get("bug_id") for t in regs_nostat],))

        st_a4run, _, a4run_body = api(
            "POST", "/api/test/assignments/%s/rerun" % a4_id, {})
        check("regression rerun without a station is rejected",
              st_a4run == 400
              and json.loads(a4run_body).get("error") == "station_id_required",
              "status=%s body=%s" % (st_a4run, a4run_body[:80]))

        _, _, sl0_body = api_auth("GET", "/api/test/stations")
        sl0 = json.loads(sl0_body) or {}
        bound_devices = {s.get("device") for s in (sl0.get("stations") or [])}
        free_device = next((d.get("device") for d in (sl0.get("devices") or [])
                            if d.get("agent_online")
                            and d.get("device") not in bound_devices), "")
        st_st2, _, st2_body = (0, {}, b"{}") if not free_device else api_auth(
            "POST", "/api/test/stations", {
                "name": "自测回归工位-" + tag, "device": free_device})
        sid2 = (json.loads(st2_body) or {}).get("id") or 0
        if st_st2 != 201:
            # 没有第二台在线设备时，退回已存在工位列表里的第二台；仍没有就跳过。
            other = next((s for s in (sl0.get("stations") or [])
                          if int(s.get("id") or 0) != station_row_id), {})
            sid2 = int(other.get("id") or 0)
        check("second station available for regression station switching",
              sid2 > 0,
              "status=%s body=%s" % (st_st2, st2_body[:80]))

        st_a4run, _, a4run_body = api(
            "POST", "/api/test/assignments/%s/rerun" % a4_id,
            {"station_id": station_row_id})
        a4run = json.loads(a4run_body)
        check("regression run records the station chosen at start",
              st_a4run == 201 and a4run.get("kind") == "regression"
              and (a4run.get("station") or {}).get("id") == station_row_id,
              "status=%s station=%s expected=%s" %
              (st_a4run, (a4run.get("station") or {}).get("id"), station_row_id))
        api("POST", "/api/test/runs/%s/cancel" % a4run.get("run_id"), {})

        st_a4run2, _, a4run2_body = api(
            "POST", "/api/test/assignments/%s/rerun" % a4_id,
            {"station_id": sid2})
        a4run2 = json.loads(a4run2_body)
        check("switching station records the new station on the new run",
              st_a4run2 == 201
              and (a4run2.get("station") or {}).get("id") == sid2,
              "status=%s station=%s expected=%s" %
              (st_a4run2, (a4run2.get("station") or {}).get("id"), sid2))
        api("POST", "/api/test/runs/%s/cancel" % a4run2.get("run_id"), {})

        st_nb, _, nb_body = api_auth("POST", "/api/test/bugs", {
            "title": "批量回归分配-" + tag, "severity": "major",
            "description": "批量分配只选人"})
        nb_id = (json.loads(nb_body).get("bug") or {}).get("id") or 0
        for want in ("confirmed", "fixing", "verifying"):
            api_auth("POST", "/api/test/bugs/%s/state" % nb_id, {"state": want})
        st_ba, _, ba_body = api_auth("POST", "/api/test/regressions/assign", {
            "bug_ids": [nb_id], "person_id": pid2})
        ba_data = json.loads(ba_body)
        ba_reg = (ba_data.get("assigned") or [{}])[0].get("assignment") or {}
        check("batch regression assignment picks a person without a station",
              st_ba in (200, 201) and ba_data.get("count") == 1
              and int(ba_reg.get("station_id") or 0) == 0,
              "status=%s count=%s station=%s" %
              (st_ba, ba_data.get("count"), ba_reg.get("station_id")))
        if ba_reg.get("id"):
            api("DELETE", "/api/test/assignments/%s" % ba_reg["id"], {})

        st_legacy, _, legacy_body = api_auth(
            "POST", "/api/test/bugs/%s/regression" % nb_id,
            {"person_id": pid2, "station_id": station_row_id, "reassign": True})
        legacy_reg = json.loads(legacy_body).get("assignment") or {}
        check("historical regression assignment with a station still works",
              st_legacy == 201
              and int(legacy_reg.get("station_id") or 0) == station_row_id,
              "status=%s station=%s" % (st_legacy, legacy_reg.get("station_id")))
        if legacy_reg.get("id"):
            api("DELETE", "/api/test/assignments/%s" % legacy_reg["id"], {})

        eb_ok, eb_msg = check_error_board_migration()
        check("legacy DB gets error board columns, indexes and origin backfill",
              eb_ok, eb_msg)
        check_error_board(db, tag, check)

        return 0 if all(ok for _, ok, _ in checks) else 1
    finally:
        all_procs = [(agent, "agent"), (agent2, "agent2"), (server, "server")]
        for proc, name in all_procs:
            if proc:
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if viewer:
            viewer.stop()
        for name, sink in (("agent", agent_log), ("agent2", agent2_log),
                           ("server", server_log)):
            if sink:
                print("---- %s output (tail) ----" % name)
                print("\n".join(list(sink)[-25:]))
        print("\n%d/%d checks passed" % (sum(1 for _, ok, _ in checks if ok), len(checks)))


if __name__ == "__main__":
    sys.exit(main())
