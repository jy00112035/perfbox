"""Naming, date parsing and path safety helpers for test reports."""

import re
from datetime import datetime
from pathlib import Path

_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_DASHES = re.compile(r"\s+")


class ReportError(Exception):
    """A validation problem the HTTP layer turns into 4xx."""

    def __init__(self, status, code, message=""):
        super().__init__(message or code)
        self.status = status
        self.code = code
        self.message = message or code


def safe_name(value, limit=60):
    text = _BAD_NAME.sub("_", str(value or "").strip())
    text = _DASHES.sub("_", text).strip("._ ")
    return (text or "report")[:limit]


def report_filename(project, version, when, report_id):
    stamp = when.strftime("%Y%m%d-%H%M")
    return "%s_%s_%s_%s.xlsx" % (
        safe_name(project), safe_name(version), stamp, int(report_id))


def customer_filename(report_id):
    return "%d_customer.xlsx" % int(report_id)


def within(directory, path):
    """True when path is a direct or nested child of directory."""
    try:
        Path(path).resolve().relative_to(Path(directory).resolve())
        return True
    except (ValueError, OSError):
        return False


def parse_day(text, field="date"):
    try:
        return datetime.strptime(str(text or "").strip(), "%Y-%m-%d")
    except (TypeError, ValueError):
        raise ReportError(400, "%s_invalid" % field, "%s 必须是 YYYY-MM-DD" % field)


def parse_cutoff(text, end_day):
    """Return a datetime for the cutoff; default is the end day 23:59."""
    raw = str(text or "").strip()
    if not raw:
        return end_day.replace(hour=23, minute=59, second=0, microsecond=0)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    raise ReportError(400, "cutoff_invalid", "cutoff 必须是 YYYY-MM-DD HH:MM")


def epoch(dt):
    return float(dt.timestamp())


def fmt_minute(ts):
    if not ts:
        return "—"
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M")


def fmt_day(ts):
    if not ts:
        return "—"
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d")
