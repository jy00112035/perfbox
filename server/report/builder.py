"""Fill the v2 workbook from the collected report data."""

from copy import copy
from datetime import datetime
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .data import SEVERITY_ORDER
from .names import ReportError

TEMPLATE = Path(__file__).resolve().parent / "templates" / "测试报告_空白模板_v2.xlsx"
PCT = "0.0%"
NUM1 = "0.0"
NUM2 = "0.00"


def _num(value, digits=2):
    if value is None:
        return "—"
    return round(float(value), digits)


def _pct(value):
    return "—" if value is None else round(float(value), 4)


def _text_cell(cell, value):
    cell.value = "" if value is None else str(value)
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        cell.data_type = "s"


def _dash(value):
    """Missing values must be visibly marked, never left blank."""
    text = "" if value is None else str(value)
    return text if text.strip() else "—"


def _copy_style(src, dst):
    if src.has_style:
        dst._style = copy(src._style)
    if src.alignment is not None:
        dst.alignment = copy(src.alignment)


def _copy_row(ws, src_row, dst_row, max_col):
    for col in range(1, max_col + 1):
        _copy_style(ws.cell(row=src_row, column=col),
                    ws.cell(row=dst_row, column=col))
    if src_row in ws.row_dimensions:
        ws.row_dimensions[dst_row].height = ws.row_dimensions[src_row].height


def _extend_rows(ws, total_row, extra, src_row, max_col):
    if extra <= 0:
        return total_row
    ws.insert_rows(total_row, extra)
    for i in range(extra):
        _copy_row(ws, src_row, total_row + i, max_col)
    return total_row + extra


def _fill_00(ws, data):
    project = data["project"].get("name") or "未命名项目"
    version = data["version"].get("name") or "未命名版本"
    pkg = data["version"].get("pkg") or ""
    ws["A1"] = "《%s》%s 阶段性测试报告" % (project, version)
    ws["B3"] = "v1（%s）" % data["cutoff"][:10]
    ws["B4"] = data["cutoff"]
    ws["B5"] = "%s — %s" % (data["date_from"], data["date_to"])
    ws["B6"] = "%s / %s，包名 %s" % (project, version, pkg or "—")


def _fill_01(ws, data):
    counts = data["status_counts"]
    coverage = data["coverage"]
    ws["B11"] = (
        "用例库 %d 条，执行 %d 次（覆盖 %d 条，覆盖率 %s）；通过 %d、失败 %d、"
        "阻塞 %d、跳过 %d、重复 %d。"
        % (data["effective_total"], data["total_runs"], data["covered_cases"],
           "—" if coverage is None else "%.1f%%" % (coverage * 100),
           counts["pass"], counts["fail"], counts["blocked"], counts["skip"],
           counts["duplicate"]))
    perf_bits = []
    for item in data["perf"]:
        if not item:
            continue
        metrics = item["metrics"]
        if not metrics["sessions"]:
            perf_bits.append("%s：本次未采集" % item["module"])
        else:
            perf_bits.append(
                "%s：会话 %d、有效采样 %d、FPS 均值 %s"
                % (item["module"], metrics["sessions"], metrics["valid_samples"],
                   _num(metrics["fps_mean"], 1)))
    ws["B12"] = "重点玩法：" + ("；".join(perf_bits) if perf_bits else "未选择")
    stats = data["bug_stats"]
    sev = stats["severity"]
    ws["B13"] = (
        "共记录 %d 条：致命 %d、严重 %d、一般 %d、提示 %d、建议 %d；%s。"
        % (sev["致命"] + sev["严重"] + sev["一般"] + sev["提示"] + sev["建议"],
           sev["致命"], sev["严重"], sev["一般"], sev["提示"], sev["建议"],
           _state_note(data)))
    perf_facts = []
    for item in data["perf"]:
        if not item or not item["metrics"]["sessions"]:
            continue
        metrics = item["metrics"]
        perf_facts.append(
            "%s：FPS 均值 %s、P95 %s、内存峰值 %s MB、温度峰值 %s ℃"
            % (item["module"], _num(metrics["fps_mean"], 1),
               _num(metrics["fps_p95"], 1), _num(metrics["mem_max"], 0),
               _num(metrics["temp_max"], 1)))
    long_data = data.get("long")
    if long_data:
        metrics = long_data["metrics"]
        perf_facts.append("长时监控：样本 %d、FPS 均值 %s、温度峰值 %s ℃"
                          % (metrics["all_samples"], _num(metrics["fps_mean"], 1),
                             _num(metrics["temp_max"], 1)))
    ws["B14"] = "；".join(perf_facts) if perf_facts else "本次未采集到性能数据"
    gaps = []
    if not data["perf"] or all(not p for p in data["perf"]):
        gaps.append("未选择性能玩法")
    if not long_data:
        gaps.append("未采集长时监控")
    if data["cancelled"]:
        gaps.append("有 %d 次执行未计入（cancelled）" % data["cancelled"])
    if data["defect_mode"] == "system":
        if stats.get("unlinked_project"):
            gaps.append("%d 条缺陷未关联项目" % stats["unlinked_project"])
        if stats.get("unlinked_run"):
            gaps.append("%d 条缺陷未关联执行记录" % stats["unlinked_run"])
    else:
        gaps.append("客户清单未提供关闭状态")
    ws["B15"] = "；".join(gaps) if gaps else "本周期数据完整"


def _state_note(data):
    stats = data["bug_stats"]
    if data["defect_mode"] == "customer":
        return "状态分布 %s；客户未提供关闭状态，遗留不计算" % _kv(stats["states"])
    return "状态分布 %s" % _kv(stats["states"])


def _kv(mapping):
    return "、".join("%s %d" % (k, v) for k, v in mapping.items()) or "—"


def _fill_02(ws, data):
    project = data["project"].get("name") or "—"
    version = data["version"].get("name") or "—"
    pkg = data["version"].get("pkg") or ""
    ws["B4"] = "%s / %s（包名 %s）" % (project, version, pkg or "—")
    ws["B6"] = "%s 至 %s" % (data["date_from"], data["date_to"])
    persons, devices = {}, {}
    for run in data["runs"]:
        pid = int(run.get("person_id") or 0)
        name = data["persons"].get(pid) or ("人员#%d" % pid if pid else "未标注")
        persons[name] = persons.get(name, 0) + 1
        device = (run.get("device") or "").strip()
        if device:
            devices[device] = devices.get(device, 0) + 1
    ws["B7"] = "；".join("%s（%d 次）" % kv for kv in
                        sorted(persons.items(), key=lambda kv: -kv[1])) \
        if persons else "本次未采集"
    ws["B8"] = "；".join("%s（%d 次）" % kv for kv in
                        sorted(devices.items(), key=lambda kv: -kv[1])) \
        if devices else "本次未采集"
    kinds = ["功能测试"]
    if data["network_items"]:
        kinds.append("弱网与断网")
    if any(item and item["metrics"]["sessions"] for item in data["perf"]):
        kinds.append("性能测试")
    if data.get("long"):
        kinds.append("长时监控")
    ws["B10"] = "、".join(kinds)
    types = data["case_type_counts"]
    ws["B12"] = ("功能类 %d 条、性能类 %d 条、其他类 %d 条，合计 %d 条"
                 % (types["func"], types["perf"], types["other"],
                    data["effective_total"]))
    bits, cases_seen = [], {}
    for run in data["runs"]:
        cid = int(run.get("case_id") or 0)
        module = run.get("module_l1") or "未标注"
        cases_seen.setdefault(module, set()).add(cid)
    for module in sorted(cases_seen):
        n = sum(1 for r in data["runs"]
                if (r.get("module_l1") or "未标注") == module)
        bits.append("%s：%d 次执行 / %d 条用例" % (module, n, len(cases_seen[module])))
    ws["B13"] = "；".join(bits) if bits else "—"
    ws["B14"] = ("%s / %s / version_id %d；统计范围 %s 至 %s；人员与设备见上"
                 % (project, version, int(data["version"].get("id") or 0),
                    data["date_from"], data["date_to"]))


def _fill_03(ws, data):
    counts = data["status_counts"]
    for row, key in zip(range(5, 10), ("pass", "fail", "blocked", "skip",
                                        "duplicate")):
        ws.cell(row=row, column=2).value = int(counts.get(key, 0))
    days = sorted(data["day_counts"])
    extra = max(0, len(days) - 14)
    total_row = _extend_rows(ws, 28, extra, 27, 7)
    for i in range(14):
        row = 14 + i
        if i < len(days):
            day = days[i]
            ws.cell(row=row, column=1).value = day
            bucket = data["day_counts"][day]
            for col, key in zip(range(2, 7), ("pass", "fail", "blocked",
                                              "skip", "duplicate")):
                ws.cell(row=row, column=col).value = int(bucket.get(key, 0))
        else:
            for col in range(1, 8):
                ws.cell(row=row, column=col).value = "—"
    if not days:
        ws["A14"] = "本次未采集"
    for col in range(2, 7):
        letter = get_column_letter(col)
        ws.cell(row=total_row, column=col).value = (
            '=IF(COUNT(%s14:%s%d)=0,"—",SUM(%s14:%s%d))'
            % (letter, letter, total_row - 1, letter, letter, total_row - 1))
    ws.cell(row=total_row, column=7).value = (
        '=IF(COUNT(G14:G%d)=0,"—",SUM(G14:G%d))'
        % (total_row - 1, total_row - 1))
    if extra:
        # 原校验说明在 29 行；把它移到新的合计行下一行并保持合并。
        for rng in list(ws.merged_cells.ranges):
            if str(rng) == "A29:G29":
                ws.unmerge_cells("A29:G29")
        note = "校验：本页 B5:B9 应与「04 模块明细」合计行五种结果一致；G28 应等于 B10。"
        ws.cell(row=total_row + 1, column=1).value = note
        ws.merge_cells("A%d:G%d" % (total_row + 1, total_row + 1))
    data["_03_total_row"] = total_row


def _fill_04(ws, data):
    rows = data["module_rows"]
    extra = max(0, len(rows) - 40)
    total_row = _extend_rows(ws, 45, extra, 44, 9)
    if extra:
        for rng in list(ws.merged_cells.ranges):
            if str(rng) == "A47:I47":
                ws.unmerge_cells("A47:I47")
        note = ("「—」表示该模块没有可判执行（有效执行=0），不是 0% 失败率。"
                "只列实际有执行的模块；排序：失败占比降序、有效执行降序、"
                "总执行数降序、模块名升序。")
        note_row = total_row + 2
        ws.cell(row=note_row, column=1).value = note
        ws.merge_cells("A%d:I%d" % (note_row, note_row))
    for i in range(40 + extra):
        row = 5 + i
        if i < len(rows):
            item = rows[i]
            ws.cell(row=row, column=1).value = item["module"]
            for col, key in zip(range(2, 7), ("pass", "fail", "blocked",
                                              "skip", "duplicate")):
                ws.cell(row=row, column=col).value = int(item["counts"][key])
            ws.cell(row=row, column=7).value = (
                '=IF(COUNT(B%d:C%d)=0,"",B%d+C%d)' % (row, row, row, row))
            ws.cell(row=row, column=8).value = (
                '=IF(OR(G%d="",G%d=0),"—",C%d/G%d)' % (row, row, row, row))
            ws.cell(row=row, column=9).value = "—"
            ws.cell(row=row, column=8).number_format = PCT
        else:
            for col in range(1, 10):
                ws.cell(row=row, column=col).value = "—"
    ws.cell(row=total_row, column=1).value = "合计"
    for col in range(2, 7):
        letter = get_column_letter(col)
        ws.cell(row=total_row, column=col).value = (
            '=IF(COUNT(%s5:%s%d)=0,"—",SUM(%s5:%s%d))'
            % (letter, letter, total_row - 1, letter, letter, total_row - 1))
    ws.cell(row=total_row, column=7).value = (
        '=IF(COUNT(G5:G%d)=0,"—",SUM(G5:G%d))'
        % (total_row - 1, total_row - 1))
    ws.cell(row=total_row, column=8).value = (
        '=IF(OR(G%d="",G%d=0),"—",C%d/G%d)'
        % (total_row, total_row, total_row, total_row))
    ws.cell(row=total_row, column=9).value = "应与 03 功能执行一致"
    ws.cell(row=total_row, column=8).number_format = PCT
    data["_04_total_row"] = total_row


def _fill_05(ws, data):
    items = data["network_items"]
    for i in range(20):
        row = 5 + i
        if i < len(items):
            item = items[i]
            ws.cell(row=row, column=1).value = item["case_no"] or "未编号"
            ws.cell(row=row, column=2).value = _dash(item["title"])
            ws.cell(row=row, column=3).value = _dash(item["status"])
            ws.cell(row=row, column=4).value = _dash(item["note"])
        else:
            for col in range(1, 5):
                ws.cell(row=row, column=col).value = "—"
    if not items:
        for col in range(2, 5):
            ws.cell(row=5, column=col).value = None
        ws["A5"] = "本批无网络异常用例"
        ws.merge_cells("A5:D5")
    rest = items[20:]
    ws["A25"] = "其余 %d 条（未展开）" % len(rest)
    if rest:
        dist = {}
        for item in rest:
            dist[item["status"]] = dist.get(item["status"], 0) + 1
        ws["D25"] = "；".join("%s %d" % (k, v) for k, v in sorted(dist.items()))
    else:
        ws["D25"] = "—"
    counts = data["network_counts"]
    for row, key in zip(range(27, 33), ("pass", "fail", "blocked", "skip",
                                        "duplicate", "未执行")):
        ws.cell(row=row, column=2).value = int(counts.get(key, 0))
    ws["B33"].value = "=SUM(B27:B32)"


def _fill_06(ws, data):
    stats = data["bug_stats"]
    for col, sev in zip(range(3, 8), SEVERITY_ORDER):
        ws.cell(row=4, column=col).value = int(stats["severity"].get(sev, 0))
    if data["defect_mode"] == "customer":
        for col in range(3, 8):
            ws.cell(row=5, column=col).value = "—"
            ws.cell(row=6, column=col).value = "—"
        ws["B5"] = "—"
        ws["B6"] = int(stats["rejected"])
        ws["B7"] = "—"
        ws["A8"] = ("客户未提供关闭状态，遗留不计算；已拒绝照实填。"
                    "「—」表示数据源未提供，不等于 0。")
    else:
        for col, sev in zip(range(3, 8), SEVERITY_ORDER):
            ws.cell(row=5, column=col).value = int(stats["closed"].get(sev, 0))
            ws.cell(row=6, column=col).value = "—"
        ws["B6"] = int(stats["rejected"])
        note = ("系统模式遗留 = 累计发现 − 已关闭 − 已拒绝；已拒绝单列，不计入已关闭。"
                "「—」表示数据源未提供，不等于 0。")
        if stats.get("unlinked_project"):
            note += " 其中 %d 条未关联项目。" % stats["unlinked_project"]
        if stats.get("unlinked_run"):
            note += " 其中 %d 条未关联执行记录。" % stats["unlinked_run"]
        ws["A8"] = note
    modules = stats["modules"][:20]
    for i in range(20):
        row = 12 + i
        if i < len(modules):
            ws.cell(row=row, column=1).value = modules[i][0]
            ws.cell(row=row, column=2).value = int(modules[i][1])
        else:
            ws.cell(row=row, column=1).value = "—"
            ws.cell(row=row, column=2).value = "—"
    ws["B32"].value = '=IF(COUNT(B12:B31)=0,"—",SUM(B12:B31))'


def _fill_07(ws, data):
    rows = data["bug_list"]
    for rng in list(ws.data_validations.dataValidation):
        ws.data_validations.dataValidation.remove(rng)
    extra = max(0, len(rows) - 50)
    if extra:
        ws.insert_rows(54, extra)
        for i in range(extra):
            _copy_row(ws, 53, 54 + i, 10)
    last = 3 + len(rows)
    for i in range(50 + extra):
        row = 4 + i
        if i < len(rows):
            item = rows[i]
            values = [i + 1, _dash(item.get("firmware")),
                      _dash(item.get("app_version")),
                      _dash(item.get("module")), _dash(item.get("description")),
                      _dash(item.get("severity")), _dash(item.get("case_no")),
                      _dash(item.get("creator") or item.get("reporter")),
                      _dash(item.get("created_at")), _dash(item.get("note"))]
            for col, value in enumerate(values, start=1):
                cell = ws.cell(row=row, column=col)
                if col == 1:
                    cell.value = int(value)
                else:
                    _text_cell(cell, value)
        else:
            for col in range(1, 11):
                ws.cell(row=row, column=col).value = "—"
    if not rows:
        ws["A4"] = "本周期无缺陷记录"
        for col in range(2, 11):
            ws.cell(row=4, column=col).value = "—"
    elif len(rows) > 50:
        for i in range(50, len(rows)):
            ws.row_dimensions[4 + i].height = ws.row_dimensions[53].height
    if rows:
        dv = DataValidation(type="list",
                            formula1='"致命,严重,一般,提示,建议"',
                            allow_blank=True)
        dv.add("F4:F%d" % last)
        ws.add_data_validation(dv)
    data["_07_last_row"] = last


def _perf_value(metrics, key):
    if metrics is None:
        return "—"
    if not metrics["sessions"]:
        return "本次未采集"
    value = metrics.get(key)
    if key in ("fps_ge30", "fps_ge29", "zero_ratio"):
        return _pct(value)
    if key == "avg_duration":
        return "—" if value is None else "%s 分钟" % _num(float(value) / 60.0, 1)
    if key in ("fps_mean", "fps_p95", "cpu_mean", "cpu_p95", "temp_mean",
               "temp_p95"):
        return _num(value, 1)
    if key in ("mem_mean", "mem_p95", "mem_max", "temp_max", "frame_p95",
               "frame_max_p95"):
        return _num(value, 0)
    return _num(value)


def _fill_08(ws, data):
    rows = [
        ("sessions", 5), ("valid_sessions", 6), ("valid_samples", 7),
        ("avg_duration", 8), ("fps_mean", 9), ("fps_p95", 10),
        ("fps_ge30", 11), ("fps_ge29", 12), ("frame_p95", 13),
        ("frame_max_p95", 14), ("cpu_mean", 15), ("cpu_p95", 16),
        ("mem_mean", 17), ("mem_p95", 18), ("temp_mean", 19),
        ("temp_p95", 20), ("zero_ratio", 21),
    ]
    any_data = any(item and item["metrics"]["sessions"] for item in data["perf"])
    for key, row in rows:
        for col, item in zip((2, 3), data["perf"]):
            if not any_data:
                ws.cell(row=row, column=col).value = "本次未采集"
            elif item is None:
                ws.cell(row=row, column=col).value = "—"
            else:
                ws.cell(row=row, column=col).value = _perf_value(
                    item["metrics"], key)
    # 内存/温度 P95 / 峰值合并显示
    for col, item in zip((2, 3), data["perf"]):
        if item and item["metrics"]["sessions"]:
            metrics = item["metrics"]
            ws.cell(row=18, column=col).value = "%s / %s" % (
                _num(metrics["mem_p95"], 0), _num(metrics["mem_max"], 0))
            ws.cell(row=20, column=col).value = "%s / %s" % (
                _num(metrics["temp_p95"], 1), _num(metrics["temp_max"], 1))
        if col == 3 and item is None:
            ws.cell(row=5, column=3).value = "—"
    bits = []
    for item in data["perf"]:
        if item:
            bits.append("%s：会话 %d（%s）" % (
                item["module"], item["metrics"]["sessions"],
                "、".join(item["session_ids"]) or "无 session"))
    ws["A23"] = ("数据来源：" + ("；".join(bits) if bits else "未选择玩法") +
                 "。不同设备/帧率上限的会话未合并，必要时分列。")


def _fill_09(ws, data):
    long_data = data.get("long")
    if not long_data:
        for row in range(5, 14):
            ws.cell(row=row, column=2).value = "本次未采集"
        for row in range(17, 37):
            for col in range(1, 10):
                ws.cell(row=row, column=col).value = "—"
        data["_09_total_row"] = 37
        return
    sess = long_data["session"]
    metrics = long_data["metrics"]
    started, ended = sess.get("started_at"), sess.get("ended_at")
    hours = (float(ended) - float(started)) / 3600.0 if started and ended else 0
    ws["B5"] = "%s（包名 %s）" % (sess.get("device") or "—",
                                 sess.get("pkg") or "—")
    ws["B6"] = "%s — %s，连续 %s 小时" % (
        _fmt(started), _fmt(ended), _num(hours, 1))
    ws["B7"] = "%s（%s）" % (sess.get("id") or "—", sess.get("id") or "—")
    interval = "—"
    if long_data["max_gap"] is not None:
        interval = "%s 秒" % _num(long_data["max_gap"], 0)
    ws["B8"] = "%d 条（最大采样间隔约 %s）" % (metrics["all_samples"], interval)
    ws["B9"] = "最大采样间隔 %s；%s" % (
        interval, "存在超过 60 秒的断档" if (long_data["max_gap"] or 0) > 60
        else "未发现超过 60 秒的断档")
    samples = long_data["samples"]

    def _first(key):
        for sample in samples:
            if sample.get(key) is not None:
                return sample[key]
        return None

    def _last(key):
        for sample in reversed(samples):
            if sample.get(key) is not None:
                return sample[key]
        return None

    ws["B10"] = "均值 %s / 最高 %s / ≥29 占比 %s / 零帧占比 %s" % (
        _num(metrics["fps_mean"], 1), _num(metrics["fps_p95"], 1),
        _pct(metrics["fps_ge29"]), _pct(metrics["zero_ratio"]))
    ws["B11"] = "开始 %s / 结束 %s / 均值 %s / 峰值 %s MB" % (
        _num(_first("mem_pss_mb"), 0), _num(_last("mem_pss_mb"), 0),
        _num(metrics["mem_mean"], 0), _num(metrics["mem_max"], 0))
    ws["B12"] = "开始 %s / 结束 %s / 均值 %s / 峰值 %s ℃" % (
        _num(_first("temp_c"), 1), _num(_last("temp_c"), 1),
        _num(metrics["temp_mean"], 1), _num(metrics["temp_max"], 1))
    cpu_max = max((float(s["cpu_app"]) for s in samples
                   if s.get("cpu_app") is not None), default=None)
    ws["B13"] = "均值 %s / P95 %s / 最高 %s" % (
        _num(metrics["cpu_mean"], 1), _num(metrics["cpu_p95"], 1),
        _num(cpu_max, 1))
    hourly = long_data["hourly"]
    extra = max(0, len(hourly) - 20)
    note = None
    if extra:
        note = ws["A39"].value
        for rng in list(ws.merged_cells.ranges):
            if str(rng) == "A39:I39":
                ws.unmerge_cells("A39:I39")
    total_row = _extend_rows(ws, 37, extra, 36, 9)
    if extra:
        note_row = total_row + 2
        ws.cell(row=note_row, column=1).value = note
        ws.merge_cells("A%d:I%d" % (note_row, note_row))
    for i in range(20 + extra):
        row = 17 + i
        if i < len(hourly):
            item = hourly[i]
            values = [item["hour"], item["samples"], item["fps_mean"],
                      item["zero_ratio"], item["mem_mean"], item["mem_max"],
                      item["temp_mean"], item["temp_max"], item["cpu_mean"]]
            for col, value in enumerate(values, start=1):
                ws.cell(row=row, column=col).value = _num(value, 3) \
                    if isinstance(value, float) else value
            ws.cell(row=row, column=4).number_format = PCT
        else:
            for col in range(1, 10):
                ws.cell(row=row, column=col).value = "—"
    last = total_row - 1
    ws.cell(row=total_row, column=1).value = "合计/均值"
    ws.cell(row=total_row, column=2).value = (
        '=IF(COUNT(B17:B%d)=0,"—",SUM(B17:B%d))' % (last, last))
    for col, formula in ((3, "ROUND(AVERAGE(C17:C%d),1)"),
                         (4, "ROUND(AVERAGE(D17:D%d),3)"),
                         (5, "ROUND(AVERAGE(E17:E%d),0)"),
                         (6, "MAX(F17:F%d)"),
                         (7, "ROUND(AVERAGE(G17:G%d),1)"),
                         (8, "MAX(H17:H%d)"),
                         (9, "ROUND(AVERAGE(I17:I%d),1)")):
        ws.cell(row=total_row, column=col).value = (
            '=IF(COUNT(%s17:%s%d)=0,"—",%s)'
            % (get_column_letter(col), get_column_letter(col), last,
               formula % last))
    data["_09_total_row"] = total_row


def _fmt(ts):
    if not ts:
        return "—"
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")


def _check(data, path):
    wb = load_workbook(path)
    if len(wb.sheetnames) != 11 or "11 风险与建议" in wb.sheetnames:
        raise ReportError(500, "template_structure", "模板页签数量异常")
    ws03 = wb["03 功能执行"]
    if ws03["A10"].value != "合计":
        raise ReportError(500, "template_structure", "03 合计行异常")
    expected = data["bug_stats"]["total"]
    if data["defect_mode"] == "system":
        expected = sum(data["bug_stats"]["severity"].values())
    if expected != len(data["bug_list"]) and data["defect_mode"] == "customer":
        raise ReportError(500, "report_structure", "06 总数与 07 行数不一致")
    ws07 = wb["07 缺陷清单"]
    last = data.get("_07_last_row", 3)
    if data["bug_list"] and ws07.cell(row=4, column=1).value != 1:
        raise ReportError(500, "report_structure", "07 序号未写入")
    if last > 53:
        dv = [str(d.sqref) for d in ws07.data_validations.dataValidation]
        if not any(("F4" in ref and str(last) in ref) for ref in dv):
            raise ReportError(500, "report_structure", "07 验证范围未覆盖末行")
    ws05 = wb["05 弱网断网"]
    for row in range(27, 33):
        if not isinstance(ws05.cell(row=row, column=2).value, int):
            raise ReportError(500, "report_structure", "05 结果计数未写入")
    return wb


def build(data, path):
    wb = load_workbook(TEMPLATE)
    _fill_00(wb["00 说明"], data)
    _fill_01(wb["01 摘要"], data)
    _fill_02(wb["02 概况"], data)
    _fill_03(wb["03 功能执行"], data)
    _fill_04(wb["04 模块明细"], data)
    _fill_05(wb["05 弱网断网"], data)
    _fill_06(wb["06 缺陷统计"], data)
    _fill_07(wb["07 缺陷清单"], data)
    _fill_08(wb["08 性能-玩法"], data)
    _fill_09(wb["09 性能-长时"], data)
    total_row = data.get("_09_total_row", 37)
    if total_row != 37:
        wb["01 摘要"]["B8"] = ("=IF('09 性能-长时'!H%d=\"—\",\"—\","
                               "'09 性能-长时'!H%d)" % (total_row, total_row))
    wb.calculation.fullCalcOnLoad = True
    wb.save(path)
    _check(data, path)
