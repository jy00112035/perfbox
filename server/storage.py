"""SQLite persistence for sessions, samples and scene markers."""

import csv
import datetime
import io
import json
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

-- ---- test platform (stage 1) ----------------------------------------------
CREATE TABLE IF NOT EXISTS persons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    code TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_persons_name ON persons(name);

CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    device TEXT NOT NULL,
    agent_id TEXT,
    created_at REAL,
    app_seen REAL DEFAULT 0,
    app_person_id INTEGER DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_stations_device ON stations(device);

-- 工位心跳：在线状态的唯一依据。每台工位一行（最近一次心跳 + 计数），
-- 由执行 App 主动上报；旧版 App 的带身份请求以 source='request' 兼容记录。
CREATE TABLE IF NOT EXISTS station_heartbeats (
    station_id INTEGER PRIMARY KEY,
    last_beat REAL NOT NULL DEFAULT 0,
    first_beat REAL NOT NULL DEFAULT 0,
    beat_count INTEGER NOT NULL DEFAULT 0,
    source TEXT DEFAULT '',
    device TEXT DEFAULT '',
    person_id INTEGER DEFAULT 0,
    updated_at REAL DEFAULT 0
);

-- 录制机：独立于工位。station_id=0 表示未绑工位、可跨工位使用。
CREATE TABLE IF NOT EXISTS recorders (
    uid TEXT PRIMARY KEY,
    name TEXT DEFAULT '',
    model TEXT DEFAULT '',
    station_id INTEGER DEFAULT 0,
    station_name TEXT DEFAULT '',
    device TEXT DEFAULT '',
    version TEXT DEFAULT '',
    version_code INTEGER DEFAULT 0,
    legacy INTEGER DEFAULT 0,
    renamed INTEGER DEFAULT 0,
    last_seen REAL DEFAULT 0,
    created_at REAL,
    updated_at REAL
);

CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suite TEXT DEFAULT '',
    title TEXT NOT NULL,
    precondition TEXT DEFAULT '',
    steps TEXT NOT NULL,
    expected TEXT NOT NULL,
    priority INTEGER DEFAULT 2,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL, updated_at REAL,
    project_id INTEGER DEFAULT 0,
    version_id INTEGER DEFAULT 0,
    case_no TEXT DEFAULT '',
    owner_kind TEXT DEFAULT 'baseline',
    baseline_case_id INTEGER DEFAULT 0,
    case_type TEXT DEFAULT '',
    case_type_raw TEXT DEFAULT '',
    module_l1 TEXT DEFAULT '',
    module_l2 TEXT DEFAULT '',
    module_l3 TEXT DEFAULT '',
    test_item TEXT DEFAULT '',
    design_method TEXT DEFAULT '',
    coverage TEXT DEFAULT '',
    body_action TEXT DEFAULT '',
    test_data TEXT DEFAULT '',
    overlap_refs TEXT DEFAULT '',
    requirement_ref TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL,
    person_id INTEGER NOT NULL,
    assigned_at REAL, due_at REAL,
    state INTEGER NOT NULL DEFAULT 0,
    version_id INTEGER DEFAULT 0,
    station_id INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    case_id INTEGER NOT NULL,
    person_id INTEGER NOT NULL,
    assignment_id INTEGER,
    station_id INTEGER NOT NULL,
    device TEXT,
    session_id TEXT,
    pkg TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    note TEXT DEFAULT '',
    started_at REAL, ended_at REAL,
    video TEXT DEFAULT '',
    video_state TEXT DEFAULT 'none',
    uploaded_bytes INTEGER DEFAULT 0,
    video_started_at REAL DEFAULT 0,
    rec_state TEXT DEFAULT '',
    rec_reason TEXT DEFAULT '',
    rec_updated_at REAL DEFAULT 0,
    created_at REAL,
    version_id INTEGER DEFAULT 0,
    executor_version TEXT DEFAULT '',
    executor_code INTEGER DEFAULT 0,
    recorder_version TEXT DEFAULT '',
    recorder_code INTEGER DEFAULT 0,
    rerun_of TEXT DEFAULT '',
    log_state TEXT DEFAULT 'none',
    log_segments INTEGER DEFAULT 0,
    log_bytes INTEGER DEFAULT 0,
    log_error TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_runs_case ON runs(case_id, started_at);
CREATE INDEX IF NOT EXISTS idx_runs_assignment ON runs(assignment_id);
CREATE INDEX IF NOT EXISTS idx_runs_station ON runs(station_id, status);

-- run log capture (stage 5, optional): one row per 15-min segment. The pkg of
-- each segment is kept because the agent follows the live app and may switch
-- packages mid-run; runs.pkg only records the starting package.
CREATE TABLE IF NOT EXISTS run_log_segments (
    run_id TEXT NOT NULL,
    seg INTEGER NOT NULL,
    pkg TEXT NOT NULL DEFAULT '',
    bytes INTEGER DEFAULT 0,
    lines INTEGER DEFAULT 0,
    started_at TEXT DEFAULT '',
    ended_at TEXT DEFAULT '',
    uploaded_at TEXT DEFAULT '',
    PRIMARY KEY (run_id, seg)
);

-- ---- projects / versions (P1) ---------------------------------------------
-- A project owns exactly one baseline version; other versions only record what
-- they pulled from the baseline plus their own add/modify/drop differences.
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    code TEXT DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    note TEXT DEFAULT '',
    created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_name ON projects(name COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS project_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'release',
    source_version_id INTEGER DEFAULT 0,
    baseline_cutoff INTEGER DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'active',
    pkg TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at REAL, archived_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_versions_name
    ON project_versions(project_id, name COLLATE NOCASE);
CREATE UNIQUE INDEX IF NOT EXISTS idx_versions_baseline
    ON project_versions(project_id) WHERE kind='baseline';
CREATE INDEX IF NOT EXISTS idx_versions_project
    ON project_versions(project_id, state);

CREATE TABLE IF NOT EXISTS version_pull_items (
    version_id INTEGER NOT NULL,
    baseline_case_id INTEGER NOT NULL,
    pulled_at REAL,
    PRIMARY KEY (version_id, baseline_case_id)
);
CREATE INDEX IF NOT EXISTS idx_vpi_version ON version_pull_items(version_id);

CREATE TABLE IF NOT EXISTS version_case_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL,
    op TEXT NOT NULL,
    baseline_case_id INTEGER DEFAULT 0,
    case_id INTEGER DEFAULT 0,
    changed_fields TEXT DEFAULT '',
    created_at REAL, updated_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_vcc_case
    ON version_case_changes(version_id, baseline_case_id)
    WHERE baseline_case_id <> 0;
CREATE INDEX IF NOT EXISTS idx_vcc_version ON version_case_changes(version_id, op);
CREATE INDEX IF NOT EXISTS idx_vcc_case_id ON version_case_changes(case_id);
"""

# Indexes on columns that older DBs only get through _ensure_column, so they
# must run after the migration block instead of inside SCHEMA.
POST_MIGRATION_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_cases_version ON cases(version_id, enabled);
CREATE INDEX IF NOT EXISTS idx_cases_project ON cases(project_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_cases_no
    ON cases(version_id, case_no) WHERE case_no <> '';
CREATE INDEX IF NOT EXISTS idx_assignments_version ON assignments(version_id, state);
CREATE INDEX IF NOT EXISTS idx_runs_version ON runs(version_id, started_at);
CREATE INDEX IF NOT EXISTS idx_cases_module
    ON cases(version_id, module_l1, module_l2, module_l3);
"""

BASELINE_KIND = "baseline"
DEFAULT_PROJECT = "体感游戏 A"
DEFAULT_BASELINE = "基线"
FIRST_VERSION = "v1.0"
NEW_CASE_COLUMNS = (
    ("project_id", "INTEGER DEFAULT 0"),
    ("version_id", "INTEGER DEFAULT 0"),
    ("case_no", "TEXT DEFAULT ''"),
    ("owner_kind", "TEXT DEFAULT 'baseline'"),
    ("baseline_case_id", "INTEGER DEFAULT 0"),
    ("case_type", "TEXT DEFAULT ''"),
    ("case_type_raw", "TEXT DEFAULT ''"),
    ("module_l1", "TEXT DEFAULT ''"),
    ("module_l2", "TEXT DEFAULT ''"),
    ("module_l3", "TEXT DEFAULT ''"),
    ("test_item", "TEXT DEFAULT ''"),
    ("design_method", "TEXT DEFAULT ''"),
    ("coverage", "TEXT DEFAULT ''"),
    ("body_action", "TEXT DEFAULT ''"),
    ("test_data", "TEXT DEFAULT ''"),
    ("overlap_refs", "TEXT DEFAULT ''"),
    ("requirement_ref", "TEXT DEFAULT ''"),
)

CASE_TYPES = ("func", "perf", "other")
TYPE_LABELS = {"all": "全部", "func": "功能用例", "perf": "性能用例", "other": "其他"}
CONTENT_FIELDS = ("suite", "title", "precondition", "steps", "expected", "priority",
                  "enabled", "case_no", "case_type", "case_type_raw",
                  "module_l1", "module_l2", "module_l3", "test_item",
                  "design_method", "coverage", "body_action", "test_data",
                  "overlap_refs", "requirement_ref")
UNCLASSIFIED = "未分类"


def normalize_case_type(raw, explicit=""):
    """Excel「测试项」-> func/perf/other (design §5.2.2).

    Unknown values fall back to other; the original text belongs in
    case_type_raw so nothing is lost.
    """
    explicit = str(explicit or "").strip().lower()
    if explicit in CASE_TYPES:
        return explicit
    text = str(raw or "").strip().lower()
    if "性能" in text or "perf" in text:
        return "perf"
    if "功能" in text or "func" in text:
        return "func"
    return "other"


def _module_key(value):
    return (value or "").strip() or UNCLASSIFIED


def iso(ts):
    try:
        return datetime.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    except (TypeError, ValueError, OSError):
        return ""


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.path = str(path)
        self.keep_days = 0  # retention window; 0 = disabled (set by app.py)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.executescript(SCHEMA)
            # errors.evidence was added after first deploy; older DBs need it.
            # Same PRAGMA-probe migration for the test-platform columns.
            self._ensure_column("errors", "evidence", "TEXT")
            self._ensure_column("sessions", "case_run_id", "TEXT DEFAULT ''")
            self._ensure_column("runs", "pkg", "TEXT DEFAULT ''")
            self._ensure_column("runs", "video_started_at", "REAL DEFAULT 0")
            self._ensure_column("runs", "rec_state", "TEXT DEFAULT ''")
            self._ensure_column("runs", "rec_reason", "TEXT DEFAULT ''")
            self._ensure_column("runs", "rec_updated_at", "REAL DEFAULT 0")
            for column, decl in NEW_CASE_COLUMNS:
                self._ensure_column("cases", column, decl)
            self._ensure_column("assignments", "version_id", "INTEGER DEFAULT 0")
            self._ensure_column("assignments", "station_id", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "version_id", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "executor_version", "TEXT DEFAULT ''")
            self._ensure_column("runs", "executor_code", "INTEGER DEFAULT 0")
            self._ensure_column("stations", "app_seen", "REAL DEFAULT 0")
            self._ensure_column("stations", "app_person_id", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "recorder_version", "TEXT DEFAULT ''")
            self._ensure_column("runs", "recorder_code", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "recorder_uid", "TEXT DEFAULT ''")
            self._ensure_column("runs", "recorder_name", "TEXT DEFAULT ''")
            self._ensure_column("runs", "rerun_of", "TEXT DEFAULT ''")
            self._ensure_column("runs", "log_state", "TEXT DEFAULT 'none'")
            self._ensure_column("runs", "log_segments", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "log_bytes", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "log_error", "TEXT DEFAULT ''")
            self.db.executescript(POST_MIGRATION_INDEXES)
            self._seed_station_heartbeats()
            self.db.commit()
        self.ensure_seed_project()
        # A run left "running" across a server restart would lock its station
        # forever; the design reuses the 12 h session-restore window for this.
        self.expire_stale_runs(12)

    def _ensure_column(self, table, column, decl):
        """Auto-migrate an older DB. Caller must hold self.lock."""
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(%s)" % table)}
        if column not in cols:
            self.db.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))

    def _seed_station_heartbeats(self):
        """Backfill old `stations.app_seen` into the heartbeat table once.

        Older DBs had no heartbeat record, only the last request time. Turning
        it into a `source='legacy'` beat keeps the 'how long ago' display
        working after the upgrade; existing rows are never overwritten.
        Caller must hold self.lock.
        """
        self.db.execute(
            "INSERT OR IGNORE INTO station_heartbeats"
            "(station_id,last_beat,first_beat,beat_count,source,device,"
            "person_id,updated_at) "
            "SELECT id,app_seen,app_seen,0,'legacy',device,"
            "COALESCE(app_person_id,0),app_seen FROM stations WHERE app_seen>0")

    # ---- test platform: projects / versions (P1) ---------------------------
    def ensure_seed_project(self):
        """Create the first project, its baseline and the empty v1.0 once.

        Idempotent and safe on every startup. Only an empty projects table is
        seeded; a project that was renamed or archived is left alone.
        """
        now = time.time()
        with self.lock:
            row = self.db.execute("SELECT id FROM projects ORDER BY id LIMIT 1").fetchone()
            if row:
                pid = int(row["id"])
                base_id = self.baseline_version_id(pid)
            else:
                cur = self.db.execute(
                    "INSERT INTO projects(name,code,active,note,created_at) VALUES(?,?,1,'',?)",
                    (DEFAULT_PROJECT, "", now))
                pid = int(cur.lastrowid)
                cur = self.db.execute(
                    "INSERT INTO project_versions(project_id,name,kind,source_version_id,"
                    "baseline_cutoff,state,pkg,note,created_at) "
                    "VALUES(?,?,?,0,0,'active','','',?)",
                    (pid, DEFAULT_BASELINE, BASELINE_KIND, now))
                base_id = int(cur.lastrowid)
                # P1 has no version-management UI, so the first executable
                # version is seeded empty; P2 creates later versions from the
                # baseline.
                self.db.execute(
                    "INSERT INTO project_versions(project_id,name,kind,source_version_id,"
                    "baseline_cutoff,state,pkg,note,created_at) "
                    "VALUES(?,?,?,?,0,'active','','',?)",
                    (pid, FIRST_VERSION, "release", base_id, now))
            # Design §5: existing pre-version rows are backfilled to the first
            # project/baseline; only rows that still have no version are touched.
            self.db.execute(
                "UPDATE cases SET project_id=?, version_id=?, owner_kind=? "
                "WHERE COALESCE(version_id,0)=0", (pid, base_id, BASELINE_KIND))
            for table in ("assignments", "runs"):
                self.db.execute(
                    "UPDATE %s SET version_id=(SELECT COALESCE(version_id,0) FROM cases "
                    "WHERE cases.id=%s.case_id) WHERE COALESCE(version_id,0)=0" % (table, table))
            # Design §5.2.1: the tree falls back to the legacy suite as level 1
            # until the Excel import (P3) starts writing module_l1 itself.
            self.db.execute(
                "UPDATE cases SET module_l1=suite WHERE COALESCE(module_l1,'')='' "
                "AND COALESCE(suite,'')<>''")
            self.db.commit()
            return pid, base_id

    def get_project(self, pid):
        with self.lock:
            row = self.db.execute("SELECT * FROM projects WHERE id=?", (int(pid),)).fetchone()
        return dict(row) if row else {}

    def update_project(self, pid, fields):
        return self._update("projects", pid, fields, {"name", "code", "active", "note"})

    def list_projects(self, active_only=True):
        sql = "SELECT * FROM projects"
        if active_only:
            sql += " WHERE active=1"
        sql += " ORDER BY id"
        with self.lock:
            rows = self.db.execute(sql).fetchall()
        return [dict(r) for r in rows]

    def projects_overview(self, active_only=False):
        """Project list for the management page: counts + last activity.

        The stop button is a soft disable; inactive projects stay in this list
        (active_only=False is the default) so history can still be reached.
        """
        out = []
        for project in self.list_projects(active_only=active_only):
            pid = int(project["id"])
            base_id = self.baseline_version_id(pid)
            with self.lock:
                case_count = self.db.execute(
                    "SELECT COUNT(*) FROM cases WHERE project_id=? "
                    "AND COALESCE(version_id,0) IN (0,?)", (pid, base_id)).fetchone()[0]
                version_count = self.db.execute(
                    "SELECT COUNT(*) FROM project_versions WHERE project_id=?",
                    (pid,)).fetchone()[0]
                last_run = self.db.execute(
                    "SELECT MAX(r.started_at) FROM runs r "
                    "JOIN cases c ON c.id=r.case_id WHERE c.project_id=?",
                    (pid,)).fetchone()[0]
                last_ver = self.db.execute(
                    "SELECT MAX(created_at) FROM project_versions WHERE project_id=?",
                    (pid,)).fetchone()[0]
            project["case_count"] = int(case_count)
            project["version_count"] = int(version_count)
            project["last_activity"] = max(float(last_run or 0), float(last_ver or 0),
                                           float(project.get("created_at") or 0))
            out.append(project)
        return out

    def create_project(self, name):
        """One name in, a usable project out: baseline + v1.0 are seeded.

        Without a release version the assignment page would have nothing to
        pick, so the wizard never leaves a half-built project behind.
        """
        now = time.time()
        with self.lock:
            try:
                cur = self.db.execute(
                    "INSERT INTO projects(name,code,active,note,created_at) "
                    "VALUES(?,?,1,'',?)", (name, "", now))
                pid = int(cur.lastrowid)
                cur = self.db.execute(
                    "INSERT INTO project_versions(project_id,name,kind,source_version_id,"
                    "baseline_cutoff,state,pkg,note,created_at) "
                    "VALUES(?,?,?,0,0,'active','','',?)",
                    (pid, DEFAULT_BASELINE, BASELINE_KIND, now))
                base_id = int(cur.lastrowid)
                cur = self.db.execute(
                    "INSERT INTO project_versions(project_id,name,kind,source_version_id,"
                    "baseline_cutoff,state,pkg,note,created_at) "
                    "VALUES(?,?,?,?,0,'active','','',?)",
                    (pid, FIRST_VERSION, "release", base_id, now))
                ver_id = int(cur.lastrowid)
                self.db.commit()
            except sqlite3.IntegrityError:
                self.db.rollback()
                raise
        return {"project": self.get_project(pid),
                "baseline": self.get_version(base_id),
                "version": self.get_version(ver_id)}

    def get_version(self, vid):
        with self.lock:
            row = self.db.execute("SELECT * FROM project_versions WHERE id=?",
                                  (int(vid),)).fetchone()
        return dict(row) if row else {}

    def baseline_version(self, project_id=0):
        sql = "SELECT * FROM project_versions WHERE kind=?"
        args = [BASELINE_KIND]
        if project_id:
            sql += " AND project_id=?"
            args.append(int(project_id))
        sql += " ORDER BY id LIMIT 1"
        with self.lock:
            row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else {}

    def baseline_version_id(self, project_id=0):
        return int(self.baseline_version(project_id).get("id") or 0)

    def list_versions(self, project_id=0, state=""):
        where, args = [], []
        if project_id:
            where.append("v.project_id=?")
            args.append(int(project_id))
        if state:
            where.append("v.state=?")
            args.append(state)
        sql = ("SELECT v.*, p.name AS project_name, "
               "(SELECT COUNT(*) FROM version_pull_items i WHERE i.version_id=v.id) "
               "AS pulled_count FROM project_versions v "
               "LEFT JOIN projects p ON p.id=v.project_id")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY v.project_id, CASE WHEN v.kind='baseline' THEN 0 ELSE 1 END, v.id"
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def version_overview(self, project_id=0, state=""):
        """Versions with the counters the management page shows."""
        out = []
        for version in self.list_versions(project_id, state=state):
            item = dict(version)
            try:
                if version["kind"] == BASELINE_KIND:
                    with self.lock:
                        count = self.db.execute(
                            "SELECT COUNT(*) FROM cases WHERE COALESCE(version_id,0) "
                            "IN (0,?)", (int(version["id"]),)).fetchone()[0]
                    item.update(case_count=int(count), diff_total=0, unpulled=0)
                else:
                    diff = self.version_diff(version["id"])
                    item.update(case_count=diff["case_count"],
                                diff_total=diff["diff_total"],
                                unpulled=diff["unpulled"])
            except ValueError:
                item.update(case_count=0, diff_total=0, unpulled=0)
            out.append(item)
        return out

    def update_version(self, vid, fields):
        """Rename / archive a version. Baselines cannot be archived."""
        version = self.get_version(vid)
        if not version:
            return False
        sets, args = [], []
        if "name" in fields:
            name = str(fields["name"] or "").strip()
            if not name:
                raise ValueError("name_required")
            sets.append("name=?")
            args.append(name[:60])
        if "note" in fields:
            sets.append("note=?")
            args.append(str(fields["note"] or "")[:200])
        if "state" in fields:
            state = str(fields["state"] or "").strip()
            if state not in ("active", "archived"):
                raise ValueError("state_invalid")
            if version["kind"] == BASELINE_KIND and state != "active":
                raise ValueError("baseline_not_archivable")
            sets.append("state=?")
            args.append(state)
            sets.append("archived_at=?")
            args.append(time.time() if state == "archived" else 0)
        if not sets:
            return True
        args.append(int(vid))
        with self.lock:
            try:
                self.db.execute("UPDATE project_versions SET %s WHERE id=?" %
                                ", ".join(sets), args)
                self.db.commit()
            except sqlite3.IntegrityError:
                self.db.rollback()
                raise
        return True

    def _version_case_source(self, version_id, include_dropped=False):
        """SQL source of one version's effective case set (design §2.4).

        The baseline returns its own rows (plus legacy version_id=0 rows, which
        predate the migration). A release version is pull_items − drops +
        add/modify changes; baseline_cutoff never participates in the query.

        A modified baseline row is replaced (not duplicated) by its version copy:
        the second branch therefore excludes both modify and drop overrides.
        Reading the closed set (dropped rows for the "显示本版剔除" toggle) adds
        the dropped baseline rows back as a third branch.
        """
        ver = self.get_version(version_id)
        if not ver:
            raise ValueError("version not found: %s" % version_id)
        if ver["kind"] == BASELINE_KIND:
            return ("SELECT * FROM cases WHERE COALESCE(version_id,0) IN (0,?)",
                    [int(version_id)])
        sql = (
            "SELECT * FROM cases WHERE id IN (SELECT case_id FROM version_case_changes "
            " WHERE version_id=? AND op IN ('add','modify')) "
            "UNION "
            "SELECT * FROM cases WHERE id IN (SELECT baseline_case_id FROM version_pull_items "
            " WHERE version_id=?) AND id NOT IN (SELECT baseline_case_id "
            " FROM version_case_changes WHERE version_id=? AND op IN ('modify','drop'))")
        args = [int(version_id), int(version_id), int(version_id)]
        if include_dropped:
            sql += (" UNION SELECT * FROM cases WHERE id IN (SELECT baseline_case_id "
                    "FROM version_case_changes WHERE version_id=? AND op='drop')")
            args.append(int(version_id))
        return sql, args

    def _case_filter(self, suite="", q="", enabled=None, project_id=0, case_no="",
                     case_type="", nodes=None, unassigned_version=0,
                     assigned_version=0):
        where, args = [], []
        if suite:
            where.append("suite=?")
            args.append(suite)
        if q:
            where.append("(title LIKE ? OR precondition LIKE ? OR expected LIKE ?)")
            args += ["%%%s%%" % q] * 3
        if enabled is not None:
            where.append("enabled=?")
            args.append(1 if enabled else 0)
        if project_id:
            where.append("project_id=?")
            args.append(int(project_id))
        if case_no:
            where.append("case_no=?")
            args.append(case_no)
        if case_type:
            where.append("COALESCE(NULLIF(case_type,''),'other')=?")
            args.append(case_type)
        if unassigned_version:
            # 未分配 = 本版本既没有有效分配（state=0 待执行 / state=1 已完成），
            # 也没有执行记录（run）。只有已取消 state=2 记录且从未跑过的用例，
            # 会回到未分配；被物理删除分配行但确实跑过的用例仍留在已分配。
            where.append("id NOT IN (SELECT case_id FROM assignments "
                         "WHERE version_id=? AND state IN (0,1)) AND id NOT IN "
                         "(SELECT case_id FROM runs WHERE COALESCE(version_id,0)=?)")
            args += [int(unassigned_version)] * 2
        if assigned_version:
            # 已分配 = 有有效分配（state=0/1）或有执行记录，二者满足其一。
            # 取消分配（state=2）不再占用已分配，除非别人仍有待办/已完成或已执行。
            where.append("(id IN (SELECT case_id FROM assignments WHERE version_id=? "
                         "AND state IN (0,1)) OR id IN (SELECT case_id FROM runs "
                         "WHERE COALESCE(version_id,0)=?))")
            args += [int(assigned_version)] * 2
        paths = [p for p in (nodes or []) if isinstance(p, (list, tuple))]
        if paths:
            parts = []
            for path in paths:
                l1, l2, l3 = [(str(path[i] or "").strip()[:64] if len(path) > i else "")
                              for i in range(3)]
                # The tree labels empty levels as 未分类; map it back to the
                # empty column value so the wildcard still matches legacy rows.
                l1 = "" if l1 == UNCLASSIFIED else l1
                l2 = "" if l2 == UNCLASSIFIED else l2
                l3 = "" if l3 == UNCLASSIFIED else l3
                # An empty level is a wildcard: picking a parent selects all its
                # children (§5.2.1).
                parts.append("(COALESCE(module_l1,'')=? AND (?='' OR COALESCE(module_l2,'')=?) "
                             "AND (?='' OR COALESCE(module_l3,'')=?))")
                args += [l1, l2, l2, l3, l3]
            where.append("(" + " OR ".join(parts) + ")")
        return where, args

    def version_case_rows(self, version_id, suite="", q="", enabled=None,
                          limit=200, offset=0, project_id=0, case_no="",
                          case_type="", nodes=None, include_dropped=False,
                          unassigned=False, assigned=False):
        """The only allowed reader of a version's case set."""
        source, src_args = self._version_case_source(version_id, include_dropped)
        where, args = self._case_filter(
            suite, q, enabled, project_id, case_no, case_type, nodes,
            unassigned_version=version_id if unassigned else 0,
            assigned_version=version_id if assigned else 0)
        sql = "SELECT * FROM (%s) AS vc" % source
        count_sql = "SELECT COUNT(*) FROM (%s) AS vc" % source
        if where:
            clause = " WHERE " + " AND ".join(where)
            sql += clause
            count_sql += clause
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY id DESC LIMIT ? OFFSET ?",
                                   src_args + args + [int(limit), int(offset)]).fetchall()
            total = self.db.execute(count_sql, src_args + args).fetchone()[0]
            out = [dict(r) for r in rows]
            self._annotate_changes(version_id, out)
        return out, int(total)

    def _annotate_changes(self, version_id, rows):
        """Mark each row with add/modify/drop so the UI can show badges."""
        ver = self.get_version(version_id)
        if not ver or ver["kind"] == BASELINE_KIND:
            for row in rows:
                row["change_kind"] = ""
            return
        with self.lock:
            changes = self.db.execute(
                "SELECT op,case_id,baseline_case_id FROM version_case_changes "
                "WHERE version_id=?", (int(version_id),)).fetchall()
        added = {int(r["case_id"]) for r in changes if r["op"] == "add"}
        modified = {int(r["case_id"]) for r in changes if r["op"] == "modify"}
        dropped = {int(r["baseline_case_id"]) for r in changes if r["op"] == "drop"}
        for row in rows:
            cid = int(row["id"])
            row["change_kind"] = ("drop" if cid in dropped else
                                  "add" if cid in added else
                                  "modify" if cid in modified else "")

    def case_ids_filtered(self, version_id, suite="", q="", enabled=None,
                          project_id=0, case_type="", nodes=None, unassigned=False,
                          assigned=False):
        """Every id matching the current filter, for "select all results"."""
        source, src_args = self._version_case_source(version_id)
        where, args = self._case_filter(suite, q, enabled, project_id, "",
                                        case_type, nodes,
                                        unassigned_version=version_id if unassigned else 0,
                                        assigned_version=version_id if assigned else 0)
        sql = "SELECT id FROM (%s) AS vc" % source
        if where:
            sql += " WHERE " + " AND ".join(where)
        with self.lock:
            rows = self.db.execute(sql, src_args + args).fetchall()
        return [int(r["id"]) for r in rows]

    def case_tree(self, version_id, case_type="", q="", enabled=None,
                  unassigned=False, assigned=False):
        """Three-level module tree with counts (design §5.2.1).

        Only modules that actually hold rows are emitted; missing levels fall
        back to 未分类 so no case can be filtered away.
        """
        rows, _ = self.version_case_rows(
            version_id, q=q, enabled=enabled, case_type=case_type,
            limit=1000000, offset=0, unassigned=unassigned, assigned=assigned)
        nodes = {}
        for row in rows:
            key = (_module_key(row.get("module_l1")),
                   _module_key(row.get("module_l2")),
                   _module_key(row.get("module_l3")))
            nodes[key] = nodes.get(key, 0) + 1
        tree = {}
        for (l1, l2, l3), count in nodes.items():
            one = tree.setdefault(l1, {"key": l1, "label": l1, "count": 0, "children": {}})
            one["count"] += count
            two = one["children"].setdefault(
                l2, {"key": l2, "label": l2, "count": 0, "children": {}})
            two["count"] += count
            three = two["children"].setdefault(
                l3, {"key": l3, "label": l3, "count": 0, "_path": [l1, l2, l3]})
            three["count"] += count

        def finish(nodes_map, prefix):
            out = []
            for node in nodes_map.values():
                path = node.pop("_path", None) or list(prefix) + [node["key"]]
                children = finish(node.get("children") or {}, path)
                out.append({"key": node["key"], "label": node["label"],
                            "count": node["count"], "path": path,
                            "children": children})
            out.sort(key=lambda n: (-n["count"], n["label"]))
            return out

        return {"tree": finish(tree, []), "total": len(rows)}

    def case_type_counts(self, version_id, nodes=None, q="", enabled=None, suite="",
                         unassigned=False, assigned=False):
        """Counts for 全部/功能/性能/其他 under the module selection (§5.2.2)."""
        rows, _ = self.version_case_rows(
            version_id, suite=suite, q=q, enabled=enabled, nodes=nodes,
            limit=1000000, offset=0, unassigned=unassigned, assigned=assigned)
        counts = {"all": len(rows)}
        for row in rows:
            key = normalize_case_type(row.get("case_type"), row.get("case_type"))
            counts[key] = counts.get(key, 0) + 1
        return {
            "total": len(rows),
            "types": [{"key": key, "label": TYPE_LABELS[key], "count": counts.get(key, 0)}
                      for key in ("all", "func", "perf", "other")],
        }

    # ---- test platform: version management (P2) ----------------------------
    def create_version(self, project_id, name, source_version_id=0, case_ids=None,
                       note=""):
        """Create a release version, optionally pulling the selected baseline rows."""
        name = str(name or "").strip()
        if not name:
            raise ValueError("version_name_required")
        pid = int(project_id or 0)
        if not pid:
            pid = int(self.list_projects()[0]["id"]) if self.list_projects() else 0
        base_id = self.baseline_version_id(pid)
        if not base_id:
            raise ValueError("baseline_not_found")
        cutoff = self._baseline_max_id(base_id)
        now = time.time()
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO project_versions(project_id,name,kind,source_version_id,"
                "baseline_cutoff,state,pkg,note,created_at) "
                "VALUES(?,?,'release',?,?,'active','',?,?)",
                (pid, name, int(source_version_id or base_id), cutoff, note, now))
            vid = int(cur.lastrowid)
            self.db.commit()
        if case_ids:
            self.pull_cases(vid, case_ids)
        return vid

    def _baseline_max_id(self, baseline_id):
        with self.lock:
            row = self.db.execute(
                "SELECT COALESCE(MAX(id),0) FROM cases WHERE COALESCE(version_id,0) IN (0,?)",
                (int(baseline_id),)).fetchone()
        return int(row[0]) if row else 0

    def _pull_target(self, version_id):
        ver = self.get_version(version_id)
        if not ver:
            raise ValueError("version_not_found")
        if ver["kind"] == BASELINE_KIND:
            raise ValueError("baseline_cannot_pull")
        if ver["state"] == "archived":
            raise ValueError("version_archived")
        return ver

    def pull_cases(self, version_id, case_ids):
        """Record this selection in version_pull_items (design §4.3 D3=B).

        Re-pulling a previously dropped case clears its drop, which is the
        "重新纳入" action; existing modifies/adds are left untouched.
        """
        ver = self._pull_target(version_id)
        base_id = self.baseline_version_id(ver["project_id"])
        wanted = []
        with self.lock:
            for cid in case_ids or []:
                try:
                    cid = int(cid)
                except (TypeError, ValueError):
                    continue
                row = self.db.execute(
                    "SELECT id FROM cases WHERE id=? AND COALESCE(version_id,0) IN (0,?)",
                    (cid, int(base_id))).fetchone()
                if row:
                    wanted.append(cid)
            added = 0
            now = time.time()
            for cid in wanted:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO version_pull_items"
                    "(version_id,baseline_case_id,pulled_at) VALUES(?,?,?)",
                    (int(version_id), cid, now))
                added += 1 if cur.rowcount else 0
                self.db.execute(
                    "DELETE FROM version_case_changes WHERE version_id=? AND "
                    "baseline_case_id=? AND op='drop'", (int(version_id), cid))
            if not self.get_version(version_id).get("baseline_cutoff"):
                self.db.execute(
                    "UPDATE project_versions SET baseline_cutoff=? WHERE id=?",
                    (self._baseline_max_id(base_id), int(version_id)))
            self.db.commit()
            total = self.db.execute(
                "SELECT COUNT(*) FROM version_pull_items WHERE version_id=?",
                (int(version_id),)).fetchone()[0]
        return {"pulled": added, "total": int(total), "requested": len(wanted)}

    def unpulled_cases(self, version_id):
        """Baseline rows this version has not pulled, grouped by cutoff."""
        ver = self.get_version(version_id)
        if not ver:
            raise ValueError("version_not_found")
        base_id = self.baseline_version_id(ver["project_id"])
        cutoff = int(ver.get("baseline_cutoff") or 0)
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM cases WHERE COALESCE(version_id,0) IN (0,?) "
                "AND (id NOT IN (SELECT baseline_case_id FROM version_pull_items "
                " WHERE version_id=?) "
                " OR id IN (SELECT baseline_case_id FROM version_case_changes "
                " WHERE version_id=? AND op='drop' AND baseline_case_id<>0)) "
                "ORDER BY id",
                (int(base_id), int(version_id), int(version_id))).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["group"] = "new" if cutoff and int(row["id"]) > cutoff else "unpulled"
            items.append(self._case_out_fields(item))
        return {
            "items": items,
            "unpulled": len([i for i in items if i["group"] == "unpulled"]),
            "new": len([i for i in items if i["group"] == "new"]),
            "baseline_cutoff": cutoff,
        }

    def _case_out_fields(self, row):
        return {"id": int(row["id"]), "case_no": row.get("case_no") or "",
                "title": row.get("title") or "", "suite": row.get("suite") or "",
                "case_type": normalize_case_type(row.get("case_type"),
                                                 row.get("case_type")),
                "module_l1": _module_key(row.get("module_l1")),
                "module_l2": _module_key(row.get("module_l2")),
                "module_l3": _module_key(row.get("module_l3")),
                "priority": int(row.get("priority") or 2),
                "group": row.get("group", "")}

    def version_diff(self, version_id):
        """Counts and three-column diff (design §4.3)."""
        ver = self.get_version(version_id)
        if not ver:
            raise ValueError("version_not_found")
        base_id = self.baseline_version_id(ver["project_id"])
        with self.lock:
            pulled = self.db.execute(
                "SELECT COUNT(*) FROM version_pull_items WHERE version_id=?",
                (int(version_id),)).fetchone()[0]
            baseline_total = self.db.execute(
                "SELECT COUNT(*) FROM cases WHERE COALESCE(version_id,0) IN (0,?)",
                (int(base_id),)).fetchone()[0]
            changes = self.db.execute(
                "SELECT * FROM version_case_changes WHERE version_id=? "
                "ORDER BY id", (int(version_id),)).fetchall()
            added, modified, dropped = [], [], []
            for ch in changes:
                if ch["op"] == "add":
                    row = self.db.execute("SELECT * FROM cases WHERE id=? AND enabled=1",
                                          (ch["case_id"],)).fetchone()
                    if row:
                        added.append(self._case_out_fields(dict(row)))
                elif ch["op"] == "modify":
                    row = self.db.execute("SELECT * FROM cases WHERE id=?",
                                          (ch["case_id"],)).fetchone()
                    if row:
                        item = self._case_out_fields(dict(row))
                        item["changed_fields"] = ch["changed_fields"] or ""
                        modified.append(item)
                elif ch["op"] == "drop":
                    row = self.db.execute("SELECT * FROM cases WHERE id=?",
                                          (ch["baseline_case_id"],)).fetchone()
                    if row:
                        dropped.append(self._case_out_fields(dict(row)))
        added_n, modified_n, dropped_n = len(added), len(modified), len(dropped)
        case_count = int(pulled) - dropped_n + added_n
        return {
            "version_id": int(version_id), "version_name": ver["name"],
            "kind": ver["kind"],
            "pulled": int(pulled), "added": added_n, "modified": modified_n,
            "dropped": dropped_n,
            "case_count": case_count,
            "diff_total": added_n + modified_n + dropped_n,
            "unpulled": int(baseline_total) - int(pulled),
            "baseline_total": int(baseline_total),
            "items": {"added": added, "modified": modified, "dropped": dropped},
        }

    def affected_versions(self, case_id):
        """Release versions that still inherit this baseline row (D4=A).

        A version that pulled and neither dropped nor overrode the row shares
        the baseline content, so saving the baseline changes what it sees.
        """
        row = self.get_case(case_id)
        if not row:
            return []
        base_id = self.baseline_version_id(int(row.get("project_id") or 0))
        if int(row.get("version_id") or 0) != base_id:
            return []
        with self.lock:
            rows = self.db.execute(
                "SELECT v.id,v.name FROM project_versions v WHERE v.kind<>? "
                "AND v.state<>'archived' AND v.project_id=? "
                "AND EXISTS(SELECT 1 FROM version_pull_items i WHERE i.version_id=v.id "
                " AND i.baseline_case_id=?) "
                "AND NOT EXISTS(SELECT 1 FROM version_case_changes ch "
                " WHERE ch.version_id=v.id AND ch.baseline_case_id=? "
                " AND ch.op IN ('modify','drop')) ORDER BY v.id",
                (BASELINE_KIND, int(row.get("project_id") or 0), int(case_id),
                 int(case_id))).fetchall()
        return [{"id": int(r["id"]), "name": r["name"]} for r in rows]


    def create_session(self, session_id, device="", pkg="", agent="", case_run_id=""):
        now = time.time()
        with self.lock:
            self.db.execute(
                "INSERT OR IGNORE INTO sessions(id,device,pkg,agent,started_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (session_id, device, pkg, agent, now, now),
            )
            if case_run_id:
                self.db.execute(
                    "UPDATE sessions SET case_run_id=? WHERE id=?",
                    (case_run_id, session_id),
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

    def run_for_session(self, session_id):
        """The test run behind a performance session, if any.

        Normally runs.session_id points at the session; older rows only record
        the link on the session side (sessions.case_run_id), so fall back to it."""
        if not session_id:
            return None
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM runs WHERE session_id=? ORDER BY started_at DESC LIMIT 1",
                (session_id,)).fetchone()
            if row is None:
                row = self.db.execute(
                    "SELECT r.* FROM sessions s JOIN runs r ON r.id=s.case_run_id "
                    "WHERE s.id=? AND s.case_run_id!=''", (session_id,)).fetchone()
        return dict(row) if row else None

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
                "WHERE NOT EXISTS (SELECT 1 FROM runs r WHERE r.session_id=s.id "
                "AND r.status='cancelled') "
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

    # ---- test platform: persons --------------------------------------------
    def list_persons(self, active=None):
        sql, args = "SELECT * FROM persons", []
        if active is not None:
            sql += " WHERE active=?"
            args.append(1 if active else 0)
        sql += " ORDER BY active DESC, name COLLATE NOCASE"
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def get_person(self, pid):
        with self.lock:
            row = self.db.execute("SELECT * FROM persons WHERE id=?", (pid,)).fetchone()
        return dict(row) if row else {}

    def create_person(self, name, code=""):
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO persons(name,code,active,created_at) VALUES(?,?,1,?)",
                (name, code, time.time()))
            self.db.commit()
            return cur.lastrowid

    def update_person(self, pid, fields):
        return self._update("persons", pid, fields, {"name", "code", "active"})

    def delete_person(self, pid):
        """Soft delete: runs/assignments keep pointing at a readable row."""
        return self._update("persons", pid, {"active": 0}, {"active"})

    # ---- test platform: stations -------------------------------------------
    def list_stations(self):
        with self.lock:
            rows = self.db.execute("SELECT * FROM stations ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def get_station(self, sid):
        with self.lock:
            row = self.db.execute("SELECT * FROM stations WHERE id=?", (sid,)).fetchone()
        return dict(row) if row else {}

    def create_station(self, name, device, agent_id=""):
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO stations(name,device,agent_id,created_at) VALUES(?,?,?,?)",
                (name, device, agent_id, time.time()))
            self.db.commit()
            return cur.lastrowid

    def update_station(self, sid, fields):
        return self._update("stations", sid, fields, {"name", "device", "agent_id"})

    def station_by_device(self, device):
        with self.lock:
            row = self.db.execute("SELECT * FROM stations WHERE device=?",
                                  (device,)).fetchone()
        return dict(row) if row else {}

    def station_app_seen(self):
        """station id -> last time the executor app talked to us (epoch seconds)."""
        with self.lock:
            rows = self.db.execute(
                "SELECT id, app_seen FROM stations WHERE app_seen>0").fetchall()
        return {r["id"]: float(r["app_seen"]) for r in rows}

    def note_station_app_seen(self, sid, ts, person_id=None):
        with self.lock:
            if person_id is None:
                self.db.execute("UPDATE stations SET app_seen=? WHERE id=?", (ts, sid))
            else:
                self.db.execute(
                    "UPDATE stations SET app_seen=?, app_person_id=? WHERE id=?",
                    (ts, int(person_id), sid))
            self.db.commit()

    def station_app_people(self):
        """station id -> the person id the executor app last reported (0 = none)."""
        with self.lock:
            rows = self.db.execute(
                "SELECT id, app_person_id FROM stations").fetchall()
        return {r["id"]: int(r["app_person_id"] or 0) for r in rows}

    # ---- test platform: station heartbeats ---------------------------------
    def station_heartbeats(self):
        """station id -> heartbeat row. This table alone decides app liveness."""
        with self.lock:
            rows = self.db.execute("SELECT * FROM station_heartbeats").fetchall()
        return {int(r["station_id"]): dict(r) for r in rows}

    def station_heartbeat(self, station_id):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM station_heartbeats WHERE station_id=?",
                (int(station_id),)).fetchone()
        return dict(row) if row else {}

    def note_station_heartbeat(self, station_id, ts, source="app", device="",
                               person_id=0):
        """Upsert one beat. The row is the persisted evidence online is read from."""
        sid = int(station_id)
        ts = float(ts)
        source = str(source or "")[:20]
        device = str(device or "")[:120]
        pid = int(person_id or 0)
        with self.lock:
            row = self.db.execute(
                "SELECT last_beat FROM station_heartbeats WHERE station_id=?",
                (sid,)).fetchone()
            if row:
                self.db.execute(
                    "UPDATE station_heartbeats SET last_beat=?, "
                    "beat_count=beat_count+1, source=?, device=?, person_id=?, "
                    "updated_at=? WHERE station_id=?",
                    (max(float(row["last_beat"] or 0), ts), source, device, pid,
                     ts, sid))
            else:
                self.db.execute(
                    "INSERT INTO station_heartbeats(station_id,last_beat,"
                    "first_beat,beat_count,source,device,person_id,updated_at) "
                    "VALUES(?,?,?,1,?,?,?,?)",
                    (sid, ts, ts, source, device, pid, ts))
            self.db.commit()

    # ---- test platform: recorders ------------------------------------------
    def upsert_recorder(self, uid, name="", model="", station_id=0,
                        station_name="", device="", version="",
                        version_code=0, legacy=False, seen_at=None):
        """Record a recorder's hello. The display name is only overwritten
        while the row was never renamed by hand, so a custom name survives
        reconnects from an APK that still reports the factory name."""
        uid = str(uid or "").strip()[:120]
        if not uid:
            return
        now = time.time() if seen_at is None else float(seen_at)
        name = str(name or "").strip()[:80]
        model = str(model or "").strip()[:80]
        device = str(device or "").strip()[:120]
        version = str(version or "").strip()[:32]
        sid = int(station_id or 0)
        sname = str(station_name or "").strip()[:80] if sid else ""
        with self.lock:
            row = self.db.execute("SELECT * FROM recorders WHERE uid=?",
                                  (uid,)).fetchone()
            if not row:
                self.db.execute(
                    "INSERT INTO recorders(uid,name,model,station_id,station_name,"
                    "device,version,version_code,legacy,renamed,last_seen,"
                    "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,0,?,?,?)",
                    (uid, name, model, sid, sname, device, version,
                     int(version_code or 0), 1 if legacy else 0, now, now, now))
            else:
                if name and not int(row["renamed"] or 0):
                    self.db.execute("UPDATE recorders SET name=? WHERE uid=?",
                                    (name, uid))
                sets = ["last_seen=MAX(last_seen,?)", "updated_at=?", "station_id=?",
                        "legacy=?"]
                args = [now, now, sid, 1 if legacy else 0]
                for col, val in (("model", model), ("device", device),
                                 ("version", version)):
                    if val:
                        sets.append("%s=?" % col)
                        args.append(val)
                if sid:
                    sets.append("station_name=?")
                    args.append(sname)
                else:
                    sets.append("station_name=''")
                if version_code:
                    sets.append("version_code=?")
                    args.append(int(version_code))
                args.append(uid)
                self.db.execute(
                    "UPDATE recorders SET %s WHERE uid=?" % ",".join(sets), args)
            self.db.commit()

    def touch_recorder(self, uid, seen_at=None):
        seen_at = time.time() if seen_at is None else float(seen_at)
        with self.lock:
            self.db.execute(
                "UPDATE recorders SET last_seen=MAX(last_seen,?), updated_at=? "
                "WHERE uid=?", (seen_at, seen_at, str(uid or "")))
            self.db.commit()

    def get_recorder(self, uid):
        with self.lock:
            row = self.db.execute("SELECT * FROM recorders WHERE uid=?",
                                  (str(uid or ""),)).fetchone()
        return dict(row) if row else {}

    def list_recorders(self, station_id=None):
        with self.lock:
            if station_id:
                rows = self.db.execute(
                    "SELECT * FROM recorders WHERE station_id=? "
                    "ORDER BY last_seen DESC, created_at DESC",
                    (int(station_id),)).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT * FROM recorders "
                    "ORDER BY last_seen DESC, created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def rename_recorder(self, uid, name):
        name = str(name or "").strip()[:80]
        if not name:
            return False
        with self.lock:
            cur = self.db.execute(
                "UPDATE recorders SET name=?, renamed=1, updated_at=? WHERE uid=?",
                (name, time.time(), str(uid or "")))
            self.db.commit()
            return cur.rowcount > 0

    def last_recorder_for(self, person_id, station_id):
        """The recorder this person last used on this station (default rule)."""
        with self.lock:
            row = self.db.execute(
                "SELECT recorder_uid, recorder_name FROM runs "
                "WHERE person_id=? AND station_id=? AND recorder_uid<>'' "
                "AND status<>'cancelled' "
                "ORDER BY started_at DESC, created_at DESC LIMIT 1",
                (int(person_id), int(station_id))).fetchone()
        return (dict(row) if row else {})

    def delete_station(self, sid):
        """Physical delete only while no run references the station."""
        with self.lock:
            used = self.db.execute("SELECT COUNT(*) FROM runs WHERE station_id=?",
                                   (sid,)).fetchone()[0]
            if used:
                return False
            cur = self.db.execute("DELETE FROM stations WHERE id=?", (sid,))
            self.db.execute("DELETE FROM station_heartbeats WHERE station_id=?",
                            (sid,))
            self.db.commit()
            return cur.rowcount > 0

    def known_devices(self):
        """Every device key the server has ever seen (live or historical)."""
        with self.lock:
            rows = self.db.execute("SELECT DISTINCT device FROM sessions "
                                   "WHERE device<>'' ORDER BY device").fetchall()
        return [r["device"] for r in rows]

    def recent_device_seen(self, since):
        """device -> last time it showed up in a session or a run (>= since).

        Used to keep the station device picker honest: a device that only
        exists in long-past history (an old Wi-Fi adb address, a machine that
        was retired) must not be offered for binding. History itself is never
        deleted, only filtered out of the picker.
        """
        with self.lock:
            rows = self.db.execute(
                "SELECT device, MAX(ts) AS last_ts FROM ("
                " SELECT device, COALESCE(updated_at, started_at, 0) AS ts"
                "   FROM sessions WHERE device<>''"
                " UNION ALL"
                " SELECT device, COALESCE(ended_at, started_at, created_at, 0) AS ts"
                "   FROM runs WHERE device<>''"
                ") WHERE ts>=? GROUP BY device ORDER BY device",
                (float(since),)).fetchall()
        return {r["device"]: float(r["last_ts"] or 0) for r in rows}

    # ---- test platform: cases ----------------------------------------------
    def list_cases(self, suite="", q="", enabled=None, limit=200, offset=0,
                   project_id=0, version_id=0, case_no="", case_type="", nodes=None,
                   include_dropped=False, unassigned=False, assigned=False):
        if version_id:
            return self.version_case_rows(
                version_id, suite=suite, q=q, enabled=enabled, limit=limit,
                offset=offset, project_id=project_id, case_no=case_no,
                case_type=case_type, nodes=nodes, include_dropped=include_dropped,
                unassigned=unassigned, assigned=assigned)
        where, args = self._case_filter(suite, q, enabled, project_id, case_no,
                                        case_type, nodes)
        sql = "SELECT * FROM cases"
        count_sql = "SELECT COUNT(*) FROM cases"
        if where:
            clause = " WHERE " + " AND ".join(where)
            sql += clause
            count_sql += clause
        with self.lock:
            rows = self.db.execute(sql + " ORDER BY id DESC LIMIT ? OFFSET ?",
                                   args + [int(limit), int(offset)]).fetchall()
            total = self.db.execute(count_sql, args).fetchone()[0]
        out = [dict(r) for r in rows]
        for row in out:
            row["change_kind"] = ""
        return out, int(total)

    def get_case(self, cid):
        with self.lock:
            row = self.db.execute("SELECT * FROM cases WHERE id=?", (cid,)).fetchone()
        return dict(row) if row else {}

    def _case_scope(self, project_id, version_id):
        """Resolve which project/version a new row belongs to.

        Callers that predate the version model omit both ids; they keep working
        by landing in the baseline (behaviour identical to stage 1).
        """
        ver = self.get_version(version_id) if version_id else self.baseline_version(project_id)
        if not ver:
            self.ensure_seed_project()
            ver = self.get_version(version_id) if version_id else self.baseline_version(project_id)
        if not ver:
            return int(project_id or 0), 0, "baseline"
        owner = BASELINE_KIND if ver["kind"] == BASELINE_KIND else "version"
        return int(project_id or ver["project_id"] or 0), int(ver["id"]), owner

    def create_case(self, suite, title, precondition, steps_json, expected, priority,
                    project_id=0, version_id=0, case_no="", case_type="",
                    case_type_raw="", module_l1="", module_l2="", module_l3="",
                    test_item="", design_method="", coverage="", body_action="",
                    test_data="", overlap_refs="", requirement_ref=""):
        now = time.time()
        project_id, version_id, owner = self._case_scope(project_id, version_id)
        case_no = str(case_no or "").strip()
        if case_no and self._case_no_taken(project_id, case_no):
            raise ValueError("case_no_exists")
        case_type = normalize_case_type(case_type_raw, case_type)
        module_l1 = str(module_l1 or "").strip()
        module_l2 = str(module_l2 or "").strip()
        module_l3 = str(module_l3 or "").strip()
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO cases(suite,title,precondition,steps,expected,priority,"
                "enabled,created_at,updated_at,project_id,version_id,case_no,"
                "owner_kind,case_type,case_type_raw,module_l1,module_l2,module_l3,"
                "test_item,design_method,coverage,body_action,test_data,overlap_refs,"
                "requirement_ref) "
                "VALUES(?,?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (suite, title, precondition, steps_json, expected, priority, now, now,
                 project_id, version_id, case_no, owner, case_type, case_type_raw,
                 module_l1, module_l2, module_l3, test_item, design_method, coverage,
                 body_action, test_data, overlap_refs, requirement_ref))
            cid = int(cur.lastrowid)
            if owner == "version":
                self._upsert_change(version_id, 0, cid, "add", "")
            self.db.commit()
            return cid

    def _case_no_taken(self, project_id, case_no, exclude=0):
        """编号 is project-wide unique across baseline rows (design D1).

        Empty numbers stay legal: the 4 legacy samples have none and the UI only
        enforces uniqueness once a number is actually typed in.
        """
        if not case_no:
            return False
        with self.lock:
            row = self.db.execute(
                "SELECT id FROM cases WHERE project_id=? AND case_no=? COLLATE NOCASE "
                "AND id<>? AND owner_kind=? LIMIT 1",
                (int(project_id or 0), case_no, int(exclude or 0),
                 BASELINE_KIND)).fetchone()
        return bool(row)

    def baseline_case_index(self, project_id=0):
        """case_no (upper-cased) -> baseline row, for the Excel import (P3).

        The baseline is the only import target; release rows never participate,
        so a version can only ever receive cases through 从基线拉取.
        """
        pid, base_id, _ = self._case_scope(project_id, 0)
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM cases WHERE project_id=? AND TRIM(COALESCE(case_no,''))<>'' "
                "AND (COALESCE(version_id,0)=0 OR version_id=?)",
                (int(pid), int(base_id))).fetchall()
        out = {}
        for row in rows:
            out[str(row["case_no"]).strip().upper()] = dict(row)
        return out

    def apply_case_import(self, project_id, creates, updates):
        """One transaction for the whole batch (design §7: all or nothing).

        `creates` are fully normalised case dicts, `updates` are
        (case_id, fields) pairs. A failed INSERT/UPDATE rolls everything back,
        so the UI never has to reason about a half-imported file.
        """
        pid, base_id, _ = self._case_scope(project_id, 0)
        now = time.time()
        with self.lock:
            try:
                if self.db.in_transaction:
                    self.db.commit()
                self.db.execute("BEGIN IMMEDIATE")
                for row in creates:
                    steps = row.get("steps") or "[]"
                    if not isinstance(steps, str):
                        steps = json.dumps(steps, ensure_ascii=False)
                    self.db.execute(
                        "INSERT INTO cases(suite,title,precondition,steps,expected,"
                        "priority,enabled,created_at,updated_at,project_id,version_id,"
                        "case_no,owner_kind,case_type,case_type_raw,module_l1,module_l2,"
                        "module_l3,test_item,design_method,coverage,body_action,"
                        "test_data,overlap_refs,requirement_ref) "
                        "VALUES(?,?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (row.get("suite") or "", row.get("title") or "",
                         row.get("precondition") or "", steps,
                         row.get("expected") or "", int(row.get("priority") or 2),
                         now, now, int(pid), int(base_id), row.get("case_no") or "",
                         BASELINE_KIND, row.get("case_type") or "other",
                         row.get("case_type_raw") or "", row.get("module_l1") or "",
                         row.get("module_l2") or "", row.get("module_l3") or "",
                         row.get("test_item") or "", row.get("design_method") or "",
                         row.get("coverage") or "", row.get("body_action") or "",
                         row.get("test_data") or "", row.get("overlap_refs") or "",
                         row.get("requirement_ref") or ""))
                for cid, fields in updates:
                    cols = sorted(fields.keys())
                    self.db.execute(
                        "UPDATE cases SET %s, updated_at=? WHERE id=? AND "
                        "project_id=? AND (COALESCE(version_id,0)=0 OR version_id=?)"
                        % ",".join("%s=?" % c for c in cols),
                        [fields[c] for c in cols] + [now, int(cid), int(pid),
                                                     int(base_id)])
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
        return {"created": len(creates), "updated": len(updates),
                "project_id": int(pid), "version_id": int(base_id)}

    def _upsert_change(self, version_id, baseline_case_id, case_id, op, changed_fields):
        with self.lock:
            row = self.db.execute(
                "SELECT id FROM version_case_changes WHERE version_id=? "
                "AND baseline_case_id=?", (int(version_id), int(baseline_case_id))).fetchone()
            if row:
                self.db.execute(
                    "UPDATE version_case_changes SET case_id=?,op=?,changed_fields=?,"
                    "updated_at=? WHERE id=?",
                    (int(case_id), op, changed_fields or "", time.time(), int(row["id"])))
            else:
                self.db.execute(
                    "INSERT INTO version_case_changes(version_id,baseline_case_id,case_id,"
                    "op,changed_fields,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (int(version_id), int(baseline_case_id), int(case_id), op,
                     changed_fields or "", time.time(), time.time()))

    def update_case(self, cid, fields, version_id=0):
        """Update a case, honouring the version the user is looking at (P2).

        * baseline view (or no version): the shared baseline row is edited; every
          version that still inherits it sees the change immediately.
        * release view + baseline row: a version copy is created (op=modify) and
          the baseline row is left untouched.
        * release view + version row: the copy is edited and its change record
          keeps the union of the modified field names.
        """
        row = self.get_case(cid)
        if not row:
            raise ValueError("case_not_found")
        allowed = {"suite", "title", "precondition", "steps", "expected", "priority",
                   "enabled", "case_no", "case_type", "case_type_raw",
                   "module_l1", "module_l2", "module_l3", "test_item",
                   "design_method", "coverage", "body_action", "test_data",
                   "overlap_refs", "requirement_ref"}
        clean = {k: v for k, v in (fields or {}).items() if k in allowed}
        if "case_no" in clean:
            clean["case_no"] = str(clean["case_no"] or "").strip()
            if clean["case_no"] and self._case_no_taken(
                    row.get("project_id"), clean["case_no"], exclude=int(row["id"])):
                raise ValueError("case_no_exists")
        if "case_type" in clean:
            clean["case_type"] = normalize_case_type(
                clean.get("case_type_raw", row.get("case_type_raw")), clean["case_type"])
        ver = self.get_version(version_id) if version_id else None
        base_id = self.baseline_version_id(int(row.get("project_id") or 0))
        if ver and ver["kind"] != BASELINE_KIND and int(row.get("version_id") or 0) == base_id:
            if ver["state"] == "archived":
                raise ValueError("version_archived")
            changed = sorted(k for k, v in clean.items()
                             if str(v) != str(row.get(k) if row.get(k) is not None else ""))
            values = {k: row.get(k) for k in CONTENT_FIELDS}
            values.update(clean)
            now = time.time()
            with self.lock:
                cur = self.db.execute(
                    "INSERT INTO cases(suite,title,precondition,steps,expected,priority,"
                    "enabled,created_at,updated_at,project_id,version_id,case_no,"
                    "owner_kind,baseline_case_id,case_type,case_type_raw,"
                    "module_l1,module_l2,module_l3,test_item,design_method,coverage,"
                    "body_action,test_data,overlap_refs,requirement_ref) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (values["suite"], values["title"], values["precondition"],
                     values["steps"], values["expected"], values["priority"],
                     int(values.get("enabled") or 1), row.get("created_at") or now,
                     now, int(row.get("project_id") or 0), int(ver["id"]),
                     values.get("case_no") or "", "version", int(row["id"]),
                     values.get("case_type") or "", values.get("case_type_raw") or "",
                     values.get("module_l1") or "", values.get("module_l2") or "",
                     values.get("module_l3") or "", values.get("test_item") or "",
                     values.get("design_method") or "", values.get("coverage") or "",
                     values.get("body_action") or "", values.get("test_data") or "",
                     values.get("overlap_refs") or "",
                     values.get("requirement_ref") or ""))
                new_id = int(cur.lastrowid)
                self._upsert_change(ver["id"], int(row["id"]), new_id, "modify",
                                    ",".join(changed))
                self.db.commit()
            return {"case_id": new_id, "owner_kind": "version",
                    "baseline_case_id": int(row["id"]), "changed_fields": changed}
        self._update("cases", cid, dict(clean, updated_at=time.time()),
                     allowed | {"updated_at"})
        if (ver and ver["kind"] != BASELINE_KIND and row.get("baseline_case_id")
                and int(row.get("version_id") or 0) == int(ver["id"])):
            changed = sorted(clean.keys())
            with self.lock:
                existing = self.db.execute(
                    "SELECT changed_fields FROM version_case_changes WHERE version_id=? "
                    "AND baseline_case_id=?", (int(ver["id"]),
                                               int(row["baseline_case_id"]))).fetchone()
                merged = set((existing["changed_fields"] if existing else "").split(","))
                merged.discard("")
                merged.update(changed)
                self._upsert_change(ver["id"], int(row["baseline_case_id"]), int(cid),
                                    "modify", ",".join(sorted(merged)))
                self.db.commit()
        return {"case_id": int(cid), "owner_kind": row.get("owner_kind") or "baseline",
                "baseline_case_id": int(row.get("baseline_case_id") or 0),
                "changed_fields": sorted(clean.keys())}

    def delete_case(self, cid):
        """Soft delete so historical runs keep their case text."""
        return self._update("cases", cid, {"enabled": 0, "updated_at": time.time()},
                            {"enabled", "updated_at"})

    def drop_case(self, version_id, cid):
        """本版不要: only pulled baseline rows can be dropped (design §4.3)."""
        ver = self.get_version(version_id)
        if not ver or ver["kind"] == BASELINE_KIND:
            raise ValueError("version_not_found")
        row = self.get_case(cid)
        if not row:
            raise ValueError("case_not_found")
        base_id = self.baseline_version_id(ver["project_id"])
        if int(row.get("version_id") or 0) == base_id:
            baseline_case_id = int(row["id"])
        else:
            baseline_case_id = int(row.get("baseline_case_id") or 0)
        if not baseline_case_id:
            raise ValueError("drop_added_not_allowed")
        with self.lock:
            pulled = self.db.execute(
                "SELECT 1 FROM version_pull_items WHERE version_id=? "
                "AND baseline_case_id=?", (int(version_id), baseline_case_id)).fetchone()
            if not pulled:
                raise ValueError("case_not_pulled")
            self._upsert_change(version_id, baseline_case_id, 0, "drop", "")
            self.db.commit()
        return {"baseline_case_id": baseline_case_id}

    def restore_case(self, version_id, cid):
        """撤销剔除: the closest thing to 重新纳入 on an existing version."""
        row = self.get_case(cid)
        if not row:
            raise ValueError("case_not_found")
        base_id = int(row.get("baseline_case_id") or 0) or int(row["id"])
        with self.lock:
            cur = self.db.execute(
                "DELETE FROM version_case_changes WHERE version_id=? AND "
                "baseline_case_id=? AND op='drop'", (int(version_id), base_id))
            self.db.commit()
        if not cur.rowcount:
            raise ValueError("case_not_dropped")
        return {"baseline_case_id": base_id}

    # ---- test platform: assignments ----------------------------------------
    @staticmethod
    def _assignment_where(person_id=None, state=None, version_id=0, station_id=None):
        where, args = [], []
        if person_id:
            where.append("a.person_id=?")
            args.append(person_id)
        if state is not None:
            where.append("a.state=?")
            args.append(state)
        if version_id:
            where.append("a.version_id=?")
            args.append(int(version_id))
        if station_id is not None:
            where.append("COALESCE(a.station_id,0)=?")
            args.append(int(station_id))
        return ((" WHERE " + " AND ".join(where)) if where else ""), args

    def list_assignments(self, person_id=None, state=None, limit=1000, version_id=0,
                         station_id=None):
        clause, args = self._assignment_where(person_id, state, version_id, station_id)
        sql = ("SELECT a.*, c.title AS case_title, c.suite AS case_suite, "
               "c.case_no AS case_no, c.case_type AS case_type, "
               "c.priority AS case_priority, c.enabled AS case_enabled, "
               "p.name AS person_name, s.name AS station_name, "
               "v.name AS version_name, v.kind AS version_kind, "
               "(SELECT r.id FROM runs r WHERE r.assignment_id=a.id "
               " AND r.status<>'cancelled' ORDER BY r.started_at DESC, r.created_at DESC "
               " LIMIT 1) AS last_run_id, "
               "(SELECT r.status FROM runs r WHERE r.assignment_id=a.id "
               " AND r.status<>'cancelled' ORDER BY r.started_at DESC, r.created_at DESC "
               " LIMIT 1) AS last_status, "
               "(SELECT r.ended_at FROM runs r WHERE r.assignment_id=a.id "
               " AND r.status<>'cancelled' ORDER BY r.started_at DESC, r.created_at DESC "
               " LIMIT 1) AS last_ended_at, "
               "(SELECT COUNT(*) FROM runs r WHERE r.assignment_id=a.id "
               " AND r.status<>'cancelled') AS run_count "
               "FROM assignments a LEFT JOIN cases c ON c.id=a.case_id "
               "LEFT JOIN persons p ON p.id=a.person_id "
               "LEFT JOIN stations s ON s.id=a.station_id "
               "LEFT JOIN project_versions v ON v.id=a.version_id" + clause +
               " ORDER BY a.id DESC")
        if limit:
            sql += " LIMIT ?"
            args = args + [int(limit)]
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def count_assignments(self, person_id=None, state=None, version_id=0,
                          station_id=None):
        clause, args = self._assignment_where(person_id, state, version_id, station_id)
        with self.lock:
            return int(self.db.execute(
                "SELECT COUNT(*) FROM assignments a" + clause, args).fetchone()[0])

    def get_assignment(self, aid):
        with self.lock:
            row = self.db.execute("SELECT * FROM assignments WHERE id=?",
                                  (aid,)).fetchone()
        return dict(row) if row else {}

    def assignment_summary(self, version_id):
        """Case-level progress for one version (board KPIs).

        Counts are over the version's enabled case set, so assignments left on
        disabled/dropped cases never inflate the numbers. Aggregated without the
        old 500-row list cap. 已分配只认 state=0/1 或 run：取消分配(state=2)
        不再占用已分配；run-only 用例（分配行已被物理清理）仍算已分配。
        """
        ver = self.get_version(version_id)
        if not ver:
            raise ValueError("version_not_found")
        # 只看本版启用用例，停用/移出版本的行不算数（也不会出现在两个视图里）。
        ids = set(self.case_ids_filtered(version_id, enabled=True))
        now = time.time()
        with self.lock:
            rows = self.db.execute(
                "SELECT a.case_id, a.state, a.person_id, "
                "COALESCE(p.name,'') AS person_name, a.due_at "
                "FROM assignments a LEFT JOIN persons p ON p.id=a.person_id "
                "WHERE a.version_id=? AND a.state IN (0,1)",
                (int(version_id),)).fetchall()
        assigned, pending, done, overdue = set(), set(), set(), set()
        people = {}
        for row in rows:
            cid = row["case_id"]
            if cid not in ids:
                continue  # 停用/移出版本的脏分配记录不计入统计
            assigned.add(cid)
            person = people.setdefault(int(row["person_id"]), {
                "person_id": int(row["person_id"]),
                "person_name": row["person_name"],
                "assigned": set(), "pending": set(), "done": set(),
                "overdue": set()})
            person["assigned"].add(cid)
            if row["state"] == 0:
                pending.add(cid)
                person["pending"].add(cid)
                if row["due_at"] and float(row["due_at"]) < now:
                    overdue.add(cid)
                    person["overdue"].add(cid)
            elif row["state"] == 1:
                done.add(cid)
                person["done"].add(cid)
        # 有执行记录但分配记录已被物理删除的用例：仍然算已分配，并计入已执行。
        with self.lock:
            run_rows = self.db.execute(
                "SELECT r.case_id, r.person_id, "
                "COALESCE(p.name,'') AS person_name, "
                "MAX(CASE WHEN r.status<>'cancelled' THEN 1 ELSE 0 END) AS effective "
                "FROM runs r LEFT JOIN persons p ON p.id=r.person_id "
                "WHERE COALESCE(r.version_id,0)=? "
                "GROUP BY r.case_id, r.person_id",
                (int(version_id),)).fetchall()
        for row in run_rows:
            cid = row["case_id"]
            if cid not in ids:
                continue  # 停用/移出版本的执行记录同样不计入
            assigned.add(cid)
            effective = bool(row["effective"])
            if effective:
                done.add(cid)
            pid = int(row["person_id"] or 0)
            if not pid:
                continue
            person = people.setdefault(pid, {
                "person_id": pid, "person_name": row["person_name"],
                "assigned": set(), "pending": set(), "done": set(),
                "overdue": set()})
            person["assigned"].add(cid)
            if effective:
                person["done"].add(cid)
        total = len(ids)
        return {
            "total": total,
            "assigned": len(assigned),
            "unassigned": total - len(assigned),
            "pending": len(pending),
            "overdue": len(overdue),
            "done": len(done),
            "rate": round(len(done) / len(assigned), 4) if assigned else 0,
            "people": [{
                "person_id": p["person_id"], "person_name": p["person_name"],
                "assigned": len(p["assigned"]), "pending": len(p["pending"]),
                "done": len(p["done"]), "overdue": len(p["overdue"]),
            } for p in sorted(people.values(),
                              key=lambda x: (-len(x["assigned"]), x["person_id"]))],
        }

    def assignment_preview(self, version_id, case_ids, person_id, station_id=0):
        """Preview before assigning: 共 N 条，其中 M 条已分配 (design §5.2.4).

        One case belongs to one person inside a version, so cases already
        pending for somebody else are reported as `taken` (with `taken_by`)
        and are not counted in `will_assign`.
        """
        ver = self.get_version(version_id)
        if not ver:
            raise ValueError("version_not_found")
        if ver["kind"] == BASELINE_KIND:
            raise ValueError("baseline_cannot_assign")
        effective = set(self.case_ids_filtered(version_id))
        wanted, missing = [], []
        for cid in case_ids or []:
            try:
                cid = int(cid)
            except (TypeError, ValueError):
                continue
            if cid in effective:
                if cid not in wanted:
                    wanted.append(cid)
            else:
                missing.append(cid)
        already = 0
        taken = 0
        holders = {}
        with self.lock:
            for cid in wanted:
                dup = self.db.execute(
                    "SELECT 1 FROM assignments WHERE version_id=? AND case_id=? "
                    "AND person_id=? AND COALESCE(station_id,0)=? AND state=0",
                    (int(version_id), cid, int(person_id or 0),
                     int(station_id or 0))).fetchone()
                if dup:
                    already += 1
                    continue
                rows = self.db.execute(
                    "SELECT a.person_id, COALESCE(p.name,'') AS name, "
                    "COALESCE(s.name,'') AS station_name FROM assignments a "
                    "LEFT JOIN persons p ON p.id=a.person_id "
                    "LEFT JOIN stations s ON s.id=a.station_id "
                    "WHERE a.version_id=? AND a.case_id=? AND a.state=0 "
                    "AND a.person_id<>?",
                    (int(version_id), cid, int(person_id or 0))).fetchall()
                if rows:
                    taken += 1
                    for row in rows:
                        key = (int(row["person_id"]), row["name"] or "",
                               row["station_name"] or "")
                        holders[key] = holders.get(key, 0) + 1
        return {"total": len(wanted), "already": already, "taken": taken,
                "taken_by": [{"person_id": pid, "person_name": name,
                              "station_name": station, "count": n}
                             for (pid, name, station), n in sorted(holders.items())],
                "will_assign": len(wanted) - already - taken,
                "missing": len(missing), "version_id": int(version_id),
                "version_name": ver["name"]}

    def create_assignments(self, case_ids, person_id, due_at=None, version_id=0,
                           station_id=0):
        """Returns (created, skipped, invalid, conflicts, moved).

        Rules (v1.1):
        * One case belongs to one person inside a version: if another person
          still holds a pending assignment for the same version+case it is
          refused and reported in `conflicts` (nothing is written).
        * A pending duplicate for the same person+station is `skipped`.
        * Re-assigning the same case to the same person at another station
          cancels the old pending row (`moved`) so it never exists twice.

        version_id defaults to the case row's own version so stage-1 callers
        keep the previous behaviour; the row always records a version.
        Baseline is never assignable: work is always handed out for a release.
        """
        now = time.time()
        created, skipped, invalid, conflicts, moved = [], [], [], [], []
        ver = self.get_version(version_id) if version_id else None
        if ver and ver["kind"] == BASELINE_KIND:
            raise ValueError("baseline_cannot_assign")
        effective = set(self.case_ids_filtered(version_id)) if version_id else None
        with self.lock:
            for cid in case_ids:
                try:
                    cid = int(cid)
                except (TypeError, ValueError):
                    invalid.append(cid)
                    continue
                row = self.db.execute("SELECT COALESCE(version_id,0) AS v FROM cases "
                                      "WHERE id=?", (cid,)).fetchone()
                if effective is not None and cid not in effective:
                    invalid.append(cid)
                    continue
                vid = int(version_id or (row["v"] if row else 0))
                dup = self.db.execute(
                    "SELECT id FROM assignments WHERE version_id=? AND case_id=? "
                    "AND person_id=? AND COALESCE(station_id,0)=? AND state=0",
                    (vid, cid, person_id, int(station_id or 0))).fetchone()
                if dup:
                    skipped.append(dup["id"])
                    continue
                holders = self.db.execute(
                    "SELECT a.person_id, COALESCE(p.name,'') AS name, "
                    "COALESCE(s.name,'') AS station_name FROM assignments a "
                    "LEFT JOIN persons p ON p.id=a.person_id "
                    "LEFT JOIN stations s ON s.id=a.station_id "
                    "WHERE a.version_id=? AND a.case_id=? AND a.state=0 "
                    "AND a.person_id<>? ORDER BY a.id",
                    (vid, cid, person_id)).fetchall()
                if holders:
                    conflicts.append({"case_id": cid,
                                      "person_id": int(holders[0]["person_id"]),
                                      "person_name": holders[0]["name"] or "",
                                      "station_name": holders[0]["station_name"] or ""})
                    continue
                old = self.db.execute(
                    "SELECT id FROM assignments WHERE version_id=? AND case_id=? "
                    "AND person_id=? AND state=0 AND COALESCE(station_id,0)<>?",
                    (vid, cid, person_id, int(station_id or 0))).fetchall()
                busy = any(self.db.execute(
                    "SELECT 1 FROM runs WHERE assignment_id=? AND status='running' LIMIT 1",
                    (o["id"],)).fetchone() for o in old)
                if busy:
                    conflicts.append({"case_id": cid, "person_id": int(person_id),
                                      "person_name": "", "reason": "running"})
                    continue
                for o in old:
                    self.db.execute("UPDATE assignments SET state=2 WHERE id=?",
                                    (o["id"],))
                    moved.append(o["id"])
                cur = self.db.execute(
                    "INSERT INTO assignments(case_id,person_id,assigned_at,due_at,state,"
                    "version_id,station_id) VALUES(?,?,?,?,0,?,?)",
                    (cid, person_id, now, due_at, vid, int(station_id or 0)))
                created.append(cur.lastrowid)
            self.db.commit()
        return created, skipped, invalid, conflicts, moved

    def delete_assignment(self, aid):
        """Cancel keeps the row as state=2 for audit/history, but it no longer
        counts as assigned: the case returns to 未分配 unless another person
        still has a valid assignment or the case has run records."""
        with self.lock:
            cur = self.db.execute("UPDATE assignments SET state=2 WHERE id=?", (aid,))
            self.db.commit()
            return "cancelled" if cur.rowcount else ""

    # ---- test platform: runs -----------------------------------------------
    def create_run(self, run_id, case_id, person_id, station_id, device="",
                   assignment_id=None, session_id="", pkg="", version_id=0,
                   executor_version="", executor_code=0,
                   recorder_version="", recorder_code=0, rerun_of="",
                   recorder_uid="", recorder_name=""):
        now = time.time()
        with self.lock:
            if not version_id:
                row = self.db.execute("SELECT COALESCE(version_id,0) FROM cases WHERE id=?",
                                      (case_id,)).fetchone()
                version_id = int(row[0]) if row else 0
            self.db.execute(
                "INSERT INTO runs(id,case_id,person_id,assignment_id,station_id,device,"
                "session_id,pkg,status,note,started_at,video,video_state,"
                "uploaded_bytes,created_at,version_id,executor_version,executor_code,"
                "recorder_version,recorder_code,rerun_of,recorder_uid,recorder_name) "
                "VALUES(?,?,?,?,?,?,?,?,'running','',?, '', 'none',0,?,?,?,?,?,?,?,?,?)",
                (run_id, case_id, person_id, assignment_id, station_id, device,
                 session_id, pkg, now, now, int(version_id),
                 str(executor_version or "")[:32], int(executor_code or 0),
                 str(recorder_version or "")[:32], int(recorder_code or 0),
                 str(rerun_of or ""), str(recorder_uid or "")[:120],
                 str(recorder_name or "")[:80]))
            if assignment_id:
                self.db.execute("UPDATE assignments SET state=1 WHERE id=?",
                                (assignment_id,))
            self.db.commit()
        return run_id

    def get_run(self, rid):
        with self.lock:
            row = self.db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
        return dict(row) if row else {}

    def running_run_on_station(self, station_id):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM runs WHERE station_id=? AND status='running' "
                "ORDER BY started_at LIMIT 1", (station_id,)).fetchone()
        return dict(row) if row else None

    def finish_run(self, rid, status, note="", video_state="none"):
        with self.lock:
            cur = self.db.execute(
                "UPDATE runs SET status=?, note=?, ended_at=?, video_state=? "
                "WHERE id=? AND status='running'",
                (status, note, time.time(), video_state, rid))
            self.db.commit()
            return cur.rowcount > 0

    def cancel_run(self, rid, note="cancelled"):
        """Void a running run: status='cancelled', assignment back to todo.

        A voided run is treated as an execution that never happened: no
        video, and its assignment returns to 待执行 so the case can start
        again."""
        with self.lock:
            row = self.db.execute("SELECT assignment_id FROM runs WHERE id=?",
                                  (rid,)).fetchone()
            cur = self.db.execute(
                "UPDATE runs SET status='cancelled', note=?, ended_at=?, "
                "video='', video_state='none', uploaded_bytes=0 "
                "WHERE id=? AND status='running'",
                (note, time.time(), rid))
            if cur.rowcount and row and row["assignment_id"]:
                self.db.execute("UPDATE assignments SET state=0 WHERE id=?",
                                (row["assignment_id"],))
            self.db.commit()
            return cur.rowcount > 0

    def set_run_session(self, rid, session_id, pkg=""):
        with self.lock:
            self.db.execute("UPDATE runs SET session_id=?, pkg=? WHERE id=?",
                            (session_id, pkg, rid))
            self.db.commit()

    def set_run_rec(self, rid, state, reason=""):
        """Recorder state machine: start_pending/started/stop_pending/stopped/
        cancel_pending/cancelled/failed. Pending values survive a recorder
        reconnect so the command can be replayed once the device is back.

        The first `started` event also pins the video time origin: the recorder
        sends it right after MediaRecorder.start(), so this server timestamp is
        the wall-clock moment video t=0 corresponds to on the sample time axis.
        Repeated `started` events keep the first anchor (already_recording)."""
        now = time.time()
        with self.lock:
            if state == "started":
                self.db.execute(
                    "UPDATE runs SET rec_state=?, rec_reason=?, rec_updated_at=?, "
                    "video_started_at=CASE WHEN video_started_at>0 "
                    "THEN video_started_at ELSE ? END WHERE id=?",
                    (state, reason, now, now, rid))
            else:
                self.db.execute(
                    "UPDATE runs SET rec_state=?, rec_reason=?, rec_updated_at=? WHERE id=?",
                    (state, reason, now, rid))
            self.db.commit()

    def pending_rec_runs(self, station_id):
        """Runs whose recorder command was never acknowledged."""
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM runs WHERE station_id=? AND rec_state IN "
                "('start_pending','stop_pending','cancel_pending') "
                "ORDER BY started_at DESC", (station_id,)).fetchall()
        return [dict(r) for r in rows]

    def set_run_video(self, rid, filename, total_bytes):
        """filename is the first available segment; total spans the whole group,
        so retransmitting one segment stays idempotent."""
        with self.lock:
            self.db.execute(
                "UPDATE runs SET video=?, video_state='uploaded', uploaded_bytes=? "
                "WHERE id=?", (filename, int(total_bytes), rid))
            self.db.commit()

    def delete_video_group(self, run_id):
        """Manual delete from the results page: the whole run group is gone."""
        with self.lock:
            self.db.execute(
                "UPDATE runs SET video='', video_state='deleted', uploaded_bytes=0 "
                "WHERE id=? OR video=? OR video LIKE ?",
                (run_id, run_id + ".mp4", run_id + "-%.mp4"))
            self.db.commit()

    def expire_video_group(self, run_id):
        """Artifact retention drops a whole run group; clear the DB link once."""
        with self.lock:
            cur = self.db.execute(
                "UPDATE runs SET video='', video_state='expired' "
                "WHERE id=? OR video=? OR video LIKE ?",
                (run_id, run_id + ".mp4", run_id + "-%.mp4"))
            self.db.commit()
            return cur.rowcount

    # ---- run log capture (stage 5) -----------------------------------------
    def set_run_log_state(self, rid, state, error=None):
        """Only the log aggregate columns; never touches the run status."""
        with self.lock:
            if error is None:
                self.db.execute("UPDATE runs SET log_state=? WHERE id=?",
                                (state, rid))
            else:
                self.db.execute("UPDATE runs SET log_state=?, log_error=? WHERE id=?",
                                (state, str(error or "")[:120], rid))
            self.db.commit()

    def set_run_log_pkg(self, rid, pkg):
        """Record the package the agent actually attached to. Only fills a
        missing starting package; an explicit runs.pkg from the app wins."""
        with self.lock:
            self.db.execute(
                "UPDATE runs SET pkg=? WHERE id=? AND (pkg IS NULL OR pkg='')",
                (str(pkg or "")[:120], rid))
            self.db.commit()

    def upsert_log_segment(self, run_id, seg, pkg, nbytes, lines,
                           started_at="", ended_at=""):
        """First arrival wins; a retransmission changes nothing.

        Returns True when the segment row was created, False when it already
        existed or the run no longer keeps logs (pass/discarded/deleted)."""
        now = time.time()
        with self.lock:
            run = self.db.execute("SELECT log_state FROM runs WHERE id=?",
                                  (run_id,)).fetchone()
            if not run or (run["log_state"] or "none") in ("discarded", "deleted",
                                                           "expired"):
                return False
            cur = self.db.execute(
                "INSERT OR IGNORE INTO run_log_segments"
                "(run_id,seg,pkg,bytes,lines,started_at,ended_at,uploaded_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (run_id, int(seg), str(pkg or "")[:120], int(nbytes or 0),
                 int(lines or 0), str(started_at or "")[:40],
                 str(ended_at or "")[:40],
                 time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))))
            created = cur.rowcount > 0
            row = self.db.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(bytes),0) AS b "
                "FROM run_log_segments WHERE run_id=?", (run_id,)).fetchone()
            self.db.execute(
                "UPDATE runs SET log_segments=?, log_bytes=?, "
                "log_state=CASE WHEN log_state IN ('none','pending') "
                "THEN 'pending' ELSE log_state END WHERE id=?",
                (int(row["n"]), int(row["b"]), run_id))
            self.db.commit()
            return created

    def get_log_segments(self, run_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM run_log_segments WHERE run_id=? ORDER BY seg",
                (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def finish_log(self, run_id, seg_total, error=""):
        """Reconcile segment receipts against the agent's seg_total."""
        with self.lock:
            row = self.db.execute(
                "SELECT COUNT(*) AS n FROM run_log_segments WHERE run_id=?",
                (run_id,)).fetchone()
            got = int(row["n"] if row else 0)
            try:
                want = int(seg_total or 0)
            except (TypeError, ValueError):
                want = 0
            if want <= 0:
                state = "uploaded" if got else "none"
            elif got >= want:
                state = "uploaded"
            else:
                state = "partial"
            self.db.execute(
                "UPDATE runs SET log_state=?, log_error=? WHERE id=?",
                (state, str(error or "")[:120], run_id))
            self.db.commit()
            return state

    def _drop_log_segments(self, run_id, state):
        with self.lock:
            self.db.execute("DELETE FROM run_log_segments WHERE run_id=?", (run_id,))
            self.db.execute(
                "UPDATE runs SET log_state=?, log_segments=0, log_bytes=0 WHERE id=?",
                (state, run_id))
            self.db.commit()

    def expire_log_group(self, run_id):
        """Retention removed the files: keep the run history, drop the payload."""
        self._drop_log_segments(run_id, "expired")

    def delete_log_group(self, run_id):
        """Manual delete (or cancel): the payload is gone on purpose."""
        self._drop_log_segments(run_id, "deleted")

    def discard_log_group(self, run_id):
        """pass 按口径不留日志：结单即删，状态固定为 discarded。"""
        self._drop_log_segments(run_id, "discarded")

    def stale_pending_logs(self, hours=24):
        """Runs still waiting for log segments long after they ended."""
        cutoff = time.time() - float(hours) * 3600
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM runs WHERE log_state='pending' AND status<>'running' "
                "AND COALESCE(ended_at, started_at, 0) < ?", (cutoff,)).fetchall()
        return [r["id"] for r in rows]

    def expire_stale_runs(self, hours=12):
        cutoff = time.time() - float(hours) * 3600
        with self.lock:
            cur = self.db.execute(
                "UPDATE runs SET status='error', ended_at=?, "
                "note=CASE WHEN note='' THEN 'stale running run closed after restart' "
                "ELSE note END WHERE status='running' AND started_at<?",
                (time.time(), cutoff))
            self.db.commit()
            return cur.rowcount

    def list_results(self, case_id=None, person_id=None, status=None,
                     day_start=None, day_end=None, limit=50, offset=0,
                     version_id=0, latest=False, ended_start=None, ended_end=None,
                     include_voided=False, project_id=0, q="",
                     station_id=0, log_state="", video_state=""):
        where, args = [], []
        if q:
            # 用例标题 / 用例编号 / 备注；转义 % _ \，ASCII 大小写不敏感（SQLite LIKE 默认）
            like = "%" + (q.replace("\\", "\\\\").replace("%", "\\%")
                          .replace("_", "\\_")) + "%"
            where.append("(c.title LIKE ? ESCAPE '\\' OR c.case_no LIKE ? ESCAPE '\\' "
                         "OR IFNULL(r.note,'') LIKE ? ESCAPE '\\')")
            args += [like, like, like]
        if case_id:
            where.append("r.case_id=?")
            args.append(case_id)
        if person_id:
            where.append("r.person_id=?")
            args.append(person_id)
        if project_id:
            where.append("c.project_id=?")
            args.append(int(project_id))
        if version_id:
            where.append("r.version_id=?")
            args.append(int(version_id))
        if station_id:
            where.append("r.station_id=?")
            args.append(int(station_id))
        if log_state:
            where.append("IFNULL(r.log_state,'none')=?")
            args.append(log_state)
        if video_state:
            where.append("IFNULL(r.video_state,'none')=?")
            args.append(video_state)
        if status:
            where.append("r.status=?")
            args.append(status)
        elif not include_voided:
            # A cancelled run is void ("never executed"), so it stays out of
            # the results list and its total unless explicitly queried.
            where.append("r.status<>'cancelled'")
        if day_start is not None:
            where.append("r.started_at>=? AND r.started_at<?")
            args += [day_start, day_end]
        if ended_start is not None:
            where.append("r.ended_at>=? AND r.ended_at<?")
            args += [ended_start, ended_end]
        if latest and status != "cancelled":
            # 复测口径：同一用例 + 同一执行人在同一版本里只留最新一次，
            # 不同人各算一行；作废 run 不参与比较。
            where.append(
                "r.id=(SELECT r2.id FROM runs r2 WHERE r2.case_id=r.case_id "
                "AND r2.person_id=r.person_id "
                "AND COALESCE(r2.version_id,0)=COALESCE(r.version_id,0) "
                "AND r2.status<>'cancelled' "
                "ORDER BY r2.started_at DESC, r2.created_at DESC LIMIT 1)")
        base = ("FROM runs r LEFT JOIN cases c ON c.id=r.case_id "
                "LEFT JOIN persons p ON p.id=r.person_id "
                "LEFT JOIN stations s ON s.id=r.station_id "
                "LEFT JOIN project_versions v ON v.id=r.version_id")
        sql = ("SELECT r.*, c.title AS case_title, c.suite AS case_suite, "
               "c.case_no AS case_no, c.priority AS case_priority, "
               "c.module_l1 AS module_l1, c.module_l2 AS module_l2, "
               "c.module_l3 AS module_l3, "
               "p.name AS person_name, s.name AS station_name, "
               "v.name AS version_name " + base)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY r.started_at DESC LIMIT ? OFFSET ?"
        args += [int(limit), int(offset)]
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
            count_sql = "SELECT COUNT(*) " + base
            if where:
                count_sql += " WHERE " + " AND ".join(where)
            total = self.db.execute(count_sql, args[:-2]).fetchone()[0]
        return [dict(r) for r in rows], int(total)

    def count_finished_runs(self, person_id, day_start, day_end):
        """今天跑完了哪些：按结束时间落在当天，作废 run 不计。"""
        with self.lock:
            row = self.db.execute(
                "SELECT COUNT(*) FROM runs WHERE person_id=? "
                "AND status NOT IN ('running','cancelled') "
                "AND ended_at IS NOT NULL AND ended_at>=? AND ended_at<?",
                (person_id, day_start, day_end)).fetchone()
        return int(row[0])

    def today_counts(self, day_start, day_end):
        """今日账：按结束时间落天，作废 run 不算；进行中单列。"""
        with self.lock:
            rows = self.db.execute(
                "SELECT status, COUNT(*) AS n FROM runs "
                "WHERE status NOT IN ('running','cancelled') "
                "AND ended_at IS NOT NULL AND ended_at>=? AND ended_at<? "
                "GROUP BY status", (day_start, day_end)).fetchall()
            running = self.db.execute(
                "SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0]
        counts = {r["status"]: int(r["n"]) for r in rows}
        return {
            "date": time.strftime("%Y-%m-%d", time.localtime(day_start)),
            "done": sum(counts.values()),
            "pass": counts.get("pass", 0),
            "fail": counts.get("fail", 0),
            "skip": counts.get("skip", 0),
            "blocked": counts.get("blocked", 0),
            "error": counts.get("error", 0),
            "running": int(running),
        }

    def running_runs(self):
        """每个正在跑的 run，带用例标题/编号与执行人（车间地图用）。"""
        with self.lock:
            rows = self.db.execute(
                "SELECT r.*, c.title AS case_title, c.case_no AS case_no, "
                "p.name AS person_name FROM runs r "
                "LEFT JOIN cases c ON c.id=r.case_id "
                "LEFT JOIN persons p ON p.id=r.person_id "
                "WHERE r.status='running' ORDER BY r.started_at").fetchall()
        return [dict(r) for r in rows]

    def latest_runs_by_station(self):
        """每台工位最近一次已结束的有效 run（车间地图详情用）。"""
        with self.lock:
            rows = self.db.execute(
                "SELECT r.*, c.title AS case_title, p.name AS person_name "
                "FROM runs r LEFT JOIN cases c ON c.id=r.case_id "
                "LEFT JOIN persons p ON p.id=r.person_id "
                "WHERE r.status NOT IN ('running','cancelled') AND r.id = ("
                "  SELECT r2.id FROM runs r2 LEFT JOIN cases c2 ON c2.id=r2.case_id "
                "  WHERE r2.station_id=r.station_id AND r2.status NOT IN ('running','cancelled') "
                "  ORDER BY r2.started_at DESC, r2.created_at DESC LIMIT 1)").fetchall()
        return [dict(r) for r in rows]

    def last_assignment_run(self, aid):
        """该分配最近一次有效（未作废、已结束）的执行。"""
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM runs WHERE assignment_id=? "
                "AND status NOT IN ('running','cancelled') "
                "ORDER BY started_at DESC, created_at DESC LIMIT 1",
                (int(aid),)).fetchone()
        return dict(row) if row else {}

    def running_run_for_assignment(self, aid):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM runs WHERE assignment_id=? AND status='running' "
                "ORDER BY started_at LIMIT 1", (int(aid),)).fetchone()
        return dict(row) if row else None

    def run_stats(self, case_ids=None):
        """run_id -> {attempt, attempts, is_latest}，按 (用例, 版本, 执行人) 编号。

        attempt 是「某人第几次跑这条用例」：作废 run 不参与、不占号；
        不同人互不影响，各自都有第 1 次。
        """
        sql = ("SELECT id, case_id, person_id, COALESCE(version_id,0) AS vid, "
               "started_at, created_at FROM runs WHERE status<>'cancelled'")
        args = []
        ids = [int(c) for c in (case_ids or [])]
        if ids:
            sql += " AND case_id IN (%s)" % ",".join("?" * len(ids))
            args = ids
        sql += " ORDER BY case_id, vid, person_id, started_at, created_at"
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
        groups = {}
        for row in rows:
            groups.setdefault((row["case_id"], row["vid"], row["person_id"]),
                              []).append(row["id"])
        stats = {}
        for run_ids in groups.values():
            total = len(run_ids)
            for idx, rid in enumerate(run_ids, 1):
                stats[rid] = {"attempt": idx, "attempts": total, "is_latest": idx == total}
        return stats

    def session_perf_summary(self, session_id):
        """Perf digest for a run result row (None when the run has no session)."""
        sid = str(session_id or "")
        if not sid:
            return None
        with self.lock:
            row = self.db.execute(
                "SELECT COUNT(*) AS n, AVG(fps) AS fps, AVG(cpu_app) AS cpu, "
                "MAX(mem_pss_mb) AS mem, AVG(frame_p95_ms) AS p95, "
                "MIN(ts) AS t0, MAX(ts) AS t1 FROM samples WHERE session_id=?",
                (sid,)).fetchone()
            errors = self.db.execute(
                "SELECT COALESCE(SUM(count),0) AS n FROM errors WHERE session_id=?",
                (sid,)).fetchone()[0]
        if not row or not row["n"]:
            return None

        def rnd(v):
            return None if v is None else round(float(v), 1)

        return {"session": sid, "samples": int(row["n"]),
                "fps_avg": rnd(row["fps"]), "frame_p95_ms": rnd(row["p95"]),
                "cpu_app_avg": rnd(row["cpu"]), "mem_pss_max": rnd(row["mem"]),
                "errors_total": int(errors or 0),
                "duration_s": rnd((row["t1"] or 0) - (row["t0"] or 0))}

    # ---- shared update helper ----------------------------------------------
    def _update(self, table, rid, fields, allowed):
        sets, args = [], []
        for key, value in fields.items():
            if key in allowed:
                sets.append("%s=?" % key)
                args.append(value)
        if not sets:
            return 0
        with self.lock:
            cur = self.db.execute("UPDATE %s SET %s WHERE id=?" %
                                  (table, ",".join(sets)), args + [rid])
            self.db.commit()
            return cur.rowcount
