"""Load the benchmark's PDF semantic reader (preferring vendored pypdf if present)."""
from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType

PYPDF_VERSION = "5.9.0"
VENDOR = Path(__file__).resolve().parent / "_vendor"


def load_pypdf() -> ModuleType:
    if VENDOR.is_dir():
        path = str(VENDOR)
        if path not in sys.path:
            sys.path.insert(0, path)
    import pypdf
    return pypdf
