"""Locations of the runnable checkout or installed benchmark data."""
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
WORKSTATION = PACKAGE / "workstation"
SCENES = PACKAGE / "scenes"
ROOT = PACKAGE / "_bundle" if (PACKAGE / "_bundle").is_dir() else PACKAGE.parents[1]
