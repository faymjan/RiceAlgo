"""No-op tests for RuntimeStore — stdlib only, no extra deps required."""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _AsyncContext:
    def __init__(self, value=None):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeSession:
    def begin(self):
        return _AsyncContext()


def _fake_session_factory():
    return _AsyncContext(_FakeSession())


class _FakeJobRepository:
    created_jobs = []
    status_updates = []
    events = []
    output_files = []
    services = []

    def __init__(self, session):
        self.session = session

    @classmethod
    def reset(cls):
        cls.created_jobs = []
        cls.status_updates = []
        cls.events = []
        cls.output_files = []
        cls.services = []

    async def create_job(self, **kwargs):
        job_id = uuid.uuid4()
        self.created_jobs.append(kwargs | {"id": job_id})
        return SimpleNamespace(id=job_id)

    async def update_job_status(self, job_id, **kwargs):
        self.status_updates.append(kwargs | {"job_id": job_id})

    async def add_event(self, job_id, **kwargs):
        self.events.append(kwargs | {"job_id": job_id})
        return SimpleNamespace(id=1, job_id=job_id)

    async def add_output_file(self, job_id, **kwargs):
        self.output_files.append(kwargs | {"job_id": job_id})
        return SimpleNamespace(id=1, job_id=job_id)

    async def upsert_service(self, **kwargs):
        self.services.append(kwargs)
        return SimpleNamespace(id=1, **kwargs)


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
        await store.mark_running(uuid.uuid4())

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

    def test_get_runtime_store_disabled_when_db_unavailable(self):
        import algorithm_runtime.db as db_mod
        import algorithm_runtime.runtime_store as rs_mod

        with patch.object(db_mod, "_db_available", False):
            rs_mod._store_instance = None
            store = rs_mod.get_runtime_store()
            self.assertFalse(store.enabled)
            rs_mod._store_instance = None

    async def test_create_job_record_delegates_to_repository_and_redacts_business_ids(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        _FakeJobRepository.reset()
        store = RuntimeStore(enabled=True)
        with patch("algorithm_runtime.db._async_session_factory", _fake_session_factory), patch(
            "algorithm_runtime.repository.JobRepository", _FakeJobRepository
        ):
            job_id = await store.create_job(
                algorithm_id="rgb",
                caller_system="rice_agent_platform",
                caller_task_id="registry-task-001",
                request_json={
                    "user_id": "u-1",
                    "farm_id": "farm-1",
                    "algorithm_param": 42,
                    "nested": {"field_id": "field-1", "threshold": 0.7},
                },
            )

        self.assertIsNotNone(job_id)
        self.assertEqual(len(_FakeJobRepository.created_jobs), 1)
        created = _FakeJobRepository.created_jobs[0]
        self.assertEqual(created["algorithm_id"], "rgb")
        self.assertEqual(created["caller_task_id"], "registry-task-001")
        self.assertEqual(
            created["request_json"],
            {"algorithm_param": 42, "nested": {"threshold": 0.7}},
        )

    async def test_update_job_status_and_progress_delegates_to_repository(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        _FakeJobRepository.reset()
        store = RuntimeStore(enabled=True)
        job_id = uuid.uuid4()
        with patch("algorithm_runtime.db._async_session_factory", _fake_session_factory), patch(
            "algorithm_runtime.repository.JobRepository", _FakeJobRepository
        ):
            await store.update_progress(job_id, 55)
            await store.mark_success(
                job_id,
                result_metadata={"zones": 3, "org_id": "org-1"},
                output_dir="/data/output",
            )

        self.assertEqual(_FakeJobRepository.status_updates[0]["status"], "running")
        self.assertEqual(_FakeJobRepository.status_updates[0]["progress_pct"], 55)
        self.assertEqual(_FakeJobRepository.status_updates[1]["status"], "success")
        self.assertEqual(_FakeJobRepository.status_updates[1]["progress_pct"], 100)
        self.assertEqual(_FakeJobRepository.status_updates[1]["result_metadata_json"], {"zones": 3})

    async def test_add_event_delegates_to_repository_and_redacts_payload(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        _FakeJobRepository.reset()
        store = RuntimeStore(enabled=True)
        job_id = uuid.uuid4()
        with patch("algorithm_runtime.db._async_session_factory", _fake_session_factory), patch(
            "algorithm_runtime.repository.JobRepository", _FakeJobRepository
        ):
            await store.add_event(
                job_id,
                event_type="progress",
                status="running",
                message="halfway",
                payload_json={"pct": 50, "field_id": "field-1"},
            )

        self.assertEqual(len(_FakeJobRepository.events), 1)
        self.assertEqual(_FakeJobRepository.events[0]["event_type"], "progress")
        self.assertEqual(_FakeJobRepository.events[0]["payload_json"], {"pct": 50})

    async def test_add_output_file_metadata_delegates_to_repository(self):
        from algorithm_runtime.runtime_store import RuntimeStore

        _FakeJobRepository.reset()
        store = RuntimeStore(enabled=True)
        job_id = uuid.uuid4()
        with patch("algorithm_runtime.db._async_session_factory", _fake_session_factory), patch(
            "algorithm_runtime.repository.JobRepository", _FakeJobRepository
        ):
            await store.add_output_file(
                job_id,
                file_type="prescription_tiff",
                file_name="prescription.tif",
                file_path="/data/output/prescription.tif",
                download_url="/api/download/prescription.tif",
                size_bytes=4096,
                checksum="abc123",
            )

        self.assertEqual(len(_FakeJobRepository.output_files), 1)
        output = _FakeJobRepository.output_files[0]
        self.assertEqual(output["file_name"], "prescription.tif")
        self.assertEqual(output["file_path"], "/data/output/prescription.tif")
        self.assertEqual(output["size_bytes"], 4096)
        self.assertEqual(output["checksum"], "abc123")
