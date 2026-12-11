"""Tests for algorithm_runtime module.

Covers:
1. No-op behavior when ALGORITHM_RUNTIME_DATABASE_URL is not set
2. SQLite in-memory path for create_job, update_status, add_event, add_output_file
   (skipped automatically when aiosqlite / pytest-asyncio are not installed)
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import pytest

ROOT = Path(__file__).parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------------------
# 1. No-op tests — stdlib only, no extra deps required
# ---------------------------------------------------------------------------

class TestRuntimeStoreNoop(IsolatedAsyncioTestCase):
    """RuntimeStore must be a complete no-op when DB is not configured."""

    async def test_create_job_returns_none_when_disabled(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        store = RuntimeStore(enabled=False)
        result = await store.create_job(algorithm_id="rgb")
        self.assertIsNone(result)

    async def test_mark_running_noop_when_disabled(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        store = RuntimeStore(enabled=False)
        await store.mark_running(uuid.uuid4())  # must not raise

    async def test_update_progress_noop_when_disabled(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        store = RuntimeStore(enabled=False)
        await store.update_progress(uuid.uuid4(), 50)

    async def test_add_event_noop_when_disabled(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        store = RuntimeStore(enabled=False)
        await store.add_event(uuid.uuid4(), event_type="progress", message="test")

    async def test_add_output_file_noop_when_disabled(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        store = RuntimeStore(enabled=False)
        await store.add_output_file(
            uuid.uuid4(), file_name="result.tif", file_path="/data/result.tif"
        )

    async def test_mark_success_noop_when_disabled(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        store = RuntimeStore(enabled=False)
        await store.mark_success(uuid.uuid4(), result_metadata={"zones": 3})

    async def test_mark_error_noop_when_disabled(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        store = RuntimeStore(enabled=False)
        await store.mark_error(uuid.uuid4(), error_message="something failed")

    async def test_none_job_id_is_safe(self):
        """Passing None as job_id (returned when DB unavailable) must not raise."""
        from algorithm_runtime.runtime_store import RuntimeStore

        store = RuntimeStore(enabled=True)
        await store.mark_running(None)
        await store.update_progress(None, 75)
        await store.add_event(None, event_type="log", message="test")
        await store.add_output_file(None, file_name="f.tif", file_path="/p/f.tif")
        await store.mark_success(None)
        await store.mark_error(None)

    async def test_db_error_does_not_propagate(self):
        """RuntimeStore must swallow DB errors and not raise to callers."""
        from algorithm_runtime.runtime_store import RuntimeStore

        store = RuntimeStore(enabled=True)
        with patch("algorithm_runtime.db._async_session_factory", None):
            result = await store.create_job(algorithm_id="rgb")
            self.assertIsNone(result)

    def test_get_runtime_store_disabled_when_no_env(self, monkeypatch=None):
        import algorithm_runtime.db as db_mod
        import algorithm_runtime.runtime_store as rs_mod

        with patch.object(db_mod, "_db_available", False):
            rs_mod._store_instance = None
            store = rs_mod.get_runtime_store()
            self.assertFalse(store.enabled)
            rs_mod._store_instance = None  # clean up


# ---------------------------------------------------------------------------
# 2. SQLite integration tests — skipped if aiosqlite / pytest-asyncio absent
# ---------------------------------------------------------------------------

aiosqlite = pytest.importorskip("aiosqlite", reason="aiosqlite not installed")
pytest_asyncio = pytest.importorskip("pytest_asyncio", reason="pytest-asyncio not installed")

import pytest_asyncio as _pa  # noqa: E402  (only reached if importorskip passed)

pytestmark = pytest.mark.asyncio


@_pa.fixture
async def sqlite_session():
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from algorithm_runtime.models import Base

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session

    await engine.dispose()


async def test_create_job(sqlite_session):
    from algorithm_runtime.repository import JobRepository

    repo = JobRepository(sqlite_session)
    job = await repo.create_job(
        algorithm_id="rgb",
        caller_system="rice_agent_platform",
        caller_task_id="platform-task-001",
        request_json={"nitrogen_rate": 12.5},
    )
    await sqlite_session.commit()

    assert job.id is not None
    assert job.algorithm_id == "rgb"
    assert job.caller_task_id == "platform-task-001"
    assert job.status == "pending"
    assert job.progress_pct == 0


async def test_update_job_status(sqlite_session):
    from algorithm_runtime.repository import JobRepository

    repo = JobRepository(sqlite_session)
    job = await repo.create_job(algorithm_id="uav")
    await sqlite_session.commit()

    await repo.update_job_status(job.id, status="running", progress_pct=30)
    await sqlite_session.commit()

    refreshed = await repo.get_job(job.id)
    assert refreshed is not None
    assert refreshed.status == "running"
    assert refreshed.progress_pct == 30
    assert refreshed.started_at is not None


async def test_update_job_status_success(sqlite_session):
    from algorithm_runtime.repository import JobRepository

    repo = JobRepository(sqlite_session)
    job = await repo.create_job(algorithm_id="satellite")
    await sqlite_session.commit()

    await repo.update_job_status(
        job.id,
        status="success",
        progress_pct=100,
        result_metadata_json={"zones": 5, "area_mu": 12.3},
    )
    await sqlite_session.commit()

    refreshed = await repo.get_job(job.id)
    assert refreshed.status == "success"
    assert refreshed.progress_pct == 100
    assert refreshed.finished_at is not None
    assert refreshed.result_metadata_json == {"zones": 5, "area_mu": 12.3}


async def test_add_event(sqlite_session):
    from algorithm_runtime.repository import JobRepository

    repo = JobRepository(sqlite_session)
    job = await repo.create_job(algorithm_id="cultivation")
    await sqlite_session.commit()

    event = await repo.add_event(
        job.id,
        event_type="progress",
        status="running",
        message="Processing stage 2",
        payload_json={"stage": 2, "pct": 50},
    )
    await sqlite_session.commit()

    assert event.id is not None
    assert event.job_id == job.id
    assert event.event_type == "progress"
    assert event.message == "Processing stage 2"
    assert event.payload_json == {"stage": 2, "pct": 50}


async def test_add_output_file(sqlite_session):
    from algorithm_runtime.repository import JobRepository

    repo = JobRepository(sqlite_session)
    job = await repo.create_job(algorithm_id="rgb")
    await sqlite_session.commit()

    output = await repo.add_output_file(
        job.id,
        file_name="prescription.tif",
        file_path="/data/output/prescription.tif",
        file_type="prescription_tiff",
        size_bytes=1024 * 1024 * 5,
        checksum="abc123def456",
    )
    await sqlite_session.commit()

    assert output.id is not None
    assert output.job_id == job.id
    assert output.file_name == "prescription.tif"
    assert output.file_type == "prescription_tiff"
    assert output.size_bytes == 1024 * 1024 * 5
    assert output.checksum == "abc123def456"


async def test_upsert_service_create_and_update(sqlite_session):
    from algorithm_runtime.repository import JobRepository

    repo = JobRepository(sqlite_session)

    svc = await repo.upsert_service(
        algorithm_id="rgb",
        service_name="RGB 施肥处方",
        base_url="http://127.0.0.1:18256",
        version="1.2.0",
        health_status="online",
    )
    await sqlite_session.commit()
    assert svc.algorithm_id == "rgb"
    assert svc.health_status == "online"

    svc2 = await repo.upsert_service(
        algorithm_id="rgb",
        service_name="RGB 施肥处方",
        version="1.3.0",
        health_status="offline",
    )
    await sqlite_session.commit()
    assert svc2.version == "1.3.0"
    assert svc2.health_status == "offline"
