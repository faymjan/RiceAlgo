"""Public Canonical Algorithm Platform API router."""

from __future__ import annotations

from dataclasses import dataclass
import asyncio
import hmac
import ipaddress
import json
import logging
import os
import socket
import time
import uuid
from typing import Any, Mapping
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from algorithm_runtime.artifact_storage import artifact_storage_ready, open_artifact_stream
from algorithm_runtime.asset_contract import redact_uri
from algorithm_runtime.platform_runtime import PlatformCoordinator, platform_release_identity
from algorithm_runtime.platform_store import IdempotencyConflict
from algorithm_runtime.runtime_identity import stable_manifest_sha256
from algorithm_runtime.tool_contract_v1 import ToolContractError, build_error, get_manifest, list_tools


logger = logging.getLogger(__name__)
router = APIRouter()
coordinator = PlatformCoordinator()


def _error_detail(
    category: str,
    message: str,
    *,
    code: str | None = None,
    request_id: str | None = None,
    retryable: bool | None = None,
    detail: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    error = build_error(
        category=category,
        message=message,
        detail=detail,
        request_id=request_id,
        retryable=retryable,
    )["error"]
    if code:
        error["code"] = code
    return error


@dataclass(frozen=True)
class PlatformPrincipal:
    consumer_id: str
    request_id: str
    trace_id: str


def _configured_keys() -> dict[str, str]:
    keys: dict[str, str] = {}
    raw = os.environ.get("PLATFORM_SERVICE_API_KEYS_JSON", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {}
        if isinstance(parsed, Mapping):
            keys.update({str(key).upper(): str(value) for key, value in parsed.items() if str(value)})
    for consumer, variable in {
        "SMART_RICE": "SMART_RICE_PLATFORM_API_KEY",
        "RICE_AGENT": "RICE_AGENT_PLATFORM_API_KEY",
    }.items():
        value = os.environ.get(variable, "").strip()
        if value:
            keys[consumer] = value
    return keys


def _auth_configured() -> bool:
    keys = _configured_keys()
    return all(keys.get(consumer) for consumer in ("SMART_RICE", "RICE_AGENT"))


def _require_service_identity(
    x_consumer_id: str | None = Header(default=None, alias="X-Consumer-ID"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    x_request_id: str | None = Header(default=None, alias="X-Request-ID"),
    x_trace_id: str | None = Header(default=None, alias="X-Trace-ID"),
) -> PlatformPrincipal:
    keys = _configured_keys()
    if not keys:
        raise HTTPException(
            status_code=503,
            detail=_error_detail(
                "WORKER_UNAVAILABLE",
                "service authentication is not configured",
                code="SERVICE_AUTH_NOT_CONFIGURED",
            ),
        )
    consumer = str(x_consumer_id or "").strip().upper()
    expected = keys.get(consumer)
    if not expected or not x_api_key or not hmac.compare_digest(expected, x_api_key):
        raise HTTPException(
            status_code=401,
            detail=_error_detail("INVALID_INPUT", "invalid service identity", code="UNAUTHORIZED"),
        )
    request_id = str(x_request_id or uuid.uuid4())
    trace_id = str(x_trace_id or request_id)
    return PlatformPrincipal(consumer_id=consumer, request_id=request_id, trace_id=trace_id)


async def _service_readiness() -> dict[str, bool]:
    import httpx

    headers = {}
    if coordinator.client.api_key:
        headers["X-API-Key"] = coordinator.client.api_key
    async with httpx.AsyncClient(follow_redirects=False, timeout=3) as client:
        async def probe(tool_id: str, base_url: str) -> tuple[str, bool]:
            try:
                response = await client.get(base_url.rstrip("/") + "/api/health", headers=headers)
                return tool_id, response.status_code == 200
            except Exception:
                return tool_id, False

        values = await asyncio.gather(*(
            probe(tool_id, base_url) for tool_id, base_url in coordinator.client.base_urls.items()
        ))
    return {f"service_{tool_id}": value for tool_id, value in values}


async def _readiness() -> tuple[bool, dict[str, Any]]:
    production = os.environ.get("SMART_ENV", "development").strip().lower() == "production"
    release = platform_release_identity()
    checks = {
        "job_store": coordinator.ready(),
        "service_auth": _auth_configured(),
        "internal_service_credential": bool(os.environ.get("INTERNAL_ALGORITHM_API_KEY", "").strip()) if production else True,
        "explicit_job_volume": bool(os.environ.get("PLATFORM_JOB_DB_PATH", "").strip()) if production else True,
        "explicit_asset_staging": bool(os.environ.get("PLATFORM_ASSET_STAGING_ROOT", "").strip()) if production else True,
        "source_commit": len(str(release["git_commit"])) == 40 if production else True,
        "gateway_image_digest": str(release.get("gateway_image_digest") or "").startswith("sha256:") if production else True,
        "service_image_digests": all(
            str(value or "").startswith("sha256:")
            for value in release["service_image_digests"].values()
        ) if production else True,
    }
    if production:
        checks["artifact_storage"] = await asyncio.to_thread(artifact_storage_ready)
        checks.update(await _service_readiness())
    else:
        checks["artifact_storage"] = True
    return all(checks.values()), checks


def _manifest(tool_id: str) -> dict[str, Any]:
    release = platform_release_identity()
    manifest = get_manifest(tool_id, algorithm_commit=str(release["git_commit"]))
    manifest_fingerprint = stable_manifest_sha256(manifest)
    manifest["algorithm_key"] = manifest["tool_id"]
    manifest["platform_routes"] = {
        "submit": f"POST /algorithms/{manifest['tool_id']}/jobs",
        "status": "GET /jobs/{job_id}",
        "result": "GET /jobs/{job_id}/result",
        "cancel": "POST /jobs/{job_id}/cancel",
    }
    if (manifest.get("batch") or {}).get("supported"):
        manifest["platform_batch_routes"] = {
            "submit": f"POST /algorithms/{manifest['tool_id']}/batches",
            "status": "GET /batches/{batch_id}",
            "result": "GET /batches/{batch_id}/result",
            "cancel": "POST /batches/{batch_id}/cancel",
        }
    manifest["algorithm_manifest_fingerprint"] = manifest_fingerprint
    manifest["platform_release"] = release["platform_release"]
    manifest["runtime_image_digest"] = release["service_image_digests"].get(manifest["tool_id"])
    return manifest


@router.get("/health", tags=["platform"], summary="Platform liveness")
async def health() -> JSONResponse:
    return JSONResponse({"status": "UP", "service": "canonical-algorithm-platform"})


@router.get("/ready", tags=["platform"], summary="Platform readiness")
async def ready() -> JSONResponse:
    is_ready, checks = await _readiness()
    return JSONResponse(
        {"status": "READY" if is_ready else "NOT_READY", "checks": checks},
        status_code=200 if is_ready else 503,
    )


@router.get("/version", tags=["platform"], summary="Platform release identity")
async def version() -> JSONResponse:
    release = platform_release_identity()
    release["services"] = [
        {
            "algorithm_key": manifest["tool_id"],
            "algorithm_version": manifest["algorithm_version"],
            "algorithm_manifest_fingerprint": stable_manifest_sha256(manifest),
            "runtime_image_digest": release["service_image_digests"].get(manifest["tool_id"]),
        }
        for manifest in list_tools(algorithm_commit=str(release["git_commit"]))
    ]
    return JSONResponse(release)


@router.get("/algorithms", tags=["platform"], summary="Canonical algorithm catalog")
async def algorithms(_principal: PlatformPrincipal = Depends(_require_service_identity)) -> JSONResponse:
    values = [_manifest(item["tool_id"]) for item in list_tools()]
    return JSONResponse({"tool_contract_version": "1", "algorithms": values, "total": len(values)})


@router.get("/algorithms/{algorithm_key}", tags=["platform"], summary="Canonical algorithm manifest")
async def algorithm_manifest(
    algorithm_key: str, _principal: PlatformPrincipal = Depends(_require_service_identity)
) -> JSONResponse:
    try:
        return JSONResponse(_manifest(algorithm_key))
    except ToolContractError as exc:
        raise HTTPException(status_code=404, detail=exc.as_error()["error"]) from exc


def _provider_url_is_governed(url: str) -> bool:
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return False
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, None, type=socket.SOCK_STREAM)}
        return bool(addresses) and all(
            not (
                (ip := ipaddress.ip_address(address)).is_private
                or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified or ip.is_multicast
            )
            for address in addresses
        )
    except (OSError, ValueError):
        return False


@router.get(
    "/algorithms/satellite_fertilization/provider-health",
    tags=["platform"],
    summary="Satellite acquisition provider health",
)
async def satellite_provider_health(
    _principal: PlatformPrincipal = Depends(_require_service_identity),
) -> JSONResponse:
    """Report acquisition health without coupling cached-scene computation to it."""

    url = os.environ.get("STAC_API_URL", "").strip()
    payload: dict[str, Any] = {
        "provider": "STAC",
        "endpoint": redact_uri(url) if url else None,
        "provider_status": "NOT_CONFIGURED",
        "cached_computation_ready": coordinator.ready(),
        "required_for_cached_computation": False,
        "latency_ms": None,
    }
    if not url:
        return JSONResponse(payload, status_code=503)
    governed = await asyncio.to_thread(_provider_url_is_governed, url)
    if not governed:
        payload.update({"provider_status": "MISCONFIGURED", "error_code": "PROVIDER_ENDPOINT_NOT_GOVERNED"})
        return JSONResponse(payload, status_code=503)
    started = time.monotonic()
    try:
        import httpx
        async with httpx.AsyncClient(follow_redirects=False, timeout=5) as client:
            response = await client.get(url, headers={"Accept": "application/json"})
        payload["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        payload["provider_status"] = "UP" if 200 <= response.status_code < 400 else "DOWN"
        payload["http_status"] = response.status_code
    except Exception as exc:
        payload.update({
            "provider_status": "DOWN",
            "latency_ms": round((time.monotonic() - started) * 1000, 1),
            "error_code": type(exc).__name__,
        })
    return JSONResponse(payload, status_code=200 if payload["provider_status"] == "UP" else 503)


@router.post("/algorithms/{algorithm_key}/jobs", tags=["platform-jobs"], summary="Submit an algorithm job")
async def submit_job(
    algorithm_key: str,
    payload: dict[str, Any],
    principal: PlatformPrincipal = Depends(_require_service_identity),
) -> JSONResponse:
    try:
        record, created = await coordinator.submit_job(
            algorithm_key, payload,
            consumer_id=principal.consumer_id, request_id=principal.request_id, trace_id=principal.trace_id,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=_error_detail(
                "INVALID_INPUT", str(exc), code="IDEMPOTENCY_CONFLICT", request_id=principal.request_id
            ),
        ) from exc
    except ToolContractError as exc:
        raise HTTPException(status_code=422, detail=exc.as_error(request_id=principal.request_id)["error"]) from exc
    logger.info(json.dumps({
        "event": "platform_job_submitted", "job_id": record["job_id"],
        "algorithm_key": record["algorithm_key"], "consumer_id": principal.consumer_id,
        "request_id": principal.request_id, "trace_id": principal.trace_id,
        "status": record["status"], "stage": record["stage"], "duration_ms": None,
        "resource_estimate": record["provenance"].get("resource_estimate"),
        "actual_peak_resource": {}, "artifact_ids": [], "error_code": None,
        "idempotent": not created,
    }))
    return JSONResponse(record, status_code=202 if created else 200)


@router.get("/jobs/{job_id}", tags=["platform-jobs"], summary="Get job status")
async def get_job(job_id: str, principal: PlatformPrincipal = Depends(_require_service_identity)) -> JSONResponse:
    record = await coordinator.get(job_id)
    if record is None or record["consumer_id"] != principal.consumer_id:
        raise HTTPException(status_code=404, detail=_error_detail(
            "INVALID_INPUT", "job not found", code="JOB_NOT_FOUND", request_id=principal.request_id
        ))
    return JSONResponse(record)


@router.get("/jobs/{job_id}/result", tags=["platform-jobs"], summary="Get terminal job result")
async def get_job_result(job_id: str, principal: PlatformPrincipal = Depends(_require_service_identity)) -> JSONResponse:
    record = await coordinator.get(job_id)
    if record is None or record["consumer_id"] != principal.consumer_id:
        raise HTTPException(status_code=404, detail=_error_detail(
            "INVALID_INPUT", "job not found", code="JOB_NOT_FOUND", request_id=principal.request_id
        ))
    result = await coordinator.result(job_id)
    assert result is not None
    status, value = result
    if status not in {"SUCCEEDED", "FAILED", "CANCELLED"}:
        return JSONResponse({"job_id": job_id, "status": status, "result": None}, status_code=202)
    return JSONResponse({"job_id": job_id, "status": status, "result": value})


@router.post("/jobs/{job_id}/cancel", tags=["platform-jobs"], summary="Cancel a running job")
async def cancel_job(job_id: str, principal: PlatformPrincipal = Depends(_require_service_identity)) -> JSONResponse:
    record = await coordinator.get(job_id)
    if record is None or record["consumer_id"] != principal.consumer_id:
        raise HTTPException(status_code=404, detail=_error_detail(
            "INVALID_INPUT", "job not found", code="JOB_NOT_FOUND", request_id=principal.request_id
        ))
    updated, accepted = await coordinator.cancel(job_id)
    return JSONResponse({"accepted": accepted, "job": updated}, status_code=202 if accepted else 200)


@router.post("/algorithms/{algorithm_key}/batches", tags=["platform-batches"], summary="Submit a canonical batch")
async def submit_batch(
    algorithm_key: str,
    payload: dict[str, Any],
    principal: PlatformPrincipal = Depends(_require_service_identity),
) -> JSONResponse:
    try:
        record, created = await coordinator.submit_batch(
            algorithm_key, payload,
            consumer_id=principal.consumer_id, request_id=principal.request_id, trace_id=principal.trace_id,
        )
    except IdempotencyConflict as exc:
        raise HTTPException(status_code=409, detail=_error_detail(
            "INVALID_INPUT", str(exc), code="IDEMPOTENCY_CONFLICT", request_id=principal.request_id
        )) from exc
    except ToolContractError as exc:
        raise HTTPException(status_code=422, detail=exc.as_error(request_id=principal.request_id)["error"]) from exc
    logger.info(json.dumps({
        "event": "platform_batch_submitted", "batch_id": record["batch_id"],
        "algorithm_key": record["algorithm_key"], "consumer_id": principal.consumer_id,
        "request_id": principal.request_id, "trace_id": principal.trace_id,
        "status": record["status"], "stage": record["stage"], "duration_ms": None,
        "resource_estimate": record["provenance"].get("resource_estimate"),
        "actual_peak_resource": {}, "artifact_ids": [], "error_code": None,
        "idempotent": not created,
    }))
    return JSONResponse(record, status_code=202 if created else 200)


@router.get("/batches/{batch_id}", tags=["platform-batches"], summary="Get batch status")
async def get_batch(batch_id: str, principal: PlatformPrincipal = Depends(_require_service_identity)) -> JSONResponse:
    record = await coordinator.get(batch_id, batch=True)
    if record is None or record["consumer_id"] != principal.consumer_id:
        raise HTTPException(status_code=404, detail=_error_detail(
            "INVALID_INPUT", "batch not found", code="BATCH_NOT_FOUND", request_id=principal.request_id
        ))
    return JSONResponse(record)


@router.get("/batches/{batch_id}/result", tags=["platform-batches"], summary="Get terminal batch result")
async def get_batch_result(batch_id: str, principal: PlatformPrincipal = Depends(_require_service_identity)) -> JSONResponse:
    record = await coordinator.get(batch_id, batch=True)
    if record is None or record["consumer_id"] != principal.consumer_id:
        raise HTTPException(status_code=404, detail=_error_detail(
            "INVALID_INPUT", "batch not found", code="BATCH_NOT_FOUND", request_id=principal.request_id
        ))
    result = await coordinator.result(batch_id, batch=True)
    assert result is not None
    status, value = result
    return JSONResponse({"batch_id": batch_id, "status": status, "result": value}, status_code=200 if status in {"SUCCEEDED", "FAILED", "CANCELLED"} else 202)


@router.post("/batches/{batch_id}/cancel", tags=["platform-batches"], summary="Cancel a running batch")
async def cancel_batch(batch_id: str, principal: PlatformPrincipal = Depends(_require_service_identity)) -> JSONResponse:
    record = await coordinator.get(batch_id, batch=True)
    if record is None or record["consumer_id"] != principal.consumer_id:
        raise HTTPException(status_code=404, detail=_error_detail(
            "INVALID_INPUT", "batch not found", code="BATCH_NOT_FOUND", request_id=principal.request_id
        ))
    updated, accepted = await coordinator.cancel(batch_id)
    return JSONResponse({"accepted": accepted, "batch": updated}, status_code=202 if accepted else 200)


@router.get("/artifacts/{artifact_id}", tags=["platform-artifacts"], summary="Download a governed artifact")
async def download_artifact(
    artifact_id: str, principal: PlatformPrincipal = Depends(_require_service_identity)
) -> StreamingResponse:
    artifact = await coordinator.artifact(artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail=_error_detail(
            "INVALID_INPUT", "artifact not found", code="ARTIFACT_NOT_FOUND", request_id=principal.request_id
        ))
    owner = await coordinator.get(str(artifact["job_id"]), batch=False)
    if owner is None:
        owner = await coordinator.get(str(artifact["job_id"]), batch=True)
    if owner is None or owner["consumer_id"] != principal.consumer_id:
        raise HTTPException(status_code=404, detail=_error_detail(
            "INVALID_INPUT", "artifact not found", code="ARTIFACT_NOT_FOUND", request_id=principal.request_id
        ))
    metadata = artifact["metadata"]
    return StreamingResponse(
        open_artifact_stream(str(artifact["storage_uri"])),
        media_type=metadata.get("content_type") or "application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename={metadata.get('name') or artifact_id}"},
    )


@router.get("/metrics", tags=["platform"], summary="Minimal Prometheus metrics")
async def metrics(_principal: PlatformPrincipal = Depends(_require_service_identity)) -> PlainTextResponse:
    lines = [
        "# TYPE rice_algorithm_platform_jobs_total counter",
        *[
            f'rice_algorithm_platform_jobs_total{{outcome="{name.removesuffix("_total")}"}} {value}'
            for name, value in sorted(coordinator.metrics().items())
        ],
    ]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


async def startup() -> None:
    await coordinator.startup()


async def shutdown() -> None:
    await coordinator.shutdown()


__all__ = ["router", "startup", "shutdown", "coordinator"]
