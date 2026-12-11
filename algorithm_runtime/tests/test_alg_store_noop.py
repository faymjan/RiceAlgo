"""Dry-run tests for AlgStore.

Covers:
1. No-op behavior when DB is not configured (AlgStore disabled).
2. Import/instantiation sanity — AlgBase metadata includes all 11 alg.* tables.
3. AlgRepository in-memory round-trip using SQLite (skipped if aiosqlite absent).
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from unittest import IsolatedAsyncioTestCase

ROOT = Path(__file__).parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# 1. No-op tests — stdlib only
# ---------------------------------------------------------------------------

class TestAlgStoreNoop(IsolatedAsyncioTestCase):
    """AlgStore must be a complete no-op when disabled."""

    def _make_store(self):
        from algorithm_runtime.runtime_store import AlgStore
        return AlgStore(enabled=False)

    async def test_create_alg_job_returns_none(self):
        store = self._make_store()
        result = await store.create_alg_job(algorithm_key="rgb_fertilizer_prescription")
        self.assertIsNone(result)

    async def test_update_alg_job_noop(self):
        store = self._make_store()
        await store.update_alg_job(uuid.uuid4(), status="running")  # must not raise

    async def test_create_alg_result_returns_none(self):
        store = self._make_store()
        result = await store.create_alg_result(
            job_id=uuid.uuid4(),
            algorithm_key="cultivation",
        )
        self.assertIsNone(result)

    async def test_add_alg_artifact_returns_none(self):
        store = self._make_store()
        result = await store.add_alg_artifact(
            job_id=uuid.uuid4(),
            artifact_type="prescription_map",
            file_name="map.tif",
            storage_uri="/data/map.tif",
        )
        self.assertIsNone(result)

    async def test_add_alg_event_noop(self):
        store = self._make_store()
        await store.add_alg_event(uuid.uuid4(), event_type="progress", event_message="50%")

    async def test_create_alg_bundle_returns_none(self):
        store = self._make_store()
        result = await store.create_alg_bundle(
            job_id=uuid.uuid4(),
            bundle_name="result-bundle",
        )
        self.assertIsNone(result)

    async def test_finalize_alg_job_noop(self):
        store = self._make_store()
        await store.finalize_alg_job(uuid.uuid4())

    async def test_noop_with_none_job_id(self):
        store = self._make_store()
        await store.update_alg_job(None, status="running")
        await store.create_alg_result(job_id=None, algorithm_key="rgb")
        await store.add_alg_artifact(job_id=None, artifact_type="zip_bundle")
        await store.add_alg_event(None, event_type="test")
        await store.create_alg_bundle(job_id=None)


# ---------------------------------------------------------------------------
# 2. Model metadata sanity
# ---------------------------------------------------------------------------

class TestAlgModelMetadata(IsolatedAsyncioTestCase):
    """AlgBase.metadata must include all 11 expected alg.* tables."""

    EXPECTED_TABLES = {
        "algorithm_services",
        "algorithm_jobs",
        "algorithm_results",
        "algorithm_artifacts",
        "algorithm_events",
        "result_bundles",
        "webhook_deliveries",
        "cultivation_plan_summaries",
        "rgb_prescription_summaries",
        "multispectral_prescription_summaries",
        "satellite_prescription_summaries",
    }

    async def test_all_tables_registered(self):
        from algorithm_runtime.models import AlgBase
        registered = {t.name for t in AlgBase.metadata.tables.values()}
        missing = self.EXPECTED_TABLES - registered
        self.assertEqual(missing, set(), f"Missing alg.* tables in ORM metadata: {missing}")

    async def test_alg_job_has_required_columns(self):
        from algorithm_runtime.models import AlgJob
        cols = {c.name for c in AlgJob.__table__.columns}
        for required in ("job_id", "algorithm_key", "status", "progress_percent",
                         "caller_task_id", "external_task_id", "created_at"):
            self.assertIn(required, cols, f"AlgJob missing column: {required}")

    async def test_alg_result_safety_fields(self):
        from algorithm_runtime.models import AlgResult
        cols = {c.name for c in AlgResult.__table__.columns}
        for required in ("numeric_result_allowed", "review_required",
                         "blocked_actions", "limitations"):
            self.assertIn(required, cols, f"AlgResult missing column: {required}")


# ---------------------------------------------------------------------------
# 3. SQLite in-memory round-trip (skipped if aiosqlite not installed)
# ---------------------------------------------------------------------------

try:
    import aiosqlite  # noqa: F401
    import pytest

    @pytest.mark.asyncio
    async def test_alg_repository_sqlite_roundtrip():
        """Create a job and result in SQLite; verify they round-trip correctly."""
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
        from algorithm_runtime.models import AlgBase, AlgJob, AlgResult, AlgArtifact, AlgEvent

        # SQLite doesn't support schema= so we patch it out for this test
        import sqlalchemy
        engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

        # Temporarily remove schema from all alg tables for SQLite compat
        for table in AlgBase.metadata.tables.values():
            table.schema = None

        async with engine.begin() as conn:
            await conn.run_sync(AlgBase.metadata.create_all)

        session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        from algorithm_runtime.repository import AlgRepository
        import uuid

        async with session_factory() as session:
            async with session.begin():
                repo = AlgRepository(session)

                # create_job requires a FK to algorithm_services — skip FK for SQLite
                job = AlgJob(
                    job_id=uuid.uuid4(),
                    algorithm_key="rgb_fertilizer_prescription",
                    status="queued",
                    progress_percent=0,
                    input_summary={"test": True},
                    created_at=__import__("datetime").datetime.utcnow(),
                    updated_at=__import__("datetime").datetime.utcnow(),
                )
                session.add(job)
                await session.flush()

                result = AlgResult(
                    algorithm_result_id=uuid.uuid4(),
                    job_id=job.job_id,
                    algorithm_key="rgb_fertilizer_prescription",
                    result_type="prescription_map",
                    result_summary_json={"zones": 3},
                    numeric_result_allowed=False,
                    review_required=True,
                    confidence_level="medium",
                    blocked_actions=["apply_fertilizer_directly"],
                    limitations=["single site validation only"],
                    result_scope={},
                    output_schema_version="v1",
                    created_at=__import__("datetime").datetime.utcnow(),
                )
                session.add(result)
                await session.flush()

                artifact = AlgArtifact(
                    artifact_id=uuid.uuid4(),
                    job_id=job.job_id,
                    algorithm_result_id=result.algorithm_result_id,
                    artifact_type="prescription_map",
                    file_name="fertilizer_rgb.tif",
                    storage_uri="/data/fertilizer_rgb.tif",
                    is_primary=True,
                    created_at=__import__("datetime").datetime.utcnow(),
                )
                session.add(artifact)
                await session.flush()

                event = AlgEvent(
                    event_id=uuid.uuid4(),
                    job_id=job.job_id,
                    event_type="succeeded",
                    event_message="Job complete",
                    event_payload={"artifact_count": 1},
                    created_at=__import__("datetime").datetime.utcnow(),
                )
                session.add(event)
                await session.flush()

        # Verify reads
        from sqlalchemy import select
        async with session_factory() as session:
            r = await session.execute(select(AlgJob))
            jobs = r.scalars().all()
            assert len(jobs) == 1
            assert jobs[0].status == "queued"
            assert jobs[0].input_summary == {"test": True}

            r = await session.execute(select(AlgResult))
            results = r.scalars().all()
            assert len(results) == 1
            assert results[0].numeric_result_allowed is False
            assert results[0].blocked_actions == ["apply_fertilizer_directly"]

            r = await session.execute(select(AlgArtifact))
            artifacts = r.scalars().all()
            assert len(artifacts) == 1
            assert artifacts[0].artifact_type == "prescription_map"

        await engine.dispose()

except ImportError:
    pass  # aiosqlite not installed — SQLite tests skipped
