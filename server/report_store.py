"""test_reports history and report-file storage."""

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from report.names import ReportError, customer_filename, safe_name

_LOCK = threading.Lock()


def reports_dir():
    path = Path(os.environ.get("PERFBOX_REPORTS") or "/data/reports")
    path.mkdir(parents=True, exist_ok=True)
    return path


def report_path(filename):
    name = safe_name(Path(str(filename)).name, 120)
    return reports_dir() / name


def save_atomic(directory, filename, blob):
    """Write a .part file then atomically rename it into place."""
    target = Path(directory) / filename
    part = target.with_suffix(target.suffix + ".part")
    with _LOCK:
        with part.open("wb") as fh:
            fh.write(blob)
        os.replace(part, target)
    return target


def save_customer_source(report_id, blob):
    name = customer_filename(report_id)
    save_atomic(reports_dir(), name, blob)
    return {
        "source_filename": name,
        "source_size": len(blob),
        "source_sha256": hashlib.sha256(blob).hexdigest(),
    }


def _serialize(row):
    item = dict(row)
    item["download_url"] = "/api/test/reports/%d/download" % int(item["id"])
    if item.get("source_filename"):
        item["source_url"] = "/api/test/reports/%d/source" % int(item["id"])
    else:
        item["source_url"] = ""
    item["size_label"] = _size_label(item.get("file_size"))
    item["source_size_label"] = _size_label(item.get("source_size"))
    return item


def _size_label(size):
    size = int(size or 0)
    if size <= 0:
        return "—"
    if size < 1024:
        return "%d B" % size
    if size < 1024 * 1024:
        return "%.1f KB" % (size / 1024.0)
    return "%.1f MB" % (size / (1024.0 * 1024.0))


def create_report(store, fields):
    with store.lock:
        cur = store.db.execute(
            "INSERT INTO test_reports (project_id,version_id,project_name,"
            "version_name,period_start,period_end,cutoff_at,defect_mode,"
            "perf_modules,long_session_id,source_filename,source_size,"
            "source_sha256,filename,file_size,created_by,created_by_name,"
            "created_at,params_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (int(fields.get("project_id") or 0),
             int(fields.get("version_id") or 0),
             fields.get("project_name") or "",
             fields.get("version_name") or "",
             fields.get("period_start") or "",
             fields.get("period_end") or "",
             fields.get("cutoff_at") or "",
             fields.get("defect_mode") or "system",
             json.dumps(fields.get("perf_modules") or [], ensure_ascii=False),
             fields.get("long_session_id") or "",
             fields.get("source_filename") or "",
             int(fields.get("source_size") or 0),
             fields.get("source_sha256") or "",
             fields.get("filename") or "",
             int(fields.get("file_size") or 0),
             int(fields.get("created_by") or 0),
             fields.get("created_by_name") or "",
             float(fields.get("created_at") or time.time()),
             json.dumps(fields.get("params") or {}, ensure_ascii=False)))
        store.db.commit()
        return int(cur.lastrowid)


def update_report(store, report_id, fields):
    allowed = ("source_filename", "source_size", "source_sha256",
               "filename", "file_size")
    keys = [key for key in allowed if key in fields]
    if not keys:
        return
    sql = "UPDATE test_reports SET " + ", ".join("%s=?" % key for key in keys) \
        + " WHERE id=?"
    with store.lock:
        store.db.execute(sql, [fields[key] for key in keys] + [int(report_id)])
        store.db.commit()


def get_report(store, report_id):
    with store.lock:
        row = store.db.execute("SELECT * FROM test_reports WHERE id=?",
                               (int(report_id),)).fetchone()
    return _serialize(row) if row else None


def can_view(principal, report):
    if not report:
        return False
    if principal.get("legacy"):
        return False
    role = principal.get("role")
    if role in ("admin", "lead"):
        return True
    return (role == "tester"
            and report.get("defect_mode") == "system"
            and int(report.get("created_by") or 0) ==
            int(principal.get("person_id") or 0))


def require_view(store, principal, report_id):
    report = get_report(store, report_id)
    if not report:
        raise ReportError(404, "report_not_found", "报告不存在")
    if not can_view(principal, report):
        raise ReportError(403, "forbidden", "当前账号没有该报告的权限")
    return report


def require_admin(principal):
    if principal.get("legacy") or principal.get("role") not in ("admin", "lead"):
        raise ReportError(403, "forbidden", "只有管理员或测试负责人可以操作客户报告")


def list_reports(store, principal, project_id=0, version_id=0, limit=100,
                 offset=0):
    where, args = [], []
    if project_id:
        where.append("project_id=?")
        args.append(int(project_id))
    if version_id:
        where.append("version_id=?")
        args.append(int(version_id))
    if principal.get("role") == "tester":
        where.append("defect_mode='system' AND created_by=?")
        args.append(int(principal.get("person_id") or 0))
    elif principal.get("legacy"):
        return {"total": 0, "items": []}
    sql = "SELECT * FROM test_reports"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
    with store.lock:
        rows = store.db.execute(sql, args + [int(limit), int(offset)]).fetchall()
        total = int(store.db.execute(
            "SELECT COUNT(*) FROM test_reports" +
            (" WHERE " + " AND ".join(where) if where else ""), args).fetchone()[0])
    return {"total": total, "items": [_serialize(r) for r in rows]}


def delete_report(store, principal, report_id):
    require_admin(principal)
    report = get_report(store, report_id)
    if not report:
        raise ReportError(404, "report_not_found", "报告不存在")
    directory = reports_dir()
    removed = []
    for name in (report.get("filename"), report.get("source_filename")):
        if not name:
            continue
        path = directory / Path(name).name
        try:
            if path.exists():
                path.unlink()
                removed.append(path.name)
        except OSError:
            raise ReportError(500, "report_file_delete_failed",
                              "报告文件删除失败：%s" % path.name)
    with store.lock:
        store.db.execute("DELETE FROM test_reports WHERE id=?", (int(report_id),))
        store.db.commit()
    return {"deleted": True, "files": removed}
