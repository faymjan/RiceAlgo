#!/usr/bin/env python
"""Health check: verify the algorithm runtime PostgreSQL database (alg.* schema).

Read-only. Does NOT write or modify any data.
Does NOT touch or read rice_agent_system database.

Checks:
  1. PostgreSQL connectivity
  2. alg schema exists
  3. All 11 required tables exist
  4. algorithm_services seed rows (5 services)
  5. Required indexes on alg.* tables
  6. Safety columns present on algorithm_results
  7. No binary/bytea columns in alg.*
  8. Default values for safety columns (numeric_result_allowed=false, review_required=true)

Usage:
    RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://rice_alg:PASSWORD@db-host:5432/rice_algorithms_runtime" \\
        python scripts/check_algorithm_runtime_db.py

Exit: 0 = all checks passed, 1 = one or more checks failed.
Requires: sqlalchemy>=2.0, asyncpg>=0.29
"""
from __future__ import annotations

import asyncio
import os
import re
import selectors
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

_EXPECTED_TABLES = [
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

_EXPECTED_SERVICES = [
    "rice_cultivation_plan",
    "rgb_fertilizer_prescription",
    "uav_multispectral_fertilizer_prescription",
    "satellite_fertilizer_prescription",
    "rice_phenology_prediction",
]

# ---------------------------------------------------------------------------
# Pass / fail / warn tracker
# ---------------------------------------------------------------------------

_results: list[tuple[str, bool, str]] = []


def _pass(label: str, note: str = "") -> None:
    _results.append((label, True, note))
    print(f"  PASS  {label}" + (f"  [{note}]" if note else ""))


def _fail(label: str, reason: str = "") -> None:
    _results.append((label, False, reason))
    print(f"  FAIL  {label}" + (f"  — {reason}" if reason else ""))


def _section(title: str) -> None:
    print(f"\n{'=' * 60}")
    print(f"  {title}")
    print("=" * 60)


# ---------------------------------------------------------------------------
# Async core
# ---------------------------------------------------------------------------

async def _main_async() -> None:
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy import text

    db_url = os.environ.get("RICE_ALGORITHMS_DATABASE_URL", "").strip()
    if not db_url:
        print("ERROR: RICE_ALGORITHMS_DATABASE_URL is not set.")
        print()
        print("  When RICE_ALGORITHMS_DATABASE_URL is not set the algorithm runtime")
        print("  runs in no-op mode — there is no database to check.")
        print()
        print("  Set it to a postgresql+asyncpg:// connection string to run this check.")
        sys.exit(1)

    _section("0. Configuration")
    display_url = re.sub(r":([^@:/]+)@", ":***@", db_url)
    print(f"  URL  : {display_url}")

    # ---------------------------------------------------------------------------
    # 1. Connectivity
    # ---------------------------------------------------------------------------
    _section("1. PostgreSQL connectivity")
    try:
        engine = create_async_engine(db_url, pool_pre_ping=True, echo=False)
        async with engine.connect() as conn:
            row = (await conn.execute(text("SELECT version()"))).fetchone()
        version = row[0].split(",")[0] if row else "connected"
        _pass("1. PostgreSQL connectivity", version)
    except Exception as exc:
        _fail("1. PostgreSQL connectivity", str(exc))
        print("\n  Cannot continue — check URL and PostgreSQL availability.")
        sys.exit(1)

    async with engine.connect() as conn:

        # ---------------------------------------------------------------------------
        # 2. Schema
        # ---------------------------------------------------------------------------
        _section("2. alg schema")
        try:
            row = (await conn.execute(text(
                "SELECT schema_name FROM information_schema.schemata "
                "WHERE schema_name = 'alg'"
            ))).fetchone()
            if row:
                _pass("2. alg schema exists")
            else:
                _fail("2. alg schema exists",
                      "schema 'alg' not found — run: python scripts/init_algorithm_runtime_db.py")
        except Exception as exc:
            _fail("2. alg schema exists", str(exc))

        # ---------------------------------------------------------------------------
        # 3. Tables
        # ---------------------------------------------------------------------------
        _section("3. Required tables (11)")
        try:
            rows = (await conn.execute(text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'alg' ORDER BY table_name"
            ))).fetchall()
            found = {r[0] for r in rows}
            missing = [t for t in _EXPECTED_TABLES if t not in found]
            extra = sorted(found - set(_EXPECTED_TABLES))
            if missing:
                _fail("3. Required tables", f"missing: {missing}")
            else:
                note = f"all {len(_EXPECTED_TABLES)} tables present"
                if extra:
                    note += f"; extra: {extra}"
                _pass("3. Required tables", note)
        except Exception as exc:
            _fail("3. Required tables", str(exc))

        # ---------------------------------------------------------------------------
        # 4. Seed rows
        # ---------------------------------------------------------------------------
        _section("4. algorithm_services seed rows")
        try:
            rows = (await conn.execute(text(
                "SELECT algorithm_key, execution_mode, is_active "
                "FROM alg.algorithm_services ORDER BY algorithm_key"
            ))).fetchall()
            found_keys = {r[0] for r in rows}
            missing = [k for k in _EXPECTED_SERVICES if k not in found_keys]
            if missing:
                _fail("4. algorithm_services seed rows", f"missing: {missing}")
            else:
                for r in sorted(rows, key=lambda x: x[0]):
                    active_label = "active" if r[2] else "INACTIVE"
                    print(f"         {r[0]}  mode={r[1]}  {active_label}")
                _pass("4. algorithm_services seed rows",
                      f"{len(found_keys)}/{len(_EXPECTED_SERVICES)} services present")
        except Exception as exc:
            _fail("4. algorithm_services seed rows", str(exc))

        # ---------------------------------------------------------------------------
        # 5. Indexes
        # ---------------------------------------------------------------------------
        _section("5. Required indexes")
        try:
            rows = (await conn.execute(text(
                "SELECT tablename, indexname FROM pg_indexes WHERE schemaname = 'alg'"
            ))).fetchall()
            idx = {(r[0], r[1]) for r in rows}
            checks = [
                ("algorithm_jobs",    "status"),
                ("algorithm_jobs",    "algorithm_key"),
                ("algorithm_jobs",    "created_at"),
                ("algorithm_results", "job_id"),
                ("algorithm_artifacts", "job_id"),
                ("algorithm_events",  "job_created"),
                ("result_bundles",    "job_id"),
            ]
            missing = [
                f"{t}.{c}" for t, c in checks
                if not any(t == ti and c in ni for ti, ni in idx)
            ]
            if missing:
                _fail("5. Required indexes", f"missing hints: {missing}")
            else:
                _pass("5. Required indexes", f"{len(idx)} total indexes in alg.*")
        except Exception as exc:
            _fail("5. Required indexes", str(exc))

        # ---------------------------------------------------------------------------
        # 6. Safety columns
        # ---------------------------------------------------------------------------
        _section("6. Safety columns on algorithm_results")
        try:
            rows = (await conn.execute(text(
                "SELECT column_name, data_type "
                "FROM information_schema.columns "
                "WHERE table_schema = 'alg' AND table_name = 'algorithm_results' "
                "AND column_name IN "
                "('numeric_result_allowed','review_required','blocked_actions','limitations') "
                "ORDER BY column_name"
            ))).fetchall()
            found_cols = {r[0] for r in rows}
            required = {"numeric_result_allowed", "review_required", "blocked_actions", "limitations"}
            missing = required - found_cols
            if missing:
                _fail("6. Safety columns on algorithm_results", f"missing: {missing}")
            else:
                for r in sorted(rows, key=lambda x: x[0]):
                    print(f"         {r[0]}  type={r[1]}")
                _pass("6. Safety columns on algorithm_results",
                      "numeric_result_allowed, review_required, blocked_actions, limitations")
        except Exception as exc:
            _fail("6. Safety columns on algorithm_results", str(exc))

        # ---------------------------------------------------------------------------
        # 7. No binary columns
        # ---------------------------------------------------------------------------
        _section("7. No binary columns in alg.*")
        try:
            rows = (await conn.execute(text(
                "SELECT table_name, column_name, data_type "
                "FROM information_schema.columns "
                "WHERE table_schema = 'alg' "
                "AND data_type IN ('bytea','binary','blob')"
            ))).fetchall()
            if rows:
                _fail("7. No binary columns in alg.*",
                      f"found: {[(r[0], r[1]) for r in rows]}")
            else:
                _pass("7. No binary columns in alg.*")
        except Exception as exc:
            _fail("7. No binary columns in alg.*", str(exc))

        # ---------------------------------------------------------------------------
        # 8. Safety column defaults
        # ---------------------------------------------------------------------------
        _section("8. Safety column defaults (fail-safe)")
        try:
            rows = (await conn.execute(text(
                "SELECT column_name, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = 'alg' AND table_name = 'algorithm_results' "
                "AND column_name IN ('numeric_result_allowed','review_required') "
                "ORDER BY column_name"
            ))).fetchall()
            defaults = {r[0]: (r[1] or "").lower() for r in rows}
            issues = []
            if defaults.get("numeric_result_allowed", "") not in ("false", "'false'"):
                issues.append(
                    f"numeric_result_allowed default={defaults.get('numeric_result_allowed')!r} (expected false)"
                )
            if defaults.get("review_required", "") not in ("true", "'true'"):
                issues.append(
                    f"review_required default={defaults.get('review_required')!r} (expected true)"
                )
            if issues:
                _fail("8. Safety column defaults", "; ".join(issues))
            else:
                _pass("8. Safety column defaults",
                      "numeric_result_allowed=false, review_required=true")
        except Exception as exc:
            _fail("8. Safety column defaults", str(exc))

    await engine.dispose()

    # ---------------------------------------------------------------------------
    # Summary
    # ---------------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("  CHECK SUMMARY")
    print("=" * 60)
    passed = sum(1 for _, ok, _ in _results if ok)
    failed_count = sum(1 for _, ok, _ in _results if not ok)
    total = len(_results)
    print(f"  {passed}/{total} checks passed")
    if failed_count:
        print("\n  Failed checks:")
        for label, ok, reason in _results:
            if not ok:
                print(f"    FAIL {label}: {reason}")
        print()
        sys.exit(1)
    else:
        print("\n  All checks passed. PASS\n")


def main() -> None:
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


if __name__ == "__main__":
    main()
