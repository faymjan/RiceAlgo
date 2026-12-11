"""Minimal repro for the hang seen in tests/test_progress_logs.py.

This script runs the same operations as the hanging test:
- monkeypatch web_app.progress_manager
- call /api/progress/{task_id} via TestClient

If this script exits normally, the hang is pytest-related.
If it hangs, the issue is in app/client code.
"""

from __future__ import annotations

import os
import sys
from typing import Any

ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from fastapi.testclient import TestClient

import web_app
from progress_manager import ProgressManager


def main() -> None:
    pm = ProgressManager()
    task_id = pm.create_task()
    pm.get(task_id)["start_time"] = "bad-start-time"

    original: Any = web_app.progress_manager
    web_app.progress_manager = pm
    try:
        with TestClient(web_app.app) as client:
            resp = client.get(f"/api/progress/{task_id}")
            print("status", resp.status_code)
            print("json", resp.json())
    finally:
        web_app.progress_manager = original


if __name__ == "__main__":
    main()
