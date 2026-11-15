"""One-shot cleanup of case / assignment / run data (P1).

Keeps persons, stations, sessions, samples, errors, events, videos and logs.
Always backs the DB up first; only touches the tables listed below.

    python tools/reset_cases.py --db tmp/devdb/perfbox-dev.db            # dry run
    python tools/reset_cases.py --db tmp/devdb/perfbox-dev.db --apply    # do it

Refuses the production DB (server/perfbox.db) unless --force is given, because
the default target for this tool is a copy.
"""
import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLES = ("runs", "assignments", "cases")
PRODUCTION = (ROOT / "server" / "perfbox.db").resolve()


def table_exists(conn, name):
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                       (name,)).fetchone()
    return bool(row)


def counts(conn):
    out = {}
    for name in TABLES + ("sessions", "samples", "errors", "events", "persons", "stations"):
        if table_exists(conn, name):
            out[name] = conn.execute("SELECT COUNT(*) FROM %s" % name).fetchone()[0]
    return out


def main():
    parser = argparse.ArgumentParser(description="clear case/assignment/run data")
    parser.add_argument("--db", required=True, help="SQLite file to clean")
    parser.add_argument("--backup", default="", help="backup path (default alongside the db)")
    parser.add_argument("--apply", action="store_true", help="actually delete (default: dry run)")
    parser.add_argument("--force", action="store_true",
                        help="allow cleaning server/perfbox.db")
    args = parser.parse_args()

    db = Path(args.db).resolve()
    if not db.exists():
        sys.exit("db not found: %s" % db)
    if db == PRODUCTION and not args.force:
        sys.exit("refusing to clean the production DB without --force: %s" % db)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = Path(args.backup) if args.backup else db.with_name(
        "%s.before-reset-%s.db" % (db.stem, stamp))

    conn = sqlite3.connect(str(db))
    try:
        before = counts(conn)
        print("db     :", db)
        print("before :", before)
        if not args.apply:
            print("dry run: pass --apply to back up and delete")
            return
        backup.parent.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(str(backup))
        try:
            conn.backup(dst)
        finally:
            dst.close()
        print("backup :", backup)

        with conn:
            for name in TABLES:
                if table_exists(conn, name):
                    conn.execute("DELETE FROM %s" % name)
                    conn.execute("DELETE FROM sqlite_sequence WHERE name=?", (name,))
            if table_exists(conn, "sessions"):
                # Keep sessions/samples; only unlink the deleted runs.
                cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
                if "case_run_id" in cols:
                    conn.execute("UPDATE sessions SET case_run_id='' "
                                 "WHERE COALESCE(case_run_id,'')<>''")
        conn.execute("VACUUM")
        after = counts(conn)
        print("after  :", after)
        kept = {k: after.get(k) for k in ("sessions", "samples", "persons", "stations")}
        print("kept   :", kept)
        if any(after.get(t) for t in TABLES):
            sys.exit("cleanup incomplete: %s" % after)
        print("done   : cases/assignments/runs cleared, performance data untouched")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
