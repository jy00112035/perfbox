"""SQLite persistence for sessions, samples and scene markers."""

import csv
import datetime
import io
import sqlite3
import threading
import time

FIELDS = [
    "fps", "jank", "frame_p95_ms", "frame_max_ms",
    "cpu_app", "cpu_total", "mem_pss_mb", "mem_avail_mb", "temp_c",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    device TEXT, pkg TEXT, agent TEXT,
    started_at REAL, updated_at REAL, ended_at REAL
);
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    device TEXT, agent TEXT, pkg TEXT,
    ts REAL NOT NULL,
    seq INTEGER NOT NULL,
    fps REAL, jank REAL, frame_p95_ms REAL, frame_max_ms REAL,
    cpu_app REAL, cpu_total REAL, mem_pss_mb REAL, mem_avail_mb REAL, temp_c REAL,
    UNIQUE(session_id, device, seq)
);
CREATE INDEX IF NOT EXISTS idx_samples_session ON samples(session_id, ts);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT, ts REAL, label TEXT, device TEXT
);
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    device TEXT, agent TEXT,
    ts REAL NOT NULL,
    level TEXT, tag TEXT, pid INTEGER,
    fingerprint TEXT NOT NULL,
    message TEXT, stack TEXT, evidence TEXT,
    count INTEGER NOT NULL DEFAULT 1,
    rec_seq INTEGER NOT NULL, item_idx INTEGER NOT NULL,
    UNIQUE(session_id, device, rec_seq, item_idx)
);
CREATE INDEX IF NOT EXISTS idx_errors_session ON errors(session_id, ts);
"""


def iso(ts):
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    except (TypeError, ValueError, OSError):
        return ""


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.keep_days = 0  # retention window; 0 = disabled (set by app.py)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.executescript(SCHEMA)
            # errors.evidence was added after first deploy; older DBs need it
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(errors)")}
            if "evidence" not in cols:
                self.db.execute("ALTER TABLE errors ADD COLUMN evidence TEXT")
            self.db.commit()

    def create_session(self, session_id, device="", pkg="", agent=""):
        now = time.time()
        with self.lock:
            self.db.execute(
                "INSERT OR IGNORE INTO sessions(id,device,pkg,agent,started_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (session_id, device, pkg, agent, now, now),
            )
            self.db.commit()
        return session_id

    def end_session(self, session_id):
        with self.lock:
            self.db.execute(
                "UPDATE sessions SET ended_at=?, updated_at=? WHERE id=?",
                (time.time(), time.time(), session_id),
            )
            self.db.commit()

    def set_pkg(self, session_id, pkg):
        with self.lock:
            self.db.execute("UPDATE sessions SET pkg=?, updated_at=? WHERE id=?",
                            (pkg, time.time(), session_id))
            self.db.commit()

    def bind_session(self, session_id, device, pkg, agent):
        """Attach an agent's identity to a (possibly restored) session."""
        with self.lock:
            self.db.execute(
                "UPDATE sessions SET device=?, pkg=CASE WHEN ?<>'' THEN ? ELSE pkg END, "
                "agent=?, updated_at=? WHERE id=?",
                (device, pkg, pkg, agent, time.time(), session_id),
            )
            self.db.commit()

    def active_sessions(self):
        """Latest still-open session per device, used to resume after a restart.

        Without this, a server restart creates a brand new session while the
        agent's spool still replays samples tagged with the old one, so the
        recovered data lands in a different session than the live curve.
        """
        with self.lock:
            rows = self.db.execute(
                "SELECT s.* FROM sessions s JOIN "
                "(SELECT device, MAX(started_at) AS mx FROM sessions "
                " WHERE device<>'' GROUP BY device) t "
                "ON s.device=t.device AND s.started_at=t.mx "
                "WHERE s.ended_at IS NULL"
            ).fetchall()
        return [dict(r) for r in rows]

    def session_info(self, session_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM sessions WHERE id=?",
                                  (session_id,)).fetchone()
        return dict(row) if row else {}

    def insert_sample(self, sample):
        m = sample.get("metrics") or {}
        values = [m.get(k) for k in FIELDS]
        with self.lock:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO samples"
                "(session_id,device,agent,pkg,ts,seq," + ",".join(FIELDS) + ") "
                "VALUES(?,?,?,?,?,?," + ",".join("?" for _ in FIELDS) + ")",
                [sample.get("session"), sample.get("device", ""), sample.get("agent", ""),
                 sample.get("pkg", ""), sample.get("ts", 0), sample.get("seq", 0)] + values,
            )
            self.db.commit()
            return cur.rowcount > 0

    def add_event(self, session_id, ts, label, device=""):
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO events(session_id,ts,label,device) VALUES(?,?,?,?)",
                (session_id, ts, label, device),
            )
            self.db.commit()
            return cur.lastrowid

    # ---- retention ---------------------------------------------------------
    def purge_older_than(self, days):
        """Drop time-series rows past the retention window.

        Sessions survive as metadata so the history list still shows the run;
        only the 3 s sample rows, errors and scene marks are removed. Returns
        the number of deleted rows (0 when disabled with days <= 0).
        """
        if not days or days <= 0:
            return 0
        cutoff = time.time() - float(days) * 86400
        deleted = 0
        with self.lock:
            for table in ("samples", "errors", "events"):
                cur = self.db.execute("DELETE FROM %s WHERE ts < ?" % table, (cutoff,))
                if cur.rowcount and cur.rowcount > 0:
                    deleted += cur.rowcount
            self.db.commit()
        return deleted

    def vacuum(self):
        """Reclaim the pages the deletes freed; SQLite never shrinks itself.
        Caller must not hold the lock's transaction state (VACUUM cannot run
        inside a transaction)."""
        with self.lock:
            self.db.execute("VACUUM")

    # ---- logcat error rows -------------------------------------------------
    def insert_errors(self, session_id, device, agent, rec_seq, items):
        """Idempotent insert: a spool replay after a reconnect carries the
        same rec_seq and is dropped by the UNIQUE constraint."""
        rows = []
        for idx, it in enumerate(items):
            rows.append((
                session_id, device, agent, float(it.get("ts") or 0),
                str(it.get("level") or "E")[:1], str(it.get("tag") or "")[:40],
                int(it.get("pid") or 0), str(it.get("fp") or "")[:80],
                str(it.get("msg") or "")[:400], str(it.get("stack") or "")[:4000],
                str(it.get("evidence") or "")[:120],
                max(1, int(it.get("count") or 1)), int(rec_seq), idx,
            ))
        added = []
        with self.lock:
            for row in rows:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO errors"
                    "(session_id,device,agent,ts,level,tag,pid,fingerprint,"
                    "message,stack,evidence,count,rec_seq,item_idx) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
                if cur.rowcount:
                    added.append(row)
            self.db.commit()
        return added

    def error_items(self, session_id, limit=2000):
        """Flattened rows for replay / viewer snapshots (stacks trimmed)."""
        with self.lock:
            rows = self.db.execute(
                "SELECT ts,level,tag,pid,fingerprint,message,stack,count,evidence "
                "FROM errors WHERE session_id=? ORDER BY ts DESC LIMIT ?",
                (session_id, limit)).fetchall()
        items = []
        for r in reversed(rows):
            stack = (r["stack"] or "").splitlines()
            items.append({"ts": r["ts"], "level": r["level"], "tag": r["tag"],
                          "pid": r["pid"], "fp": r["fingerprint"],
                          "msg": r["message"], "count": r["count"],
                          "stack": "\n".join(stack[:15]),
                          "evidence": r["evidence"] or ""})
        return items

    def error_summary(self, session_id, limit=100):
        with self.lock:
            rows = self.db.execute(
                "SELECT fingerprint, level, tag, message, MAX(stack) AS stack, "
                "MAX(NULLIF(evidence,'')) AS evidence, "
                "SUM(count) AS count, MIN(ts) AS first_ts, MAX(ts) AS last_ts, "
                "COUNT(*) AS batches "
                "FROM errors WHERE session_id=? "
                "GROUP BY fingerprint ORDER BY count DESC LIMIT ?",
                (session_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def error_total(self, session_id):
        with self.lock:
            row = self.db.execute(
                "SELECT COALESCE(SUM(count),0) AS n FROM errors WHERE session_id=?",
                (session_id,)).fetchone()
        return int(row["n"]) if row else 0

    def error_rate_series(self, session_id, bucket_sec=60, limit=720):
        """Errors-per-bucket series for the dashboard rate curve."""
        with self.lock:
            rows = self.db.execute(
                "SELECT CAST(ts/? AS INTEGER)*? AS b, SUM(count) AS n "
                "FROM errors WHERE session_id=? GROUP BY b ORDER BY b DESC LIMIT ?",
                (bucket_sec, bucket_sec, session_id, limit)).fetchall()
        return [{"ts": r["b"], "count": int(r["n"] or 0)} for r in reversed(rows)]

    def list_sessions(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT s.*, COUNT(p.id) AS n FROM sessions s "
                "LEFT JOIN samples p ON p.session_id=s.id "
                "GROUP BY s.id ORDER BY s.started_at DESC LIMIT 50"
            ).fetchall()
        return [dict(r) for r in rows]

    def history(self, session_id, limit=3600):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM samples WHERE session_id=? ORDER BY ts DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
            evs = self.db.execute(
                "SELECT ts,label,device FROM events WHERE session_id=? ORDER BY ts",
                (session_id,),
            ).fetchall()
        samples = [dict(r) for r in reversed(rows)]
        events = [dict(r) for r in evs]
        return samples, events

    def export_csv(self, session_id):
        samples, _ = self.history(session_id, limit=1000000)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["time", "ts_ms", "device", "pkg", "seq"] + FIELDS)
        for s in samples:
            writer.writerow([
                iso(s["ts"]), int(float(s["ts"]) * 1000), s["device"], s["pkg"], s["seq"]
            ] + ["" if s.get(k) is None else s.get(k) for k in FIELDS])
        return buf.getvalue()
