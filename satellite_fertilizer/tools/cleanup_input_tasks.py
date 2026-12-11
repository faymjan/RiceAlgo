"""Cleanup stale uploaded input folders to prevent disk growth.

This script is intended for cron/systemd timer usage.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from config import get_input_base, get_tmp_root


def _iter_dirs(root: Path):
    if not root.exists() or not root.is_dir():
        return
    for p in root.iterdir():
        if p.is_dir():
            yield p


def _cleanup_dirs(root: Path, *, older_than_sec: int, name_prefix: str | None = None) -> int:
    now = time.time()
    deleted = 0
    for d in _iter_dirs(root):
        if name_prefix and not d.name.startswith(name_prefix):
            continue
        try:
            age = now - d.stat().st_mtime
            if age >= older_than_sec:
                shutil.rmtree(str(d), ignore_errors=True)
                deleted += 1
        except Exception:
            continue
    return deleted


def main() -> int:
    input_base = Path(os.environ.get("INPUT_BASE", str(get_input_base()))).expanduser().resolve()
    tmp_root = Path(os.environ.get("TMP_ROOT", str(get_tmp_root()))).expanduser().resolve()
    retention_days = float(os.environ.get("INPUT_RETENTION_DAYS", "1"))
    tmp_retention_days = float(os.environ.get("TMP_RETENTION_DAYS", str(retention_days)))
    aoi_retention_sec = int(float(os.environ.get("AOI_STAGE_RETENTION_SECONDS", "86400")))

    retention_sec = max(3600, int(retention_days * 86400))
    tmp_retention_sec = max(3600, int(tmp_retention_days * 86400))
    aoi_retention_sec = max(3600, aoi_retention_sec)

    # Input task uploads (legacy sr_task_ + current task_)
    deleted_task_dirs = _cleanup_dirs(input_base, older_than_sec=retention_sec, name_prefix="task_")
    deleted_legacy_task_dirs = _cleanup_dirs(input_base, older_than_sec=retention_sec, name_prefix="sr_task_")

    # AOI staged uploads (input/aoi_stage/<file_id>)
    aoi_stage_root = input_base / "aoi_stage"
    deleted_aoi_dirs = _cleanup_dirs(aoi_stage_root, older_than_sec=aoi_retention_sec)

    # Temp-heavy processing folders (e.g. tmp/task_xxx)
    deleted_tmp_task_dirs = _cleanup_dirs(tmp_root, older_than_sec=tmp_retention_sec, name_prefix="task_")

    print(
        f"cleanup done: input_base={input_base} tmp_root={tmp_root} "
        f"deleted_task_dirs={deleted_task_dirs} deleted_legacy_task_dirs={deleted_legacy_task_dirs} "
        f"deleted_tmp_task_dirs={deleted_tmp_task_dirs} deleted_aoi_dirs={deleted_aoi_dirs}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

