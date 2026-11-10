"""Resolve an APK's application label (its human-readable app name).

Zero third-party dependencies, and no need to pull the whole APK over adb:
a 150 MB Unity game only costs ~10 KB (AndroidManifest.xml) plus its
resources.arsc (usually a few KB to ~1 MB) because we read the entries with
the device's /system/bin/unzip through `adb exec-out`.

AndroidManifest.xml is binary AXML and `android:label` is normally a
reference such as 0x7f040005, so the second step looks that id up in
resources.arsc's global string pool. Everything is cached on disk per device
so switching games does not re-parse an APK.

If a label cannot be resolved the caller falls back to the package name.
Manual overrides live in labels.json, e.g.:

    {"overrides": {"com.youdoo.yd1072": "我的测试游戏"}}
"""

import json
import re
import struct
import subprocess
import threading
from pathlib import Path

RES_STRING_POOL_TYPE = 0x0001
RES_TABLE_TYPE = 0x0002
RES_XML_START_ELEMENT_TYPE = 0x0102
RES_TABLE_PACKAGE_TYPE = 0x0200
RES_TABLE_TYPE_TYPE = 0x0201
TYPE_STRING = 0x03
TYPE_REFERENCE = 0x01
FLAG_COMPLEX = 0x0001
UTF8_FLAG = 0x0100
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
# A real Android package name: dotted, ASCII, no spaces or CJK. Guards the
# cache against junk keys produced when a bad parse shifted a label into the
# package slot (e.g. {"脑力训练营": ""}).
PKG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")


def valid_pkg(pkg):
    return bool(PKG_RE.match(pkg or ""))


def _u16(data, off):
    return struct.unpack_from("<H", data, off)[0]


def _u32(data, off):
    return struct.unpack_from("<I", data, off)[0]


def _chunk(data, off):
    return struct.unpack_from("<HHI", data, off)  # type, headerSize, size


def _read_len8(data, off):
    """Variable-length (1-2 byte) length prefix used by UTF-8 string pools."""
    n = data[off]
    off += 1
    if n & 0x80:
        n = ((n & 0x7F) << 8) | data[off]
        off += 1
    return n, off


def _read_len16(data, off):
    n = _u16(data, off)
    off += 2
    if n & 0x8000:
        n = ((n & 0x7FFF) << 16) | _u16(data, off)
        off += 2
    return n, off


def string_pool(data, off):
    """Return (strings, end_offset) for a ResStringPool chunk."""
    typ, header_size, size = _chunk(data, off)
    if typ != RES_STRING_POOL_TYPE or size <= 0 or off + size > len(data):
        raise ValueError("not a string pool chunk")
    count, _styles, flags, strings_start, _ = struct.unpack_from(
        "<IIIII", data, off + 8)
    utf8 = bool(flags & UTF8_FLAG)
    offsets = [_u32(data, off + header_size + 4 * i) for i in range(count)]
    base = off + strings_start
    strings = []
    for rel in offsets:
        p = base + rel
        try:
            if utf8:
                # aapt stores the UTF-16 length FIRST, then the UTF-8 byte
                # length. Reading them in the opposite order truncates CJK
                # names to a single character.
                _utf16_len, p = _read_len8(data, p)
                utf8_len, p = _read_len8(data, p)
                strings.append(data[p:p + utf8_len].decode("utf-8", "replace"))
            else:
                n, p = _read_len16(data, p)
                strings.append(data[p:p + n * 2].decode("utf-16-le", "replace"))
        except (IndexError, struct.error):
            strings.append("")
    return strings, off + size


def axml_label(data):
    """Find <application android:label=...>.

    Returns a plain string, an int resource id, or None.
    """
    if len(data) < 8 or _chunk(data, 0)[0] != 0x0003:
        return None
    strings = []
    p = 8
    while p + 8 <= len(data):
        typ, header_size, size = _chunk(data, p)
        if size <= 0 or p + size > len(data):
            break
        if typ == RES_STRING_POOL_TYPE:
            strings, _ = string_pool(data, p)
        elif typ == RES_XML_START_ELEMENT_TYPE:
            _line, _comment, _ns, name = struct.unpack_from("<IIII", data, p + 8)
            (attr_start, attr_size, attr_count,
             _id_idx, _class_idx, _style_idx) = struct.unpack_from(
                "<HHHHHH", data, p + 24)
            if strings and name < len(strings) and strings[name] == "application":
                for i in range(attr_count):
                    ao = p + 16 + attr_start + i * attr_size
                    if ao + 20 > len(data):
                        break
                    _a_ns, a_name, a_raw = struct.unpack_from("<III", data, ao)
                    if a_name >= len(strings) or strings[a_name] != "label":
                        continue
                    _vsize, _res0, vtype, vdata = struct.unpack_from(
                        "<HBBI", data, ao + 12)
                    if vtype == TYPE_STRING and a_raw < len(strings):
                        return strings[a_raw]
                    if vtype == TYPE_REFERENCE:
                        return vdata
        p += size
    return None


def arsc_strings(data, res_id):
    """All string values for a resource id (one per config / locale)."""
    if len(data) < 12 or _chunk(data, 0)[0] != RES_TABLE_TYPE:
        return []
    type_id = (res_id >> 16) & 0xFF
    entry_id = res_id & 0xFFFF
    strings, p = string_pool(data, _chunk(data, 0)[1])  # global pool after table header
    values = []
    while p + 8 <= len(data):
        typ, header_size, size = _chunk(data, p)
        if size <= 0 or p + size > len(data):
            break
        if typ == RES_TABLE_PACKAGE_TYPE:
            q = p + header_size
            while q + 8 <= p + size:
                typ2, header2, size2 = _chunk(data, q)
                if size2 <= 0 or q + size2 > p + size:
                    break
                if typ2 == RES_TABLE_TYPE_TYPE and data[q + 8] == type_id:
                    count = _u32(data, q + 12)
                    entries_start = _u32(data, q + 16)
                    if entry_id < count:
                        rel = _u32(data, q + header2 + 4 * entry_id)
                        if rel != 0xFFFFFFFF:
                            eo = q + entries_start + rel
                            entry_size = _u16(data, eo)
                            flags = _u16(data, eo + 2)
                            if not (flags & FLAG_COMPLEX):
                                vo = eo + entry_size
                                try:
                                    _vs, _r0, vtype, vdata = struct.unpack_from(
                                        "<HBBI", data, vo)
                                except struct.error:
                                    vtype, vdata = 0, 0
                                if vtype == TYPE_STRING and vdata < len(strings):
                                    values.append(strings[vdata])
                q += size2
        p += size
    return values


def pick_label(values):
    """Prefer a CJK name (the box UI is Chinese), else the first usable one."""
    clean = [v.strip() for v in values if v and v.strip()
             and not v.startswith("res/") and len(v.strip()) < 80]
    if not clean:
        return ""
    for value in clean:
        if CJK.search(value):
            return value
    return clean[0]


class AppLabelResolver:
    """Cached package -> display name, with optional manual overrides."""

    def __init__(self, adb, serial, cache_path, enabled=True):
        self.adb = adb
        self.serial = serial
        self.enabled = enabled
        self.path = Path(cache_path)
        self.lock = threading.Lock()
        self.data = {"version": 1, "labels": {}, "overrides": {}}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                self.data["labels"] = {k: v for k, v in
                                       (loaded.get("labels", {}) or {}).items()
                                       if valid_pkg(k)}
                self.data["overrides"] = {k: v for k, v in
                                          (loaded.get("overrides", {}) or {}).items()
                                          if valid_pkg(k)}
            except (ValueError, OSError):
                pass

    def _save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def _apk_path(self, pkg):
        out = subprocess.run([self.adb, "-s", self.serial, "shell", "pm path " + pkg],
                             capture_output=True, text=True, timeout=20)
        line = (out.stdout or "").strip().splitlines()
        for item in line:
            if item.startswith("package:"):
                return item.split(":", 1)[1].strip()
        return ""

    def _entry(self, apk, name):
        cmd = "unzip -p '%s' %s" % (apk, name)
        out = subprocess.run([self.adb, "-s", self.serial, "exec-out", cmd],
                              capture_output=True, timeout=90)
        return out.stdout or b""

    def _resolve_uncached(self, pkg):
        apk = self._apk_path(pkg)
        if not apk:
            return ""
        manifest = self._entry(apk, "AndroidManifest.xml")
        raw = axml_label(manifest)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
        if not isinstance(raw, int):
            return ""
        arsc = self._entry(apk, "resources.arsc")
        return pick_label(arsc_strings(arsc, raw)) or ""

    def all_labels(self):
        """Every resolved name (manual overrides win), for bulk sync."""
        with self.lock:
            merged = dict(self.data["labels"])
            merged.update(self.data["overrides"])
        return {str(k): str(v) for k, v in merged.items()
                if valid_pkg(str(k)) and str(v).strip()}

    def resolve(self, pkg):
        if not self.enabled or not valid_pkg(pkg):
            return ""
        with self.lock:
            if pkg in self.data["overrides"]:
                return self.data["overrides"][pkg]
            cached = self.data["labels"].get(pkg)
        if cached is not None:
            return cached
        try:
            label = self._resolve_uncached(pkg)
        except (OSError, ValueError, subprocess.SubprocessError, struct.error):
            label = ""
        with self.lock:
            self.data["labels"][pkg] = label
            self._save()
        return label
