"""Service-level bypass integration tests against real PostgreSQL.

Tests the exact bypass call patterns used by each of the five
algorithm services, without importing the heavy service dependencies.
Each test mirrors the actual service's task function as closely as possible.

Requires:
    RICE_ALGORITHMS_DATABASE_URL=postgresql+psycopg://postgres:123456@127.0.0.1:5432/rice_algorithms_runtime_test

Skipped automatically if the DB is not reachable.

Coverage:
  TestCultivationServiceBypass    — water-rice cultivation plan task pattern
  TestRgbServiceBypass            — RGB fertilizer prescription task pattern
  TestUavServiceBypass            — UAV multispectral prescription task pattern
  TestSatelliteServiceBypass      — satellite fertilizer prescription task pattern
  TestPhenologyServiceBypass      — phenology prediction single-shot pattern
  TestServiceFailurePaths         — failure path per service
  TestSummaryJsonPerService       — summary.json shape per service
  TestNoopAllServices             — no-op when DB URL unset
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
from unittest import IsolatedAsyncioTestCase, skipUnless

ROOT = Path(__file__).parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# DB availability check (mirrors test_alg_store_postgres.py pattern)
# ---------------------------------------------------------------------------

_TEST_DB_URL = os.environ.get("RICE_ALGORITHMS_DATABASE_URL", "").strip()
if not _TEST_DB_URL:
    _TEST_DB_URL = "postgresql+psycopg://postgres:123456@127.0.0.1:5432/rice_algorithms_runtime_test"

if "rice_algorithms_runtime_test" not in _TEST_DB_URL:
    _parts = _TEST_DB_URL.rsplit("/", 1)
    _TEST_DB_URL = _parts[0] + "/rice_algorithms_runtime_test"

_DB_AVAILABLE = False
try:
    import psycopg as _psycopg  # type: ignore[import]
    _c = _psycopg.connect(
        "host=127.0.0.1 port=5432 dbname=rice_algorithms_runtime_test user=postgres password=123456",
        connect_timeout=3,
    )
    _cur = _c.cursor()
    _cur.execute("SELECT 1 FROM alg.algorithm_services LIMIT 1")
    _c.close()
    _DB_AVAILABLE = True
except Exception:
    pass

_requires_db = skipUnless(_DB_AVAILABLE, "PostgreSQL test DB not available")


def _query(sql: str, params=None):
    conn = _psycopg.connect(  # type: ignore[union-attr]
        "host=127.0.0.1 port=5432 dbname=rice_algorithms_runtime_test user=postgres password=123456"
    )
    cur = conn.cursor()
    cur.execute(sql, params or ())
    rows = cur.fetchall()
    conn.close()
    return rows


# ---------------------------------------------------------------------------
# Base test class (same pattern as test_alg_store_postgres.PgTestCase)
# ---------------------------------------------------------------------------

class ServicePgTestCase(IsolatedAsyncioTestCase):
    """IsolatedAsyncioTestCase with SelectorEventLoop + auto schema setup."""

    def _setupAsyncioRunner(self):
        assert self._asyncioRunner is None
        self._asyncioRunner = asyncio.Runner(
            debug=True,
            loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
        )

    async def asyncSetUp(self):
        import algorithm_runtime.runtime_store as _rs
        import algorithm_runtime.db as _db

        _rs._alg_store_instance = None
        _db._engine = None
        _db._async_session_factory = None
        _db._db_available = False

        os.environ["RICE_ALGORITHMS_DATABASE_URL"] = _TEST_DB_URL
        _db._init_engine()

        await _db.create_alg_tables()

        if _db._async_session_factory is not None:
            from sqlalchemy import text
            async with _db._async_session_factory() as sess:
                async with sess.begin():
                    await sess.execute(text("""
                        INSERT INTO alg.algorithm_services
                            (algorithm_key, display_name, service_name, execution_mode)
                        VALUES
                            ('rice_cultivation_plan',                     '水稻栽培方案',        'cultivation-algorithm',        'async'),
                            ('rgb_fertilizer_prescription',               'RGB影像施肥处方',     'rgb-fertilizer',               'async'),
                            ('uav_multispectral_fertilizer_prescription', '无人机多光谱施肥处方', 'uav-multispectral-fertilizer', 'async'),
                            ('satellite_fertilizer_prescription',         '卫星遥感施肥处方',    'satellite-fertilizer',         'async'),
                            ('rice_phenology_prediction',                 '水稻生育期预测',      'rice-phenology-algorithm',     'sync')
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

    # ---- common assertion helpers -----------------------------------------

    def _assertJobSucceeded(self, job_id: uuid.UUID, msg: str = ""):
        rows = _query(
            "SELECT status, progress_percent, completed_at FROM alg.algorithm_jobs WHERE job_id=%s",
            (str(job_id),),
        )
        self.assertEqual(len(rows), 1, f"job row missing for {job_id}")
        self.assertEqual(rows[0][0], "succeeded", msg or f"job status wrong for {job_id}")
        self.assertEqual(rows[0][1], 100, "progress_percent != 100")
        self.assertIsNotNone(rows[0][2], "completed_at is NULL")

    def _assertResultSafetyFields(self, result_id: uuid.UUID):
        rows = _query(
            "SELECT numeric_result_allowed, review_required, blocked_actions, limitations "
            "FROM alg.algorithm_results WHERE algorithm_result_id=%s",
            (str(result_id),),
        )
        self.assertEqual(len(rows), 1, "result row missing")
        num_ok, review, blocked, limits = rows[0]
        self.assertFalse(num_ok, "numeric_result_allowed must be False")
        self.assertTrue(review, "review_required must be True")
        blocked_list = blocked if isinstance(blocked, list) else json.loads(blocked or "[]")
        self.assertGreater(len(blocked_list), 0, "blocked_actions must not be empty")

    def _assertArtifactsMetadataOnly(self, job_id: uuid.UUID):
        rows = _query(
            "SELECT artifact_type, file_name, storage_uri, size_bytes "
            "FROM alg.algorithm_artifacts WHERE job_id=%s",
            (str(job_id),),
        )
        self.assertGreater(len(rows), 0, f"no artifacts for job {job_id}")
        for row in rows:
            self.assertIsNotNone(row[2], f"storage_uri is NULL for artifact {row[0]}")
            # storage_uri must be a local path or s3://, not a web URL
            self.assertFalse(
                str(row[2]).startswith("http"),
                f"storage_uri must not be a web URL: {row[2]}",
            )
        # No binary columns in the table
        col_rows = _query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='alg' AND table_name='algorithm_artifacts' "
            "AND data_type IN ('bytea','binary','blob')"
        )
        self.assertEqual(len(col_rows), 0, "algorithm_artifacts must have no binary columns")

    def _assertBundleManifest(self, job_id: uuid.UUID, *, algorithm_key: str):
        rows = _query(
            "SELECT bundle_name, manifest_json FROM alg.result_bundles WHERE job_id=%s",
            (str(job_id),),
        )
        self.assertEqual(len(rows), 1, "bundle row missing")
        manifest = rows[0][1]
        if isinstance(manifest, str):
            manifest = json.loads(manifest)
        self.assertIn("algorithm_key", manifest, "manifest missing algorithm_key")
        self.assertEqual(manifest["algorithm_key"], algorithm_key)
        self.assertFalse(manifest.get("numeric_result_allowed", True),
                         "manifest numeric_result_allowed must be False")

    def _assertEvents(self, job_id: uuid.UUID, *, required: list[str]):
        rows = _query(
            "SELECT event_type FROM alg.algorithm_events WHERE job_id=%s ORDER BY created_at",
            (str(job_id),),
        )
        found = {r[0] for r in rows}
        for ev in required:
            self.assertIn(ev, found, f"event {ev!r} missing (found: {found})")

    def _assertSummaryJson(self, summary_path: Path, *, algorithm_key: str):
        self.assertTrue(summary_path.exists(), f"summary.json not written: {summary_path}")
        s = json.loads(summary_path.read_text(encoding="utf-8"))
        for field in ("algorithm_key", "result_type", "scope", "summary",
                      "numeric_result_allowed", "review_required",
                      "blocked_actions", "limitations", "artifacts"):
            self.assertIn(field, s, f"summary.json missing field: {field!r}")
        self.assertEqual(s["algorithm_key"], algorithm_key)
        self.assertFalse(s["numeric_result_allowed"])
        self.assertTrue(s["review_required"])
        # Must be JSON-serializable and round-trip correctly
        reloaded = json.loads(json.dumps(s, ensure_ascii=False))
        self.assertEqual(reloaded["algorithm_key"], algorithm_key)


# ---------------------------------------------------------------------------
# 1. 水稻栽培方案 — cultivation_algorithm/main.py _run() pattern
# ---------------------------------------------------------------------------

@_requires_db
class TestCultivationServiceBypass(ServicePgTestCase):
    """Mirrors the _run() daemon thread bypass pattern in cultivation_algorithm/main.py."""

    async def test_cultivation_full_lifecycle(self):
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

        store = get_alg_store()
        self.assertTrue(store.enabled)

        task_id = f"cult-test-{uuid.uuid4().hex[:8]}"
        report_id = f"20260101_{uuid.uuid4().hex[:6]}"
        policy = SAFETY_POLICIES["rice_cultivation_plan"]

        with tempfile.TemporaryDirectory(prefix="test_cult_") as td:
            task_dir = Path(td)
            pdf_path = task_dir / "result_plan.pdf"
            meta_path = task_dir / "result.json"
            pdf_path.write_bytes(b"%PDF-1.4 smoke placeholder\n")
            meta_path.write_text(
                json.dumps({"report_id": report_id, "plan": {"variety": "松两优737"}}),
                encoding="utf-8",
            )

            # Step 1: create job (mirrors bypass_create_job at _run() start)
            job_id = await store.create_alg_job(
                algorithm_key="rice_cultivation_plan",
                caller_system="cultivation_algorithm",
                caller_task_id=task_id,
                input_summary={"payload_keys": ["base_info", "fertilizer", "weather", "soil"]},
            )
            self.assertIsNotNone(job_id)

            # Step 2: start (mirrors bypass_start_job)
            await store.update_alg_job(
                job_id, status="running", external_task_id=task_id,
                event_message="Task started",
            )

            # Step 3: progress phases (mirrors bypass_progress at 5%, 35%, 70%)
            for pct, msg in [(5, "开始生成方案"), (35, "归一化 PDF 数据"), (70, "渲染 PDF 并写入文件")]:
                await store.update_alg_job(job_id, progress_percent=pct)
                await store.add_alg_event(
                    job_id, event_type="progress_updated",
                    event_message=msg, event_payload={"progress_percent": pct},
                )

            # Step 4: create result (mirrors bypass_complete_job → AlgStore.create_alg_result)
            result_id = await store.create_alg_result(
                job_id=job_id,
                algorithm_key="rice_cultivation_plan",
                result_type="cultivation_plan",
                result_summary_json={"report_id": report_id},
                numeric_result_allowed=policy["numeric_result_allowed"],
                review_required=policy["review_required"],
                confidence_level=policy["confidence_level"],
                blocked_actions=policy["blocked_actions"],
                limitations=policy["limitations"],
                result_scope={"output_mode": None},
            )
            self.assertIsNotNone(result_id)

            # Step 5: register artifacts (metadata only — no binary content)
            _artifacts = [
                {"type": "report_pdf", "file_name": "result_plan.pdf",
                 "storage_uri": str(pdf_path),
                 "public_download_path": f"/api/download/pdf/{report_id}",
                 "mime_type": "application/pdf", "is_primary": True},
                {"type": "result_json", "file_name": "result.json",
                 "storage_uri": str(meta_path),
                 "public_download_path": f"/api/download/json/{report_id}",
                 "mime_type": "application/json"},
            ]
            for art in _artifacts:
                await store.add_alg_artifact(
                    job_id=job_id, algorithm_result_id=result_id,
                    artifact_type=art["type"], file_name=art["file_name"],
                    storage_uri=art["storage_uri"],
                    public_download_path=art.get("public_download_path"),
                    mime_type=art.get("mime_type"),
                    size_bytes=Path(art["storage_uri"]).stat().st_size,
                    is_primary=art.get("is_primary", False),
                )

            # Step 6: create result bundle manifest
            bundle_manifest = {
                "algorithm_key": "rice_cultivation_plan",
                "result_type": "cultivation_plan",
                "numeric_result_allowed": False,
                "review_required": True,
                "blocked_actions": policy["blocked_actions"],
                "limitations": policy["limitations"],
                "artifacts": [{"type": a["type"], "file_name": a["file_name"],
                               "public_download_path": a.get("public_download_path"),
                               "mime_type": a.get("mime_type"),
                               "is_primary": a.get("is_primary", False)} for a in _artifacts],
            }
            await store.create_alg_bundle(
                job_id=job_id, algorithm_result_id=result_id,
                bundle_name=f"rice_cultivation_plan_{task_id}",
                manifest_json=bundle_manifest,
            )

            # Step 7: finalize
            await store.finalize_alg_job(job_id, result_id=result_id)

            # Step 8: write summary.json (mirrors make_summary_json call in _run())
            summary = make_summary_json(
                algorithm_key="rice_cultivation_plan",
                alg_job_id=job_id,
                external_task_id=task_id,
                result_type="cultivation_plan",
                summary={"report_id": report_id},
                artifacts=_artifacts,
            )
            summary_path = task_dir / "summary.json"
            summary_path.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")

            # ---- Assertions ----
            self._assertJobSucceeded(job_id, "cultivation plan job must be succeeded")
            self._assertEvents(job_id, required=["submitted", "progress_updated", "succeeded"])
            self._assertResultSafetyFields(result_id)
            self._assertArtifactsMetadataOnly(job_id)
            self._assertBundleManifest(job_id, algorithm_key="rice_cultivation_plan")
            self._assertSummaryJson(summary_path, algorithm_key="rice_cultivation_plan")

            # Verify artifact count and types
            art_rows = _query(
                "SELECT artifact_type FROM alg.algorithm_artifacts WHERE job_id=%s",
                (str(job_id),),
            )
            art_types = {r[0] for r in art_rows}
            self.assertIn("report_pdf", art_types)
            self.assertIn("result_json", art_types)

    async def test_cultivation_failure_path(self):
        from algorithm_runtime.runtime_store import get_alg_store

        store = get_alg_store()
        task_id = f"cult-fail-{uuid.uuid4().hex[:8]}"

        job_id = await store.create_alg_job(
            algorithm_key="rice_cultivation_plan",
            caller_system="cultivation_algorithm",
            caller_task_id=task_id,
        )
        self.assertIsNotNone(job_id)
        await store.update_alg_job(job_id, status="running", external_task_id=task_id)

        # Mirrors bypass_fail_job(alg_job_id, error_message=str(e), error_code="HTTP_EXCEPTION")
        await store.update_alg_job(
            job_id,
            status="failed",
            error_code="HTTP_EXCEPTION",
            error_message="PDF generation failed: output file missing or empty",
            error_detail={"hint": "check fpdf2 output"},
        )
        await store.add_alg_event(
            job_id, event_type="job_failed",
            event_message="PDF generation failed: output file missing or empty",
            event_payload={"error_code": "HTTP_EXCEPTION"},
        )

        rows = _query(
            "SELECT status, error_code, error_message, failed_at "
            "FROM alg.algorithm_jobs WHERE job_id=%s",
            (str(job_id),),
        )
        self.assertEqual(rows[0][0], "failed")
        self.assertEqual(rows[0][1], "HTTP_EXCEPTION")
        self.assertIn("PDF generation", rows[0][2])
        self.assertIsNotNone(rows[0][3], "failed_at must be set")

        ev_rows = _query(
            "SELECT event_type FROM alg.algorithm_events WHERE job_id=%s AND event_type='job_failed'",
            (str(job_id),),
        )
        self.assertEqual(len(ev_rows), 1)


# ---------------------------------------------------------------------------
# 2. RGB 施肥处方 — rgb_fertilizer/web_app.py _sync_progress_from_tmp_dir pattern
# ---------------------------------------------------------------------------

@_requires_db
class TestRgbServiceBypass(ServicePgTestCase):
    """Mirrors the _alg_job_registry + _sync_progress_from_tmp_dir bypass pattern in rgb_fertilizer."""

    async def test_rgb_full_lifecycle(self):
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

        store = get_alg_store()
        self.assertTrue(store.enabled)

        task_id = f"rgb-test-{uuid.uuid4().hex[:8]}"
        policy = SAFETY_POLICIES["rgb_fertilizer_prescription"]

        with tempfile.TemporaryDirectory(prefix="test_rgb_") as td:
            out_dir = Path(td)
            project_zip = out_dir / "project_all.zip"
            project_zip.write_bytes(b"PK mock zip content")

            # Step 1: bypass_create_job at /start_prescription (stored in _alg_job_registry)
            job_id = await store.create_alg_job(
                algorithm_key="rgb_fertilizer_prescription",
                caller_system="rgb_fertilizer",
                caller_task_id=task_id,
                input_summary={"mode": "single_upload"},
            )
            self.assertIsNotNone(job_id)

            # Step 2: worker runs (progress via _sync_progress_from_tmp_dir)
            await store.update_alg_job(
                job_id, status="running", external_task_id=task_id,
                event_message="Task started",
            )
            await store.update_alg_job(job_id, progress_percent=50)
            await store.add_alg_event(
                job_id, event_type="progress_updated",
                event_message="50%", event_payload={"progress_percent": 50},
            )

            # Step 3: _sync_progress_from_tmp_dir detects status=success
            # → bypass_complete_job(_alg_job, algorithm_key="rgb_fertilizer_prescription", ...)
            _artifacts = [
                {"type": "project_all_zip", "file_name": "project_all.zip",
                 "storage_uri": str(project_zip),
                 "public_download_path": f"/api/download-zip/{task_id}",
                 "mime_type": "application/zip", "is_primary": True},
            ]
            result_summary = {
                "zone_count": 4,
                "covered_area_mu": 12.5,
                "prescription_mode": "variable_rate",
            }

            result_id = await store.create_alg_result(
                job_id=job_id,
                algorithm_key="rgb_fertilizer_prescription",
                result_type="prescription_map",
                result_summary_json=result_summary,
                numeric_result_allowed=policy["numeric_result_allowed"],
                review_required=policy["review_required"],
                confidence_level=policy["confidence_level"],
                blocked_actions=policy["blocked_actions"],
                limitations=policy["limitations"],
            )
            self.assertIsNotNone(result_id)

            await store.add_alg_artifact(
                job_id=job_id, algorithm_result_id=result_id,
                artifact_type="project_all_zip",
                file_name="project_all.zip",
                storage_uri=str(project_zip),
                public_download_path=f"/api/download-zip/{task_id}",
                mime_type="application/zip",
                size_bytes=project_zip.stat().st_size,
                is_primary=True,
            )

            await store.create_alg_bundle(
                job_id=job_id, algorithm_result_id=result_id,
                bundle_name=f"rgb_fertilizer_prescription_{task_id}",
                manifest_json={
                    "algorithm_key": "rgb_fertilizer_prescription",
                    "result_type": "prescription_map",
                    "numeric_result_allowed": False,
                    "review_required": True,
                    "blocked_actions": policy["blocked_actions"],
                    "limitations": policy["limitations"],
                    "artifacts": [{"type": "project_all_zip", "file_name": "project_all.zip",
                                   "public_download_path": f"/api/download-zip/{task_id}",
                                   "is_primary": True}],
                },
            )

            await store.finalize_alg_job(job_id, result_id=result_id)

            summary = make_summary_json(
                algorithm_key="rgb_fertilizer_prescription",
                alg_job_id=job_id,
                external_task_id=task_id,
                result_type="prescription_map",
                summary=result_summary,
                artifacts=_artifacts,
            )
            summary_path = out_dir / "summary.json"
            summary_path.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")

            self._assertJobSucceeded(job_id)
            self._assertEvents(job_id, required=["submitted", "succeeded"])
            self._assertResultSafetyFields(result_id)
            self._assertArtifactsMetadataOnly(job_id)
            self._assertBundleManifest(job_id, algorithm_key="rgb_fertilizer_prescription")
            self._assertSummaryJson(summary_path, algorithm_key="rgb_fertilizer_prescription")

    async def test_rgb_failure_path(self):
        from algorithm_runtime.runtime_store import get_alg_store

        store = get_alg_store()
        task_id = f"rgb-fail-{uuid.uuid4().hex[:8]}"

        job_id = await store.create_alg_job(
            algorithm_key="rgb_fertilizer_prescription",
            caller_system="rgb_fertilizer",
            caller_task_id=task_id,
        )
        self.assertIsNotNone(job_id)
        await store.update_alg_job(job_id, status="running", external_task_id=task_id)

        # Mirrors bypass_fail_job(_alg_job, error_message=str(error), error_code="TASK_FAILED")
        await store.update_alg_job(
            job_id,
            status="failed",
            error_code="TASK_FAILED",
            error_message="Image decode failed: unsupported channel count",
        )
        await store.add_alg_event(
            job_id, event_type="job_failed",
            event_message="Image decode failed: unsupported channel count",
            event_payload={"error_code": "TASK_FAILED"},
        )

        rows = _query(
            "SELECT status, error_code, error_message, failed_at FROM alg.algorithm_jobs WHERE job_id=%s",
            (str(job_id),),
        )
        self.assertEqual(rows[0][0], "failed")
        self.assertEqual(rows[0][1], "TASK_FAILED")
        self.assertIn("channel count", rows[0][2])
        self.assertIsNotNone(rows[0][3])


# ---------------------------------------------------------------------------
# 3. 无人机多光谱施肥处方 — uav_multispectral_fertilizer/tasks.py pattern
# ---------------------------------------------------------------------------

@_requires_db
class TestUavServiceBypass(ServicePgTestCase):
    """Mirrors run_task_generate_prescription() in uav_multispectral_fertilizer/tasks.py."""

    async def test_uav_full_lifecycle(self):
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

        store = get_alg_store()
        self.assertTrue(store.enabled)

        task_id = f"uav-test-{uuid.uuid4().hex[:8]}"
        policy = SAFETY_POLICIES["uav_multispectral_fertilizer_prescription"]

        with tempfile.TemporaryDirectory(prefix="test_uav_") as td:
            out_dir = Path(td)
            project_zip = out_dir / "project_all.zip"
            rasters_zip = out_dir / "rasters_all.zip"
            report_pdf = out_dir / "analysis_report.pdf"
            project_zip.write_bytes(b"PK project mock")
            rasters_zip.write_bytes(b"PK rasters mock")
            report_pdf.write_bytes(b"%PDF-1.4 mock")

            # Step 1: bypass_create_job (same params as tasks.py)
            job_id = await store.create_alg_job(
                algorithm_key="uav_multispectral_fertilizer_prescription",
                caller_system="uav_multispectral_fertilizer",
                caller_task_id=task_id,
                input_summary={"image_path": "test_5band.tif"},
            )
            self.assertIsNotNone(job_id)

            # Step 2: bypass_start_job
            await store.update_alg_job(
                job_id, status="running", external_task_id=task_id,
                event_message="Task started",
            )

            # Steps 3a-3c: progress callbacks at 92%, 96%, 99% (mirrors cb() calls in tasks.py)
            for pct, msg in [(92, "渲染高级农田长势分析报告 (PDF)..."),
                             (96, "压缩全部产物及处方图 (生成 ZIP 包)..."),
                             (99, "生成高清栅格打包 (rasters_all.zip)...")]:
                await store.update_alg_job(job_id, progress_percent=pct)
                await store.add_alg_event(
                    job_id, event_type="progress_updated",
                    event_message=msg, event_payload={"progress_percent": pct},
                )

            # Step 4: bypass_complete_job (same artifact types as tasks.py)
            _artifacts = [
                {"type": "project_all_zip", "file_name": "project_all.zip",
                 "storage_uri": str(project_zip),
                 "public_download_path": f"/api/download/{task_id}/project_all.zip",
                 "mime_type": "application/zip", "is_primary": True},
                {"type": "rasters_all_zip", "file_name": "rasters_all.zip",
                 "storage_uri": str(rasters_zip),
                 "public_download_path": f"/api/download/{task_id}/rasters_all.zip",
                 "mime_type": "application/zip"},
                {"type": "analysis_report_pdf", "file_name": "analysis_report.pdf",
                 "storage_uri": str(report_pdf),
                 "public_download_path": f"/api/download/{task_id}/analysis_report.pdf",
                 "mime_type": "application/pdf"},
            ]
            result_summary = {
                "output_dir": str(out_dir),
                "index_type": "NDVI",
            }

            result_id = await store.create_alg_result(
                job_id=job_id,
                algorithm_key="uav_multispectral_fertilizer_prescription",
                result_type="prescription_map",
                result_summary_json=result_summary,
                numeric_result_allowed=policy["numeric_result_allowed"],
                review_required=policy["review_required"],
                confidence_level=policy["confidence_level"],
                blocked_actions=policy["blocked_actions"],
                limitations=policy["limitations"],
            )
            self.assertIsNotNone(result_id)

            for art in _artifacts:
                await store.add_alg_artifact(
                    job_id=job_id, algorithm_result_id=result_id,
                    artifact_type=art["type"], file_name=art["file_name"],
                    storage_uri=art["storage_uri"],
                    public_download_path=art.get("public_download_path"),
                    mime_type=art.get("mime_type"),
                    size_bytes=Path(art["storage_uri"]).stat().st_size,
                    is_primary=art.get("is_primary", False),
                )

            await store.create_alg_bundle(
                job_id=job_id, algorithm_result_id=result_id,
                bundle_name=f"uav_multispectral_fertilizer_prescription_{task_id}",
                manifest_json={
                    "algorithm_key": "uav_multispectral_fertilizer_prescription",
                    "result_type": "prescription_map",
                    "numeric_result_allowed": False,
                    "review_required": True,
                    "blocked_actions": policy["blocked_actions"],
                    "artifacts": [{"type": a["type"], "file_name": a["file_name"],
                                   "public_download_path": a.get("public_download_path"),
                                   "is_primary": a.get("is_primary", False)} for a in _artifacts],
                },
            )
            await store.finalize_alg_job(job_id, result_id=result_id)

            # mirror make_summary_json call in tasks.py (written to output dir)
            summary = make_summary_json(
                algorithm_key="uav_multispectral_fertilizer_prescription",
                alg_job_id=job_id,
                external_task_id=task_id,
                result_type="prescription_map",
                summary=result_summary,
                artifacts=_artifacts,
            )
            summary_path = out_dir / "summary.json"
            summary_path.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")

            self._assertJobSucceeded(job_id)
            self._assertEvents(job_id, required=["submitted", "progress_updated", "succeeded"])
            self._assertResultSafetyFields(result_id)
            self._assertArtifactsMetadataOnly(job_id)
            self._assertBundleManifest(job_id, algorithm_key="uav_multispectral_fertilizer_prescription")
            self._assertSummaryJson(summary_path, algorithm_key="uav_multispectral_fertilizer_prescription")

            art_rows = _query(
                "SELECT artifact_type FROM alg.algorithm_artifacts WHERE job_id=%s",
                (str(job_id),),
            )
            art_types = {r[0] for r in art_rows}
            self.assertIn("project_all_zip", art_types)
            self.assertIn("rasters_all_zip", art_types)
            self.assertIn("analysis_report_pdf", art_types)

    async def test_uav_failure_path(self):
        from algorithm_runtime.runtime_store import get_alg_store

        store = get_alg_store()
        task_id = f"uav-fail-{uuid.uuid4().hex[:8]}"

        job_id = await store.create_alg_job(
            algorithm_key="uav_multispectral_fertilizer_prescription",
            caller_system="uav_multispectral_fertilizer",
            caller_task_id=task_id,
        )
        await store.update_alg_job(job_id, status="running", external_task_id=task_id)

        # Mirrors bypass_fail_job(alg_job_id, error_message=str(e), error_code="TASK_CRASHED")
        await store.update_alg_job(
            job_id,
            status="failed",
            error_code="TASK_CRASHED",
            error_message="Out of memory during multispectral processing",
            error_detail={"memory_gb": 8, "required_gb": 16},
        )
        await store.add_alg_event(
            job_id, event_type="job_failed",
            event_message="Out of memory during multispectral processing",
            event_payload={"error_code": "TASK_CRASHED"},
        )

        rows = _query(
            "SELECT status, error_code, error_message, failed_at FROM alg.algorithm_jobs WHERE job_id=%s",
            (str(job_id),),
        )
        self.assertEqual(rows[0][0], "failed")
        self.assertEqual(rows[0][1], "TASK_CRASHED")
        self.assertIn("memory", rows[0][2])
        self.assertIsNotNone(rows[0][3])


# ---------------------------------------------------------------------------
# 4. 卫星遥感施肥处方 — satellite_fertilizer/tasks.py pattern
# ---------------------------------------------------------------------------

@_requires_db
class TestSatelliteServiceBypass(ServicePgTestCase):
    """Mirrors run_task_generate_prescription() in satellite_fertilizer/tasks.py."""

    async def test_satellite_full_lifecycle(self):
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

        store = get_alg_store()
        self.assertTrue(store.enabled)

        task_id = f"sat-test-{uuid.uuid4().hex[:8]}"
        policy = SAFETY_POLICIES["satellite_fertilizer_prescription"]

        with tempfile.TemporaryDirectory(prefix="test_sat_") as td:
            out_dir = Path(td)
            output_tif = out_dir / f"RX_{task_id}.tif"
            zip_file = out_dir / f"RX_{task_id}_prescription.zip"
            output_tif.write_bytes(b"\x00" * 512)
            zip_file.write_bytes(b"PK prescription mock")

            # Step 1: bypass_create_job
            job_id = await store.create_alg_job(
                algorithm_key="satellite_fertilizer_prescription",
                caller_system="satellite_fertilizer",
                caller_task_id=task_id,
                input_summary={"image_path": "sentinel2_patch.tif"},
            )
            self.assertIsNotNone(job_id)

            await store.update_alg_job(
                job_id, status="running", external_task_id=task_id,
                event_message="Task started",
            )

            # Progress at 8%, 22%, 100% (mirrors cb() calls in satellite tasks.py)
            for pct, msg in [(8, "统一处方内核初始化..."),
                             (22, "统一内核进行 RE/NIR 波段识别与处方计算..."),
                             (100, "统一处方内核完成")]:
                await store.update_alg_job(job_id, progress_percent=pct)
                await store.add_alg_event(
                    job_id, event_type="progress_updated",
                    event_message=msg, event_payload={"progress_percent": pct},
                )

            # Artifacts match satellite tasks.py: prescription_tif + prescription_zip
            _artifacts = [
                {"type": "prescription_tif", "file_name": output_tif.name,
                 "storage_uri": str(output_tif),
                 "public_download_path": f"/api/download/{task_id}/{output_tif.name}",
                 "mime_type": "image/tiff", "is_primary": True},
                {"type": "prescription_zip", "file_name": zip_file.name,
                 "storage_uri": str(zip_file),
                 "public_download_path": f"/api/download/{task_id}/{zip_file.name}",
                 "mime_type": "application/zip"},
            ]
            result_summary = {
                "output_dir": str(out_dir),
                "index_type": "NDRE",
                "mode": "quantitative",
            }

            result_id = await store.create_alg_result(
                job_id=job_id,
                algorithm_key="satellite_fertilizer_prescription",
                result_type="satellite_prescription",
                result_summary_json=result_summary,
                numeric_result_allowed=policy["numeric_result_allowed"],
                review_required=policy["review_required"],
                confidence_level=policy["confidence_level"],
                blocked_actions=policy["blocked_actions"],
                limitations=policy["limitations"],
                result_scope={"output_mode": "quantitative"},
            )
            self.assertIsNotNone(result_id)

            for art in _artifacts:
                await store.add_alg_artifact(
                    job_id=job_id, algorithm_result_id=result_id,
                    artifact_type=art["type"], file_name=art["file_name"],
                    storage_uri=art["storage_uri"],
                    public_download_path=art.get("public_download_path"),
                    mime_type=art.get("mime_type"),
                    size_bytes=Path(art["storage_uri"]).stat().st_size,
                    is_primary=art.get("is_primary", False),
                )

            await store.create_alg_bundle(
                job_id=job_id, algorithm_result_id=result_id,
                bundle_name=f"satellite_fertilizer_prescription_{task_id}",
                manifest_json={
                    "algorithm_key": "satellite_fertilizer_prescription",
                    "result_type": "satellite_prescription",
                    "numeric_result_allowed": False,
                    "review_required": True,
                    "output_mode": "quantitative",
                    "blocked_actions": policy["blocked_actions"],
                    "artifacts": [{"type": a["type"], "file_name": a["file_name"],
                                   "public_download_path": a.get("public_download_path"),
                                   "is_primary": a.get("is_primary", False)} for a in _artifacts],
                },
            )
            await store.finalize_alg_job(job_id, result_id=result_id)

            # output_mode="quantitative" passed to make_summary_json (mirrors satellite tasks.py)
            summary = make_summary_json(
                algorithm_key="satellite_fertilizer_prescription",
                alg_job_id=job_id,
                external_task_id=task_id,
                result_type="satellite_prescription",
                output_mode="quantitative",
                summary=result_summary,
                artifacts=_artifacts,
            )
            summary_path = out_dir / "summary.json"
            summary_path.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")

            self._assertJobSucceeded(job_id)
            self._assertEvents(job_id, required=["submitted", "progress_updated", "succeeded"])
            self._assertResultSafetyFields(result_id)
            self._assertArtifactsMetadataOnly(job_id)
            self._assertBundleManifest(job_id, algorithm_key="satellite_fertilizer_prescription")
            self._assertSummaryJson(summary_path, algorithm_key="satellite_fertilizer_prescription")

            # Verify artifact types match satellite service
            art_rows = _query(
                "SELECT artifact_type FROM alg.algorithm_artifacts WHERE job_id=%s",
                (str(job_id),),
            )
            art_types = {r[0] for r in art_rows}
            self.assertIn("prescription_tif", art_types)
            self.assertIn("prescription_zip", art_types)

            # Verify output_mode is in result scope
            rows = _query(
                "SELECT result_scope FROM alg.algorithm_results WHERE algorithm_result_id=%s",
                (str(result_id),),
            )
            scope = rows[0][0]
            if isinstance(scope, str):
                scope = json.loads(scope)
            self.assertEqual(scope.get("output_mode"), "quantitative")

    async def test_satellite_failure_path(self):
        from algorithm_runtime.runtime_store import get_alg_store

        store = get_alg_store()
        task_id = f"sat-fail-{uuid.uuid4().hex[:8]}"

        job_id = await store.create_alg_job(
            algorithm_key="satellite_fertilizer_prescription",
            caller_system="satellite_fertilizer",
            caller_task_id=task_id,
        )
        await store.update_alg_job(job_id, status="running", external_task_id=task_id)

        await store.update_alg_job(
            job_id,
            status="failed",
            error_code="TASK_CRASHED",
            error_message="No valid RE/NIR bands found in satellite image",
        )
        await store.add_alg_event(
            job_id, event_type="job_failed",
            event_message="No valid RE/NIR bands found",
            event_payload={"error_code": "TASK_CRASHED"},
        )

        rows = _query(
            "SELECT status, error_code, error_message, failed_at FROM alg.algorithm_jobs WHERE job_id=%s",
            (str(job_id),),
        )
        self.assertEqual(rows[0][0], "failed")
        self.assertEqual(rows[0][1], "TASK_CRASHED")
        self.assertIsNotNone(rows[0][3])


# ---------------------------------------------------------------------------
# 5. 水稻生育期预测 — rice_phenology_algorithm/main.py predict() pattern
# ---------------------------------------------------------------------------

@_requires_db
class TestPhenologyServiceBypass(ServicePgTestCase):
    """Mirrors the bypass_log_phenology_prediction() call in rice_phenology_algorithm/main.py.

    Phenology is synchronous — the full lifecycle (create → running → result →
    bundle → succeeded) is completed in one fire-and-forget call.  No job_id
    is returned to the caller and no artifacts are produced.
    """

    async def test_phenology_full_lifecycle(self):
        import asyncio as _asyncio
        from datetime import datetime, timezone
        from algorithm_runtime.alg_bypass import bypass_log_phenology_prediction, SAFETY_POLICIES

        policy = SAFETY_POLICIES["rice_phenology_prediction"]

        # Capture wall-clock before the call; we'll query rows created after this
        ts_before = datetime.now(timezone.utc)

        # Mirrors main.py predict() endpoint call
        bypass_log_phenology_prediction(
            caller_task_id="svc-test-pheno",
            sowing_date="2024-06-15",
            region="江苏宜兴",
            rice_type="direct_seeded",
            parameter_status="needs_parameter_confirmation",
            phenology_dates={
                "sowing": "2024-06-15", "emergence": "2024-06-22",
                "transplanting": None, "tillering": "2024-07-10",
                "jointing": "2024-08-01", "booting": "2024-08-12",
                "heading": "2024-08-20", "flowering": "2024-08-25",
                "filling": "2024-09-01", "maturity": "2024-10-05",
            },
            elapsed_ms=37,
            warnings=["品种参数来源未经专家确认，结果仅供参考，不能直接用于生产决策"],
        )
        # fire-and-forget — give the background coroutine time to commit
        await _asyncio.sleep(0.5)

        new_rows = _query(
            "SELECT job_id, status FROM alg.algorithm_jobs "
            "WHERE algorithm_key='rice_phenology_prediction' AND created_at >= %s "
            "ORDER BY created_at DESC LIMIT 5",
            (ts_before,),
        )
        self.assertGreater(len(new_rows), 0, "no new phenology job row created")

        job_id = uuid.UUID(str(new_rows[0][0]))

        self._assertJobSucceeded(job_id, "phenology job must be succeeded")
        self._assertEvents(job_id, required=["submitted", "succeeded"])

        # Verify result row + safety fields
        result_rows = _query(
            "SELECT algorithm_result_id FROM alg.algorithm_results WHERE job_id=%s",
            (str(job_id),),
        )
        self.assertEqual(len(result_rows), 1, "phenology result row missing")
        result_id = uuid.UUID(str(result_rows[0][0]))
        self._assertResultSafetyFields(result_id)

        # Verify bundle
        self._assertBundleManifest(job_id, algorithm_key="rice_phenology_prediction")

        # Phenology has no output files — must have zero artifact rows
        art_rows = _query(
            "SELECT COUNT(*) FROM alg.algorithm_artifacts WHERE job_id=%s",
            (str(job_id),),
        )
        self.assertEqual(art_rows[0][0], 0, "phenology must produce no artifact rows")

        # Verify phenology safety policy fields in result
        rows = _query(
            "SELECT blocked_actions, limitations FROM alg.algorithm_results "
            "WHERE algorithm_result_id=%s",
            (str(result_id),),
        )
        blocked = rows[0][0]
        if isinstance(blocked, str):
            blocked = json.loads(blocked)
        self.assertIn("create_farm_operation_record_directly", blocked)

    async def test_phenology_noop_with_none_dates(self):
        """bypass_log_phenology_prediction must not raise with minimal/None args."""
        import asyncio as _asyncio
        from algorithm_runtime.alg_bypass import bypass_log_phenology_prediction

        # Must not raise even when most fields are None
        bypass_log_phenology_prediction(sowing_date=None, phenology_dates=None, warnings=None)
        await _asyncio.sleep(0.1)


# ---------------------------------------------------------------------------
# 6. summary.json P1-29C ingestion field validation per service
# ---------------------------------------------------------------------------

class TestSummaryJsonPerService(IsolatedAsyncioTestCase):
    """summary.json must contain all fields required by rice_agent_system P1-29C ingestion."""

    P1_29C_REQUIRED_FIELDS = [
        "algorithm_key",
        "result_type",
        "scope",
        "summary",
        "numeric_result_allowed",
        "review_required",
        "blocked_actions",
        "limitations",
        "artifacts",
    ]

    def _check(self, alg_key: str, result_type: str, extra: dict | None = None):
        from algorithm_runtime.alg_bypass import make_summary_json

        s = make_summary_json(
            algorithm_key=alg_key,
            alg_job_id=uuid.uuid4(),
            external_task_id=f"p1-29c-test-{uuid.uuid4().hex[:6]}",
            result_type=result_type,
            summary={"report_id": "20260101_abc123"} if "cultivation" in alg_key else {"output_dir": "/data/tasks/x"},
            artifacts=[
                {"type": "report_pdf" if "cultivation" in alg_key else "prescription_tif",
                 "file_name": "result.pdf" if "cultivation" in alg_key else "result.tif",
                 "public_download_path": f"/api/download/{alg_key}",
                 "mime_type": "application/pdf" if "cultivation" in alg_key else "image/tiff",
                 "is_primary": True}
            ],
            **(extra or {}),
        )

        for field in self.P1_29C_REQUIRED_FIELDS:
            self.assertIn(field, s, f"{alg_key}: missing P1-29C ingestion field: {field!r}")

        # Safety invariants that P1-29C must enforce
        self.assertFalse(s["numeric_result_allowed"],
                         f"{alg_key}: numeric_result_allowed must be False")
        self.assertTrue(s["review_required"],
                        f"{alg_key}: review_required must be True")
        self.assertGreater(len(s.get("blocked_actions", [])), 0,
                           f"{alg_key}: blocked_actions must not be empty")
        self.assertGreater(len(s.get("limitations", [])), 0,
                           f"{alg_key}: limitations must not be empty")

        # Artifacts must be a list (may be empty if no output for this run)
        self.assertIsInstance(s["artifacts"], list)

        # algorithm_key must not be confused with any rice_agent_system business ID
        self.assertNotIn("result_id", s,
                         "summary.json must not expose rice_agent_system result_id")
        self.assertNotIn("user_id", s,
                         "summary.json must not expose user_id")

        # Must be JSON-serializable
        dumped = json.dumps(s, ensure_ascii=False)
        reloaded = json.loads(dumped)
        self.assertEqual(reloaded["algorithm_key"], alg_key)

        return s

    async def test_cultivation_plan_summary_shape(self):
        self._check("rice_cultivation_plan", "cultivation_plan")

    async def test_rgb_prescription_summary_shape(self):
        self._check("rgb_fertilizer_prescription", "prescription_map")

    async def test_uav_multispectral_summary_shape(self):
        self._check("uav_multispectral_fertilizer_prescription", "prescription_map")

    async def test_satellite_prescription_summary_shape(self):
        self._check("satellite_fertilizer_prescription", "satellite_prescription",
                    extra={"output_mode": "quantitative"})

    async def test_summary_json_written_to_disk(self):
        """Verify each service can write summary.json to a real temp directory."""
        from algorithm_runtime.alg_bypass import make_summary_json

        cases = [
            ("rice_cultivation_plan",                     "cultivation_plan",       None),
            ("rgb_fertilizer_prescription",               "prescription_map",       None),
            ("uav_multispectral_fertilizer_prescription", "prescription_map",       None),
            ("satellite_fertilizer_prescription",         "satellite_prescription", "quantitative"),
        ]

        with tempfile.TemporaryDirectory(prefix="test_summary_") as td:
            for alg_key, result_type, output_mode in cases:
                s = make_summary_json(
                    algorithm_key=alg_key,
                    alg_job_id=uuid.uuid4(),
                    external_task_id=f"disk-test-{uuid.uuid4().hex[:6]}",
                    result_type=result_type,
                    output_mode=output_mode,
                    summary={"smoke": True},
                )
                path = Path(td) / f"summary_{alg_key}.json"
                path.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")

                loaded = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(loaded["algorithm_key"], alg_key)
                self.assertFalse(loaded["numeric_result_allowed"])
                self.assertTrue(loaded["review_required"])


# ---------------------------------------------------------------------------
# 7. No-op compatibility (all five service patterns)
# ---------------------------------------------------------------------------

class TestNoopAllServices(IsolatedAsyncioTestCase):
    """All five service bypass patterns must be silent no-ops when DB URL is unset."""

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

    async def test_cultivation_bypass_noop(self):
        from algorithm_runtime.alg_bypass import (
            bypass_create_job, bypass_start_job, bypass_progress,
            bypass_complete_job, bypass_fail_job,
        )
        # Mirrors _run() in cultivation_algorithm/main.py
        r = bypass_create_job(algorithm_key="rice_cultivation_plan",
                              caller_task_id="noop-cult", input_summary={"payload_keys": []})
        self.assertIsNone(r)
        bypass_start_job(r, external_task_id="noop-cult")
        bypass_progress(r, progress_percent=5, message="开始生成方案")
        bypass_complete_job(r, algorithm_key="rice_cultivation_plan", task_id="noop-cult",
                            artifacts=[{"type": "report_pdf", "file_name": "plan.pdf",
                                        "storage_uri": "/tmp/plan.pdf"}])
        bypass_fail_job(r, error_message="PDF failed", error_code="HTTP_EXCEPTION")

    async def test_rgb_bypass_noop(self):
        from algorithm_runtime.alg_bypass import bypass_create_job, bypass_complete_job, bypass_fail_job

        # Mirrors rgb web_app.py: _alg_job_registry[task_id] = bypass_create_job(...)
        r = bypass_create_job(algorithm_key="rgb_fertilizer_prescription",
                              caller_task_id="noop-rgb", input_summary={"mode": "single_upload"})
        self.assertIsNone(r)
        # _sync_progress_from_tmp_dir: _alg_job = _alg_job_registry.pop(task_id, None)
        bypass_complete_job(r, algorithm_key="rgb_fertilizer_prescription", task_id="noop-rgb",
                            artifacts=[])
        bypass_fail_job(r, error_message="decode failed", error_code="TASK_FAILED")

    async def test_uav_bypass_noop(self):
        from algorithm_runtime.alg_bypass import (
            bypass_create_job, bypass_start_job, bypass_complete_job, bypass_fail_job,
        )
        r = bypass_create_job(algorithm_key="uav_multispectral_fertilizer_prescription",
                              caller_task_id="noop-uav", input_summary={"image_path": "x.tif"})
        self.assertIsNone(r)
        bypass_start_job(r, external_task_id="noop-uav")
        bypass_complete_job(r, algorithm_key="uav_multispectral_fertilizer_prescription",
                            task_id="noop-uav", artifacts=[])
        bypass_fail_job(r, error_message="OOM", error_code="TASK_CRASHED")

    async def test_satellite_bypass_noop(self):
        from algorithm_runtime.alg_bypass import (
            bypass_create_job, bypass_start_job, bypass_complete_job, bypass_fail_job,
        )
        r = bypass_create_job(algorithm_key="satellite_fertilizer_prescription",
                              caller_task_id="noop-sat", input_summary={"image_path": "s2.tif"})
        self.assertIsNone(r)
        bypass_start_job(r, external_task_id="noop-sat")
        bypass_complete_job(r, algorithm_key="satellite_fertilizer_prescription", task_id="noop-sat",
                            artifacts=[], output_mode="quantitative")
        bypass_fail_job(r, error_message="no bands", error_code="TASK_CRASHED")

    async def test_phenology_bypass_noop(self):
        from algorithm_runtime.alg_bypass import bypass_log_phenology_prediction

        # Mirrors main.py predict() call — must return None silently
        result = bypass_log_phenology_prediction(
            caller_task_id="noop-pheno",
            sowing_date="2024-06-15",
            region="江苏宜兴",
            rice_type="direct_seeded",
            parameter_status="needs_parameter_confirmation",
            phenology_dates={"sowing": "2024-06-15", "maturity": "2024-10-05"},
            elapsed_ms=10,
            warnings=["品种参数来源未经专家确认"],
        )
        self.assertIsNone(result)

    async def test_alg_store_disabled_for_all_services(self):
        from algorithm_runtime.runtime_store import get_alg_store
        store = get_alg_store()
        self.assertFalse(store.enabled)

        for alg_key in ("rice_cultivation_plan", "rgb_fertilizer_prescription",
                         "uav_multispectral_fertilizer_prescription",
                         "satellite_fertilizer_prescription",
                         "rice_phenology_prediction"):
            r = await store.create_alg_job(algorithm_key=alg_key)
            self.assertIsNone(r, f"{alg_key}: create_alg_job must return None when DB unset")
