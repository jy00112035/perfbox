#!/usr/bin/env python3
"""PerfBox supervisor — keeps the server process alive and hot-restarts it
when the Python sources change.

Why: the container bind-mounts ./app, so updating code only needs a process
restart, not a container rebuild. This wrapper watches the .py files and
restarts the child automatically, so deployments need no NAS interaction.

Behaviour:
  * starts `python server/app.py ...` from env vars
  * polls every 2 s for content changes in server/**.py and common/**.py
  * a file named RESTART in the app root forces a restart (then is removed)
  * if the child exits on its own it is restarted with a small backoff
  * SIGTERM/SIGINT are forwarded to the child, so `docker stop` is clean

Only stdlib; runs on python:3.12-slim.
"""
import hashlib
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
WATCH_DIRS = ("server", "common")
WATCH_SUFFIX = ".py"
POLL_INTERVAL = 2.0
STOP_TIMEOUT = 6.0

_stopping = False


def log(msg):
    print("[sup] %s %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def code_fingerprint():
    """md5 over (relative path, content) of every watched .py file."""
    h = hashlib.md5()
    files = []
    for d in WATCH_DIRS:
        base = APP_DIR / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*" + WATCH_SUFFIX)):
            if "__pycache__" in p.parts:
                continue
            files.append(p)
    for p in files:
        h.update(str(p.relative_to(APP_DIR)).encode())
        try:
            h.update(p.read_bytes())
        except OSError:
            h.update(b"<unreadable>")
    return h.hexdigest()[:12], len(files)


def build_command():
    token = os.environ.get("PERFBOX_TOKEN", "")
    port = os.environ.get("PERFBOX_PORT", "8765")
    db = os.environ.get("PERFBOX_DB", "/data/perfbox.db")
    extra = os.environ.get("PERFBOX_EXTRA_ARGS", "").split()
    # 可选的本地参数文件（改完写 RESTART 生效，不用重建容器）
    args_file = APP_DIR / "perfbox.args"
    try:
        if args_file.is_file():
            for line in args_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    extra += shlex.split(line)
    except OSError:
        pass
    cmd = [
        sys.executable, "server/app.py",
        "--host", "0.0.0.0",
        "--port", str(port),
        "--token", token,
        "--db", db,
    ] + extra
    return cmd


def start_child():
    cmd = build_command()
    log("starting: %s" % " ".join(cmd[:3] + ["..."]))
    return subprocess.Popen(cmd, cwd=str(APP_DIR))


def stop_child(child, why):
    log("stopping server (%s)" % why)
    if child.poll() is not None:
        return
    try:
        child.terminate()
        child.wait(timeout=STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        log("server did not exit in %.0fs, killing" % STOP_TIMEOUT)
        child.kill()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _handle_signal(signum, frame):
    global _stopping
    _stopping = True


def write_heartbeat():
    """Small liveness marker so the deployment can be verified from outside."""
    try:
        (APP_DIR / ".supervisor").write_text(str(int(time.time())), encoding="utf-8")
    except OSError:
        pass


def main():
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    write_heartbeat()
    fp, nfiles = code_fingerprint()
    log("watching %d py files, code=%s" % (nfiles, fp))
    child = start_child()
    started_at = time.time()
    crashes = 0
    last_beat = time.time()

    while True:
        if _stopping:
            stop_child(child, "container stop")
            log("bye")
            return 0

        time.sleep(POLL_INTERVAL)
        if time.time() - last_beat > 10:
            write_heartbeat()
            last_beat = time.time()

        # 1) forced restart via sentinel
        sentinel = APP_DIR / "RESTART"
        forced = sentinel.exists()
        if forced:
            try:
                sentinel.unlink()
            except OSError:
                pass

        # 2) code change detection
        new_fp, _ = code_fingerprint()
        if new_fp != fp or forced:
            log("code change %s -> %s%s, restarting" % (
                fp, new_fp, " (RESTART file)" if forced else ""))
            stop_child(child, "code update")
            fp = new_fp
            child = start_child()
            started_at = time.time()
            crashes = 0
            continue

        # 3) child exited on its own -> restart with backoff
        rc = child.poll()
        if rc is not None:
            uptime = time.time() - started_at
            if uptime < 5:
                crashes += 1
            else:
                crashes = 0
            delay = min(30, 2 * max(1, crashes))
            log("server exited code=%s after %.1fs, restarting in %ds" % (rc, uptime, delay))
            time.sleep(delay)
            child = start_child()
            started_at = time.time()


if __name__ == "__main__":
    sys.exit(main())
