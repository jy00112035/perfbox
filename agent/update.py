"""Executor-side self-update: pull the latest agent code from the server.

Design points:
  - Runs once at process start (before any capture work), never mid-run.
  - Content-hash comparison (common/version.py), so nothing is bumped by hand.
  - The update zip only ever contains agent/*.py and common/*.py -- config,
    spool, labels and logs are local state and are never touched.
  - Loop guard: after one update the process re-execs itself with
    PB_UPDATED=1; a second mismatch is logged and ignored, so a broken
    server payload can never crash-loop an executor.
  - All HTTP goes through a no-proxy opener: a local Clash-style proxy would
    otherwise answer LAN requests with 403 and break updates.
"""

import io
import json
import re
import sys
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from common.version import code_hash

HERE = Path(__file__).resolve().parent          # .../agent
ROOT = HERE.parent                               # executor root (or source root)

_SAFE_ENTRY = re.compile(r"^(agent|common)/[A-Za-z0-9_]+\.py$")
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def local_code_hash():
    return code_hash(HERE, ROOT / "common")


def server_http_base(server_url):
    """ws://host:port/ws?... -> http://host:port"""
    u = urlparse(server_url)
    if not u.hostname:
        return ""
    return "http://%s:%d" % (u.hostname, u.port or 8765)


def _token_query(server_url):
    """Keep the service-to-service token channel: /api/version|update need it."""
    token = (parse_qs(urlparse(server_url).query).get("token") or [""])[0]
    return ("?token=" + quote(token)) if token else ""


def _check(base, token_q="", timeout=4):
    with _NO_PROXY.open(base + "/api/version" + token_q, timeout=timeout) as resp:
        return json.load(resp)


def _download(base, token_q="", timeout=20):
    with _NO_PROXY.open(base + "/api/update" + token_q, timeout=timeout) as resp:
        data = resp.read()
    if data[:2] != b"PK" or len(data) < 100:
        raise ValueError("update payload is not a zip (%d bytes)" % len(data))
    return data


def _apply(data):
    """Extract only agent/*.py and common/*.py over the local tree."""
    root = ROOT
    applied = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            if info.is_dir() or not _SAFE_ENTRY.match(info.filename):
                continue
            target = root / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(info))
            applied.append(info.filename)
    return applied


def check_and_update(server_url, log=print):
    """Returns True when new code was applied (caller should re-exec)."""
    if not server_url:
        return False
    if _already_updated():
        return False
    base = server_http_base(server_url)
    if not base:
        return False
    token_q = _token_query(server_url)
    try:
        remote = _check(base, token_q)
        remote_hash = str(remote.get("hash") or "")
    except Exception as exc:  # noqa: BLE001 - update must never be fatal
        log("[upd] server unreachable (%s), skipping update" % exc)
        return False
    if not remote_hash or remote_hash == local_code_hash():
        return False
    try:
        applied = _apply(_download(base, token_q))
    except Exception as exc:  # noqa: BLE001
        log("[upd] update failed: %s (keeping current code)" % exc)
        return False
    if not applied:
        log("[upd] server has hash %s but no safe files matched" % remote_hash)
        return False
    log("[upd] applied %d files from server (hash %s)" % (len(applied), remote_hash))
    return True


def _already_updated():
    import os
    return bool(os.environ.get("PB_UPDATED"))


def reexec(log=print):
    """Restart this process with the fresh code, once."""
    import os
    os.environ["PB_UPDATED"] = "1"
    argv = [sys.executable] + sys.argv
    if not sys.executable.lower().endswith("pythonw.exe"):
        argv.insert(1, "-u")
    log("[upd] restarting with new code")
    try:
        os.execv(sys.executable, argv)
    except OSError as exc:  # execv failed: keep running the old code
        log("[upd] restart failed (%s); continuing with previous code" % exc)
