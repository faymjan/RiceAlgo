"""Task queue abstraction.

Goal: decouple FastAPI request handlers from the background execution mechanism.

This repo historically used `threading.Thread(...).start()` which doesn't scale for
CPU-bound raster/NumPy workloads and breaks progress sharing under multi-process.

This module provides a small interface:
- `enqueue_generate_prescription(...)` returns a job/task id (currently same as task_id)
- `run_generate_prescription_inline(...)` helper for tests / local.

Development keeps the historical in-process thread fallback. Production fails closed
without Redis/RQ so a heavy raster job cannot share the API process.

RQ was chosen as a lightweight first step (single Redis dependency) and can be
swapped to Celery later without changing API routes.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Callable


QUEUE_NAME = os.environ.get("SMART_RICE_QUEUE", "rice_tasks")


def _get_redis_url() -> str | None:
    url = os.environ.get("REDIS_URL") or os.environ.get("SMART_RICE_REDIS_URL")
    url = (url or "").strip()
    if url:
        return url
    host = os.environ.get("REDIS_HOST")
    port = os.environ.get("REDIS_PORT")
    db = os.environ.get("REDIS_DB")
    if host or port or db:
        host = host or "127.0.0.1"
        port = int(port or "6379")
        db = int(db or "0")
        return f"redis://{host}:{port}/{db}"
    return None


def _use_rq() -> bool:
    return _get_redis_url() is not None


def _require_redis_queue() -> bool:
    """Forbid the unsafe thread fallback in production unless explicitly overridden."""

    configured = os.environ.get("REQUIRE_REDIS_QUEUE")
    if configured is not None:
        return str(configured).strip().lower() in {"1", "true", "yes", "on"}
    app_env = str(os.environ.get("SMART_ENV", os.environ.get("APP_ENV", "development"))).strip().lower()
    return app_env in {"production", "prod"}


def enqueue_generate_prescription(
    *,
    task_id: str,
    params: dict[str, Any],
    img_path: str,
    keep_input_file: bool = False,
    path_mode_meta: dict[str, Any] | None = None,
    runner: Callable[..., Any],
    runner_inline: Callable[..., Any] | None = None,
) -> str:
    """Enqueue prescription generation.

    runner: RQ worker entrypoint (import-safe, no web_app side effects).
    runner_inline: optional fallback runner for in-process execution.
    Returns: job id (string). For compatibility we return `task_id`.
    """

    if _use_rq():
        # Lazy import so the app can start without redis/rq installed.
        from redis import Redis  # type: ignore
        from rq import Queue  # type: ignore

        redis_conn = Redis.from_url(_get_redis_url())
        q = Queue(name=QUEUE_NAME, connection=redis_conn)
        job_timeout = int(os.environ.get("RQ_JOB_TIMEOUT", os.environ.get("RQ_DEFAULT_TIMEOUT", "3600")))
        # Keep job id = task_id so /api/progress/{task_id} remains unchanged.
        q.enqueue(
            runner,
            task_id,
            params,
            img_path,
            keep_input_file=keep_input_file,
            path_mode_meta=path_mode_meta,
            job_id=task_id,
            job_timeout=job_timeout,
        )
        return task_id

    if _require_redis_queue():
        raise RuntimeError(
            "[REDIS_REQUIRED] 未配置 REDIS_URL；生产环境重型栅格任务禁止在 API 进程内线程回退执行。"
        )

    # Local/development compatibility fallback only.
    inline_runner = runner_inline or runner
    threading.Thread(
        target=inline_runner,
        args=(task_id, params, img_path),
        kwargs={"keep_input_file": keep_input_file, "path_mode_meta": path_mode_meta},
        daemon=True,
    ).start()
    return task_id


def run_generate_prescription_inline(
    *,
    task_id: str,
    params: dict[str, Any],
    img_path: str,
    keep_input_file: bool = False,
    path_mode_meta: dict[str, Any] | None = None,
    runner: Callable[..., Any],
) -> Any:
    """Synchronous execution helper (used by tests or CLI)."""

    return runner(
        task_id,
        params,
        img_path,
        keep_input_file=keep_input_file,
        path_mode_meta=path_mode_meta,
    )


def cancel_queued_job(task_id: str) -> bool:
    """Cancel an RQ job only while it has not started; running jobs use the token."""

    if not _use_rq():
        return False
    try:
        from redis import Redis  # type: ignore
        from rq.job import Job  # type: ignore

        job = Job.fetch(task_id, connection=Redis.from_url(_get_redis_url()))
        if str(job.get_status(refresh=True) or '').lower() in {'queued', 'deferred', 'scheduled'}:
            job.cancel()
            return True
    except Exception:
        return False
    return False
