"""Shared agent-code fingerprint so executor PCs can self-update.

The server serves the hash of ITS OWN agent/ + common/ .py files; an executor
compares that against its local files. Equal hash means no update needed, so
there is no version number to maintain by hand -- content is the version.
"""

import hashlib
from pathlib import Path


def code_hash(agent_dir, common_dir):
    """md5 over (relative path, bytes) of every .py under agent/ and common/."""
    h = hashlib.md5()
    for folder, prefix in ((agent_dir, "agent"), (common_dir, "common")):
        base = Path(folder)
        for p in sorted(base.glob("*.py")):
            try:
                data = p.read_bytes()
            except OSError:
                data = b""
            h.update(prefix.encode("ascii"))
            h.update(b"/")
            h.update(p.name.encode("utf-8"))
            h.update(b"\0")
            h.update(data)
            h.update(b"\0")
    return h.hexdigest()[:12]
