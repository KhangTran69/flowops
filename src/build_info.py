"""Read only the revision packaged into the application image."""

import re
from pathlib import Path

REVISION_FILE = Path("/opt/flowops-build-revision")


def read_revision(path=None):
    try:
        raw = (REVISION_FILE if path is None else path).read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return None
    if not re.fullmatch(r"[0-9a-f]{40}\n?", raw):
        return None
    return raw.removesuffix("\n")
