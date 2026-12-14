"""Customer defect-list parsing (xlsx only) and PerfBox matching."""

import io
import re
from datetime import datetime

from .data import SEVERITY_ORDER, _segments
from .names import ReportError

REQUIRED = ("ID", "标题", "详细描述", "状态", "严重程度", "发现版本",
            "模块", "创建人", "创建时间")
ALLOWED_STATES = {"新", "接受", "处理", "接受/处理", "已拒绝", "拒绝",
                  "待确认", "已确认", "修复中", "待验证", "已关闭", "关闭"}
BUG_RE = re.compile(r"BUG-\d{6}")


def _text(value):
    return str(value).strip() if value is not None else ""


def _parse_time(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    raw = str(value).strip()
    if not raw:
        return ""
    raw = raw.replace("/", "-").replace("T", " ")[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    return ""


def _creator(value):
    return _text(value).rstrip(";；").strip()


def parse_workbook(blob, store, project_id):
    """Parse the uploaded workbook and match rows against PerfBox bugs."""
    try:
        from openpyxl import load_workbook
    except ImportError:  # pragma: no cover - vendored import guard
        raise ReportError(500, "openpyxl_missing", "报告组件未就绪")
    try:
        wb = load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
    except Exception:
        raise ReportError(400, "customer_file_invalid", "客户清单不是有效的 xlsx 文件")
    ws = wb["Bug_list"] if "Bug_list" in wb.sheetnames else wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    try:
        header = [_text(v) for v in next(rows)]
    except StopIteration:
        raise ReportError(400, "customer_file_empty", "客户清单没有表头")
    index = {name: i for i, name in enumerate(header) if name}
    missing = [name for name in REQUIRED if name not in index]
    if missing:
        raise ReportError(400, "customer_columns_missing",
                          "客户清单缺少列：%s" % "、".join(missing))

    raw_rows = []
    for line_no, row in enumerate(rows, start=2):
        if row is None or not any(_text(v) for v in row):
            continue
        raw_rows.append((line_no, row))
    if not raw_rows:
        raise ReportError(400, "customer_rows_empty",
                          "客户清单没有数据行，已拒绝生成")

    bugs = _bug_index(store, project_id)
    out = []
    for line_no, row in raw_rows:
        def value(name):
            pos = index[name]
            return row[pos] if pos < len(row) else None

        severity = _text(value("严重程度"))
        if severity not in SEVERITY_ORDER:
            raise ReportError(400, "customer_severity_invalid",
                              "第 %d 行严重程度「%s」不在五档内" % (line_no, severity))
        state = _text(value("状态")) or "未标注"
        if state not in ALLOWED_STATES:
            raise ReportError(400, "customer_state_invalid",
                              "第 %d 行状态「%s」无法识别" % (line_no, state))
        title = _text(value("标题"))
        description = _text(value("详细描述"))
        found = _text(value("发现版本"))
        customer_module = _text(value("模块"))
        bug = _match_bug(description, title, bugs)
        module_source = ""
        case_no = "未关联"
        if bug:
            module_source = bug.get("module_snapshot") or ""
            case_no = bug.get("case_no_snapshot") or "未关联"
        if not module_source.strip("/ "):
            module_source = customer_module
        module_display = " / ".join(_segments(module_source))
        note = ("客户单 ID %s；状态 %s；发现版本 %s"
                % (_text(value("ID")) or "—", state, found or "—"))
        if bug:
            note += ("；内部编号 %s；关联 PerfBox %s；模块 %s"
                     % (bug.get("bug_no") or "—", bug.get("bug_no") or "—",
                        module_display))
        else:
            note += "；未匹配 PerfBox"
        body = "【客户单标题】%s" % title
        if description:
            body += "\n\n%s" % description.strip()
        if len(body) > 32767:
            raise ReportError(400, "customer_text_too_long",
                              "第 %d 行问题描述超过 Excel 单元格上限" % line_no)
        out.append({
            "id": _text(value("ID")),
            "title": title,
            "description": body,
            "state": state,
            "severity": severity,
            "found_version": found,
            "module": module_display,
            "creator": _creator(value("创建人")) or "未标注",
            "created_at": _parse_time(value("创建时间")),
            "case_no": case_no,
            "note": note,
            "matched": bool(bug),
        })
    return out


def _bug_index(store, project_id):
    with store.lock:
        rows = store.db.execute(
            "SELECT bug_no,title,module_snapshot,case_no_snapshot "
            "FROM bugs WHERE COALESCE(deleted_at,0)=0 "
            "AND (project_id=? OR project_id=0)", (int(project_id),)).fetchall()
    by_no, by_title = {}, {}
    for row in rows:
        item = dict(row)
        if item.get("bug_no"):
            by_no[item["bug_no"]] = item
        title = (item.get("title") or "").strip()
        if title:
            by_title[title] = item
    return {"by_no": by_no, "by_title": by_title}


def _match_bug(description, title, bugs):
    match = BUG_RE.search(description or "")
    if match and match.group(0) in bugs["by_no"]:
        return bugs["by_no"][match.group(0)]
    return bugs["by_title"].get((title or "").strip())
