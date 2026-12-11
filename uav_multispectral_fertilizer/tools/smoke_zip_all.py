"""Smoke test for "download all" ZIP generation.

This script:
1) Runs a full generate_prescription on the built-in sample data.
2) Calls the same ZIP-pack logic used by the API endpoint.
3) Prints basic stats (zip path, file count).

PowerShell:
    python tools/smoke_zip_all.py

Note: this is meant for developers; it writes outputs under resources/tmp.
"""

from __future__ import annotations

import asyncio
import os
import sys
import zipfile

# Ensure repo root is importable when running from tools/
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from prescription_service import generate_prescription
from web_app import api_download_all_zip


def main() -> int:
    # Use the same output root as the web API uses, otherwise /api/download-zip won't find the task.
    try:
        from web_app import OUTPUT_BASE_STR
        output_root = OUTPUT_BASE_STR
    except Exception:
        output_root = os.path.join('resources', 'output')

    r = generate_prescription(
        multi_band_path='data/input/real_multi_band.tif',
        output_root=output_root,
    )
    out = r.get('output_dir')
    if not out:
        raise RuntimeError('generate_prescription did not return output_dir')

    task_basename = os.path.basename(out)

    # Call the same function as the API route
    _ = asyncio.run(api_download_all_zip(task_basename))

    zip_path = os.path.join(out, 'zip', 'all_results.zip')
    print('output_dir:', out)
    print('zip_path:', zip_path)
    print('zip_exists:', os.path.exists(zip_path))

    if not os.path.exists(zip_path):
        return 2

    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
    print('zip_count:', len(names))
    print('sample:', names[:10])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
