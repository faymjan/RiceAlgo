"""Low-level CRUD operations for algorithm_runtime tables."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import (
    AlgorithmJob,
    AlgorithmJobEvent,
    AlgorithmOutputFile,
    AlgorithmService,
    AlgJob,
    AlgResult,
    AlgArtifact,
    AlgEvent,
    AlgResultBundle,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_job(
        self,
        *,
        algorithm_id: str,
        caller_system: str | None = None,
        caller_task_id: str | None = None,
        request_json: dict | None = None,
        input_file_path: str | None = None,
        output_dir: str | None = None,
    ) -> AlgorithmJob:
        job = AlgorithmJob(
            id=uuid.uuid4(),
            algorithm_id=algorithm_id,
            caller_system=caller_system,
            caller_task_id=caller_task_id,
            status="pending",
            progress_pct=0,
            request_json=request_json,
            input_file_path=input_file_path,
            output_dir=output_dir,
            created_at=_utcnow(),
        )
        self._session.add(job)
        await self._session.flush()
        return job

    async def get_job(self, job_id: uuid.UUID) -> AlgorithmJob | None:
        result = await self._session.execute(
            select(AlgorithmJob).where(AlgorithmJob.id == job_id)
        )
        return result.scalar_one_or_none()

    async def update_job_status(
        self,
        job_id: uuid.UUID,
        *,
        status: str,
        progress_pct: int | None = None,
        error_message: str | None = None,
        result_metadata_json: dict | None = None,
        output_dir: str | None = None,
    ) -> None:
        values: dict[str, Any] = {"status": status}
        if progress_pct is not None:
            values["progress_pct"] = max(0, min(100, progress_pct))
        if error_message is not None:
            values["error_message"] = error_message
        if result_metadata_json is not None:
            values["result_metadata_json"] = result_metadata_json
        if output_dir is not None:
            values["output_dir"] = output_dir

        if status == "running" and "started_at" not in values:
            values["started_at"] = _utcnow()
        if status in ("success", "error", "cancelled"):
            values["finished_at"] = _utcnow()

        await self._session.execute(
            update(AlgorithmJob).where(AlgorithmJob.id == job_id).values(**values)
        )

    async def add_event(
        self,
        job_id: uuid.UUID,
        *,
        event_type: str,
        status: str | None = None,
        message: str | None = None,
        payload_json: dict | None = None,
    ) -> AlgorithmJobEvent:
        event = AlgorithmJobEvent(
            job_id=job_id,
            event_type=event_type,
            status=status,
            message=message,
            payload_json=payload_json,
            created_at=_utcnow(),
        )
        self._session.add(event)
        await self._session.flush()
        return event

    async def add_output_file(
        self,
        job_id: uuid.UUID,
        *,
        file_name: str,
        file_path: str,
        file_type: str | None = None,
        download_url: str | None = None,
        size_bytes: int | None = None,
        checksum: str | None = None,
    ) -> AlgorithmOutputFile:
        output_file = AlgorithmOutputFile(
            job_id=job_id,
            file_type=file_type,
            file_name=file_name,
            file_path=file_path,
            download_url=download_url,
            size_bytes=size_bytes,
            checksum=checksum,
            created_at=_utcnow(),
        )
        self._session.add(output_file)
        await self._session.flush()
        return output_file

    async def upsert_service(
        self,
        *,
        algorithm_id: str,
        service_name: str,
        service_type: str | None = None,
        base_url: str | None = None,
        version: str | None = None,
        manifest_json: dict | None = None,
        health_status: str = "unknown",
    ) -> AlgorithmService:
        result = await self._session.execute(
            select(AlgorithmService).where(AlgorithmService.algorithm_id == algorithm_id)
        )
        svc = result.scalar_one_or_none()
        now = _utcnow()

        if svc is None:
            svc = AlgorithmService(
                algorithm_id=algorithm_id,
                service_name=service_name,
                service_type=service_type,
                base_url=base_url,
                version=version,
                manifest_json=manifest_json,
                health_status=health_status,
                last_checked_at=now,
                created_at=now,
                updated_at=now,
            )
            self._session.add(svc)
        else:
            svc.service_name = service_name
            if service_type is not None:
                svc.service_type = service_type
            if base_url is not None:
                svc.base_url = base_url
            if version is not None:
                svc.version = version
            if manifest_json is not None:
                svc.manifest_json = manifest_json
            svc.health_status = health_status
            svc.last_checked_at = now
            svc.updated_at = now

        await self._session.flush()
        return svc


# =============================================================================
# AlgRepository — alg.* schema CRUD
# =============================================================================

class AlgRepository:
    """CRUD for alg.* tables (PostgreSQL schema). Fire-and-forget safe."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ---- jobs ---------------------------------------------------------------

    async def create_job(
        self,
        *,
        algorithm_key: str,
        algorithm_version: str | None = None,
        caller_system: str | None = None,
        caller_task_id: str | None = None,
        caller_user_id: str | None = None,
        caller_org_id: str | None = None,
        caller_farm_id: str | None = None,
        caller_field_id: str | None = None,
        caller_season_id: str | None = None,
        input_summary: dict | None = None,
        input_hash: str | None = None,
        request_payload: dict | None = None,
    ) -> AlgJob:
        job = AlgJob(
            job_id=uuid.uuid4(),
            algorithm_key=algorithm_key,
            algorithm_version=algorithm_version,
            caller_system=caller_system,
            caller_task_id=caller_task_id,
            caller_user_id=caller_user_id,
            caller_org_id=caller_org_id,
            caller_farm_id=caller_farm_id,
            caller_field_id=caller_field_id,
            caller_season_id=caller_season_id,
            status="queued",
            progress_percent=0,
            input_summary=input_summary or {},
            input_hash=input_hash,
            request_payload=request_payload,
            created_at=_utcnow(),
            updated_at=_utcnow(),
        )
        self._session.add(job)
        await self._session.flush()
        return job

    async def get_job(self, job_id: uuid.UUID) -> AlgJob | None:
        result = await self._session.execute(
            select(AlgJob).where(AlgJob.job_id == job_id)
        )
        return result.scalar_one_or_none()

    async def update_job(
        self,
        job_id: uuid.UUID,
        *,
        status: str | None = None,
        progress_percent: int | None = None,
        external_task_id: str | None = None,
        external_report_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        error_detail: dict | None = None,
    ) -> None:
        values: dict[str, Any] = {"updated_at": _utcnow()}
        if status is not None:
            values["status"] = status
            if status == "running" and "started_at" not in values:
                values["started_at"] = _utcnow()
            elif status == "succeeded":
                values["completed_at"] = _utcnow()
                values["progress_percent"] = 100
            elif status == "failed":
                values["failed_at"] = _utcnow()
        if progress_percent is not None:
            values["progress_percent"] = max(0, min(100, progress_percent))
        if external_task_id is not None:
            values["external_task_id"] = external_task_id
        if external_report_id is not None:
            values["external_report_id"] = external_report_id
        if error_code is not None:
            values["error_code"] = error_code
        if error_message is not None:
            values["error_message"] = error_message
        if error_detail is not None:
            values["error_detail"] = error_detail

        await self._session.execute(
            update(AlgJob).where(AlgJob.job_id == job_id).values(**values)
        )

    # ---- results ------------------------------------------------------------

    async def create_result(
        self,
        *,
        job_id: uuid.UUID,
        algorithm_key: str,
        result_type: str | None = None,
        result_summary_json: dict | None = None,
        numeric_result_allowed: bool = False,
        review_required: bool = True,
        confidence_level: str = "unknown",
        blocked_actions: list | None = None,
        limitations: list | None = None,
        result_scope: dict | None = None,
        output_schema_version: str = "v1",
    ) -> AlgResult:
        result = AlgResult(
            algorithm_result_id=uuid.uuid4(),
            job_id=job_id,
            algorithm_key=algorithm_key,
            result_type=result_type,
            result_summary_json=result_summary_json or {},
            numeric_result_allowed=numeric_result_allowed,
            review_required=review_required,
            confidence_level=confidence_level,
            blocked_actions=blocked_actions or [],
            limitations=limitations or [],
            result_scope=result_scope or {},
            output_schema_version=output_schema_version,
            created_at=_utcnow(),
        )
        self._session.add(result)
        await self._session.flush()
        return result

    # ---- artifacts ----------------------------------------------------------

    async def add_artifact(
        self,
        *,
        job_id: uuid.UUID,
        algorithm_result_id: uuid.UUID | None = None,
        artifact_type: str,
        display_name: str | None = None,
        file_name: str | None = None,
        storage_uri: str | None = None,
        public_download_path: str | None = None,
        mime_type: str | None = None,
        size_bytes: int | None = None,
        checksum_sha256: str | None = None,
        is_primary: bool = False,
    ) -> AlgArtifact:
        artifact = AlgArtifact(
            artifact_id=uuid.uuid4(),
            job_id=job_id,
            algorithm_result_id=algorithm_result_id,
            artifact_type=artifact_type,
            display_name=display_name,
            file_name=file_name,
            storage_uri=storage_uri,
            public_download_path=public_download_path,
            mime_type=mime_type,
            size_bytes=size_bytes,
            checksum_sha256=checksum_sha256,
            is_primary=is_primary,
            created_at=_utcnow(),
        )
        self._session.add(artifact)
        await self._session.flush()
        return artifact

    # ---- events -------------------------------------------------------------

    async def add_event(
        self,
        job_id: uuid.UUID,
        *,
        event_type: str,
        event_message: str | None = None,
        event_payload: dict | None = None,
    ) -> AlgEvent:
        event = AlgEvent(
            event_id=uuid.uuid4(),
            job_id=job_id,
            event_type=event_type,
            event_message=event_message,
            event_payload=event_payload or {},
            created_at=_utcnow(),
        )
        self._session.add(event)
        await self._session.flush()
        return event

    # ---- result bundles -----------------------------------------------------

    async def create_bundle(
        self,
        *,
        job_id: uuid.UUID,
        algorithm_result_id: uuid.UUID | None = None,
        bundle_name: str | None = None,
        storage_uri: str | None = None,
        public_download_path: str | None = None,
        checksum_sha256: str | None = None,
        size_bytes: int | None = None,
        manifest_json: dict | None = None,
    ) -> AlgResultBundle:
        bundle = AlgResultBundle(
            bundle_id=uuid.uuid4(),
            job_id=job_id,
            algorithm_result_id=algorithm_result_id,
            bundle_name=bundle_name,
            storage_uri=storage_uri,
            public_download_path=public_download_path,
            checksum_sha256=checksum_sha256,
            size_bytes=size_bytes,
            manifest_json=manifest_json or {},
            created_at=_utcnow(),
        )
        self._session.add(bundle)
        await self._session.flush()
        return bundle
