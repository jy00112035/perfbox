"""Build the v2 report template from the vendored v1 workbook.

Run from the repository root:
    python3 tools/build_report_template.py

The v1 file is kept untouched under server/report/templates; the v2 output is
what the report builder loads.  This script only does structural edits: rows
and columns added by the 2026-12 report spec.  It also validates the result so
a broken template fails here instead of at report generation time.
"""

import sys
from copy import copy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "vendor"))

from openpyxl import load_workbook  # noqa: E402
from openpyxl.utils import get_column_letter  # noqa: E402

TEMPLATES = ROOT / "server" / "report" / "templates"
V1 = TEMPLATES / "测试报告_空白模板_v1.xlsx"
V2 = TEMPLATES / "测试报告_空白模板_v2.xlsx"


def _copy_style(src, dst):
    if src is None or dst is None:
        return
    if src.has_style:
        dst._style = copy(src._style)
    if src.number_format:
        dst.number_format = src.number_format
    if src.alignment is not None:
        dst.alignment = copy(src.alignment)
    if src.protection is not None:
        dst.protection = copy(src.protection)


def _copy_row(ws, src_row, dst_row, min_col=1, max_col=None):
    max_col = max_col or ws.max_column
    for col in range(min_col, max_col + 1):
        src = ws.cell(row=src_row, column=col)
        dst = ws.cell(row=dst_row, column=col)
        _copy_style(src, dst)
    if src_row in ws.row_dimensions:
        ws.row_dimensions[dst_row].height = ws.row_dimensions[src_row].height


def _unmerge_all(ws):
    for rng in list(ws.merged_cells.ranges):
        ws.unmerge_cells(str(rng))


def _merge(ws, *ranges):
    for rng in ranges:
        ws.merge_cells(rng)


def _set_row_values(ws, row, values):
    for col, value in values.items():
        ws.cell(row=row, column=col).value = value


def build_00(ws):
    ws["B7"] = "本模板共 11 个页签：00 说明 + 01–10。浅黄底为人工填写区，浅灰底为公式区；公式格不要直接敲文字。"
    ws["B13"] = "通过率、失败数、致命+严重、温度峰值等事实摘要"
    _unmerge_all(ws)
    ws.delete_rows(23, 1)          # 原「11 风险与建议」索引
    _merge(ws,
           "A1:D1", "A11:D11", "A23:D23",
           "B3:D3", "B4:D4", "B5:D5", "B6:D6", "B7:D7", "B8:D8", "B9:D9",
           "B12:D12", "B13:D13", "B14:D14", "B15:D15", "B16:D16",
           "B17:D17", "B18:D18", "B19:D19", "B20:D20", "B21:D21",
           "B22:D22")
    ws["A23"] = "图例：浅黄底=需要人工填写/确认；浅灰底=公式，不要手改；「—」=数据源未提供，不等于 0。"


def build_01(ws):
    ws["A10"] = "五条事实摘要（只陈述记录，不作结论）"
    ws["A15"] = "数据缺口（仅事实）"
    ws["B12"] = "【待填】列出重点玩法的执行次数/关联用例条数、失败与阻塞次数；没有执行的玩法写「未执行」。"
    ws["B15"] = "【待填】只写覆盖缺口、未采集、未闭环等事实，不写「质量不合格/性能不达标」。"
    ws["B5"] = ('=IF(\'03 功能执行\'!B10="—","—",'
                'IFERROR(\'03 功能执行\'!B5/'
                '(\'03 功能执行\'!B5+\'03 功能执行\'!B6),"—"))')
    ws["B6"] = '=IF(\'03 功能执行\'!B6="","—",\'03 功能执行\'!B6)'
    ws["B7"] = ('=IFERROR(IF(COUNT(\'06 缺陷统计\'!C4:D4)=0,"—",'
                'SUM(\'06 缺陷统计\'!C4:D4)),"—")')
    ws["B8"] = '=IF(\'09 性能-长时\'!H37="—","—",\'09 性能-长时\'!H37)'


def build_02(ws):
    ws["B11"] = "盒子系统版本、电视型号、分辨率等；未采集就写「本次未采集」"
    ws["B13"] = "按模块列出执行次数/关联用例条数；不做「深测/仅冒烟」判断"
    ws["B15"] = "执行次数按 run 统计；覆盖用例按所选版本启用用例去重统计；通过率 = 通过 ÷（通过+失败）"


def build_03(ws):
    ws["A2"] = ("按执行次数统计，一次 run 计一次；同一用例重跑会重复计数。"
                "只填 pass/fail/blocked/skip/duplicate 五种有效状态，不含 running/error/cancelled。")
    _unmerge_all(ws)
    ws.insert_rows(9, 1)
    _copy_row(ws, 8, 9, 1, 6)
    # 顶部五种结果行
    ws["A9"] = "重复"
    ws["D10"] = "同一条用例重跑会重复计数"
    for row in range(5, 10):
        ws.cell(row=row, column=3).value = (
            '=IF($B$10="—","",IFERROR(B%d/$B$10,""))' % row)
    ws["B10"] = '=IF(COUNT(B5:B9)=0,"—",SUM(B5:B9))'
    ws["C10"] = '=IF(COUNT(C5:C9)=0,"",SUM(C5:C9))'
    # 按天表：表头 13，数据 14–27，合计 28
    ws["A13"] = "日期"
    ws["B13"] = "通过"
    ws["C13"] = "失败"
    ws["D13"] = "阻塞"
    ws["E13"] = "跳过"
    ws["F13"] = "重复"
    ws["G13"] = "合计"
    for row in range(14, 28):
        ws.cell(row=row, column=6).value = None
        ws.cell(row=row, column=7).value = (
            '=IF(COUNT(B%d:F%d)=0,"",SUM(B%d:F%d))' % (row, row, row, row))
    ws["A28"] = "合计"
    for col in range(2, 7):
        letter = get_column_letter(col)
        ws.cell(row=28, column=col).value = (
            '=IF(COUNT(%s14:%s27)=0,"—",SUM(%s14:%s27))'
            % (letter, letter, letter, letter))
    ws["G28"] = '=IF(COUNT(G14:G27)=0,"—",SUM(G14:G27))'
    ws["A29"] = ("校验：本页 B5:B9 应与「04 模块明细」合计行五种结果一致；"
                 "G28 应等于 B10。")
    ws["A30"] = None
    ws.column_dimensions["G"].width = 12
    _merge(ws, "A1:D1", "A2:D2", "A12:G12", "A29:G29")


def build_04(ws):
    ws["A2"] = ("有效执行 = 通过 + 失败；失败占比 = 失败 ÷ 有效执行；"
                "重复单列，不计有效执行，阻塞和跳过也不计入分母。")
    _unmerge_all(ws)
    ws.insert_cols(6, 1)
    ws["A45"] = "合计"
    ws["F4"] = "重复"
    ws["G4"] = "有效执行"
    ws["H4"] = "失败占比"
    ws["I4"] = "备注"
    for row in range(5, 45):
        _copy_style(ws.cell(row=row, column=5), ws.cell(row=row, column=6))
        ws.cell(row=row, column=6).value = None
        ws.cell(row=row, column=7).value = (
            '=IF(COUNT(B%d:C%d)=0,"",B%d+C%d)' % (row, row, row, row))
        ws.cell(row=row, column=8).value = (
            '=IF(OR(G%d="",G%d=0),"—",C%d/G%d)' % (row, row, row, row))
    for col in range(2, 7):
        letter = get_column_letter(col)
        ws.cell(row=45, column=col).value = (
            '=IF(COUNT(%s5:%s44)=0,"—",SUM(%s5:%s44))'
            % (letter, letter, letter, letter))
    ws["G45"] = '=IF(COUNT(G5:G44)=0,"—",SUM(G5:G44))'
    ws["H45"] = '=IF(OR(G45="",G45=0),"—",C45/G45)'
    ws["I45"] = "应与 03 功能执行一致"
    ws["A47"] = ("「—」表示该模块没有可判执行（有效执行=0），不是 0% 失败率。"
                 "只列实际有执行的模块；排序：失败占比降序、有效执行降序、总执行数降序、模块名升序。")
    for dim, width in (("A", 26), ("B", 10), ("C", 10), ("D", 10), ("E", 10),
                       ("F", 10), ("G", 12), ("H", 12), ("I", 52)):
        ws.column_dimensions[dim].width = width
    _merge(ws, "A1:I1", "A2:I2", "A47:I47")


def build_05(ws):
    ws["A2"] = ("逐场景记录结果；结果列只能填 通过/失败/阻塞/跳过/重复/未执行。"
                "执行记录若未写明延迟与丢包参数，必须在说明列注明「参数未记录」。")
    ws["A25"] = "其余 0 条（未展开）"
    for dv in list(ws.data_validations.dataValidation):
        ws.data_validations.dataValidation.remove(dv)
    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(type="list",
                        formula1='"通过,失败,阻塞,跳过,重复,未执行"',
                        allow_blank=True)
    dv.add("C5:C25")
    ws.add_data_validation(dv)
    _copy_row(ws, 30, 31, 1, 4)
    _copy_row(ws, 30, 32, 1, 4)
    ws["A31"] = "重复"
    ws["B31"] = '=COUNTIF($C$5:$C$25,"重复")'
    ws["A32"] = "未执行"
    ws["B32"] = '=COUNTIF($C$5:$C$25,"未执行")'
    ws["A33"] = "合计"
    ws["B33"] = "=SUM(B27:B32)"
    for row, label in zip(range(27, 31), ("通过", "失败", "阻塞", "跳过")):
        ws.cell(row=row, column=2).value = (
            '=COUNTIF($C$5:$C$25,"%s")' % label)
    _merge(ws, "A1:D1", "A2:D2", "A26:D26")


def build_06(ws):
    _unmerge_all(ws)
    ws.insert_rows(6, 1)
    _copy_row(ws, 5, 6, 1, 7)
    ws["A4"] = "累计发现"
    ws["B4"] = '=IF(COUNTIF(C4:G4,"—")=5,"—",SUM(C4:G4))'
    ws["A5"] = "已关闭"
    ws["B5"] = '=IF(COUNTIF(C5:G5,"—")=5,"—",SUM(C5:G5))'
    ws["A6"] = "已拒绝"
    ws["B6"] = "—"
    for col in range(3, 8):
        ws.cell(row=6, column=col).value = "—"
    ws["A7"] = "遗留"
    ws["B7"] = ('=IF(OR(NOT(ISNUMBER(B4)),NOT(ISNUMBER(B5)),'
                'NOT(ISNUMBER(B6))),"—",B4-B5-B6)')
    for col in range(3, 8):
        letter = get_column_letter(col)
        ws.cell(row=7, column=col).value = (
            '=IF(OR(NOT(ISNUMBER(%s4)),NOT(ISNUMBER(%s5)),'
            'NOT(ISNUMBER(%s6))),"—",%s4-%s5-%s6)'
            % (letter, letter, letter, letter, letter, letter))
    ws["A8"] = ("「—」表示数据源未提供状态字段，无法统计，不等于 0。"
                "系统模式遗留 = 累计发现 − 已关闭 − 已拒绝；"
                "客户模式无关闭字段时，已关闭与遗留写「—」，已拒绝照实填。")
    ws["A10"] = "问题模块分布"
    ws["B32"] = '=IF(COUNT(B12:B31)=0,"—",SUM(B12:B31))'
    _merge(ws,
           "A1:G1", "A8:G8", "A10:G10", "B11:G11",
           *["B%d:G%d" % (r, r) for r in range(12, 32)])


def build_09(ws):
    # v1 already has 20 hourly rows and the total on row 37; only summary text
    # changes so the template reads as the v2 spec.
    ws["A2"] = ("只记录连续监控（≥2 小时且关联 run）的实测值；"
                "没有长时监控时保留本页并写「本次未采集」，不要删除页签。")


def build_10(ws):
    _unmerge_all(ws)
    ws.insert_rows(7, 2)
    _copy_row(ws, 6, 7, 1, 2)
    _copy_row(ws, 6, 8, 1, 2)
    ws["A7"] = "重复执行"
    ws["B7"] = "同一用例重复执行单列；计入执行总数，不计失败、不进通过率分母。"
    ws["A8"] = "未执行"
    ws["B8"] = ("所选版本 module_l1='网络异常' 的启用用例中，报告周期内没有有效 run 的记录；"
                "在 05 单列，不属于有效执行。")
    ws["B4"] = ("统计 runs 中 status ∈ {pass, fail, blocked, skip, duplicate} 的记录数；"
                "一次 run 计一次，重跑重复计数；running/error/cancelled 不计入。")
    ws["B5"] = ("所选版本启用用例集合内，报告周期内至少有一条有效 run 的去重 case 数。")
    ws["B6"] = "覆盖用例 ÷ 所选版本 enabled 用例数；分母为 0 时写「—」。"
    ws["A26"] = ("报告与统计页差异：本报告按所选版本 + 周期 + 五种有效状态统计 run；"
                 "统计页按实时 run、可能跨版本并计入 running/error/cancelled，"
                 "两者口径不同、数字允许不一致。")
    _copy_style(ws["A4"], ws["A26"])
    _merge(ws, "A1:B1", "A26:B26")


def validate(path):
    wb = load_workbook(path)
    names = wb.sheetnames
    assert names == ["00 说明", "01 摘要", "02 概况", "03 功能执行", "04 模块明细",
                     "05 弱网断网", "06 缺陷统计", "07 缺陷清单", "08 性能-玩法",
                     "09 性能-长时", "10 指标口径"], names
    assert "11 风险与建议" not in names

    ws = wb["03 功能执行"]
    assert [ws.cell(row=r, column=1).value for r in range(5, 10)] == \
        ["通过", "失败", "阻塞", "跳过", "重复"]
    assert ws["A10"].value == "合计"
    assert ws["A13"].value == "日期" and ws["G13"].value == "合计"
    assert ws["A28"].value == "合计"
    assert "B5:B9" in str(ws["A29"].value)

    ws = wb["04 模块明细"]
    assert [ws.cell(row=4, column=c).value for c in range(1, 10)] == \
        ["模块", "通过", "失败", "阻塞", "跳过", "重复", "有效执行", "失败占比", "备注"]
    assert ws["A45"].value == "合计"

    ws = wb["05 弱网断网"]
    assert ws["A25"].value.startswith("其余")
    assert [ws.cell(row=r, column=1).value for r in range(27, 33)] == \
        ["通过", "失败", "阻塞", "跳过", "重复", "未执行"]
    assert ws["B33"].value == "=SUM(B27:B32)"
    dv = ws.data_validations.dataValidation
    assert any("未执行" in (d.formula1 or "") and "C5:C25" in str(d.sqref)
               for d in dv), [str(d.sqref) for d in dv]

    ws = wb["06 缺陷统计"]
    assert [ws.cell(row=r, column=1).value for r in range(4, 8)] == \
        ["累计发现", "已关闭", "已拒绝", "遗留"]
    assert ws["A32"].value == "合计"

    ws = wb["09 性能-长时"]
    assert ws["A37"].value == "合计/均值"
    assert "H37" in wb["01 摘要"]["B8"].value

    ws = wb["10 指标口径"]
    assert "duplicate" in ws["B4"].value
    assert "所选版本" in ws["B6"].value
    assert "报告与统计页差异" in str(ws["A26"].value)

    assert "11 个页签" in wb["00 说明"]["B7"].value
    print("template OK:", path, "sheets=", len(names))


def main():
    wb = load_workbook(V1)
    build_00(wb["00 说明"])
    build_01(wb["01 摘要"])
    build_02(wb["02 概况"])
    build_03(wb["03 功能执行"])
    build_04(wb["04 模块明细"])
    build_05(wb["05 弱网断网"])
    build_06(wb["06 缺陷统计"])
    build_09(wb["09 性能-长时"])
    build_10(wb["10 指标口径"])
    if "11 风险与建议" in wb.sheetnames:
        del wb["11 风险与建议"]
    wb.calculation.fullCalcOnLoad = True
    wb.save(V2)
    validate(V2)


if __name__ == "__main__":
    main()
