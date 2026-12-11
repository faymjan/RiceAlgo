from __future__ import annotations

from pathlib import Path

import pytest

import web_app
from algorithm_runtime.bounded_raster import MemoryBudgetExceeded, ProcessWatchResult


def test_rgb_production_runner_maps_watchdog_budget_breach(monkeypatch, tmp_path: Path):
    observed = {}

    def fake_watchdog(target, **kwargs):
        observed["target"] = target
        observed.update(kwargs)
        return ProcessWatchResult(15, 140 * 1024 * 1024, True, False, "", "")

    monkeypatch.setenv("SMART_ENV", "production")
    monkeypatch.setenv("SMART_RASTER_MEMORY_MIB", "128")
    monkeypatch.setenv("SMART_RASTER_BASELINE_MIB", "0")
    monkeypatch.setenv("SMART_RASTER_TEMP_MIB", "128")
    monkeypatch.setenv("SMART_RASTER_TEMP_RESERVE_MIB", "0")
    monkeypatch.setenv("SMART_RASTER_TEMP_ROOT", str(tmp_path))
    monkeypatch.setenv("SMART_HEAVY_CONCURRENCY", "1")
    monkeypatch.setattr(web_app, "run_callable_with_memory_watchdog", fake_watchdog)

    with pytest.raises(MemoryBudgetExceeded, match="MEMORY_BUDGET_EXCEEDED"):
        web_app._run_supervised_prescription_task(
            task_id="rgb-oom",
            tif_path=str(tmp_path / "input.tif"),
            params={},
            tmp_dir=str(tmp_path),
        )

    assert observed["target"] is web_app._run_prescription_task
    assert observed["memory_limit_bytes"] == 128 * 1024 * 1024
    assert not any(path.name.startswith("rgb_watchdog_") for path in tmp_path.iterdir())
