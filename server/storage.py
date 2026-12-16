"""SQLite persistence for sessions, samples and scene markers."""

import csv
import datetime
import io
import json
import re
import sqlite3
import threading
import time

FIELDS = [
    "fps", "jank", "frame_p95_ms", "frame_max_ms",
    "cpu_app", "cpu_total", "mem_pss_mb", "mem_avail_mb", "mem_total_mb", "temp_c",
    # dumpsys meminfo 分项 + /proc/meminfo 补充（3 s 内存探针）
    "java_heap_mb", "native_heap_mb", "graphics_mb", "code_mb", "stack_mb",
    "private_other_mb", "system_mb", "swap_pss_mb", "views", "activities",
    "mem_free_mb", "mem_cached_mb", "swap_used_mb",
    # 整机视角 + PSI（独立 10 s 探针）
    "sys_total_ram_mb", "sys_free_ram_mb", "sys_used_ram_mb", "sys_lost_ram_mb",
    "zram_used_mb", "psi_some_avg10", "psi_full_avg10",
]

# samples 表在 FIELDS[10:] 之后追加的列。老库由 Store.__init__ 逐列补齐。
SAMPLE_NEW_COLUMNS = (
    ("java_heap_mb", "REAL"),
    ("native_heap_mb", "REAL"),
    ("graphics_mb", "REAL"),
    ("code_mb", "REAL"),
    ("stack_mb", "REAL"),
    ("private_other_mb", "REAL"),
    ("system_mb", "REAL"),
    ("swap_pss_mb", "REAL"),
    ("views", "INTEGER"),
    ("activities", "INTEGER"),
    ("mem_free_mb", "REAL"),
    ("mem_cached_mb", "REAL"),
    ("swap_used_mb", "REAL"),
    ("sys_total_ram_mb", "REAL"),
    ("sys_free_ram_mb", "REAL"),
    ("sys_used_ram_mb", "REAL"),
    ("sys_lost_ram_mb", "REAL"),
    ("zram_used_mb", "REAL"),
    ("psi_some_avg10", "REAL"),
    ("psi_full_avg10", "REAL"),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    device TEXT, pkg TEXT, agent TEXT,
    started_at REAL, updated_at REAL, ended_at REAL,
    err_capture INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    device TEXT, agent TEXT, pkg TEXT,
    ts REAL NOT NULL,
    seq INTEGER NOT NULL,
    fps REAL, jank REAL, frame_p95_ms REAL, frame_max_ms REAL,
    cpu_app REAL, cpu_total REAL, mem_pss_mb REAL, mem_avail_mb REAL,
    mem_total_mb REAL, temp_c REAL,
    java_heap_mb REAL, native_heap_mb REAL, graphics_mb REAL, code_mb REAL,
    stack_mb REAL, private_other_mb REAL, system_mb REAL, swap_pss_mb REAL,
    views INTEGER, activities INTEGER,
    mem_free_mb REAL, mem_cached_mb REAL, swap_used_mb REAL,
    sys_total_ram_mb REAL, sys_free_ram_mb REAL, sys_used_ram_mb REAL,
    sys_lost_ram_mb REAL, zram_used_mb REAL,
    psi_some_avg10 REAL, psi_full_avg10 REAL,
    UNIQUE(session_id, device, seq)
);
CREATE INDEX IF NOT EXISTS idx_samples_session ON samples(session_id, ts);
-- One row per (session, device, package): PerfDog-style tail stats reported
-- once when the agent stops a session. Segmenting by pkg keeps a run that
-- switches apps from mixing two distributions together.
CREATE TABLE IF NOT EXISTS session_stats (
    session_id TEXT NOT NULL,
    device TEXT NOT NULL DEFAULT '',
    pkg TEXT NOT NULL DEFAULT '',
    p99_frame_ms REAL,
    low1_fps REAL,
    frame_count INTEGER NOT NULL DEFAULT 0,
    slow_frame_count INTEGER NOT NULL DEFAULT 0,
    updated_at REAL,
    PRIMARY KEY(session_id, device, pkg)
);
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
    pkg TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT '',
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
    app_person_id INTEGER DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'NORMAL',
    lock_note TEXT DEFAULT ''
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

-- 设备自助接入：工位账号登录换长期设备 token。token 只存 SHA-256；
-- 配对码已废弃（老库里的 pair_codes 表保留只读历史，新库不再创建）。
CREATE TABLE IF NOT EXISTS paired_devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL UNIQUE,
    purpose TEXT NOT NULL DEFAULT 'executor',
    station_id INTEGER NOT NULL DEFAULT 0,
    station_name TEXT DEFAULT '',
    station_device TEXT DEFAULT '',
    name TEXT DEFAULT '',
    device_key TEXT DEFAULT '',
    pair_code TEXT DEFAULT '',
    account_id INTEGER DEFAULT 0,
    created_at REAL DEFAULT 0,
    last_seen_at REAL DEFAULT 0,
    last_ip TEXT DEFAULT '',
    version TEXT DEFAULT '',
    revoked_at REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_paired_station ON paired_devices(station_id, purpose);
CREATE INDEX IF NOT EXISTS idx_paired_account ON paired_devices(account_id, purpose);

-- 工位账号：每工位一个，采集端/执行端/录制端共用；登录即下发长期 token。
-- 密码只在服务端存哈希；设备只存 token。吊销账号 = 级联吊销全部设备。
-- default_person_id：该工位的默认执行人（执行端登录后自动带出，免每次选人）。
CREATE TABLE IF NOT EXISTS device_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    station_id INTEGER NOT NULL DEFAULT 0,
    station_name TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_by INTEGER DEFAULT 0,
    default_person_id INTEGER DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0,
    last_login_at REAL DEFAULT 0,
    failed_logins INTEGER DEFAULT 0,
    locked_until REAL DEFAULT 0,
    revoked_at REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_device_accounts_station ON device_accounts(station_id);

-- ---- 工位使用会话（V1） ----------------------------------------------------
-- 「登录」与「占工位」拆开：工位归属只认这张表里未结束的那一条。open_flag
-- 进行中为 1、结束置 NULL，配合两个唯一索引由数据库兜底：
--   一个工位同时最多一条未结束会话 / 一个账号同时只能占一个工位。
CREATE TABLE IF NOT EXISTS workstation_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id INTEGER NOT NULL DEFAULT 0,
    station_name TEXT NOT NULL DEFAULT '',
    user_id INTEGER NOT NULL DEFAULT 0,
    user_name TEXT NOT NULL DEFAULT '',
    team_name TEXT NOT NULL DEFAULT '',
    exec_device_id TEXT NOT NULL DEFAULT '',
    agent_device_id TEXT NOT NULL DEFAULT '',
    agent_bound_at REAL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'UNVERIFIED',
    open_flag INTEGER,
    agent_online INTEGER NOT NULL DEFAULT 0,
    task_running INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL DEFAULT 0,
    exec_heartbeat_at REAL DEFAULT 0,
    agent_heartbeat_at REAL DEFAULT 0,
    offline_since REAL DEFAULT 0,
    closed_at REAL DEFAULT 0,
    close_reason TEXT DEFAULT '',
    handover_to INTEGER DEFAULT 0,
    operator_id INTEGER DEFAULT 0,
    operator_note TEXT DEFAULT '',
    data_quality TEXT DEFAULT '',
    version INTEGER NOT NULL DEFAULT 0,
    created_at REAL DEFAULT 0,
    updated_at REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ws_state_beat
    ON workstation_sessions(state, exec_heartbeat_at);
CREATE INDEX IF NOT EXISTS idx_ws_station_closed
    ON workstation_sessions(station_id, closed_at);

-- 会话事件：建立 / 绑定 / 解绑 / 离线 / 回收 / 强制释放等，看板详情直接读。
CREATE TABLE IF NOT EXISTS workstation_session_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    station_id INTEGER NOT NULL DEFAULT 0,
    at REAL NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT '',
    actor_id INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ws_events_session
    ON workstation_session_events(session_id, at);

-- 采集端绑定码：执行端出 6 位码，采集端输码挂到当前会话。一码一次、10 分钟。
CREATE TABLE IF NOT EXISTS agent_bind_codes (
    code TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 0,
    station_id INTEGER NOT NULL DEFAULT 0,
    session_id INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    used_at REAL DEFAULT 0,
    used_by_agent TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'VALID'
);
CREATE INDEX IF NOT EXISTS idx_bind_code_user ON agent_bind_codes(user_id, status);

-- 交接申请：同一工位同时最多一条 PENDING（重复申请幂等返回原记录）。
CREATE TABLE IF NOT EXISTS handover_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL DEFAULT 0,
    station_id INTEGER NOT NULL DEFAULT 0,
    from_user_id INTEGER NOT NULL DEFAULT 0,
    to_user_id INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING',
    created_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    responded_at REAL DEFAULT 0,
    result_session_id INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_handover_station ON handover_requests(station_id, status);

-- 通知（V1 极简版）：执行端每 5 秒轮询未读；看板红点也读这里。
CREATE TABLE IF NOT EXISTS notify_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_type TEXT NOT NULL DEFAULT 'EXEC',
    target_id TEXT NOT NULL DEFAULT '',
    type TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    related_id TEXT NOT NULL DEFAULT '',
    read_at REAL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_notify_target
    ON notify_messages(target_type, target_id, read_at);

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
    station_id INTEGER DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'case',
    bug_id INTEGER DEFAULT 0,
    round_no INTEGER NOT NULL DEFAULT 1,
    finish_kind TEXT NOT NULL DEFAULT ''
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
    video_stopped_at REAL DEFAULT 0,
    rec_state TEXT DEFAULT '',
    rec_reason TEXT DEFAULT '',
    rec_updated_at REAL DEFAULT 0,
    rec_keep INTEGER DEFAULT 0,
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
    log_error TEXT DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'case',
    dup_bug_id INTEGER DEFAULT 0,
    dup_bug_no TEXT DEFAULT ''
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

-- ---- accounts / login (M1) ------------------------------------------------
-- One account per person: login fields live on persons, sessions live here.
-- Only the SHA-256 of a session token is stored; plaintext exists only in the
-- login response.
CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    person_id INTEGER NOT NULL,
    created_at REAL NOT NULL DEFAULT 0,
    expires_at REAL NOT NULL DEFAULT 0,
    absolute_expires_at REAL NOT NULL DEFAULT 0,
    last_seen_at REAL DEFAULT 0,
    client TEXT DEFAULT 'web',
    user_agent TEXT DEFAULT '',
    ip TEXT DEFAULT '',
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_person ON auth_sessions(person_id);

-- Global key/value settings. `skip_semantics_cutoff` is written once so that
-- historical skip records keep the old meaning (scheme B).
CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    updated_at REAL
);

-- ---- defects (M2) ---------------------------------------------------------
CREATE TABLE IF NOT EXISTS bugs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bug_no TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    severity TEXT NOT NULL DEFAULT 'major',
    state TEXT NOT NULL DEFAULT 'pending',
    source TEXT NOT NULL DEFAULT 'manual',
    run_id TEXT DEFAULT '',
    case_id INTEGER DEFAULT 0,
    version_id INTEGER DEFAULT 0,
    project_id INTEGER DEFAULT 0,
    case_no_snapshot TEXT DEFAULT '',
    case_title_snapshot TEXT DEFAULT '',
    module_snapshot TEXT DEFAULT '',
    reporter_person_id INTEGER DEFAULT 0,
    assignee_person_id INTEGER DEFAULT 0,
    client_uid TEXT DEFAULT '',
    resolution TEXT DEFAULT '',
    probability TEXT DEFAULT '',
    probability_detail TEXT DEFAULT '',
    environment TEXT DEFAULT '',
    created_at REAL, updated_at REAL,
    closed_at REAL DEFAULT 0,
    deleted_at REAL DEFAULT 0,
    -- 缺陷流程 V1（增量列）：stage 是业务真相，state 是兼容投影。
    stage TEXT NOT NULL DEFAULT '',
    stage_since REAL DEFAULT 0,
    review_state TEXT NOT NULL DEFAULT '',
    customer_id INTEGER NOT NULL DEFAULT 0,
    external_issue_no TEXT NOT NULL DEFAULT '',
    external_status TEXT NOT NULL DEFAULT '',
    reopened_count INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_bugs_no ON bugs(bug_no) WHERE bug_no <> '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_bugs_client
    ON bugs(run_id, client_uid) WHERE run_id <> '' AND client_uid <> '';
CREATE INDEX IF NOT EXISTS idx_bugs_state ON bugs(state, created_at);
CREATE INDEX IF NOT EXISTS idx_bugs_case ON bugs(case_id);
CREATE INDEX IF NOT EXISTS idx_bugs_run ON bugs(run_id);

CREATE TABLE IF NOT EXISTS bug_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bug_id INTEGER NOT NULL,
    from_state TEXT DEFAULT '',
    to_state TEXT DEFAULT '',
    actor_person_id INTEGER DEFAULT 0,
    comment TEXT DEFAULT '',
    created_at REAL,
    event_type TEXT NOT NULL DEFAULT 'state',
    run_id TEXT DEFAULT '',
    stage TEXT DEFAULT '',
    ref_type TEXT DEFAULT '',
    ref_id INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_bug_events_bug ON bug_events(bug_id, created_at);

-- ---- 缺陷流程 V1（审核 / 送客户批次 / 客户单） -----------------------------
CREATE TABLE IF NOT EXISTS bug_customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    code TEXT DEFAULT '',
    project_id INTEGER DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    api_enabled INTEGER NOT NULL DEFAULT 0,
    api_kind TEXT DEFAULT '',
    api_base TEXT DEFAULT '',
    api_token TEXT DEFAULT '',
    field_map TEXT DEFAULT '',
    status_map TEXT DEFAULT '',
    severity_map TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at REAL, updated_at REAL
);

CREATE TABLE IF NOT EXISTS bug_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bug_id INTEGER NOT NULL,
    reviewer_person_id INTEGER DEFAULT 0,
    decision TEXT NOT NULL,
    reason_code TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    severity_before TEXT DEFAULT '',
    severity_after TEXT DEFAULT '',
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_bug_reviews_bug ON bug_reviews(bug_id, created_at);

CREATE TABLE IF NOT EXISTS bug_external_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_no TEXT NOT NULL DEFAULT '',
    customer_id INTEGER NOT NULL DEFAULT 0,
    project_id INTEGER DEFAULT 0,
    version_id INTEGER DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'draft',
    format TEXT DEFAULT 'xlsx',
    exported_by INTEGER DEFAULT 0,
    exported_at REAL DEFAULT 0,
    sent_at REAL DEFAULT 0,
    item_count INTEGER DEFAULT 0,
    filled_count INTEGER DEFAULT 0,
    file_name TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at REAL, updated_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_bug_batches_no
    ON bug_external_batches(batch_no) WHERE batch_no <> '';
CREATE INDEX IF NOT EXISTS idx_bug_batches_state
    ON bug_external_batches(state, created_at);

CREATE TABLE IF NOT EXISTS bug_external_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bug_id INTEGER NOT NULL,
    batch_id INTEGER DEFAULT 0,
    customer_id INTEGER DEFAULT 0,
    issue_no TEXT DEFAULT '',
    issue_url TEXT DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    round_no INTEGER NOT NULL DEFAULT 1,
    sent_at REAL DEFAULT 0,
    customer_status TEXT DEFAULT '',
    customer_status_at REAL DEFAULT 0,
    last_sync_at REAL DEFAULT 0,
    sync_state TEXT DEFAULT '',
    sync_error TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at REAL, updated_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_bug_links_batch
    ON bug_external_links(batch_id, bug_id) WHERE batch_id > 0;
CREATE UNIQUE INDEX IF NOT EXISTS idx_bug_links_issue
    ON bug_external_links(customer_id, issue_no)
    WHERE issue_no <> '' AND state <> 'superseded';
-- 一个 bug 同一时刻只能有一条有效客户单；历史轮次置 superseded 保留可查。
CREATE UNIQUE INDEX IF NOT EXISTS idx_bug_links_active
    ON bug_external_links(bug_id) WHERE state <> 'superseded';
CREATE INDEX IF NOT EXISTS idx_bug_links_bug
    ON bug_external_links(bug_id, round_no);

-- V2 预留：客户系统推送日志，V1 建表不使用。
CREATE TABLE IF NOT EXISTS bug_push_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER DEFAULT 0,
    link_id INTEGER DEFAULT 0,
    action TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    ok INTEGER NOT NULL DEFAULT 0,
    idem_key TEXT DEFAULT '',
    request TEXT DEFAULT '',
    status_code INTEGER DEFAULT 0,
    response TEXT DEFAULT '',
    created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_bug_push_idem
    ON bug_push_logs(idem_key) WHERE idem_key <> '';

-- ---- 存储保留二期 ---------------------------------------------------------
-- 策略入库：key 一条，source 记录这条值来自界面(ui)还是启动参数(arg)。
-- 启动参数只在首次建库时写默认值，之后以这里为准（5 分钟热生效）。
CREATE TABLE IF NOT EXISTS retention_policy (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'arg',
    updated_at REAL DEFAULT 0,
    updated_by TEXT DEFAULT ''
);
-- 审计：每次改策略、手动清理、恢复、导出都留一条。
CREATE TABLE IF NOT EXISTS retention_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL DEFAULT 0,
    actor_id INTEGER DEFAULT 0,
    actor_name TEXT DEFAULT '',
    action TEXT NOT NULL DEFAULT '',
    target TEXT DEFAULT '',
    detail TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_retention_audit_at
    ON retention_audit(at);
-- 回收站：只收手动清理的文件；自动清理直接删，不入回收站。
CREATE TABLE IF NOT EXISTS recycle_bin (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch TEXT NOT NULL DEFAULT '',
    run_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'video',
    file TEXT NOT NULL DEFAULT '',
    size INTEGER DEFAULT 0,
    deleted_at REAL DEFAULT 0,
    expires_at REAL DEFAULT 0,
    actor_id INTEGER DEFAULT 0,
    actor_name TEXT DEFAULT '',
    restored_at REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_recycle_batch ON recycle_bin(batch, restored_at);
CREATE INDEX IF NOT EXISTS idx_recycle_expires ON recycle_bin(expires_at);
-- 导出任务：zip 落在 server/exports，链接 7 天后失效并删除。
CREATE TABLE IF NOT EXISTS export_jobs (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',
    project_id INTEGER DEFAULT 0,
    version_id INTEGER DEFAULT 0,
    date_from REAL DEFAULT 0,
    date_to REAL DEFAULT 0,
    path TEXT DEFAULT '',
    bytes INTEGER DEFAULT 0,
    runs INTEGER DEFAULT 0,
    files INTEGER DEFAULT 0,
    error TEXT DEFAULT '',
    created_at REAL DEFAULT 0,
    finished_at REAL DEFAULT 0,
    expires_at REAL DEFAULT 0,
    created_by INTEGER DEFAULT 0,
    created_by_name TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_export_expires ON export_jobs(expires_at);
-- 运行时标记（紧急模式状态等），服务重启后仍能显示最后一次判定。
CREATE TABLE IF NOT EXISTS storage_flags (
    key TEXT PRIMARY KEY,
    value TEXT DEFAULT '',
    updated_at REAL DEFAULT 0
);
-- 性能打点 1 分钟聚合：原始 3 s 采样按保留天数归档到分钟桶，桶留 180 天。
CREATE TABLE IF NOT EXISTS samples_minute (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    device TEXT NOT NULL DEFAULT '',
    pkg TEXT NOT NULL DEFAULT '',
    bucket REAL NOT NULL,
    n INTEGER NOT NULL DEFAULT 0,
    metrics TEXT NOT NULL DEFAULT '{}',
    created_at REAL DEFAULT 0,
    UNIQUE(session_id, device, pkg, bucket)
);
CREATE INDEX IF NOT EXISTS idx_samples_minute_bucket
    ON samples_minute(bucket);
-- 测试报告历史。文件本身放在 PERFBOX_REPORTS，这里只存元数据和快照；
-- 项目/版本改名后历史报告仍显示生成时的名字。
CREATE TABLE IF NOT EXISTS test_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL DEFAULT 0,
    version_id INTEGER NOT NULL DEFAULT 0,
    project_name TEXT NOT NULL DEFAULT '',
    version_name TEXT NOT NULL DEFAULT '',
    period_start TEXT NOT NULL DEFAULT '',
    period_end TEXT NOT NULL DEFAULT '',
    cutoff_at TEXT NOT NULL DEFAULT '',
    defect_mode TEXT NOT NULL DEFAULT 'system',
    perf_modules TEXT NOT NULL DEFAULT '',
    long_session_id TEXT NOT NULL DEFAULT '',
    source_filename TEXT NOT NULL DEFAULT '',
    source_size INTEGER NOT NULL DEFAULT 0,
    source_sha256 TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER NOT NULL DEFAULT 0,
    created_by_name TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    params_json TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_test_reports_project
    ON test_reports(project_id, version_id, created_at);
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
CREATE UNIQUE INDEX IF NOT EXISTS idx_persons_username
    ON persons(username COLLATE NOCASE) WHERE username <> '';
CREATE INDEX IF NOT EXISTS idx_bugs_reporter ON bugs(reporter_person_id, created_at);
CREATE INDEX IF NOT EXISTS idx_bugs_assignee ON bugs(assignee_person_id, state);
CREATE INDEX IF NOT EXISTS idx_bugs_version ON bugs(version_id, state);
CREATE INDEX IF NOT EXISTS idx_assignments_kind
    ON assignments(kind, bug_id, state);
-- 报错看板：按时间收窄；pkg 组合筛选。列由 _ensure_column 补齐，必须建在这里。
CREATE INDEX IF NOT EXISTS idx_errors_ts ON errors(ts);
CREATE INDEX IF NOT EXISTS idx_errors_pkg_ts ON errors(pkg, ts);
"""

# 工位会话的两个唯一约束（V1 §3.3）。open_flag 结束置 NULL，NULL 不参与唯一，
# 所以既能限制"进行中最多一条"，又保留全部历史。必须在迁移清理之后创建。
WORKSTATION_UNIQUE_INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_ws_open_station
    ON workstation_sessions(station_id, open_flag);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ws_open_user
    ON workstation_sessions(user_id, open_flag);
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

ACCOUNT_COLUMNS = (
    ("username", "TEXT DEFAULT ''"),
    ("password_hash", "TEXT DEFAULT ''"),
    ("role", "TEXT DEFAULT 'tester'"),
    ("must_change_password", "INTEGER DEFAULT 0"),
    ("password_updated_at", "REAL DEFAULT 0"),
    ("last_login_at", "REAL DEFAULT 0"),
    ("session_version", "INTEGER DEFAULT 0"),
    ("failed_logins", "INTEGER DEFAULT 0"),
    ("locked_until", "REAL DEFAULT 0"),
)
ROLES = ("admin", "lead", "tester")
BUG_STATES = ("pending", "confirmed", "fixing", "verifying", "closed", "rejected")
BUG_STATE_LABELS = {
    "pending": "待确认", "confirmed": "已确认", "fixing": "修复中",
    "verifying": "待验证", "closed": "已关闭", "rejected": "已拒绝",
}
BUG_TERMINAL_STATES = ("closed", "rejected")
# 缺陷业务阶段（V1 手动闭环）：state 是给老执行端的兼容投影，stage 才是流程真相。
BUG_STAGES = ("pending_review", "review_rejected", "to_send", "sent",
              "customer_rejected", "to_regress", "regressing",
              "regress_failed", "closed", "cancelled")
BUG_STAGE_LABELS = {
    "pending_review": "待审核", "review_rejected": "审核驳回",
    "to_send": "待送客户", "sent": "客户修复中",
    "customer_rejected": "客户拒绝/不修", "to_regress": "待回归",
    "regressing": "回归中", "regress_failed": "回归不通过",
    "closed": "已关闭", "cancelled": "已作废",
}
# stage -> state：唯一投影表，set_bug_stage 与启动巡检都用它。
STAGE_STATE = {
    "pending_review": "pending", "review_rejected": "rejected",
    "to_send": "confirmed", "sent": "fixing",
    "customer_rejected": "rejected", "to_regress": "verifying",
    "regressing": "verifying", "regress_failed": "fixing",
    "closed": "closed", "cancelled": "rejected",
}
# 停留在这些阶段超过阈值只标红提示，不阻断流程（design §2.5）。
STAGE_OVERDUE_SECONDS = {
    "pending_review": 24 * 3600, "to_send": 24 * 3600,
    "sent": 7 * 86400, "to_regress": 48 * 3600,
}
BUG_REVIEW_DECISIONS = ("approve", "reject")
BUG_REVIEW_REASONS = {
    "duplicate": "重复缺陷", "not_reproducible": "无法复现",
    "info_missing": "信息不足", "not_a_bug": "非缺陷",
    "out_of_scope": "不属于本版本", "other": "其他",
}
BUG_LINK_STATES = ("pending", "sent", "fixed", "rejected", "superseded")
BUG_BATCH_STATES = ("draft", "sent", "partial", "done", "cancelled")
BUG_FLOW_CUTOFF_KEY = "bug_flow_cutoff"
BUG_STAGE_BACKFILL_KEY = "bug_stage_backfill_v1"
BUG_EVENT_TYPES = ("state", "submit", "resubmit", "review", "external",
                   "regression", "close", "reopen", "cancel")
BUG_SEVERITIES = ("blocker", "critical", "major", "minor", "trivial")
BUG_SEVERITY_LABELS = {
    "blocker": "致命", "critical": "严重", "major": "一般",
    "minor": "轻微", "trivial": "提示",
}
# 出现概率：空串表示「未标注」，老数据一律留空，不臆测。
BUG_PROBABILITIES = ("always", "high", "occasional", "rare", "once")
BUG_PROBABILITY_LABELS = {
    "always": "必现", "high": "高概率", "occasional": "偶现",
    "rare": "极低", "once": "仅遇到一次", "": "未标注",
}
BLOCK_TYPES = ("env_not_ready", "device_issue", "prerequisite_failed",
               "data_missing", "version_issue", "requirement_unclear", "other")
SKIP_CUTOFF_KEY = "skip_semantics_cutoff"

CASE_TYPES = ("func", "perf", "other")
TYPE_LABELS = {"all": "全部", "func": "功能用例", "perf": "性能用例", "other": "其他"}
CONTENT_FIELDS = ("suite", "title", "precondition", "steps", "expected", "priority",
                  "enabled", "case_no", "case_type", "case_type_raw",
                  "module_l1", "module_l2", "module_l3", "test_item",
                  "design_method", "coverage", "body_action", "test_data",
                  "overlap_refs", "requirement_ref")
UNCLASSIFIED = "未分类"

# ---- 报错看板（跨会话聚合）-------------------------------------------------
# 系统噪声 TAG 白名单与监控台 app.js 的 SYSTEM_TAGS 保持一致；判定只此一份，
# 前端直接读 errors.origin，不再在浏览器里写第二套规则。
SYSTEM_LOG_TAGS = frozenset((
    "ActivityManager", "am_anr", "lowmemorykiller", "tombstoned", "DEBUG",
    "libc", "AndroidRuntime",
))
_PROCESS_RE = re.compile(r"Process:\s*([A-Za-z0-9_.]+)")
_ANR_RE = re.compile(r"ANR in\s+([A-Za-z0-9_.]+)")
# 包名筛选项里「未知包名」的哨兵值：真实包名不可能等于它。
UNKNOWN_PKG = "__unknown__"
ERROR_ORIGIN_BACKFILL_KEY = "error_origin_backfill_v1"


def classify_error_origin(tag, message, pkg=""):
    """应用 `app` / 系统 `sys`，口径见报错看板方案 §3.2。

    1. ANR：`ANR in <包名>` 的包名等于本会话包名 → app，否则 sys；包名未知
       时按 app 算（少隐藏比多隐藏安全）。
    2. 崩溃：`Process:` 与本会话包名不同 → sys；取不到 Process → app。
    3. 其余按 TAG 白名单。
    """
    text = str(message or "")
    own = str(pkg or "")
    m = _ANR_RE.search(text)
    if m:
        if not own or m.group(1) == own:
            return "app"
        return "sys"
    if "FATAL EXCEPTION" in text or "Fatal signal" in text:
        m = _PROCESS_RE.search(text)
        if m and own and m.group(1) != own:
            return "sys"
        return "app"
    return "sys" if str(tag or "") in SYSTEM_LOG_TAGS else "app"


# 共同的数据源：工位归属主路是 runs.station_id，兜底 errors.device -> stations.device。
_ERROR_JOIN = """
FROM errors e
LEFT JOIN sessions s ON s.id = e.session_id
LEFT JOIN runs r ON r.id = s.case_run_id
LEFT JOIN stations st ON st.device = e.device
"""

# 栈帧/续行不是独立报错：采集端已经合并，历史行仍可能单列，聚合时剔掉。
_ERROR_NOT_FRAME = (
    "NOT (ltrim(e.message) LIKE 'at %' "
    "OR ltrim(e.message) LIKE 'Caused by:%' "
    "OR ltrim(e.message) LIKE 'Suppressed:%')"
)


def _error_where(level="ef", origin="app", station_id=None, pkg="",
                 kind="", q=""):
    """报错看板的公共 WHERE（不含时间）；返回 (sql, params)。

    level: ef=E 及以上（默认）/ w=仅 W / all
    origin: app=应用（默认，空串按应用算）/ sys=仅系统 / all
    station_id: None=全部，0=未关联工位
    pkg: ''=全部，UNKNOWN_PKG=未知包名，其余精确匹配
    """
    where = ["e.ts >= ?", "e.ts < ?"]
    params = []
    if str(level or "ef") == "ef":
        where.append("e.level IN ('E','F')")
    elif str(level) == "w":
        where.append("e.level = 'W'")
    if str(origin or "app") == "app":
        where.append("(e.origin = 'app' OR e.origin = '')")
    elif str(origin) == "sys":
        where.append("e.origin = 'sys'")
    if kind in ("crash", "anr", "exc", "line"):
        where.append("e.fingerprint LIKE ?")
        params.append(kind + ":%")
    elif kind == "other":
        where.append("e.fingerprint NOT LIKE 'crash:%' "
                     "AND e.fingerprint NOT LIKE 'anr:%'")
    if pkg == UNKNOWN_PKG:
        where.append("COALESCE(NULLIF(e.pkg,''), s.pkg, '') = ''")
    elif pkg:
        where.append("COALESCE(NULLIF(e.pkg,''), s.pkg, '') = ?")
        params.append(pkg)
    if station_id is not None:
        where.append("COALESCE(r.station_id, st.id, 0) = ?")
        params.append(int(station_id))
    if q:
        like = "%" + str(q) + "%"
        where.append("(e.tag LIKE ? OR e.message LIKE ?)")
        params.extend((like, like))
    where.append(_ERROR_NOT_FRAME)
    return " AND ".join(where), params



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
            # 报错看板 MVP：写入时的包名 + 来源；老库补列后一次性回填。
            self._ensure_column("errors", "pkg", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column("errors", "origin", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column("sessions", "err_capture",
                                "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column("samples", "mem_total_mb", "REAL")
            for column, decl in SAMPLE_NEW_COLUMNS:
                self._ensure_column("samples", column, decl)
            self._ensure_column("sessions", "case_run_id", "TEXT DEFAULT ''")
            self._ensure_column("runs", "pkg", "TEXT DEFAULT ''")
            self._ensure_column("runs", "video_started_at", "REAL DEFAULT 0")
            self._ensure_column("runs", "rec_state", "TEXT DEFAULT ''")
            self._ensure_column("runs", "rec_reason", "TEXT DEFAULT ''")
            self._ensure_column("runs", "rec_updated_at", "REAL DEFAULT 0")
            self._ensure_column("runs", "rec_keep", "INTEGER DEFAULT 0")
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
            # 证据标记：置 1 后该次执行的打点/日志/录像永久保留，清理跳过。
            self._ensure_column("runs", "evidence_pin", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "log_state", "TEXT DEFAULT 'none'")
            self._ensure_column("runs", "log_segments", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "log_bytes", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "log_error", "TEXT DEFAULT ''")
            self._ensure_column("runs", "log_expected", "INTEGER DEFAULT 0")
            # ---- M1/M2/M3 additive columns (old code ignores them) ----------
            for column, decl in ACCOUNT_COLUMNS:
                self._ensure_column("persons", column, decl)
            self._ensure_column("runs", "block_type", "TEXT DEFAULT ''")
            self._ensure_column("runs", "skip_reason", "TEXT DEFAULT ''")
            self._ensure_column("runs", "client_version", "TEXT DEFAULT ''")
            # 缺陷字段（出现概率 / 具体次数 / 测试环境）。老库补列时留空，
            # 不回填：历史缺陷确实没有这些信息，空串在界面上显示「未标注」。
            self._ensure_column("bugs", "probability", "TEXT DEFAULT ''")
            self._ensure_column("bugs", "probability_detail", "TEXT DEFAULT ''")
            self._ensure_column("bugs", "environment", "TEXT DEFAULT ''")
            # 缺陷回归任务（P1）。assignments/runs 用 kind 区分用例与回归，
            # 老库补列默认 'case'，历史行语义不变；不回填任何历史数据。
            self._ensure_column("assignments", "kind", "TEXT NOT NULL DEFAULT 'case'")
            self._ensure_column("assignments", "bug_id", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "kind", "TEXT NOT NULL DEFAULT 'case'")
            # 设备账号登录（每工位一账号、三端共用）：配对设备记录可追溯来源账号。
            self._ensure_column("paired_devices", "account_id", "INTEGER DEFAULT 0")
            self._ensure_column("device_accounts", "failed_logins", "INTEGER DEFAULT 0")
            self._ensure_column("device_accounts", "locked_until", "REAL DEFAULT 0")
            self._ensure_column("device_accounts", "default_person_id",
                                "INTEGER DEFAULT 0")
            # 重复 bug：只记录关联的缺陷，不改原缺陷；老库补列后历史行是 0/''。
            self._ensure_column("runs", "dup_bug_id", "INTEGER DEFAULT 0")
            self._ensure_column("runs", "dup_bug_no", "TEXT DEFAULT ''")
            self._ensure_column("bug_events", "event_type", "TEXT NOT NULL DEFAULT 'state'")
            self._ensure_column("bug_events", "run_id", "TEXT DEFAULT ''")
            # 缺陷流程 V1：只加列，不动 state 枚举；老库补列后由
            # _migrate_bug_flow 一次性回填 stage（幂等开关在 app_meta）。
            for column, decl in (
                    ("stage", "TEXT NOT NULL DEFAULT ''"),
                    ("stage_since", "REAL DEFAULT 0"),
                    ("review_state", "TEXT NOT NULL DEFAULT ''"),
                    ("customer_id", "INTEGER NOT NULL DEFAULT 0"),
                    ("external_issue_no", "TEXT NOT NULL DEFAULT ''"),
                    ("external_status", "TEXT NOT NULL DEFAULT ''"),
                    ("reopened_count", "INTEGER NOT NULL DEFAULT 0")):
                self._ensure_column("bugs", column, decl)
            self._ensure_column("bug_events", "stage", "TEXT DEFAULT ''")
            self._ensure_column("bug_events", "ref_type", "TEXT DEFAULT ''")
            self._ensure_column("bug_events", "ref_id", "INTEGER DEFAULT 0")
            self._ensure_column("assignments", "round_no",
                                "INTEGER NOT NULL DEFAULT 1")
            self._ensure_column("assignments", "finish_kind",
                                "TEXT NOT NULL DEFAULT ''")
            # 索引必须在补列之后建：老库的 bugs 还没有 stage 列。
            self.db.execute("CREATE INDEX IF NOT EXISTS idx_bugs_stage "
                            "ON bugs(stage, stage_since)")
            self._migrate_bug_flow()
            self._migrate_error_board()
            # 工位会话（V1）：工位维修状态 + 录制停止时间（可选增强）。
            self._ensure_column("stations", "status", "TEXT NOT NULL DEFAULT 'NORMAL'")
            self._ensure_column("stations", "lock_note", "TEXT DEFAULT ''")
            self._ensure_column("runs", "video_stopped_at", "REAL DEFAULT 0")
            self._migrate_workstation_sessions()
            self.db.executescript(POST_MIGRATION_INDEXES)
            self._seed_station_heartbeats()
            self.db.commit()
        self.ensure_seed_project()
        # A run left "running" across a server restart would lock its station
        # forever; the design reuses the 12 h session-restore window for this.
        self.expire_stale_runs(12)
        # Scheme B: freeze the skip semantics switch-over instant. Written once
        # on the first start of the new build; never derived from a flag.
        self.skip_cutoff = self._ensure_skip_cutoff()

    def _ensure_column(self, table, column, decl):
        """Auto-migrate an older DB. Caller must hold self.lock."""
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(%s)" % table)}
        if column not in cols:
            self.db.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))

    def _migrate_bug_flow(self):
        """缺陷流程 V1 的历史回填与一致性巡检（design §3.6 / §8.4）。

        只从现有 state / 回归事件 / 客户单推导 stage，不补审核、批次、单号
        等不存在的凭据；幂等开关写在 app_meta，重启不会重复改历史行。
        """
        now = time.time()
        cutoff = self.db.execute(
            "SELECT value FROM app_meta WHERE key=?", (BUG_FLOW_CUTOFF_KEY,)).fetchone()
        if cutoff is None:
            self.db.execute(
                "INSERT OR IGNORE INTO app_meta(key,value,updated_at) VALUES(?,?,?)",
                (BUG_FLOW_CUTOFF_KEY, "%.3f" % now, now))
        done = self.db.execute(
            "SELECT value FROM app_meta WHERE key=?",
            (BUG_STAGE_BACKFILL_KEY,)).fetchone()
        if done is not None and str(done["value"]) == "1":
            self._sync_bug_states()
            return
        rows = self.db.execute(
            "SELECT id, state, stage, created_at, updated_at, closed_at "
            "FROM bugs WHERE COALESCE(deleted_at,0)=0").fetchall()
        for row in rows:
            if str(row["stage"] or ""):
                continue
            state = str(row["state"] or "pending")
            stage = {
                "pending": "pending_review", "confirmed": "to_send",
                "closed": "closed", "rejected": "review_rejected",
            }.get(state, "")
            if state == "fixing":
                last = self.db.execute(
                    "SELECT to_state FROM bug_events WHERE bug_id=? "
                    "AND event_type='regression' ORDER BY created_at DESC, id DESC "
                    "LIMIT 1", (int(row["id"]),)).fetchone()
                stage = "regress_failed" if last and last["to_state"] == "fixing" \
                    else "sent"
            elif state == "verifying":
                active = self.db.execute(
                    "SELECT 1 FROM assignments WHERE kind='regression' AND bug_id=? "
                    "AND state IN (0,1) LIMIT 1", (int(row["id"]),)).fetchone()
                stage = "regressing" if active else "to_regress"
            if not stage:
                continue
            since = float(row["updated_at"] or row["created_at"] or 0)
            if stage == "closed" and float(row["closed_at"] or 0) > 0:
                since = float(row["closed_at"])
            self.db.execute(
                "UPDATE bugs SET stage=?, stage_since=? WHERE id=?",
                (stage, since or now, int(row["id"])))
        self.db.execute(
            "INSERT INTO app_meta(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            (BUG_STAGE_BACKFILL_KEY, "1", now))
        self._sync_bug_states()

    def _sync_bug_states(self):
        """stage 是真相：发现 state 漂移就按投影表改回 state 并记日志。"""
        fixed = 0
        rows = self.db.execute(
            "SELECT id, stage, state, closed_at FROM bugs "
            "WHERE COALESCE(deleted_at,0)=0 AND COALESCE(stage,'')<>''").fetchall()
        for row in rows:
            want = STAGE_STATE.get(str(row["stage"] or ""))
            if not want or want == row["state"]:
                continue
            closed = time.time() if row["stage"] == "closed" else 0
            self.db.execute(
                "UPDATE bugs SET state=?, closed_at=? WHERE id=?",
                (want, closed, int(row["id"])))
            fixed += 1
        if fixed:
            print("[storage] bug stage/state drift repaired: %d row(s)" % fixed)

    def _migrate_error_board(self):
        """报错看板 MVP 的一次性回填（方案 §3.2）。

        pkg 取会话包名做近似；origin 用与线上判定一致的规则回填。老数据当时
        没有记录，只能近似，回填后 origin 不应再有空串。幂等开关在 app_meta。
        """
        done = self.db.execute(
            "SELECT value FROM app_meta WHERE key=?",
            (ERROR_ORIGIN_BACKFILL_KEY,)).fetchone()
        if done is not None and str(done["value"]) == "1":
            return
        pkg_cur = self.db.execute(
            "UPDATE errors SET pkg = COALESCE((SELECT s.pkg FROM sessions s "
            "WHERE s.id = errors.session_id), '') "
            "WHERE pkg = '' AND COALESCE((SELECT s.pkg FROM sessions s "
            "WHERE s.id = errors.session_id), '') <> ''")
        origin_cur = self.db.execute(
            "UPDATE errors SET origin = CASE "
            "WHEN message LIKE '%ANR in %' THEN "
            "  CASE WHEN message LIKE '%ANR in ' || COALESCE("
            "        (SELECT s.pkg FROM sessions s WHERE s.id = errors.session_id), '') "
            "        || '%' THEN 'app' ELSE 'sys' END "
            "WHEN message LIKE '%FATAL EXCEPTION%' "
            "  OR message LIKE '%Fatal signal%' THEN 'app' "
            "WHEN tag IN ('ActivityManager','am_anr','lowmemorykiller',"
            "             'tombstoned','DEBUG','libc','AndroidRuntime') THEN 'sys' "
            "ELSE 'app' END "
            "WHERE origin = ''")
        now = time.time()
        self.db.execute(
            "INSERT INTO app_meta(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            (ERROR_ORIGIN_BACKFILL_KEY, "1", now))
        blank = self.db.execute(
            "SELECT COUNT(*) AS n FROM errors WHERE origin=''").fetchone()
        if (pkg_cur.rowcount or origin_cur.rowcount or blank["n"]):
            print("[storage] error board backfill: pkg=%d origin=%d blank=%d"
                  % (pkg_cur.rowcount or 0, origin_cur.rowcount or 0,
                     int(blank["n"] or 0)))

    def _migrate_workstation_sessions(self):
        """建唯一索引前先清理历史重复占用（E29）：同一账号 / 同一工位只保留
        心跳最近的一条未结束会话，其余置 CLOSED(abnormal)，绝不静默丢数据。"""
        now = time.time()
        for key in ("user_id", "station_id"):
            rows = self.db.execute(
                "SELECT id, %s AS k FROM workstation_sessions WHERE open_flag=1 "
                "ORDER BY COALESCE(exec_heartbeat_at, started_at) DESC, id DESC"
                % key).fetchall()
            seen = set()
            for row in rows:
                if row["k"] not in seen:
                    seen.add(row["k"])
                    continue
                self.db.execute(
                    "UPDATE workstation_sessions SET state='CLOSED', open_flag=NULL, "
                    "closed_at=?, close_reason='abnormal', operator_note='数据迁移', "
                    "updated_at=? WHERE id=?", (now, now, int(row["id"])))
        self.db.executescript(WORKSTATION_UNIQUE_INDEXES)
        # 绑定码入口已下线：没有采集端绑定的会话不再算「临占」，统一按
        # 正常占用处理；离线 / 异常残留状态不受影响。
        self.db.execute(
            "UPDATE workstation_sessions SET state='ACTIVE' "
            "WHERE state='UNVERIFIED' AND open_flag=1")

    # ---- global meta / skip cutoff (scheme B) ------------------------------
    def meta_get(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM app_meta WHERE key=?",
                                  (key,)).fetchone()
        return default if row is None else row["value"]

    def meta_set(self, key, value):
        now = time.time()
        with self.lock:
            self.db.execute(
                "INSERT INTO app_meta(key,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=excluded.updated_at", (key, str(value), now))
            self.db.commit()

    def _ensure_skip_cutoff(self):
        """Freeze the skip semantics switch-over instant (design §3.4).

        Written exactly once, on the first start of a build that understands
        scheme B. `runs.ended_at < T0` keeps the old meaning (skip counted as
        executed); later skips are deferrals. Returns 0 when the value is
        unreadable so callers fall back to the old semantics and warn.
        """
        try:
            with self.lock:
                row = self.db.execute(
                    "SELECT value FROM app_meta WHERE key=?",
                    (SKIP_CUTOFF_KEY,)).fetchone()
                if row and row["value"]:
                    return float(row["value"])
                now = time.time()
                self.db.execute(
                    "INSERT OR IGNORE INTO app_meta(key,value,updated_at) "
                    "VALUES(?,?,?)", (SKIP_CUTOFF_KEY, "%.3f" % now, now))
                self.db.commit()
                return now
        except (sqlite3.Error, TypeError, ValueError) as exc:
            print("[storage] skip cutoff unavailable, old semantics kept: %s" % exc)
            return 0.0

    def skip_counts_as_executed(self, ended_at, status="skip"):
        """Scheme B: only skips ended before T0 keep counting as executed.

        An unknown cutoff (0) falls back to the old semantics on purpose, so a
        missing T0 never silently turns every historical skip into a deferral.
        """
        if status != "skip":
            return status not in ("running", "cancelled")
        cutoff = float(getattr(self, "skip_cutoff", 0) or 0)
        if cutoff <= 0:
            return True
        return float(ended_at or 0) < cutoff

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
                         "WHERE version_id=? AND state IN (0,1) AND kind='case') AND id NOT IN "
                         "(SELECT case_id FROM runs WHERE COALESCE(version_id,0)=? "
                         "AND kind='case')")
            args += [int(unassigned_version)] * 2
        if assigned_version:
            # 已分配 = 有有效分配（state=0/1）或有执行记录，二者满足其一。
            # 取消分配（state=2）不再占用已分配，除非别人仍有待办/已完成或已执行。
            # 回归任务与回归 run 都不算"该用例已分配"。
            where.append("(id IN (SELECT case_id FROM assignments WHERE version_id=? "
                         "AND state IN (0,1) AND kind='case') OR id IN "
                         "(SELECT case_id FROM runs WHERE COALESCE(version_id,0)=? "
                         "AND kind='case'))")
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


    def create_session(self, session_id, device="", pkg="", agent="",
                       case_run_id="", err_capture=0):
        now = time.time()
        with self.lock:
            self.db.execute(
                "INSERT OR IGNORE INTO sessions"
                "(id,device,pkg,agent,started_at,updated_at,err_capture) "
                "VALUES(?,?,?,?,?,?,?)",
                (session_id, device, pkg, agent, now, now,
                 1 if err_capture else 0),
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

    def set_session_stats(self, session_id, device, stat):
        """Upsert one per-package frame-tail summary for a session.

        INSERT OR REPLACE keeps spool replay idempotent: the agent resends the
        same session_stats record until it is acked, and a replay must not
        duplicate or double-count the row.
        """
        def num(value):
            try:
                return None if value is None else float(value)
            except (TypeError, ValueError):
                return None

        try:
            frames = int(stat.get("frame_count") or 0)
            slow = int(stat.get("slow_frame_count") or 0)
        except (TypeError, ValueError):
            frames, slow = 0, 0
        pkg = str(stat.get("pkg") or "")[:120]
        with self.lock:
            self.db.execute(
                "INSERT OR REPLACE INTO session_stats"
                "(session_id,device,pkg,p99_frame_ms,low1_fps,frame_count,"
                "slow_frame_count,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (session_id, device, pkg, num(stat.get("p99_frame_ms")),
                 num(stat.get("low1_fps")), frames, slow, time.time()),
            )
            self.db.commit()

    def session_stats(self, session_id):
        """Per-package tail stats for a session, largest segment first."""
        with self.lock:
            rows = self.db.execute(
                "SELECT pkg,p99_frame_ms,low1_fps,frame_count,slow_frame_count "
                "FROM session_stats WHERE session_id=? "
                "ORDER BY frame_count DESC", (session_id,)).fetchall()
        return [dict(r) for r in rows]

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

    # ---- retention policy / audit / recycle / exports (phase 2) ------------
    def policy_rows(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM retention_policy ORDER BY key").fetchall()
        return {r["key"]: dict(r) for r in rows}

    def policy_seed(self, defaults, source="arg", now=None):
        """首次建库把启动参数写成默认值；已有的 key 绝不覆盖。"""
        now = time.time() if now is None else now
        added = []
        with self.lock:
            for key, value in (defaults or {}).items():
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO retention_policy"
                    "(key,value,source,updated_at,updated_by) VALUES(?,?,?,?,?)",
                    (key, str(value), source, now, "startup"))
                if cur.rowcount:
                    added.append(key)
            self.db.commit()
        return added

    def policy_set(self, values, source="ui", actor_id=0, actor_name="",
                   now=None):
        now = time.time() if now is None else now
        with self.lock:
            for key, value in (values or {}).items():
                self.db.execute(
                    "INSERT INTO retention_policy(key,value,source,updated_at,"
                    "updated_by) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                    "source=excluded.source, updated_at=excluded.updated_at, "
                    "updated_by=excluded.updated_by",
                    (key, str(value), source, now, str(actor_name or "")))
            self.db.commit()

    def audit_add(self, action, target="", detail="", actor_id=0,
                  actor_name="", now=None):
        now = time.time() if now is None else now
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO retention_audit(at,actor_id,actor_name,action,"
                "target,detail) VALUES(?,?,?,?,?,?)",
                (now, int(actor_id or 0), str(actor_name or "")[:80],
                 str(action or "")[:40], str(target or "")[:200],
                 str(detail or "")[:4000]))
            self.db.commit()
            return cur.lastrowid

    def audit_list(self, limit=100):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM retention_audit ORDER BY at DESC, id DESC LIMIT ?",
                (max(1, int(limit)),)).fetchall()
        return [dict(r) for r in rows]

    def flag_get(self, key, default=""):
        with self.lock:
            row = self.db.execute(
                "SELECT value FROM storage_flags WHERE key=?", (key,)).fetchone()
        return default if row is None else row["value"]

    def flag_set(self, key, value, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self.db.execute(
                "INSERT INTO storage_flags(key,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=excluded.updated_at",
                (key, str(value), now))
            self.db.commit()

    def recycle_add(self, batch, run_id, kind, file, size, expires_at,
                    actor_id=0, actor_name="", now=None):
        now = time.time() if now is None else now
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO recycle_bin(batch,run_id,kind,file,size,deleted_at,"
                "expires_at,actor_id,actor_name) VALUES(?,?,?,?,?,?,?,?,?)",
                (batch, run_id, kind, file, int(size or 0), now,
                 float(expires_at or 0), int(actor_id or 0),
                 str(actor_name or "")[:80]))
            self.db.commit()
            return cur.lastrowid

    def recycle_list(self, limit=200):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM recycle_bin WHERE restored_at=0 "
                "ORDER BY deleted_at DESC, id DESC LIMIT ?",
                (max(1, int(limit)),)).fetchall()
        return [dict(r) for r in rows]

    def recycle_batch(self, batch):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM recycle_bin WHERE batch=? AND restored_at=0 "
                "ORDER BY id", (batch,)).fetchall()
        return [dict(r) for r in rows]

    def recycle_mark_restored(self, ids, now=None):
        now = time.time() if now is None else now
        ids = [int(i) for i in (ids or []) if int(i or 0) > 0]
        if not ids:
            return 0
        with self.lock:
            cur = self.db.execute(
                "UPDATE recycle_bin SET restored_at=? WHERE id IN (%s)"
                % ",".join("?" for _ in ids), [now] + ids)
            self.db.commit()
            return cur.rowcount

    def recycle_expired(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM recycle_bin WHERE restored_at=0 AND expires_at>0 "
                "AND expires_at<?", (now,)).fetchall()
        return [dict(r) for r in rows]

    def recycle_drop(self, ids):
        ids = [int(i) for i in (ids or []) if int(i or 0) > 0]
        if not ids:
            return 0
        with self.lock:
            cur = self.db.execute(
                "DELETE FROM recycle_bin WHERE id IN (%s)"
                % ",".join("?" for _ in ids), ids)
            self.db.commit()
            return cur.rowcount

    def export_add(self, job):
        with self.lock:
            self.db.execute(
                "INSERT INTO export_jobs(id,status,project_id,version_id,"
                "date_from,date_to,path,bytes,runs,files,error,created_at,"
                "finished_at,expires_at,created_by,created_by_name) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (job["id"], job.get("status", "pending"),
                 int(job.get("project_id") or 0), int(job.get("version_id") or 0),
                 float(job.get("date_from") or 0), float(job.get("date_to") or 0),
                 str(job.get("path") or ""), int(job.get("bytes") or 0),
                 int(job.get("runs") or 0), int(job.get("files") or 0),
                 str(job.get("error") or ""), float(job.get("created_at") or 0),
                 float(job.get("finished_at") or 0),
                 float(job.get("expires_at") or 0),
                 int(job.get("created_by") or 0),
                 str(job.get("created_by_name") or "")))
            self.db.commit()

    def export_update(self, job_id, fields):
        if not fields:
            return
        keys = list(fields)
        with self.lock:
            self.db.execute(
                "UPDATE export_jobs SET " + ",".join("%s=?" % k for k in keys)
                + " WHERE id=?", [fields[k] for k in keys] + [job_id])
            self.db.commit()

    def export_get(self, job_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM export_jobs WHERE id=?",
                                  (job_id,)).fetchone()
        return dict(row) if row else {}

    def export_list(self, limit=50):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM export_jobs ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),)).fetchall()
        return [dict(r) for r in rows]

    def export_expired(self, now=None):
        now = time.time() if now is None else now
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM export_jobs WHERE expires_at>0 AND expires_at<?",
                (now,)).fetchall()
        return [dict(r) for r in rows]

    def export_drop(self, job_id):
        with self.lock:
            self.db.execute("DELETE FROM export_jobs WHERE id=?", (job_id,))
            self.db.commit()

    def set_run_evidence(self, rid, pin):
        with self.lock:
            cur = self.db.execute(
                "UPDATE runs SET evidence_pin=? WHERE id=?",
                (1 if pin else 0, rid))
            self.db.commit()
            return cur.rowcount

    def _protected_sessions_sql(self):
        """未结单（running）和证据标记的 run 对应会话：清理时整段不碰。"""
        pinned = ("SELECT id FROM runs WHERE status='running' OR evidence_pin=1")
        return ("(session_id IN (SELECT session_id FROM runs WHERE session_id<>'' "
                "AND id IN (%s)) OR session_id IN (SELECT id FROM sessions "
                "WHERE case_run_id IN (%s)))" % (pinned, pinned))

    def aggregate_samples(self, cutoff, bucket_seconds=60, now=None):
        """把 cutoff 之前的原始 3 s 采样压成 1 分钟桶，再删原始行。

        未结单 / 证据标记的会话不参与归档；返回 (写入桶数, 删除原始行数)。
        """
        now = time.time() if now is None else now
        bucket_seconds = max(1, int(bucket_seconds or 60))
        protect = self._protected_sessions_sql()
        sums = ",".join("AVG(%s) AS f%d" % (f, i) for i, f in enumerate(FIELDS))
        with self.lock:
            rows = self.db.execute(
                "SELECT session_id, device, pkg, "
                "CAST(ts / ? AS INTEGER) * ? AS bucket, COUNT(*) AS n, " + sums +
                " FROM samples WHERE ts<? AND NOT " + protect +
                " GROUP BY session_id, device, pkg, bucket",
                [bucket_seconds, bucket_seconds, cutoff]).fetchall()
            added = 0
            for row in rows:
                metrics = {}
                for i, field in enumerate(FIELDS):
                    value = row["f%d" % i]
                    if value is not None:
                        metrics[field] = round(float(value), 3)
                cur = self.db.execute(
                    "INSERT OR REPLACE INTO samples_minute(session_id,device,pkg,"
                    "bucket,n,metrics,created_at) VALUES(?,?,?,?,?,?,?)",
                    (row["session_id"], row["device"] or "", row["pkg"] or "",
                     float(row["bucket"]), int(row["n"] or 0),
                     json.dumps(metrics, ensure_ascii=False), now))
                added += 1 if cur.rowcount else 0
            cur = self.db.execute(
                "DELETE FROM samples WHERE ts<? AND NOT " + protect, (cutoff,))
            deleted = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            self.db.commit()
        return added, deleted

    def purge_points(self, cutoff, now=None):
        """按保留天数删原始打点；未结单、证据标记、单条证据错误不动。"""
        protect = self._protected_sessions_sql()
        deleted = 0
        with self.lock:
            for table in ("samples", "events", "errors"):
                extra = " AND IFNULL(evidence,'')=''" if table == "errors" else ""
                cur = self.db.execute(
                    "DELETE FROM %s WHERE ts<? AND NOT %s%s" % (table, protect, extra),
                    (cutoff,))
                if cur.rowcount and cur.rowcount > 0:
                    deleted += cur.rowcount
            self.db.commit()
        return deleted

    def purge_minute_samples(self, cutoff):
        with self.lock:
            cur = self.db.execute(
                "DELETE FROM samples_minute WHERE bucket<?", (cutoff,))
            self.db.commit()
            return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

    def pinned_run_ids(self):
        """证据标记 + 未结单：任何自动清理都不得动这些 run 的文件。"""
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM runs WHERE status='running' "
                "OR IFNULL(evidence_pin,0)=1").fetchall()
        return {r["id"] for r in rows}

    def retention_runs(self, status="fail"):
        """清理候选：按执行时间倒序，带上项目/用例/文件状态；跳过证据标记。"""
        with self.lock:
            rows = self.db.execute(
                "SELECT r.id, r.case_id, r.status, r.started_at, r.ended_at, "
                "r.video, r.video_state, r.log_state, r.log_segments, "
                "r.log_bytes, r.evidence_pin, c.project_id "
                "FROM runs r LEFT JOIN cases c ON c.id=r.case_id "
                "WHERE r.status=? AND IFNULL(r.evidence_pin,0)=0 "
                "ORDER BY r.started_at DESC", (status,)).fetchall()
        return [dict(r) for r in rows]


    # ---- logcat error rows -------------------------------------------------
    def insert_errors(self, session_id, device, agent, rec_seq, items, pkg=""):
        """Idempotent insert: a spool replay after a reconnect carries the
        same rec_seq and is dropped by the UNIQUE constraint.

        `pkg` 是采集这批日志时的包名（调用方从设备状态取），落库后不再随
        sessions.pkg 改写而变化；为空时退回会话当前包名。
        """
        with self.lock:
            pkg = str(pkg or "")[:120]
            if not pkg:
                row = self.db.execute("SELECT pkg FROM sessions WHERE id=?",
                                      (session_id,)).fetchone()
                pkg = str((row["pkg"] if row else "") or "")[:120]
            rows = []
            for idx, it in enumerate(items):
                tag = str(it.get("tag") or "")[:40]
                msg = str(it.get("msg") or "")[:400]
                rows.append((
                    session_id, device, agent, float(it.get("ts") or 0),
                    str(it.get("level") or "E")[:1], tag,
                    int(it.get("pid") or 0), str(it.get("fp") or "")[:80],
                    msg, str(it.get("stack") or "")[:4000],
                    str(it.get("evidence") or "")[:120],
                    max(1, int(it.get("count") or 1)), int(rec_seq), idx,
                    pkg, classify_error_origin(tag, msg, pkg),
                ))
            added = []
            for row in rows:
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO errors"
                    "(session_id,device,agent,ts,level,tag,pid,fingerprint,"
                    "message,stack,evidence,count,rec_seq,item_idx,pkg,origin) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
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

    # ---- report board: cross-session error aggregates -----------------------
    def _coverage_rows(self, ts_from, ts_to):
        """每台工位在时间窗内的会话数与采集覆盖（方案 §3.4）。"""
        with self.lock:
            rows = self.db.execute(
                "SELECT COALESCE(r.station_id, st.id, 0) AS station_id, "
                "COUNT(*) AS sessions, "
                "SUM(CASE WHEN s.err_capture=1 THEN 1 ELSE 0 END) AS captured, "
                "SUM(CASE WHEN EXISTS(SELECT 1 FROM errors e2 "
                "       WHERE e2.session_id = s.id) THEN 1 ELSE 0 END) AS with_errors, "
                "MAX(s.started_at) AS last_started "
                "FROM sessions s "
                "LEFT JOIN runs r ON r.id = s.case_run_id "
                "LEFT JOIN stations st ON st.device = s.device "
                "WHERE s.started_at >= ? AND s.started_at < ? "
                "GROUP BY station_id ORDER BY sessions DESC",
                (ts_from, ts_to)).fetchall()
            names = {int(x["id"]): x["name"] for x in self.db.execute(
                "SELECT id, name FROM stations").fetchall()}
        out = []
        for row in rows:
            sessions = int(row["sessions"] or 0)
            captured = int(row["captured"] or 0)
            with_errors = int(row["with_errors"] or 0)
            if captured > 0:
                state = "partial" if captured < sessions else "captured"
            elif with_errors > 0:
                # 老数据没记 err_capture，有报错行就是采集过的证据，不能误标未采集。
                state = "captured"
            else:
                state = "not_captured"
            sid = int(row["station_id"] or 0)
            out.append({"station_id": sid, "station_name": names.get(sid, ""),
                        "sessions": sessions, "captured": captured,
                        "state": state,
                        "last_started": row["last_started"] or 0})
        return out

    def _error_trend(self, cond, params, ts_from, ts_to, bucket):
        fmt = "%Y-%m-%d" if bucket == "day" else "%Y-%m-%d %H:00"
        rows = self.db.execute(
            "SELECT strftime(?, e.ts, 'unixepoch', 'localtime') AS b, "
            "SUM(e.count) AS n, "
            "SUM(CASE WHEN e.fingerprint LIKE 'crash:%' "
            "    THEN e.count ELSE 0 END) AS crash, "
            "SUM(CASE WHEN e.fingerprint LIKE 'anr:%' "
            "    THEN e.count ELSE 0 END) AS anr "
            + _ERROR_JOIN + " WHERE " + cond + " GROUP BY b ORDER BY b",
            [fmt] + list(params)).fetchall()
        got = {str(r["b"]): r for r in rows}
        step = 86400 if bucket == "day" else 3600
        cur = datetime.datetime.fromtimestamp(ts_from)
        cur = cur.replace(minute=0, second=0, microsecond=0)
        if bucket == "day":
            cur = cur.replace(hour=0)
        points = []
        while cur.timestamp() < ts_to and len(points) < 400:
            row = got.get(cur.strftime(fmt))
            total = int(row["n"] or 0) if row else 0
            crash = int(row["crash"] or 0) if row else 0
            anr = int(row["anr"] or 0) if row else 0
            points.append({"ts": cur.timestamp(), "label": cur.strftime(fmt),
                           "count": total, "crash": crash, "anr": anr,
                           "other": max(0, total - crash - anr)})
            cur += datetime.timedelta(seconds=step)
        return {"bucket": bucket, "points": points}

    def _error_top_fingerprints(self, cond, params, limit=10):
        rows = self.db.execute(
            "SELECT e.fingerprint, MAX(e.level) AS level, MAX(e.origin) AS origin, "
            "MAX(e.tag) AS tag, MAX(e.message) AS message, "
            "MAX(NULLIF(e.evidence,'')) AS evidence, SUM(e.count) AS n, "
            "COUNT(DISTINCT e.session_id) AS sessions, "
            "COUNT(DISTINCT COALESCE(r.station_id, st.id, 0)) AS stations, "
            "MIN(e.ts) AS first_ts, MAX(e.ts) AS last_ts, "
            "CASE WHEN e.fingerprint LIKE 'crash:%' THEN 'crash' "
            "     WHEN e.fingerprint LIKE 'anr:%' THEN 'anr' "
            "     WHEN e.fingerprint LIKE 'exc:%' THEN 'exc' ELSE 'line' END AS kind "
            + _ERROR_JOIN + " WHERE " + cond +
            " GROUP BY e.fingerprint ORDER BY n DESC LIMIT ?",
            list(params) + [int(limit)]).fetchall()
        return [dict(r) for r in rows]

    def error_board(self, ts_from, ts_to, level="ef", origin="app",
                    station_id=None, pkg="", kind="", q=""):
        """首屏一次拿全：KPI / 趋势 / Top 三栏 / 覆盖（方案 §3.6）。"""
        cond, extra = _error_where(level, origin, station_id, pkg, kind, q)
        base = [ts_from, ts_to] + extra
        with self.lock:
            row = self.db.execute(
                "SELECT COALESCE(SUM(e.count),0) AS n, "
                "COALESCE(SUM(CASE WHEN e.fingerprint LIKE 'crash:%' "
                "    THEN e.count ELSE 0 END),0) AS crash, "
                "COALESCE(SUM(CASE WHEN e.fingerprint LIKE 'anr:%' "
                "    THEN e.count ELSE 0 END),0) AS anr, "
                "COUNT(DISTINCT e.session_id) AS sessions, "
                "COUNT(DISTINCT CASE WHEN COALESCE(r.station_id, st.id, 0) <> 0 "
                "    THEN COALESCE(r.station_id, st.id, 0) END) AS stations, "
                "COUNT(DISTINCT e.fingerprint) AS fingerprints "
                + _ERROR_JOIN + " WHERE " + cond, base).fetchone()
            kpis = {"total": int(row["n"] or 0), "crash": int(row["crash"] or 0),
                    "anr": int(row["anr"] or 0),
                    "sessions": int(row["sessions"] or 0),
                    "stations": int(row["stations"] or 0),
                    "fingerprints": int(row["fingerprints"] or 0)}
            bucket = "day" if (ts_to - ts_from) > 2 * 86400 else "hour"
            trend = self._error_trend(cond, base, ts_from, ts_to, bucket)
            tops = self._error_top_fingerprints(cond, base, 10)
            top_pkgs = [dict(r) for r in self.db.execute(
                "SELECT COALESCE(NULLIF(e.pkg,''), s.pkg, '') AS pkg, "
                "SUM(e.count) AS n, COUNT(DISTINCT e.session_id) AS sessions, "
                "COUNT(DISTINCT e.fingerprint) AS fingerprints, "
                "COUNT(DISTINCT COALESCE(r.station_id, st.id, 0)) AS stations "
                + _ERROR_JOIN + " WHERE " + cond +
                " GROUP BY COALESCE(NULLIF(e.pkg,''), s.pkg, '') "
                "ORDER BY n DESC LIMIT 10", base).fetchall()]
            names = {int(x["id"]): x["name"] for x in self.db.execute(
                "SELECT id, name FROM stations").fetchall()}
            top_stations = []
            for r in self.db.execute(
                    "SELECT COALESCE(r.station_id, st.id, 0) AS station_id, "
                    "SUM(e.count) AS n, COUNT(DISTINCT e.session_id) AS sessions, "
                    "COUNT(DISTINCT COALESCE(NULLIF(e.pkg,''), s.pkg, '')) AS pkgs, "
                    "COUNT(DISTINCT e.fingerprint) AS fingerprints, "
                    "MAX(e.ts) AS last_ts "
                    + _ERROR_JOIN + " WHERE " + cond +
                    " GROUP BY station_id ORDER BY n DESC LIMIT 10", base).fetchall():
                item = dict(r)
                item["station_name"] = names.get(int(r["station_id"] or 0), "")
                top_stations.append(item)
            unmatched = self.db.execute(
                "SELECT COUNT(*) AS sessions, COUNT(DISTINCT s.device) AS devices "
                "FROM sessions s "
                "LEFT JOIN runs r ON r.id = s.case_run_id "
                "LEFT JOIN stations st ON st.device = s.device "
                "WHERE s.started_at >= ? AND s.started_at < ? "
                "AND COALESCE(r.station_id, st.id, 0) = 0",
                (ts_from, ts_to)).fetchone()
        coverage = self._coverage_rows(ts_from, ts_to)
        kpis["uncaptured_stations"] = sum(
            1 for c in coverage if c["state"] == "not_captured")
        return {"kpis": kpis, "trend": trend,
                "top_fingerprints": tops, "top_pkgs": top_pkgs,
                "top_stations": top_stations, "coverage": coverage,
                "unmatched": {"sessions": int(unmatched["sessions"] or 0),
                              "devices": int(unmatched["devices"] or 0)}}

    def error_groups(self, ts_from, ts_to, group_by="fingerprint", page=1,
                     page_size=50, level="ef", origin="app", station_id=None,
                     pkg="", kind="", q="", max_page_size=200):
        """明细双视图：按指纹 / 按工位×包名。未采集工位单列在视图 B 末尾。"""
        cond, extra = _error_where(level, origin, station_id, pkg, kind, q)
        base = [ts_from, ts_to] + extra
        page = max(1, int(page or 1))
        page_size = max(1, min(int(page_size or 50), int(max_page_size)))
        with self.lock:
            if group_by == "station_pkg":
                rows = self.db.execute(
                    "SELECT COALESCE(r.station_id, st.id, 0) AS station_id, "
                    "COALESCE(NULLIF(e.pkg,''), s.pkg, '') AS pkg, "
                    "SUM(e.count) AS n, "
                    "SUM(CASE WHEN e.fingerprint LIKE 'crash:%' "
                    "    THEN e.count ELSE 0 END) AS crash, "
                    "SUM(CASE WHEN e.fingerprint LIKE 'anr:%' "
                    "    THEN e.count ELSE 0 END) AS anr, "
                    "COUNT(DISTINCT e.session_id) AS sessions, "
                    "COUNT(DISTINCT e.fingerprint) AS fingerprints, "
                    "MAX(e.ts) AS last_ts "
                    + _ERROR_JOIN + " WHERE " + cond +
                    " GROUP BY station_id, "
                    "COALESCE(NULLIF(e.pkg,''), s.pkg, '') "
                    "ORDER BY n DESC LIMIT 500",
                    base).fetchall()
                top_rows = self.db.execute(
                    "SELECT COALESCE(r.station_id, st.id, 0) AS station_id, "
                    "COALESCE(NULLIF(e.pkg,''), s.pkg, '') AS pkg, "
                    "e.fingerprint, MAX(e.tag) AS tag, MAX(e.message) AS message, "
                    "SUM(e.count) AS n "
                    + _ERROR_JOIN + " WHERE " + cond +
                    " GROUP BY station_id, COALESCE(NULLIF(e.pkg,''), s.pkg, ''), "
                    "e.fingerprint ORDER BY n DESC LIMIT 2000", base).fetchall()
                names = {int(x["id"]): x["name"] for x in self.db.execute(
                    "SELECT id, name FROM stations").fetchall()}
                cov = {c["station_id"]: c for c in self._coverage_rows(
                    ts_from, ts_to)}
                top_map = {}
                for t in top_rows:
                    key = (int(t["station_id"] or 0), t["pkg"] or "")
                    top_map.setdefault(key, dict(t))
                items = []
                seen = set()
                for r in rows:
                    sid = int(r["station_id"] or 0)
                    key = (sid, r["pkg"] or "")
                    seen.add(sid)
                    c = cov.get(sid) or {}
                    t = top_map.get(key) or {}
                    items.append({
                        "station_id": sid, "station_name": names.get(sid, ""),
                        "pkg": r["pkg"] or "", "state": c.get("state") or "captured",
                        "count": int(r["n"] or 0), "crash": int(r["crash"] or 0),
                        "anr": int(r["anr"] or 0),
                        "sessions": int(r["sessions"] or 0),
                        "fingerprints": int(r["fingerprints"] or 0),
                        "top_fp": t.get("fingerprint") or "",
                        "top_tag": t.get("tag") or "",
                        "top_msg": t.get("message") or "",
                        "top_count": int(t.get("n") or 0),
                        "last_ts": r["last_ts"],
                        "sessions_total": int(c.get("sessions") or 0),
                    })
                # 未采集工位不显示 0，单列一行；筛选了包名/类型/关键字时不掺进来。
                if not pkg and not kind and not q:
                    for c in cov.values():
                        if c["state"] != "not_captured" or c["station_id"] in seen:
                            continue
                        if station_id is not None and \
                                c["station_id"] != int(station_id):
                            continue
                        items.append({
                            "station_id": c["station_id"],
                            "station_name": c["station_name"],
                            "pkg": "", "state": "not_captured",
                            "count": None, "crash": None, "anr": None,
                            "sessions": 0, "fingerprints": 0,
                            "top_fp": "", "top_tag": "", "top_msg": "",
                            "top_count": 0, "last_ts": c["last_started"],
                            "sessions_total": c["sessions"],
                        })
                total = len(items)
                start = (page - 1) * page_size
                return {"group_by": group_by, "rows": items[start:start + page_size],
                        "total": total, "page": page, "page_size": page_size,
                        "truncated": len(rows) >= 500}
            total_row = self.db.execute(
                "SELECT COUNT(DISTINCT e.fingerprint) AS n "
                + _ERROR_JOIN + " WHERE " + cond, base).fetchone()
            rows = self.db.execute(
                "SELECT e.fingerprint, MAX(e.level) AS level, "
                "MAX(e.origin) AS origin, MAX(e.tag) AS tag, "
                "MAX(e.message) AS message, "
                "MAX(NULLIF(e.evidence,'')) AS evidence, SUM(e.count) AS n, "
                "COUNT(DISTINCT e.session_id) AS sessions, "
                "COUNT(DISTINCT COALESCE(r.station_id, st.id, 0)) AS stations, "
                "MIN(e.ts) AS first_ts, MAX(e.ts) AS last_ts, "
                "CASE WHEN e.fingerprint LIKE 'crash:%' THEN 'crash' "
                "     WHEN e.fingerprint LIKE 'anr:%' THEN 'anr' "
                "     WHEN e.fingerprint LIKE 'exc:%' THEN 'exc' ELSE 'line' END AS kind "
                + _ERROR_JOIN + " WHERE " + cond +
                " GROUP BY e.fingerprint ORDER BY n DESC LIMIT ? OFFSET ?",
                base + [page_size, (page - 1) * page_size]).fetchall()
        return {"group_by": "fingerprint", "rows": [dict(r) for r in rows],
                "total": int(total_row["n"] or 0), "page": page,
                "page_size": page_size, "truncated": False}

    def error_fingerprint(self, fingerprint, ts_from, ts_to, level="ef",
                          origin="app", station_id=None, pkg="", kind="",
                          q=""):
        """一个指纹的下钻：会话列表 + 首条内容（栈只在这里取）。"""
        cond, extra = _error_where(level, origin, station_id, pkg, kind, q)
        cond = "(" + cond + ") AND e.fingerprint = ?"
        base = [ts_from, ts_to] + extra + [str(fingerprint or "")]
        with self.lock:
            head = self.db.execute(
                "SELECT e.fingerprint, MAX(e.level) AS level, "
                "MAX(e.origin) AS origin, MAX(e.tag) AS tag, "
                "MAX(e.message) AS message, MAX(e.stack) AS stack, "
                "CASE WHEN e.fingerprint LIKE 'crash:%' THEN 'crash' "
                "     WHEN e.fingerprint LIKE 'anr:%' THEN 'anr' "
                "     WHEN e.fingerprint LIKE 'exc:%' THEN 'exc' ELSE 'line' END AS kind "
                + _ERROR_JOIN + " WHERE " + cond, base).fetchone()
            rows = self.db.execute(
                "SELECT e.session_id, "
                "COALESCE(r.station_id, st.id, 0) AS station_id, "
                "COALESCE(NULLIF(e.pkg,''), s.pkg, '') AS pkg, "
                "MIN(e.ts) AS first_ts, MAX(e.ts) AS last_ts, "
                "SUM(e.count) AS n, MAX(r.id) AS run_id "
                + _ERROR_JOIN + " WHERE " + cond +
                " GROUP BY e.session_id ORDER BY last_ts DESC LIMIT 50",
                base).fetchall()
            names = {int(x["id"]): x["name"] for x in self.db.execute(
                "SELECT id, name FROM stations").fetchall()}
        sessions = []
        for r in rows:
            item = dict(r)
            item["station_name"] = names.get(int(r["station_id"] or 0), "")
            item["run_id"] = r["run_id"] or ""
            sessions.append(item)
        detail = dict(head) if head else {"fingerprint": fingerprint}
        detail["sessions"] = sessions
        return detail

    def error_pkgs(self, ts_from, ts_to):
        with self.lock:
            rows = self.db.execute(
                "SELECT COALESCE(NULLIF(e.pkg,''), s.pkg, '') AS pkg, "
                "SUM(e.count) AS n "
                "FROM errors e LEFT JOIN sessions s ON s.id = e.session_id "
                "WHERE e.ts >= ? AND e.ts < ? "
                "GROUP BY COALESCE(NULLIF(e.pkg,''), s.pkg, '') "
                "ORDER BY n DESC LIMIT 100", (ts_from, ts_to)).fetchall()
        return [{"pkg": r["pkg"] or "", "count": int(r["n"] or 0)} for r in rows]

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

    # ---- accounts (M1) -----------------------------------------------------
    def person_by_username(self, username):
        name = str(username or "").strip()
        if not name:
            return {}
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM persons WHERE username=? COLLATE NOCASE",
                (name,)).fetchone()
        return dict(row) if row else {}

    def username_taken(self, username, exclude_pid=0):
        row = self.person_by_username(username)
        return bool(row) and int(row["id"]) != int(exclude_pid or 0)

    def set_account(self, pid, fields):
        """Admin-side account write: password hash, role, must-change..."""
        allowed = {"username", "password_hash", "role", "must_change_password",
                   "password_updated_at", "session_version", "active",
                   "failed_logins", "locked_until"}
        return self._update("persons", pid, fields, allowed)

    def account_view(self, row):
        """Person row without secrets, plus derived display fields.

        Whitelist on purpose: account management only renders id/name/code/
        username/role/active plus the derived flags. Password hash, password
        timestamps, lock counters and session_version must never leave the
        server, not even to an admin session (nothing in the UI reads them).
        """
        row = dict(row)
        out = {k: row.get(k) for k in
               ("id", "name", "code", "username", "active")}
        out["role"] = row.get("role") or "tester"
        out["must_change_password"] = bool(row.get("must_change_password"))
        out["last_login_at"] = row.get("last_login_at") or 0
        out["has_account"] = bool(row.get("username"))
        out["locked"] = float(row.get("locked_until") or 0) > time.time()
        return out

    def list_accounts(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM persons ORDER BY active DESC, "
                "CASE role WHEN 'admin' THEN 0 WHEN 'lead' THEN 1 ELSE 2 END, "
                "name COLLATE NOCASE").fetchall()
        return [self.account_view(r) for r in rows]

    def note_login_result(self, pid, ok, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            if ok:
                self.db.execute(
                    "UPDATE persons SET last_login_at=?, failed_logins=0, "
                    "locked_until=0 WHERE id=?", (now, int(pid)))
            else:
                self.db.execute(
                    "UPDATE persons SET failed_logins=COALESCE(failed_logins,0)+1 "
                    "WHERE id=?", (int(pid),))
            self.db.commit()

    def bump_session_version(self, pid):
        with self.lock:
            self.db.execute(
                "UPDATE persons SET session_version=COALESCE(session_version,0)+1 "
                "WHERE id=?", (int(pid),))
            self.db.commit()

    def create_auth_session(self, token_hash, person_id, expires_at,
                            absolute_expires_at, client="web", user_agent="",
                            ip="", now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            self.db.execute(
                "INSERT INTO auth_sessions(token_hash,person_id,created_at,"
                "expires_at,absolute_expires_at,last_seen_at,client,user_agent,ip,"
                "revoked) VALUES(?,?,?,?,?,?,?,?,?,0)",
                (token_hash, int(person_id), now, float(expires_at),
                 float(absolute_expires_at), now, str(client or "web")[:16],
                 str(user_agent or "")[:300], str(ip or "")[:64]))
            self.db.commit()

    def auth_session(self, token_hash):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM auth_sessions WHERE token_hash=?",
                (token_hash,)).fetchone()
        return dict(row) if row else {}

    def touch_auth_session(self, token_hash, expires_at, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            self.db.execute(
                "UPDATE auth_sessions SET last_seen_at=?, expires_at=? "
                "WHERE token_hash=?", (now, float(expires_at), token_hash))
            self.db.commit()

    def revoke_auth_session(self, token_hash):
        with self.lock:
            self.db.execute("UPDATE auth_sessions SET revoked=1 WHERE token_hash=?",
                            (token_hash,))
            self.db.commit()

    def revoke_person_sessions(self, pid):
        with self.lock:
            self.db.execute(
                "UPDATE auth_sessions SET revoked=1 WHERE person_id=? AND revoked=0",
                (int(pid),))
            self.db.commit()

    def purge_auth_sessions(self, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            self.db.execute(
                "DELETE FROM auth_sessions WHERE absolute_expires_at < ? "
                "OR (revoked=1 AND last_seen_at < ?)",
                (now - 86400, now - 7 * 86400))
            self.db.commit()

    # ---- defects (M2) ------------------------------------------------------
    def _insert_bug_row(self, fields, actor_person_id, now):
        """Insert one bug + its creation event. Caller holds lock and tx."""
        data = {
            "title": str(fields.get("title") or "").strip()[:200],
            "description": str(fields.get("description") or "")[:8000],
            "severity": str(fields.get("severity") or "major"),
            "state": str(fields.get("state") or "pending"),
            "source": str(fields.get("source") or "manual"),
            "run_id": str(fields.get("run_id") or ""),
            "case_id": int(fields.get("case_id") or 0),
            "version_id": int(fields.get("version_id") or 0),
            "project_id": int(fields.get("project_id") or 0),
            "case_no_snapshot": str(fields.get("case_no_snapshot") or "")[:100],
            "case_title_snapshot": str(fields.get("case_title_snapshot") or "")[:200],
            "module_snapshot": str(fields.get("module_snapshot") or "")[:300],
            "reporter_person_id": int(fields.get("reporter_person_id")
                                      or actor_person_id or 0),
            "assignee_person_id": int(fields.get("assignee_person_id") or 0),
            "client_uid": str(fields.get("client_uid") or "")[:100],
            "resolution": str(fields.get("resolution") or "")[:2000],
            "probability": str(fields.get("probability") or "")[:16],
            "probability_detail": str(fields.get("probability_detail") or "")[:200],
            "environment": str(fields.get("environment") or "")[:500],
            "stage": str(fields.get("stage") or "pending_review"),
            "review_state": str(fields.get("review_state") or "pending"),
        }
        cur = self.db.execute(
            "INSERT INTO bugs(title,description,severity,state,source,run_id,"
            "case_id,version_id,project_id,case_no_snapshot,case_title_snapshot,"
            "module_snapshot,reporter_person_id,assignee_person_id,client_uid,"
            "resolution,probability,probability_detail,environment,"
            "created_at,updated_at,stage,stage_since,review_state) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (data["title"], data["description"], data["severity"], data["state"],
             data["source"], data["run_id"], data["case_id"], data["version_id"],
             data["project_id"], data["case_no_snapshot"],
             data["case_title_snapshot"], data["module_snapshot"],
             data["reporter_person_id"], data["assignee_person_id"],
             data["client_uid"], data["resolution"], data["probability"],
             data["probability_detail"], data["environment"], now, now,
             data["stage"], now, data["review_state"]))
        bug_id = int(cur.lastrowid)
        self.db.execute("UPDATE bugs SET bug_no=? WHERE id=?",
                        ("BUG-%06d" % bug_id, bug_id))
        self.db.execute(
            "INSERT INTO bug_events(bug_id,from_state,to_state,actor_person_id,"
            "comment,created_at,event_type,stage,ref_type,ref_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (bug_id, "", data["state"], int(actor_person_id or 0),
             "创建" if data["source"] == "manual" else "执行中发现", now,
             "submit", data["stage"], "", 0))
        return bug_id

    def create_bug(self, fields, actor_person_id=0, now=None):
        """Insert one bug and its first state event inside one transaction."""
        now = time.time() if now is None else float(now)
        with self.lock, self.db:
            bug_id = self._insert_bug_row(fields, actor_person_id, now)
        return self.get_bug(bug_id)

    def get_bug(self, bug_id, include_deleted=False):
        sql = ("SELECT b.*, COALESCE(v.name,'') AS version_name, "
               "COALESCE(c.name,'') AS customer_name FROM bugs b "
               "LEFT JOIN project_versions v ON v.id=b.version_id "
               "LEFT JOIN bug_customers c ON c.id=b.customer_id WHERE b.id=?")
        if not include_deleted:
            sql += " AND COALESCE(b.deleted_at,0)=0"
        with self.lock:
            row = self.db.execute(sql, (int(bug_id),)).fetchone()
        return dict(row) if row else {}

    def get_bug_by_no(self, bug_no):
        text = str(bug_no or "").strip().upper()
        if not text:
            return {}
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM bugs WHERE UPPER(bug_no)=? AND "
                "COALESCE(deleted_at,0)=0", (text,)).fetchone()
        return dict(row) if row else {}

    def list_bugs(self, state="", severity="", probability="", project_id=0,
                  version_id=0, case_id=0, run_id="", assignee_person_id=0,
                  reporter_person_id=0, source="", q="", person_id=0,
                  regression="", module="", stage="", customer_id=0,
                  batch_id=0, issue_no="", overdue=0, order="created",
                  limit=50, offset=0):
        where, args = ["COALESCE(b.deleted_at,0)=0"], []
        if state:
            where.append("b.state=?")
            args.append(state)
        if stage:
            where.append("b.stage=?")
            args.append(stage)
        if customer_id:
            where.append("COALESCE(lk.customer_id,0)=?")
            args.append(int(customer_id))
        if batch_id:
            where.append("EXISTS (SELECT 1 FROM bug_external_links bl "
                         "WHERE bl.bug_id=b.id AND bl.batch_id=?)")
            args.append(int(batch_id))
        if issue_no:
            where.append("COALESCE(lk.issue_no,'') LIKE ?")
            args.append("%" + issue_no + "%")
        if overdue:
            now = time.time()
            clauses = []
            for key, seconds in STAGE_OVERDUE_SECONDS.items():
                clauses.append("(b.stage=? AND ?-COALESCE(NULLIF(b.stage_since,0),"
                               "b.created_at)>?)")
                args.extend([key, now, seconds])
            where.append("(" + " OR ".join(clauses) + ")")
        if severity:
            where.append("b.severity=?")
            args.append(severity)
        if probability:
            where.append("b.probability=?")
            args.append(probability)
        if project_id:
            where.append("b.project_id=?")
            args.append(int(project_id))
        if version_id:
            where.append("b.version_id=?")
            args.append(int(version_id))
        if case_id:
            where.append("b.case_id=?")
            args.append(int(case_id))
        if run_id:
            where.append("b.run_id=?")
            args.append(run_id)
        if assignee_person_id:
            where.append("b.assignee_person_id=?")
            args.append(int(assignee_person_id))
        if reporter_person_id:
            where.append("b.reporter_person_id=?")
            args.append(int(reporter_person_id))
        if source:
            where.append("b.source=?")
            args.append(source)
        if person_id:
            # tester 的可见范围：自己提交 / 负责 / 被派过回归（含已完成）。
            where.append("(b.reporter_person_id=? OR b.assignee_person_id=? "
                         "OR EXISTS (SELECT 1 FROM assignments ra "
                         "WHERE ra.kind='regression' AND ra.bug_id=b.id "
                         "AND ra.person_id=?))")
            args.extend([int(person_id), int(person_id), int(person_id)])
        if module:
            # 模块快照形如「一级 / 二级 / 三级」；选中上级时把下级一并包含。
            where.append("(b.module_snapshot=? OR b.module_snapshot LIKE ?)")
            args.extend([module, module + " / %"])
        if q:
            needle = "%" + q.lower() + "%"
            where.append("(LOWER(b.title) LIKE ? OR LOWER(b.description) LIKE ? "
                         "OR LOWER(b.case_no_snapshot) LIKE ? OR LOWER(b.bug_no) LIKE ?)")
            args.extend([needle] * 4)
        if regression:
            # 回归状态筛选：unassigned / todo / doing / passed / failed
            if regression == "unassigned":
                where.append("NOT EXISTS (SELECT 1 FROM assignments a "
                             "WHERE a.kind='regression' AND a.bug_id=b.id "
                             "AND a.state IN (0,1))")
            elif regression in ("todo", "doing"):
                st = 0 if regression == "todo" else 1
                where.append("EXISTS (SELECT 1 FROM assignments a "
                             "WHERE a.kind='regression' AND a.bug_id=b.id "
                             "AND a.state=?)")
                args.append(st)
            elif regression in ("passed", "failed"):
                ev = "closed" if regression == "passed" else "fixing"
                where.append("b.state=? AND EXISTS (SELECT 1 FROM bug_events e "
                             "WHERE e.bug_id=b.id AND e.event_type='regression' "
                             "AND e.to_state=?)")
                args.extend([ev, ev])
        base = ("FROM bugs b LEFT JOIN persons rp ON rp.id=b.reporter_person_id "
                "LEFT JOIN persons ap ON ap.id=b.assignee_person_id "
                "LEFT JOIN project_versions v ON v.id=b.version_id "
                "LEFT JOIN bug_external_links lk ON lk.bug_id=b.id "
                "AND lk.state<>'superseded' "
                "LEFT JOIN bug_customers cu ON cu.id=lk.customer_id ")
        where_sql = " WHERE " + " AND ".join(where)
        order_sql = (" ORDER BY COALESCE(NULLIF(b.stage_since,0),b.created_at) ASC, "
                     "b.id DESC" if order == "stage"
                     else " ORDER BY b.created_at DESC, b.id DESC")
        with self.lock:
            rows = self.db.execute(
                "SELECT b.*, COALESCE(rp.name,'') AS reporter_name, "
                "COALESCE(ap.name,'') AS assignee_name, "
                "COALESCE(v.name,'') AS version_name, "
                "COALESCE(lk.issue_no,b.external_issue_no,'') AS issue_no, "
                "COALESCE(cu.name,'') AS customer_name, "
                "COALESCE(lk.batch_id,0) AS batch_id, "
                "COALESCE(lk.round_no,1) AS round_no " + base + where_sql +
                order_sql + " LIMIT ? OFFSET ?",
                args + [int(limit), int(offset)]).fetchall()
            total = self.db.execute("SELECT COUNT(*) " + base + where_sql,
                                    args).fetchone()[0]
        return [dict(r) for r in rows], int(total)

    def bug_modules(self, reporter_person_id=0, project_id=0, version_id=0):
        """我提交的缺陷里出现过的模块（module_snapshot 去重），供执行端筛选。"""
        where, args = ["COALESCE(deleted_at,0)=0", "module_snapshot<>''"], []
        if reporter_person_id:
            where.append("reporter_person_id=?")
            args.append(int(reporter_person_id))
        if project_id:
            where.append("project_id=?")
            args.append(int(project_id))
        if version_id:
            where.append("version_id=?")
            args.append(int(version_id))
        with self.lock:
            rows = self.db.execute(
                "SELECT module_snapshot FROM bugs WHERE " + " AND ".join(where) +
                " GROUP BY module_snapshot ORDER BY module_snapshot", args).fetchall()
        return [r[0] for r in rows]

    def update_bug(self, bug_id, fields):
        allowed = {"title", "description", "severity", "assignee_person_id",
                   "resolution", "probability", "probability_detail",
                   "environment", "version_id", "project_id"}
        sets, args = [], []
        for key, value in fields.items():
            if key in allowed:
                sets.append("%s=?" % key)
                args.append(value)
        if not sets:
            return False
        sets.append("updated_at=?")
        args.append(time.time())
        args.append(int(bug_id))
        with self.lock:
            self.db.execute("UPDATE bugs SET %s WHERE id=?" % ", ".join(sets), args)
            self.db.commit()
        return True

    def _add_bug_event_locked(self, bug_id, from_state, to_state, actor,
                              comment, now, event_type="state", run_id="",
                              stage="", ref_type="", ref_id=0):
        cur = self.db.execute(
            "INSERT INTO bug_events(bug_id,from_state,to_state,actor_person_id,"
            "comment,created_at,event_type,run_id,stage,ref_type,ref_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (int(bug_id), str(from_state or ""), str(to_state or ""),
             int(actor or 0), str(comment or "")[:2000], float(now),
             str(event_type or "state"), str(run_id or ""), str(stage or ""),
             str(ref_type or ""), int(ref_id or 0)))
        return int(cur.lastrowid)

    def _set_bug_stage_locked(self, row, stage, actor, note="",
                              event_type="stage", ref_type="", ref_id=0,
                              extra=None):
        """单写入口（调用方已持有 lock + 事务）：stage/state/时间线同事务。"""
        if stage not in BUG_STAGES:
            raise ValueError("stage_invalid")
        now = time.time()
        old_stage = str(row["stage"] or "")
        new_state = STAGE_STATE[stage]
        if old_stage == stage and not extra:
            return False
        sets = ["stage=?", "stage_since=?", "state=?", "updated_at=?",
                "closed_at=?"]
        args = [stage, now, new_state, now,
                now if stage == "closed" else 0]
        for key, value in (extra or {}).items():
            if key in ("review_state", "customer_id", "external_issue_no",
                       "external_status", "reopened_count", "severity",
                       "probability"):
                sets.append("%s=?" % key)
                args.append(value)
        args.append(int(row["id"]))
        self.db.execute("UPDATE bugs SET " + ", ".join(sets) + " WHERE id=?", args)
        self._add_bug_event_locked(
            row["id"], row["state"], new_state, actor, note, now, event_type,
            stage=stage, ref_type=ref_type, ref_id=ref_id)
        return True

    def set_bug_stage(self, bug_id, stage, actor_person_id=0, note="",
                      event_type="stage", ref_type="", ref_id=0, extra=None,
                      expected_updated_at=None):
        """唯一阶段写入入口（design §2.4/§3.5）。

        一个事务里同时改 bugs.stage / stage_since / state / closed_at 并写
        bug_events。重复点击幂等；expected_updated_at 不符时返回 conflict，
        供审核抽屉做并发保护。
        """
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM bugs WHERE id=?",
                                  (int(bug_id),)).fetchone()
            if not row:
                return {}
            if expected_updated_at not in (None, "") and \
                    abs(float(row["updated_at"] or 0) -
                        float(expected_updated_at or 0)) > 0.001:
                return {"conflict": True, "bug": dict(row)}
            changed = self._set_bug_stage_locked(
                row, stage, actor_person_id, note, event_type, ref_type, ref_id,
                extra=extra)
        return {"duplicate": not changed, "bug": self.get_bug(bug_id)}

    def change_bug_state(self, bug_id, to_state, actor_person_id, comment=""):
        """高级操作：老状态按钮统一映射到 stage，禁止直接 UPDATE state。"""
        row_stage = ""
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM bugs WHERE id=?",
                                  (int(bug_id),)).fetchone()
            if not row:
                return {}
            if row["state"] == to_state:
                return {"duplicate": True, "bug": dict(row)}
            row_stage = str(row["stage"] or "")
            if to_state == "pending":
                stage = "pending_review"
            elif to_state == "confirmed":
                stage = "to_send"
            elif to_state == "verifying":
                stage = "to_regress"
            elif to_state == "closed":
                stage = "closed"
            elif to_state == "rejected":
                stage = ("customer_rejected" if row_stage in
                         ("sent", "regress_failed", "customer_rejected")
                         else "review_rejected")
            elif to_state == "fixing":
                stage = ("regress_failed" if row_stage in
                         ("to_regress", "regressing", "regress_failed")
                         else "sent")
            else:
                stage = "pending_review"
            self._set_bug_stage_locked(
                row, stage, actor_person_id, comment, event_type="state")
        return {"duplicate": False, "bug": self.get_bug(bug_id)}

    def bug_events(self, bug_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT e.*, COALESCE(p.name,'') AS actor_name "
                "FROM bug_events e LEFT JOIN persons p ON p.id=e.actor_person_id "
                "WHERE e.bug_id=? ORDER BY e.created_at, e.id",
                (int(bug_id),)).fetchall()
        return [dict(r) for r in rows]

    def bug_stage_counts(self, project_id=0, version_id=0, person_id=0):
        where, args = ["COALESCE(deleted_at,0)=0"], []
        if project_id:
            where.append("project_id=?")
            args.append(int(project_id))
        if version_id:
            where.append("version_id=?")
            args.append(int(version_id))
        if person_id:
            where.append("(reporter_person_id=? OR assignee_person_id=? OR EXISTS "
                         "(SELECT 1 FROM assignments a WHERE a.kind='regression' "
                         "AND a.bug_id=bugs.id AND a.person_id=?))")
            args.extend([int(person_id), int(person_id), int(person_id)])
        with self.lock:
            rows = self.db.execute(
                "SELECT stage, COUNT(*) AS n FROM bugs WHERE " +
                " AND ".join(where) + " GROUP BY stage", args).fetchall()
        out = {key: 0 for key in BUG_STAGES}
        for row in rows:
            key = str(row["stage"] or "")
            if key in out:
                out[key] = int(row["n"])
        out["total"] = sum(out.values())
        return out

    # ---- customer reviews ---------------------------------------------------
    def add_bug_review(self, bug_id, reviewer_person_id, decision,
                       reason_code="", reason="", severity_before="",
                       severity_after="", now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO bug_reviews(bug_id,reviewer_person_id,decision,"
                "reason_code,reason,severity_before,severity_after,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (int(bug_id), int(reviewer_person_id or 0), str(decision),
                 str(reason_code or "")[:32], str(reason or "")[:2000],
                 str(severity_before or ""), str(severity_after or ""), now))
            self.db.commit()
            return int(cur.lastrowid)

    def bug_reviews(self, bug_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT r.*, COALESCE(p.name,'') AS reviewer_name "
                "FROM bug_reviews r LEFT JOIN persons p ON p.id=r.reviewer_person_id "
                "WHERE r.bug_id=? ORDER BY r.created_at, r.id",
                (int(bug_id),)).fetchall()
        return [dict(r) for r in rows]

    def review_bug(self, bug_id, reviewer_person_id, decision, reason_code="",
                   reason="", severity="", probability="",
                   expected_updated_at=None):
        """审核单条：审核记录 + 阶段推进 + 严重级修正，同一事务。"""
        now = time.time()
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM bugs WHERE id=?",
                                  (int(bug_id),)).fetchone()
            if not row:
                return {"error": "bug_not_found"}
            if str(row["stage"] or "") != "pending_review":
                return {"error": "not_reviewable", "bug": dict(row)}
            if expected_updated_at not in (None, "") and \
                    abs(float(row["updated_at"] or 0) -
                        float(expected_updated_at or 0)) > 0.001:
                return {"error": "not_reviewable", "bug": dict(row)}
            before = str(row["severity"] or "")
            after = severity or before
            cur = self.db.execute(
                "INSERT INTO bug_reviews(bug_id,reviewer_person_id,decision,"
                "reason_code,reason,severity_before,severity_after,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (int(bug_id), int(reviewer_person_id or 0), str(decision),
                 str(reason_code or "")[:32], str(reason or "")[:2000],
                 before, after, now))
            review_id = int(cur.lastrowid)
            extra = {"review_state": "approved" if decision == "approve"
                     else "rejected"}
            if severity:
                extra["severity"] = severity
            if probability:
                extra["probability"] = probability
            self._set_bug_stage_locked(
                row, "to_send" if decision == "approve" else "review_rejected",
                reviewer_person_id, reason,
                event_type="review", ref_type="review", ref_id=review_id,
                extra=extra)
        return {"ok": True, "bug": self.get_bug(bug_id), "review_id": review_id}

    # ---- customer registry --------------------------------------------------
    def list_bug_customers(self, active_only=False):
        sql = "SELECT * FROM bug_customers"
        args = []
        if active_only:
            sql += " WHERE active=1"
        sql += " ORDER BY active DESC, name"
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def get_bug_customer(self, cid):
        with self.lock:
            row = self.db.execute("SELECT * FROM bug_customers WHERE id=?",
                                  (int(cid),)).fetchone()
        return dict(row) if row else {}

    def create_bug_customer(self, fields):
        now = time.time()
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO bug_customers(name,code,project_id,active,note,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (str(fields.get("name") or "")[:120],
                 str(fields.get("code") or "")[:32],
                 int(fields.get("project_id") or 0),
                 int(fields.get("active", 1)), str(fields.get("note") or "")[:500],
                 now, now))
            self.db.commit()
            return self.get_bug_customer(int(cur.lastrowid))

    def update_bug_customer(self, cid, fields):
        allowed = {"name", "code", "project_id", "active", "note"}
        sets, args = [], []
        for key, value in fields.items():
            if key in allowed:
                sets.append("%s=?" % key)
                args.append(value)
        if not sets:
            return self.get_bug_customer(cid)
        sets.append("updated_at=?")
        args.extend([time.time(), int(cid)])
        with self.lock:
            self.db.execute("UPDATE bug_customers SET " + ", ".join(sets) +
                            " WHERE id=?", args)
            self.db.commit()
        return self.get_bug_customer(cid)

    # ---- external batches / links ------------------------------------------
    def _next_batch_no_locked(self, now):
        day = time.strftime("%Y%m%d", time.localtime(now))
        prefix = "SND-%s-" % day
        rows = self.db.execute(
            "SELECT batch_no FROM bug_external_batches WHERE batch_no LIKE ?",
            (prefix + "%",)).fetchall()
        top = 0
        for row in rows:
            try:
                top = max(top, int(str(row["batch_no"]).rsplit("-", 1)[1]))
            except (ValueError, IndexError):
                continue
        return prefix + "%02d" % (top + 1)

    def create_bug_batch(self, customer_id, bug_ids, project_id=0, version_id=0,
                         actor=0, note=""):
        ids = sorted({int(x) for x in (bug_ids or []) if int(x) > 0})
        if not ids:
            raise ValueError("batch_empty")
        now = time.time()
        with self.lock, self.db:
            customer = self.db.execute(
                "SELECT * FROM bug_customers WHERE id=? AND active=1",
                (int(customer_id),)).fetchone()
            if not customer:
                raise ValueError("customer_not_found")
            marks = ",".join("?" * len(ids))
            rows = self.db.execute(
                "SELECT * FROM bugs WHERE id IN (%s) AND COALESCE(deleted_at,0)=0"
                % marks, ids).fetchall()
            if len(rows) != len(ids):
                raise ValueError("bug_not_found")
            for row in rows:
                stage = str(row["stage"] or "")
                if stage not in ("to_send", "regress_failed"):
                    raise ValueError("stage_transition_invalid:%d" % int(row["id"]))
                active = self.db.execute(
                    "SELECT * FROM bug_external_links WHERE bug_id=? "
                    "AND state<>'superseded' ORDER BY id DESC LIMIT 1",
                    (int(row["id"]),)).fetchone()
                if active and stage != "regress_failed":
                    raise ValueError("bug_link_exists:%d" % int(row["id"]))
            batch_no = self._next_batch_no_locked(now)
            cur = self.db.execute(
                "INSERT INTO bug_external_batches(batch_no,customer_id,project_id,"
                "version_id,state,format,item_count,note,created_at,updated_at) "
                "VALUES(?,?,?,?,'draft','xlsx',?,?,?,?)",
                (batch_no, int(customer_id), int(project_id or 0),
                 int(version_id or 0), len(ids), str(note or "")[:500], now, now))
            batch_id = int(cur.lastrowid)
            for row in rows:
                bug_id = int(row["id"])
                active = self.db.execute(
                    "SELECT * FROM bug_external_links WHERE bug_id=? "
                    "AND state<>'superseded' ORDER BY id DESC LIMIT 1",
                    (bug_id,)).fetchone()
                round_no = 1
                if active:
                    self.db.execute(
                        "UPDATE bug_external_links SET state='superseded', "
                        "note=?, updated_at=? WHERE id=?",
                        ("回归不通过重送" if row["stage"] == "regress_failed"
                         else "被新批次替代", now, int(active["id"])))
                    top = self.db.execute(
                        "SELECT COALESCE(MAX(round_no),0) FROM bug_external_links "
                        "WHERE bug_id=?", (bug_id,)).fetchone()[0]
                    round_no = int(top or 0) + 1
                self.db.execute(
                    "INSERT INTO bug_external_links(bug_id,batch_id,customer_id,"
                    "issue_no,state,round_no,note,created_at,updated_at) "
                    "VALUES(?,?,?,'','pending',?,'',?,?)",
                    (bug_id, batch_id, int(customer_id), round_no, now, now))
                self.db.execute(
                    "UPDATE bugs SET customer_id=?, external_issue_no='', "
                    "external_status='', updated_at=? WHERE id=?",
                    (int(customer_id), now, bug_id))
            return self.get_bug_batch(batch_id)

    def get_bug_batch(self, bid):
        with self.lock:
            row = self.db.execute(
                "SELECT b.*, COALESCE(c.name,'') AS customer_name, "
                "COALESCE(c.code,'') AS customer_code, "
                "COALESCE(v.name,'') AS version_name, "
                "COALESCE(p.name,'') AS exporter_name "
                "FROM bug_external_batches b "
                "LEFT JOIN bug_customers c ON c.id=b.customer_id "
                "LEFT JOIN project_versions v ON v.id=b.version_id "
                "LEFT JOIN persons p ON p.id=b.exported_by WHERE b.id=?",
                (int(bid),)).fetchone()
        return dict(row) if row else {}

    def list_bug_batches(self, customer_id=0, state="", limit=50, offset=0):
        where, args = ["1=1"], []
        if customer_id:
            where.append("b.customer_id=?")
            args.append(int(customer_id))
        if state:
            where.append("b.state=?")
            args.append(state)
        where_sql = " WHERE " + " AND ".join(where)
        base = ("FROM bug_external_batches b "
                "LEFT JOIN bug_customers c ON c.id=b.customer_id "
                "LEFT JOIN project_versions v ON v.id=b.version_id "
                "LEFT JOIN persons p ON p.id=b.exported_by ")
        with self.lock:
            rows = self.db.execute(
                "SELECT b.*, COALESCE(c.name,'') AS customer_name, "
                "COALESCE(c.code,'') AS customer_code, "
                "COALESCE(v.name,'') AS version_name, "
                "COALESCE(p.name,'') AS exporter_name " + base + where_sql +
                " ORDER BY b.id DESC LIMIT ? OFFSET ?",
                args + [int(limit), int(offset)]).fetchall()
            total = self.db.execute("SELECT COUNT(*) " + base + where_sql,
                                    args).fetchone()[0]
        return [dict(r) for r in rows], int(total)

    def bug_batch_items(self, bid):
        with self.lock:
            rows = self.db.execute(
                "SELECT l.*, b.bug_no, b.title AS bug_title, b.stage AS bug_stage, "
                "b.severity AS bug_severity, b.description AS bug_description, "
                "b.environment AS bug_environment, "
                "b.module_snapshot AS bug_module, b.project_id AS bug_project_id, "
                "b.version_id AS bug_version_id, "
                "b.case_id AS bug_case_id, b.reporter_person_id, "
                "b.created_at AS bug_created_at, "
                "COALESCE(rp.name,'') AS reporter_name, "
                "COALESCE(v.name,'') AS version_name, "
                "COALESCE(c.name,'') AS customer_name "
                "FROM bug_external_links l JOIN bugs b ON b.id=l.bug_id "
                "LEFT JOIN persons rp ON rp.id=b.reporter_person_id "
                "LEFT JOIN project_versions v ON v.id=b.version_id "
                "LEFT JOIN bug_customers c ON c.id=l.customer_id "
                "WHERE l.batch_id=? ORDER BY l.id", (int(bid),)).fetchall()
        return [dict(r) for r in rows]

    def bug_links(self, bug_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT l.*, COALESCE(c.name,'') AS customer_name, "
                "COALESCE(bt.batch_no,'') AS batch_no "
                "FROM bug_external_links l "
                "LEFT JOIN bug_customers c ON c.id=l.customer_id "
                "LEFT JOIN bug_external_batches bt ON bt.id=l.batch_id "
                "WHERE l.bug_id=? ORDER BY l.round_no DESC, l.id DESC",
                (int(bug_id),)).fetchall()
        return [dict(r) for r in rows]

    def active_bug_link(self, bug_id):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM bug_external_links WHERE bug_id=? "
                "AND state<>'superseded' ORDER BY id DESC LIMIT 1",
                (int(bug_id),)).fetchone()
        return dict(row) if row else {}

    def batch_set_exported(self, bid, actor=0, file_name=""):
        now = time.time()
        with self.lock:
            self.db.execute(
                "UPDATE bug_external_batches SET exported_by=?, exported_at=?, "
                "file_name=?, updated_at=? WHERE id=?",
                (int(actor or 0), now, str(file_name or "")[:300], now, int(bid)))
            self.db.commit()
        return self.get_bug_batch(bid)

    def batch_submit(self, bid, actor=0):
        now = time.time()
        with self.lock, self.db:
            batch = self.db.execute("SELECT * FROM bug_external_batches WHERE id=?",
                                    (int(bid),)).fetchone()
            if not batch:
                raise ValueError("batch_not_found")
            if batch["state"] == "cancelled":
                raise ValueError("batch_not_editable")
            if not float(batch["exported_at"] or 0):
                raise ValueError("batch_not_exported")
            links = self.db.execute(
                "SELECT * FROM bug_external_links WHERE batch_id=? "
                "AND state<>'superseded'", (int(bid),)).fetchall()
            if not links:
                raise ValueError("batch_empty")
            for link in links:
                bug = self.db.execute("SELECT * FROM bugs WHERE id=?",
                                      (int(link["bug_id"]),)).fetchone()
                if not bug:
                    continue
                if link["state"] in ("fixed", "rejected"):
                    continue
                stage = str(bug["stage"] or "")
                if stage in ("to_send", "regress_failed"):
                    self._set_bug_stage_locked(
                        bug, "sent", actor, "批次 %s 已送出" % batch["batch_no"],
                        event_type="external", ref_type="batch",
                        ref_id=int(bid),
                        extra={"customer_id": int(batch["customer_id"]),
                               "external_status": "sent"})
                elif stage != "sent":
                    raise ValueError("stage_transition_invalid:%d" % int(bug["id"]))
                self.db.execute(
                    "UPDATE bug_external_links SET state='sent', sent_at=?, "
                    "updated_at=? WHERE id=?", (now, now, int(link["id"])))
            filled = self.db.execute(
                "SELECT COUNT(*) FROM bug_external_links WHERE batch_id=? "
                "AND state<>'superseded' AND issue_no<>''", (int(bid),)).fetchone()[0]
            self.db.execute(
                "UPDATE bug_external_batches SET state='sent', sent_at=?, "
                "filled_count=?, updated_at=? WHERE id=?",
                (now, int(filled), now, int(bid)))
        return self.get_bug_batch(bid)

    def batch_cancel(self, bid, actor=0, reason=""):
        now = time.time()
        with self.lock, self.db:
            batch = self.db.execute("SELECT * FROM bug_external_batches WHERE id=?",
                                    (int(bid),)).fetchone()
            if not batch:
                raise ValueError("batch_not_found")
            if batch["state"] == "cancelled":
                return self.get_bug_batch(bid)
            links = self.db.execute(
                "SELECT * FROM bug_external_links WHERE batch_id=? "
                "AND state<>'superseded'", (int(bid),)).fetchall()
            for link in links:
                if link["issue_no"] or link["state"] in ("fixed", "rejected"):
                    # 已回填 / 已推进的缺陷不受批次作废影响（design §5.2）。
                    continue
                bug = self.db.execute("SELECT * FROM bugs WHERE id=?",
                                      (int(link["bug_id"]),)).fetchone()
                if bug and bug["stage"] in ("to_send", "sent"):
                    self._set_bug_stage_locked(
                        bug, "to_send", actor,
                        "批次 %s 作废：%s" % (batch["batch_no"], reason or ""),
                        event_type="cancel", ref_type="batch", ref_id=int(bid),
                        extra={"external_issue_no": "", "external_status": ""})
                self.db.execute(
                    "UPDATE bug_external_links SET state='superseded', note=?, "
                    "updated_at=? WHERE id=?",
                    ("批次作废", now, int(link["id"])))
            self.db.execute(
                "UPDATE bug_external_batches SET state='cancelled', updated_at=?, "
                "note=CASE WHEN note='' THEN ? ELSE note END WHERE id=?",
                (now, str(reason or "")[:500], int(bid)))
        return self.get_bug_batch(bid)

    def _refresh_batch_state_locked(self, batch_id, now=None):
        """按批次内客户单状态刷新 partial/done 与 filled_count。"""
        if not batch_id:
            return
        now = time.time() if now is None else now
        rows = self.db.execute(
            "SELECT issue_no, state FROM bug_external_links "
            "WHERE batch_id=? AND state<>'superseded'", (int(batch_id),)).fetchall()
        if not rows:
            return
        filled = sum(1 for r in rows if r["issue_no"])
        closed = all(r["state"] in ("fixed", "rejected") for r in rows)
        batch = self.db.execute(
            "SELECT state FROM bug_external_batches WHERE id=?",
            (int(batch_id),)).fetchone()
        if not batch or batch["state"] == "cancelled":
            return
        state = "done" if closed else ("partial" if filled else "sent")
        self.db.execute(
            "UPDATE bug_external_batches SET state=?, filled_count=?, "
            "updated_at=? WHERE id=?", (state, filled, now, int(batch_id)))

    def set_bug_external(self, bug_id, issue_no="", status="", note="",
                         customer_id=0, batch_id=0, replace=False,
                         no_issue=False, actor=0):
        """回填客户单号 / 客户状态（design §5.3）。

        返回 {"ok": True, "bug", "link"}；校验失败返回 {"error": code}，由
        接口层翻译成 400/409，不在这里抛 HTTP 语义。
        """
        now = time.time()
        issue_no = str(issue_no or "").strip().replace("\n", " ")[:64]
        status = str(status or "")
        note = str(note or "")[:2000]
        with self.lock, self.db:
            bug = self.db.execute("SELECT * FROM bugs WHERE id=?",
                                  (int(bug_id),)).fetchone()
            if not bug:
                return {"error": "bug_not_found"}
            stage = str(bug["stage"] or "")
            if stage not in ("to_send", "sent", "regress_failed"):
                return {"error": "stage_transition_invalid"}
            if status not in ("", "sent", "fixed", "rejected"):
                return {"error": "status_invalid"}
            if status == "rejected" and not note.strip():
                return {"error": "reason_required"}
            if status == "rejected" and stage != "sent":
                # 客户拒绝只能发生在「客户修复中」之后（design §5.3）。
                return {"error": "stage_transition_invalid"}
            if status == "fixed" and not issue_no and not no_issue:
                return {"error": "issue_no_required"}
            if no_issue and not note.strip():
                return {"error": "note_required"}
            if not issue_no and not status:
                return {"error": "issue_no_required"}
            if issue_no and ("\n" in issue_no or "\r" in issue_no):
                return {"error": "issue_no_invalid"}
            active = self.db.execute(
                "SELECT * FROM bug_external_links WHERE bug_id=? "
                "AND state<>'superseded' ORDER BY id DESC LIMIT 1",
                (int(bug_id),)).fetchone()
            cid = int(customer_id or bug["customer_id"] or
                      (active["customer_id"] if active else 0) or 0)
            if not cid:
                return {"error": "customer_required"}
            customer = self.db.execute(
                "SELECT * FROM bug_customers WHERE id=?", (cid,)).fetchone()
            if not customer:
                return {"error": "customer_not_found"}
            link_state = ("fixed" if status == "fixed"
                          else "rejected" if status == "rejected" else "sent")
            link_note = note
            if no_issue:
                link_note = ("无单号线下修复 " + note).strip()
            if active and issue_no and active["issue_no"] \
                    and active["issue_no"] != issue_no:
                if not replace:
                    other = self.db.execute(
                        "SELECT bug_no FROM bugs WHERE id=?",
                        (int(active["bug_id"]),)).fetchone()
                    return {"error": "bug_link_exists",
                            "message": "该缺陷已有客户单 %s，请先作废/修正原单"
                                       % active["issue_no"],
                            "bug_no": other["bug_no"] if other else ""}
                self.db.execute(
                    "UPDATE bug_external_links SET state='superseded', note=?, "
                    "updated_at=? WHERE id=?",
                    ("被新单号替代", now, int(active["id"])))
                active = None
            if active:
                # 同一单号重复回填幂等；无单号补录也复用当前 link。
                try:
                    self.db.execute(
                        "UPDATE bug_external_links SET issue_no=?, state=?, "
                        "customer_status=?, customer_status_at=?, note=?, "
                        "updated_at=? WHERE id=?",
                        (issue_no or active["issue_no"], link_state,
                         status or active["customer_status"] or "",
                         now, link_note, now, int(active["id"])))
                except sqlite3.IntegrityError:
                    self.db.rollback()
                    return {"error": "issue_no_conflict"}
                link_id = int(active["id"])
            else:
                top = self.db.execute(
                    "SELECT COALESCE(MAX(round_no),0) FROM bug_external_links "
                    "WHERE bug_id=?", (int(bug_id),)).fetchone()[0]
                try:
                    cur = self.db.execute(
                        "INSERT INTO bug_external_links(bug_id,batch_id,"
                        "customer_id,issue_no,state,round_no,sent_at,"
                        "customer_status,customer_status_at,note,created_at,"
                        "updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (int(bug_id), int(batch_id or 0), cid, issue_no,
                         link_state, int(top or 0) + 1, now,
                         status or "sent", now, link_note, now, now))
                except sqlite3.IntegrityError:
                    self.db.rollback()
                    return {"error": "issue_no_conflict"}
                link_id = int(cur.lastrowid)
            target_stage = ("to_regress" if status == "fixed"
                            else "customer_rejected" if status == "rejected"
                            else "sent")
            extra = {"customer_id": cid,
                     "external_issue_no": issue_no or
                     (active["issue_no"] if active else ""),
                     "external_status": link_state}
            comment = note or ("回填单号 %s" % issue_no if issue_no
                               else "更新客户状态 %s" % link_state)
            if stage != target_stage:
                self._set_bug_stage_locked(
                    bug, target_stage, actor, comment, event_type="external",
                    ref_type="link", ref_id=link_id, extra=extra)
            else:
                self.db.execute(
                    "UPDATE bugs SET customer_id=?, external_issue_no=?, "
                    "external_status=?, updated_at=? WHERE id=?",
                    (cid, extra["external_issue_no"], link_state, now,
                     int(bug_id)))
                self._add_bug_event_locked(
                    bug_id, bug["state"], bug["state"], actor, comment, now,
                    "external", stage=stage, ref_type="link", ref_id=link_id)
            link = self.db.execute(
                "SELECT * FROM bug_external_links WHERE id=?",
                (link_id,)).fetchone()
            self._refresh_batch_state_locked(
                int(link["batch_id"] or batch_id or 0), now)
        return {"ok": True, "bug": self.get_bug(bug_id), "link": dict(link)}

    def bug_flow_metrics(self, project_id=0, version_id=0, date_from=None,
                         date_to=None):
        """缺陷流转指标（design §7.1）；历史缺口不补假数据，null 表示无样本。"""
        cutoff = 0.0
        with self.lock:
            row = self.db.execute("SELECT value FROM app_meta WHERE key=?",
                                  (BUG_FLOW_CUTOFF_KEY,)).fetchone()
            if row:
                try:
                    cutoff = float(row["value"])
                except (TypeError, ValueError):
                    cutoff = 0.0
        where = ["COALESCE(b.deleted_at,0)=0", "b.created_at>=?"]
        args = [max(cutoff, float(date_from or 0))]
        if project_id:
            where.append("b.project_id=?")
            args.append(int(project_id))
        if version_id:
            where.append("b.version_id=?")
            args.append(int(version_id))
        if date_to is not None:
            where.append("b.created_at<?")
            args.append(float(date_to))
        where_sql = " AND ".join(where)

        def avg(values):
            values = [float(v) for v in values if v not in (None, "")]
            return sum(values) / len(values) if values else None

        with self.lock:
            rows = self.db.execute(
                "SELECT b.id, b.stage, b.created_at, b.stage_since, "
                "b.external_status, "
                "(SELECT MIN(r.created_at) FROM bug_reviews r WHERE r.bug_id=b.id) "
                "AS first_review, "
                "(SELECT MIN(r.created_at) FROM bug_reviews r WHERE r.bug_id=b.id "
                " AND r.decision='approve') AS first_approve, "
                "(SELECT r.decision FROM bug_reviews r WHERE r.bug_id=b.id "
                " ORDER BY r.created_at, r.id LIMIT 1) AS first_decision, "
                "(SELECT MIN(l.sent_at) FROM bug_external_links l "
                " WHERE l.bug_id=b.id AND l.sent_at>0) AS first_sent, "
                "(SELECT MIN(l.customer_status_at) FROM bug_external_links l "
                " WHERE l.bug_id=b.id AND l.state='fixed') AS first_fixed, "
                "(SELECT COUNT(*) FROM bug_external_links l "
                " WHERE l.bug_id=b.id) AS link_count, "
                "(SELECT COALESCE(MAX(l.round_no),0) FROM bug_external_links l "
                " WHERE l.bug_id=b.id) AS max_round "
                "FROM bugs b WHERE " + where_sql, args).fetchall()
        pending = sum(1 for r in rows if r["stage"] == "pending_review")
        review_secs = [r["first_review"] - r["created_at"] for r in rows
                       if r["first_review"] and r["created_at"]]
        send_secs = [r["first_sent"] - r["first_approve"] for r in rows
                     if r["first_sent"] and r["first_approve"]]
        fix_secs = [r["first_fixed"] - r["first_sent"] for r in rows
                    if r["first_fixed"] and r["first_sent"]]
        reviewed = [r for r in rows if r["first_decision"]]
        first_pass = sum(1 for r in reviewed if r["first_decision"] == "approve")
        with_links = [r for r in rows if int(r["link_count"] or 0)]
        resend = sum(1 for r in with_links if int(r["link_count"] or 0) >= 2)
        rounds = [int(r["max_round"] or 0) for r in with_links]
        now = time.time()
        overdue = 0
        for r in rows:
            limit = STAGE_OVERDUE_SECONDS.get(str(r["stage"] or ""))
            since = float(r["stage_since"] or r["created_at"] or 0)
            if limit and since and now - since > limit:
                overdue += 1
        start = max(cutoff, float(date_from or 0))
        reg_where = ["e.event_type='regression'", "e.created_at>=?",
                     "b.created_at>=?"]
        reg_args = [start, start]
        if project_id:
            reg_where.append("b.project_id=?")
            reg_args.append(int(project_id))
        if version_id:
            reg_where.append("b.version_id=?")
            reg_args.append(int(version_id))
        with self.lock:
            reg_rows = self.db.execute(
                "SELECT e.to_state, COUNT(*) AS n FROM bug_events e "
                "JOIN bugs b ON b.id=e.bug_id WHERE " +
                " AND ".join(reg_where) + " GROUP BY e.to_state",
                reg_args).fetchall()
        pass_n = sum(int(r["n"]) for r in reg_rows if r["to_state"] == "closed")
        fail_n = sum(int(r["n"]) for r in reg_rows if r["to_state"] == "fixing")
        total_reg = pass_n + fail_n
        by_customer = []
        with self.lock:
            cust_rows = self.db.execute(
                "SELECT l.customer_id, COALESCE(c.name,'') AS customer_name, "
                "COUNT(*) AS sent, "
                "SUM(CASE WHEN l.state='fixed' THEN 1 ELSE 0 END) AS fixed, "
                "SUM(CASE WHEN l.state='rejected' THEN 1 ELSE 0 END) AS rejected "
                "FROM bug_external_links l LEFT JOIN bug_customers c "
                "ON c.id=l.customer_id WHERE l.batch_id>0 AND l.sent_at>0 "
                "AND l.created_at>=? GROUP BY l.customer_id",
                (max(cutoff, float(date_from or 0)),)).fetchall()
        for c in cust_rows:
            by_customer.append({
                "customer_id": int(c["customer_id"] or 0),
                "customer_name": c["customer_name"] or "未指定客户",
                "sent": int(c["sent"] or 0), "fixed": int(c["fixed"] or 0),
                "rejected": int(c["rejected"] or 0),
            })
        return {
            "cutoff": cutoff,
            "total": len(rows),
            "pending_review": pending,
            "overdue": overdue,
            "avg_review_hours": (avg(review_secs) / 3600) if review_secs else None,
            "avg_send_hours": (avg(send_secs) / 3600) if send_secs else None,
            "avg_fix_hours": (avg(fix_secs) / 3600) if fix_secs else None,
            "first_review_pass_rate": (first_pass / len(reviewed))
            if reviewed else None,
            "regression_pass_rate": (pass_n / total_reg) if total_reg else None,
            "regression_pass": pass_n,
            "regression_fail": fail_n,
            "resend_rate": (resend / len(with_links)) if with_links else None,
            "avg_rounds": avg(rounds),
            "customer_reject_rate": (
                sum(c["rejected"] for c in by_customer) /
                max(1, sum(c["sent"] for c in by_customer)))
            if by_customer else None,
            "by_customer": by_customer,
        }

    def bugs_for_run(self, run_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM bugs WHERE run_id=? AND COALESCE(deleted_at,0)=0 "
                "ORDER BY id", (str(run_id),)).fetchall()
        return [dict(r) for r in rows]

    def bug_counts_by_run(self, run_ids):
        ids = [str(r) for r in (run_ids or []) if r]
        if not ids:
            return {}
        with self.lock:
            rows = self.db.execute(
                "SELECT run_id, COUNT(*) AS n FROM bugs WHERE run_id IN (%s) "
                "AND COALESCE(deleted_at,0)=0 GROUP BY run_id"
                % ",".join("?" * len(ids)), ids).fetchall()
        return {r["run_id"]: int(r["n"]) for r in rows}

    def count_bugs(self, project_id=0, version_id=0, date_from=None, date_to=None,
                   source=""):
        where, args = ["COALESCE(deleted_at,0)=0"], []
        if project_id:
            where.append("project_id=?")
            args.append(int(project_id))
        if version_id:
            where.append("version_id=?")
            args.append(int(version_id))
        if source:
            where.append("source=?")
            args.append(source)
        if date_from is not None:
            where.append("created_at>=?")
            args.append(float(date_from))
        if date_to is not None:
            where.append("created_at<?")
            args.append(float(date_to))
        with self.lock:
            row = self.db.execute("SELECT COUNT(*) FROM bugs WHERE " +
                                  " AND ".join(where), args).fetchone()
        return int(row[0])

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
        return self._update("stations", sid, fields,
                            {"name", "device", "agent_id", "status", "lock_note"})

    def set_station_status(self, sid, status, note=""):
        """维修保留：LOCKED 时禁止建会话，看板灰蓝显示。"""
        return self.update_station(sid, {"status": str(status or "NORMAL")[:16],
                                         "lock_note": str(note or "")[:200]})

    def fill_station_device(self, sid, device):
        """Auto-bind the reported adb serial when the station still carries the
        placeholder it was created with (工位账号一步建位，等采集端 hello 回填).

        False when the placeholder is gone (already filled / manual bind) or the
        serial is already owned by another station (UNIQUE device).
        """
        if not sid or not device:
            return False
        with self.lock:
            row = self.db.execute("SELECT device FROM stations WHERE id=?",
                                  (int(sid),)).fetchone()
            if not row or not str(row["device"] or "").startswith("unbound-"):
                return False
            try:
                cur = self.db.execute(
                    "UPDATE stations SET device=? WHERE id=?",
                    (str(device)[:120], int(sid)))
                self.db.commit()
                return cur.rowcount > 0
            except sqlite3.IntegrityError:
                self.db.rollback()
                return False

    def station_by_device(self, device):
        with self.lock:
            row = self.db.execute("SELECT * FROM stations WHERE device=?",
                                  (device,)).fetchone()
        return dict(row) if row else {}

    def station_by_name(self, name):
        """工位名唯一：分配用例时靠名字认工位，重名会直接分错人。"""
        with self.lock:
            row = self.db.execute("SELECT * FROM stations WHERE name=?",
                                  (str(name or ""),)).fetchone()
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

    # ---- 工位会话 (V1 §4) ---------------------------------------------------
    # 归属唯一依据：workstation_sessions 里 open_flag=1 的那条。状态枚举
    # ACTIVE/UNVERIFIED/OFFLINE/STALE/CLOSED；CLOSED 是终态，open_flag 置 NULL
    # 让两个唯一索引放行下一条。
    WS_STATES = ("ACTIVE", "UNVERIFIED", "OFFLINE", "STALE", "CLOSED")
    WS_OPEN_STATES = ("ACTIVE", "UNVERIFIED", "OFFLINE")
    WS_UPDATE_FIELDS = {"station_name", "user_name", "team_name", "exec_device_id",
                        "agent_device_id", "agent_bound_at", "state", "agent_online",
                        "task_running", "exec_heartbeat_at", "agent_heartbeat_at",
                        "offline_since", "data_quality", "version"}

    def create_workstation_session(self, station_id, station_name, user_id,
                                   user_name, exec_device_id="",
                                   state="ACTIVE", now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO workstation_sessions(station_id,station_name,user_id,"
                "user_name,exec_device_id,state,open_flag,started_at,"
                "exec_heartbeat_at,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,1,?,?,?,?)",
                (int(station_id), str(station_name or "")[:60], int(user_id),
                 str(user_name or "")[:60], str(exec_device_id or "")[:120],
                 state, now, now, now, now))
            self.db.commit()
            sid = int(cur.lastrowid or 0)
        self.add_ws_event(sid, station_id, "建立会话", user_id, "", now)
        return sid

    def get_workstation_session(self, session_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM workstation_sessions WHERE id=?",
                                  (int(session_id),)).fetchone()
        return dict(row) if row else {}

    def open_workstation_session(self, station_id):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM workstation_sessions WHERE station_id=? AND open_flag=1",
                (int(station_id),)).fetchone()
        return dict(row) if row else {}

    def open_workstation_session_for_user(self, user_id):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM workstation_sessions WHERE user_id=? AND open_flag=1 "
                "ORDER BY id DESC", (int(user_id),)).fetchone()
        return dict(row) if row else {}

    def open_workstation_sessions(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM workstation_sessions WHERE open_flag=1 "
                "ORDER BY station_id").fetchall()
        return [dict(r) for r in rows]

    def open_sessions_by_station(self):
        return {int(r["station_id"]): r for r in self.open_workstation_sessions()}

    def user_sessions(self, user_id, limit=20):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM workstation_sessions WHERE user_id=? "
                "ORDER BY id DESC LIMIT ?", (int(user_id), int(limit))).fetchall()
        return [dict(r) for r in rows]

    def station_sessions(self, station_id, limit=20):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM workstation_sessions WHERE station_id=? "
                "ORDER BY id DESC LIMIT ?", (int(station_id), int(limit))).fetchall()
        return [dict(r) for r in rows]

    def update_workstation_session(self, session_id, fields):
        cols = {k: v for k, v in (fields or {}).items()
                if k in self.WS_UPDATE_FIELDS}
        if not cols:
            return False
        cols["updated_at"] = time.time()
        cols["version"] = int(cols.get("version") or 0)
        sets = ", ".join("%s=?" % k for k in cols)
        args = list(cols.values()) + [int(session_id)]
        with self.lock:
            cur = self.db.execute(
                "UPDATE workstation_sessions SET %s WHERE id=?" % sets, args)
            self.db.commit()
            return cur.rowcount > 0

    def touch_ws_exec_heartbeat(self, session_id, now=None, task_running=None,
                                state=None, clear_offline=False):
        """执行端心跳：时间只前进（乱序到达取较大值）。"""
        now = time.time() if now is None else float(now)
        sets = ["exec_heartbeat_at=MAX(exec_heartbeat_at,?)", "updated_at=?",
                "version=version+1"]
        args = [now, now]
        if task_running is not None:
            sets.append("task_running=?")
            args.append(1 if task_running else 0)
        if state:
            sets.append("state=?")
            args.append(state)
        if clear_offline:
            sets.append("offline_since=0")
        args.append(int(session_id))
        with self.lock:
            cur = self.db.execute(
                "UPDATE workstation_sessions SET %s WHERE id=? AND open_flag=1"
                % ", ".join(sets), args)
            self.db.commit()
            return cur.rowcount > 0

    def touch_ws_agent_heartbeat(self, session_id, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            self.db.execute(
                "UPDATE workstation_sessions SET agent_heartbeat_at=MAX("
                "agent_heartbeat_at,?), agent_online=1, updated_at=? "
                "WHERE id=? AND open_flag=1", (now, now, int(session_id)))
            self.db.commit()

    def bind_agent_to_session(self, session_id, agent_device_id, now=None):
        """采集端绑到会话：写设备标识、转 ACTIVE、刷新在线标记。"""
        now = time.time() if now is None else float(now)
        sess = self.get_workstation_session(session_id)
        if not sess or not sess.get("open_flag"):
            return False
        state = sess.get("state") or ""
        with self.lock:
            self.db.execute(
                "UPDATE workstation_sessions SET agent_device_id=?, agent_bound_at=?, "
                "agent_online=1, agent_heartbeat_at=?, state=?, updated_at=?, "
                "version=version+1 WHERE id=? AND open_flag=1",
                (str(agent_device_id or "")[:120], now, now,
                 state if state in ("ACTIVE", "STALE", "OFFLINE") else "ACTIVE",
                 now, int(session_id)))
            self.db.commit()
        self.add_ws_event(session_id, int(sess["station_id"]), "采集端绑定成功",
                          int(sess.get("user_id") or 0), agent_device_id, now)
        return True

    def unbind_agent_from_session(self, session_id, now=None, actor_id=0,
                                  note=""):
        now = time.time() if now is None else float(now)
        sess = self.get_workstation_session(session_id)
        if not sess or not sess.get("open_flag"):
            return False
        state = sess.get("state") or ""
        with self.lock:
            self.db.execute(
                "UPDATE workstation_sessions SET agent_device_id='', agent_online=0, "
                "agent_heartbeat_at=0, state=?, updated_at=?, version=version+1 "
                "WHERE id=? AND open_flag=1", (state, now, int(session_id)))
            self.db.commit()
        self.add_ws_event(session_id, int(sess["station_id"]), "采集端解绑",
                          actor_id, note or (sess.get("agent_device_id") or ""), now)
        return True

    def close_workstation_session(self, session_id, reason, operator_id=0,
                                  note="", handover_to=0, now=None):
        """条件关闭：只有仍进行中的会话会被关掉，并发下后到者返回 False。"""
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "UPDATE workstation_sessions SET state='CLOSED', open_flag=NULL, "
                "closed_at=?, close_reason=?, operator_id=?, operator_note=?, "
                "handover_to=?, agent_online=0, updated_at=?, version=version+1 "
                "WHERE id=? AND open_flag=1",
                (now, str(reason or "")[:32], int(operator_id or 0),
                 str(note or "")[:255], int(handover_to or 0), now,
                 int(session_id)))
            self.db.commit()
            closed = cur.rowcount > 0
        if closed:
            sess = self.get_workstation_session(session_id)
            self.add_ws_event(session_id, int(sess.get("station_id") or 0),
                              "结束会话：%s" % (reason or ""), operator_id,
                              note, now)
        return closed

    def add_ws_event(self, session_id, station_id, kind, actor_id=0, note="",
                     now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            self.db.execute(
                "INSERT INTO workstation_session_events(session_id,station_id,at,"
                "kind,actor_id,note) VALUES(?,?,?,?,?,?)",
                (int(session_id), int(station_id or 0), now, str(kind or "")[:80],
                 int(actor_id or 0), str(note or "")[:255]))
            self.db.commit()

    def ws_events(self, session_id, limit=100):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM workstation_session_events WHERE session_id=? "
                "ORDER BY id DESC LIMIT ?", (int(session_id), int(limit))).fetchall()
        return [dict(r) for r in rows]

    def ws_session_at(self, station_id, ts):
        """单点匹配：started_at <= ts < closed_at 的那条会话（V1 §3.4）。

        工位同一时刻最多一条未结束会话，所以命中必然唯一；找不到返回 {}，
        调用方标「未知使用者」，绝不往上一个人头上猜。
        """
        if not station_id or not ts:
            return {}
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM workstation_sessions WHERE station_id=? AND "
                "started_at<=? AND (closed_at=0 OR closed_at>?) "
                "ORDER BY started_at DESC LIMIT 1",
                (int(station_id), float(ts), float(ts))).fetchone()
        return dict(row) if row else {}

    def ws_sessions_overlapping(self, station_id, start, end):
        """录制区间内出现过的会话数：>1 说明这条录制跨了换人。"""
        with self.lock:
            row = self.db.execute(
                "SELECT COUNT(*) FROM workstation_sessions WHERE station_id=? AND "
                "started_at<? AND (closed_at=0 OR closed_at>?)",
                (int(station_id), float(end or time.time()), float(start))).fetchone()
        return int(row[0] or 0) if row else 0

    # ---- 采集端绑定码 (V1 §4.3) --------------------------------------------
    def create_agent_bind_code(self, code, user_id, station_id, session_id,
                               ttl=600, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            self.db.execute(
                "UPDATE agent_bind_codes SET status='REVOKED' WHERE user_id=? AND "
                "status='VALID'", (int(user_id),))
            self.db.execute(
                "INSERT INTO agent_bind_codes(code,user_id,station_id,session_id,"
                "created_at,expires_at,status) VALUES(?,?,?,?,?,?, 'VALID')",
                (str(code), int(user_id), int(station_id), int(session_id), now,
                 now + float(ttl)))
            self.db.commit()

    def agent_bind_code(self, code):
        with self.lock:
            row = self.db.execute("SELECT * FROM agent_bind_codes WHERE code=?",
                                  (str(code),)).fetchone()
        return dict(row) if row else {}

    def bind_code_exists(self, code):
        with self.lock:
            row = self.db.execute("SELECT 1 FROM agent_bind_codes WHERE code=?",
                                  (str(code),)).fetchone()
        return bool(row)

    def use_agent_bind_code(self, code, agent_device_id, now=None):
        """条件占用：两个采集端同时提交，只有一个能成功。"""
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "UPDATE agent_bind_codes SET status='USED', used_at=?, "
                "used_by_agent=? WHERE code=? AND status='VALID' AND used_at=0",
                (now, str(agent_device_id or "")[:120], str(code)))
            self.db.commit()
            return cur.rowcount > 0

    def expire_bind_codes(self, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "UPDATE agent_bind_codes SET status='EXPIRED' WHERE status='VALID' "
                "AND expires_at<?", (now,))
            self.db.commit()
            return cur.rowcount

    def purge_bind_codes(self, before):
        with self.lock:
            cur = self.db.execute(
                "DELETE FROM agent_bind_codes WHERE expires_at<? AND status<>'VALID'",
                (float(before),))
            self.db.commit()
            return cur.rowcount

    # ---- 交接申请 (V1 §4.4) -------------------------------------------------
    def create_handover_request(self, session_id, station_id, from_user_id,
                                to_user_id, ttl=180, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO handover_requests(session_id,station_id,from_user_id,"
                "to_user_id,status,created_at,expires_at) "
                "VALUES(?,?,?,?, 'PENDING',?,?)",
                (int(session_id), int(station_id), int(from_user_id),
                 int(to_user_id), now, now + float(ttl)))
            self.db.commit()
            return int(cur.lastrowid or 0)

    def handover_request(self, request_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM handover_requests WHERE id=?",
                                  (int(request_id),)).fetchone()
        return dict(row) if row else {}

    def pending_handover_for_station(self, station_id):
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM handover_requests WHERE station_id=? AND "
                "status='PENDING' ORDER BY id DESC", (int(station_id),)).fetchone()
        return dict(row) if row else {}

    def pending_handovers_for_user(self, user_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM handover_requests WHERE from_user_id=? AND "
                "status='PENDING' ORDER BY id DESC", (int(user_id),)).fetchall()
        return [dict(r) for r in rows]

    def update_handover_request(self, request_id, fields):
        allowed = {"status", "responded_at", "result_session_id"}
        cols = {k: v for k, v in (fields or {}).items() if k in allowed}
        if not cols:
            return False
        with self.lock:
            cur = self.db.execute(
                "UPDATE handover_requests SET %s WHERE id=?" % ", ".join(
                    "%s=?" % k for k in cols),
                list(cols.values()) + [int(request_id)])
            self.db.commit()
            return cur.rowcount > 0

    def expire_handover_requests(self, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM handover_requests WHERE status='PENDING' AND "
                "expires_at<?", (now,)).fetchall()
            ids = [int(r["id"]) for r in rows]
            for rid in ids:
                self.db.execute(
                    "UPDATE handover_requests SET status='EXPIRED' WHERE id=?",
                    (rid,))
            self.db.commit()
        return ids

    def clear_pending_handovers(self, station_id, status="AUTO_CLEARED"):
        with self.lock:
            cur = self.db.execute(
                "UPDATE handover_requests SET status=? WHERE station_id=? AND "
                "status='PENDING'", (status, int(station_id)))
            self.db.commit()
            return cur.rowcount

    # ---- 通知 (V1 §4.6) -----------------------------------------------------
    def add_notify(self, target_type, target_id, kind, title, body="",
                   related_id="", now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO notify_messages(target_type,target_id,type,title,body,"
                "related_id,created_at) VALUES(?,?,?,?,?,?,?)",
                (str(target_type)[:8], str(target_id)[:64], str(kind)[:32],
                 str(title)[:120], str(body)[:500], str(related_id)[:64], now))
            self.db.commit()
            return int(cur.lastrowid or 0)

    def unread_notifications(self, target_type, target_id, limit=50):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM notify_messages WHERE target_type=? AND target_id=? "
                "AND read_at=0 ORDER BY id LIMIT ?",
                (str(target_type), str(target_id), int(limit))).fetchall()
        return [dict(r) for r in rows]

    def has_notify(self, target_type, kind, related_id):
        """同一条数据只告警一次（例如录制工位与注册表不符）。"""
        with self.lock:
            row = self.db.execute(
                "SELECT 1 FROM notify_messages WHERE target_type=? AND type=? "
                "AND related_id=? LIMIT 1",
                (str(target_type), str(kind), str(related_id))).fetchone()
        return bool(row)

    def mark_notifications_read(self, ids, now=None):
        ids = [int(i) for i in (ids or []) if int(i or 0) > 0]
        if not ids:
            return 0
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "UPDATE notify_messages SET read_at=? WHERE id IN (%s)"
                % ",".join("?" * len(ids)), [now] + ids)
            self.db.commit()
            return cur.rowcount

    def purge_notifications(self, before):
        with self.lock:
            cur = self.db.execute(
                "DELETE FROM notify_messages WHERE read_at>0 AND read_at<?",
                (float(before),))
            self.db.commit()
            return cur.rowcount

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

    # ---- self-service access: device accounts -> long-lived device tokens ---
    def create_paired_device(self, token_hash, purpose, station_id,
                             station_name, station_device, name, device_key,
                             pair_code, version="", now=None, account_id=0):
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO paired_devices(token_hash,purpose,station_id,"
                "station_name,station_device,name,device_key,pair_code,"
                "account_id,created_at,last_seen_at,version) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(token_hash), str(purpose), int(station_id),
                 str(station_name or "")[:80], str(station_device or "")[:120],
                 str(name or "")[:80], str(device_key or "")[:120],
                 str(pair_code or "")[:32], int(account_id or 0),
                 now, now, str(version or "")[:32]))
            self.db.commit()
            return int(cur.lastrowid)

    def paired_device_by_token(self, token_hash):
        with self.lock:
            row = self.db.execute("SELECT * FROM paired_devices WHERE token_hash=?",
                                  (str(token_hash or ""),)).fetchone()
        return dict(row) if row else {}

    def paired_device(self, device_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM paired_devices WHERE id=?",
                                  (int(device_id),)).fetchone()
        return dict(row) if row else {}

    def list_paired_devices(self, station_id=None):
        sql = "SELECT * FROM paired_devices"
        args = []
        if station_id:
            sql += " WHERE station_id=?"
            args.append(int(station_id))
        sql += " ORDER BY created_at DESC, id DESC"
        with self.lock:
            rows = self.db.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def touch_paired_device(self, device_id, ip="", seen_at=None):
        seen_at = time.time() if seen_at is None else float(seen_at)
        with self.lock:
            self.db.execute(
                "UPDATE paired_devices SET last_seen_at=MAX(last_seen_at,?), "
                "last_ip=COALESCE(NULLIF(?,''),last_ip) WHERE id=?",
                (seen_at, str(ip or "")[:64], int(device_id)))
            self.db.commit()

    def revoke_paired_device(self, device_id, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "UPDATE paired_devices SET revoked_at=? "
                "WHERE id=? AND revoked_at=0", (now, int(device_id)))
            self.db.commit()
            return cur.rowcount > 0

    # ---- device accounts (one per station, shared by the three endpoints) ----
    def create_device_account(self, username, password_hash, station_id,
                              station_name, note="", created_by=0,
                              default_person_id=0, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO device_accounts(username,password_hash,station_id,"
                "station_name,note,created_by,default_person_id,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (str(username), str(password_hash), int(station_id),
                 str(station_name or "")[:80], str(note or "")[:200],
                 int(created_by or 0), int(default_person_id or 0), now))
            self.db.commit()
            return int(cur.lastrowid)

    def device_account(self, username):
        name = str(username or "").strip()
        if not name:
            return {}
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM device_accounts WHERE username=? COLLATE NOCASE",
                (name,)).fetchone()
        return dict(row) if row else {}

    def device_account_by_id(self, account_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM device_accounts WHERE id=?",
                                  (int(account_id),)).fetchone()
        return dict(row) if row else {}

    def device_username_taken(self, username, exclude_id=0):
        row = self.device_account(username)
        return bool(row) and int(row["id"]) != int(exclude_id or 0)

    def list_device_accounts(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM device_accounts "
                "ORDER BY revoked_at, station_id, id DESC").fetchall()
        return [dict(r) for r in rows]

    def set_device_account_password(self, account_id, password_hash, now=None):
        """Admin reset: rotate the password AND un-revoke. A revoked account can
        only come back through a deliberate reset, never through device login."""
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "UPDATE device_accounts SET password_hash=?, last_login_at=0, "
                "failed_logins=0, locked_until=0, revoked_at=0 WHERE id=?",
                (str(password_hash), int(account_id)))
            self.db.commit()
            return cur.rowcount > 0

    def note_device_account_login(self, account_id, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            self.db.execute(
                "UPDATE device_accounts SET last_login_at=?, failed_logins=0, "
                "locked_until=0 WHERE id=?",
                (now, int(account_id)))
            self.db.commit()

    def note_device_account_failure(self, account_id, now=None):
        now = time.time() if now is None else float(now)
        with self.lock:
            self.db.execute(
                "UPDATE device_accounts SET "
                "failed_logins=COALESCE(failed_logins,0)+1 WHERE id=?",
                (int(account_id),))
            self.db.commit()

    def revoke_device_account(self, account_id, now=None):
        """Revoke the account and every device it has ever issued."""
        now = time.time() if now is None else float(now)
        with self.lock:
            cur = self.db.execute(
                "UPDATE device_accounts SET revoked_at=? "
                "WHERE id=? AND revoked_at=0", (now, int(account_id)))
            if cur.rowcount <= 0:
                self.db.commit()
                return False
            device_ids = [r["id"] for r in self.db.execute(
                "SELECT id FROM paired_devices WHERE account_id=? AND revoked_at=0",
                (int(account_id),)).fetchall()]
            for did in device_ids:
                self.db.execute(
                    "UPDATE paired_devices SET revoked_at=? WHERE id=?",
                    (now, int(did)))
            self.db.commit()
            return True

    def paired_device_by_account(self, account_id, purpose):
        """The current device row for (account, purpose), or {}."""
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM paired_devices WHERE account_id=? AND purpose=? "
                "ORDER BY id DESC LIMIT 1",
                (int(account_id), str(purpose))).fetchone()
        return dict(row) if row else {}

    def replace_paired_device_token(self, device_id, token_hash, name,
                                    device_key, version, ip="", now=None):
        """Re-login under the same (account, purpose): rotate the token in place
        so the previous token dies instantly and the device row stays one."""
        now = time.time() if now is None else float(now)
        with self.lock:
            self.db.execute(
                "UPDATE paired_devices SET token_hash=?, name=?, device_key=?, "
                "version=?, last_seen_at=?, last_ip=?, revoked_at=0 WHERE id=?",
                (str(token_hash), str(name or "")[:80],
                 str(device_key or "")[:120], str(version or "")[:32], now,
                 str(ip or "")[:64], int(device_id)))
            self.db.commit()

    def list_paired_devices_by_account(self, account_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM paired_devices WHERE account_id=? "
                "ORDER BY created_at DESC, id DESC", (int(account_id),)).fetchall()
        return [dict(r) for r in rows]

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
    def _assignment_where(person_id=None, state=None, version_id=0, station_id=None,
                          kind=None, bug_id=None, station_lenient=False):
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
            if station_lenient:
                # 回归任务可以没有工位（station_id=0，网页/手工分配或原工位
                # 已不可用）：没有工位的回归仍下发给本人，不能被工位过滤掉。
                where.append("(COALESCE(a.station_id,0)=? OR "
                             "(a.kind='regression' AND COALESCE(a.station_id,0)=0))")
            else:
                where.append("COALESCE(a.station_id,0)=?")
            args.append(int(station_id))
        if kind:
            where.append("a.kind=?")
            args.append(str(kind))
        if bug_id:
            where.append("a.bug_id=?")
            args.append(int(bug_id))
        return ((" WHERE " + " AND ".join(where)) if where else ""), args

    def list_assignments(self, person_id=None, state=None, limit=1000, version_id=0,
                         station_id=None, kind=None, bug_id=None,
                         station_lenient=False):
        clause, args = self._assignment_where(person_id, state, version_id, station_id,
                                              kind=kind, bug_id=bug_id,
                                              station_lenient=station_lenient)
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
                          station_id=None, kind=None, bug_id=None):
        clause, args = self._assignment_where(person_id, state, version_id, station_id,
                                              kind=kind, bug_id=bug_id)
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
                "SELECT a.id, a.case_id, a.state, a.person_id, "
                "COALESCE(p.name,'') AS person_name, a.due_at "
                "FROM assignments a LEFT JOIN persons p ON p.id=a.person_id "
                "WHERE a.version_id=? AND a.state IN (0,1) AND a.kind='case'",
                (int(version_id),)).fetchall()
        assigned, pending, done, overdue = set(), set(), set(), set()
        people = {}
        state_one = []  # assignments marked done at start; confirmed by runs below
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
                state_one.append(row)
        # 有执行记录但分配记录已被物理删除的用例：仍然算已分配，并计入已执行。
        # 方案 B：切点后的 skip 是暂缓，不算“已执行”；切点前的 skip 仍算。
        with self.lock:
            run_rows = self.db.execute(
                "SELECT r.case_id, r.person_id, r.assignment_id, r.status, "
                "r.ended_at, COALESCE(p.name,'') AS person_name "
                "FROM runs r LEFT JOIN persons p ON p.id=r.person_id "
                "WHERE COALESCE(r.version_id,0)=? AND r.kind='case'",
                (int(version_id),)).fetchall()
        runs_by_assignment = {}
        for row in run_rows:
            aid = int(row["assignment_id"] or 0)
            if aid:
                runs_by_assignment.setdefault(aid, []).append(row)
        for row in state_one:
            aid = int(row["id"] or 0)
            r_runs = runs_by_assignment.get(aid)
            if r_runs is None:
                r_runs = [r for r in run_rows
                          if r["case_id"] == row["case_id"]
                          and r["person_id"] == row["person_id"]]
            effective = any(self.skip_counts_as_executed(r["ended_at"], r["status"])
                            for r in r_runs)
            if effective or not r_runs:
                cid = row["case_id"]
                done.add(cid)
                people[int(row["person_id"])]["done"].add(cid)
        for row in run_rows:
            cid = row["case_id"]
            if cid not in ids:
                continue  # 停用/移出版本的执行记录同样不计入
            assigned.add(cid)
            effective = self.skip_counts_as_executed(row["ended_at"], row["status"])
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
                    "AND person_id=? AND COALESCE(station_id,0)=? AND state=0 "
                    "AND kind='case'",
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
                    "AND a.kind='case' "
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
                    "AND person_id=? AND state=0 AND kind='case' "
                    "AND COALESCE(station_id,0)<>?",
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
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM assignments WHERE id=?",
                                  (int(aid),)).fetchone()
            if not row:
                return ""
            cur = self.db.execute(
                "UPDATE assignments SET state=2, finish_kind='cancelled' "
                "WHERE id=?", (aid,))
            if row["kind"] == "regression" and int(row["bug_id"] or 0):
                bug = self.db.execute("SELECT * FROM bugs WHERE id=?",
                                      (int(row["bug_id"]),)).fetchone()
                if bug and bug["stage"] == "regressing":
                    self._set_bug_stage_locked(
                        bug, "to_regress", 0, "取消回归任务",
                        event_type="cancel", ref_type="assignment",
                        ref_id=int(aid))
            return "cancelled" if cur.rowcount else ""

    # ---- defect regression tasks (P1) --------------------------------------
    REGRESSION_KIND = "regression"

    def active_regression(self, bug_id):
        """该缺陷当前 active（state 0/1）的回归任务；同一时刻至多一条。"""
        with self.lock:
            row = self.db.execute(
                "SELECT a.*, COALESCE(p.name,'') AS person_name, "
                "COALESCE(s.name,'') AS station_name "
                "FROM assignments a LEFT JOIN persons p ON p.id=a.person_id "
                "LEFT JOIN stations s ON s.id=a.station_id "
                "WHERE a.kind='regression' AND a.bug_id=? AND a.state IN (0,1) "
                "ORDER BY a.id DESC LIMIT 1", (int(bug_id),)).fetchone()
        return dict(row) if row else {}

    def person_station_hint(self, person_id):
        """该人最近一次带工位的任务工位；用来给没填工位的回归兜底。"""
        with self.lock:
            row = self.db.execute(
                "SELECT station_id FROM assignments WHERE person_id=? "
                "AND COALESCE(station_id,0)>0 ORDER BY id DESC LIMIT 1",
                (int(person_id),)).fetchone()
        return int(row[0]) if row else 0

    def default_regression_station(self, bug, person_id):
        """回归任务默认工位：缺陷来源 run 的工位 → 该人最近任务工位 → 0。"""
        run = self.get_run(bug.get("run_id")) if bug.get("run_id") else {}
        st = int((run or {}).get("station_id") or 0)
        if st:
            return st
        return self.person_station_hint(person_id)

    def create_regression_task(self, bug, person_id, station_id=0, due_at=None):
        """分配/改派回归任务。

        规则：同一 bug 同一时刻只允许一条 active 回归；改派时把旧行置 state=2。
        返回 (assignment, moved_ids)。调用方负责校验 bug 状态与权限。
        """
        now = time.time()
        bug_id = int(bug["id"])
        case_id = int(bug.get("case_id") or 0)
        version_id = int(bug.get("version_id") or 0)
        moved = []
        with self.lock, self.db:
            rows = self.db.execute(
                "SELECT id FROM assignments WHERE kind='regression' AND bug_id=? "
                "AND state IN (0,1)", (bug_id,)).fetchall()
            for row in rows:
                self.db.execute(
                    "UPDATE assignments SET state=2, finish_kind='cancelled' "
                    "WHERE id=?", (row["id"],))
                moved.append(row["id"])
            top = self.db.execute(
                "SELECT COALESCE(MAX(round_no),0) FROM assignments "
                "WHERE kind='regression' AND bug_id=?", (bug_id,)).fetchone()[0]
            round_no = int(top or 0) + 1
            cur = self.db.execute(
                "INSERT INTO assignments(case_id,person_id,assigned_at,due_at,state,"
                "version_id,station_id,kind,bug_id,round_no) "
                "VALUES(?,?,?,?,0,?,?,'regression',?,?)",
                (case_id, int(person_id), now, due_at, version_id,
                 int(station_id or 0), bug_id, round_no))
            aid = int(cur.lastrowid)
        return self.get_assignment_with_names(aid), moved

    def get_assignment_with_names(self, aid):
        with self.lock:
            row = self.db.execute(
                "SELECT a.*, COALESCE(p.name,'') AS person_name, "
                "COALESCE(s.name,'') AS station_name "
                "FROM assignments a LEFT JOIN persons p ON p.id=a.person_id "
                "LEFT JOIN stations s ON s.id=a.station_id WHERE a.id=?",
                (int(aid),)).fetchone()
        return dict(row) if row else {}

    def last_regression_event(self, bug_id):
        """最近一条回归结论事件（用于「未分配时显示上次通过/不通过」）。"""
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM bug_events WHERE bug_id=? AND event_type='regression' "
                "ORDER BY created_at DESC, id DESC LIMIT 1", (int(bug_id),)).fetchone()
        return dict(row) if row else {}

    def regression_assigned_to(self, bug_id, person_id):
        """该缺陷是否曾/正分配给这个人做回归（含已完成、已取消）。"""
        with self.lock:
            row = self.db.execute(
                "SELECT 1 FROM assignments WHERE kind='regression' AND bug_id=? "
                "AND person_id=? LIMIT 1", (int(bug_id), int(person_id))).fetchone()
        return bool(row)

    def regression_runs(self, bug_id):
        """该缺陷已完成的回归执行（含结论）。"""
        with self.lock:
            rows = self.db.execute(
                "SELECT r.id, r.status, r.note, r.started_at, r.ended_at, "
                "r.person_id, COALESCE(p.name,'') AS person_name, "
                "r.station_id, COALESCE(s.name,'') AS station_name, "
                "r.assignment_id, r.video, r.video_state, r.session_id "
                "FROM runs r LEFT JOIN persons p ON p.id=r.person_id "
                "LEFT JOIN stations s ON s.id=r.station_id "
                "WHERE r.kind='regression' AND r.assignment_id IN "
                "(SELECT id FROM assignments WHERE kind='regression' AND bug_id=?) "
                "ORDER BY r.started_at DESC, r.created_at DESC LIMIT 20",
                (int(bug_id),)).fetchall()
        return [dict(r) for r in rows]

    def list_regressions(self, state="", person_id=0, project_id=0, version_id=0,
                         limit=100, offset=0):
        """回归任务列表（服务端 UI / 看板）。"""
        where = ["a.kind='regression'"]
        args = []
        if state == "todo":
            where.append("a.state=0")
        elif state == "doing":
            where.append("a.state=1")
        elif state == "cancelled":
            where.append("a.state=2")
        elif state == "active":
            where.append("a.state IN (0,1)")
        if person_id:
            where.append("a.person_id=?")
            args.append(int(person_id))
        if project_id:
            where.append("COALESCE(b.project_id,0)=?")
            args.append(int(project_id))
        if version_id:
            where.append("a.version_id=?")
            args.append(int(version_id))
        base = ("FROM assignments a JOIN bugs b ON b.id=a.bug_id "
                "LEFT JOIN persons p ON p.id=a.person_id "
                "LEFT JOIN stations s ON s.id=a.station_id "
                "LEFT JOIN project_versions v ON v.id=a.version_id "
                "LEFT JOIN bug_customers c ON c.id=b.customer_id ")
        where_sql = " WHERE " + " AND ".join(where)
        with self.lock:
            rows = self.db.execute(
                "SELECT a.*, b.bug_no, b.title AS bug_title, b.state AS bug_state, "
                "b.stage AS bug_stage, b.stage_since AS bug_stage_since, "
                "b.external_issue_no, COALESCE(c.name,'') AS customer_name, "
                "b.severity AS bug_severity, b.probability AS bug_probability, "
                "b.environment AS bug_environment, COALESCE(p.name,'') AS person_name, "
                "COALESCE(s.name,'') AS station_name, COALESCE(v.name,'') AS version_name, "
                "(SELECT e.to_state FROM bug_events e WHERE e.bug_id=a.bug_id "
                " AND e.event_type='regression' ORDER BY e.created_at DESC, "
                " e.id DESC LIMIT 1) AS last_reg_state "
                + base + where_sql +
                " ORDER BY a.id DESC LIMIT ? OFFSET ?",
                args + [int(limit), int(offset)]).fetchall()
            total = self.db.execute("SELECT COUNT(*) " + base + where_sql,
                                    args).fetchone()[0]
        return [dict(r) for r in rows], int(total)

    def regression_result(self, bug, assignment_id, result, comment="",
                          actor_person_id=0, run_id=""):
        """回写回归结论：pass→⑧关闭 / fail→⑨不通过，并写时间线与任务去向。

        不自动挂子缺陷（甲方决定）；不通过原因写在 comment 里。
        返回 (bug, event_id)。
        """
        now = time.time()
        bug_id = int(bug["id"])
        stage = "closed" if result == "pass" else "regress_failed"
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM bugs WHERE id=?",
                                  (bug_id,)).fetchone()
            if not row:
                return {}, 0
            self._set_bug_stage_locked(
                row, stage, actor_person_id, comment,
                event_type="regression", ref_type="assignment",
                ref_id=int(assignment_id or 0))
            event_id = self.db.execute(
                "SELECT id FROM bug_events WHERE bug_id=? ORDER BY id DESC LIMIT 1",
                (bug_id,)).fetchone()[0]
            if run_id:
                self.db.execute(
                    "UPDATE bug_events SET run_id=? WHERE id=?",
                    (str(run_id or ""), int(event_id)))
            if assignment_id:
                self.db.execute(
                    "UPDATE assignments SET state=2, finish_kind='done' "
                    "WHERE id=? AND kind='regression'", (int(assignment_id),))
        return self.get_bug(bug_id), int(event_id)

    # ---- test platform: runs -----------------------------------------------
    def create_run(self, run_id, case_id, person_id, station_id, device="",
                   assignment_id=None, session_id="", pkg="", version_id=0,
                   executor_version="", executor_code=0,
                   recorder_version="", recorder_code=0, rerun_of="",
                   recorder_uid="", recorder_name="", kind="case"):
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
                "recorder_version,recorder_code,rerun_of,recorder_uid,recorder_name,kind) "
                "VALUES(?,?,?,?,?,?,?,?,'running','',?, '', 'none',0,?,?,?,?,?,?,?,?,?,?)",
                (run_id, case_id, person_id, assignment_id, station_id, device,
                 session_id, pkg, now, now, int(version_id),
                 str(executor_version or "")[:32], int(executor_code or 0),
                 str(recorder_version or "")[:32], int(recorder_code or 0),
                 str(rerun_of or ""), str(recorder_uid or "")[:120],
                 str(recorder_name or "")[:80],
                 "regression" if str(kind) == "regression" else "case"))
            if assignment_id:
                self.db.execute("UPDATE assignments SET state=1 WHERE id=?",
                                (assignment_id,))
                if str(kind) == "regression":
                    task = self.db.execute(
                        "SELECT bug_id FROM assignments WHERE id=?",
                        (assignment_id,)).fetchone()
                    if task and int(task["bug_id"] or 0):
                        bug = self.db.execute(
                            "SELECT * FROM bugs WHERE id=?",
                            (int(task["bug_id"]),)).fetchone()
                        if bug and bug["stage"] in ("to_regress", "regressing",
                                                    "sent", "regress_failed"):
                            self._set_bug_stage_locked(
                                bug, "regressing", person_id, "回归开始执行",
                                event_type="regression",
                                ref_type="assignment", ref_id=int(assignment_id))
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

    def finish_run_with_bugs(self, rid, status, note="", video_state="none",
                             bugs=None, block_type="", skip_reason="",
                             client_version="", actor_person_id=0,
                             dup_bug_id=0, dup_bug_no=""):
        """Close a run, persist its defects and move the assignment atomically.

        One transaction covers: defect inserts, the run UPDATE and the skip
        rollback of `assignments.state`. Any failure leaves the run `running`
        so the App can retry safely. Duplicate (run_id, client_uid) defects are
        skipped instead of inserted twice.
        """
        now = time.time()
        inserted = []
        with self.lock, self.db:
            run = self.db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            if not run or run["status"] != "running":
                return {"ok": False, "run": dict(run) if run else {},
                        "bugs": [], "duplicates": 0}
            # A fail click may already have stopped the recorder and uploaded
            # video before the defect form was submitted. Do not downgrade that
            # state back to pending: the upload is done and no second upload
            # will arrive to flip it back.
            existing_uploaded = (run["video_state"] or "none") == "uploaded"
            if status == "fail":
                video_state = "uploaded" if existing_uploaded else "pending"
            else:
                video_state = "none"
            rec_keep = 1 if (status == "fail" and int(run["rec_keep"] or 0)) else 0
            snap = {}
            if run["case_id"]:
                row = self.db.execute(
                    "SELECT c.case_no, c.title, c.module_l1, c.module_l2, "
                    "c.module_l3, c.version_id, c.project_id, v.name AS version_name "
                    "FROM cases c LEFT JOIN project_versions v ON v.id=c.version_id "
                    "WHERE c.id=?", (int(run["case_id"]),)).fetchone()
                if row:
                    snap = dict(row)
            duplicates = 0
            for item in bugs or []:
                uid = str(item.get("client_uid") or "")[:100]
                if uid:
                    dup = self.db.execute(
                        "SELECT id FROM bugs WHERE run_id=? AND client_uid=?",
                        (rid, uid)).fetchone()
                    if dup:
                        duplicates += 1
                        continue
                fields = dict(item)
                fields.update({
                    "source": "run", "run_id": rid,
                    "case_id": int(run["case_id"] or 0),
                    "version_id": int(snap.get("version_id") or 0),
                    "project_id": int(snap.get("project_id") or 0),
                    "case_no_snapshot": snap.get("case_no") or "",
                    "case_title_snapshot": snap.get("title") or "",
                    "module_snapshot": " / ".join(
                        [x for x in (snap.get("module_l1"), snap.get("module_l2"),
                                     snap.get("module_l3")) if x]),
                    "reporter_person_id": int(run["person_id"] or 0),
                })
                fields.setdefault("client_uid", uid)
                inserted.append(self._insert_bug_row(fields, actor_person_id, now))
            cur = self.db.execute(
                "UPDATE runs SET status=?, note=?, ended_at=?, video_state=?, "
                "rec_keep=?, block_type=?, skip_reason=?, client_version=?, "
                "dup_bug_id=?, dup_bug_no=? "
                "WHERE id=? AND status='running'",
                (status, note, now, video_state, rec_keep, str(block_type or "")[:40],
                 str(skip_reason or "")[:1000], str(client_version or "")[:32],
                 int(dup_bug_id or 0), str(dup_bug_no or "")[:32], rid))
            if cur.rowcount and status == "skip" and run["assignment_id"]:
                other = self.db.execute(
                    "SELECT 1 FROM runs WHERE assignment_id=? AND status='running' "
                    "AND id<>? LIMIT 1", (int(run["assignment_id"]), rid)).fetchone()
                if not other:
                    self.db.execute("UPDATE assignments SET state=0 WHERE id=?",
                                    (int(run["assignment_id"]),))
        out = {"ok": True, "run": self.get_run(rid), "duplicates": duplicates,
               "bugs": [self.get_bug(bid) for bid in inserted]}
        return out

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
                "video='', video_state='none', uploaded_bytes=0, rec_keep=0 "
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

    def set_run_rec_keep(self, rid, keep):
        """Persist the keep flag for a stop that may be replayed later.

        A fail click can stop the recorder before the run is finished; if the
        recorder is offline, replay_rec must still know this stop keeps the
        video instead of deleting it.
        """
        with self.lock:
            self.db.execute("UPDATE runs SET rec_keep=? WHERE id=?",
                            (1 if keep else 0, rid))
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
                    "THEN video_started_at ELSE ? END, video_stopped_at=0 WHERE id=?",
                    (state, reason, now, now, rid))
            elif state == "stopped":
                # V1 §4.7 可选增强：录制端发了 stopped 就记服务器时间；
                # 没发就留空，报告用 rec_updated_at 估算，绝不反推上传时间。
                self.db.execute(
                    "UPDATE runs SET rec_state=?, rec_reason=?, rec_updated_at=?, "
                    "video_stopped_at=? WHERE id=?",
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

    def restore_video_group(self, run_id, filename):
        """回收站恢复：文件已搬回，恢复结果页链接（段名沿用原文件名）。"""
        with self.lock:
            self.db.execute(
                "UPDATE runs SET video=?, video_state='uploaded' WHERE id=?",
                (filename or "", run_id))
            self.db.commit()

    def discard_video_group(self, run_id):
        """非 fail 结单：录像按口径不保留，文件已由调用方删除。"""
        with self.lock:
            self.db.execute(
                "UPDATE runs SET video='', video_state='discarded', "
                "uploaded_bytes=0 WHERE id=? OR video=? OR video LIKE ?",
                (run_id, run_id + ".mp4", run_id + "-%.mp4"))
            self.db.commit()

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
            # 对账只数普通分段：0 号段是 fail 结单补采的全量快照，算进去会
            # 让“还差一段”的 run 提前显示 uploaded。
            norm = self.db.execute(
                "SELECT COUNT(*) FROM run_log_segments "
                "WHERE run_id=? AND seg>0", (run_id,)).fetchone()[0]
            self.db.execute(
                "UPDATE runs SET log_segments=?, log_bytes=?, "
                "log_state=CASE "
                "WHEN log_state IN ('none','pending') THEN "
                " CASE WHEN COALESCE(log_expected,0)>0 AND ? >= log_expected "
                " THEN 'uploaded' ELSE 'pending' END "
                "WHEN log_state='partial' AND COALESCE(log_expected,0)>0 "
                " AND ? >= log_expected THEN 'uploaded' "
                "ELSE log_state END WHERE id=?",
                (int(row["n"]), int(row["b"]), int(norm),
                 int(norm), run_id))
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
                "UPDATE runs SET log_state=?, log_error=?, log_expected=? WHERE id=?",
                (state, str(error or "")[:120], want, run_id))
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

    def restore_log_group(self, run_id, segments):
        """回收站恢复：按文件名重建分段索引，日志状态回到 uploaded。"""
        now = time.time()
        segments = segments or []
        with self.lock:
            self.db.execute("DELETE FROM run_log_segments WHERE run_id=?", (run_id,))
            total = 0
            for seg, name, size in segments:
                self.db.execute(
                    "INSERT OR REPLACE INTO run_log_segments(run_id,seg,pkg,bytes,"
                    "lines,started_at,ended_at,uploaded_at) VALUES(?,?,?,?,?,?,?,?)",
                    (run_id, int(seg), "", int(size), 0, "", "", iso(now)))
                total += int(size)
            self.db.execute(
                "UPDATE runs SET log_state='uploaded', log_segments=?, "
                "log_bytes=?, log_error='' WHERE id=?",
                (len(segments), total, run_id))
            self.db.commit()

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
                     station_id=0, log_state="", video_state="", kind=None):
        where, args = [], []
        # kind: None → 只看用例执行（默认，回归 run 不进「最新一次」与列表）；
        # 'regression' → 只看回归 run；'all' → 全部。
        if kind == "regression":
            where.append("r.kind='regression'")
        elif kind == "all":
            pass
        else:
            where.append("r.kind='case'")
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
        """今天跑完了哪些：按结束时间落在当天，作废 run 不计。

        方案 B：切点后的 skip 是暂缓，不算完成；切点前的 skip 仍算。
        """
        cutoff = float(getattr(self, "skip_cutoff", 0) or 0)
        with self.lock:
            row = self.db.execute(
                "SELECT COUNT(*) FROM runs WHERE kind='case' AND person_id=? "
                "AND (status IN ('pass','fail','blocked','error','duplicate') "
                "     OR (status='skip' AND (? <= 0 OR ended_at < ?))) "
                "AND ended_at IS NOT NULL AND ended_at>=? AND ended_at<?",
                (person_id, cutoff, cutoff, day_start, day_end)).fetchone()
        return int(row[0])

    def count_regression_runs(self, person_id, day_start, day_end):
        """某人今天完成的回归数（单独计数，不混入执行数）。"""
        with self.lock:
            row = self.db.execute(
                "SELECT COUNT(*) FROM runs WHERE kind='regression' AND person_id=? "
                "AND status IN ('pass','fail','blocked','error','skip','duplicate') "
                "AND ended_at IS NOT NULL AND ended_at>=? AND ended_at<?",
                (person_id, day_start, day_end)).fetchone()
        return int(row[0])

    def today_counts(self, day_start, day_end):
        """今日账：按结束时间落天，作废 run 不算；进行中单列。

        方案 B：切点后的 skip 单列 `deferred`，不进 `done`；切点前的 skip
        仍算完成（`skip` 字段保留全部 skip 数，便于页面展示）。
        """
        cutoff = float(getattr(self, "skip_cutoff", 0) or 0)
        with self.lock:
            rows = self.db.execute(
                "SELECT status, COUNT(*) AS n, "
                "SUM(CASE WHEN status='skip' AND ended_at >= ? THEN 1 ELSE 0 END) "
                "AS deferred FROM runs "
                "WHERE kind='case' AND status NOT IN ('running','cancelled') "
                "AND ended_at IS NOT NULL AND ended_at>=? AND ended_at<? "
                "GROUP BY status", (cutoff, day_start, day_end)).fetchall()
            running = self.db.execute(
                "SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0]
            reg = self.db.execute(
                "SELECT COUNT(*) FROM runs WHERE kind='regression' "
                "AND status IN ('pass','fail','blocked','error','skip','duplicate') "
                "AND ended_at IS NOT NULL AND ended_at>=? AND ended_at<?",
                (day_start, day_end)).fetchone()[0]
        counts = {r["status"]: int(r["n"]) for r in rows}
        deferred = sum(int(r["deferred"] or 0) for r in rows if r["status"] == "skip")
        done = sum(counts.values()) - deferred
        return {
            "date": time.strftime("%Y-%m-%d", time.localtime(day_start)),
            "done": done,
            "pass": counts.get("pass", 0),
            "fail": counts.get("fail", 0),
            "skip": counts.get("skip", 0),
            "deferred": deferred,
            "blocked": counts.get("blocked", 0),
            "duplicate": counts.get("duplicate", 0),
            "error": counts.get("error", 0),
            "running": int(running),
            "regression_done_today": int(reg),
            "pass_rate": (round(counts.get("pass", 0) /
                                float(counts.get("pass", 0) + counts.get("fail", 0)), 4)
                          if (counts.get("pass", 0) + counts.get("fail", 0)) else 0),
            "skip_cutoff": cutoff,
        }

    def stats_summary(self, project_id=0, version_id=0, date_from=None,
                      date_to=None):
        """Unified counters for the stats page (design §6.5).

        执行数 = pass/fail/blocked + 切点前 skip；通过率 = pass/(pass+fail)，
        block/skip 都不进分母；完成率沿用 assignment_summary 的口径。
        """
        cutoff = float(getattr(self, "skip_cutoff", 0) or 0)
        where, args = ["r.status NOT IN ('running','cancelled')", "r.kind='case'"], []
        if version_id:
            where.append("COALESCE(r.version_id,0)=?")
            args.append(int(version_id))
        if project_id:
            where.append("COALESCE(c.project_id,0)=?")
            args.append(int(project_id))
        if date_from is not None:
            where.append("r.ended_at>=?")
            args.append(float(date_from))
        if date_to is not None:
            where.append("r.ended_at<?")
            args.append(float(date_to))
        base = " FROM runs r LEFT JOIN cases c ON c.id=r.case_id WHERE "
        with self.lock:
            rows = self.db.execute(
                "SELECT r.status, COUNT(*) AS n" + base +
                " AND ".join(where) + " GROUP BY r.status", args).fetchall()
        counts = {r["status"]: int(r["n"]) for r in rows}
        pass_n = counts.get("pass", 0)
        fail_n = counts.get("fail", 0)
        blocked_n = counts.get("blocked", 0)
        duplicate_n = counts.get("duplicate", 0)
        old_skip = counts.get("skip", 0) if cutoff <= 0 else 0
        new_skip = 0
        if cutoff > 0:
            with self.lock:
                old_skip = self.db.execute(
                    "SELECT COUNT(*) FROM runs r LEFT JOIN cases c ON c.id=r.case_id "
                    "WHERE r.status='skip' AND r.ended_at < ? AND " +
                    " AND ".join(where),
                    [cutoff] + args).fetchone()[0]
            new_skip = counts.get("skip", 0) - int(old_skip)
        executed = pass_n + fail_n + blocked_n + duplicate_n + int(old_skip)
        done_cases = None
        assigned_cases = None
        completion_rate = None
        if version_id:
            try:
                summary = self.assignment_summary(version_id)
                done_cases = summary["done"]
                assigned_cases = summary["assigned"]
                completion_rate = summary["rate"]
            except ValueError:
                pass
        bug_where = ["COALESCE(deleted_at,0)=0"]
        bug_args = []
        if project_id:
            bug_where.append("project_id=?")
            bug_args.append(int(project_id))
        if version_id:
            bug_where.append("version_id=?")
            bug_args.append(int(version_id))
        if date_from is not None:
            bug_where.append("created_at>=?")
            bug_args.append(float(date_from))
        if date_to is not None:
            bug_where.append("created_at<?")
            bug_args.append(float(date_to))
        with self.lock:
            bugs_total = self.db.execute(
                "SELECT COUNT(*) FROM bugs WHERE " + " AND ".join(bug_where),
                bug_args).fetchone()[0]
        # 回归单独统计：不进执行数/通过率/完成率，只在这里单列。
        reg_where = ["r.kind='regression'",
                     "r.status IN ('pass','fail','blocked','error','skip','duplicate')"]
        reg_args = []
        if version_id:
            reg_where.append("COALESCE(r.version_id,0)=?")
            reg_args.append(int(version_id))
        if date_from is not None:
            reg_where.append("r.ended_at>=?")
            reg_args.append(float(date_from))
        if date_to is not None:
            reg_where.append("r.ended_at<?")
            reg_args.append(float(date_to))
        with self.lock:
            reg_rows = self.db.execute(
                "SELECT r.status, COUNT(*) AS n FROM runs r WHERE " +
                " AND ".join(reg_where) + " GROUP BY r.status", reg_args).fetchall()
            reg_active = self.db.execute(
                "SELECT COUNT(*) FROM assignments WHERE kind='regression' "
                "AND state IN (0,1)" + (" AND version_id=?" if version_id else ""),
                ([int(version_id)] if version_id else [])).fetchone()[0]
        reg_counts = {r["status"]: int(r["n"]) for r in reg_rows}
        reg_pass = reg_counts.get("pass", 0)
        reg_fail = reg_counts.get("fail", 0)
        denom = pass_n + fail_n
        return {
            "executed": executed,
            "pass": pass_n,
            "fail": fail_n,
            "blocked": blocked_n,
            "duplicate": duplicate_n,
            "skipped": counts.get("skip", 0),
            "deferred": new_skip,
            "legacy_skipped": int(old_skip),
            "pass_rate": round(pass_n / float(denom), 4) if denom else 0,
            "block_rate": (round(blocked_n / float(pass_n + fail_n + blocked_n), 4)
                           if (pass_n + fail_n + blocked_n) else 0),
            "done_cases": done_cases,
            "assigned_cases": assigned_cases,
            "completion_rate": completion_rate,
            "bugs": int(bugs_total),
            "defect_density": (round(bugs_total / float(executed), 4)
                               if executed else 0),
            "regression_runs": reg_pass + reg_fail + reg_counts.get("blocked", 0)
                               + reg_counts.get("error", 0) + reg_counts.get("skip", 0)
                               + reg_counts.get("duplicate", 0),
            "regression_pass": reg_pass,
            "regression_fail": reg_fail,
            "regression_pass_rate": (round(reg_pass / float(reg_pass + reg_fail), 4)
                                     if (reg_pass + reg_fail) else 0),
            "regression_active": int(reg_active),
            "skip_cutoff": cutoff,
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
        skip（暂缓）不占号，重新做仍算同一轮的第 N 次；不同人互不影响。
        """
        sql = ("SELECT id, case_id, person_id, COALESCE(version_id,0) AS vid, "
               "started_at, created_at FROM runs "
               "WHERE kind='case' AND status NOT IN ('cancelled','skip')")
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

        out = {"session": sid, "samples": int(row["n"]),
               "fps_avg": rnd(row["fps"]), "frame_p95_ms": rnd(row["p95"]),
               "cpu_app_avg": rnd(row["cpu"]), "mem_pss_max": rnd(row["mem"]),
               "errors_total": int(errors or 0),
               "duration_s": rnd((row["t1"] or 0) - (row["t0"] or 0))}
        # Tail stats arrive once at session stop; a run may have switched apps,
        # so expose every segment and put the largest one in the top-level keys.
        segments = self.session_stats(sid)
        if segments:
            primary = segments[0]
            out["p99_frame_ms"] = rnd(primary.get("p99_frame_ms"))
            out["low1_fps"] = rnd(primary.get("low1_fps"))
            out["frame_count"] = int(primary.get("frame_count") or 0)
        out["segments"] = segments
        return out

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
