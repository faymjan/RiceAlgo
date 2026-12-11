#!/usr/bin/env python
"""Standalone PostgreSQL runtime smoke test for rice-algorithms algorithm_runtime.

Verifies:
  1. PostgreSQL reachable and alg schema can be created
  2. All 11 alg.* tables created (migration idempotent)
  3. alg.algorithm_services seed rows present
  4. Required indexes/constraints exist
  5. Four async algorithm job lifecycle: create → start → progress → complete
  6. Failure path: create → start → fail → error fields written
  7. Result bundle manifest falls into DB (not filesystem)
  8. Artifact: only metadata stored (storage_uri + size_bytes), no binary column
  9. summary.json can be generated and is JSON-serializable
 10. RICE_ALGORITHMS_DATABASE_URL unset → all bypass calls are no-ops

Usage:
    # Default test DB (postgres/123456 on localhost):
    python scripts/smoke_postgres_runtime.py

    # Custom DB URL:
    RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://user:pass@host:5432/dbname" \\
        python scripts/smoke_postgres_runtime.py

Requires: sqlalchemy>=2.0, asyncpg>=0.29 or psycopg[binary]>=3.1
"""
from __future__ import annotations

import asyncio
import json
import os
import selectors
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_DB_URL = os.environ.get("RICE_ALGORITHMS_DATABASE_URL", "").strip()
if not _DB_URL:
    _DB_URL = "postgresql+asyncpg://postgres:123456@127.0.0.1:5432/rice_algorithms_runtime_test"

# Always test against a _test database, never against a production db name.
if not any(x in _DB_URL for x in ("_test", "_dev", "test_", "dev_", "localhost", "127.0.0.1")):
    print("WARN: RICE_ALGORITHMS_DATABASE_URL does not look like a test database URL.")
    print(f"      URL = {_DB_URL}")
    print("      Aborting to avoid touching a production database.")
    sys.exit(1)

_SEED_SERVICES = [
    ("rice_cultivation_plan",                     "水稻栽培方案",        "cultivation-algorithm",        "async"),
    ("rgb_fertilizer_prescription",               "RGB影像施肥处方",     "rgb-fertilizer",               "async"),
    ("uav_multispectral_fertilizer_prescription", "无人机多光谱施肥处方", "uav-multispectral-fertilizer", "async"),
    ("satellite_fertilizer_prescription",         "卫星遥感施肥处方",    "satellite-fertilizer",         "async"),
    ("rice_phenology_prediction",                 "水稻生育期预测",      "rice-phenology-algorithm",     "sync"),
]

_REQUIRED_TABLES = [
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

# ---------------------------------------------------------------------------
# Simple pass/fail tracker
# ---------------------------------------------------------------------------

_results: list[tuple[str, bool, str]] = []


def _pass(label: str, note: str = "") -> None:
    _results.append((label, True, note))
    print(f"  PASS  {label}" + (f"  [{note}]" if note else ""))


def _fail(label: str, reason: str) -> None:
    _results.append((label, False, reason))
    print(f"  FAIL  {label}  — {reason}")


def _section(title: str) -> None:
    print(f"\n{'='*60}")
    print(f"  {title}")
    print("=" * 60)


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


def _init_with_url(url: str):
    import algorithm_runtime.db as _db
    os.environ["RICE_ALGORITHMS_DATABASE_URL"] = url
    _db._init_engine()
    return _db._db_available


async def _create_schema_and_tables():
    import algorithm_runtime.db as _db
    await _db.create_alg_tables()


async def _seed_services(session_factory):
    from sqlalchemy import text
    async with session_factory() as sess:
        async with sess.begin():
            vals = ", ".join(
                f"('{k}', '{dn}', '{sn}', '{em}')"
                for k, dn, sn, em in _SEED_SERVICES
            )
            await sess.execute(text(f"""
                INSERT INTO alg.algorithm_services
                    (algorithm_key, display_name, service_name, execution_mode)
                VALUES {vals}
                ON CONFLICT (algorithm_key) DO NOTHING
            """))


async def _query_async(session_factory, sql: str, params=None):
    from sqlalchemy import text
    async with session_factory() as sess:
        result = await sess.execute(text(sql), params or {})
        return result.fetchall()


# ---------------------------------------------------------------------------
# Smoke checks
# ---------------------------------------------------------------------------

async def check_connectivity(session_factory) -> bool:
    try:
        rows = await _query_async(session_factory, "SELECT 1")
        assert rows[0][0] == 1
        return True
    except Exception as e:
        _fail("1. PostgreSQL connectivity", str(e))
        return False


async def check_migration(session_factory) -> bool:
    try:
        await _create_schema_and_tables()
        await _seed_services(session_factory)
        _pass("2. create_alg_tables() + seed algorithm_services")
        return True
    except Exception as e:
        _fail("2. create_alg_tables() + seed algorithm_services", str(e))
        return False


async def check_tables_exist(session_factory) -> bool:
    try:
        rows = await _query_async(
            session_factory,
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='alg' ORDER BY table_name",
        )
        found = {r[0] for r in rows}
        missing = [t for t in _REQUIRED_TABLES if t not in found]
        if missing:
            _fail("3. Required tables exist", f"missing: {missing}")
            return False
        _pass("3. Required tables exist", f"all {len(_REQUIRED_TABLES)} tables present")
        return True
    except Exception as e:
        _fail("3. Required tables exist", str(e))
        return False


async def check_seed_rows(session_factory) -> bool:
    try:
        rows = await _query_async(
            session_factory,
            "SELECT algorithm_key FROM alg.algorithm_services ORDER BY algorithm_key",
        )
        found = {r[0] for r in rows}
        missing = [k for k, *_ in _SEED_SERVICES if k not in found]
        if missing:
            _fail("4. algorithm_services seed rows", f"missing keys: {missing}")
            return False
        _pass("4. algorithm_services seed rows", f"{len(found)} services registered")
        return True
    except Exception as e:
        _fail("4. algorithm_services seed rows", str(e))
        return False


async def check_indexes(session_factory) -> bool:
    try:
        rows = await _query_async(
            session_factory,
            "SELECT tablename, indexname FROM pg_indexes WHERE schemaname='alg'",
        )
        idx = {(r[0], r[1]) for r in rows}
        checks = [
            ("algorithm_jobs", "status"),
            ("algorithm_jobs", "algorithm_key"),
            ("algorithm_jobs", "created_at"),
            ("algorithm_results", "job_id"),
            ("algorithm_artifacts", "job_id"),
            ("algorithm_events", "job_created"),
            ("result_bundles", "job_id"),
        ]
        missing = []
        for tbl, col in checks:
            if not any(tbl == t and col in n for t, n in idx):
                missing.append(f"{tbl}.{col}")
        if missing:
            _fail("5. Indexes on alg.* tables", f"missing index hints: {missing}")
            return False
        _pass("5. Indexes on alg.* tables", f"{len(idx)} indexes found")
        return True
    except Exception as e:
        _fail("5. Indexes on alg.* tables", str(e))
        return False


async def check_no_binary_columns(session_factory) -> bool:
    try:
        rows = await _query_async(
            session_factory,
            "SELECT table_name, column_name, data_type "
            "FROM information_schema.columns "
            "WHERE table_schema='alg' AND data_type IN ('bytea','binary','blob')",
        )
        if rows:
            _fail("6. No binary columns in alg.* tables",
                  f"found binary columns: {[(r[0], r[1]) for r in rows]}")
            return False
        _pass("6. No binary columns in alg.* tables")
        return True
    except Exception as e:
        _fail("6. No binary columns in alg.* tables", str(e))
        return False


async def run_algorithm_lifecycle_smoke(alg_key: str, result_type: str, label: str) -> bool:
    try:
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime.alg_bypass import SAFETY_POLICIES

        store = get_alg_store()
        if not store.enabled:
            _fail(label, "AlgStore not enabled — DB not connected")
            return False

        policy = SAFETY_POLICIES[alg_key]
        task_id = f"smoke-{uuid.uuid4().hex[:8]}"

        # create
        job_id = await store.create_alg_job(
            algorithm_key=alg_key,
            caller_system="smoke_script",
            caller_task_id=task_id,
            input_summary={"smoke": True, "algorithm_key": alg_key},
        )
        assert job_id is not None, "create_alg_job returned None"

        # start
        await store.update_alg_job(job_id, status="running", external_task_id=task_id,
                                   event_message="Task started")

        # progress
        await store.update_alg_job(job_id, progress_percent=50)
        await store.add_alg_event(job_id, event_type="progress_updated",
                                  event_message="50%", event_payload={"progress_percent": 50})

        # create result
        result_id = await store.create_alg_result(
            job_id=job_id,
            algorithm_key=alg_key,
            result_type=result_type,
            result_summary_json={"task_id": task_id, "smoke": True},
            numeric_result_allowed=policy["numeric_result_allowed"],
            review_required=policy["review_required"],
            confidence_level=policy["confidence_level"],
            blocked_actions=policy["blocked_actions"],
            limitations=policy["limitations"],
        )
        assert result_id is not None, "create_alg_result returned None"

        # add artifact (metadata only — no file)
        artifact_id = await store.add_alg_artifact(
            job_id=job_id,
            algorithm_result_id=result_id,
            artifact_type="prescription_map" if "prescription" in alg_key else "report_pdf",
            file_name=f"result_{task_id}.tif",
            storage_uri=f"/data/tasks/{task_id}/result.tif",
            public_download_path=f"/api/download/{task_id}",
            mime_type="image/tiff",
            size_bytes=1024 * 512,
            is_primary=True,
        )
        assert artifact_id is not None, "add_alg_artifact returned None"

        # create result bundle
        bundle_id = await store.create_alg_bundle(
            job_id=job_id,
            algorithm_result_id=result_id,
            bundle_name=f"{alg_key}_{task_id}",
            manifest_json={
                "algorithm_key": alg_key,
                "result_type": result_type,
                "numeric_result_allowed": False,
                "review_required": True,
                "blocked_actions": policy["blocked_actions"],
            },
        )
        assert bundle_id is not None, "create_alg_bundle returned None"

        # finalize
        await store.finalize_alg_job(job_id, result_id=result_id)

        # verify final state via session
        from algorithm_runtime import db as _db
        rows = await _query_async(
            _db._async_session_factory,
            "SELECT status, progress_percent, completed_at FROM alg.algorithm_jobs "
            "WHERE job_id=:jid",
            {"jid": str(job_id)},
        )
        assert rows[0][0] == "succeeded", f"Expected succeeded, got {rows[0][0]}"
        assert rows[0][1] == 100, f"progress_percent should be 100, got {rows[0][1]}"
        assert rows[0][2] is not None, "completed_at should be set"

        # verify safety fields
        rows = await _query_async(
            _db._async_session_factory,
            "SELECT numeric_result_allowed, review_required, confidence_level "
            "FROM alg.algorithm_results WHERE algorithm_result_id=:rid",
            {"rid": str(result_id)},
        )
        assert rows[0][0] is False, "numeric_result_allowed must be False"
        assert rows[0][1] is True, "review_required must be True"

        # verify events audit trail
        rows = await _query_async(
            _db._async_session_factory,
            "SELECT event_type FROM alg.algorithm_events "
            "WHERE job_id=:jid ORDER BY created_at",
            {"jid": str(job_id)},
        )
        event_types = [r[0] for r in rows]
        assert "submitted" in event_types, "submitted event missing"
        assert "succeeded" in event_types, "succeeded event missing"

        _pass(label, f"job_id={job_id}")
        return True
    except Exception as e:
        _fail(label, str(e))
        return False


async def run_failure_path_smoke() -> bool:
    label = "12. Failure path: write failed + error_message"
    try:
        from algorithm_runtime.runtime_store import get_alg_store
        from algorithm_runtime import db as _db

        store = get_alg_store()
        task_id = f"fail-{uuid.uuid4().hex[:8]}"

        job_id = await store.create_alg_job(
            algorithm_key="rgb_fertilizer_prescription",
            caller_task_id=task_id,
        )
        assert job_id is not None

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
            event_message="Image decode failed",
            event_payload={"error_code": "TASK_CRASHED"},
        )

        rows = await _query_async(
            _db._async_session_factory,
            "SELECT status, error_code, error_message, failed_at "
            "FROM alg.algorithm_jobs WHERE job_id=:jid",
            {"jid": str(job_id)},
        )
        assert rows[0][0] == "failed", f"Expected failed, got {rows[0][0]}"
        assert rows[0][1] == "TASK_CRASHED"
        assert "unsupported band count" in rows[0][2]
        assert rows[0][3] is not None, "failed_at must be set"

        rows = await _query_async(
            _db._async_session_factory,
            "SELECT event_type FROM alg.algorithm_events "
            "WHERE job_id=:jid AND event_type='job_failed'",
            {"jid": str(job_id)},
        )
        assert len(rows) == 1, "job_failed event missing"

        _pass(label, f"job_id={job_id}")
        return True
    except Exception as e:
        _fail(label, str(e))
        return False


async def check_summary_json() -> bool:
    label = "13. summary.json generation and serialization"
    try:
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

        for alg_key in SAFETY_POLICIES:
            s = make_summary_json(
                algorithm_key=alg_key,
                alg_job_id=uuid.uuid4(),
                external_task_id=f"smoke-{uuid.uuid4().hex[:6]}",
                summary={"report_id": "20260101_test"},
                artifacts=[
                    {"type": "report_pdf", "file_name": "result.pdf",
                     "public_download_path": "/api/download/result.pdf",
                     "mime_type": "application/pdf", "is_primary": True}
                ],
            )
            # Must contain all required safety fields
            for field in ("algorithm_key", "numeric_result_allowed", "review_required",
                          "blocked_actions", "limitations", "artifacts"):
                assert field in s, f"{alg_key}: missing '{field}' in summary_json"
            assert s["numeric_result_allowed"] is False
            assert s["review_required"] is True
            # Must be JSON-serializable
            dumped = json.dumps(s, ensure_ascii=False)
            reloaded = json.loads(dumped)
            assert reloaded["algorithm_key"] == alg_key

        _pass(label, f"validated {len(SAFETY_POLICIES)} algorithm keys")
        return True
    except Exception as e:
        _fail(label, str(e))
        return False


def check_noop_without_db_url() -> bool:
    label = "14. No-op when RICE_ALGORITHMS_DATABASE_URL is unset"
    try:
        saved = os.environ.pop("RICE_ALGORITHMS_DATABASE_URL", None)
        _reset_singletons()

        from algorithm_runtime.alg_bypass import (
            bypass_create_job, bypass_start_job, bypass_progress,
            bypass_complete_job, bypass_fail_job,
        )

        result = bypass_create_job(
            algorithm_key="rice_cultivation_plan",
            caller_task_id="noop-test",
            input_summary={"test": True},
        )
        assert result is None, f"Expected None when DB unset, got {result}"

        bypass_start_job(result)
        bypass_progress(result, progress_percent=50)
        bypass_complete_job(result, algorithm_key="rice_cultivation_plan",
                            task_id="noop-test")
        bypass_fail_job(result, error_message="noop", error_code="NOOP")

        from algorithm_runtime.runtime_store import get_alg_store
        store = get_alg_store()
        assert not store.enabled, "AlgStore must be disabled when DB URL is unset"

        _pass(label)
        return True
    except Exception as e:
        _fail(label, str(e))
        return False
    finally:
        if saved:
            os.environ["RICE_ALGORITHMS_DATABASE_URL"] = saved
        _reset_singletons()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def _main_async():
    import algorithm_runtime.db as _db

    _section("0. Environment")
    print(f"  RICE_ALGORITHMS_DATABASE_URL = {_DB_URL}")

    _section("1-6. Schema & connectivity checks")

    # Init engine
    _reset_singletons()
    available = _init_with_url(_DB_URL)

    if not available:
        _fail("1. PostgreSQL connectivity", "DB engine init failed — check URL and driver installation")
        _fail("2-6. All remaining DB checks", "skipped — DB unavailable")
        return

    session_factory = _db._async_session_factory
    if not await check_connectivity(session_factory):
        return

    _pass("1. PostgreSQL connectivity")

    await check_migration(session_factory)
    await check_tables_exist(session_factory)
    await check_seed_rows(session_factory)
    await check_indexes(session_factory)
    await check_no_binary_columns(session_factory)

    _section("7-11. Four async algorithm lifecycle smoke")

    alg_cases = [
        ("rice_cultivation_plan",                     "cultivation_plan",       "7.  水稻栽培方案 lifecycle"),
        ("rgb_fertilizer_prescription",               "prescription_map",       "8.  RGB施肥处方 lifecycle"),
        ("uav_multispectral_fertilizer_prescription", "prescription_map",       "9.  无人机多光谱施肥处方 lifecycle"),
        ("satellite_fertilizer_prescription",         "satellite_prescription", "10. 卫星遥感施肥处方 lifecycle"),
    ]
    for alg_key, result_type, label in alg_cases:
        await run_algorithm_lifecycle_smoke(alg_key, result_type, label)

    _section("12-13. Failure path & summary.json")

    await run_failure_path_smoke()
    await check_summary_json()

    _section("14. No-op safety (DB URL unset)")

    # Re-init the engine for subsequent checks, then run noop test, then restore
    check_noop_without_db_url()
    # Restore the engine for any further use
    _reset_singletons()
    _init_with_url(_DB_URL)


def main():
    # Use SelectorEventLoop on Windows for asyncpg/psycopg compatibility
    if sys.platform == "win32":
        loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
        asyncio.set_event_loop(loop)
    else:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    try:
        loop.run_until_complete(_main_async())
    finally:
        loop.close()

    # Summary
    print("\n" + "=" * 60)
    print("  SMOKE TEST SUMMARY")
    print("=" * 60)
    passed = sum(1 for _, ok, _ in _results if ok)
    failed = sum(1 for _, ok, _ in _results if not ok)
    total = len(_results)
    print(f"  {passed}/{total} checks passed")
    if failed:
        print(f"\n  Failed checks:")
        for label, ok, reason in _results:
            if not ok:
                print(f"    FAIL {label}: {reason}")
    print()

    # Exit 1 if any checks failed
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
