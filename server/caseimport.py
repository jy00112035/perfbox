"""Excel / CSV case import (P3).

Standard library only: an .xlsx file is just a ZIP of XML parts, so
zipfile + ElementTree replace openpyxl. This module owns parsing, header
mapping, row validation and the preview plan; storage.py owns the atomic
write, and testapi.py only moves bytes and JSON.
"""

import csv
import hashlib
import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

MODES = ("skip", "overwrite", "error")

# Canonical 16 columns, in the order the template writes them.
FIELDS = (
    "case_no", "module_l1", "module_l2", "module_l3", "title", "priority",
    "test_item", "design_method", "coverage", "body_action", "precondition",
    "test_data", "steps", "expected", "overlap_refs", "requirement_ref",
)

FIELD_LABELS = {
    "case_no": "用例编号", "module_l1": "一级模块", "module_l2": "二级模块",
    "module_l3": "三级模块", "title": "用例名称", "priority": "优先级",
    "test_item": "测试项", "design_method": "设计方法", "coverage": "覆盖点",
    "body_action": "体感动作与站位", "precondition": "前置条件",
    "test_data": "测试数据", "steps": "测试步骤", "expected": "预期结果",
    "overlap_refs": "备注（重叠通用用例编号）", "requirement_ref": "关联需求出处",
    "case_type": "类型", "suite": "套件",
}

HEADER_ORDER = tuple(FIELD_LABELS[f] for f in FIELDS)

_ALIASES = {
    "case_no": ("用例编号", "编号", "用例ID", "用例id", "用例编号(重叠通用用例编号)"),
    "module_l1": ("一级模块", "模块1", "一级分类", "一级模块名"),
    "module_l2": ("二级模块", "模块2", "二级分类", "二级模块名"),
    "module_l3": ("三级模块", "模块3", "三级分类", "三级模块名"),
    "title": ("用例名称", "用例标题", "标题", "名称"),
    "priority": ("优先级", "优先级别"),
    "test_item": ("测试项", "测试类型", "用例类型"),
    "design_method": ("设计方法",),
    "coverage": ("覆盖点", "覆盖范围"),
    "body_action": ("体感动作与站位", "体感动作和站位", "体感动作", "站位"),
    "precondition": ("前置条件", "前置"),
    "test_data": ("测试数据", "数据"),
    "steps": ("测试步骤", "操作步骤", "步骤"),
    "expected": ("预期结果", "预期"),
    "overlap_refs": ("备注(重叠通用用例编号)", "备注", "重叠通用用例编号",
                     "通用用例编号", "重叠用例"),
    "requirement_ref": ("关联需求出处", "需求出处", "关联需求", "需求编号"),
}
REQUIRED_FIELDS = ("case_no", "title", "priority", "steps", "expected")

CLIP_LIMITS = {
    "title": 200, "precondition": 2000, "expected": 2000, "coverage": 2000,
    "body_action": 2000, "test_data": 2000, "design_method": 100,
    "overlap_refs": 500, "requirement_ref": 500,
    "module_l1": 64, "module_l2": 64, "module_l3": 64, "test_item": 200,
}
COMPARE_FIELDS = ("case_no", "title", "precondition", "priority", "steps",
                  "expected", "test_item", "design_method", "coverage",
                  "body_action", "test_data", "overlap_refs",
                  "requirement_ref", "module_l1", "module_l2", "module_l3")
MAX_WARNINGS = 200
MAX_DANGLING = 100


class ImportProblem(Exception):
    """A whole-file problem (bad format, missing columns, too many rows)."""

    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _local(tag):
    return str(tag).rsplit("}", 1)[-1]


# ---- xlsx ----------------------------------------------------------------
def _col_index(ref):
    match = re.match(r"([A-Za-z]+)", ref or "")
    if not match:
        return None
    index = 0
    for ch in match.group(1).upper():
        index = index * 26 + (ord(ch) - 64)
    return index - 1


def _shared_strings(zf):
    try:
        raw = zf.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    root = ET.fromstring(raw)
    out = []
    for si in root:
        if _local(si.tag) != "si":
            continue
        parts = []
        for node in si:
            tag = _local(node.tag)
            if tag == "t":
                parts.append(node.text or "")
            elif tag == "r":
                for child in node:
                    if _local(child.tag) == "t":
                        parts.append(child.text or "")
        out.append("".join(parts))
    return out


def _cell_text(cell, shared):
    kind = cell.attrib.get("t", "")
    if kind == "inlineStr":
        return "".join(node.text or "" for node in cell.iter()
                       if _local(node.tag) == "t")
    value = None
    for node in cell:
        if _local(node.tag) == "v":
            value = node
            break
    if value is None:
        return ""
    text = value.text or ""
    if kind == "s":
        try:
            return shared[int(text)]
        except (ValueError, IndexError):
            return ""
    if kind == "b":
        return "1" if text.strip().lower() in ("1", "true") else "0"
    return text


def _first_sheet_path(zf):
    """workbook.xml + rels -> first worksheet part; falls back to sheet1."""
    sheet_count = 0
    try:
        workbook = ET.fromstring(zf.read("xl/workbook.xml"))
        sheets = [node for node in workbook.iter() if _local(node.tag) == "sheet"]
        sheet_count = len(sheets)
        if sheets:
            rid = next((v for k, v in sheets[0].attrib.items()
                        if _local(k) == "id"), "")
            rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            target = ""
            for rel in rels:
                if _local(rel.tag) == "Relationship" and rel.attrib.get("Id") == rid:
                    target = rel.attrib.get("Target") or ""
                    break
            if target:
                target = target.lstrip("/")
                if not target.startswith("xl/"):
                    target = "xl/" + target
                if target in zf.namelist():
                    return target, sheet_count
    except (KeyError, ET.ParseError):
        pass
    names = sorted(name for name in zf.namelist()
                   if re.match(r"xl/worksheets/sheet\d+\.xml$", name))
    if not names:
        raise ImportProblem("bad_xlsx", "压缩包里找不到工作表")
    return names[0], sheet_count or len(names)


def _read_xlsx(blob):
    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        raise ImportProblem("bad_xlsx", "文件不是有效的 .xlsx（请另存为 .xlsx 后重试）")
    with zf:
        sheet_path, sheet_count = _first_sheet_path(zf)
        shared = _shared_strings(zf)
        try:
            root = ET.fromstring(zf.read(sheet_path))
        except (KeyError, ET.ParseError):
            raise ImportProblem("bad_xlsx", "工作表内容损坏，无法解析")
        merged = sum(1 for node in root.iter() if _local(node.tag) == "mergeCell")
        rows = []
        for row_el in root.iter():
            if _local(row_el.tag) != "row":
                continue
            cells = {}
            for cell in row_el:
                if _local(cell.tag) != "c":
                    continue
                index = _col_index(cell.attrib.get("r", ""))
                if index is None:
                    continue
                cells[index] = _cell_text(cell, shared)
            width = max(cells) + 1 if cells else 0
            rows.append([cells.get(i, "") for i in range(width)])
    return rows, {"sheet_count": sheet_count, "merged_cells": merged}


# ---- csv -----------------------------------------------------------------
def _decode_csv(blob):
    if blob.startswith(b"\xef\xbb\xbf"):
        return blob.decode("utf-8-sig")
    if blob.startswith((b"\xff\xfe", b"\xfe\xff")):
        return blob.decode("utf-16")
    for encoding in ("utf-8", "gb18030"):
        try:
            return blob.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ImportProblem("bad_encoding", "无法识别文件编码，请另存为 UTF-8 或 GBK 的 CSV")


def _read_csv(blob):
    text = _decode_csv(blob)
    try:
        rows = [list(row) for row in csv.reader(io.StringIO(text, newline=""))]
    except csv.Error as exc:
        raise ImportProblem("bad_csv", "CSV 解析失败：%s" % exc)
    return rows, {"sheet_count": 1, "merged_cells": 0}


# ---- header / row mapping ------------------------------------------------
def _norm_header(value):
    text = str(value or "").strip()
    text = text.replace("（", "(").replace("）", ")").replace("*", "")
    return re.sub(r"\s+", "", text)


_ALIAS_LOOKUP = {}
for _field, _names in _ALIASES.items():
    for _name in _names:
        _ALIAS_LOOKUP[_norm_header(_name)] = _field


def _find_header(rows):
    for index in range(min(len(rows), 5)):
        cells = rows[index] or []
        mapping = {}
        ignored = []
        for col, cell in enumerate(cells):
            field = _ALIAS_LOOKUP.get(_norm_header(cell))
            if field and field not in mapping:
                mapping[field] = col
            elif not field and str(cell or "").strip():
                ignored.append(str(cell).strip())
        if len(mapping) >= 4:
            missing = [FIELD_LABELS[f] for f in REQUIRED_FIELDS if f not in mapping]
            if missing:
                raise ImportProblem(
                    "missing_columns", "缺少必填列：" + "、".join(missing),
                    {"missing": missing})
            return index, mapping, ignored
    raise ImportProblem(
        "header_not_found",
        "前 5 行里没有找到表头（至少需要 4 个已知列名，如 用例编号/用例名称/测试步骤/预期结果）")


def _cell(cells, mapping, field):
    col = mapping.get(field)
    if col is None or col >= len(cells):
        return ""
    return str(cells[col] if cells[col] is not None else "")


def _parse_priority(raw):
    text = str(raw or "").strip()
    if not text:
        return None
    match = re.fullmatch(r"[Pp]\s*([0-3])", text)
    if match:
        return max(1, min(3, int(match.group(1)) + 1))
    lowered = text.lower()
    if lowered in ("高", "high", "h", "紧急"):
        return 1
    if lowered in ("中", "mid", "medium", "m", "普通"):
        return 2
    if lowered in ("低", "low", "l"):
        return 3
    try:
        number = int(float(text))
    except ValueError:
        return None
    return number if 1 <= number <= 3 else None


def _split_steps(raw):
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n")
    return [line.strip() for line in text.split("\n") if line.strip()]


def _clip(text, limit):
    text = str(text or "")
    return text, len(text) > limit


def _records_from_rows(rows, header_index, mapping):
    errors, warnings = [], []
    records = []
    missing_test_item = []
    truncated = 0
    total_rows = 0

    def warn(row_no, code, message):
        if len(warnings) < MAX_WARNINGS:
            warnings.append({"row": row_no, "code": code, "message": message})

    for offset in range(header_index + 1, len(rows)):
        cells = rows[offset] or []
        if not any(str(cell or "").strip() for cell in cells):
            continue
        total_rows += 1
        row_no = offset + 1
        raw = {field: _cell(cells, mapping, field) for field in FIELDS}
        case_no = raw["case_no"].strip()
        if len(case_no) > 64:
            errors.append({"row": row_no, "case_no": case_no[:64], "field": "case_no",
                           "message": "用例编号超过 64 个字符"})
            case_no = case_no[:64]
        title = raw["title"].strip()
        if not case_no:
            errors.append({"row": row_no, "case_no": "", "field": "case_no",
                           "message": "用例编号不能为空"})
        if not title:
            errors.append({"row": row_no, "case_no": case_no, "field": "title",
                           "message": "用例名称不能为空"})
        priority = _parse_priority(raw["priority"])
        if priority is None:
            errors.append({"row": row_no, "case_no": case_no, "field": "priority",
                           "message": "优先级无法识别：%s" % (raw["priority"].strip() or "（空）")})
        steps = _split_steps(raw["steps"])
        if not steps:
            errors.append({"row": row_no, "case_no": case_no, "field": "steps",
                           "message": "测试步骤不能为空"})
        elif len(steps) > 100:
            errors.append({"row": row_no, "case_no": case_no, "field": "steps",
                           "message": "测试步骤超过 100 条"})
        else:
            for step_no, step in enumerate(steps, 1):
                if len(step) > 500:
                    errors.append({"row": row_no, "case_no": case_no, "field": "steps",
                                   "message": "第 %d 条步骤超过 500 字" % step_no})
                    break
        expected = raw["expected"]
        if not expected.strip():
            errors.append({"row": row_no, "case_no": case_no, "field": "expected",
                           "message": "预期结果不能为空"})
        test_item = raw["test_item"].strip()
        if not test_item:
            missing_test_item.append(row_no)
        values = {}
        for field in FIELDS:
            if field in ("steps", "priority", "case_no", "title"):
                continue
            text = raw[field].strip()
            limit = CLIP_LIMITS.get(field)
            if limit:
                text, cut = _clip(text, limit)
                if cut:
                    truncated += 1
                    warn(row_no, "truncated",
                         "%s 超过 %d 字，已截断" % (FIELD_LABELS[field], limit))
            values[field] = text
        record = {
            "row": row_no,
            "case_no": case_no,
            "title": title,
            "priority": priority or 2,
            "steps": steps,
            "expected": expected[:2000],
            "test_item": test_item,
            "case_type": "other",
            "case_type_raw": test_item,
            "suite": values.get("module_l1", ""),
        }
        for field, text in values.items():
            record[field] = text
        record["module_l1"] = values.get("module_l1", "")
        record["module_l2"] = values.get("module_l2", "")
        record["module_l3"] = values.get("module_l3", "")
        records.append(record)

    if len(records) > 2000:
        raise ImportProblem("too_many_rows", "单次最多导入 2000 行，当前 %d 行" % len(records))

    seen = {}
    for record in records:
        seen.setdefault(record["case_no"].upper(), []).append(record["row"])
    for key, row_numbers in seen.items():
        if len(row_numbers) > 1:
            for row_no in row_numbers:
                errors.append({
                    "row": row_no, "case_no": key, "field": "case_no",
                    "message": "文件内编号重复（第 %s 行）" %
                               "、".join(str(n) for n in row_numbers)})
    errors.sort(key=lambda item: (item["row"], item["field"]))
    bad_rows = {item["row"] for item in errors}
    records = [record for record in records if record["row"] not in bad_rows]

    nos = sorted({r["case_no"].upper() for r in records})
    digest = hashlib.sha256(json.dumps(
        [nos, [[r.get(f) for f in COMPARE_FIELDS] for r in records]],
        ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return records, errors, warnings, missing_test_item, digest, total_rows


def _prepare_record_types(records):
    from storage import normalize_case_type
    for record in records:
        record["case_type"] = normalize_case_type(record.get("test_item"), "")
    return records


def parse_file(filename, blob):
    """Parse bytes into normalised records plus row-level errors."""
    name = str(filename or "").lower()
    if name.endswith(".xls") and not name.endswith(".xlsx"):
        raise ImportProblem("xls_unsupported",
                            "不支持老式 .xls，请用 Excel 另存为 .xlsx 后再上传")
    if name.endswith(".xlsx"):
        rows, meta = _read_xlsx(blob)
        fmt = "xlsx"
    elif name.endswith(".csv"):
        rows, meta = _read_csv(blob)
        fmt = "csv"
    else:
        raise ImportProblem("unsupported_file", "只支持 .xlsx 和 .csv 文件")
    header_index, mapping, ignored = _find_header(rows)
    records, errors, warnings, missing_test_item, digest, total_rows = _records_from_rows(
        rows, header_index, mapping)
    _prepare_record_types(records)
    if not records and not errors:
        raise ImportProblem("empty_rows", "表头下面没有数据行")
    sheet_count = meta.get("sheet_count") or 1
    if sheet_count > 1:
        warnings.insert(0, {"row": 0, "code": "extra_sheets",
                            "message": "文件有 %d 个工作表，仅导入第一个" % sheet_count})
    if meta.get("merged_cells"):
        warnings.insert(0, {"row": 0, "code": "merged_cells",
                            "message": "存在 %d 处合并单元格，导入取左上角的值" %
                                       meta["merged_cells"]})
    return {
        "format": fmt, "header_row": header_index + 1,
        "records": records, "errors": errors, "warnings": warnings,
        "missing_test_item_rows": missing_test_item,
        "ignored_columns": ignored, "digest": digest,
        "total_rows": total_rows,
        "merged_cells": meta.get("merged_cells") or 0,
    }


# ---- preview plan --------------------------------------------------------
def _row_values(record):
    values = {field: record.get(field, "") for field in FIELDS
              if field not in ("steps",)}
    values["steps"] = json.dumps(record.get("steps") or [], ensure_ascii=False)
    values["suite"] = values.get("module_l1", "")
    values["case_type"] = record.get("case_type") or "other"
    values["case_type_raw"] = record.get("case_type_raw") or ""
    return values


def _same(field, record, stored):
    new = record.get(field)
    if field == "priority":
        try:
            return int(stored or 0) == int(new or 0)
        except (TypeError, ValueError):
            return False
    if field == "steps":
        try:
            old_steps = json.loads(stored or "[]")
        except ValueError:
            old_steps = []
        return list(old_steps) == list(new or [])
    if field == "case_no":
        return str(stored or "").strip().upper() == str(new or "").strip().upper()
    return str(stored or "").strip() == str(new or "").strip()


def _changed_fields(record, stored):
    return [field for field in COMPARE_FIELDS
            if not _same(field, record, stored.get(field))]


def _ref_tokens(text):
    tokens = []
    for part in re.split(r"[,，、;；/\s]+", str(text or "")):
        part = part.strip()
        if part and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-./]*", part):
            tokens.append(part)
    return tokens


def plan_import(store, project_id, parsed, mode="skip"):
    """Classify every parsed row against the baseline (no writes)."""
    if mode not in MODES:
        raise ImportProblem("mode_invalid", "mode 必须是 overwrite / skip / error")
    existing = store.baseline_case_index(project_id)
    known = set(existing.keys())
    known.update(record["case_no"].upper() for record in parsed["records"])
    errors = list(parsed["errors"])
    warnings = list(parsed["warnings"])
    creates, updates = [], []
    preview_rows = []
    unchanged = skipped = 0
    dangling = []
    for record in parsed["records"]:
        key = record["case_no"].upper()
        current = existing.get(key)
        refs = _ref_tokens(record.get("overlap_refs"))
        for ref in refs:
            if ref.upper() not in known:
                dangling.append({"row": record["row"], "ref": ref})
        if not current:
            creates.append(record)
            preview_rows.append({"row": record["row"], "case_no": record["case_no"],
                                 "kind": "create", "changed_fields": [],
                                 "changed_labels": []})
            continue
        if mode == "skip":
            skipped += 1
            preview_rows.append({"row": record["row"], "case_no": record["case_no"],
                                 "kind": "skip", "changed_fields": [],
                                 "changed_labels": []})
            continue
        if mode == "error":
            errors.append({"row": record["row"], "case_no": record["case_no"],
                           "field": "case_no", "message": "编号已存在，按当前策略整批拒绝"})
            preview_rows.append({"row": record["row"], "case_no": record["case_no"],
                                 "kind": "error", "changed_fields": [],
                                 "changed_labels": []})
            continue
        changed = _changed_fields(record, current)
        if not changed:
            unchanged += 1
            preview_rows.append({"row": record["row"], "case_no": record["case_no"],
                                 "kind": "unchanged", "changed_fields": [],
                                 "changed_labels": []})
            continue
        updates.append((int(current["id"]), _row_values(record)))
        preview_rows.append({
            "row": record["row"], "case_no": record["case_no"], "kind": "update",
            "changed_fields": changed,
            "changed_labels": [FIELD_LABELS.get(f, f) for f in changed]})
    dangling_total = len(dangling)
    if dangling_total > MAX_DANGLING:
        dangling = dangling[:MAX_DANGLING]
    errors.sort(key=lambda item: (item["row"], item.get("field", "")))
    missing = parsed.get("missing_test_item_rows") or []
    if missing:
        warnings.append({
            "row": 0, "code": "missing_test_item",
            "message": "%d 条用例「测试项」为空，类型按「其他」处理" % len(missing)})
    return {
        "dry_run": True,
        "mode": mode,
        "format": parsed["format"],
        "header_row": parsed["header_row"],
        "total": parsed.get("total_rows", len(parsed["records"])),
        "to_create": len(creates),
        "to_update": len(updates),
        "to_skip": skipped,
        "unchanged": unchanged,
        "blocked": bool(errors),
        "errors": errors,
        "warnings": warnings,
        "missing_test_item": len(missing),
        "missing_test_item_rows": missing[:50],
        "ignored_columns": parsed["ignored_columns"],
        "merged_cells": parsed["merged_cells"],
        "dangling": dangling,
        "dangling_count": dangling_total,
        "rows": preview_rows[:200],
        "digest": parsed["digest"],
        "_creates": creates,
        "_updates": updates,
    }


def build_template():
    """Minimal xlsx with the 16 headers and one example row (inline strings)."""
    sample = {
        "case_no": "MOD-001", "module_l1": "冷启动", "module_l2": "应用启动",
        "module_l3": "首帧", "title": "冷启动首帧耗时", "priority": "P1",
        "test_item": "性能", "design_method": "场景法", "coverage": "首次进入主界面",
        "body_action": "站立，右臂前伸", "precondition": "设备已连接",
        "test_data": "无", "steps": "启动应用\n等待首帧渲染\n记录耗时",
        "expected": "首帧耗时低于 1.5 秒", "overlap_refs": "MOD-002",
        "requirement_ref": "REQ-100",
    }

    def sheet_xml():
        rows = []
        for row_no, values in enumerate(
                [HEADER_ORDER, tuple(sample[f] for f in FIELDS)], 1):
            cells = []
            for col, value in enumerate(values):
                ref = "%s%d" % (_letters(col), row_no)
                cells.append('<c r="%s" t="inlineStr"><is><t xml:space="preserve">%s'
                             '</t></is></c>' % (ref, escape(str(value))))
            rows.append('<row r="%d">%s</row>' % (row_no, "".join(cells)))
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<cols><col min="1" max="16" width="22" customWidth="1"/></cols>'
                '<sheetData>%s</sheetData></worksheet>' % "".join(rows))

    parts = {
        "[Content_Types].xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>',
        "_rels/.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>',
        "xl/workbook.xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="用例" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '</Relationships>',
        "xl/worksheets/sheet1.xml": sheet_xml(),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in parts.items():
            zf.writestr(name, text.encode("utf-8"))
    return buffer.getvalue()


def _letters(index):
    out = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out
