"""Publish an Android APK to the server's auto-update channel.

Usage:
  python tools/publish_apk.py --app executor --file build/app-release.apk \
         --version 1.2.0 [--notes "修复结果页闪退"] [--mandatory] \
         [--min-supported 1.1.0] [--apk-dir server/apks]

What it does (stdlib only):
  - checks the x.y.z version and derives versionCode = x*10000 + y*100 + z
  - copies the APK to <apk-dir>/<app>/<app>-<code>-<x.y.z>.apk
  - writes/updates index.json (latest + min_supported + history)
  - keeps the newest 5 packages, deletes older ones it published

The server reads index.json on every check, so no restart is needed.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ("executor", "recorder")
VER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
FILE_RE = re.compile(r"^[a-z]+-\d+-\d+\.\d+\.\d+\.apk$")
KEEP = 5


def version_code(text):
    m = VER_RE.match(text or "")
    if not m:
        raise SystemExit("bad version %r: expected x.y.z" % text)
    x, y, z = (int(g) for g in m.groups())
    if x > 99 or y > 99 or z > 99:
        raise SystemExit("version parts must be 0..99")
    return x * 10000 + y * 100 + z


def sha256_of(path):
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_index(path):
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_index(path, data):
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    os.replace(str(tmp), str(path))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", required=True, choices=APPS)
    ap.add_argument("--file", required=True, help="built APK path")
    ap.add_argument("--version", required=True, help="x.y.z (must increase)")
    ap.add_argument("--notes", default="", help="release notes shown in the app")
    ap.add_argument("--mandatory", action="store_true",
                    help="block the old version at the app entry")
    ap.add_argument("--min-supported", default="",
                    help="bump min_supported to this x.y.z (optional)")
    ap.add_argument("--apk-dir", default=str(ROOT / "server" / "apks"))
    args = ap.parse_args(argv)

    src = Path(args.file)
    if not src.is_file():
        raise SystemExit("apk not found: %s" % src)
    code = version_code(args.version)
    base = Path(args.apk_dir) / args.app
    base.mkdir(parents=True, exist_ok=True)
    index_path = base / "index.json"
    data = load_index(index_path)
    latest = data.get("latest") or {}
    old_code = int(latest.get("code") or 0)
    if old_code and code <= old_code:
        raise SystemExit("version %s (code %d) must be greater than current %s (code %d)"
                         % (args.version, code, latest.get("name"), old_code))

    name = "%s-%d-%s.apk" % (args.app, code, args.version)
    if not FILE_RE.match(name):
        raise SystemExit("unexpected package name: %s" % name)
    dst = base / name
    if src.resolve() != dst.resolve():
        shutil.copyfile(str(src), str(dst))
    size = dst.stat().st_size
    digest = sha256_of(dst)

    entry = {"code": code, "name": args.version, "file": name,
             "size": size, "sha256": digest, "notes": args.notes,
             "mandatory": bool(args.mandatory),
             "published_at": int(time.time())}

    min_code = old_code
    if args.min_supported:
        min_code = version_code(args.min_supported)
        if min_code > code:
            raise SystemExit("min-supported cannot be newer than the release")
    elif data.get("min_supported", {}).get("code"):
        min_code = int(data["min_supported"]["code"])

    history = []
    if latest:
        history.append({k: latest.get(k) for k in
                        ("code", "name", "file", "size", "sha256", "published_at", "notes")})
    history += [h for h in (data.get("history") or []) if isinstance(h, dict)]
    seen, merged = {code}, []
    for item in history:
        c = int(item.get("code") or 0)
        if c and c not in seen:
            seen.add(c)
            merged.append(item)
    merged = merged[:KEEP]

    write_index(index_path, {
        "app": args.app, "latest": entry,
        "min_supported": {"code": min_code},
        "history": merged,
    })

    keep_files = {name} | {str(h.get("file") or "") for h in merged}
    removed = []
    for old in base.glob("*.apk"):
        if FILE_RE.match(old.name) and old.name not in keep_files:
            try:
                old.unlink()
                removed.append(old.name)
            except OSError:
                pass

    print("published %s %s (code %d)" % (args.app, args.version, code))
    print("  file   : %s (%d bytes)" % (dst, size))
    print("  sha256 : %s" % digest)
    print("  policy : mandatory=%s min_supported=%s" % (entry["mandatory"], min_code))
    if removed:
        print("  pruned : %s" % ", ".join(sorted(removed)))
    print("  index  : %s" % index_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
