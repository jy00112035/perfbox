#!/usr/bin/env python3
"""End-to-end smoke test with a synthetic (mock) device.

Starts the local server, a mock agent and a viewer WebSocket client, then
verifies real-time fan-out, SQLite persistence, CSV export, scene markers,
control commands and spool acknowledgement. No adb or real device required.

    python tools/selftest.py
"""

import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "agent"))
from common.ws import WSClient  # noqa: E402
from storage import Store  # noqa: E402
from logprobe import normalize  # noqa: E402

PORT = 8799
TOKEN = "selftest"
BASE = "http://127.0.0.1:%d" % PORT


def wait_health(timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=1) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def main():
    tmp = Path(tempfile.mkdtemp(prefix="perfbox-selftest-"))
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

    def start_server():
        return subprocess.Popen(
            [sys.executable, str(ROOT / "server" / "app.py"),
             "--host", "127.0.0.1", "--port", str(PORT), "--token", TOKEN, "--db", str(db)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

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
        check("server health", wait_health())
        if not checks[-1][1]:
            return 1
        frame = normalize("at f123.a(Unknown Source:42)")
        check("fingerprint keeps obfuscated class names",
              frame != normalize("at f456.a(Unknown Source:42)") and ":<n>" in frame,
              frame)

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

        with urllib.request.urlopen(BASE + "/api/sessions", timeout=3) as resp:
            sessions = json.load(resp)["sessions"]
        check("session persisted", len(sessions) >= 1 and sessions[0]["n"] >= 5,
              "rows=%s" % (sessions[0]["n"] if sessions else 0))

        with urllib.request.urlopen(BASE + "/api/csv?session=" + sessions[0]["id"], timeout=3) as resp:
            csv_text = resp.read().decode("utf-8-sig")
        rows = [l for l in csv_text.strip().splitlines() if l]
        check("csv export", len(rows) >= 6 and rows[0].startswith("time,ts_ms"),
              "%d lines" % len(rows))

        with urllib.request.urlopen(BASE + "/api/errors?session=" + sessions[0]["id"],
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

        with urllib.request.urlopen(BASE + "/api/version", timeout=3) as resp:
            ver = json.load(resp)
        check("update version endpoint", len(str(ver.get("hash") or "")) == 12,
              str(ver))
        with urllib.request.urlopen(BASE + "/api/update", timeout=10) as resp:
            zipdata = resp.read()
        znames = zipfile.ZipFile(io.BytesIO(zipdata)).namelist()
        check("update payload carries agent code",
              zipdata[:2] == b"PK" and "agent/agent.py" in znames
              and "agent/logprobe.py" in znames and "common/version.py" in znames,
              "%d files" % len(znames))

        with urllib.request.urlopen(BASE + "/", timeout=3) as resp:
            html = resp.read().decode("utf-8")
        check("dashboard served", "PerfBox" in html and "app.js" in html)

        before = len(sessions)
        viewer.send_json({"type": "command", "cmd": "start", "pkg": "com.example.game"})
        time.sleep(1.2)
        check("new-session command",
              any(m.get("type") == "session" and m.get("running") for m in messages))
        with urllib.request.urlopen(BASE + "/api/sessions", timeout=3) as resp:
            after = len(json.load(resp)["sessions"])
        check("new session row created", after > before, "%d -> %d" % (before, after))

        # --- LAN outage: kill the server, let the agent buffer, then restart ---
        with urllib.request.urlopen(BASE + "/api/sessions", timeout=3) as resp:
            sid = json.load(resp)["sessions"][0]["id"]
        with urllib.request.urlopen(BASE + "/api/csv?session=" + sid, timeout=3) as resp:
            before_rows = len(resp.read().decode("utf-8-sig").strip().splitlines())
        server.terminate()
        try:
            server.communicate(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
        time.sleep(3.0)
        server = start_server()
        check("server restart", wait_health())
        time.sleep(4.0)
        with urllib.request.urlopen(BASE + "/api/csv?session=" + sid, timeout=3) as resp:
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
        end = time.time() + 8
        devs = []
        while time.time() < end:
            with urllib.request.urlopen(BASE + "/api/devices", timeout=3) as resp:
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
            with urllib.request.urlopen(BASE + "/api/history?session=" + sid, timeout=3) as resp:
                histories[dev] = json.load(resp)["samples"]
        check("samples isolated per device",
              all(rows and all(r["device"] == dev for r in rows)
                  for dev, rows in histories.items()),
              ", ".join("%s=%d" % (d, len(r)) for d, r in histories.items()))

        target = "MOCK-DEVICE-2"
        viewer.send_json({"type": "command", "cmd": "start", "device": target})
        time.sleep(1.0)
        with urllib.request.urlopen(BASE + "/api/devices", timeout=3) as resp:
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

        return 0 if all(ok for _, ok, _ in checks) else 1
    finally:
        all_procs = [(agent, "agent"), (agent2, "agent2"), (server, "server")]
        for proc, name in all_procs:
            if proc:
                proc.terminate()
                try:
                    out = proc.communicate(timeout=4)[0]
                    if out:
                        print("---- %s output ----" % name)
                        print("\n".join(out.splitlines()[-25:]))
                except subprocess.TimeoutExpired:
                    proc.kill()
        if viewer:
            viewer.stop()
        print("\n%d/%d checks passed" % (sum(1 for _, ok, _ in checks if ok), len(checks)))


if __name__ == "__main__":
    sys.exit(main())
