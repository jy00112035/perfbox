#!/usr/bin/env python3
"""Check the viewer side of a *running* server: snapshot, device bar, focus.

Unlike selftest.py this talks to the live server on 8765, so it verifies the
real dashboard payload (device list, Chinese app names, recent samples).

    python tools/viewer_check.py [--url ws://127.0.0.1:8765/ws?role=viewer&token=perfbox]
"""

import argparse
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from common.ws import WSClient  # noqa: E402

DEFAULT = "ws://127.0.0.1:8765/ws?role=viewer&token=perfbox"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT)
    ap.add_argument("--wait", type=float, default=8.0)
    args = ap.parse_args()

    got = {"snapshot": None, "focus": None, "history": None}
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                             ("  -> " + detail) if detail else ""))

    def on_msg(client, msg):
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "snapshot":
            got["snapshot"] = msg
        elif kind == "focus":
            got["focus"] = msg
        elif kind == "history" and got["history"] is None:
            got["history"] = msg

    client = WSClient(args.url, on_message=on_msg)
    threading.Thread(target=client.run, kwargs={"retry": 1.0}, daemon=True).start()
    deadline = time.time() + args.wait
    while time.time() < deadline and not client.is_connected():
        time.sleep(0.1)
    while time.time() < deadline and got["snapshot"] is None:
        time.sleep(0.1)

    snap = got["snapshot"]
    check("snapshot received", snap is not None)
    if not snap:
        return 1

    devices = snap.get("devices") or []
    check("device bar has >=1 device", bool(devices), str(len(devices)))
    for d in devices:
        print("         %s  agent=%s online=%s pkg=%s label=%s samples=%s"
              % (d.get("device"), d.get("agent_id"), d.get("agent_online"),
                 d.get("pkg"), d.get("app_label") or "-", d.get("sample_count")))
    check("snapshot carries primary device", bool(snap.get("device")))
    check("snapshot replays recent samples", len(snap.get("samples") or []) > 0,
          "%d samples" % len(snap.get("samples") or []))

    labels = snap.get("labels") or {}
    cjk = [k for k, v in labels.items() if v and any(
        "\u4e00" <= ch <= "\u9fff" for ch in v)]
    check("labels include a Chinese app name", bool(cjk), str(len(cjk)))
    bad = [k for k in labels if not k or " " in k or any(
        "\u4e00" <= ch <= "\u9fff" for ch in k)]
    check("no junk label keys", not bad, str(bad))

    target = snap.get("device")
    if target:
        client.send_json({"type": "command", "cmd": "select", "device": target})
        deadline = time.time() + 5
        while time.time() < deadline and got["focus"] is None:
            time.sleep(0.1)
        focus = got["focus"]
        check("select returns focus payload", focus is not None)
        if focus:
            check("focus device matches", focus.get("device") == target,
                  str(focus.get("device")))
            check("focus carries samples", len(focus.get("samples") or []) > 0,
                  "%d samples" % len(focus.get("samples") or []))
        client.send_json({"type": "command", "cmd": "load",
                          "session": focus.get("session_id") if focus else ""})
        deadline = time.time() + 5
        while time.time() < deadline and got["history"] is None:
            time.sleep(0.1)
        hist = got["history"]
        check("history replay for focused session", bool(hist and hist.get("samples")),
              "%d rows" % len((hist or {}).get("samples") or []))

    client.stop()
    print("\n%d/%d checks passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
