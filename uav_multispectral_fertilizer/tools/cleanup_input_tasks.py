"""Cleanup uploaded input task folders under INPUT_BASE.

This script deletes task_* directories older than INPUT_RETENTION_DAYS (default 7).

It is safe-by-default:
- Only deletes directories named task_*.
- Only operates inside INPUT_BASE.
- Uses directory mtime as age marker.

Usage (PowerShell):
    python tools/cleanup_input_tasks.py --dry-run
    python tools/cleanup_input_tasks.py

Environment variables:
- INPUT_BASE: override input base directory (default: resources/input)
- INPUT_RETENTION_DAYS: default 7

"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

# Ensure repository root is importable when executed as `python tools/...py`
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config import INPUT_BASE


def main() -> int:
    parser = argparse.ArgumentParser(description="Cleanup input task_* folders older than retention days")
    parser.add_argument("--dry-run", action="store_true", help="List what would be deleted without deleting")
    parser.add_argument("--days", type=int, default=None, help="Override retention days (default from env or 7)")
    args = parser.parse_args()

    base = Path(os.environ.get("INPUT_BASE", str(INPUT_BASE))).expanduser().resolve()
    days = args.days
    if days is None:
        try:
            days = int(os.environ.get("INPUT_RETENTION_DAYS", "7") or "7")
        except Exception:
            days = 7
    days = max(0, int(days))
    ttl = float(days) * 86400.0
    now = time.time()

    if not base.exists() or not base.is_dir():
        print(f"[cleanup] INPUT_BASE not found: {base}")
        return 0

    deleted = 0
    scanned = 0

    for child in base.iterdir():
        if not child.is_dir():
            continue
        if not child.name.startswith("task_"):
            continue
        scanned += 1
        try:
            age = now - child.stat().st_mtime
        except Exception:
            continue
        if ttl > 0 and age < ttl:
            continue

        if args.dry_run:
            print(f"[dry-run] delete: {child}")
            continue

        # delete
        try:
            import shutil

            shutil.rmtree(child, ignore_errors=True)
            deleted += 1
            print(f"[cleanup] deleted: {child}")
        except Exception as e:
            print(f"[cleanup] failed: {child} err={e}")

    print(f"[cleanup] scanned={scanned} deleted={deleted} base={base} retention_days={days}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

