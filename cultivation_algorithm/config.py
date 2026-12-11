from __future__ import annotations

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
RESOURCES_DIR = BASE_DIR / "resources"
INPUT_DIR = RESOURCES_DIR / "input"
OUTPUT_DIR = RESOURCES_DIR / "output"
FONTS_DIR = RESOURCES_DIR / "fonts"
DATA_DIR = RESOURCES_DIR / "data"

RESOURCE_DIRS = (INPUT_DIR, OUTPUT_DIR, FONTS_DIR, DATA_DIR)
