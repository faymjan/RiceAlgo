from __future__ import annotations

import pytest

import tasks
from algorithm_runtime.bounded_raster import MemoryBudgetExceeded, ProcessWatchResult


def test_satellite_production_rq_entrypoint_maps_watchdog_budget_breach(monkeypatch, tmp_path):
    observed = {}

    def fake_watchdog(target, **kwargs):
        observed["target"] = target
        observed.update(kwargs)
        return ProcessWatchResult(15, 155 * 1024 * 1024, True, False, "", "")

    class FakeProgress:
        def fail(self, task_id, message):
            observed["failure"] = (task_id, message)

    monkeypatch.setenv("SMART_ENV", "production")
    monkeypatch.setenv("SMART_RASTER_MEMORY_MIB", "128")
    monkeypatch.setenv("SMART_RASTER_BASELINE_MIB", "0")
    monkeypatch.setenv("SMART_RASTER_TEMP_MIB", "128")
    monkeypatch.setenv("SMART_RASTER_TEMP_RESERVE_MIB", "0")
    monkeypatch.setenv("SMART_RASTER_TEMP_ROOT", str(tmp_path))
    monkeypatch.setenv("SMART_HEAVY_CONCURRENCY", "1")
    monkeypatch.setattr(tasks, "progress_manager", FakeProgress())
    monkeypatch.setattr(tasks, "run_callable_with_memory_watchdog", fake_watchdog)

    with pytest.raises(MemoryBudgetExceeded, match="MEMORY_BUDGET_EXCEEDED"):
        tasks.run_task_generate_prescription("sat-oom", {}, "input.tif", keep_input_file=True)

    assert observed["target"] is tasks._run_task_generate_prescription_impl
    assert observed["memory_limit_bytes"] == 128 * 1024 * 1024
    assert observed["failure"][0] == "sat-oom"
