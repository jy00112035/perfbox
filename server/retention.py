"""Storage retention phase 2: policy, cleanup, recycle bin, export, emergency.

Everything that changes data lives here; testapi.py keeps HTTP routing only and
app.py keeps the two background loops. Standard library only, like the rest of
the server.

Fixed by product (NOT configurable):
  * cleanup runs once every 6 hours;
  * one round may free at most 5 GB of files;
  * 1-minute samples are kept 180 days;
  * recycle bin / export links live 7 days;
  * emergency mode pauses new recordings only.
"""

import csv
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# 手动清理的回收站与导出包；环境变量给自测隔离用。
RECYCLE_DIR = Path(os.environ.get("PERFBOX_RECYCLE") or (ROOT / "recycle"))
EXPORT_DIR = Path(os.environ.get("PERFBOX_EXPORTS") or (ROOT / "exports"))

CLEANUP_EVERY_SECONDS = 6 * 3600
ROUND_BUDGET_BYTES = 5 * 1024 ** 3
MINUTE_KEEP_DAYS = 180
RECYCLE_KEEP_DAYS = 7
EXPORT_KEEP_DAYS = 7
EXPORT_MAX_BYTES = 20 * 1024 ** 3
MIN_DAYS_WARNING = 7
DISK_DANGER_PCT = 95.0
DISK_FREE_DANGER_BYTES = 10 * 1024 ** 3

# key -> (label, unit, default, editable, min)
POLICY_SPEC = {
    "keep_days": ("性能打点保留天数", "天", 30.0, True, 0),
    "video_days": ("失败录像保留天数", "天", 14.0, True, 0),
    "video_gb": ("录像容量上限", "GB", 80.0, True, 0),
    "log_days": ("失败日志保留天数", "天", 14.0, True, 0),
    "log_gb": ("日志容量上限", "GB", 20.0, True, 0),
    "log_keep": ("每个项目保留最近日志条数", "条", 50.0, True, 0),
    "video_keep": ("每个用例保留最近录像次数", "次", 3.0, True, 0),
}
# 固定口径也要在页面上列出来，避免“看不到就是没做”。
FIXED_RULES = (
    ("minute_days", "性能打点 1 分钟聚合", "180 天"),
    ("session_stats", "会话汇总 / session_stats", "永久保留"),
    ("unfinished", "未结单的执行", "不删"),
    ("evidence", "证据标记", "永久保留"),
    ("pass_media", "非 fail 结单的录像与日志", "结单即删"),
    ("cleanup_every", "自动清理频率", "每 6 小时一轮"),
    ("round_budget", "单轮清理上限", "5 GB"),
    ("recycle_days", "回收站保留", "7 天"),
    ("export_days", "导出链接有效期", "7 天"),
)
SOURCE_LABELS = {"ui": "界面配置", "arg": "启动参数"}

_PREVIEW_LOCK = threading.Lock()
_PREVIEWS = {}          # token -> {"criteria": {...}, "expires": ts}
_PREVIEW_TTL = 600


class Budget:
    """单轮释放上限：文件删除累计到这个值就停，下一轮继续。"""

    def __init__(self, limit=ROUND_BUDGET_BYTES):
        self.limit = max(0, int(limit))
        self.used = 0

    def left(self):
        return max(0, self.limit - self.used)

    def spend(self, nbytes):
        self.used += max(0, int(nbytes or 0))

    def exhausted(self):
        return self.used >= self.limit


def _dirs():
    """ARTIFACTS / LOG_DIR live in testapi so --artifact / env overrides win."""
    import testapi
    return testapi.ARTIFACTS, testapi.LOG_DIR


def _now(now=None):
    return time.time() if now is None else float(now)


# ---- policy ---------------------------------------------------------------
def effective(store):
    """DB policy over built-in defaults; values are float/int already."""
    values = {key: spec[2] for key, spec in POLICY_SPEC.items()}
    rows = store.policy_rows()
    for key, row in rows.items():
        if key not in values:
            continue
        try:
            values[key] = float(row.get("value") or 0)
        except (TypeError, ValueError):
            continue
    return values


def policy_sources(store):
    rows = store.policy_rows()
    return {key: (row.get("source") or "arg") for key, row in rows.items()}


def seed(store, defaults, source="arg"):
    """启动参数只作首次默认值；已有配置以库里的为准。"""
    clean = {}
    for key, spec in POLICY_SPEC.items():
        if key in (defaults or {}) and defaults[key] is not None:
            clean[key] = defaults[key]
        else:
            clean[key] = spec[2]
    return store.policy_seed(clean, source=source)


def policy_view(store):
    values = effective(store)
    sources = policy_sources(store)
    rows_by_key = store.policy_rows()
    rows = []
    for key, (label, unit, default, editable, _low) in POLICY_SPEC.items():
        rows.append({
            "key": key, "label": label, "unit": unit, "value": values[key],
            "editable": editable,
            "source": SOURCE_LABELS.get(sources.get(key, ""), "默认值"),
            "updated_at": float((rows_by_key.get(key) or {}).get(
                "updated_at") or 0),
        })
    rows += [{"key": key, "label": label, "value": text, "unit": "",
              "editable": False, "source": "固定", "updated_at": 0}
             for key, label, text in FIXED_RULES]
    return {"ok": True, "items": rows, "values": values,
            "warnings": _day_warnings(values)}


def refresh_hub_policy(hub):
    """把库里的策略刷到 Hub，供 5 分钟热生效与看板复用。"""
    values = effective(hub.store)
    hub.policy = values
    hub.keep_days = int(values.get("keep_days") or 0)
    hub.artifact_days = float(values.get("video_days") or 0)
    hub.artifact_gb = float(values.get("video_gb") or 0)
    hub.log_days = float(values.get("log_days") or 0)
    hub.log_gb = float(values.get("log_gb") or 0)
    return values


def _day_warnings(values):
    warns = []
    for key, label in (("keep_days", "性能打点"), ("video_days", "失败录像"),
                       ("log_days", "失败日志")):
        days = float(values.get(key) or 0)
        if 0 < days < MIN_DAYS_WARNING:
            warns.append({"key": key, "level": "danger",
                          "text": "%s保留 %g 天，低于 %d 天红线，可能丢失证据"
                                  % (label, days, MIN_DAYS_WARNING)})
    return warns


def _coerce(key, raw):
    label, unit, _default, editable, low = POLICY_SPEC[key]
    if not editable:
        raise ValueError("policy_key_readonly")
    if raw is None or raw == "":
        raise ValueError("policy_value_required")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError("policy_value_invalid")
    if value < low:
        raise ValueError("policy_value_too_small")
    if key in ("keep_days", "video_days", "log_days", "log_keep", "video_keep"):
        value = int(round(value))
    if value > 36500:
        raise ValueError("policy_value_too_large")
    return value


def save_policy(store, values, actor):
    """只写界面传上来的白名单字段；逐项审计并返回低于 7 天的红字警告。"""
    old = effective(store)
    clean = {}
    for key, raw in (values or {}).items():
        if key in POLICY_SPEC:
            clean[key] = _coerce(key, raw)
    if not clean:
        raise ValueError("policy_empty")
    store.policy_set(clean, source="ui",
                     actor_id=int(actor.get("person_id") or 0),
                     actor_name=actor.get("name") or "")
    for key, value in clean.items():
        if float(old.get(key) or 0) != float(value):
            store.audit_add(
                "policy", key,
                "%s：%g → %g（%s）" % (POLICY_SPEC[key][0], old.get(key, 0),
                                      value, POLICY_SPEC[key][1]),
                actor_id=int(actor.get("person_id") or 0),
                actor_name=actor.get("name") or "")
    merged = dict(old)
    merged.update(clean)
    return {"ok": True, "values": merged, "warnings": _day_warnings(merged)}


# ---- impact preview --------------------------------------------------------
def _run_started_map(store):
    with store.lock:
        rows = store.db.execute(
            "SELECT id, started_at, status, evidence_pin FROM runs").fetchall()
    return {r["id"]: {"started_at": float(r["started_at"] or 0),
                      "status": r["status"],
                      "pin": int(r["evidence_pin"] or 0)} for r in rows}


def _group_files(directory, pattern, suffix_re):
    groups = {}
    for path in Path(directory).glob(pattern):
        match = suffix_re.match(path.name)
        if not match:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        groups.setdefault(match.group(1), []).append((path, size))
    return groups


_VIDEO_GROUP_RE = re.compile(r"^([0-9]{8}-[0-9]{6}-[0-9a-f]{4})(?:-\d{2})?\.mp4$")
_LOG_GROUP_RE = re.compile(r"^([0-9]{8}-[0-9]{6}-[0-9a-f]{4})(?:-\d{2})?\.log\.gz$")


def preview_policy(store, values, now=None):
    """改之前先看影响：会删多少行/多少组/多少字节。只统计，不删。"""
    now = _now(now)
    base = effective(store)
    cand = dict(base)
    for key, raw in (values or {}).items():
        if key in POLICY_SPEC:
            try:
                cand[key] = _coerce(key, raw)
            except ValueError:
                continue
    started = _run_started_map(store)
    artifacts, logs_dir = _dirs()
    video_groups = _group_files(artifacts, "*.mp4", _VIDEO_GROUP_RE)
    log_groups = _group_files(logs_dir, "*.log.gz", _LOG_GROUP_RE)

    def hit(groups, days, statuses=("fail",)):
        cutoff = now - float(days or 0) * 86400
        picked = [rid for rid in groups
                  if rid in started and started[rid]["status"] in statuses
                  and not started[rid]["pin"]
                  and float(days or 0) > 0
                  and started[rid]["started_at"] < cutoff]
        size = sum(s for rid in picked for _, s in groups[rid])
        return len(picked), size

    days = float(cand.get("keep_days") or 0)
    with store.lock:
        rows = store.db.execute(
            "SELECT COUNT(*) FROM samples WHERE ts<?", (now - days * 86400,)
        ).fetchone()[0] if days > 0 else 0
    vgroups, vbytes = hit(video_groups, cand.get("video_days"))
    lgroups, lbytes = hit(log_groups, cand.get("log_days"))
    return {"ok": True, "values": cand,
            "points_rows": int(rows or 0),
            "video_groups": vgroups, "video_bytes": vbytes,
            "log_groups": lgroups, "log_bytes": lbytes,
            "warnings": _day_warnings(cand)}


# ---- cleanup ---------------------------------------------------------------
def _delete_video_group(store, artifacts, run_id):
    freed = 0
    for path in Path(artifacts).glob(run_id + "*.mp4"):
        try:
            size = path.stat().st_size
            path.unlink()
            freed += size
        except OSError:
            continue
    store.expire_video_group(run_id)
    return freed


def _delete_log_group(store, logs_dir, run_id):
    freed = 0
    for path in Path(logs_dir).glob(run_id + "*.log.gz"):
        try:
            size = path.stat().st_size
            path.unlink()
            freed += size
        except OSError:
            continue
    store.expire_log_group(run_id)
    return freed


def _has_files(directory, run_id, suffix):
    for path in Path(directory).glob(run_id + "*" + suffix):
        return True
    return False


def _prune_by_count(store, now, budget, report):
    """按数量保留：fail 日志每项目 50 条、fail 录像每用例 3 次。

    全库按执行时间倒序，同一项目/用例内超出的最旧记录直接删（自动清理
    不入回收站）；证据标记和 running 的 run 已在查询里排除。
    """
    values = effective(store)
    artifacts, logs_dir = _dirs()
    runs = store.retention_runs("fail")

    groups = {}
    for row in runs:
        if _has_files(logs_dir, row["id"], ".log.gz"):
            key = int(row.get("project_id") or 0)
            groups.setdefault(key, []).append(row)
    keep = int(values.get("log_keep") or 0)
    for items in groups.values():
        for row in items[keep:]:
            if budget.exhausted():
                return
            freed = _delete_log_group(store, logs_dir, row["id"])
            budget.spend(freed)
            report["logs_removed"] += 1
            report["freed_bytes"] += freed

    groups = {}
    for row in runs:
        if _has_files(artifacts, row["id"], ".mp4"):
            groups.setdefault(int(row["case_id"] or 0), []).append(row)
    keep = int(values.get("video_keep") or 0)
    for items in groups.values():
        for row in items[keep:]:
            if budget.exhausted():
                return
            freed = _delete_video_group(store, artifacts, row["id"])
            budget.spend(freed)
            report["videos_removed"] += 1
            report["freed_bytes"] += freed


def _purge_points(store, now, report):
    values = effective(store)
    days = float(values.get("keep_days") or 0)
    if days <= 0:
        return
    cutoff = now - days * 86400
    buckets, deleted = store.aggregate_samples(cutoff, 60, now)
    report["minute_buckets"] = buckets
    report["points_removed"] = deleted
    report["minute_removed"] = store.purge_minute_samples(
        now - MINUTE_KEEP_DAYS * 86400)


def _purge_media(store, now, budget, report):
    """年龄和容量双口径；复用一期已自测过的 purge_artifacts / purge_logs。"""
    import testapi
    values = effective(store)
    gone = testapi.purge_artifacts(
        store, values.get("video_days", 0), values.get("video_gb", 0),
        budget=budget, now=now)
    report["videos_removed"] += len(gone["removed"])
    report["freed_bytes"] += gone["freed_bytes"]
    gone = testapi.purge_logs(
        store, values.get("log_days", 0), values.get("log_gb", 0),
        budget=budget, now=now)
    report["logs_removed"] += len(gone["removed"])
    report["freed_bytes"] += gone["freed_bytes"]


def _purge_non_fail(store, now, budget, report):
    """非 fail 结单即删：补扫历史残留（新结单在 _run_result 已即时删）。"""
    artifacts, logs_dir = _dirs()
    started = _run_started_map(store)
    for path in Path(artifacts).glob("*.mp4"):
        match = _VIDEO_GROUP_RE.match(path.name)
        if not match:
            continue
        info = started.get(match.group(1))
        if not info or info["pin"] or info["status"] in ("fail", "running"):
            continue
        if budget.exhausted():
            return
        freed = _delete_video_group(store, artifacts, match.group(1))
        budget.spend(freed)
        report["videos_removed"] += 1
        report["freed_bytes"] += freed
    for path in Path(logs_dir).glob("*.log.gz"):
        match = _LOG_GROUP_RE.match(path.name)
        if not match:
            continue
        info = started.get(match.group(1))
        if not info or info["pin"] or info["status"] in ("fail", "running"):
            continue
        if budget.exhausted():
            return
        freed = _delete_log_group(store, logs_dir, match.group(1))
        budget.spend(freed)
        report["logs_removed"] += 1
        report["freed_bytes"] += freed


def _purge_recycle(store, now, budget, report):
    rows = store.recycle_expired(now)
    dropped = []
    for row in rows:
        if budget.exhausted():
            break
        path = RECYCLE_DIR / row["batch"] / row["file"]
        try:
            size = path.stat().st_size
            path.unlink()
        except OSError:
            size = 0
        budget.spend(size)
        report["recycle_removed"] += 1
        report["freed_bytes"] += size
        dropped.append(row["id"])
    if dropped:
        store.recycle_drop(dropped)


def _purge_exports(store, now, budget, report):
    for job in store.export_expired(now):
        if budget.exhausted():
            return
        path = Path(job.get("path") or "")
        try:
            size = path.stat().st_size
            path.unlink()
        except OSError:
            size = 0
        budget.spend(size)
        store.export_drop(job["id"])
        report["exports_removed"] += 1
        report["freed_bytes"] += size


def run_cleanup(hub, now=None, trigger="auto", budget_bytes=ROUND_BUDGET_BYTES):
    """一轮清理：聚合 → 点数 → 条数 → 年龄/容量 → 残留 → 回收站/导出。

    固定 6 小时一轮、单轮最多 5 GB；自动清理绝不进回收站。
    """
    store = hub.store
    now = _now(now)
    budget = Budget(budget_bytes)
    report = {"trigger": trigger, "at": now, "points_removed": 0,
              "minute_buckets": 0, "minute_removed": 0,
              "videos_removed": 0, "logs_removed": 0,
              "recycle_removed": 0, "exports_removed": 0,
              "freed_bytes": 0, "budget_hit": False}
    try:
        _purge_points(store, now, report)
    except Exception as exc:  # noqa: BLE001 - 清理失败不能杀服务
        report["points_error"] = str(exc)
    for step in (_prune_by_count, _purge_media, _purge_non_fail,
                 _purge_recycle, _purge_exports):
        try:
            step(store, now, budget, report)
        except Exception as exc:  # noqa: BLE001
            report.setdefault("errors", []).append("%s: %s" % (step.__name__, exc))
        if budget.exhausted():
            break
    report["budget_hit"] = budget.exhausted()
    report["freed_bytes"] = budget.used
    store.flag_set("last_cleanup_at", now)
    store.flag_set("last_cleanup_report", json.dumps(report, ensure_ascii=False))
    return report


def last_cleanup(store):
    raw = store.flag_get("last_cleanup_report", "")
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


# ---- manual cleanup + recycle bin -----------------------------------------
def _closed_run_rows(store):
    with store.lock:
        rows = store.db.execute(
            "SELECT r.id, r.case_id, r.status, r.started_at, r.ended_at, "
            "r.version_id, r.video, r.video_state, r.log_state, "
            "r.evidence_pin, c.project_id, c.title AS case_title "
            "FROM runs r LEFT JOIN cases c ON c.id=r.case_id "
            "WHERE r.status<>'running' AND IFNULL(r.evidence_pin,0)=0 "
            "ORDER BY r.started_at DESC").fetchall()
    return [dict(r) for r in rows]


def _criteria_match(row, criteria):
    if criteria.get("project_id") and \
            int(row.get("project_id") or 0) != int(criteria["project_id"]):
        return False
    if criteria.get("version_id") and \
            int(row.get("version_id") or 0) != int(criteria["version_id"]):
        return False
    before = float(criteria.get("before") or 0)
    if before and float(row.get("started_at") or 0) >= before:
        return False
    return True


def _scan_manual(store, criteria, now):
    artifacts, logs_dir = _dirs()
    kind = criteria.get("kind") or "all"
    items, total, total_files = [], 0, 0
    for row in _closed_run_rows(store):
        if not _criteria_match(row, criteria):
            continue
        files = []
        if kind in ("all", "video"):
            for path in Path(artifacts).glob(row["id"] + "*.mp4"):
                try:
                    files.append({"kind": "video", "file": path.name,
                                  "bytes": path.stat().st_size})
                except OSError:
                    continue
        if kind in ("all", "log"):
            for path in Path(logs_dir).glob(row["id"] + "*.log.gz"):
                try:
                    files.append({"kind": "log", "file": path.name,
                                  "bytes": path.stat().st_size})
                except OSError:
                    continue
        if not files:
            continue
        size = sum(f["bytes"] for f in files)
        items.append({"run_id": row["id"], "case_id": row["case_id"],
                      "case_title": row.get("case_title") or "",
                      "status": row["status"],
                      "started_at": row.get("started_at") or 0,
                      "files": files, "bytes": size})
        total += size
        total_files += len(files)
    return items, total, total_files


def manual_preview(store, criteria, now=None):
    """手动清理先预览：列出将要移入回收站的整组文件与字节数。"""
    now = _now(now)
    items, total, total_files = _scan_manual(store, criteria, now)
    token = secrets.token_hex(8)
    with _PREVIEW_LOCK:
        for old, entry in list(_PREVIEWS.items()):
            if entry["expires"] < now:
                _PREVIEWS.pop(old, None)
        _PREVIEWS[token] = {"criteria": dict(criteria or {}),
                            "expires": now + _PREVIEW_TTL}
    return {"ok": True, "token": token, "expires_in": _PREVIEW_TTL,
            "items": items, "groups": len(items), "files": total_files,
            "bytes": total}


def _take_preview(token, criteria):
    now = time.time()
    with _PREVIEW_LOCK:
        entry = _PREVIEWS.pop(token or "", None)
    if not entry or entry["expires"] < now:
        raise ValueError("preview_expired")
    return entry["criteria"]


def manual_execute(store, token, criteria, actor, now=None):
    """确认后整组移入回收站（7 天可恢复），并写审计。"""
    now = _now(now)
    stored = _take_preview(token, criteria)
    items, _total, _files = _scan_manual(store, stored, now)
    batch = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + \
        uuid.uuid4().hex[:6]
    target = RECYCLE_DIR / batch
    target.mkdir(parents=True, exist_ok=True)
    artifacts, logs_dir = _dirs()
    moved = 0
    freed = 0
    for item in items:
        for entry in item["files"]:
            source = (Path(logs_dir) if entry["kind"] == "log"
                      else Path(artifacts)) / entry["file"]
            try:
                shutil.move(str(source), str(target / entry["file"]))
            except (OSError, shutil.Error):
                continue
            store.recycle_add(
                batch, item["run_id"], entry["kind"], entry["file"],
                entry["bytes"], now + RECYCLE_KEEP_DAYS * 86400,
                actor_id=int(actor.get("person_id") or 0),
                actor_name=actor.get("name") or "", now=now)
            moved += 1
            freed += int(entry["bytes"] or 0)
    # 整组移走后，DB 立刻标成已过期，结果页不会给出坏链接。
    for item in items:
        if any(f["kind"] == "video" for f in item["files"]):
            store.expire_video_group(item["run_id"])
        if any(f["kind"] == "log" for f in item["files"]):
            store.expire_log_group(item["run_id"])
    store.audit_add(
        "manual_purge", batch,
        "手动清理 %d 组 / %d 个文件 / %.1f MB，进入回收站"
        % (len(items), moved, freed / 1048576.0),
        actor_id=int(actor.get("person_id") or 0),
        actor_name=actor.get("name") or "", now=now)
    return {"ok": True, "batch": batch, "files": moved, "bytes": freed,
            "groups": len(items),
            "expires_at": now + RECYCLE_KEEP_DAYS * 86400}


def recycle_batches(store):
    rows = store.recycle_list()
    batches = {}
    for row in rows:
        entry = batches.setdefault(row["batch"], {
            "batch": row["batch"], "files": 0, "bytes": 0,
            "deleted_at": row["deleted_at"], "expires_at": row["expires_at"],
            "actor_name": row.get("actor_name") or "", "run_ids": []})
        entry["files"] += 1
        entry["bytes"] += int(row["size"] or 0)
        if row["run_id"] not in entry["run_ids"]:
            entry["run_ids"].append(row["run_id"])
    return sorted(batches.values(), key=lambda b: b["deleted_at"], reverse=True)


def restore_batch(store, batch, actor, now=None):
    """误删整组恢复：文件搬回原目录，DB 状态回到 uploaded。"""
    now = _now(now)
    rows = store.recycle_batch(batch)
    if not rows:
        raise ValueError("batch_not_found")
    artifacts, logs_dir = _dirs()
    restored, failed = [], 0
    for row in rows:
        source = RECYCLE_DIR / batch / row["file"]
        target = (Path(logs_dir) if row["kind"] == "log"
                  else Path(artifacts)) / row["file"]
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(target))
        except (OSError, shutil.Error):
            failed += 1
            continue
        restored.append(row)
    vids = {r["run_id"] for r in restored if r["kind"] == "video"}
    logs = {r["run_id"] for r in restored if r["kind"] == "log"}
    for run_id in vids:
        names = sorted(r["file"] for r in restored
                       if r["run_id"] == run_id and r["kind"] == "video")
        primary = run_id + ".mp4"
        store.restore_video_group(
            run_id, primary if primary in names else (names[0] if names else ""))
    for run_id in logs:
        segments = []
        for row in restored:
            if row["run_id"] != run_id or row["kind"] != "log":
                continue
            match = re.match(r"^.*-(\d{2})\.log\.gz$", row["file"])
            segments.append((int(match.group(1)) if match else 0,
                             row["file"], int(row["size"] or 0)))
        store.restore_log_group(run_id, segments)
    store.recycle_mark_restored([r["id"] for r in restored], now=now)
    store.audit_add(
        "recycle_restore", batch,
        "恢复 %d 个文件（失败 %d）" % (len(restored), failed),
        actor_id=int(actor.get("person_id") or 0),
        actor_name=actor.get("name") or "", now=now)
    return {"ok": True, "batch": batch, "restored": len(restored),
            "failed": failed}


# ---- export ---------------------------------------------------------------
def export_criteria(params):
    """按项目 / 版本 / 时间筛选；时间用 epoch 秒，空表示不限。"""
    return {"project_id": int(params.get("project_id") or 0),
            "version_id": int(params.get("version_id") or 0),
            "date_from": float(params.get("date_from") or 0),
            "date_to": float(params.get("date_to") or 0)}


def _export_runs(store, criteria):
    where = ["r.status NOT IN ('running','cancelled')"]
    args = []
    if criteria.get("project_id"):
        where.append("c.project_id=?")
        args.append(int(criteria["project_id"]))
    if criteria.get("version_id"):
        where.append("r.version_id=?")
        args.append(int(criteria["version_id"]))
    if criteria.get("date_from"):
        where.append("r.started_at>=?")
        args.append(float(criteria["date_from"]))
    if criteria.get("date_to"):
        where.append("r.started_at<?")
        args.append(float(criteria["date_to"]))
    with store.lock:
        rows = store.db.execute(
            "SELECT r.id, r.status, r.started_at, r.ended_at, r.note, "
            "c.title AS case_title, c.case_no, c.project_id, "
            "p.name AS person_name, s.name AS station_name, "
            "v.name AS version_name FROM runs r "
            "LEFT JOIN cases c ON c.id=r.case_id "
            "LEFT JOIN persons p ON p.id=r.person_id "
            "LEFT JOIN stations s ON s.id=r.station_id "
            "LEFT JOIN project_versions v ON v.id=r.version_id "
            "WHERE " + " AND ".join(where) +
            " ORDER BY r.started_at", args).fetchall()
    return [dict(r) for r in rows]


def export_size(store, criteria):
    """单次上限 20GB：先算总大小，超了直接拒绝，不落半成品。"""
    artifacts, logs_dir = _dirs()
    total, files = 0, 0
    for run in _export_runs(store, criteria):
        for directory, suffix in ((artifacts, ".mp4"), (logs_dir, ".log.gz")):
            for path in Path(directory).glob(run["id"] + "*" + suffix):
                try:
                    total += path.stat().st_size
                    files += 1
                except OSError:
                    continue
    return total, files


def create_export(hub, criteria, actor, now=None):
    store = hub.store
    now = _now(now)
    total, files = export_size(store, criteria)
    if total > EXPORT_MAX_BYTES:
        raise ValueError("export_too_large")
    job_id = time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + \
        uuid.uuid4().hex[:6]
    job = {"id": job_id, "status": "building",
           "project_id": criteria.get("project_id", 0),
           "version_id": criteria.get("version_id", 0),
           "date_from": criteria.get("date_from", 0),
           "date_to": criteria.get("date_to", 0),
           "bytes": 0, "runs": 0, "files": files, "created_at": now,
           "expires_at": now + EXPORT_KEEP_DAYS * 86400,
           "created_by": int(actor.get("person_id") or 0),
           "created_by_name": actor.get("name") or ""}
    store.export_add(job)
    store.audit_add("export", job_id,
                    "导出 %d 个文件 / %.1f MB" % (files, total / 1048576.0),
                    actor_id=int(actor.get("person_id") or 0),
                    actor_name=actor.get("name") or "", now=now)
    threading.Thread(target=_build_export, args=(store, job_id, criteria),
                     daemon=True).start()
    return job


def _zip_add(zf, arcname, path, manifest):
    """流式写入并同时算 SHA256，避免把整段录像读进内存。"""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source, zf.open(arcname, "w") as target:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            target.write(chunk)
            size += len(chunk)
    manifest.append({"path": arcname, "bytes": size,
                     "sha256": digest.hexdigest()})
    return size


def _csv_text(runs, files_by_run):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["run_id", "project_id", "version", "case_no", "case_title",
                     "person", "station", "status", "started_at", "ended_at",
                     "note", "video_files", "log_files"])
    for run in runs:
        vids, logs = files_by_run.get(run["id"], ([], []))
        writer.writerow([
            run["id"], run.get("project_id") or "", run.get("version_name") or "",
            run.get("case_no") or "", run.get("case_title") or "",
            run.get("person_name") or "", run.get("station_name") or "",
            run.get("status") or "", run.get("started_at") or "",
            run.get("ended_at") or "", (run.get("note") or "").replace("\n", " "),
            ";".join(vids), ";".join(logs)])
    return buffer.getvalue()


def _build_export(store, job_id, criteria):
    artifacts, logs_dir = _dirs()
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    final = EXPORT_DIR / (job_id + ".zip")
    part = EXPORT_DIR / (job_id + ".zip.part")
    manifest = []
    try:
        runs = _export_runs(store, criteria)
        files_by_run = {}
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as zf:
            for run in runs:
                video_names, log_names = [], []
                for path in sorted(Path(artifacts).glob(run["id"] + "*.mp4")):
                    arcname = "%s/video/%s" % (run["id"], path.name)
                    _zip_add(zf, arcname, path, manifest)
                    video_names.append(path.name)
                for path in sorted(Path(logs_dir).glob(run["id"] + "*.log.gz")):
                    arcname = "%s/logs/%s" % (run["id"], path.name)
                    _zip_add(zf, arcname, path, manifest)
                    log_names.append(path.name)
                files_by_run[run["id"]] = (video_names, log_names)
            csv_bytes = _csv_text(runs, files_by_run).encode("utf-8-sig")
            zf.writestr("results.csv", csv_bytes)
            manifest.append({"path": "results.csv", "bytes": len(csv_bytes),
                             "sha256": hashlib.sha256(csv_bytes).hexdigest()})
            body = json.dumps({"job": job_id, "generated_at": time.time(),
                               "runs": len(runs), "files": manifest},
                              ensure_ascii=False, indent=2)
            data = body.encode("utf-8")
            zf.writestr("manifest.json", data)
        os.replace(str(part), str(final))
        store.export_update(job_id, {
            "status": "ready", "path": str(final),
            "bytes": final.stat().st_size, "runs": len(runs),
            "files": len(manifest), "finished_at": time.time()})
    except Exception as exc:  # noqa: BLE001 - 导出失败只影响这个任务
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        store.export_update(job_id, {"status": "failed",
                                     "error": str(exc)[:500],
                                     "finished_at": time.time()})


def export_download(store, job_id):
    job = store.export_get(job_id)
    if not job:
        raise ValueError("export_not_found")
    if job.get("status") != "ready":
        raise ValueError("export_not_ready")
    if float(job.get("expires_at") or 0) and \
            float(job["expires_at"]) < time.time():
        raise ValueError("export_expired")
    path = Path(job.get("path") or "")
    if not path.is_file():
        raise ValueError("export_file_missing")
    return job, path


def archive_status(store):
    """归档接口占位：没有 NAS / 外挂盘时返回未配置，前端据此隐藏入口。"""
    target = store.flag_get("archive_target", "")
    return {"configured": bool(target), "target": target,
            "supported": False,
            "message": "未检测到 NAS 或外挂盘；接口已预留，接入后再启用归档"}


# ---- emergency mode -------------------------------------------------------
def emergency_state(store, now=None):
    """容量到 95% 或磁盘只剩 10GB：停新录像，日志和打点照常。"""
    artifacts, _logs = _dirs()
    try:
        usage = shutil.disk_usage(str(artifacts))
        total, free = usage.total, usage.free
    except OSError:
        total = free = 0
    used_pct = (100.0 * (total - free) / total) if total else 0.0
    reasons = []
    if total and used_pct >= DISK_DANGER_PCT:
        reasons.append("disk_used_95")
    if total and free < DISK_FREE_DANGER_BYTES:
        reasons.append("disk_free_10gb")
    state = {"active": bool(reasons), "reasons": reasons,
             "disk_total": total, "disk_free": free,
             "disk_used_pct": round(used_pct, 1),
             "pause_recordings": bool(reasons),
             "thresholds": {"used_pct": DISK_DANGER_PCT,
                            "free_gb": DISK_FREE_DANGER_BYTES / 1024 ** 3}}
    store.flag_set("emergency_active", "1" if state["active"] else "0",
                   now=_now(now))
    store.flag_set("emergency_reasons", ",".join(reasons), now=_now(now))
    return state


def guard_new_recording(store):
    """录制开始前调用：紧急模式下拒绝新录像，已有证据一律不动。"""
    state = emergency_state(store)
    if state["active"]:
        raise EmergencyPause(state)
    return state


class EmergencyPause(Exception):
    def __init__(self, state):
        Exception.__init__(self, "emergency_recording_paused")
        self.state = state


def summary(store):
    """启动打印用的实际生效策略（含来源）。"""
    values = effective(store)
    sources = policy_sources(store)
    return {
        "points": "keep %g days" % values["keep_days"],
        "videos": "days %g, cap %g GB, per case %d"
                  % (values["video_days"], values["video_gb"],
                     int(values["video_keep"])),
        "logs": "days %g, cap %g GB, per project %d"
                % (values["log_days"], values["log_gb"],
                   int(values["log_keep"])),
        "minute_days": MINUTE_KEEP_DAYS,
        "sources": {key: SOURCE_LABELS.get(src, src)
                    for key, src in sources.items()},
        "fixed": {"cleanup_hours": 6, "round_budget_gb": 5,
                  "recycle_days": RECYCLE_KEEP_DAYS,
                  "export_days": EXPORT_KEEP_DAYS},
    }
