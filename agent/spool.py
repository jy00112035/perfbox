"""Local JSONL spool so samples survive a LAN disconnect.

Every outgoing sample is appended before it is sent. The server acks each seq;
acked records are removed with an atomic rewrite. On reconnect the agent
replays whatever is left.
"""

import json
import os
import threading
import time
from pathlib import Path

FIELDS = [
    "fps", "jank", "frame_p95_ms", "frame_max_ms",
    "cpu_app", "cpu_total", "mem_pss_mb", "mem_avail_mb", "mem_total_mb", "temp_c",
    "java_heap_mb", "native_heap_mb", "graphics_mb", "code_mb", "stack_mb",
    "private_other_mb", "system_mb", "swap_pss_mb", "views", "activities",
    "mem_free_mb", "mem_cached_mb", "swap_used_mb",
    "sys_total_ram_mb", "sys_free_ram_mb", "sys_used_ram_mb", "sys_lost_ram_mb",
    "zram_used_mb", "psi_some_avg10", "psi_full_avg10",
]


class Spool:
    def __init__(self, path, max_items=0):
        self.path = Path(path)
        self.state_path = self.path.with_name(self.path.name + ".seq")
        # 0 (default) = never drop unacked samples; set max_spool to opt back in.
        self.max_items = int(max_items or 0)
        self.lock = threading.Lock()
        self.items = []
        self._last_warn = 0.0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                with self.path.open("r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            # One truncated line (power loss mid-append) must
                            # not throw away every other buffered sample.
                            continue
                        if isinstance(rec.get("seq"), int):
                            self.items.append(rec)
            except OSError:
                self.items = []
            self._rewrite()

    def _rewrite(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for rec in self.items:
                f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(str(tmp), str(self.path))

    def append(self, rec):
        with self.lock:
            self.items.append(rec)
            trimmed = bool(self.max_items and len(self.items) > self.max_items)
            if trimmed:
                self.items = self.items[-self.max_items:]
                self._rewrite()
            else:
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            self._save_seq(rec.get("seq", 0))
            if trimmed:
                self._warn("[spool] buffer full (%d); dropping oldest unacked "
                           "samples" % self.max_items, every=60)
            elif len(self.items) > 20000:
                self._warn("[spool] %d samples waiting for ack; local buffer "
                           "keeps growing (no auto-drop)" % len(self.items),
                           every=300)

    def _warn(self, text, every=60):
        now = time.monotonic()
        if now - self._last_warn > every:
            self._last_warn = now
            print(text)

    def ack(self, seq):
        # Remove exactly the record the server confirmed. A cumulative
        # "everything <= seq" removal let a live sample's ack wipe replay
        # records that had not been sent yet when the link dropped mid-replay,
        # silently losing those points.
        with self.lock:
            before = len(self.items)
            self.items = [r for r in self.items if r.get("seq", 0) != seq]
            if len(self.items) != before:
                self._rewrite()

    def pending(self):
        with self.lock:
            return list(self.items)

    def _save_seq(self, seq):
        # seq must survive an agent restart even when the spool is empty,
        # otherwise the server's (session, device, seq) dedup drops samples.
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        try:
            tmp.write_text(str(seq), encoding="ascii")
            os.replace(str(tmp), str(self.state_path))
        except OSError:
            pass

    def last_seq(self):
        with self.lock:
            buffered = max((r.get("seq", 0) for r in self.items), default=0)
            saved = 0
            if self.state_path.exists():
                try:
                    saved = int(self.state_path.read_text(encoding="ascii").strip())
                except (OSError, ValueError):
                    saved = 0
            return max(buffered, saved)
