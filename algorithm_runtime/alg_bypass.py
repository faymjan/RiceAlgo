"""Shared bypass-write helpers for algorithm services.

Each helper is a thin async wrapper around AlgStore that:
  - never raises (all errors are logged and swallowed)
  - no-ops when RICE_ALGORITHMS_DATABASE_URL is not configured
  - does NOT touch algorithm core logic

Usage in a service (threading context — use asyncio.run or create_task):

    from algorithm_runtime.alg_bypass import (
        bypass_create_job, bypass_start_job, bypass_progress,
        bypass_complete_job, bypass_fail_job,
        SAFETY_POLICIES,
    )

    # At task submission time:
    alg_job_id = bypass_create_job(
        algorithm_key="rice_cultivation_plan",
        caller_task_id=task_id,
        input_summary={"payload_keys": list(payload.keys())},
    )

    # At task completion time:
    bypass_complete_job(
        alg_job_id,
        algorithm_key="rice_cultivation_plan",
        task_id=task_id,
        artifacts=[
            {"type": "report_pdf",  "file_name": "result_plan.pdf",
             "storage_uri": str(pdf_path),
             "public_download_path": f"/api/download/pdf/{report_id}",
             "mime_type": "application/pdf", "is_primary": True},
            {"type": "result_json", "file_name": "result.json",
             "storage_uri": str(meta_path),
             "public_download_path": f"/api/download/json/{report_id}",
             "mime_type": "application/json"},
        ],
        result_summary={"report_id": report_id},
    )
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import uuid
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Safety policy defaults per algorithm_key
# Consumers MUST NOT apply these results without human review.
# ---------------------------------------------------------------------------

SAFETY_POLICIES: dict[str, dict[str, Any]] = {
    "rice_cultivation_plan": {
        "result_type": "cultivation_plan",
        "numeric_result_allowed": False,
        "review_required": True,
        "confidence_level": "medium",
        "blocked_actions": [
            "apply_fertilizer_directly",
            "create_farm_operation_record_directly",
        ],
        "limitations": [
            "栽培方案为建议报告，不代表已执行农事记录",
            "需结合实际田间情况和专家审核后方可执行",
            "不能直接作为施肥记录写入业务系统",
        ],
    },
    "rgb_fertilizer_prescription": {
        "result_type": "prescription_map",
        "numeric_result_allowed": False,
        "review_required": True,
        "confidence_level": "medium",
        "blocked_actions": [
            "apply_fertilizer_directly",
            "create_fertilizer_record_directly",
        ],
        "limitations": [
            "处方图需人工审核，不能自动施肥",
            "仅完成单站点单次验证，不代表全区域通用",
            "处方图不是已执行施肥行为，不得写入农事记录",
        ],
    },
    "uav_multispectral_fertilizer_prescription": {
        "result_type": "prescription_map",
        "numeric_result_allowed": False,
        "review_required": True,
        "confidence_level": "medium",
        "blocked_actions": [
            "apply_fertilizer_directly",
            "create_fertilizer_record_directly",
        ],
        "limitations": [
            "处方图需人工审核，不能自动施肥",
            "多光谱诊断结果为参考，不代表最终施肥决策",
            "处方图不是已执行施肥行为，不得写入农事记录",
        ],
    },
    "satellite_fertilizer_prescription": {
        "result_type": "satellite_prescription",
        "numeric_result_allowed": False,   # 定量模式也保持 false，需人工确认后才可更改
        "review_required": True,
        "confidence_level": "low",
        "blocked_actions": [
            "apply_fertilizer_directly",
            "create_fertilizer_record_directly",
        ],
        "limitations": [
            "卫星处方图依赖云量、影像质量，结果置信度受场景影响",
            "定量模式结果仍需农艺师审核确认",
            "处方图不是已执行施肥行为，不得写入农事记录",
        ],
    },
    "rice_phenology_prediction": {
        "result_type": "phenology_prediction",
        "numeric_result_allowed": False,
        "review_required": True,
        "confidence_level": "medium",
        "blocked_actions": [
            "create_farm_operation_record_directly",
            "set_sowing_date_directly",
        ],
        "limitations": [
            "仅完成江苏宜兴单站点 12 年验证，不代表全国通用",
            "仅完成直播稻路径验证，移栽稻路径需补充验证",
            "品种参数来源不明时必须标记 needs_parameter_confirmation",
            "大模型不能伪造生育期日期，必须调用本服务获取结果",
            "结果不能直接作为最终农事处方，需结合业务规则和人工复核",
        ],
    },
}

# ---------------------------------------------------------------------------
# Internal: run a coroutine from sync context (thread-safe)
# ---------------------------------------------------------------------------

def _run(coro) -> Any:
    """Run coroutine from any context (sync or already-running event loop)."""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            # Called from within an async context (e.g. FastAPI endpoint) —
            # schedule as a background task and return immediately.
            asyncio.ensure_future(coro)
            return None
        return loop.run_until_complete(coro)
    except RuntimeError:
        # No event loop in this thread (worker thread) — create one.
        return asyncio.run(coro)
    except Exception as exc:
        logger.warning("alg_bypass._run failed: %s", exc)
        return None


# ---------------------------------------------------------------------------
# _input_hash: stable SHA-256 of sanitized input summary
# ---------------------------------------------------------------------------

def _input_hash(summary: dict) -> str:
    try:
        canonical = json.dumps(summary, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()[:16]
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def bypass_create_job(
    *,
    algorithm_key: str,
    caller_task_id: str | None = None,
    caller_system: str | None = "algorithm_service",
    input_summary: dict | None = None,
    request_payload: dict | None = None,
) -> uuid.UUID | None:
    """Create alg.algorithm_jobs row at task submission.

    Returns the alg job_id UUID, or None if DB is not configured.
    Safe to call from sync context (threading).
    """
    try:
        from .runtime_store import get_alg_store
        store = get_alg_store()
        if not store.enabled:
            return None

        summary = input_summary or {}
        h = _input_hash(summary)

        async def _create():
            return await store.create_alg_job(
                algorithm_key=algorithm_key,
                caller_system=caller_system,
                caller_task_id=caller_task_id,
                input_summary=summary,
                input_hash=h,
                request_payload=request_payload,
            )

        return _run(_create())
    except Exception as exc:
        logger.warning("bypass_create_job failed: %s", exc)
        return None


def bypass_start_job(
    alg_job_id: uuid.UUID | None,
    *,
    external_task_id: str | None = None,
) -> None:
    """Mark job running."""
    if alg_job_id is None:
        return
    try:
        from .runtime_store import get_alg_store
        store = get_alg_store()
        if not store.enabled:
            return

        async def _start():
            await store.update_alg_job(
                alg_job_id,
                status="running",
                external_task_id=external_task_id,
                event_message="Task started",
            )

        _run(_start())
    except Exception as exc:
        logger.warning("bypass_start_job failed: %s", exc)


def bypass_progress(
    alg_job_id: uuid.UUID | None,
    *,
    progress_percent: int,
    message: str | None = None,
) -> None:
    """Update progress percentage."""
    if alg_job_id is None:
        return
    try:
        from .runtime_store import get_alg_store
        store = get_alg_store()
        if not store.enabled:
            return

        async def _prog():
            await store.update_alg_job(alg_job_id, progress_percent=progress_percent)
            if message:
                await store.add_alg_event(
                    alg_job_id,
                    event_type="progress_updated",
                    event_message=message,
                    event_payload={"progress_percent": progress_percent},
                )

        _run(_prog())
    except Exception as exc:
        logger.warning("bypass_progress failed: %s", exc)


def bypass_complete_job(
    alg_job_id: uuid.UUID | None,
    *,
    algorithm_key: str,
    task_id: str | None = None,
    artifacts: list[dict] | None = None,
    result_summary: dict | None = None,
    output_mode: str | None = None,
) -> None:
    """Record result, register artifacts, finalize job (succeeded).

    artifacts: list of dicts with keys:
        type          (str, required)   — artifact_type e.g. "report_pdf"
        file_name     (str)
        storage_uri   (str)             — local path or s3://...
        public_download_path (str)      — API download path
        mime_type     (str)
        size_bytes    (int, optional)
        checksum_sha256 (str, optional)
        is_primary    (bool, default False)
    """
    if alg_job_id is None:
        return
    try:
        from .runtime_store import get_alg_store
        store = get_alg_store()
        if not store.enabled:
            return

        policy = SAFETY_POLICIES.get(algorithm_key, {})

        async def _complete():
            # 1. Create result record with safety metadata
            result_id = await store.create_alg_result(
                job_id=alg_job_id,
                algorithm_key=algorithm_key,
                result_type=policy.get("result_type", "unknown"),
                result_summary_json=result_summary or {},
                numeric_result_allowed=policy.get("numeric_result_allowed", False),
                review_required=policy.get("review_required", True),
                confidence_level=policy.get("confidence_level", "unknown"),
                blocked_actions=policy.get("blocked_actions", []),
                limitations=policy.get("limitations", []),
                result_scope={"output_mode": output_mode} if output_mode else {},
            )

            # 2. Register artifacts (metadata only — no file content)
            for art in (artifacts or []):
                storage_uri = art.get("storage_uri") or ""
                size_bytes = art.get("size_bytes")
                # Auto-stat size if not provided and path is local
                if size_bytes is None and storage_uri and os.path.isfile(storage_uri):
                    try:
                        size_bytes = os.path.getsize(storage_uri)
                    except Exception:
                        pass

                await store.add_alg_artifact(
                    job_id=alg_job_id,
                    algorithm_result_id=result_id,
                    artifact_type=art.get("type", "unknown"),
                    display_name=art.get("display_name") or art.get("file_name"),
                    file_name=art.get("file_name"),
                    storage_uri=storage_uri or None,
                    public_download_path=art.get("public_download_path"),
                    mime_type=art.get("mime_type"),
                    size_bytes=size_bytes,
                    checksum_sha256=art.get("checksum_sha256"),
                    is_primary=bool(art.get("is_primary", False)),
                )

            # 3. Create result bundle manifest
            bundle_manifest = {
                "algorithm_key": algorithm_key,
                "result_type": policy.get("result_type"),
                "numeric_result_allowed": policy.get("numeric_result_allowed", False),
                "review_required": policy.get("review_required", True),
                "blocked_actions": policy.get("blocked_actions", []),
                "limitations": policy.get("limitations", []),
                "artifacts": [
                    {
                        "type": a.get("type"),
                        "file_name": a.get("file_name"),
                        "public_download_path": a.get("public_download_path"),
                        "mime_type": a.get("mime_type"),
                        "is_primary": a.get("is_primary", False),
                    }
                    for a in (artifacts or [])
                ],
            }
            await store.create_alg_bundle(
                job_id=alg_job_id,
                algorithm_result_id=result_id,
                bundle_name=f"{algorithm_key}_{task_id or ''}",
                manifest_json=bundle_manifest,
            )

            # 4. Finalize job
            await store.finalize_alg_job(alg_job_id, result_id=result_id)

        _run(_complete())
    except Exception as exc:
        logger.warning("bypass_complete_job failed: %s", exc)


def bypass_fail_job(
    alg_job_id: uuid.UUID | None,
    *,
    error_message: str | None = None,
    error_code: str | None = None,
    error_detail: dict | None = None,
) -> None:
    """Mark job failed."""
    if alg_job_id is None:
        return
    try:
        from .runtime_store import get_alg_store
        store = get_alg_store()
        if not store.enabled:
            return

        async def _fail():
            await store.update_alg_job(
                alg_job_id,
                status="failed",
                error_code=error_code or "TASK_FAILED",
                error_message=error_message,
                error_detail=error_detail,
                event_message=error_message or "Task failed",
            )
            await store.add_alg_event(
                alg_job_id,
                event_type="job_failed",
                event_message=error_message or "Task failed",
                event_payload={"error_code": error_code, "error_message": error_message},
            )

        _run(_fail())
    except Exception as exc:
        logger.warning("bypass_fail_job failed: %s", exc)


def bypass_cancel_job(
    alg_job_id: uuid.UUID | None,
    *,
    message: str = "Task cancelled by user",
) -> None:
    """Mark the existing runtime job cancelled without creating a result/artifact."""

    if alg_job_id is None:
        return
    try:
        from .runtime_store import get_alg_store
        store = get_alg_store()
        if not store.enabled:
            return

        async def _cancel():
            await store.update_alg_job(
                alg_job_id,
                status="cancelled",
                error_code="TASK_CANCELLED",
                error_message=message,
                event_message=message,
            )

        _run(_cancel())
    except Exception as exc:
        logger.warning("bypass_cancel_job failed: %s", exc)


def make_summary_json(
    *,
    algorithm_key: str,
    algorithm_version: str = "0.1.0",
    alg_job_id: uuid.UUID | None,
    external_task_id: str | None,
    result_type: str | None = None,
    scope: dict | None = None,
    summary: dict | None = None,
    artifacts: list[dict] | None = None,
    output_mode: str | None = None,
) -> dict:
    """Build the standard summary.json dict for a result bundle.

    This dict should be written as summary.json alongside the result artifacts.
    It carries the safety metadata every downstream consumer must respect.
    """
    policy = SAFETY_POLICIES.get(algorithm_key, {})
    return {
        "algorithm_key": algorithm_key,
        "algorithm_version": algorithm_version,
        "job_id": str(alg_job_id) if alg_job_id else None,
        "external_task_id": external_task_id,
        "result_type": result_type or policy.get("result_type"),
        "output_mode": output_mode,
        "scope": scope or {},
        "summary": summary or {},
        "numeric_result_allowed": policy.get("numeric_result_allowed", False),
        "review_required": policy.get("review_required", True),
        "confidence_level": policy.get("confidence_level", "unknown"),
        "blocked_actions": policy.get("blocked_actions", []),
        "limitations": policy.get("limitations", []),
        "artifacts": [
            {
                "type": a.get("type"),
                "file_name": a.get("file_name"),
                "public_download_path": a.get("public_download_path"),
                "mime_type": a.get("mime_type"),
                "is_primary": a.get("is_primary", False),
            }
            for a in (artifacts or [])
        ],
    }


def bypass_log_phenology_prediction(
    *,
    caller_task_id: str | None = None,
    sowing_date: str | None = None,
    region: str | None = None,
    rice_type: str | None = None,
    parameter_status: str | None = None,
    phenology_dates: dict | None = None,
    elapsed_ms: int | None = None,
    warnings: list[str] | None = None,
) -> None:
    """Fire-and-forget: log a completed phenology prediction to alg.* tables.

    phenology is sync (no async task), so this writes a single
    create → succeed lifecycle in one shot.  No job_id is returned —
    callers don't need it because phenology has no downstream artifacts.

    Safe to call from any thread / async context. Never raises.
    """
    try:
        from .runtime_store import get_alg_store
        store = get_alg_store()
        if not store.enabled:
            return

        policy = SAFETY_POLICIES["rice_phenology_prediction"]

        result_summary = {
            "sowing_date": sowing_date,
            "region": region,
            "rice_type": rice_type,
            "parameter_status": parameter_status,
            "elapsed_ms": elapsed_ms,
        }
        if phenology_dates:
            result_summary["phenology_dates"] = phenology_dates
        if warnings:
            result_summary["warnings"] = warnings

        input_summary = {
            "sowing_date": sowing_date,
            "region": region,
            "rice_type": rice_type,
            "parameter_status": parameter_status,
        }
        h = _input_hash(input_summary)

        async def _log():
            job_id = await store.create_alg_job(
                algorithm_key="rice_phenology_prediction",
                caller_system="algorithm_service",
                caller_task_id=caller_task_id,
                input_summary=input_summary,
                input_hash=h,
            )
            if job_id is None:
                return
            await store.update_alg_job(job_id, status="running",
                                        event_message="Phenology prediction started")
            result_id = await store.create_alg_result(
                job_id=job_id,
                algorithm_key="rice_phenology_prediction",
                result_type=policy["result_type"],
                result_summary_json=result_summary,
                numeric_result_allowed=policy["numeric_result_allowed"],
                review_required=policy["review_required"],
                confidence_level=policy["confidence_level"],
                blocked_actions=policy["blocked_actions"],
                limitations=policy["limitations"],
            )
            await store.create_alg_bundle(
                job_id=job_id,
                algorithm_result_id=result_id,
                bundle_name=f"rice_phenology_prediction_{caller_task_id or ''}",
                manifest_json={
                    "algorithm_key": "rice_phenology_prediction",
                    "result_type": policy["result_type"],
                    "numeric_result_allowed": policy["numeric_result_allowed"],
                    "review_required": policy["review_required"],
                    "blocked_actions": policy["blocked_actions"],
                    "limitations": policy["limitations"],
                    "artifacts": [],
                },
            )
            await store.finalize_alg_job(job_id, result_id=result_id)

        _run(_log())
    except Exception as exc:
        logger.warning("bypass_log_phenology_prediction failed: %s", exc)
