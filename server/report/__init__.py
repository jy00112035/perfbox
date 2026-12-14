"""Test-report generation package.

openpyxl and et_xmlfile are vendored under server/vendor so the service keeps
using only the standard library plus source-checked dependencies (no image or
requirements change).  Importing this package makes them importable.
"""

import sys
from pathlib import Path

_VENDOR = Path(__file__).resolve().parents[1] / "vendor"
if str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))
