"""Crash evidence packs: keep devs the context the live stream throws away.

When logprobe first sees a crash/ANR fingerprint it calls collect() with an
adb shell runner. The pack is a zip under agent/crashlogs/ holding:

  logcat.txt    full `logcat -d -v time` dump (all levels, all processes)
  meminfo.txt   `dumpsys meminfo <pkg>` right after the crash
  anr_traces.txt  newest /data/anr file (skipped when the ROM hides it)
  tombstone.txt   newest /data/tombstones file (ditto)

The zip file name rides the error item as `evidence`, so the dashboard can
point the developer straight at the pack. Purely local: nothing is uploaded,
no protocol or server changes are required for the file itself.
"""

import re
import subprocess
import threading
import time
import zipfile
from pathlib import Path

MAX_FILE_BYTES = 8 * 1024 * 1024
KEEP_PACKS = 20
_LOCK = threading.Lock()

# ROM error text that means "not readable from a non-root shell"; treat as skip.
_SKIP_MARKS = ("Permission denied", "No such file or directory", "not found",
               "PermissionDenied")


def adb_runner(adb, serial, timeout=20):
    def run(cmd):
        proc = subprocess.run(
            [adb, "-s", serial, "shell", cmd],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
        return proc.stdout.decode("utf-8", "replace")
    return run


def _readable(text):
    t = text.strip()
    return t and not any(mark in t for mark in _SKIP_MARKS) and len(t) > 40


def _newest_file(runner, listing):
    names = [n.strip() for n in listing.split() if re.fullmatch(r"[\w.-]+", n.strip() or "")]
    return names[0] if names else None


def collect(runner, pkg, kind, fp, out_dir, log=None, now=None):
    """Build one evidence zip; returns its file name or None when nothing
    could be read (e.g. adb wedged after the crash)."""
    parts = []
    try:
        dump = runner("logcat -d -v time")
        if _readable(dump):
            parts.append(("logcat.txt", dump))
    except (subprocess.SubprocessError, OSError) as exc:
        if log:
            log("[crashkit] logcat dump failed: %s" % exc)
    try:
        mem = runner("dumpsys meminfo %s" % pkg) if pkg else runner("dumpsys meminfo")
        if _readable(mem):
            parts.append(("meminfo.txt", mem))
    except (subprocess.SubprocessError, OSError):
        pass

    for shell_dir, name in (("/data/anr", "anr_traces.txt"),
                            ("/data/tombstones", "tombstone.txt")):
        try:
            newest = _newest_file(runner, runner("ls -t %s" % shell_dir))
            if newest:
                txt = runner("cat %s/%s" % (shell_dir, newest))
                if _readable(txt):
                    parts.append((name, txt))
        except (subprocess.SubprocessError, OSError):
            continue

    if not parts:
        if log:
            log("[crashkit] nothing readable, no pack for %s" % fp[:40])
        return None

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
    safe_fp = re.sub(r"[^A-Za-z0-9_.-]", "_", str(fp))[:48]
    zip_name = "%s_%s_%s.zip" % (stamp, kind, safe_fp)
    with _LOCK:  # two crashes racing must not interleave the prune
        with zipfile.ZipFile(out_dir / zip_name, "w", zipfile.ZIP_DEFLATED) as zf:
            for member, text in parts:
                zf.writestr(member, text[:MAX_FILE_BYTES])
        _prune(out_dir)
    if log:
        log("[crashkit] evidence pack: %s (%d files)" % (zip_name, len(parts)))
    return zip_name


def _prune(out_dir, keep=KEEP_PACKS):
    packs = sorted(Path(out_dir).glob("*.zip"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    for old in packs[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
