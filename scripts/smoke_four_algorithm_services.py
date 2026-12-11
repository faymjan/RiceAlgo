#!/usr/bin/env python
"""Service-level dry-run smoke for all five algorithm services.

Mirrors the exact bypass call patterns from each service, with placeholder
files substituting for real algorithm output. Verifies that each service's
DB-write path works against a real PostgreSQL instance.

Checks per algorithm (four async):
  - algorithm_jobs row with queued→running→succeeded lifecycle
  - algorithm_events: submitted / progress_updated / succeeded
  - algorithm_results: safety fields (numeric_result_allowed=False, review_required=True)
  - algorithm_artifacts: only metadata (storage_uri + size_bytes), no binary columns
  - result_bundles: manifest_json present
  - summary.json written to temp output dir, JSON-serializable, correct shape
  - Failure path: status=failed + error_message + failed_at
  - No-op: RICE_ALGORITHMS_DATABASE_URL unset → bypass_* return None, no DB writes

Checks for phenology (sync):
  - Single-shot lifecycle via bypass_log_phenology_prediction()
  - job→result→bundle→succeeded in one fire-and-forget call
  - Zero artifact rows (phenology produces no output files)
  - Safety fields preserved (blocked_actions, limitations)

Usage:
    python scripts/smoke_four_algorithm_services.py

    RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://postgres:123456@127.0.0.1:5432/rice_algorithms_runtime_test" \\
        python scripts/smoke_four_algorithm_services.py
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

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_DB_URL = os.environ.get("RICE_ALGORITHMS_DATABASE_URL", "").strip()
if not _DB_URL:
    _DB_URL = "postgresql+asyncpg://postgres:123456@127.0.0.1:5432/rice_algorithms_runtime_test"

if not any(x in _DB_URL for x in ("_test", "_dev", "test_", "dev_", "localhost", "127.0.0.1")):
    print(f"WARN: URL does not look like a test database — aborting ({_DB_URL})")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Pass / fail tracker
# ---------------------------------------------------------------------------

_results: list[tuple[str, bool, str]] = []


def _pass(label: str, note: str = "") -> None:
    _results.append((label, True, note))
    print(f"  PASS  {label}" + (f"  [{note}]" if note else ""))


def _fail(label: str, reason: str) -> None:
    _results.append((label, False, reason))
    print(f"  FAIL  {label}  — {reason}")


def _section(title: str) -> None:
    print(f"\n{'=' * 64}")
    print(f"  {title}")
    print("=" * 64)


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def _reset_singletons():
    import algorithm_runtime.runtime_store as _rs
    import algorithm_runtime.db as _db
    _rs._alg_store_instance = None
    _db._engine = None
    _db._async_session_factory = None
    _db._db_available = False


def _init_db(url: str) -> bool:
    import algorithm_runtime.db as _db
    os.environ["RICE_ALGORITHMS_DATABASE_URL"] = url
    _db._init_engine()
    return _db._db_available


async def _setup_db():
    """Create alg.* tables and seed algorithm_services (idempotent)."""
    import algorithm_runtime.db as _db
    from sqlalchemy import text
    await _db.create_alg_tables()
    if _db._async_session_factory:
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


async def _q(sql: str, params: dict | None = None):
    """Execute query via async session, return rows."""
    import algorithm_runtime.db as _db
    from sqlalchemy import text
    async with _db._async_session_factory() as sess:  # type: ignore[union-attr]
        result = await sess.execute(text(sql), params or {})
        return result.fetchall()


# ---------------------------------------------------------------------------
# Shared verification helpers
# ---------------------------------------------------------------------------

async def _verify_job(job_id: uuid.UUID, *, expected_status: str, label: str) -> bool:
    """Verify job lifecycle fields in alg.algorithm_jobs."""
    rows = await _q(
        "SELECT status, progress_percent, completed_at, failed_at "
        "FROM alg.algorithm_jobs WHERE job_id = :jid",
        {"jid": str(job_id)},
    )
    if not rows:
        _fail(label + " [job row missing]", f"job_id={job_id} not found")
        return False
    status, pct, completed_at, failed_at = rows[0]
    if status != expected_status:
        _fail(label + " [status]", f"expected {expected_status!r} got {status!r}")
        return False
    if expected_status == "succeeded" and pct != 100:
        _fail(label + " [progress_percent]", f"expected 100 got {pct}")
        return False
    if expected_status == "succeeded" and completed_at is None:
        _fail(label + " [completed_at]", "completed_at is NULL")
        return False
    if expected_status == "failed" and failed_at is None:
        _fail(label + " [failed_at]", "failed_at is NULL")
        return False
    return True


async def _verify_events(job_id: uuid.UUID, *, required: list[str], label: str) -> bool:
    rows = await _q(
        "SELECT event_type FROM alg.algorithm_events WHERE job_id = :jid ORDER BY created_at",
        {"jid": str(job_id)},
    )
    found = {r[0] for r in rows}
    missing = [e for e in required if e not in found]
    if missing:
        _fail(label + " [events]", f"missing events: {missing} (found: {list(found)})")
        return False
    return True


async def _verify_result_safety(result_id: uuid.UUID, *, label: str) -> bool:
    rows = await _q(
        "SELECT numeric_result_allowed, review_required, confidence_level, "
        "       blocked_actions, limitations "
        "FROM alg.algorithm_results WHERE algorithm_result_id = :rid",
        {"rid": str(result_id)},
    )
    if not rows:
        _fail(label + " [result missing]", f"result_id={result_id}")
        return False
    num_ok, review, conf, blocked, limits = rows[0]
    if num_ok:
        _fail(label + " [numeric_result_allowed]", "must be False")
        return False
    if not review:
        _fail(label + " [review_required]", "must be True")
        return False
    blocked_list = blocked if isinstance(blocked, list) else (json.loads(blocked) if blocked else [])
    if not blocked_list:
        _fail(label + " [blocked_actions]", "must not be empty")
        return False
    return True


async def _verify_artifact_metadata_only(job_id: uuid.UUID, *, label: str) -> bool:
    rows = await _q(
        "SELECT artifact_type, file_name, storage_uri, size_bytes "
        "FROM alg.algorithm_artifacts WHERE job_id = :jid",
        {"jid": str(job_id)},
    )
    if not rows:
        _fail(label + " [no artifacts]", f"job_id={job_id}")
        return False
    for row in rows:
        if row[2] is None:
            _fail(label + " [storage_uri null]", f"artifact {row[0]} has null storage_uri")
            return False
    # Verify no binary columns in the table
    col_rows = await _q(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='alg' AND table_name='algorithm_artifacts' "
        "AND data_type IN ('bytea','binary','blob')"
    )
    if col_rows:
        _fail(label + " [binary column]", f"found: {[r[0] for r in col_rows]}")
        return False
    return True


async def _verify_bundle(job_id: uuid.UUID, *, label: str) -> bool:
    rows = await _q(
        "SELECT bundle_name, manifest_json FROM alg.result_bundles WHERE job_id = :jid",
        {"jid": str(job_id)},
    )
    if not rows:
        _fail(label + " [bundle missing]", f"job_id={job_id}")
        return False
    manifest = rows[0][1]
    if isinstance(manifest, str):
        manifest = json.loads(manifest)
    if not isinstance(manifest, dict) or "algorithm_key" not in manifest:
        _fail(label + " [manifest shape]", f"missing algorithm_key in manifest: {manifest}")
        return False
    return True


async def _verify_failure(job_id: uuid.UUID, *, error_code: str, label: str) -> bool:
    rows = await _q(
        "SELECT status, error_code, error_message, failed_at "
        "FROM alg.algorithm_jobs WHERE job_id = :jid",
        {"jid": str(job_id)},
    )
    if not rows:
        _fail(label + " [job missing]", str(job_id))
        return False
    status, ec, em, fat = rows[0]
    ok = True
    if status != "failed":
        _fail(label + " [status]", f"expected failed got {status!r}"); ok = False
    if ec != error_code:
        _fail(label + " [error_code]", f"expected {error_code!r} got {ec!r}"); ok = False
    if not em:
        _fail(label + " [error_message]", "empty"); ok = False
    if fat is None:
        _fail(label + " [failed_at]", "NULL"); ok = False
    return ok


def _verify_summary_json(path: Path, *, algorithm_key: str, label: str) -> bool:
    """Verify summary.json written to disk is correct shape."""
    if not path.exists():
        _fail(label + " [summary.json missing]", str(path)); return False
    try:
        s = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        _fail(label + " [summary.json parse]", str(e)); return False

    required = [
        "algorithm_key", "result_type", "scope", "summary",
        "numeric_result_allowed", "review_required",
        "blocked_actions", "limitations", "artifacts",
    ]
    missing = [f for f in required if f not in s]
    if missing:
        _fail(label + " [summary.json fields]", f"missing: {missing}"); return False
    if s["algorithm_key"] != algorithm_key:
        _fail(label + " [summary.json algorithm_key]",
              f"expected {algorithm_key!r} got {s['algorithm_key']!r}"); return False
    if s.get("numeric_result_allowed") is not False:
        _fail(label + " [summary.json numeric_result_allowed]", "must be False"); return False
    if s.get("review_required") is not True:
        _fail(label + " [summary.json review_required]", "must be True"); return False
    return True


# ---------------------------------------------------------------------------
# 1. 水稻栽培方案 dry-run
# Mirrors cultivation_algorithm/main.py _run() bypass call pattern.
# ---------------------------------------------------------------------------

async def smoke_cultivation() -> bool:
    label = "cultivation (水稻栽培方案)"
    print(f"\n  -- {label}")
    try:
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

        store = get_alg_store()
        if not store.enabled:
            _fail(label, "AlgStore not enabled"); return False

        task_id = f"cult-smoke-{uuid.uuid4().hex[:8]}"
        report_id = f"20260101_{uuid.uuid4().hex[:6]}"
        policy = SAFETY_POLICIES["rice_cultivation_plan"]

        with tempfile.TemporaryDirectory(prefix="smoke_cult_") as td:
            task_dir = Path(td)
            # Placeholder artifacts (no real PDF generation)
            pdf_path = task_dir / "result_plan.pdf"
            meta_path = task_dir / "result.json"
            pdf_path.write_bytes(b"%PDF-1.4 placeholder\n")   # tiny placeholder
            meta_path.write_text(json.dumps({"report_id": report_id, "plan": {}}), encoding="utf-8")

            # ---- Mirrors _run() in cultivation_algorithm/main.py ----
            job_id = await store.create_alg_job(
                algorithm_key="rice_cultivation_plan",
                caller_system="smoke_service",
                caller_task_id=task_id,
                input_summary={"payload_keys": ["base_info", "fertilizer", "weather"]},
            )
            assert job_id is not None

            await store.update_alg_job(job_id, status="running",
                                       external_task_id=task_id, event_message="Task started")
            await store.update_alg_job(job_id, progress_percent=5)
            await store.add_alg_event(job_id, event_type="progress_updated",
                                      event_message="开始生成方案", event_payload={"progress_percent": 5})
            await store.update_alg_job(job_id, progress_percent=35)
            await store.update_alg_job(job_id, progress_percent=70)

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
            assert result_id is not None

            for art in _artifacts:
                await store.add_alg_artifact(
                    job_id=job_id,
                    algorithm_result_id=result_id,
                    artifact_type=art["type"],
                    file_name=art["file_name"],
                    storage_uri=art["storage_uri"],
                    public_download_path=art.get("public_download_path"),
                    mime_type=art.get("mime_type"),
                    size_bytes=pdf_path.stat().st_size if art["type"] == "report_pdf" else meta_path.stat().st_size,
                    is_primary=art.get("is_primary", False),
                )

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
                job_id=job_id,
                algorithm_result_id=result_id,
                bundle_name=f"rice_cultivation_plan_{task_id}",
                manifest_json=bundle_manifest,
            )

            await store.finalize_alg_job(job_id, result_id=result_id)

            # Write summary.json (same as in _run())
            summary = make_summary_json(
                algorithm_key="rice_cultivation_plan",
                alg_job_id=job_id,
                external_task_id=task_id,
                result_type="cultivation_plan",
                summary={"report_id": report_id},
                artifacts=_artifacts,
            )
            (task_dir / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False), encoding="utf-8"
            )

            # ---- Verify ----
            ok = True
            ok &= await _verify_job(job_id, expected_status="succeeded", label=label)
            ok &= await _verify_events(job_id, required=["submitted", "succeeded"], label=label)
            ok &= await _verify_result_safety(result_id, label=label)
            ok &= await _verify_artifact_metadata_only(job_id, label=label)
            ok &= await _verify_bundle(job_id, label=label)
            ok &= _verify_summary_json(task_dir / "summary.json",
                                       algorithm_key="rice_cultivation_plan", label=label)

            if ok:
                _pass(label, f"job_id={job_id}")
            return ok
    except Exception as e:
        import traceback
        _fail(label, f"{e}\n{traceback.format_exc()}")
        return False


# ---------------------------------------------------------------------------
# 2. RGB 影像施肥处方 dry-run
# Mirrors rgb_fertilizer/web_app.py _sync_progress_from_tmp_dir bypass pattern.
# The RGB service stores alg_job_id in _alg_job_registry at submission time,
# then calls bypass_complete_job when the progress file indicates success.
# ---------------------------------------------------------------------------

async def smoke_rgb() -> bool:
    label = "rgb_fertilizer (RGB影像施肥处方)"
    print(f"\n  -- {label}")
    try:
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

        store = get_alg_store()
        if not store.enabled:
            _fail(label, "AlgStore not enabled"); return False

        task_id = f"rgb-smoke-{uuid.uuid4().hex[:8]}"
        policy = SAFETY_POLICIES["rgb_fertilizer_prescription"]

        with tempfile.TemporaryDirectory(prefix="smoke_rgb_") as td:
            out_dir = Path(td)
            # Placeholder output artifacts (no real GeoTIFF processing)
            project_zip = out_dir / "project_all.zip"
            project_zip.write_bytes(b"PK placeholder zip")

            # ---- Mirrors rgb web_app.py: bypass at /start_prescription time ----
            # In the real service: _alg_job_registry[task_id] = bypass_create_job(...)
            job_id = await store.create_alg_job(
                algorithm_key="rgb_fertilizer_prescription",
                caller_system="smoke_service",
                caller_task_id=task_id,
                input_summary={"mode": "single_upload"},
            )
            assert job_id is not None

            # ---- Mirrors _sync_progress_from_tmp_dir() completion path ----
            await store.update_alg_job(job_id, status="running",
                                       external_task_id=task_id, event_message="Task started")
            await store.update_alg_job(job_id, progress_percent=50)
            await store.add_alg_event(job_id, event_type="progress_updated",
                                      event_message="50%", event_payload={"progress_percent": 50})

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
                result_scope={},
            )
            assert result_id is not None

            for art in _artifacts:
                await store.add_alg_artifact(
                    job_id=job_id, algorithm_result_id=result_id,
                    artifact_type=art["type"], file_name=art["file_name"],
                    storage_uri=art["storage_uri"],
                    public_download_path=art.get("public_download_path"),
                    mime_type=art.get("mime_type"),
                    size_bytes=project_zip.stat().st_size,
                    is_primary=art.get("is_primary", False),
                )

            bundle_manifest = {
                "algorithm_key": "rgb_fertilizer_prescription",
                "result_type": "prescription_map",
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
                bundle_name=f"rgb_fertilizer_prescription_{task_id}",
                manifest_json=bundle_manifest,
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
            (out_dir / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False), encoding="utf-8"
            )

            ok = True
            ok &= await _verify_job(job_id, expected_status="succeeded", label=label)
            ok &= await _verify_events(job_id, required=["submitted", "succeeded"], label=label)
            ok &= await _verify_result_safety(result_id, label=label)
            ok &= await _verify_artifact_metadata_only(job_id, label=label)
            ok &= await _verify_bundle(job_id, label=label)
            ok &= _verify_summary_json(out_dir / "summary.json",
                                       algorithm_key="rgb_fertilizer_prescription", label=label)
            if ok:
                _pass(label, f"job_id={job_id}")
            return ok
    except Exception as e:
        import traceback
        _fail(label, f"{e}\n{traceback.format_exc()}")
        return False


# ---------------------------------------------------------------------------
# 3. 无人机多光谱施肥处方 dry-run
# Mirrors uav_multispectral_fertilizer/tasks.py run_task_generate_prescription().
# ---------------------------------------------------------------------------

async def smoke_uav() -> bool:
    label = "uav_multispectral (无人机多光谱施肥处方)"
    print(f"\n  -- {label}")
    try:
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

        store = get_alg_store()
        if not store.enabled:
            _fail(label, "AlgStore not enabled"); return False

        task_id = f"uav-smoke-{uuid.uuid4().hex[:8]}"
        policy = SAFETY_POLICIES["uav_multispectral_fertilizer_prescription"]

        with tempfile.TemporaryDirectory(prefix="smoke_uav_") as td:
            out_dir = Path(td)
            # Placeholder output files (no real multispectral processing)
            project_zip = out_dir / "project_all.zip"
            rasters_zip = out_dir / "rasters_all.zip"
            report_pdf = out_dir / "analysis_report.pdf"
            project_zip.write_bytes(b"PK project placeholder")
            rasters_zip.write_bytes(b"PK rasters placeholder")
            report_pdf.write_bytes(b"%PDF-1.4 placeholder")

            # ---- Mirrors run_task_generate_prescription() ----
            job_id = await store.create_alg_job(
                algorithm_key="uav_multispectral_fertilizer_prescription",
                caller_system="smoke_service",
                caller_task_id=task_id,
                input_summary={"image_path": "test_5band.tif"},
            )
            assert job_id is not None

            await store.update_alg_job(job_id, status="running",
                                       external_task_id=task_id, event_message="Task started")
            # Progress callbacks at 92%, 96%, 99% (mirrors tasks.py cb() calls)
            for pct, msg in [(92, "渲染高级农田长势分析报告"),
                             (96, "压缩全部产物及处方图"),
                             (99, "生成高清栅格打包")]:
                await store.update_alg_job(job_id, progress_percent=pct)
                await store.add_alg_event(job_id, event_type="progress_updated",
                                          event_message=msg, event_payload={"progress_percent": pct})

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
            assert result_id is not None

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

            bundle_manifest = {
                "algorithm_key": "uav_multispectral_fertilizer_prescription",
                "result_type": "prescription_map",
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
                bundle_name=f"uav_multispectral_fertilizer_prescription_{task_id}",
                manifest_json=bundle_manifest,
            )
            await store.finalize_alg_job(job_id, result_id=result_id)

            summary = make_summary_json(
                algorithm_key="uav_multispectral_fertilizer_prescription",
                alg_job_id=job_id,
                external_task_id=task_id,
                result_type="prescription_map",
                summary=result_summary,
                artifacts=_artifacts,
            )
            (out_dir / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False), encoding="utf-8"
            )

            ok = True
            ok &= await _verify_job(job_id, expected_status="succeeded", label=label)
            ok &= await _verify_events(job_id, required=["submitted", "succeeded"], label=label)
            ok &= await _verify_result_safety(result_id, label=label)
            ok &= await _verify_artifact_metadata_only(job_id, label=label)
            ok &= await _verify_bundle(job_id, label=label)
            ok &= _verify_summary_json(out_dir / "summary.json",
                                       algorithm_key="uav_multispectral_fertilizer_prescription",
                                       label=label)
            if ok:
                _pass(label, f"job_id={job_id}")
            return ok
    except Exception as e:
        import traceback
        _fail(label, f"{e}\n{traceback.format_exc()}")
        return False


# ---------------------------------------------------------------------------
# 4. 卫星遥感施肥处方 dry-run
# Mirrors satellite_fertilizer/tasks.py run_task_generate_prescription().
# ---------------------------------------------------------------------------

async def smoke_satellite() -> bool:
    label = "satellite_fertilizer (卫星遥感施肥处方)"
    print(f"\n  -- {label}")
    try:
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

        store = get_alg_store()
        if not store.enabled:
            _fail(label, "AlgStore not enabled"); return False

        task_id = f"sat-smoke-{uuid.uuid4().hex[:8]}"
        policy = SAFETY_POLICIES["satellite_fertilizer_prescription"]

        with tempfile.TemporaryDirectory(prefix="smoke_sat_") as td:
            out_dir = Path(td)
            output_tif = out_dir / f"RX_{task_id}.tif"
            zip_file = out_dir / f"RX_{task_id}_prescription.zip"
            output_tif.write_bytes(b"\x00" * 256)      # placeholder raster
            zip_file.write_bytes(b"PK prescription zip")

            # ---- Mirrors satellite_fertilizer/tasks.py ----
            job_id = await store.create_alg_job(
                algorithm_key="satellite_fertilizer_prescription",
                caller_system="smoke_service",
                caller_task_id=task_id,
                input_summary={"image_path": "sentinel2_patch.tif"},
            )
            assert job_id is not None

            await store.update_alg_job(job_id, status="running",
                                       external_task_id=task_id, event_message="Task started")
            for pct, msg in [(8, "统一处方内核初始化"),
                             (22, "RE/NIR 波段识别与处方计算"),
                             (100, "统一处方内核完成")]:
                await store.update_alg_job(job_id, progress_percent=pct)
                await store.add_alg_event(job_id, event_type="progress_updated",
                                          event_message=msg, event_payload={"progress_percent": pct})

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
            assert result_id is not None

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

            bundle_manifest = {
                "algorithm_key": "satellite_fertilizer_prescription",
                "result_type": "satellite_prescription",
                "numeric_result_allowed": False,
                "review_required": True,
                "blocked_actions": policy["blocked_actions"],
                "limitations": policy["limitations"],
                "output_mode": "quantitative",
                "artifacts": [{"type": a["type"], "file_name": a["file_name"],
                               "public_download_path": a.get("public_download_path"),
                               "mime_type": a.get("mime_type"),
                               "is_primary": a.get("is_primary", False)} for a in _artifacts],
            }
            await store.create_alg_bundle(
                job_id=job_id, algorithm_result_id=result_id,
                bundle_name=f"satellite_fertilizer_prescription_{task_id}",
                manifest_json=bundle_manifest,
            )
            await store.finalize_alg_job(job_id, result_id=result_id)

            summary = make_summary_json(
                algorithm_key="satellite_fertilizer_prescription",
                alg_job_id=job_id,
                external_task_id=task_id,
                result_type="satellite_prescription",
                output_mode="quantitative",
                summary=result_summary,
                artifacts=_artifacts,
            )
            (out_dir / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False), encoding="utf-8"
            )

            ok = True
            ok &= await _verify_job(job_id, expected_status="succeeded", label=label)
            ok &= await _verify_events(job_id, required=["submitted", "succeeded"], label=label)
            ok &= await _verify_result_safety(result_id, label=label)
            ok &= await _verify_artifact_metadata_only(job_id, label=label)
            ok &= await _verify_bundle(job_id, label=label)
            ok &= _verify_summary_json(out_dir / "summary.json",
                                       algorithm_key="satellite_fertilizer_prescription",
                                       label=label)
            if ok:
                _pass(label, f"job_id={job_id}")
            return ok
    except Exception as e:
        import traceback
        _fail(label, f"{e}\n{traceback.format_exc()}")
        return False


# ---------------------------------------------------------------------------
# 5. 水稻生育期预测 dry-run (sync — single-shot lifecycle via bypass_log_phenology_prediction)
# Mirrors rice_phenology_algorithm/main.py predict() bypass call pattern.
# ---------------------------------------------------------------------------

async def smoke_phenology() -> bool:
    label = "rice_phenology_prediction (水稻生育期预测)"
    print(f"\n  -- {label}")
    try:
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import bypass_log_phenology_prediction, SAFETY_POLICIES

        store = get_alg_store()
        if not store.enabled:
            _fail(label, "AlgStore not enabled"); return False

        policy = SAFETY_POLICIES["rice_phenology_prediction"]

        phenology_dates = {
            "sowing":        "2024-06-15",
            "emergence":     "2024-06-22",
            "transplanting": None,
            "tillering":     "2024-07-10",
            "jointing":      "2024-08-01",
            "booting":       "2024-08-12",
            "heading":       "2024-08-20",
            "flowering":     "2024-08-25",
            "filling":       "2024-09-01",
            "maturity":      "2024-10-05",
        }

        # Snapshot time before the call so we can find the exact new row regardless
        # of how many prior phenology rows already exist in the DB.
        from datetime import datetime, timezone
        ts_before = datetime.now(timezone.utc)

        # ---- Mirrors main.py predict() — fire-and-forget ----
        bypass_log_phenology_prediction(
            caller_task_id="smoke-phenology-test",
            sowing_date="2024-06-15",
            region="江苏宜兴",
            rice_type="direct_seeded",
            parameter_status="needs_parameter_confirmation",
            phenology_dates=phenology_dates,
            elapsed_ms=42,
            warnings=["品种参数来源未经专家确认，结果仅供参考，不能直接用于生产决策"],
        )

        # Give the fire-and-forget coroutine time to complete
        import asyncio as _asyncio
        await _asyncio.sleep(0.5)

        new_rows = await _q(
            "SELECT job_id FROM alg.algorithm_jobs "
            "WHERE algorithm_key='rice_phenology_prediction' AND created_at >= :ts "
            "ORDER BY created_at DESC LIMIT 5",
            {"ts": ts_before},
        )

        if not new_rows:
            _fail(label + " [job row]", "no new phenology job row created after bypass call")
            return False

        job_id = uuid.UUID(str(new_rows[0][0]))

        ok = True
        ok &= await _verify_job(job_id, expected_status="succeeded", label=label)
        ok &= await _verify_events(job_id, required=["submitted", "succeeded"], label=label)

        # Verify result safety fields
        result_rows = await _q(
            "SELECT algorithm_result_id FROM alg.algorithm_results WHERE job_id=:jid",
            {"jid": str(job_id)},
        )
        if not result_rows:
            _fail(label + " [result missing]", str(job_id)); return False
        result_id = uuid.UUID(str(result_rows[0][0]))
        ok &= await _verify_result_safety(result_id, label=label)

        # Verify bundle
        ok &= await _verify_bundle(job_id, label=label)

        # Phenology has no artifacts (sync, no output files)
        art_rows = await _q(
            "SELECT COUNT(*) FROM alg.algorithm_artifacts WHERE job_id=:jid",
            {"jid": str(job_id)},
        )
        if art_rows[0][0] != 0:
            _fail(label + " [artifacts]", f"expected 0 artifacts, got {art_rows[0][0]}")
            ok = False

        if ok:
            _pass(label, f"job_id={job_id}")
        return ok
    except Exception as e:
        import traceback
        _fail(label, f"{e}\n{traceback.format_exc()}")
        return False


# ---------------------------------------------------------------------------
# 6. Failure paths (one per service pattern)
# ---------------------------------------------------------------------------

async def smoke_failure_paths() -> bool:
    label_base = "failure_path"
    try:
        from algorithm_runtime.runtime_store import get_alg_store

        store = get_alg_store()
        if not store.enabled:
            _fail(label_base, "AlgStore not enabled"); return False

        cases = [
            ("rice_cultivation_plan",                     "PDF_GENERATION_FAILED", "PDF generation failed: output file missing or empty"),
            ("rgb_fertilizer_prescription",               "TASK_FAILED",           "Image decode failed: unsupported channel count"),
            ("uav_multispectral_fertilizer_prescription", "TASK_CRASHED",          "Out of memory during multispectral processing"),
            ("satellite_fertilizer_prescription",         "TASK_CRASHED",          "No valid RE/NIR bands found in satellite image"),
        ]

        all_ok = True
        for alg_key, error_code, error_msg in cases:
            label = f"failure_path [{alg_key.split('_')[0]}]"
            task_id = f"fail-{uuid.uuid4().hex[:8]}"

            job_id = await store.create_alg_job(
                algorithm_key=alg_key,
                caller_system="smoke_service",
                caller_task_id=task_id,
            )
            assert job_id is not None

            await store.update_alg_job(job_id, status="running",
                                       external_task_id=task_id, event_message="Task started")
            await store.update_alg_job(
                job_id,
                status="failed",
                error_code=error_code,
                error_message=error_msg,
                error_detail={"service": alg_key, "smoke": True},
            )
            await store.add_alg_event(
                job_id,
                event_type="job_failed",
                event_message=error_msg,
                event_payload={"error_code": error_code},
            )

            ok = await _verify_failure(job_id, error_code=error_code, label=label)
            # Check job_failed event
            rows = await _q(
                "SELECT event_type FROM alg.algorithm_events "
                "WHERE job_id=:jid AND event_type='job_failed'",
                {"jid": str(job_id)},
            )
            if not rows:
                _fail(label + " [job_failed event]", "missing"); ok = False

            if ok:
                _pass(label, f"job_id={job_id}")
            all_ok &= ok

        return all_ok
    except Exception as e:
        import traceback
        _fail(label_base, f"{e}\n{traceback.format_exc()}")
        return False


# ---------------------------------------------------------------------------
# 6. No-op when RICE_ALGORITHMS_DATABASE_URL is unset
# ---------------------------------------------------------------------------

def smoke_noop() -> bool:
    label = "noop (RICE_ALGORITHMS_DATABASE_URL unset)"
    try:
        saved = os.environ.pop("RICE_ALGORITHMS_DATABASE_URL", None)
        _reset_singletons()

        from algorithm_runtime.alg_bypass import (
            bypass_create_job, bypass_start_job, bypass_progress,
            bypass_complete_job, bypass_fail_job, make_summary_json,
        )

        # Cultivation pattern
        r = bypass_create_job(algorithm_key="rice_cultivation_plan",
                              caller_task_id="noop-cult", input_summary={"payload_keys": []})
        assert r is None, f"Expected None, got {r}"
        bypass_start_job(r)
        bypass_progress(r, progress_percent=35)
        bypass_complete_job(r, algorithm_key="rice_cultivation_plan", task_id="noop-cult",
                            artifacts=[{"type": "report_pdf", "file_name": "x.pdf",
                                        "storage_uri": "/tmp/x.pdf", "mime_type": "application/pdf"}])
        bypass_fail_job(r, error_message="test", error_code="HTTP_EXCEPTION")

        # RGB pattern
        r = bypass_create_job(algorithm_key="rgb_fertilizer_prescription",
                              caller_task_id="noop-rgb", input_summary={"mode": "single_upload"})
        assert r is None
        bypass_complete_job(r, algorithm_key="rgb_fertilizer_prescription", task_id="noop-rgb")
        bypass_fail_job(r, error_message="test", error_code="TASK_FAILED")

        # UAV pattern
        r = bypass_create_job(algorithm_key="uav_multispectral_fertilizer_prescription",
                              caller_task_id="noop-uav")
        assert r is None
        bypass_complete_job(r, algorithm_key="uav_multispectral_fertilizer_prescription",
                            task_id="noop-uav")
        bypass_fail_job(r, error_message="OOM", error_code="TASK_CRASHED")

        # Satellite pattern
        r = bypass_create_job(algorithm_key="satellite_fertilizer_prescription",
                              caller_task_id="noop-sat")
        assert r is None
        bypass_complete_job(r, algorithm_key="satellite_fertilizer_prescription", task_id="noop-sat",
                            output_mode="quantitative")
        bypass_fail_job(r, error_message="no valid bands", error_code="TASK_CRASHED")

        # make_summary_json must still work and return correct shape
        for alg_key in ("rice_cultivation_plan", "rgb_fertilizer_prescription",
                         "uav_multispectral_fertilizer_prescription",
                         "satellite_fertilizer_prescription"):
            s = make_summary_json(algorithm_key=alg_key, alg_job_id=None, external_task_id="noop")
            assert s.get("numeric_result_allowed") is False
            assert s.get("review_required") is True
            assert isinstance(s.get("blocked_actions"), list)

        _pass(label)
        return True
    except Exception as e:
        import traceback
        _fail(label, f"{e}\n{traceback.format_exc()}")
        return False
    finally:
        if saved:
            os.environ["RICE_ALGORITHMS_DATABASE_URL"] = saved
        _reset_singletons()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def _main():
    import algorithm_runtime.db as _db

    _section("Setup: DB connectivity + schema")

    _reset_singletons()
    available = _init_db(_DB_URL)
    if not available:
        _fail("DB init", "engine init failed — check URL and driver install")
        return

    try:
        await _setup_db()
        _pass("DB init + create_alg_tables + seed")
    except Exception as e:
        _fail("DB setup", str(e))
        return

    _section("1. 水稻栽培方案 service-level dry-run")
    await smoke_cultivation()

    _section("2. RGB 影像施肥处方 service-level dry-run")
    await smoke_rgb()

    _section("3. 无人机多光谱施肥处方 service-level dry-run")
    await smoke_uav()

    _section("4. 卫星遥感施肥处方 service-level dry-run")
    await smoke_satellite()

    _section("5. 水稻生育期预测 sync service dry-run")
    await smoke_phenology()

    _section("6. Failure paths (one pattern per async service)")
    await smoke_failure_paths()

    _section("7. No-op when RICE_ALGORITHMS_DATABASE_URL is unset")
    smoke_noop()
    # Restore DB for cleanup
    _reset_singletons()
    _init_db(_DB_URL)


def main():
    if sys.platform == "win32":
        loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
        asyncio.set_event_loop(loop)
    else:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    try:
        loop.run_until_complete(_main())
    finally:
        loop.close()

    print("\n" + "=" * 64)
    print("  SERVICE-LEVEL SMOKE SUMMARY")
    print("=" * 64)
    passed = sum(1 for _, ok, _ in _results if ok)
    failed_list = [(l, r) for l, ok, r in _results if not ok]
    print(f"  {passed}/{len(_results)} checks passed")
    if failed_list:
        print(f"\n  Failed checks ({len(failed_list)}):")
        for lbl, reason in failed_list:
            print(f"    FAIL {lbl}: {reason[:120]}")
    print()
    sys.exit(0 if not failed_list else 1)


if __name__ == "__main__":
    main()
