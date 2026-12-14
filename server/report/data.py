"""Read-only data collection for the test report.

Everything here only SELECTs business tables.  The report layer writes just
test_reports and the generated files, so collecting twice is harmless.
"""

import math
from datetime import datetime

from .names import (ReportError, epoch, fmt_day, fmt_minute, parse_cutoff,
                    parse_day)

VALID_STATUSES = ("pass", "fail", "blocked", "skip", "duplicate")
STATUS_LABELS = {"pass": "通过", "fail": "失败", "blocked": "阻塞",
                 "skip": "跳过", "duplicate": "重复", "未执行": "未执行"}
SEVERITY_MAP = {"blocker": "致命", "critical": "严重", "major": "一般",
                "minor": "提示", "trivial": "建议"}
SEVERITY_ORDER = ("致命", "严重", "一般", "提示", "建议")
BUG_STATE_LABELS = {"pending": "待确认", "confirmed": "已确认",
                    "fixing": "修复中", "verifying": "待验证",
                    "closed": "已关闭", "rejected": "已拒绝"}


def _mean(values):
    vals = [float(v) for v in values if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _p95(values):
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return None
    idx = max(0, min(len(vals) - 1, int(math.ceil(0.95 * len(vals))) - 1))
    return round(vals[idx], 2)


def _ratio(part, total):
    return (part / float(total)) if total else None


def _segments(value, count=3):
    parts = [p.strip() for p in str(value or "").replace("\\", "/").split("/")
             if p.strip()]
    return (parts + ["—"] * count)[:count]


def _first_segment(value):
    return _segments(value, 1)[0]


def _runs(store, version_id, start, end):
    with store.lock:
        rows = store.db.execute(
            "SELECT r.*, c.case_no, c.title AS case_title, c.module_l1, "
            "c.case_type, c.project_id AS case_project_id "
            "FROM runs r LEFT JOIN cases c ON c.id=r.case_id "
            "WHERE r.kind='case' AND r.version_id=? AND r.ended_at IS NOT NULL "
            "AND r.ended_at>=? AND r.ended_at<? "
            "AND r.status IN ('pass','fail','blocked','skip','duplicate') "
            "ORDER BY r.ended_at",
            (int(version_id), float(start), float(end))).fetchall()
    return [dict(r) for r in rows]


def _cancelled_count(store, version_id, start, end):
    with store.lock:
        return int(store.db.execute(
            "SELECT COUNT(*) FROM runs WHERE kind='case' AND version_id=? "
            "AND status='cancelled' AND ended_at IS NOT NULL "
            "AND ended_at>=? AND ended_at<?",
            (int(version_id), float(start), float(end))).fetchone()[0])


def _persons(store):
    with store.lock:
        rows = store.db.execute("SELECT id,name FROM persons").fetchall()
    return {int(r["id"]): (r["name"] or "") for r in rows}


def _bugs(store, project_id, version_id, start, cutoff):
    with store.lock:
        rows = store.db.execute(
            "SELECT b.*, r.version_id AS run_version_id, "
            "p.name AS reporter_name "
            "FROM bugs b LEFT JOIN runs r ON r.id=b.run_id AND b.run_id<>'' "
            "LEFT JOIN persons p ON p.id=b.reporter_person_id "
            "WHERE COALESCE(b.deleted_at,0)=0 AND b.created_at>=? "
            "AND b.created_at<=? AND (b.project_id=? OR b.project_id=0) "
            "AND (b.run_id='' OR r.id IS NULL OR r.version_id=?) "
            "ORDER BY b.created_at, b.id",
            (float(start), float(cutoff), int(project_id),
             int(version_id))).fetchall()
    return [dict(r) for r in rows]


def _network_cases(cases, runs):
    latest = {}
    for run in runs:
        latest[int(run.get("case_id") or 0)] = run
    items, counts = [], {"pass": 0, "fail": 0, "blocked": 0, "skip": 0,
                         "duplicate": 0, "未执行": 0}
    for case in cases:
        if (case.get("module_l1") or "") != "网络异常":
            continue
        run = latest.get(int(case.get("id") or 0))
        status = (run or {}).get("status") or "未执行"
        if status not in counts:
            status = "未执行"
        counts[status] += 1
        note = []
        if run:
            if run.get("block_type"):
                note.append("block_type: %s" % run["block_type"])
            if run.get("skip_reason"):
                note.append("跳过原因: %s" % run["skip_reason"])
            if run.get("note"):
                note.append("备注: %s" % run["note"])
        items.append({
            "case_no": case.get("case_no") or "",
            "title": case.get("title") or "",
            "status": status,
            "note": "；".join(note) if note else "参数未记录",
            "run_id": (run or {}).get("id") or "",
        })
    return items, counts


def _module_rows(cases, runs):
    by_id = {int(c.get("id") or 0): c for c in cases}
    buckets = {}
    for run in runs:
        case = by_id.get(int(run.get("case_id") or 0))
        module = ((case or {}).get("module_l1") or "未标注").strip() or "未标注"
        bucket = buckets.setdefault(module, {s: 0 for s in VALID_STATUSES})
        bucket[run["status"]] += 1
    rows = []
    for name, counts in buckets.items():
        total = sum(counts.values())
        if not total:
            continue
        valid = counts["pass"] + counts["fail"]
        ratio = (counts["fail"] / float(valid)) if valid else None
        rows.append({"module": name, "counts": counts, "total": total,
                     "valid": valid, "ratio": ratio})
    rows.sort(key=lambda r: (r["ratio"] is None,
                             -(r["ratio"] or 0.0), -r["valid"],
                             -r["total"], r["module"]))
    return rows


def _session_ids_for_module(runs, cases, module):
    by_id = {int(c.get("id") or 0): c for c in cases}
    out = []
    for run in runs:
        case = by_id.get(int(run.get("case_id") or 0))
        if ((case or {}).get("module_l1") or "未标注") != module:
            continue
        sid = run.get("session_id") or ""
        if sid and sid not in out:
            out.append(sid)
    return out


def _samples(store, session_ids, cutoff):
    if not session_ids:
        return []
    marks = ",".join("?" for _ in session_ids)
    with store.lock:
        rows = store.db.execute(
            "SELECT session_id,ts,fps,frame_p95_ms,frame_max_ms,cpu_app,"
            "mem_pss_mb,temp_c FROM samples WHERE session_id IN (%s) "
            "AND ts<=? ORDER BY ts" % marks,
            list(session_ids) + [float(cutoff)]).fetchall()
    return [dict(r) for r in rows]


def _sessions(store, session_ids):
    if not session_ids:
        return []
    marks = ",".join("?" for _ in session_ids)
    with store.lock:
        rows = store.db.execute(
            "SELECT * FROM sessions WHERE id IN (%s)" % marks,
            list(session_ids)).fetchall()
    return [dict(r) for r in rows]


def _perf_metrics(store, sessions, samples):
    all_count = len(samples)
    valid = [s for s in samples
             if s.get("fps") is not None and 0 < float(s["fps"]) <= 120]
    per_session = {}
    for s in valid:
        per_session[s["session_id"]] = per_session.get(s["session_id"], 0) + 1
    durations = []
    for sess in sessions:
        started, ended = sess.get("started_at"), sess.get("ended_at")
        if started and ended and float(ended) > float(started):
            durations.append(float(ended) - float(started))
    zero = sum(1 for s in samples if s.get("fps") is not None
               and float(s["fps"]) == 0)
    return {
        "sessions": len(sessions),
        "valid_sessions": sum(1 for n in per_session.values() if n >= 20),
        "valid_samples": len(valid),
        "all_samples": all_count,
        "avg_duration": _mean(durations),
        "fps_mean": _mean([s["fps"] for s in valid]),
        "fps_p95": _p95([s["fps"] for s in valid]),
        "fps_ge30": _ratio(sum(1 for s in valid if float(s["fps"]) >= 30),
                           len(valid)),
        "fps_ge29": _ratio(sum(1 for s in valid if float(s["fps"]) >= 29),
                           len(valid)),
        "frame_p95": _p95([s.get("frame_p95_ms") for s in valid]),
        "frame_max_p95": _p95([s.get("frame_max_ms") for s in valid]),
        "cpu_mean": _mean([s.get("cpu_app") for s in valid]),
        "cpu_p95": _p95([s.get("cpu_app") for s in valid]),
        "mem_mean": _mean([s.get("mem_pss_mb") for s in valid]),
        "mem_p95": _p95([s.get("mem_pss_mb") for s in valid]),
        "mem_max": (round(max(float(s["mem_pss_mb"]) for s in valid
                              if s.get("mem_pss_mb") is not None), 2)
                    if any(s.get("mem_pss_mb") is not None for s in valid)
                    else None),
        "temp_mean": _mean([s.get("temp_c") for s in valid]),
        "temp_p95": _p95([s.get("temp_c") for s in valid]),
        "temp_max": (round(max(float(s["temp_c"]) for s in valid
                               if s.get("temp_c") is not None), 2)
                     if any(s.get("temp_c") is not None for s in valid)
                     else None),
        "zero_ratio": _ratio(zero, all_count),
    }


def _long_session(store, session_id, version_id, start, cutoff):
    with store.lock:
        row = store.db.execute("SELECT * FROM sessions WHERE id=?",
                               (session_id,)).fetchone()
    if not row:
        raise ReportError(404, "session_not_found", "长时会话不存在")
    sess = dict(row)
    with store.lock:
        linked = store.db.execute(
            "SELECT COUNT(*) FROM runs WHERE session_id=? AND version_id=?",
            (session_id, int(version_id))).fetchone()[0]
    if not int(linked):
        raise ReportError(409, "session_not_linked",
                          "该会话不是长时监控或未关联执行记录，不支持生成")
    started = float(sess.get("started_at") or 0)
    ended = float(sess.get("ended_at") or 0)
    if not started or not ended or ended - started < 7200:
        raise ReportError(409, "session_too_short",
                          "长时监控需连续监测不少于 2 小时")
    if started >= float(cutoff) or ended <= float(start):
        raise ReportError(409, "session_out_of_range",
                          "该长时会话与报告周期没有重叠")
    with store.lock:
        rows = store.db.execute(
            "SELECT session_id,ts,fps,frame_p95_ms,frame_max_ms,cpu_app,"
            "mem_pss_mb,temp_c FROM samples WHERE session_id=? AND ts<=? "
            "ORDER BY ts", (session_id, float(cutoff))).fetchall()
    samples = [dict(r) for r in rows]
    if not samples:
        raise ReportError(409, "session_no_samples", "该长时会话没有有效采样")
    hours = {}
    gaps, prev = [], None
    for s in samples:
        ts = float(s["ts"])
        if prev is not None:
            gaps.append(ts - prev)
        prev = ts
        key = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:00")
        bucket = hours.setdefault(key, [])
        bucket.append(s)
    hourly = []
    for key in sorted(hours):
        bucket = hours[key]
        valid = [s for s in bucket
                 if s.get("fps") is not None and 0 < float(s["fps"]) <= 120]
        zero = sum(1 for s in bucket if s.get("fps") is not None
                   and float(s["fps"]) == 0)
        hourly.append({
            "hour": key,
            "samples": len(bucket),
            "fps_mean": _mean([s["fps"] for s in valid]),
            "zero_ratio": _ratio(zero, len(bucket)),
            "mem_mean": _mean([s.get("mem_pss_mb") for s in bucket]),
            "mem_max": (max(float(s["mem_pss_mb"]) for s in bucket
                            if s.get("mem_pss_mb") is not None)
                        if any(s.get("mem_pss_mb") is not None for s in bucket)
                        else None),
            "temp_mean": _mean([s.get("temp_c") for s in bucket]),
            "temp_max": (max(float(s["temp_c"]) for s in bucket
                             if s.get("temp_c") is not None)
                         if any(s.get("temp_c") is not None for s in bucket)
                         else None),
            "cpu_mean": _mean([s.get("cpu_app") for s in bucket]),
        })
    return {
        "session": sess,
        "samples": samples,
        "hourly": hourly,
        "max_gap": max(gaps) if gaps else None,
        "metrics": _perf_metrics(store, [sess], samples),
    }


def _customer_stats(rows):
    severity = {name: 0 for name in SEVERITY_ORDER}
    modules, states = {}, {}
    rejected = 0
    for row in rows:
        severity[row["severity"]] += 1
        module = row.get("module") or "未标注"
        modules[module] = modules.get(module, 0) + 1
        state = row.get("state") or "未标注"
        states[state] = states.get(state, 0) + 1
        if "拒绝" in state:
            rejected += 1
    ordered = sorted(modules.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ordered) > 20:
        head = ordered[:19]
        other = sum(n for _name, n in ordered[19:])
        ordered = head + [("其他", other)]
    return {"severity": severity, "rejected": rejected,
            "closed": None, "modules": ordered, "states": states,
            "total": len(rows)}


def _system_bug_stats(bugs):
    severity = {name: 0 for name in SEVERITY_ORDER}
    closed = {name: 0 for name in SEVERITY_ORDER}
    modules, states = {}, {}
    rejected = unlinked_project = unlinked_run = 0
    for bug in bugs:
        sev = SEVERITY_MAP.get((bug.get("severity") or "").lower(), "")
        if not sev:
            continue
        severity[sev] += 1
        is_closed = (bug.get("state") == "closed"
                     or float(bug.get("closed_at") or 0) > 0)
        if is_closed:
            closed[sev] += 1
        if bug.get("state") == "rejected":
            rejected += 1
        module = _first_segment(bug.get("module_snapshot")) or "未标注"
        modules[module] = modules.get(module, 0) + 1
        state = BUG_STATE_LABELS.get(bug.get("state") or "", "未标注")
        states[state] = states.get(state, 0) + 1
        if int(bug.get("project_id") or 0) == 0:
            unlinked_project += 1
        if not (bug.get("run_id") or ""):
            unlinked_run += 1
    ordered = sorted(modules.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ordered) > 20:
        other = sum(n for _name, n in ordered[19:])
        ordered = ordered[:19] + [("其他", other)]
    return {"severity": severity, "closed": closed, "rejected": rejected,
            "modules": ordered, "states": states,
            "total": sum(severity.values()),
            "unlinked_project": unlinked_project,
            "unlinked_run": unlinked_run}


def _system_bug_list(bugs):
    out = []
    for bug in bugs:
        severity = SEVERITY_MAP.get((bug.get("severity") or "").lower(), "")
        if not severity:
            continue
        title = bug.get("title") or ""
        desc = bug.get("description") or ""
        text = title if not desc else "%s\n%s" % (title, desc)
        module = " / ".join(_segments(bug.get("module_snapshot")))
        state = BUG_STATE_LABELS.get(bug.get("state") or "", "未标注")
        note = "内部编号 %s；状态 %s" % (bug.get("bug_no") or "—", state)
        if bug.get("run_id"):
            note += "；关联执行 %s" % bug["run_id"]
        if int(bug.get("project_id") or 0) == 0:
            note += "；未关联项目"
        if not (bug.get("run_id") or ""):
            note += "；未关联执行记录"
        out.append({
            "bug_no": bug.get("bug_no") or "",
            "module": module,
            "description": text,
            "severity": severity,
            "case_no": bug.get("case_no_snapshot") or "未关联",
            "reporter": bug.get("reporter_name") or "未标注",
            "created_at": fmt_minute(bug.get("created_at")),
            "note": note,
        })
    return out


def collect(store, params, customer_rows=None):
    """Run every query once and return the plain dict the builder consumes."""
    start_dt = parse_day(params.get("date_from"), "date_from")
    end_dt = parse_day(params.get("date_to"), "date_to")
    if end_dt < start_dt:
        raise ReportError(400, "date_range_invalid", "结束日期不能早于开始日期")
    cutoff_dt = parse_cutoff(params.get("cutoff"), end_dt)
    end_exclusive = end_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    start_ts, end_ts = epoch(start_dt), epoch(end_exclusive) + 86400
    cutoff_ts = epoch(cutoff_dt)
    effective_end = min(end_ts, cutoff_ts)

    project_id = int(params.get("project_id") or 0)
    version_id = int(params.get("version_id") or 0)
    project = store.get_project(project_id) if project_id else {}
    version = store.get_version(version_id) if version_id else {}
    if not project:
        raise ReportError(404, "project_not_found", "项目不存在")
    if not version or int(version.get("project_id") or 0) != project_id:
        raise ReportError(404, "version_not_found", "版本不存在或不属于该项目")

    cases, effective_total = store.version_case_rows(
        version_id, enabled=1, limit=1000000)
    runs = _runs(store, version_id, start_ts, effective_end)
    cancelled = _cancelled_count(store, version_id, start_ts, effective_end)
    by_status = {s: 0 for s in VALID_STATUSES}
    for run in runs:
        if run["status"] in by_status:
            by_status[run["status"]] += 1

    case_ids = {int(c.get("id") or 0) for c in cases}
    covered = {int(r.get("case_id") or 0) for r in runs} & case_ids
    coverage = _ratio(len(covered), effective_total)

    day_counts = {}
    for run in runs:
        day = fmt_day(run["ended_at"])
        bucket = day_counts.setdefault(day, {s: 0 for s in VALID_STATUSES})
        bucket[run["status"]] += 1

    module_rows = _module_rows(cases, runs)
    network_items, network_counts = _network_cases(cases, runs)

    perf = []
    for module in (params.get("perf_modules") or [])[:2]:
        session_ids = _session_ids_for_module(runs, cases, module)
        sessions = _sessions(store, session_ids)
        samples = _samples(store, session_ids, effective_end)
        perf.append({"module": module, "session_ids": session_ids,
                     "metrics": _perf_metrics(store, sessions, samples)})
    while len(perf) < 2:
        perf.append(None)

    long_data = None
    long_id = str(params.get("long_session_id") or "").strip()
    if long_id:
        long_data = _long_session(store, long_id, version_id, start_ts,
                                  effective_end)

    if params.get("defect_mode") == "customer":
        if not customer_rows:
            raise ReportError(400, "customer_rows_required", "客户清单没有数据")
        bug_stats = _customer_stats(customer_rows)
        bug_list = customer_rows
    else:
        bugs = _bugs(store, project_id, version_id, start_ts, cutoff_ts)
        bug_stats = _system_bug_stats(bugs)
        bug_list = _system_bug_list(bugs)

    return {
        "project": project, "version": version,
        "date_from": start_dt.strftime("%Y-%m-%d"),
        "date_to": end_dt.strftime("%Y-%m-%d"),
        "cutoff": cutoff_dt.strftime("%Y-%m-%d %H:%M"),
        "start_ts": start_ts, "effective_end": effective_end,
        "defect_mode": params.get("defect_mode") or "system",
        "effective_total": int(effective_total),
        "covered_cases": len(covered), "coverage": coverage,
        "status_counts": by_status, "total_runs": len(runs),
        "cancelled": cancelled, "day_counts": day_counts,
        "module_rows": module_rows, "network_items": network_items,
        "network_counts": network_counts,
        "perf": perf, "long": long_data,
        "bug_stats": bug_stats, "bug_list": bug_list,
        "case_type_counts": _case_type_counts(cases),
        "persons": _persons(store),
        "runs": runs,
    }


def _case_type_counts(cases):
    out = {"func": 0, "perf": 0, "other": 0}
    for case in cases:
        kind = (case.get("case_type") or "").strip()
        if kind == "func":
            out["func"] += 1
        elif kind == "perf":
            out["perf"] += 1
        else:
            out["other"] += 1
    return out
