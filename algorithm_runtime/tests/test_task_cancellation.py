from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

from algorithm_runtime.bounded_raster import (
    MIB,
    WindowPlan,
    iter_windows,
    run_callable_with_memory_watchdog,
)
from algorithm_runtime.task_cancellation import (
    TaskCancelled,
    cancellation_scope,
    request_cancel_state,
    safe_remove_task_path,
)
from rgb_fertilizer.progress_manager import ProgressManager as RgbProgressManager
from satellite_fertilizer.progress_manager import (
    _InMemoryProgressManager as SatelliteProgressManager,
)
from uav_multispectral_fertilizer.progress_manager import (
    _InMemoryProgressManager as MultispectralProgressManager,
)


def _long_running_child(workspace: str) -> None:
    root = Path(workspace)
    root.mkdir(parents=True, exist_ok=True)
    (root / "child.pid").write_text(str(os.getpid()), encoding="utf-8")
    (root / "partial.tif").write_bytes(b"not-a-valid-artifact")
    while True:
        time.sleep(0.02)


def _successful_child(workspace: str) -> None:
    root = Path(workspace)
    root.mkdir(parents=True, exist_ok=True)
    (root / "complete.txt").write_text("ok", encoding="utf-8")


@pytest.mark.parametrize("algorithm", ["rgb", "multispectral", "satellite"])
def test_real_heavy_child_cancel_terminates_process_and_next_job_runs(tmp_path, algorithm):
    workspace = tmp_path / algorithm
    started = time.monotonic()

    cancelled = run_callable_with_memory_watchdog(
        _long_running_child,
        args=(str(workspace),),
        memory_limit_bytes=128 * MIB,
        workspace=workspace,
        timeout_seconds=10,
        poll_interval_seconds=0.01,
        terminate_grace_seconds=0.2,
        cancel_check=lambda: (workspace / "partial.tif").exists(),
    )

    assert cancelled.cancelled is True
    assert cancelled.timed_out is False
    assert cancelled.over_budget is False
    assert cancelled.returncode != 0
    assert time.monotonic() - started < 5
    assert (workspace / "partial.tif").exists()

    next_workspace = tmp_path / f"{algorithm}-next"
    next_result = run_callable_with_memory_watchdog(
        _successful_child,
        args=(str(next_workspace),),
        memory_limit_bytes=128 * MIB,
        workspace=next_workspace,
        timeout_seconds=5,
    )
    assert next_result.returncode == 0
    assert next_result.cancelled is False
    assert (next_workspace / "complete.txt").read_text(encoding="utf-8") == "ok"


def test_window_loop_observes_cooperative_cancel_at_safe_boundary():
    checks = 0

    def cancel_check() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 6

    plan = WindowPlan(
        width=10,
        height=10,
        estimated_peak_bytes=1,
        budget_bytes=128 * MIB,
        aligned_to_native_blocks=False,
    )
    with pytest.raises(TaskCancelled, match="raster window"):
        with cancellation_scope(cancel_check):
            list(iter_windows(100, 100, plan))


def _progress_manager(kind: str, tmp_path: Path):
    if kind == "rgb":
        return RgbProgressManager()
    manager = (
        MultispectralProgressManager()
        if kind == "multispectral"
        else SatelliteProgressManager()
    )
    manager._state_dir = str(tmp_path / kind)
    Path(manager._state_dir).mkdir(parents=True, exist_ok=True)
    return manager


@pytest.mark.parametrize("kind", ["rgb", "multispectral", "satellite"])
def test_cancel_is_idempotent_wins_finish_race_and_does_not_poison_next_job(tmp_path, kind):
    manager = _progress_manager(kind, tmp_path)
    cancelled_id = manager.create_task()

    first = manager.request_cancel(cancelled_id)
    manager.finish(cancelled_id, {"artifact": "must-not-be-published.tif"})
    second = manager.request_cancel(cancelled_id)
    cancelled_state = manager.get(cancelled_id)

    assert first == {
        "accepted": True,
        "terminal": False,
        "idempotent": False,
        "status": "CANCEL_REQUESTED",
    }
    assert second["accepted"] is True
    assert second["terminal"] is True
    assert second["idempotent"] is True
    assert cancelled_state["status"] == "cancelled"
    assert cancelled_state["result"] is None

    next_id = manager.create_task()
    manager.finish(next_id, {"artifact": "valid.tif"})
    next_state = manager.get(next_id)
    assert next_state["status"] == "success"
    assert next_state["result"] == {"artifact": "valid.tif"}


@pytest.mark.parametrize("terminal_status", ["success", "failed", "error"])
def test_cancel_after_terminal_state_does_not_roll_back(terminal_status):
    task = {"status": terminal_status, "result": {"kept": True}}
    outcome = request_cancel_state(task)

    assert outcome["accepted"] is False
    assert outcome["terminal"] is True
    assert task == {"status": terminal_status, "result": {"kept": True}}


@pytest.mark.parametrize("initial_status", ["pending", "queued", "running"])
def test_cancel_is_accepted_for_non_terminal_lifecycle_states(initial_status):
    task = {"status": initial_status, "result": None}
    outcome = request_cancel_state(task)

    assert outcome["accepted"] is True
    assert task["status"] == "cancel_requested"
    assert task["cancel_requested"] is True


def test_cancel_cleanup_removes_staging_without_exposing_partial_artifact(tmp_path):
    artifact_root = tmp_path / "artifacts"
    staging = artifact_root / ".staging" / "task-1"
    final = artifact_root / "task-1"
    staging.mkdir(parents=True)
    (staging / "partial.tif").write_bytes(b"partial")

    removed = safe_remove_task_path(staging, allowed_root=artifact_root)

    assert removed == len(b"partial")
    assert not staging.exists()
    assert not final.exists()
