"""Smoke test: start-prescription then poll progress.

This doesn't render the UI, but it verifies the backend progress endpoint updates and
returns JSON that the UI progress bar can consume.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import requests

BASE = os.environ.get("SMART_BASE") or (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18255")

# pick a small input tif already in repo (tests use these paths too)
CANDIDATES = [
    Path("data/input/real_multi_band.tif"),
]


def main() -> int:
    print('BASE', BASE)
    tif = next((p for p in CANDIDATES if p.exists()), None)
    if not tif:
        raise SystemExit(f"No candidate tif found: {CANDIDATES}")

    with tif.open("rb") as f:
        files = {"image": (tif.name, f, "image/tiff")}
        data = {
            "fertilizer_type": "urea",
            "nitrogen_percent": "46",
            "Ns": "100",
            "DAT": "30",
            # continuous by default
            "skip_classification": "1",
        }
        r = requests.post(f"{BASE}/api/start-prescription", files=files, data=data, timeout=60)
    r.raise_for_status()
    payload = r.json()
    task_id = payload.get("task_id")
    if not task_id:
        raise SystemExit(f"No task_id in response: {payload}")

    print("task_id", task_id)

    last_pct = -1
    for i in range(0, 60):
        time.sleep(1.0)
        pr = requests.get(f"{BASE}/api/progress/{task_id}", timeout=15)
        pr.raise_for_status()
        d = pr.json()
        pct = d.get("pct", d.get("progress", 0))
        msg = d.get("msg") or d.get("message") or ""
        status = d.get("status") or ""
        print(f"{i:02d}s status={status} pct={pct} msg={msg}")
        if isinstance(pct, (int, float)) and pct > last_pct:
            last_pct = pct
        if status in {"finished", "success"} or pct == 100:
            print("DONE")
            return 0
        if status == "error":
            print("ERROR", d)
            return 2

    print("Timeout waiting for completion")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
