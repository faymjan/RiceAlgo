from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

import main


client = TestClient(main.app)


def test_progress_elapsed_seconds_increases_while_running():
    task_id = "progress_running_case"
    start_time = "2026-03-13T10:00:00"

    original_task_get = main._task_get
    original_datetime = main.datetime

    class _FrozenNow:
        @staticmethod
        def now():
            return original_datetime.fromisoformat("2026-03-13T10:00:05")

        @staticmethod
        def fromisoformat(value: str):
            return original_datetime.fromisoformat(value)

        @staticmethod
        def fromtimestamp(value: float):
            return original_datetime.fromtimestamp(value)

    try:
        main._task_get = lambda _: {
            "status": "RUNNING",
            "progress": 42,
            "message": "处理中",
            "result": None,
            "error": None,
            "start_time": start_time,
            "end_time": None,
        }
        main.datetime = _FrozenNow

        resp = client.get(f"/api/progress/{task_id}")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["status"] == "RUNNING"
        assert data["message"] == "处理中"
        assert data["report_id"] is None
        assert data["pdf_download_url"] is None
        assert data["json_result_url"] is None
        assert data["start_time"] == start_time
        assert data["end_time"] is None
        assert data["elapsed_seconds"] == 5.0
    finally:
        main._task_get = original_task_get
        main.datetime = original_datetime



def test_progress_elapsed_seconds_freezes_after_success():
    task_id = "progress_success_case"
    original_task_get = main._task_get
    original_datetime = main.datetime

    class _LateNow:
        @staticmethod
        def now():
            return original_datetime.fromisoformat("2026-03-13T10:01:40")

        @staticmethod
        def fromisoformat(value: str):
            return original_datetime.fromisoformat(value)

        @staticmethod
        def fromtimestamp(value: float):
            return original_datetime.fromtimestamp(value)

    try:
        main._task_get = lambda _: {
            "status": "SUCCESS",
            "progress": 100,
            "message": "生成完成",
            "result": {"report_id": "r1"},
            "error": None,
            "start_time": "2026-03-13T10:00:00",
            "end_time": "2026-03-13T10:00:14",
        }
        main.datetime = _LateNow

        resp = client.get(f"/api/progress/{task_id}")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["status"] == "SUCCESS"
        assert data["message"] == "生成完成"
        assert data["report_id"] == "r1"
        assert data["pdf_download_url"] is None
        assert data["json_result_url"] is None
        assert data["end_time"] == "2026-03-13T10:00:14"
        assert data["elapsed_seconds"] == 14.0
    finally:
        main._task_get = original_task_get
        main.datetime = original_datetime



def test_progress_terminal_task_can_fallback_to_artifact_mtime(tmp_path: Path):
    task_id = "progress_artifact_fallback_case"
    meta_path = tmp_path / "report.json"
    meta_path.write_text("{}", encoding="utf-8")

    target_ts = time.mktime((2026, 3, 13, 10, 0, 12, 0, 0, -1))
    meta_path.touch()
    os_time = (target_ts, target_ts)
    import os
    os.utime(meta_path, os_time)

    original_task_get = main._task_get
    try:
        main._task_get = lambda _: {
            "status": "SUCCESS",
            "progress": 100,
            "message": "生成完成",
            "result": {"report_id": "r2", "meta_path": str(meta_path)},
            "error": None,
            "start_time": "2026-03-13T10:00:00",
            "end_time": None,
        }

        resp = client.get(f"/api/progress/{task_id}")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["end_time"] == "2026-03-13T10:00:12"
        assert data["elapsed_seconds"] == 12.0
    finally:
        main._task_get = original_task_get


def test_progress_success_result_exposes_only_stable_public_fields():
    task_id = "progress_result_public_fields"
    original_task_get = main._task_get

    try:
        main._task_get = lambda _: {
            "status": "SUCCESS",
            "progress": 100,
            "message": "生成完成",
            "result": {
                "report_id": "r_public",
                "pdf_download_url": "/api/download/pdf/r_public",
                "json_result_url": "/api/download/json/r_public",
                "pdf_download_url_compat": "/api/api/download/pdf/r_public",
                "json_result_url_compat": "/api/api/download/json/r_public",
                "pdf_path": "E:/tmp/private.pdf",
                "meta_path": "E:/tmp/private.json",
            },
            "error": None,
            "start_time": "2026-03-13T10:00:00",
            "end_time": "2026-03-13T10:00:10",
        }

        resp = client.get(f"/api/progress/{task_id}")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["report_id"] == "r_public"
        assert data["pdf_download_url"] == "/api/download/pdf/r_public"
        assert data["json_result_url"] == "/api/download/json/r_public"
        assert "result" not in data
        body_text = resp.text
        assert "pdf_download_url_compat" not in body_text
        assert "json_result_url_compat" not in body_text
        assert "pdf_path" not in body_text
        assert "meta_path" not in body_text
    finally:
        main._task_get = original_task_get

