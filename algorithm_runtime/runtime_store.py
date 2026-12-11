"""High-level interface for algorithm services to record runtime state.

Legacy usage (flat tables, fire-and-forget, never raises):

    store = get_runtime_store()
    job_id = await store.create_job(algorithm_id="rgb", caller_task_id="platform-xyz")
    await store.mark_running(job_id)
    ...

New alg.* usage:

    alg_store = get_alg_store()
    job_id = await alg_store.create_alg_job(
        algorithm_key="rgb_fertilizer_prescription",
        caller_task_id="platform-xyz",
    )
    await alg_store.update_alg_job(job_id, status="running", external_task_id="task-abc")
    result_id = await alg_store.create_alg_result(
        job_id=job_id,
        algorithm_key="rgb_fertilizer_prescription",
        result_type="prescription_map",
        result_summary_json={...},
        numeric_result_allowed=False,
        blocked_actions=["apply_fertilizer_directly"],
        limitations=[...],
    )
    artifact_id = await alg_store.add_alg_artifact(
        job_id=job_id,
        algorithm_result_id=result_id,
        artifact_type="prescription_map",
        file_name="fertilizer_rgb.tif",
        storage_uri="/data/tasks/task-abc/fertilizer_rgb.tif",
        public_download_path="/api/download-zip/task-abc",
    )
    await alg_store.finalize_alg_job(job_id, result_id=result_id)

If the database is unavailable, all methods silently no-op.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

logger = logging.getLogger(__name__)

_store_instance: "RuntimeStore | None" = None
_BUSINESS_MASTER_KEYS = {
    "user_id",
    "userid",
    "org_id",
    "organization_id",
    "organizationid",
    "farm_id",
    "farmid",
    "field_id",
    "fieldid",
}


def _normalize_key(key: str) -> str:
    return key.replace("-", "_").lower()


def sanitize_runtime_json(value: Any) -> Any:
    """Drop business master-data identifiers before persisting runtime JSON."""
    if isinstance(value, dict):
        return {
            key: sanitize_runtime_json(item)
            for key, item in value.items()
            if _normalize_key(str(key)) not in _BUSINESS_MASTER_KEYS
        }
    if isinstance(value, list):
        return [sanitize_runtime_json(item) for item in value]
    return value


class RuntimeStore:
    """Thin async facade over JobRepository with automatic no-op degradation."""

    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def create_job(
        self,
        *,
        algorithm_id: str,
        caller_system: str | None = None,
        caller_task_id: str | None = None,
        request_json: dict | None = None,
        input_file_path: str | None = None,
        output_dir: str | None = None,
    ) -> uuid.UUID | None:
        """Create a new job record. Returns the job UUID, or None if DB unavailable."""
        if not self._enabled:
            return None
        try:
            from .db import _async_session_factory
            from .repository import JobRepository

            async with _async_session_factory() as session:  # type: ignore[union-attr]
                async with session.begin():
                    repo = JobRepository(session)
                    job = await repo.create_job(
                        algorithm_id=algorithm_id,
                        caller_system=caller_system,
                        caller_task_id=caller_task_id,
                        request_json=sanitize_runtime_json(request_json),
                        input_file_path=input_file_path,
                        output_dir=output_dir,
                    )
                    return job.id
        except Exception as exc:
            logger.warning("RuntimeStore.create_job failed: %s", exc)
            return None

    async def mark_running(self, job_id: uuid.UUID | None) -> None:
        await self._update_status(job_id, status="running")

    async def update_progress(self, job_id: uuid.UUID | None, progress_pct: int) -> None:
        await self._update_status(job_id, status="running", progress_pct=progress_pct)

    async def mark_success(
        self,
        job_id: uuid.UUID | None,
        *,
        result_metadata: dict | None = None,
        output_dir: str | None = None,
    ) -> None:
        await self._update_status(
            job_id,
            status="success",
            progress_pct=100,
            result_metadata_json=sanitize_runtime_json(result_metadata),
            output_dir=output_dir,
        )

    async def mark_error(
        self, job_id: uuid.UUID | None, *, error_message: str | None = None
    ) -> None:
        await self._update_status(job_id, status="error", error_message=error_message)

    async def _update_status(
        self,
        job_id: uuid.UUID | None,
        *,
        status: str,
        progress_pct: int | None = None,
        error_message: str | None = None,
        result_metadata_json: dict | None = None,
        output_dir: str | None = None,
    ) -> None:
        if not self._enabled or job_id is None:
            return
        try:
            from .db import _async_session_factory
            from .repository import JobRepository

            async with _async_session_factory() as session:  # type: ignore[union-attr]
                async with session.begin():
                    repo = JobRepository(session)
                    await repo.update_job_status(
                        job_id,
                        status=status,
                        progress_pct=progress_pct,
                        error_message=error_message,
                        result_metadata_json=sanitize_runtime_json(result_metadata_json),
                        output_dir=output_dir,
                    )
        except Exception as exc:
            logger.warning("RuntimeStore._update_status failed: %s", exc)

    async def add_event(
        self,
        job_id: uuid.UUID | None,
        *,
        event_type: str,
        status: str | None = None,
        message: str | None = None,
        payload_json: dict | None = None,
    ) -> None:
        if not self._enabled or job_id is None:
            return
        try:
            from .db import _async_session_factory
            from .repository import JobRepository

            async with _async_session_factory() as session:  # type: ignore[union-attr]
                async with session.begin():
                    repo = JobRepository(session)
                    await repo.add_event(
                        job_id,
                        event_type=event_type,
                        status=status,
                        message=message,
                        payload_json=sanitize_runtime_json(payload_json),
                    )
        except Exception as exc:
            logger.warning("RuntimeStore.add_event failed: %s", exc)

    async def add_output_file(
        self,
        job_id: uuid.UUID | None,
        *,
        file_name: str,
        file_path: str,
        file_type: str | None = None,
        download_url: str | None = None,
        size_bytes: int | None = None,
        checksum: str | None = None,
    ) -> None:
        if not self._enabled or job_id is None:
            return
        try:
            from .db import _async_session_factory
            from .repository import JobRepository

            async with _async_session_factory() as session:  # type: ignore[union-attr]
                async with session.begin():
                    repo = JobRepository(session)
                    await repo.add_output_file(
                        job_id,
                        file_name=file_name,
                        file_path=file_path,
                        file_type=file_type,
                        download_url=download_url,
                        size_bytes=size_bytes,
                        checksum=checksum,
                    )
        except Exception as exc:
            logger.warning("RuntimeStore.add_output_file failed: %s", exc)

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
    ) -> None:
        if not self._enabled:
            return
        try:
            from .db import _async_session_factory
            from .repository import JobRepository

            async with _async_session_factory() as session:  # type: ignore[union-attr]
                async with session.begin():
                    repo = JobRepository(session)
                    await repo.upsert_service(
                        algorithm_id=algorithm_id,
                        service_name=service_name,
                        service_type=service_type,
                        base_url=base_url,
                        version=version,
                        manifest_json=manifest_json,
                        health_status=health_status,
                    )
        except Exception as exc:
            logger.warning("RuntimeStore.upsert_service failed: %s", exc)


def get_runtime_store() -> RuntimeStore:
    """Return the singleton RuntimeStore (no-op if DB not configured)."""
    global _store_instance
    if _store_instance is None:
        from .db import is_db_available

        _store_instance = RuntimeStore(enabled=is_db_available())
    return _store_instance


# =============================================================================
# AlgStore — high-level facade for alg.* tables
# =============================================================================

_alg_store_instance: "AlgStore | None" = None


class AlgStore:
    """Fire-and-forget facade for alg.* schema tables. Never raises."""

    def __init__(self, *, enabled: bool) -> None:
        self._enabled = enabled

    @property
    def enabled(self) -> bool:
        return self._enabled

    # ---- helpers ------------------------------------------------------------

    def _session(self):
        from .db import _async_session_factory
        return _async_session_factory()  # type: ignore[union-attr]

    # ---- jobs ---------------------------------------------------------------

    async def create_alg_job(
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
    ) -> uuid.UUID | None:
        if not self._enabled:
            return None
        try:
            from .repository import AlgRepository
            async with self._session() as session:
                async with session.begin():
                    repo = AlgRepository(session)
                    job = await repo.create_job(
                        algorithm_key=algorithm_key,
                        algorithm_version=algorithm_version,
                        caller_system=caller_system,
                        caller_task_id=caller_task_id,
                        caller_user_id=caller_user_id,
                        caller_org_id=caller_org_id,
                        caller_farm_id=caller_farm_id,
                        caller_field_id=caller_field_id,
                        caller_season_id=caller_season_id,
                        input_summary=sanitize_runtime_json(input_summary),
                        input_hash=input_hash,
                        request_payload=sanitize_runtime_json(request_payload),
                    )
                    await repo.add_event(job.job_id, event_type="submitted",
                                         event_message="Job created")
                    return job.job_id
        except Exception as exc:
            logger.warning("AlgStore.create_alg_job failed: %s", exc)
            return None

    async def update_alg_job(
        self,
        job_id: uuid.UUID | None,
        *,
        status: str | None = None,
        progress_percent: int | None = None,
        external_task_id: str | None = None,
        external_report_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        error_detail: dict | None = None,
        event_message: str | None = None,
    ) -> None:
        if not self._enabled or job_id is None:
            return
        try:
            from .repository import AlgRepository
            async with self._session() as session:
                async with session.begin():
                    repo = AlgRepository(session)
                    await repo.update_job(
                        job_id,
                        status=status,
                        progress_percent=progress_percent,
                        external_task_id=external_task_id,
                        external_report_id=external_report_id,
                        error_code=error_code,
                        error_message=error_message,
                        error_detail=error_detail,
                    )
                    if status or event_message:
                        await repo.add_event(
                            job_id,
                            event_type=status or "update",
                            event_message=event_message or status,
                        )
        except Exception as exc:
            logger.warning("AlgStore.update_alg_job failed: %s", exc)

    # ---- results ------------------------------------------------------------

    async def create_alg_result(
        self,
        *,
        job_id: uuid.UUID | None,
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
    ) -> uuid.UUID | None:
        if not self._enabled or job_id is None:
            return None
        try:
            from .repository import AlgRepository
            async with self._session() as session:
                async with session.begin():
                    repo = AlgRepository(session)
                    result = await repo.create_result(
                        job_id=job_id,
                        algorithm_key=algorithm_key,
                        result_type=result_type,
                        result_summary_json=sanitize_runtime_json(result_summary_json),
                        numeric_result_allowed=numeric_result_allowed,
                        review_required=review_required,
                        confidence_level=confidence_level,
                        blocked_actions=blocked_actions or [],
                        limitations=limitations or [],
                        result_scope=result_scope or {},
                        output_schema_version=output_schema_version,
                    )
                    return result.algorithm_result_id
        except Exception as exc:
            logger.warning("AlgStore.create_alg_result failed: %s", exc)
            return None

    # ---- artifacts ----------------------------------------------------------

    async def add_alg_artifact(
        self,
        *,
        job_id: uuid.UUID | None,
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
    ) -> uuid.UUID | None:
        if not self._enabled or job_id is None:
            return None
        try:
            from .repository import AlgRepository
            async with self._session() as session:
                async with session.begin():
                    repo = AlgRepository(session)
                    artifact = await repo.add_artifact(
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
                    )
                    return artifact.artifact_id
        except Exception as exc:
            logger.warning("AlgStore.add_alg_artifact failed: %s", exc)
            return None

    # ---- events -------------------------------------------------------------

    async def add_alg_event(
        self,
        job_id: uuid.UUID | None,
        *,
        event_type: str,
        event_message: str | None = None,
        event_payload: dict | None = None,
    ) -> None:
        if not self._enabled or job_id is None:
            return
        try:
            from .repository import AlgRepository
            async with self._session() as session:
                async with session.begin():
                    repo = AlgRepository(session)
                    await repo.add_event(
                        job_id,
                        event_type=event_type,
                        event_message=event_message,
                        event_payload=event_payload,
                    )
        except Exception as exc:
            logger.warning("AlgStore.add_alg_event failed: %s", exc)

    # ---- bundles ------------------------------------------------------------

    async def create_alg_bundle(
        self,
        *,
        job_id: uuid.UUID | None,
        algorithm_result_id: uuid.UUID | None = None,
        bundle_name: str | None = None,
        storage_uri: str | None = None,
        public_download_path: str | None = None,
        checksum_sha256: str | None = None,
        size_bytes: int | None = None,
        manifest_json: dict | None = None,
    ) -> uuid.UUID | None:
        if not self._enabled or job_id is None:
            return None
        try:
            from .repository import AlgRepository
            async with self._session() as session:
                async with session.begin():
                    repo = AlgRepository(session)
                    bundle = await repo.create_bundle(
                        job_id=job_id,
                        algorithm_result_id=algorithm_result_id,
                        bundle_name=bundle_name,
                        storage_uri=storage_uri,
                        public_download_path=public_download_path,
                        checksum_sha256=checksum_sha256,
                        size_bytes=size_bytes,
                        manifest_json=manifest_json or {},
                    )
                    return bundle.bundle_id
        except Exception as exc:
            logger.warning("AlgStore.create_alg_bundle failed: %s", exc)
            return None

    # ---- convenience: finalize job (succeeded) ------------------------------

    async def finalize_alg_job(
        self,
        job_id: uuid.UUID | None,
        *,
        result_id: uuid.UUID | None = None,
    ) -> None:
        """Mark job succeeded and emit a completed event."""
        await self.update_alg_job(
            job_id,
            status="succeeded",
            event_message="Job completed successfully",
        )


def get_alg_store() -> AlgStore:
    """Return the singleton AlgStore (no-op if DB not configured)."""
    global _alg_store_instance
    if _alg_store_instance is None:
        from .db import is_db_available
        _alg_store_instance = AlgStore(enabled=is_db_available())
    return _alg_store_instance
