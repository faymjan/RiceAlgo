from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from algorithm_hub import main  # noqa: E402


def _service_result(
    *,
    service_id: str = "rgb",
    status: str = "online",
    manifest: dict | None = None,
    version: dict | None = None,
) -> dict:
    return {
        "id": service_id,
        "name": "RGB 施肥处方",
        "status": status,
        "latency_ms": 12.3 if status == "online" else None,
        "internal_base_url": "http://127.0.0.1:18256",
        "public_url": "https://rgb.rice.vin",
        "version": version or {"version": "1.2.3"},
        "manifest": manifest
        or {
            "name": "RGB 施肥处方",
            "service_type": "fertilizer_prescription",
            "capabilities": ["rgb", "prescription"],
        },
        "manifest_status": "ok",
        "manifest_error": None,
        "service_type": "fertilizer_prescription",
        "capabilities": ["rgb", "prescription"],
        "input_mode": "image_upload",
        "start_endpoint": "POST /api/start-prescription",
        "progress_endpoint": "GET /api/progress/{task_id}",
        "result_endpoints": [],
        "download_endpoints": [],
        "output_files": [],
        "safety_notes": [],
        "description": "test",
        "key_apis": [],
        "icon": "fa-camera",
        "color": "sky",
    }


async def _fake_check_one(client, svc):
    return _service_result(service_id=svc["id"])


class _DisabledStore:
    enabled = False


class _FailingStore:
    enabled = True

    async def upsert_service(self, **kwargs):
        raise RuntimeError("database unavailable")


def _runtime_store_should_not_be_called():
    raise AssertionError("runtime store should not be loaded when DB URL is unset")


def test_services_normal_when_runtime_db_not_configured(monkeypatch):
    monkeypatch.delenv("ALGORITHM_RUNTIME_DATABASE_URL", raising=False)
    monkeypatch.setattr(main, "SERVICES", [{"id": "rgb"}])
    monkeypatch.setattr(main, "_check_one", _fake_check_one)
    monkeypatch.setattr(main, "_get_runtime_store", _runtime_store_should_not_be_called)

    response = TestClient(main.app).get("/api/services")

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 200
    assert body["data"]["summary"] == {"total": 1, "online": 1, "offline": 0}
    assert body["data"]["services"][0]["id"] == "rgb"


def test_services_normal_when_runtime_db_write_fails(monkeypatch, caplog):
    monkeypatch.setenv(
        "ALGORITHM_RUNTIME_DATABASE_URL",
        "postgresql+asyncpg://runtime:runtime@127.0.0.1:5432/rice_algorithm_runtime",
    )
    monkeypatch.setattr(main, "SERVICES", [{"id": "rgb"}])
    monkeypatch.setattr(main, "_check_one", _fake_check_one)
    monkeypatch.setattr(main, "_get_runtime_store", lambda: _FailingStore())

    with caplog.at_level("WARNING"):
        response = TestClient(main.app).get("/api/services")

    assert response.status_code == 200
    assert response.json()["data"]["services"][0]["id"] == "rgb"
    assert "Algorithm runtime DB service write failed for rgb" in caplog.text


class _AsyncSyncSession:
    def __init__(self, session):
        self._session = session

    def add(self, obj):
        self._session.add(obj)

    async def flush(self):
        self._session.flush()

    async def execute(self, statement):
        return self._session.execute(statement)


class _SQLiteRuntimeStore:
    enabled = True

    def __init__(self, session):
        self._session = session

    async def upsert_service(self, **kwargs):
        from algorithm_runtime.repository import JobRepository

        repo = JobRepository(_AsyncSyncSession(self._session))
        service = await repo.upsert_service(**kwargs)
        self._session.commit()
        return service


def test_services_persist_algorithm_services_to_sqlite(monkeypatch, tmp_path):
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from algorithm_runtime.models import AlgorithmService, Base

    db_path = tmp_path / "runtime.sqlite"
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    session = Session()
    try:
        monkeypatch.setenv("ALGORITHM_RUNTIME_DATABASE_URL", f"sqlite:///{db_path}")
        monkeypatch.setattr(main, "_get_runtime_store", lambda: _SQLiteRuntimeStore(session))

        asyncio.run(
            main._persist_algorithm_services(
                [
                    _service_result(
                        manifest={
                            "name": "RGB 施肥处方",
                            "service_type": "fertilizer_prescription",
                            "farm_id": "must-not-persist",
                            "capabilities": ["rgb"],
                        }
                    )
                ]
            )
        )

        saved = session.execute(
            select(AlgorithmService).where(AlgorithmService.algorithm_id == "rgb")
        ).scalar_one()
        assert saved.service_name == "RGB 施肥处方"
        assert saved.service_type == "fertilizer_prescription"
        assert saved.base_url == "http://127.0.0.1:18256"
        assert saved.version == "1.2.3"
        assert saved.health_status == "online"
        assert saved.last_checked_at is not None
        assert saved.manifest_json == {
            "name": "RGB 施肥处方",
            "service_type": "fertilizer_prescription",
            "capabilities": ["rgb"],
        }
    finally:
        session.close()
        engine.dispose()
