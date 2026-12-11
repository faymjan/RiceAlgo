"""Pytest plugin: skip slow tests by default.

Usage:
- Fast (default): `pytest` (slow tests are skipped)
- Full: `pytest --run-slow`

Rationale:
Some tests in this repo run the full raster/model pipeline and may take minutes.
In many environments (CI, IDE test runner) that causes timeouts.
"""

from __future__ import annotations

import os
import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-slow",
        action="store_true",
        default=False,
        help="Run tests marked as slow (integration tests).",
    )
    parser.addoption(
        "--run-raster-io",
        action="store_true",
        default=False,
        help="Run tests marked as raster_io (heavy raster/IO integration tests).",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "slow: marks tests as slow (integration) and skipped by default")
    config.addinivalue_line("markers", "raster_io: marks tests as raster/IO heavy and skipped by default")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    # --run-slow implies enabling all heavy groups.
    if config.getoption("--run-slow"):
        return

    # Allow env-var opt-in (helpful for CI/IDE): SMART_RUN_RASTER_IO=1
    env_run_raster = str(os.environ.get('SMART_RUN_RASTER_IO', '')).strip() in {'1', 'true', 'True', 'yes', 'YES'}
    run_raster = bool(config.getoption("--run-raster-io")) or env_run_raster

    skip_slow = pytest.mark.skip(reason="skipped slow test (use --run-slow to enable)")
    skip_raster = pytest.mark.skip(reason="skipped raster_io test (use --run-raster-io/SMART_RUN_RASTER_IO=1 or --run-slow to enable)")

    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip_slow)
        if (not run_raster) and ("raster_io" in item.keywords):
            item.add_marker(skip_raster)
