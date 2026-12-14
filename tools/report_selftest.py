"""Synthetic-fixture self test for the test-report feature.

No production database is touched: a throwaway SQLite file, temp report dir
and generated customer workbook are used.  Numbers are synthetic; the report
itself is not expected to match the real library until a read-only copy is
provided.
"""

import os
import sys
import copy
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "server" / "vendor"))

WORK = Path(tempfile.mkdtemp(prefix="perfbox-report-test-"))
os.environ["PERFBOX_REPORTS"] = str(WORK / "reports")
os.environ["PERFBOX_ARTIFACTS"] = str(WORK / "artifacts")

from openpyxl import Workbook, load_workbook  # noqa: E402
from storage import Store  # noqa: E402
from report import builder, customer, data, names  # noqa: E402
import report_store  # noqa: E402
import testapi  # noqa: E402

DB = WORK / "perfbox.db"
DB.parent.mkdir(parents=True, exist_ok=True)
store = Store(str(DB))


def ts(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()


def seed():
    with store.lock:
        db = store.db
        db.execute("DELETE FROM projects")
        db.execute("DELETE FROM project_versions")
        db.execute("INSERT INTO projects (id,name,active,created_at) VALUES (1,'合成项目',1,?)",
                   (time.time(),))
        db.execute("INSERT INTO project_versions (id,project_id,name,kind,state,pkg,created_at) "
                   "VALUES (1,1,'v1.0','baseline','active','com.demo.app',?)", (time.time(),))
        db.execute("INSERT INTO persons (id,name) VALUES (1,'张三')")
        db.execute("INSERT INTO persons (id,name) VALUES (2,'李四')")
        modules = ["网络异常"] * 30 + ["Gameplay"] * 34 + ["Freeze"] * 33
        while len(modules) < 596:
            modules.append("模块%02d" % (len(modules) % 25))
        cases = []
        for i in range(596):
            module = modules[i]
            kind = "perf" if module in ("Gameplay", "Freeze") else "func"
            cases.append((i + 1, "用例%03d" % (i + 1), "步骤", "预期",
                          module, kind, 1, 0, 1, "CASE-%03d" % (i + 1)))
        db.executemany(
            "INSERT INTO cases (id,title,steps,expected,module_l1,case_type,enabled,"
            "version_id,project_id,case_no) VALUES (?,?,?,?,?,?,?,?,?,?)", cases)
        # 678 valid runs (246/136/247/48/1) + 18 cancelled + one version_id=0.
        statuses = (["pass"] * 246 + ["fail"] * 136 + ["blocked"] * 247 +
                    ["skip"] * 48 + ["duplicate"] * 1)
        runs = []
        for i, status in enumerate(statuses):
            case_id = 13 + (i % 584)
            day = 7 + (i % 3)
            ended = ts("2026-12-%02d %02d:%02d" % (day, 9 + (i // 60), i % 60))
            session = ""
            if i < 34:
                session = "sess-game"
            elif i < 67:
                session = "sess-freeze"
            runs.append(("run-%04d" % i, case_id, 1, status, ended,
                         "dev-A" if i % 2 else "dev-B", session))
        db.executemany(
            "INSERT INTO runs (id,case_id,person_id,station_id,device,status,"
            "started_at,ended_at,version_id,kind,session_id) "
            "VALUES (?,?,1,1,?,?,?,?,1,'case',?)",
            [(r[0], r[1], r[5], r[3], r[4] - 60, r[4], r[6]) for r in runs])
        for i in range(18):
            ended = ts("2026-12-08 1%d:00" % (i % 10))
            db.execute(
                "INSERT INTO runs (id,case_id,person_id,station_id,device,status,"
                "started_at,ended_at,version_id,kind) VALUES (?,?,1,1,'dev-A',"
                "'cancelled',?,?,1,'case')",
                ("cancel-%02d" % i, (i % 595) + 1, ended - 30, ended))
        db.execute(
            "INSERT INTO runs (id,case_id,person_id,station_id,device,status,"
            "started_at,ended_at,version_id,kind) VALUES ('zero-ver',1,1,1,"
            "'dev-A','pass',?,?,0,'case')",
            (ts("2026-12-08 10:00"), ts("2026-12-08 10:01")))
        # perf sessions with 120 samples each.
        for sid, start in (("sess-game", "2026-12-08 10:00"),
                           ("sess-freeze", "2026-12-09 11:00")):
            started = ts(start)
            db.execute("INSERT INTO sessions (id,device,pkg,started_at,updated_at,ended_at) "
                       "VALUES (?,?,?,?,?,?)",
                       (sid, "dev-A", "com.demo.app", started, started + 3600,
                        started + 3600))
            rows = []
            for seq in range(120):
                rows.append((sid, "dev-A", "com.demo.app", started + seq * 30, seq,
                             58.0 + (seq % 5), 16.0, 14.0, 15.5, 700.0 + seq,
                             42.0))
            db.executemany(
                "INSERT INTO samples (session_id,device,pkg,ts,seq,fps,frame_p95_ms,"
                "frame_max_ms,cpu_app,mem_pss_mb,temp_c) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                rows)
        # long session: 2.5 h, one sample per minute.
        start = ts("2026-12-09 09:00")
        end = start + 9000
        db.execute("INSERT INTO sessions (id,device,pkg,started_at,updated_at,ended_at) "
                   "VALUES ('sess-long','dev-B','com.demo.app',?,?,?)",
                   (start, end, end))
        db.execute("INSERT INTO runs (id,case_id,person_id,station_id,device,status,"
                   "started_at,ended_at,version_id,kind,session_id) "
                   "VALUES ('long-run',1,1,1,'dev-B','pass',?,?,1,'long','sess-long')",
                   (start, end))
        long_rows = []
        for seq in range(150):
            long_rows.append(("sess-long", "dev-B", "com.demo.app", start + seq * 60,
                              seq, 50.0, 18.0, 16.0, 20.0, 800.0 + seq % 10,
                              40.0 + seq % 5))
        db.executemany(
            "INSERT INTO samples (session_id,device,pkg,ts,seq,fps,frame_p95_ms,"
            "frame_max_ms,cpu_app,mem_pss_mb,temp_c) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            long_rows)
        # 141 defects: 21/66/41/10/3.
        sev_plan = ["blocker"] * 21 + ["critical"] * 66 + ["major"] * 41 + \
            ["minor"] * 10 + ["trivial"] * 3
        for i, sev in enumerate(sev_plan):
            state = "closed" if i < 20 else ("rejected" if 20 <= i < 35 else "pending")
            run_id = "" if i < 3 else "run-%04d" % (i % 678)
            project_id = 0 if 138 <= i < 141 else 1
            db.execute(
                "INSERT INTO bugs (bug_no,title,description,severity,state,run_id,"
                "project_id,module_snapshot,case_no_snapshot,reporter_person_id,"
                "created_at,closed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("BUG-%06d" % (i + 1), "缺陷标题%03d" % (i + 1), "描述%03d" % (i + 1),
                 sev, state, run_id, project_id, "Gameplay / 跟跳", "CASE-%03d" % (i + 1),
                 1, ts("2026-12-08 12:00"), ts("2026-12-09 12:00") if state == "closed" else 0))
        # A defect linked to another version must be excluded.
        db.execute(
            "INSERT INTO bugs (bug_no,title,severity,state,run_id,project_id,"
            "module_snapshot,created_at) VALUES ('BUG-OTHER','其他版本','major',"
            "'pending','zero-ver',1,'X',?)", (ts("2026-12-08 12:00"),))
        db.commit()


def make_customer(path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Bug_list"
    headers = ["ID", "标题", "详细描述", "状态", "优先级", "严重程度",
               "发现版本", "模块", "创建人", "创建时间"] + \
        ["扩展%d" % i for i in range(49)]
    ws.append(headers)
    sev_plan = ["致命"] * 16 + ["严重"] * 42 + ["一般"] * 33 + ["提示"] * 3 + \
        ["建议"] * 2
    state_plan = ["新"] * 72 + ["接受/处理"] * 9 + ["已拒绝"] * 15
    for i in range(96):
        title = "缺陷标题%03d" % (i + 1) if i < 3 else "客户问题%03d" % (i + 1)
        desc = ("包含 BUG-%06d 引用" % 1) if i == 3 else "客户描述%03d" % (i + 1)
        ws.append([str(1214500 + i), title, desc, state_plan[i], "高",
                   sev_plan[i], "1.0.0", " ", "yxr;" if i % 3 else "ducongyang;",
                   "2026-12-08 12:%02d:00" % (i % 60)] + [""] * 49)
    wb.save(path)
    return path.read_bytes()


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def main():
    seed()
    params = {
        "project_id": 1, "version_id": 1,
        "date_from": "2026-12-07", "date_to": "2026-12-10",
        "cutoff": "2026-12-10 14:43", "defect_mode": "system",
        "perf_modules": ["Gameplay", "Freeze"],
        "long_session_id": "sess-long",
    }
    result = data.collect(store, params)
    check(result["effective_total"] == 596, "启用用例应为 596")
    check(result["total_runs"] == 678, "有效执行应为 678，实际 %d" % result["total_runs"])
    check(result["cancelled"] == 18, "cancelled 应为 18")
    check(result["status_counts"] == {"pass": 246, "fail": 136, "blocked": 247,
                                      "skip": 48, "duplicate": 1},
          "状态计数异常 %s" % result["status_counts"])
    check(len(result["network_items"]) == 30, "网络异常用例应为 30")
    check(result["network_counts"]["未执行"] == 12,
          "网络未执行应为 12，实际 %d" % result["network_counts"]["未执行"])
    check(result["bug_stats"]["total"] == 141, "缺陷应为 141，实际 %d"
          % result["bug_stats"]["total"])
    check(result["bug_stats"]["severity"]["致命"] == 21, "致命应为 21")
    check(result["bug_stats"]["rejected"] == 15, "已拒绝应为 15")
    check(len(result["module_rows"]) == 28, "模块数应为 28")

    system_path = WORK / "system.xlsx"
    builder.build(result, system_path)
    wb = load_workbook(system_path)
    check(len(wb.sheetnames) == 11, "应生成 11 个页签")
    check(wb["07 缺陷清单"].cell(row=4, column=1).value == 1, "07 序号错误")
    check(wb["07 缺陷清单"].cell(row=144, column=1).value == 141, "07 应为 141 行")
    check(all(wb["07 缺陷清单"].cell(row=r, column=c).value is not None
              for r in range(4, 145) for c in range(1, 11)),
          "07 实际数据行不能留空白")
    dv = [str(d.sqref) for d in wb["07 缺陷清单"].data_validations.dataValidation]
    check(any("F4:F144" in ref for ref in dv), "07 验证范围应为 F4:F144: %s" % dv)
    check(wb["06 缺陷统计"]["C4"].value == 21, "06 致命计数错误")
    check(wb["06 缺陷统计"]["B6"].value == 15, "06 已拒绝计数错误")
    check(wb["05 弱网断网"]["A25"].value == "其余 10 条（未展开）", "05 其余汇总错误")
    check(sum(wb["05 弱网断网"].cell(row=r, column=2).value for r in range(27, 33)) == 30,
          "05 计数合计应为 30")
    check(wb["03 功能执行"]["B9"].value == 1, "03 重复计数错误")
    check(wb["04 模块明细"]["F4"].value == "重复", "04 重复列缺失")
    check(wb["10 指标口径"]["A26"].value.startswith("报告与统计页差异"),
          "10 差异说明缺失")

    # capacity growth: >14 days, >40 modules, >20 hourly rows.
    ext = copy.deepcopy(result)
    ext["day_counts"] = {
        "2026-12-%02d" % day: {"pass": 1, "fail": 0, "blocked": 0,
                              "skip": 0, "duplicate": 0}
        for day in range(1, 17)}
    ext["module_rows"] = result["module_rows"] + [
        {"module": "扩展%02d" % i,
         "counts": {"pass": 1, "fail": 0, "blocked": 0, "skip": 0,
                    "duplicate": 0},
         "total": 1, "valid": 1, "ratio": 0.0}
        for i in range(45 - len(result["module_rows"]))]
    ext["long"] = copy.deepcopy(result["long"])
    ext["long"]["hourly"] = ext["long"]["hourly"] + [
        {"hour": "2026-12-09 %02d:00" % (12 + i), "samples": 10,
         "fps_mean": 50.0, "zero_ratio": 0.0, "mem_mean": 800.0,
         "mem_max": 810.0, "temp_mean": 41.0, "temp_max": 42.0,
         "cpu_mean": 20.0} for i in range(19)]
    ext_path = WORK / "extended.xlsx"
    builder.build(ext, ext_path)
    ewb = load_workbook(ext_path)
    check(ewb["03 功能执行"]["A30"].value == "合计", "03 超过 14 天应扩行")
    check(str(ewb["03 功能执行"]["A31"].value).startswith("校验"), "03 校验行应下移")
    check(ewb["04 模块明细"]["A50"].value == "合计", "04 超过 40 模块应扩行")
    check(ewb["09 性能-长时"]["A39"].value == "合计/均值", "09 超过 20 小时应扩行")
    check("H39" in ewb["01 摘要"]["B8"].value, "01 B8 应引用新的合计行")
    check("A39:I39" not in [str(r) for r in
                             ewb["09 性能-长时"].merged_cells.ranges],
          "09 扩行后备注合并应下移，不能压住合计行")

    customer_blob = make_customer(WORK / "customer.xlsx")
    rows = customer.parse_workbook(customer_blob, store, 1)
    check(len(rows) == 96, "客户清单应为 96 行")
    customer_params = dict(params, defect_mode="customer")
    cresult = data.collect(store, customer_params, rows)
    check(cresult["bug_stats"]["severity"] == {"致命": 16, "严重": 42, "一般": 33,
                                               "提示": 3, "建议": 2},
          "客户严重程度计数错误")
    check(cresult["bug_stats"]["rejected"] == 15, "客户已拒绝应为 15")
    customer_path = WORK / "customer-report.xlsx"
    builder.build(cresult, customer_path)
    cwb = load_workbook(customer_path)
    check(cwb["06 缺陷统计"]["B5"].value == "—", "客户模式 B5 应为 —")
    check(cwb["06 缺陷统计"]["B7"].value == "—", "客户模式遗留应为 —")
    check(cwb["07 缺陷清单"].cell(row=99, column=1).value == 96, "客户 07 应 96 行")
    check(all(cwb["07 缺陷清单"].cell(row=r, column=c).value is not None
              for r in range(4, 100) for c in range(1, 11)),
          "客户 07 实际数据行不能留空白")
    cdv = [str(d.sqref) for d in cwb["07 缺陷清单"].data_validations.dataValidation]
    check(any("F4:F99" in ref for ref in cdv), "客户验证范围应为 F4:F99: %s" % cdv)
    check("客户未提供关闭状态" in cwb["06 缺陷统计"]["A8"].value, "客户 06 说明缺失")

    # Manual session without run is rejected.
    manual = dict(params, long_session_id="")
    with store.lock:
        store.db.execute("INSERT INTO sessions (id,device,started_at,ended_at) "
                         "VALUES ('manual','dev-X',?,?)",
                         (ts("2026-12-08 08:00"), ts("2026-12-08 11:00")))
        store.db.commit()
    try:
        data.collect(store, dict(params, long_session_id="manual"))
        raise AssertionError("手动 session 应被拒绝")
    except names.ReportError as exc:
        check(exc.status == 409, "手动 session 应返回 409")

    # Permission matrix and formula injection.
    tester = {"role": "tester", "person_id": 1, "legacy": False}
    lead = {"role": "lead", "person_id": 1, "legacy": False}
    check(testapi._permission_problem(tester, "GET", "reports") == "",
          "tester 应能看自己的报告列表")
    check(testapi._permission_problem(tester, "POST", "reports") == "forbidden",
          "tester 不应能生成报告")
    check(testapi._permission_problem(tester, "GET", "reports/options") ==
          "forbidden", "tester 不应能访问生成参数")
    check(testapi._permission_problem(tester, "GET", "reports/1/download") == "",
          "tester 下载入口应放行，归属在对象层校验")
    check(testapi._permission_problem(tester, "GET", "reports/1/source") == "forbidden",
          "tester 不应能下载源文件")
    check(testapi._permission_problem(tester, "DELETE", "reports/1") == "forbidden",
          "tester 不应能删除")
    check(testapi._permission_problem(lead, "POST", "reports") == "",
          "lead 应能生成报告")
    check(testapi._permission_problem(lead, "GET", "reports/options") == "",
          "lead 应能访问生成参数")
    check(testapi._permission_problem(lead, "GET", "reports/1/source") == "",
          "lead 应能下载源文件")
    check(testapi._permission_problem(lead, "DELETE", "reports/1") == "",
          "lead 应能删除")

    injected = dict(cresult)
    injected["bug_stats"] = dict(cresult["bug_stats"], total=1)
    injected["bug_list"] = [dict(cresult["bug_list"][0],
                                 description="=HYPERLINK(\"x\")",
                                 title="+SUM(1)")]
    injection_path = WORK / "injection.xlsx"
    builder.build(injected, injection_path)
    iwb = load_workbook(injection_path)
    cell = iwb["07 缺陷清单"]["E4"]
    check(cell.data_type == "s", "公式注入应按文本写入")

    # 0 defects: a second project/version with runs but no bugs.
    with store.lock:
        store.db.execute("INSERT INTO projects (id,name,active,created_at) "
                         "VALUES (2,'空缺陷项目',1,?)", (time.time(),))
        store.db.execute("INSERT INTO project_versions (id,project_id,name,kind,state,"
                         "created_at) VALUES (2,2,'v0.1','baseline','active',?)",
                         (time.time(),))
        store.db.execute("INSERT INTO cases (id,title,steps,expected,module_l1,"
                         "case_type,enabled,version_id,project_id,case_no) VALUES "
                         "(1001,'空项目用例','步骤','预期','M','func',1,0,2,'E-1')")
        store.db.execute("INSERT INTO runs (id,case_id,person_id,station_id,device,"
                         "status,started_at,ended_at,version_id,kind) VALUES "
                         "('zero-run',1001,1,1,'dev-Z','pass',?,?,2,'case')",
                         (ts("2026-12-08 09:00"), ts("2026-12-08 09:01")))
        store.db.commit()
    zero = data.collect(store, {
        "project_id": 2, "version_id": 2, "date_from": "2026-12-07",
        "date_to": "2026-12-10", "cutoff": "2026-12-10 14:43",
        "defect_mode": "system", "perf_modules": [], "long_session_id": ""})
    zero_path = WORK / "zero.xlsx"
    builder.build(zero, zero_path)
    zwb = load_workbook(zero_path)
    check(zwb["06 缺陷统计"]["C4"].value == 0, "0 条缺陷应写 0")
    check(zwb["06 缺陷统计"]["B6"].value == 0, "0 条已拒绝应为 0")
    check(zwb["07 缺陷清单"]["A4"].value == "本周期无缺陷记录", "0 条缺陷提示缺失")
    check(all(zwb["07 缺陷清单"].cell(row=4, column=c).value is not None
              for c in range(1, 11)), "0 条缺陷时第 4 行不能留空白")
    check(zwb["08 性能-玩法"]["B5"].value == "本次未采集", "无性能应写本次未采集")
    check(zwb["09 性能-长时"]["B5"].value == "本次未采集", "无长时应写本次未采集")

    # history/permission/source-file lifecycle
    reports = report_store.reports_dir()
    fake_file = reports / "system.xlsx"
    fake_file.write_bytes(system_path.read_bytes())
    rid = report_store.create_report(store, {
        "project_id": 1, "version_id": 1, "project_name": "合成项目",
        "version_name": "v1.0", "period_start": "2026-12-07",
        "period_end": "2026-12-10", "cutoff_at": "2026-12-10 14:43",
        "defect_mode": "system", "filename": "system.xlsx",
        "file_size": fake_file.stat().st_size, "created_by": 1,
        "created_by_name": "张三", "created_at": time.time(),
        "params": params,
    })
    listed = report_store.list_reports(store, {"role": "tester", "person_id": 1,
                                               "legacy": False})
    check(any(item["id"] == rid for item in listed["items"]), "tester 应看到自己的报告")
    check(report_store.require_view(store, {"role": "tester", "person_id": 1,
                                            "legacy": False}, rid), "tester 应能看自己的报告")
    others = report_store.create_report(store, {
        "project_id": 1, "version_id": 1, "project_name": "合成项目",
        "version_name": "v1.0", "defect_mode": "system", "created_by": 2,
        "created_by_name": "李四", "created_at": time.time(),
        "filename": "others.xlsx", "file_size": 0, "params": {},
    })
    check(all(item["id"] != others for item in listed["items"]),
          "tester 不应看到别人创建的报告")
    try:
        report_store.require_view(store, {"role": "tester", "person_id": 1,
                                          "legacy": False}, others)
        raise AssertionError("tester 不应能看别人的报告")
    except names.ReportError as exc:
        check(exc.status == 403, "别人报告对 tester 应为 403")
    customer_row = report_store.create_report(store, {
        "project_id": 1, "version_id": 1, "project_name": "合成项目",
        "version_name": "v1.0", "defect_mode": "customer", "created_by": 1,
        "created_by_name": "张三", "created_at": time.time(),
        "source_filename": "999_customer.xlsx", "source_size": 10,
        "source_sha256": "x", "filename": "", "file_size": 0, "params": {},
    })
    hidden = report_store.list_reports(store, {"role": "tester", "person_id": 1,
                                               "legacy": False})
    check(all(item["defect_mode"] == "system" for item in hidden["items"]),
          "tester 不应看到客户版报告")
    try:
        report_store.require_view(store, {"role": "tester", "person_id": 1,
                                          "legacy": False}, customer_row)
        raise AssertionError("tester 不应能看客户版")
    except names.ReportError as exc:
        check(exc.status == 403, "客户版对 tester 应为 403")
    report_store.delete_report(store, {"role": "lead", "person_id": 1,
                                       "legacy": False}, rid)
    check(not fake_file.exists(), "删除报告应同时删除文件")

    # multipart collector: fields + customer file in one request
    import io
    boundary = "BOUNDARY"
    body = b""
    for key, value in (("project_id", "1"), ("date_from", "2026-12-07"),
                       ("perf_modules", '["Gameplay"]')):
        body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                 % (boundary, key, value)).encode()
    body += ("--%s\r\nContent-Disposition: form-data; name=\"customer_file\";"
             " filename=\"c.xlsx\"\r\nContent-Type: application/octet-stream\r\n\r\n"
             % boundary).encode() + b"PK\x03\x04demo" + b"\r\n"
    body += ("--%s--\r\n" % boundary).encode()

    class FakeHandler:
        headers = {"Content-Type": "multipart/form-data; boundary=%s" % boundary,
                   "Content-Length": str(len(body))}
        rfile = io.BytesIO(body)
        _testapi_body_read = False

    fields, filename, blob = testapi._report_multipart(FakeHandler())
    check(fields["project_id"] == "1", "multipart 字段解析失败")
    check(filename == "c.xlsx" and blob.endswith(b"demo"), "multipart 文件解析失败")

    # full create/delete path through the HTTP handlers with a fake request
    def multipart(fields, file_part=None):
        boundary = "REPORTBOUND"
        chunks = []
        for key, value in fields.items():
            chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\""
                           "\r\n\r\n%s\r\n" % (boundary, key, value)).encode())
        if file_part:
            name, blob = file_part
            chunks.append(("--%s\r\nContent-Disposition: form-data; "
                           "name=\"customer_file\"; filename=\"%s\"\r\n"
                           "Content-Type: application/octet-stream\r\n\r\n"
                           % (boundary, name)).encode())
            chunks.append(blob)
            chunks.append(b"\r\n")
        chunks.append(("--%s--\r\n" % boundary).encode())
        body = b"".join(chunks)
        return boundary, body

    class FakeHandler:
        def __init__(self, boundary, body):
            self.headers = {
                "Content-Type": "multipart/form-data; boundary=%s" % boundary,
                "Content-Length": str(len(body))}
            self.rfile = io.BytesIO(body)
            self._testapi_body_read = False
            self.payload = None
            self.status = None

        def _json(self, payload, status=200):
            self.payload = payload
            self.status = status

    class FakeHub:
        pass

    hub = FakeHub()
    hub.store = store
    base = {"project_id": "1", "version_id": "1", "date_from": "2026-12-07",
            "date_to": "2026-12-10", "cutoff": "2026-12-10 14:43",
            "defect_mode": "system", "perf_modules": '["Gameplay"]',
            "long_session_id": "sess-long"}
    denied = FakeHandler(*multipart(base))
    try:
        testapi._report_create(denied, hub, {"role": "tester", "person_id": 1,
                                             "name": "张三", "legacy": False})
        raise AssertionError("tester POST 生成应被拒绝")
    except names.ReportError as exc:
        check(exc.status == 403, "tester POST 生成应为 403")
    boundary, body = multipart(base)
    handler = FakeHandler(boundary, body)
    testapi._report_create(handler, hub, {"role": "lead", "person_id": 1,
                                          "name": "张三", "legacy": False})
    check(handler.status == 201, "报告创建应返回 201")
    created = handler.payload["report"]
    path = reports / created["filename"]
    check(path.exists() and path.stat().st_size > 0, "报告文件应写入")
    handler2 = FakeHandler(*multipart(dict(base, defect_mode="customer"),
                                      ("c.xlsx", customer_blob)))
    testapi._report_create(handler2, hub, {"role": "lead", "person_id": 1,
                                           "name": "张三", "legacy": False})
    check(handler2.status == 201, "客户报告创建应返回 201")
    customer_report = handler2.payload["report"]
    check(len(customer_report["source_sha256"]) == 64, "源文件哈希应保存")
    check((reports / customer_report["source_filename"]).exists(), "源文件应保存")
    testapi._report_delete(FakeHandler("", b""), hub,
                           {"role": "lead", "person_id": 1, "legacy": False},
                           created["id"])
    check(not path.exists(), "API 删除应移除报告文件")
    report_store.delete_report(store, {"role": "lead", "person_id": 1,
                                       "legacy": False}, customer_report["id"])
    check(not (reports / customer_report["source_filename"]).exists(),
          "删除客户报告应移除源文件")

    print("REPORT SELFTEST OK")
    print("system:", system_path)
    print("customer:", customer_path)
    print("zero:", zero_path)
    print("note: 合成数据，真实库待核")


if __name__ == "__main__":
    main()
