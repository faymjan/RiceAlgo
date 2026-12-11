"""Execution coordinator for the Canonical Algorithm Platform API.

The coordinator reuses Unified Tool Contract V1 and ``UnifiedToolClient``.  It
does not contain scientific code: it materializes governed assets, invokes the
existing service adapter, persists lifecycle metadata, forwards real cancel,
and promotes only terminal valid artifacts.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import mimetypes
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Mapping

from .asset_contract import (
    AssetPolicy,
    materialized_request,
    redact_asset_request,
    redact_uri,
    sanitize_public_result,
    validate_cloud_request,
)
from .platform_store import PlatformJobStore, TERMINAL_STATUSES, utc_now
from .runtime_identity import SOURCE_REPOSITORY, runtime_source_identity, stable_manifest_sha256
from .tool_contract_v1 import (
    ToolContractError,
    build_error,
    build_result_envelope,
    canonical_tool_id,
    get_manifest,
    normalize_artifact,
    normalize_batch_request,
    normalize_request,
    request_fingerprint,
)
from .tool_sdk_v1 import UnifiedToolClient


logger = logging.getLogger(__name__)


def _hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _result_artifact_candidates(value: Any) -> list[Mapping[str, Any]]:
    candidates: list[Mapping[str, Any]] = []
    if isinstance(value, Mapping):
        artifacts = value.get("artifacts")
        if isinstance(artifacts, list):
            candidates.extend(item for item in artifacts if isinstance(item, Mapping))
        for key, child in value.items():
            if key != "artifacts":
                candidates.extend(_result_artifact_candidates(child))
    elif isinstance(value, list):
        for child in value:
            candidates.extend(_result_artifact_candidates(child))
    return candidates


def service_base_urls() -> dict[str, str]:
    return {
        "cultivation": os.environ.get("CULTIVATION_SERVICE_URL", "http://127.0.0.1:18001"),
        "rgb_fertilization": os.environ.get("RGB_SERVICE_URL", "http://127.0.0.1:18256"),
        "multispectral_fertilization": os.environ.get("M3M_SERVICE_URL", "http://127.0.0.1:18255"),
        "satellite_fertilization": os.environ.get("SATELLITE_SERVICE_URL", "http://127.0.0.1:24255"),
        "phenology": os.environ.get("PHENOLOGY_SERVICE_URL", "http://127.0.0.1:19094"),
    }


def platform_release_identity() -> dict[str, Any]:
    identity = runtime_source_identity(__file__)
    commit = str(identity["source_commit"])
    release = os.environ.get("PLATFORM_RELEASE", "").strip() or f"dev-{commit[:12]}"
    service_digests = {
        "cultivation": os.environ.get("CULTIVATION_IMAGE_DIGEST") or None,
        "rgb_fertilization": os.environ.get("RGB_IMAGE_DIGEST") or None,
        "multispectral_fertilization": os.environ.get("M3M_IMAGE_DIGEST") or None,
        "satellite_fertilization": os.environ.get("SATELLITE_IMAGE_DIGEST") or None,
        "phenology": os.environ.get("PHENOLOGY_ADAPTER_IMAGE_DIGEST") or None,
    }
    return {
        "platform_release": release,
        "git_repository": SOURCE_REPOSITORY,
        "git_commit": commit,
        "gateway_image_digest": os.environ.get("PLATFORM_GATEWAY_IMAGE_DIGEST") or None,
        "service_image_digests": service_digests,
        "tool_contract_version": "1",
    }


def _initial_provenance(tool_id: str, request: Mapping[str, Any]) -> dict[str, Any]:
    release = platform_release_identity()
    service_digests = release.pop("service_image_digests")
    manifest = get_manifest(tool_id, algorithm_commit=str(release["git_commit"]))
    assets = []
    for raw in request.get("inputs") or []:
        assets.append({
            "asset_id": raw.get("asset_id"),
            "uri": redact_uri(raw.get("reference") or raw.get("uri") or raw.get("object_ref")),
            "sha256": raw.get("sha256") or raw.get("checksum"),
            "size_bytes": raw.get("size_bytes"),
            "content_type": raw.get("content_type"),
            "crs": raw.get("crs"),
            "bounds": raw.get("bounds"),
            "bands": deepcopy(raw.get("bands")),
            "acquired_at": raw.get("acquired_at"),
            "provenance": deepcopy(raw.get("provenance") or raw.get("source")),
        })
    parameters = deepcopy(dict(request.get("parameters") or {}))
    provenance = {
        **release,
        "runtime_image_digest": service_digests.get(tool_id),
        "algorithm_key": tool_id,
        "tool_id": tool_id,
        "service_id": tool_id,
        "algorithm_version": manifest["algorithm_version"],
        "algorithm_manifest_fingerprint": stable_manifest_sha256(manifest),
        "input_provenance": assets,
        "parameter_snapshot": parameters,
        "parameter_hash": _hash(parameters),
        "output_provenance": [],
        "resource_estimate": deepcopy(manifest["resource"]),
        "actual_peak_resource": {},
        "origin_type": "EXTERNAL_BLACKBOX" if tool_id == "phenology" else "CANONICAL_INTERNAL",
    }
    if tool_id == "phenology":
        provenance.update({
            "external_service_version": manifest["external_service_version"],
            "wrapper_commit": manifest["wrapper_commit"],
            "known_limitations": deepcopy(manifest["known_limitations"]),
        })
    return provenance


class PlatformCoordinator:
    def __init__(
        self,
        store: PlatformJobStore | None = None,
        client: UnifiedToolClient | None = None,
        asset_policy: AssetPolicy | None = None,
    ) -> None:
        self.store = store or PlatformJobStore()
        self.client = client or UnifiedToolClient(
            service_base_urls(),
            api_key=os.environ.get("INTERNAL_ALGORITHM_API_KEY") or None,
            timeout_seconds=float(os.environ.get("PLATFORM_DOWNSTREAM_TIMEOUT_SECONDS", "3600")),
        )
        self.asset_policy = asset_policy or AssetPolicy.from_env()
        self.poll_seconds = max(0.05, float(os.environ.get("PLATFORM_POLL_SECONDS", "2")))
        self._heavy_semaphore = asyncio.Semaphore(
            max(1, int(os.environ.get("PLATFORM_GLOBAL_HEAVY_CONCURRENCY", "1")))
        )
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._tasks_lock = threading.Lock()
        self._metrics = {
            "submitted_total": 0,
            "succeeded_total": 0,
            "failed_total": 0,
            "cancelled_total": 0,
        }

    async def startup(self) -> None:
        await asyncio.to_thread(self.store.initialize)
        release = platform_release_identity()
        await asyncio.to_thread(self.store.record_release, str(release["platform_release"]), release)
        for record in await asyncio.to_thread(self.store.recoverable):
            if record.get("external_task_id"):
                self._schedule(record["job_id"], None)
            else:
                error = build_error(
                    category="WORKER_UNAVAILABLE",
                    message="gateway restarted before downstream accepted the task; safe resubmission may use the same idempotency key",
                    detail={"code": "GATEWAY_RESTART_BEFORE_DISPATCH"},
                    retryable=True,
                )["error"]
                updated = await asyncio.to_thread(
                    self.store.update,
                    record["job_id"],
                    status="FAILED",
                    stage="RESTART_RECOVERY",
                    finished_at=utc_now(),
                    error_json=error,
                )
                self._log_terminal(
                    updated,
                    status="FAILED",
                    stage="RESTART_RECOVERY",
                    error_code="GATEWAY_RESTART_BEFORE_DISPATCH",
                )

    async def shutdown(self) -> None:
        # Do not forge cancellation on shutdown. Non-terminal rows remain durable
        # and are resumed from their downstream task id at the next startup.
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def ready(self) -> bool:
        return self.store.ready()

    def metrics(self) -> dict[str, int]:
        return dict(self._metrics)

    @staticmethod
    def _duration_ms(record: Mapping[str, Any] | None) -> float | None:
        raw = (record or {}).get("started_at")
        if not raw:
            return None
        try:
            started = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return round((datetime.now(timezone.utc) - started).total_seconds() * 1000, 1)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _actual_peak_resource(result: Mapping[str, Any]) -> dict[str, Any]:
        metrics = result.get("metrics") if isinstance(result.get("metrics"), Mapping) else {}
        return {
            key: metrics[key]
            for key in ("peak_rss_mib", "peak_memory_mib", "temp_peak_mib", "peak_temp_mib")
            if key in metrics
        }

    def _log_terminal(
        self,
        record: Mapping[str, Any] | None,
        *,
        status: str,
        stage: str = "FINALIZING",
        artifact_ids: list[str] | None = None,
        error_code: str | None = None,
        actual_peak_resource: Mapping[str, Any] | None = None,
    ) -> None:
        provenance = dict((record or {}).get("provenance") or {})
        logger.info(json.dumps({
            "event": "platform_job_terminal",
            "job_id": (record or {}).get("job_id"),
            "algorithm_key": (record or {}).get("algorithm_key"),
            "consumer_id": (record or {}).get("consumer_id"),
            "request_id": (record or {}).get("request_id"),
            "trace_id": (record or {}).get("trace_id"),
            "status": status,
            "stage": stage,
            "duration_ms": self._duration_ms(record),
            "resource_estimate": provenance.get("resource_estimate"),
            "actual_peak_resource": dict(actual_peak_resource or {}),
            "artifact_ids": artifact_ids or [],
            "error_code": error_code,
        }, ensure_ascii=False))

    def _schedule(self, job_id: str, request: Mapping[str, Any] | None) -> None:
        with self._tasks_lock:
            current = self._tasks.get(job_id)
            if current and not current.done():
                return
            task = asyncio.create_task(self._run(job_id, deepcopy(dict(request)) if request else None))
            self._tasks[job_id] = task
            task.add_done_callback(lambda _task, key=job_id: self._tasks.pop(key, None))

    async def submit_job(
        self,
        tool_id: Any,
        request: Mapping[str, Any],
        *,
        consumer_id: str,
        request_id: str,
        trace_id: str,
    ) -> tuple[dict[str, Any], bool]:
        canonical = normalize_request({**dict(request), "request_id": request_id}, tool_id=tool_id)
        canonical["request_id"] = request_id
        validate_cloud_request(canonical, self.asset_policy)
        fingerprint = request_fingerprint(canonical)
        idempotency_key = str(canonical["execution"]["idempotency_key"])
        provenance = _initial_provenance(canonical["tool_id"], canonical)
        record, created = await asyncio.to_thread(
            self.store.create,
            kind="JOB",
            algorithm_key=canonical["tool_id"],
            consumer_id=consumer_id,
            request_id=request_id,
            trace_id=trace_id,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint,
            durable_request=redact_asset_request(canonical),
            provenance=provenance,
        )
        if created:
            self._metrics["submitted_total"] += 1
            self._schedule(record["job_id"], canonical)
        return self.public_record(record), created

    async def submit_batch(
        self,
        tool_id: Any,
        request: Mapping[str, Any],
        *,
        consumer_id: str,
        request_id: str,
        trace_id: str,
    ) -> tuple[dict[str, Any], bool]:
        canonical = normalize_batch_request({**dict(request), "batch_request_id": request_id}, tool_id=tool_id)
        canonical["batch_request_id"] = request_id
        validate_cloud_request(canonical, self.asset_policy)
        fingerprint = _hash({"tool_id": canonical["tool_id"], "items": canonical["items"], "context": canonical["context"]})
        idempotency_key = str(canonical["execution"]["idempotency_key"])
        provenance = _initial_provenance(canonical["tool_id"], {"parameters": {}, "inputs": []})
        record, created = await asyncio.to_thread(
            self.store.create,
            kind="BATCH",
            algorithm_key=canonical["tool_id"],
            consumer_id=consumer_id,
            request_id=request_id,
            trace_id=trace_id,
            idempotency_key=idempotency_key,
            request_fingerprint=fingerprint,
            durable_request=redact_asset_request(canonical),
            provenance=provenance,
        )
        if created:
            self._metrics["submitted_total"] += 1
            self._schedule(record["job_id"], canonical)
        return self.public_record(record, batch=True), created

    async def _run(self, job_id: str, request: Mapping[str, Any] | None) -> None:
        record = await asyncio.to_thread(self.store.get, job_id)
        if record is None or record["status"] in TERMINAL_STATUSES:
            return
        try:
            resource_class = get_manifest(record["algorithm_key"])["resource_class"]
            if resource_class == "HEAVY_RASTER":
                await asyncio.to_thread(self.store.update, job_id, stage="WAITING_FOR_GLOBAL_ADMISSION")
                async with self._heavy_semaphore:
                    await self._run_job(record, request)
            elif record["kind"] == "BATCH":
                await self._run_batch(record, request)
            else:
                await self._run_job(record, request)
        except asyncio.CancelledError:
            raise
        except ToolContractError as exc:
            await self._fail(job_id, exc.category, str(exc), exc.detail)
        except Exception as exc:  # fail closed; do not expose exception internals
            logger.exception(json.dumps({
                "event": "platform_job_failed", "job_id": job_id,
                "algorithm_key": record.get("algorithm_key"), "error_type": type(exc).__name__,
            }))
            await self._fail(job_id, "INTERNAL_ERROR", "algorithm platform execution failed", {"error_type": type(exc).__name__})

    async def _run_job(self, record: Mapping[str, Any], request: Mapping[str, Any] | None) -> None:
        job_id = str(record["job_id"])
        tool = str(record["algorithm_key"])
        external_id = record.get("external_task_id")
        if not external_id:
            if request is None:
                raise ToolContractError("WORKER_UNAVAILABLE", "restart recovery lacks downstream task id")
            current = await asyncio.to_thread(self.store.get, job_id)
            if current and current.get("cancel_requested"):
                await self._cancelled(job_id)
                return
            await asyncio.to_thread(
                self.store.update, job_id, status="RUNNING", stage="MATERIALIZING_INPUT",
                progress=2, started_at=utc_now(),
            )
            with materialized_request(request, policy=self.asset_policy) as local_request:
                current = await asyncio.to_thread(self.store.get, job_id)
                if current and current.get("cancel_requested"):
                    await self._cancelled(job_id)
                    return
                await asyncio.to_thread(self.store.update, job_id, stage="SUBMITTING", progress=5)
                submitted = await asyncio.to_thread(self.client.submit_task, local_request, tool_id=tool)
                external_id = str(submitted["task_id"])
                downstream_status = str(submitted.get("status") or "QUEUED").upper()
                await asyncio.to_thread(
                    self.store.update, job_id, external_task_id=external_id,
                    status="RUNNING" if downstream_status in TERMINAL_STATUSES else downstream_status,
                    stage="FINALIZING" if downstream_status in TERMINAL_STATUSES else "QUEUED",
                    progress=8,
                )
                if downstream_status == "SUCCEEDED":
                    result = await asyncio.to_thread(self.client.get_result, tool, external_id)
                    await self._succeed(job_id, tool, result)
                    return
        await self._poll_job(job_id, tool, str(external_id))

    async def _poll_job(self, job_id: str, tool: str, external_id: str) -> None:
        cancel_forwarded = False
        while True:
            current = await asyncio.to_thread(self.store.get, job_id)
            if current is None or current["status"] in TERMINAL_STATUSES:
                return
            if current.get("cancel_requested") and not cancel_forwarded:
                await asyncio.to_thread(self.client.cancel_task, tool, external_id)
                cancel_forwarded = True
            progress = await asyncio.to_thread(self.client.get_task, tool, external_id)
            status = str(progress["status"]).upper()
            await asyncio.to_thread(
                self.store.update,
                job_id,
                status="RUNNING" if status in TERMINAL_STATUSES else status,
                stage=("FINALIZING" if status in TERMINAL_STATUSES else progress.get("current_stage"))
                    or ("CANCEL_REQUESTED" if cancel_forwarded else "RUNNING"),
                progress=float(progress.get("progress_percent") or 0),
            )
            if status == "SUCCEEDED":
                result = await asyncio.to_thread(self.client.get_result, tool, external_id)
                await self._succeed(job_id, tool, result)
                return
            if status == "FAILED":
                raise ToolContractError("INTERNAL_ERROR", "downstream algorithm task failed")
            if status == "CANCELLED":
                await self._cancelled(job_id)
                return
            await asyncio.sleep(self.poll_seconds)

    async def _run_batch(self, record: Mapping[str, Any], request: Mapping[str, Any] | None) -> None:
        job_id = str(record["job_id"])
        tool = str(record["algorithm_key"])
        external_id = record.get("external_task_id")
        if not external_id:
            if request is None:
                raise ToolContractError("WORKER_UNAVAILABLE", "restart recovery lacks downstream batch id")
            await asyncio.to_thread(
                self.store.update, job_id, status="RUNNING", stage="SUBMITTING", progress=2, started_at=utc_now()
            )
            submitted = await asyncio.to_thread(self.client.submit_batch, request, tool_id=tool)
            external_id = str(submitted["batch_id"])
            downstream_status = str(submitted.get("status") or "QUEUED").upper()
            await asyncio.to_thread(
                self.store.update, job_id, external_task_id=external_id,
                status="RUNNING" if downstream_status in TERMINAL_STATUSES else downstream_status,
                stage="FINALIZING" if downstream_status in TERMINAL_STATUSES else "QUEUED",
                progress=5,
            )
        cancel_forwarded = False
        while True:
            current = await asyncio.to_thread(self.store.get, job_id)
            if current is None or current["status"] in TERMINAL_STATUSES:
                return
            if current.get("cancel_requested") and not cancel_forwarded:
                await asyncio.to_thread(self.client.cancel_batch, tool, str(external_id))
                cancel_forwarded = True
            status_data = await asyncio.to_thread(self.client.get_batch, tool, str(external_id))
            status = str(status_data.get("status") or "RUNNING").upper()
            progress = float(status_data.get("progress") or status_data.get("progress_percent") or 0)
            await asyncio.to_thread(
                self.store.update,
                job_id,
                status="RUNNING" if status in TERMINAL_STATUSES else status,
                stage="FINALIZING" if status in TERMINAL_STATUSES else status_data.get("stage") or "RUNNING",
                progress=progress,
            )
            if status == "SUCCEEDED":
                result = await asyncio.to_thread(self.client.get_batch_result, tool, str(external_id))
                await self._succeed(job_id, tool, result)
                return
            if status == "FAILED":
                raise ToolContractError("INTERNAL_ERROR", "downstream algorithm batch failed")
            if status == "CANCELLED":
                await self._cancelled(job_id)
                return
            await asyncio.sleep(self.poll_seconds)

    async def cancel(self, job_id: str) -> tuple[dict[str, Any] | None, bool]:
        current = await asyncio.to_thread(self.store.get, job_id)
        if current is None:
            return None, False
        if current["status"] in TERMINAL_STATUSES:
            return self.public_record(current, batch=current["kind"] == "BATCH"), False
        updated = await asyncio.to_thread(self.store.request_cancel, job_id)
        if updated and not updated.get("external_task_id"):
            # Work not accepted by the algorithm service yet: preventing submit is
            # the real cancellation path.
            await self._cancelled(job_id)
            updated = await asyncio.to_thread(self.store.get, job_id)
        return self.public_record(updated, batch=bool(updated and updated["kind"] == "BATCH")), True

    async def _succeed(self, job_id: str, tool: str, raw_result: Mapping[str, Any]) -> None:
        current = await asyncio.to_thread(self.store.get, job_id)
        if current and current.get("cancel_requested"):
            # The downstream service won the terminal race. Preserve its genuine
            # success; a late cancel must never roll a terminal result backward.
            pass
        result = deepcopy(dict(raw_result or {}))
        if result.get("status") != "SUCCEEDED" or result.get("tool_contract_version") != "1":
            result = build_result_envelope(
                tool_id=tool,
                task_id=str((current or {}).get("external_task_id") or job_id),
                domain_result=result,
            )
        artifacts = await self._promote_artifacts(job_id, tool, result)
        result = sanitize_public_result(result)
        provenance = dict((current or {}).get("provenance") or {})
        provenance["output_provenance"] = [
            {"artifact_id": item["artifact_id"], "sha256": item.get("checksum"), "size_bytes": item.get("size_bytes")}
            for item in artifacts
        ]
        actual_peak_resource = self._actual_peak_resource(result)
        provenance["actual_peak_resource"] = actual_peak_resource
        provenance["completed_at"] = utc_now()
        result["task_id"] = job_id
        result["algorithm_key"] = tool
        result["artifacts"] = artifacts
        result["provenance"] = {**dict(result.get("provenance") or {}), **provenance}
        await asyncio.to_thread(
            self.store.update, job_id, status="SUCCEEDED", stage="FINALIZING", progress=100,
            result_json=result, provenance_json=provenance, error_json=None, finished_at=utc_now(),
        )
        self._metrics["succeeded_total"] += 1
        self._log_terminal(
            current,
            status="SUCCEEDED",
            artifact_ids=[item["artifact_id"] for item in artifacts],
            actual_peak_resource=actual_peak_resource,
        )

    async def _promote_artifacts(self, job_id: str, tool: str, result: Mapping[str, Any]) -> list[dict[str, Any]]:
        promoted: list[dict[str, Any]] = []
        seen_references: set[str] = set()
        for raw in _result_artifact_candidates(result):
            if str(raw.get("validity") or "VALID").upper() != "VALID":
                continue
            reference = raw.get("reference")
            if not reference or not str(reference).startswith("/"):
                # Never fetch an arbitrary output URL supplied by a downstream
                # payload. Relative references are resolved only against the
                # configured internal service URL.
                continue
            if str(reference) in seen_references:
                continue
            seen_references.add(str(reference))
            promoted.append(await self._copy_downstream_artifact(job_id, tool, raw))
        # Every successful platform result gets a durable evidence JSON artifact,
        # even when the legacy service exposes no downloadable artifact list.
        record = await asyncio.to_thread(self.store.get, job_id)
        evidence = json.dumps(
            {
                "tool_contract_version": "1",
                "job_id": job_id,
                "tool_id": tool,
                "domain_result": sanitize_public_result(result.get("domain_result", {})),
                "provenance": (record or {}).get("provenance") or {},
            },
            ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
        ).encode("utf-8")
        promoted.append(await self._store_bytes_artifact(
            job_id, tool, "result.json", evidence, "application/json", "REPORT_JSON", "EVIDENCE"
        ))
        return promoted

    async def _copy_downstream_artifact(
        self, job_id: str, tool: str, raw: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("artifact promotion requires httpx") from exc
        reference = str(raw["reference"])
        base = self.client.base_urls[canonical_tool_id(tool)]
        display_name = Path(str(raw.get("name") or reference.split("?", 1)[0])).name or "artifact.bin"
        source_key = f"{raw.get('artifact_id') or ''}|{reference}|{display_name}"
        file_name = f"{hashlib.sha256(source_key.encode()).hexdigest()[:12]}-{display_name}"
        max_bytes = int(os.environ.get("ARTIFACT_MAX_SIZE_BYTES", str(16 * 1024**3)))
        self.asset_policy.staging_root.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix="platform_output_", dir=str(self.asset_policy.staging_root))
        os.close(fd)
        temporary_path = Path(temporary)
        try:
            size = 0
            with httpx.stream(
                "GET", base.rstrip("/") + reference,
                headers={"X-API-Key": self.client.api_key} if self.client.api_key else {},
                timeout=float(os.environ.get("PLATFORM_DOWNSTREAM_TIMEOUT_SECONDS", "3600")),
                follow_redirects=False,
            ) as response:
                if response.status_code >= 400:
                    raise ToolContractError("INTERNAL_ERROR", "required downstream artifact could not be promoted")
                with temporary_path.open("wb") as output:
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise ToolContractError("RESOURCE_LIMIT", "output artifact exceeds ARTIFACT_MAX_SIZE_BYTES")
                        output.write(chunk)
            return await self._store_path_artifact(
                job_id, tool, file_name, temporary_path, {**dict(raw), "name": display_name}
            )
        finally:
            temporary_path.unlink(missing_ok=True)

    async def _store_path_artifact(
        self, job_id: str, tool: str, file_name: str, source: Path, raw: Mapping[str, Any]
    ) -> dict[str, Any]:
        from .artifact_storage import save_artifact_from_path
        storage = await asyncio.to_thread(
            save_artifact_from_path,
            algorithm_key=tool,
            job_id=job_id,
            file_name=file_name,
            source_path=source,
            mime_type=raw.get("mime_type") or mimetypes.guess_type(file_name)[0],
        )
        return await self._register_artifact(job_id, raw, storage, file_name)

    async def _store_bytes_artifact(
        self,
        job_id: str,
        tool: str,
        file_name: str,
        data: bytes,
        content_type: str,
        artifact_type: str,
        role: str,
    ) -> dict[str, Any]:
        from .artifact_storage import save_artifact
        storage = await asyncio.to_thread(
            save_artifact,
            algorithm_key=tool,
            job_id=job_id,
            file_name=file_name,
            data=data,
            mime_type=content_type,
        )
        return await self._register_artifact(
            job_id,
            {"artifact_type": artifact_type, "role": role, "mime_type": content_type, "validity": "VALID"},
            storage,
            file_name,
        )

    async def _register_artifact(
        self, job_id: str, raw: Mapping[str, Any], storage: Mapping[str, Any], file_name: str
    ) -> dict[str, Any]:
        source_artifact_id = str(raw.get("artifact_id") or "")
        artifact_identity = f"{job_id}|{source_artifact_id}|{raw.get('reference') or ''}|{file_name}"
        artifact_id = f"artifact-{hashlib.sha256(artifact_identity.encode()).hexdigest()[:24]}"
        retention_class = "EVIDENCE" if str(raw.get("role") or "").upper() == "EVIDENCE" else "RESULT"
        retention_days = max(
            1,
            int(os.environ.get(f"ARTIFACT_{retention_class}_RETENTION_DAYS", "90" if retention_class == "EVIDENCE" else "30")),
        )
        expires = (datetime.now(timezone.utc) + timedelta(days=retention_days)).isoformat().replace("+00:00", "Z")
        normalized = normalize_artifact({
            **dict(raw),
            "artifact_id": artifact_id,
            "name": raw.get("name") or raw.get("display_name") or file_name,
            "reference": f"/artifacts/{artifact_id}",
            "checksum": storage["checksum_sha256"],
            "size_bytes": storage["size_bytes"],
            "created_at": utc_now(),
            "validity": "VALID",
        }, task_id=job_id)
        normalized.update({
            "content_type": normalized.pop("mime_type"),
            "object_ref": f"artifact:{artifact_id}",
            "expires_at": expires,
            "retention_class": retention_class,
            "provenance": {"job_id": job_id, "source_artifact_id": source_artifact_id or None},
        })
        await asyncio.to_thread(
            self.store.add_artifact,
            artifact_id=artifact_id,
            job_id=job_id,
            metadata=normalized,
            storage_uri=str(storage["storage_uri"]),
            retention_class=retention_class,
            expires_at=expires,
        )
        return normalized

    async def _fail(self, job_id: str, category: str, message: str, detail: Mapping[str, Any] | None = None) -> None:
        await self._discard_partial_artifacts(job_id)
        error = build_error(category=category, message=message, detail=detail)["error"]
        await asyncio.to_thread(
            self.store.update, job_id, status="FAILED", stage="FINALIZING", error_json=error, finished_at=utc_now()
        )
        self._metrics["failed_total"] += 1
        self._log_terminal(
            await asyncio.to_thread(self.store.get, job_id), status="FAILED", error_code=str(error.get("code"))
        )

    async def _discard_partial_artifacts(self, job_id: str) -> None:
        """Make artifacts from a non-successful promotion attempt unreachable."""
        from .artifact_storage import delete_artifact

        for artifact in await asyncio.to_thread(self.store.list_artifacts, job_id):
            try:
                await asyncio.to_thread(delete_artifact, str(artifact["storage_uri"]))
            except Exception as exc:  # metadata removal still prevents publication
                logger.error(json.dumps({
                    "event": "platform_partial_artifact_cleanup_failed",
                    "job_id": job_id,
                    "artifact_id": artifact["artifact_id"],
                    "error_type": type(exc).__name__,
                }))
            finally:
                await asyncio.to_thread(self.store.delete_artifact_record, str(artifact["artifact_id"]))

    async def _cancelled(self, job_id: str) -> None:
        error = build_error(category="CANCELLED", message="task cancelled by consumer", retryable=False)["error"]
        await asyncio.to_thread(
            self.store.update, job_id, status="CANCELLED", stage="FINALIZING", error_json=error, finished_at=utc_now()
        )
        self._metrics["cancelled_total"] += 1
        self._log_terminal(
            await asyncio.to_thread(self.store.get, job_id), status="CANCELLED", error_code=str(error.get("code"))
        )

    async def get(self, job_id: str, *, batch: bool = False) -> dict[str, Any] | None:
        record = await asyncio.to_thread(self.store.get, job_id)
        if record is None or (batch and record["kind"] != "BATCH") or (not batch and record["kind"] != "JOB"):
            return None
        return self.public_record(record, batch=batch)

    async def result(self, job_id: str, *, batch: bool = False) -> tuple[str, Any] | None:
        record = await asyncio.to_thread(self.store.get, job_id)
        if record is None or (batch and record["kind"] != "BATCH") or (not batch and record["kind"] != "JOB"):
            return None
        return str(record["status"]), record.get("result") or record.get("error")

    async def artifact(self, artifact_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.store.get_artifact, artifact_id)

    @staticmethod
    def public_record(record: Mapping[str, Any] | None, *, batch: bool = False) -> dict[str, Any] | None:
        if record is None:
            return None
        identifier = "batch_id" if batch else "job_id"
        public = {
            identifier: record["job_id"],
            "algorithm_key": record["algorithm_key"],
            "status": record["status"],
            "stage": record.get("stage"),
            "created_at": record.get("created_at"),
            "started_at": record.get("started_at"),
            "finished_at": record.get("finished_at"),
            "progress": record.get("progress", 0),
            "error": record.get("error"),
            "result_ref": f"/{'batches' if batch else 'jobs'}/{record['job_id']}/result",
            "provenance": record.get("provenance") or {},
            "consumer_id": record["consumer_id"],
            "request_id": record["request_id"],
            "trace_id": record["trace_id"],
            "cancel_requested": bool(record.get("cancel_requested")),
        }
        return public


__all__ = ["PlatformCoordinator", "platform_release_identity", "service_base_urls"]
