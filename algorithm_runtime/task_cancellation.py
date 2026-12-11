"""Shared cooperative cancellation primitives for algorithm tasks.

This module owns state-machine semantics and in-process cancellation checks. It
does not own a second task store: services persist the mutated task dictionary
in their existing Redis/local progress backend.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
from typing import Any, Callable, Iterator, Mapping, MutableMapping, Sequence


class TaskCancelled(RuntimeError):
    """Raised at a safe execution boundary after a cancellation request."""

    code = "TASK_CANCELLED"

    def __init__(self, message: str = "任务已取消") -> None:
        super().__init__(message)


_CANCEL_CHECK: ContextVar[Callable[[], bool] | None] = ContextVar(
    "rice_task_cancel_check", default=None
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def task_status(task: Mapping[str, Any] | None) -> str:
    return str((task or {}).get("status") or "").strip().lower()


def is_success_status(status: Any) -> bool:
    return str(status or "").strip().lower() in {
        "success", "succeeded", "done", "finished", "completed",
    }


def is_failure_status(status: Any) -> bool:
    return str(status or "").strip().lower() in {"error", "failed", "failure", "fail"}


def is_cancel_status(status: Any) -> bool:
    return str(status or "").strip().lower() in {
        "cancel_requested", "cancelling", "cancelled", "canceled",
    }


def is_terminal_status(status: Any) -> bool:
    return is_success_status(status) or is_failure_status(status) or str(status or "").strip().lower() in {
        "cancelled", "canceled",
    }


def request_cancel_state(task: MutableMapping[str, Any]) -> dict[str, Any]:
    """Mutate an existing task according to the public cancellation contract."""

    status = task_status(task)
    if is_success_status(status) or is_failure_status(status):
        return {"accepted": False, "terminal": True, "status": status.upper()}
    if status in {"cancelled", "canceled"}:
        return {"accepted": True, "terminal": True, "idempotent": True, "status": "CANCELLED"}
    task["cancel_requested"] = True
    task.setdefault("cancel_requested_at", utc_now())
    task["status"] = "cancel_requested"
    task["message"] = "取消请求已接收，正在安全停止任务"
    task["result"] = None
    return {
        "accepted": True,
        "terminal": False,
        "idempotent": status == "cancel_requested",
        "status": "CANCEL_REQUESTED",
    }


def mark_cancelled_state(task: MutableMapping[str, Any], *, message: str = "任务已取消") -> None:
    task["cancel_requested"] = True
    task.setdefault("cancel_requested_at", utc_now())
    task["status"] = "cancelled"
    task["message"] = message
    task["result"] = None
    task["error"] = None
    task["error_code"] = "TASK_CANCELLED"
    task["finished_at"] = task.get("finished_at") or utc_now()
    task["end_time"] = task.get("end_time") or utc_now()


def cancellation_requested() -> bool:
    check = _CANCEL_CHECK.get()
    if check is None:
        return False
    try:
        return bool(check())
    except Exception:
        # Losing a cancellation backend must not fabricate a user cancel.
        return False


def raise_if_cancelled(stage: str | None = None) -> None:
    if cancellation_requested():
        suffix = f"（停止于：{stage}）" if stage else ""
        raise TaskCancelled(f"任务已取消{suffix}")


@contextmanager
def cancellation_scope(check: Callable[[], bool]) -> Iterator[None]:
    token = _CANCEL_CHECK.set(check)
    try:
        raise_if_cancelled("任务启动")
        yield
    finally:
        _CANCEL_CHECK.reset(token)


def safe_remove_task_path(
    path: str | os.PathLike[str] | None,
    *,
    allowed_root: str | os.PathLike[str],
) -> int:
    """Remove one task-owned path without following outside its declared root."""

    if not path:
        return 0
    root = Path(allowed_root).expanduser().resolve()
    target = Path(path).expanduser().resolve()
    if target == root or root not in target.parents:
        raise ValueError("refusing to remove path outside the task-owned root")
    if target.is_symlink():
        target.unlink(missing_ok=True)
        return 0
    if not target.exists():
        return 0
    size = 0
    if target.is_file():
        try:
            size = int(target.stat().st_size)
        except OSError:
            size = 0
        target.unlink(missing_ok=True)
        return size
    for item in target.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                size += int(item.stat().st_size)
        except OSError:
            pass
    shutil.rmtree(target)
    return size


def rebase_payload_paths(value: Any, replacements: Sequence[tuple[str, str]]) -> Any:
    """Rebase path/URL strings in a result after same-filesystem promotion."""

    if isinstance(value, dict):
        return {key: rebase_payload_paths(item, replacements) for key, item in value.items()}
    if isinstance(value, list):
        return [rebase_payload_paths(item, replacements) for item in value]
    if isinstance(value, tuple):
        return tuple(rebase_payload_paths(item, replacements) for item in value)
    if isinstance(value, str):
        result = value
        for old, new in replacements:
            result = result.replace(old, new)
        return result
    return value


def atomic_promote_task_directory(
    source: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    payload: Any,
    *,
    extra_replacements: Sequence[tuple[str, str]] = (),
) -> Any:
    """Atomically expose one validated task directory and rebase result paths."""

    src = Path(source).expanduser().resolve()
    dst = Path(destination).expanduser().resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"staging artifact directory does not exist: {src}")
    if dst.exists():
        raise FileExistsError(f"final artifact directory already exists: {dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)
    replacements = [
        (str(src), str(dst)),
        (src.as_posix(), dst.as_posix()),
        *list(extra_replacements),
    ]
    return rebase_payload_paths(payload, replacements)


__all__ = [
    "TaskCancelled",
    "cancellation_requested",
    "cancellation_scope",
    "atomic_promote_task_directory",
    "is_cancel_status",
    "is_failure_status",
    "is_success_status",
    "is_terminal_status",
    "mark_cancelled_state",
    "raise_if_cancelled",
    "rebase_payload_paths",
    "request_cancel_state",
    "safe_remove_task_path",
    "task_status",
]
