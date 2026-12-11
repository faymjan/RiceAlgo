"""Integration smoke tests for AlgStore against a real PostgreSQL database.

Requires environment variable:
    RICE_ALGORITHMS_DATABASE_URL=postgresql+psycopg://postgres:...@127.0.0.1:5432/rice_algorithms_runtime_test

Skipped automatically if the env var is not set or the DB is unreachable.

Tests cover:
1. Four algorithm lifecycle smoke (create → start → progress → complete)
2. Failure path (create → start → fail)
3. Safety fields persisted correctly (numeric_result_allowed, review_required, blocked_actions, limitations)
4. Artifacts: only metadata stored, not binary content
5. Result bundle manifest written
6. Events appended
7. No-op when DB URL unset
8. Large files stay out of DB (storage_uri / size_bytes, no binary column)
"""
from __future__ import annotations

import asyncio
import json
import os
import selectors
import sys
import tempfile
import uuid
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless

ROOT = Path(__file__).parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ────────────────────────────────────────────────────────────────────────────
# Helper: build test DB URL from env, substituting test dbname
# ────────────────────────────────────────────────────────────────────────────

_TEST_DB_URL = os.environ.get("RICE_ALGORITHMS_DATABASE_URL", "").strip()
if not _TEST_DB_URL:
    _base = "postgresql+psycopg://postgres:123456@127.0.0.1:5432/rice_algorithms_runtime_test"
    _TEST_DB_URL = _base

# Always use the _test database, never the prod db
if "rice_algorithms_runtime_test" not in _TEST_DB_URL:
    # substitute dbname
    _parts = _TEST_DB_URL.rsplit("/", 1)
    _TEST_DB_URL = _parts[0] + "/rice_algorithms_runtime_test"

_DB_AVAILABLE = False
try:
    import psycopg as _psycopg
    _conn = _psycopg.connect(
        "host=127.0.0.1 port=5432 dbname=rice_algorithms_runtime_test user=postgres password=123456",
        connect_timeout=3,
    )
    _cur = _conn.cursor()
    _cur.execute("SELECT 1 FROM alg.algorithm_services LIMIT 1")
    _conn.close()
    _DB_AVAILABLE = True
except Exception as _e:
    pass  # tests will be skipped

_requires_db = skipUnless(_DB_AVAILABLE, "PostgreSQL test DB not available")


# ────────────────────────────────────────────────────────────────────────────
# Base test case that configures the event loop for psycopg3 on Windows
# ────────────────────────────────────────────────────────────────────────────

class PgTestCase(IsolatedAsyncioTestCase):
    """IsolatedAsyncioTestCase with SelectorEventLoop for psycopg3 compatibility on Windows."""

    def _setupAsyncioRunner(self):
        assert self._asyncioRunner is None, "asyncio runner is already initialized"
        self._asyncioRunner = asyncio.Runner(
            debug=True,
            loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
        )

    async def asyncSetUp(self):
        # Reset AlgStore singleton and inject test DB URL
        import algorithm_runtime.runtime_store as _rs
        import algorithm_runtime.db as _db

        _rs._alg_store_instance = None
        _db._engine = None
        _db._async_session_factory = None
        _db._db_available = False

        os.environ["RICE_ALGORITHMS_DATABASE_URL"] = _TEST_DB_URL
        _db._init_engine()

        # Ensure alg.* schema + tables exist (idempotent — safe if already migrated)
        await _db.create_alg_tables()

        # Seed all five algorithm_services rows so FK constraints pass.
        # Uses ON CONFLICT DO NOTHING so repeated setUp calls are safe.
        if _db._async_session_factory is not None:
            from sqlalchemy import text
            async with _db._async_session_factory() as _sess:
                async with _sess.begin():
                    await _sess.execute(text("""
                        INSERT INTO alg.algorithm_services
                            (algorithm_key, display_name, service_name, execution_mode)
                        VALUES
                            ('rice_cultivation_plan',                     '水稻栽培方案',       'cultivation-algorithm',        'async'),
                            ('rgb_fertilizer_prescription',               'RGB影像施肥处方',    'rgb-fertilizer',               'async'),
                            ('uav_multispectral_fertilizer_prescription', '无人机多光谱施肥处方', 'uav-multispectral-fertilizer', 'async'),
                            ('satellite_fertilizer_prescription',         '卫星遥感施肥处方',   'satellite-fertilizer',         'async'),
                            ('rice_phenology_prediction',                 '水稻生育期预测',     'rice-phenology-algorithm',     'sync')
                        ON CONFLICT (algorithm_key) DO NOTHING
                    """))

    async def asyncTearDown(self):
        import algorithm_runtime.runtime_store as _rs
        import algorithm_runtime.db as _db

        _rs._alg_store_instance = None
        if _db._engine is not None:
            await _db._engine.dispose()
        _db._engine = None
        _db._async_session_factory = None
        _db._db_available = False
        os.environ.pop("RICE_ALGORITHMS_DATABASE_URL", None)


def _psync(rows, col):
    """Extract column from psycopg rows by index."""
    return [r[col] for r in rows]


def _query(sql, params=None):
    """Execute synchronous psycopg query on test DB, return fetchall()."""
    conn = _psycopg.connect(
        "host=127.0.0.1 port=5432 dbname=rice_algorithms_runtime_test user=postgres password=123456",
    )
    cur = conn.cursor()
    cur.execute(sql, params or ())
    rows = cur.fetchall()
    conn.close()
    return rows


# ────────────────────────────────────────────────────────────────────────────
# 1. Full lifecycle smoke: four async algorithm keys
# ────────────────────────────────────────────────────────────────────────────

@_requires_db
class TestAlgStoreLifecycle(PgTestCase):

    ALGORITHMS = [
        ("rice_cultivation_plan",                       "cultivation_plan"),
        ("rgb_fertilizer_prescription",                 "prescription_map"),
        ("uav_multispectral_fertilizer_prescription",   "prescription_map"),
        ("satellite_fertilizer_prescription",           "satellite_prescription"),
    ]

    async def _run_one(self, algorithm_key: str, result_type: str):
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import SAFETY_POLICIES

        store = get_alg_store()
        self.assertTrue(store.enabled, "AlgStore must be enabled for integration test")

        task_id = f"smoke-{uuid.uuid4().hex[:8]}"
        policy = SAFETY_POLICIES[algorithm_key]

        # 1. create job
        job_id = await store.create_alg_job(
            algorithm_key=algorithm_key,
            caller_system="smoke_test",
            caller_task_id=task_id,
            input_summary={"test": True, "algorithm_key": algorithm_key},
        )
        self.assertIsNotNone(job_id, f"create_alg_job returned None for {algorithm_key}")

        rows = _query("SELECT status, progress_percent FROM alg.algorithm_jobs WHERE job_id=%s", (str(job_id),))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "queued")
        self.assertEqual(rows[0][1], 0)

        # 2. start job
        await store.update_alg_job(job_id, status="running", external_task_id=task_id, event_message="Task started")

        rows = _query("SELECT status, external_task_id, started_at FROM alg.algorithm_jobs WHERE job_id=%s", (str(job_id),))
        self.assertEqual(rows[0][0], "running")
        self.assertEqual(rows[0][1], task_id)
        self.assertIsNotNone(rows[0][2], "started_at must be set")

        # 3. progress
        await store.update_alg_job(job_id, progress_percent=50)
        await store.add_alg_event(job_id, event_type="progress_updated", event_message="50%",
                                  event_payload={"progress_percent": 50})

        rows = _query("SELECT progress_percent FROM alg.algorithm_jobs WHERE job_id=%s", (str(job_id),))
        self.assertEqual(rows[0][0], 50)

        # 4. create result
        result_id = await store.create_alg_result(
            job_id=job_id,
            algorithm_key=algorithm_key,
            result_type=result_type,
            result_summary_json={"task_id": task_id, "smoke": True},
            numeric_result_allowed=policy["numeric_result_allowed"],
            review_required=policy["review_required"],
            confidence_level=policy["confidence_level"],
            blocked_actions=policy["blocked_actions"],
            limitations=policy["limitations"],
        )
        self.assertIsNotNone(result_id)

        rows = _query(
            "SELECT numeric_result_allowed, review_required, confidence_level, blocked_actions, limitations "
            "FROM alg.algorithm_results WHERE algorithm_result_id=%s",
            (str(result_id),)
        )
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0][0], "numeric_result_allowed must be False")
        self.assertTrue(rows[0][1], "review_required must be True")
        self.assertIn(rows[0][2], ("low", "medium", "high", "unknown"))
        # blocked_actions is JSON from DB
        blocked = rows[0][3] if isinstance(rows[0][3], list) else json.loads(rows[0][3])
        self.assertGreater(len(blocked), 0, "blocked_actions must not be empty")

        # 5. add artifact (metadata only — no binary)
        artifact_id = await store.add_alg_artifact(
            job_id=job_id,
            algorithm_result_id=result_id,
            artifact_type="prescription_map" if "prescription" in algorithm_key else "report_pdf",
            file_name=f"result_{task_id}.tif",
            storage_uri=f"/data/tasks/{task_id}/result.tif",
            public_download_path=f"/api/download/{task_id}",
            mime_type="image/tiff",
            size_bytes=1024 * 512,
            is_primary=True,
        )
        self.assertIsNotNone(artifact_id)

        rows = _query(
            "SELECT artifact_type, file_name, storage_uri, public_download_path, size_bytes, is_primary "
            "FROM alg.algorithm_artifacts WHERE artifact_id=%s",
            (str(artifact_id),)
        )
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertIn(row[1], [f"result_{task_id}.tif"])
        self.assertTrue(row[2].startswith("/data/"), "storage_uri should be local path")
        self.assertTrue(row[3].startswith("/api/"), "public_download_path should be API path")
        self.assertEqual(row[4], 1024 * 512)
        self.assertTrue(row[5])

        # 6. create result bundle
        bundle_id = await store.create_alg_bundle(
            job_id=job_id,
            algorithm_result_id=result_id,
            bundle_name=f"{algorithm_key}_{task_id}",
            manifest_json={
                "algorithm_key": algorithm_key,
                "result_type": result_type,
                "numeric_result_allowed": False,
                "review_required": True,
                "blocked_actions": policy["blocked_actions"],
            },
        )
        self.assertIsNotNone(bundle_id)

        rows = _query("SELECT bundle_name FROM alg.result_bundles WHERE bundle_id=%s", (str(bundle_id),))
        self.assertEqual(len(rows), 1)
        self.assertIn(algorithm_key, rows[0][0])

        # 7. finalize
        await store.finalize_alg_job(job_id, result_id=result_id)

        rows = _query(
            "SELECT status, progress_percent, completed_at FROM alg.algorithm_jobs WHERE job_id=%s",
            (str(job_id),)
        )
        self.assertEqual(rows[0][0], "succeeded")
        self.assertEqual(rows[0][1], 100)
        self.assertIsNotNone(rows[0][2], "completed_at must be set")

        # 8. events audit trail
        rows = _query(
            "SELECT event_type FROM alg.algorithm_events WHERE job_id=%s ORDER BY created_at",
            (str(job_id),)
        )
        event_types = [r[0] for r in rows]
        self.assertIn("submitted", event_types)
        self.assertIn("progress_updated", event_types)
        self.assertIn("succeeded", event_types)

        return job_id, result_id, artifact_id, bundle_id

    async def test_rice_cultivation_plan(self):
        await self._run_one("rice_cultivation_plan", "cultivation_plan")

    async def test_rgb_fertilizer_prescription(self):
        await self._run_one("rgb_fertilizer_prescription", "prescription_map")

    async def test_uav_multispectral_prescription(self):
        await self._run_one("uav_multispectral_fertilizer_prescription", "prescription_map")

    async def test_satellite_fertilizer_prescription(self):
        await self._run_one("satellite_fertilizer_prescription", "satellite_prescription")


# ────────────────────────────────────────────────────────────────────────────
# 2. Failure path
# ────────────────────────────────────────────────────────────────────────────

@_requires_db
class TestAlgStoreFailurePath(PgTestCase):

    async def test_fail_job_writes_error_fields(self):
        from algorithm_runtime.runtime_store import get_alg_store

        store = get_alg_store()
        task_id = f"fail-{uuid.uuid4().hex[:8]}"

        job_id = await store.create_alg_job(
            algorithm_key="rgb_fertilizer_prescription",
            caller_task_id=task_id,
        )
        self.assertIsNotNone(job_id)

        await store.update_alg_job(job_id, status="running", external_task_id=task_id)
        await store.update_alg_job(
            job_id,
            status="failed",
            error_code="TASK_CRASHED",
            error_message="Image decode failed: unsupported band count",
            error_detail={"band_count": 1, "required": 3},
        )
        await store.add_alg_event(
            job_id,
            event_type="job_failed",
            event_message="Image decode failed: unsupported band count",
            event_payload={"error_code": "TASK_CRASHED"},
        )

        rows = _query(
            "SELECT status, error_code, error_message, failed_at FROM alg.algorithm_jobs WHERE job_id=%s",
            (str(job_id),)
        )
        self.assertEqual(rows[0][0], "failed")
        self.assertEqual(rows[0][1], "TASK_CRASHED")
        self.assertIn("unsupported band count", rows[0][2])
        self.assertIsNotNone(rows[0][3], "failed_at must be set")

        rows = _query(
            "SELECT event_type FROM alg.algorithm_events WHERE job_id=%s AND event_type='job_failed'",
            (str(job_id),)
        )
        self.assertEqual(len(rows), 1)


# ────────────────────────────────────────────────────────────────────────────
# 3. Safety fields invariants
# ────────────────────────────────────────────────────────────────────────────

@_requires_db
class TestAlgStoreSafetyFields(PgTestCase):

    async def test_numeric_result_allowed_false_all_algorithms(self):
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import SAFETY_POLICIES

        store = get_alg_store()
        result_ids = []

        for alg_key, policy in SAFETY_POLICIES.items():
            job_id = await store.create_alg_job(algorithm_key=alg_key)
            if job_id is None:
                self.skipTest("AlgStore not enabled")

            result_id = await store.create_alg_result(
                job_id=job_id,
                algorithm_key=alg_key,
                numeric_result_allowed=policy["numeric_result_allowed"],
                review_required=policy["review_required"],
                blocked_actions=policy["blocked_actions"],
                limitations=policy["limitations"],
            )
            result_ids.append(str(result_id))

        if not result_ids:
            return

        placeholders = ",".join(["%s"] * len(result_ids))
        rows = _query(
            f"SELECT numeric_result_allowed, review_required FROM alg.algorithm_results "
            f"WHERE algorithm_result_id IN ({placeholders})",
            result_ids,
        )
        for row in rows:
            self.assertFalse(row[0], "numeric_result_allowed must always be False")
            self.assertTrue(row[1], "review_required must always be True")


# ────────────────────────────────────────────────────────────────────────────
# 4. Large files stay out of DB
# ────────────────────────────────────────────────────────────────────────────

@_requires_db
class TestLargeFilesNotInDB(PgTestCase):

    async def test_artifact_stores_only_metadata(self):
        from algorithm_runtime.runtime_store import get_alg_store

        store = get_alg_store()

        # Create a temp "large" file (fake — just metadata test)
        with tempfile.NamedTemporaryFile(suffix=".tif", delete=False) as f:
            f.write(b"\x00" * 1024)
            tmp_path = f.name

        try:
            job_id = await store.create_alg_job(
                algorithm_key="rgb_fertilizer_prescription",
                caller_task_id=f"largefiletest-{uuid.uuid4().hex[:6]}",
            )
            self.assertIsNotNone(job_id)

            artifact_id = await store.add_alg_artifact(
                job_id=job_id,
                artifact_type="prescription_tif",
                file_name="large_raster.tif",
                storage_uri=tmp_path,
                mime_type="image/tiff",
                size_bytes=os.path.getsize(tmp_path),
                is_primary=True,
            )

            # Verify: only metadata in DB, no binary column
            rows = _query(
                "SELECT file_name, storage_uri, size_bytes, mime_type FROM alg.algorithm_artifacts "
                "WHERE artifact_id=%s",
                (str(artifact_id),)
            )
            self.assertEqual(rows[0][0], "large_raster.tif")
            self.assertEqual(rows[0][1], tmp_path)    # path, not content
            self.assertEqual(rows[0][2], 1024)
            self.assertEqual(rows[0][3], "image/tiff")

            # Verify table has no bytea/binary column at all
            col_rows = _query(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='alg' AND table_name='algorithm_artifacts' "
                "AND data_type IN ('bytea','binary','blob')"
            )
            self.assertEqual(len(col_rows), 0, "algorithm_artifacts must have no binary/bytea columns")

        finally:
            os.unlink(tmp_path)


# ────────────────────────────────────────────────────────────────────────────
# 5a. Schema structure verification
# ────────────────────────────────────────────────────────────────────────────

@_requires_db
class TestAlgSchemaStructure(PgTestCase):
    """Verify alg.* schema tables, indexes, and constraints exist after migration."""

    REQUIRED_TABLES = [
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
    ]

    async def test_all_alg_tables_exist(self):
        rows = _query(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'alg' ORDER BY table_name"
        )
        found = {r[0] for r in rows}
        for tbl in self.REQUIRED_TABLES:
            self.assertIn(tbl, found, f"alg.{tbl} table missing from schema")

    async def test_safety_columns_on_algorithm_results(self):
        rows = _query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='alg' AND table_name='algorithm_results'"
        )
        cols = {r[0] for r in rows}
        for required in ("numeric_result_allowed", "review_required",
                         "blocked_actions", "limitations", "confidence_level"):
            self.assertIn(required, cols, f"algorithm_results missing column: {required}")

    async def test_indexes_on_algorithm_jobs(self):
        rows = _query(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname='alg' AND tablename='algorithm_jobs'"
        )
        idx_names = {r[0] for r in rows}
        self.assertTrue(
            any("status" in n for n in idx_names),
            "algorithm_jobs should have an index on status"
        )
        self.assertTrue(
            any("algorithm_key" in n for n in idx_names),
            "algorithm_jobs should have an index on algorithm_key"
        )

    async def test_algorithm_services_has_seed_rows(self):
        rows = _query(
            "SELECT algorithm_key FROM alg.algorithm_services ORDER BY algorithm_key"
        )
        found = {r[0] for r in rows}
        for key in ("rice_cultivation_plan", "rgb_fertilizer_prescription",
                    "uav_multispectral_fertilizer_prescription",
                    "satellite_fertilizer_prescription",
                    "rice_phenology_prediction"):
            self.assertIn(key, found, f"alg.algorithm_services missing seed row: {key}")

    async def test_no_binary_columns_in_artifact_table(self):
        rows = _query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='alg' AND table_name='algorithm_artifacts' "
            "AND data_type IN ('bytea','binary','blob')"
        )
        self.assertEqual(len(rows), 0,
                         "algorithm_artifacts must not have binary/bytea columns (files live in object storage)")


# ────────────────────────────────────────────────────────────────────────────
# 5b. No-op compatibility: unset RICE_ALGORITHMS_DATABASE_URL
# ────────────────────────────────────────────────────────────────────────────

class TestNoopCompatibility(IsolatedAsyncioTestCase):
    """Bypass functions must be silent when DB is not configured."""

    async def asyncSetUp(self):
        import algorithm_runtime.runtime_store as _rs
        import algorithm_runtime.db as _db
        self._orig = os.environ.pop("RICE_ALGORITHMS_DATABASE_URL", None)
        _rs._alg_store_instance = None
        _db._engine = None
        _db._async_session_factory = None
        _db._db_available = False

    async def asyncTearDown(self):
        import algorithm_runtime.runtime_store as _rs
        import algorithm_runtime.db as _db
        if self._orig:
            os.environ["RICE_ALGORITHMS_DATABASE_URL"] = self._orig
        _rs._alg_store_instance = None
        _db._engine = None
        _db._async_session_factory = None
        _db._db_available = False

    async def test_all_bypass_functions_noop(self):
        from algorithm_runtime.alg_bypass import (
            bypass_create_job, bypass_start_job, bypass_progress,
            bypass_complete_job, bypass_fail_job, make_summary_json,
        )
        alg_job_id = bypass_create_job(
            algorithm_key="rice_cultivation_plan",
            caller_task_id="noop-task-1",
            input_summary={"test": True},
        )
        self.assertIsNone(alg_job_id, "bypass_create_job must return None when DB unset")
        bypass_start_job(alg_job_id)
        bypass_progress(alg_job_id, progress_percent=50)
        bypass_complete_job(
            alg_job_id,
            algorithm_key="rice_cultivation_plan",
            task_id="noop-task-1",
            artifacts=[{"type": "report_pdf", "file_name": "plan.pdf",
                        "storage_uri": "/data/plan.pdf", "mime_type": "application/pdf",
                        "is_primary": True}],
        )
        bypass_fail_job(alg_job_id, error_message="test", error_code="TEST")
        s = make_summary_json(
            algorithm_key="rice_cultivation_plan",
            alg_job_id=None,
            external_task_id="noop-task-1",
        )
        self.assertIsInstance(s, dict)
        self.assertFalse(s["numeric_result_allowed"])

    async def test_alg_store_disabled(self):
        from algorithm_runtime.runtime_store import get_alg_store
        store = get_alg_store()
        self.assertFalse(store.enabled)
        r = await store.create_alg_job(algorithm_key="rgb_fertilizer_prescription")
        self.assertIsNone(r)


# ────────────────────────────────────────────────────────────────────────────
# 6. summary.json shape validation
# ────────────────────────────────────────────────────────────────────────────

class TestSummaryJsonShape(IsolatedAsyncioTestCase):
    """make_summary_json output must contain all required safety fields."""

    REQUIRED_FIELDS = [
        "algorithm_key", "algorithm_version", "job_id", "external_task_id",
        "result_type", "output_mode", "numeric_result_allowed", "review_required",
        "confidence_level", "blocked_actions", "limitations", "artifacts",
    ]

    async def test_all_required_fields_present(self):
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES
        for alg_key in SAFETY_POLICIES:
            s = make_summary_json(
                algorithm_key=alg_key,
                alg_job_id=uuid.uuid4(),
                external_task_id="task-x",
            )
            for field in self.REQUIRED_FIELDS:
                self.assertIn(field, s, f"{alg_key}: missing field '{field}'")

    async def test_summary_is_json_serializable(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        s = make_summary_json(
            algorithm_key="satellite_fertilizer_prescription",
            alg_job_id=uuid.uuid4(),
            external_task_id="task-y",
            artifacts=[
                {"type": "prescription_tif", "file_name": "rx.tif",
                 "public_download_path": "/api/dl/rx", "mime_type": "image/tiff",
                 "is_primary": True}
            ],
        )
        # Must be JSON-serializable
        dumped = json.dumps(s, ensure_ascii=False)
        reloaded = json.loads(dumped)
        self.assertEqual(reloaded["algorithm_key"], "satellite_fertilizer_prescription")
        self.assertFalse(reloaded["numeric_result_allowed"])

    async def test_summary_written_to_tempfile(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        s = make_summary_json(
            algorithm_key="rice_cultivation_plan",
            alg_job_id=uuid.uuid4(),
            external_task_id="task-z",
            summary={"report_id": "20240101_abc123"},
        )
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False, encoding="utf-8"
        ) as f:
            json.dump(s, f, ensure_ascii=False)
            tmp = f.name
        try:
            with open(tmp, encoding="utf-8") as f:
                loaded = json.load(f)
            self.assertEqual(loaded["algorithm_key"], "rice_cultivation_plan")
            self.assertFalse(loaded["numeric_result_allowed"])
            self.assertIn("report_id", loaded.get("summary", {}))
        finally:
            os.unlink(tmp)
