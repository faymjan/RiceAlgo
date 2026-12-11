"""SQLAlchemy ORM models for rice_algorithm_runtime database.

Two sets of models live here:
- Legacy flat models (AlgorithmJob, AlgorithmJobEvent, AlgorithmOutputFile,
  AlgorithmService) — no schema prefix, SQLite-compatible for tests.
- New alg.* models (AlgService, AlgJob, AlgResult, AlgArtifact, AlgEvent,
  AlgResultBundle, AlgWebhookDelivery, plus four summary tables) — use
  schema="alg" and target PostgreSQL only.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Index,
    JSON,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


SqliteAutoincrementBigInteger = BigInteger().with_variant(Integer, "sqlite")


class RuntimeJSON(TypeDecorator):
    """Use JSONB on PostgreSQL and generic JSON for lightweight tests."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


class Base(DeclarativeBase):
    pass


class AlgorithmJob(Base):
    __tablename__ = "algorithm_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    algorithm_id: Mapped[str] = mapped_column(String(64), nullable=False)
    caller_system: Mapped[str | None] = mapped_column(String(128))
    caller_task_id: Mapped[str | None] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    progress_pct: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    request_json: Mapped[dict | None] = mapped_column(RuntimeJSON)
    input_file_path: Mapped[str | None] = mapped_column(Text)
    output_dir: Mapped[str | None] = mapped_column(Text)
    result_metadata_json: Mapped[dict | None] = mapped_column(RuntimeJSON)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    events: Mapped[list[AlgorithmJobEvent]] = relationship(
        "AlgorithmJobEvent", back_populates="job", cascade="all, delete-orphan"
    )
    output_files: Mapped[list[AlgorithmOutputFile]] = relationship(
        "AlgorithmOutputFile", back_populates="job", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("idx_algorithm_jobs_algorithm_id", "algorithm_id"),
        Index("idx_algorithm_jobs_status", "status"),
        Index(
            "idx_algorithm_jobs_caller_task",
            "caller_task_id",
            postgresql_where=(caller_task_id.isnot(None)),  # type: ignore[attr-defined]
        ),
        Index("idx_algorithm_jobs_created_at", created_at.desc()),  # type: ignore[attr-defined]
    )


class AlgorithmJobEvent(Base):
    __tablename__ = "algorithm_job_events"

    id: Mapped[int] = mapped_column(
        SqliteAutoincrementBigInteger, primary_key=True, autoincrement=True
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("algorithm_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str | None] = mapped_column(String(32))
    message: Mapped[str | None] = mapped_column(Text)
    payload_json: Mapped[dict | None] = mapped_column(RuntimeJSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    job: Mapped[AlgorithmJob] = relationship("AlgorithmJob", back_populates="events")

    __table_args__ = (
        Index("idx_job_events_job_id", "job_id"),
        Index("idx_job_events_created", "job_id", created_at.desc()),  # type: ignore[attr-defined]
    )


class AlgorithmOutputFile(Base):
    __tablename__ = "algorithm_output_files"

    id: Mapped[int] = mapped_column(
        SqliteAutoincrementBigInteger, primary_key=True, autoincrement=True
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("algorithm_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_type: Mapped[str | None] = mapped_column(String(64))
    file_name: Mapped[str] = mapped_column(String(512), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    download_url: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    checksum: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    job: Mapped[AlgorithmJob] = relationship("AlgorithmJob", back_populates="output_files")

    __table_args__ = (Index("idx_output_files_job_id", "job_id"),)


class AlgorithmService(Base):
    __tablename__ = "algorithm_services"

    id: Mapped[int] = mapped_column(
        SqliteAutoincrementBigInteger, primary_key=True, autoincrement=True
    )
    algorithm_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    service_name: Mapped[str] = mapped_column(String(128), nullable=False)
    service_type: Mapped[str | None] = mapped_column(String(64))
    base_url: Mapped[str | None] = mapped_column(Text)
    version: Mapped[str | None] = mapped_column(String(64))
    manifest_json: Mapped[dict | None] = mapped_column(RuntimeJSON)
    health_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


# =============================================================================
# New alg.* models  (PostgreSQL schema="alg", not SQLite-compatible)
# =============================================================================

_ALG = "alg"  # schema name constant


class AlgBase(DeclarativeBase):
    """Separate declarative base for alg.* tables to allow independent create_all."""
    pass


class AlgService(AlgBase):
    __tablename__ = "algorithm_services"
    __table_args__ = ({"schema": _ALG},)

    algorithm_key: Mapped[str] = mapped_column(Text, primary_key=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    service_name: Mapped[str] = mapped_column(Text, nullable=False)
    service_url: Mapped[str | None] = mapped_column(Text)
    algorithm_version: Mapped[str] = mapped_column(Text, nullable=False, default="v0.1.0")
    execution_mode: Mapped[str] = mapped_column(Text, nullable=False, default="sync")
    capability_tags: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=list)
    manifest_json: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    input_schema_json: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    output_schema_json: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_health_status: Mapped[str | None] = mapped_column(Text)
    last_health_latency_ms: Mapped[float | None] = mapped_column(Numeric)
    last_health_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AlgJob(AlgBase):
    __tablename__ = "algorithm_jobs"
    __table_args__ = (
        Index("idx_alg_jobs_algorithm_key", "algorithm_key"),
        Index("idx_alg_jobs_status", "status"),
        Index("idx_alg_jobs_created_at", "created_at"),
        Index("idx_alg_jobs_caller_context",
              "caller_org_id", "caller_farm_id", "caller_field_id", "caller_season_id"),
        {"schema": _ALG},
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    algorithm_key: Mapped[str] = mapped_column(
        Text, ForeignKey(f"{_ALG}.algorithm_services.algorithm_key"), nullable=False
    )
    algorithm_version: Mapped[str | None] = mapped_column(Text)

    caller_system: Mapped[str | None] = mapped_column(Text)
    caller_task_id: Mapped[str | None] = mapped_column(Text)
    caller_user_id: Mapped[str | None] = mapped_column(Text)
    caller_org_id: Mapped[str | None] = mapped_column(Text)
    caller_farm_id: Mapped[str | None] = mapped_column(Text)
    caller_field_id: Mapped[str | None] = mapped_column(Text)
    caller_season_id: Mapped[str | None] = mapped_column(Text)

    external_task_id: Mapped[str | None] = mapped_column(Text)
    external_report_id: Mapped[str | None] = mapped_column(Text)

    status: Mapped[str] = mapped_column(Text, nullable=False, default="queued")
    progress_percent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    input_summary: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    input_hash: Mapped[str | None] = mapped_column(Text)
    request_payload: Mapped[dict | None] = mapped_column(RuntimeJSON)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    error_detail: Mapped[dict | None] = mapped_column(RuntimeJSON)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AlgResult(AlgBase):
    __tablename__ = "algorithm_results"
    __table_args__ = (
        Index("idx_alg_results_job_id", "job_id"),
        Index("idx_alg_results_algorithm_key", "algorithm_key"),
        {"schema": _ALG},
    )

    algorithm_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_jobs.job_id"),
        nullable=False,
    )
    algorithm_key: Mapped[str] = mapped_column(
        Text, ForeignKey(f"{_ALG}.algorithm_services.algorithm_key"), nullable=False
    )
    result_type: Mapped[str | None] = mapped_column(Text)
    result_summary_json: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    numeric_result_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    review_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    confidence_level: Mapped[str] = mapped_column(Text, nullable=False, default="unknown")
    blocked_actions: Mapped[list] = mapped_column(RuntimeJSON, nullable=False, default=list)
    limitations: Mapped[list] = mapped_column(RuntimeJSON, nullable=False, default=list)
    result_scope: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    output_schema_version: Mapped[str] = mapped_column(Text, nullable=False, default="v1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AlgArtifact(AlgBase):
    __tablename__ = "algorithm_artifacts"
    __table_args__ = (
        Index("idx_alg_artifacts_job_id", "job_id"),
        {"schema": _ALG},
    )

    artifact_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_jobs.job_id"),
        nullable=False,
    )
    algorithm_result_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_results.algorithm_result_id"),
    )
    artifact_type: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str | None] = mapped_column(Text)
    file_name: Mapped[str | None] = mapped_column(Text)
    storage_uri: Mapped[str | None] = mapped_column(Text)
    public_download_path: Mapped[str | None] = mapped_column(Text)
    mime_type: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    checksum_sha256: Mapped[str | None] = mapped_column(Text)
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AlgEvent(AlgBase):
    __tablename__ = "algorithm_events"
    __table_args__ = (
        Index("idx_alg_events_job_created", "job_id", "created_at"),
        {"schema": _ALG},
    )

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_jobs.job_id"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    event_message: Mapped[str | None] = mapped_column(Text)
    event_payload: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AlgResultBundle(AlgBase):
    __tablename__ = "result_bundles"
    __table_args__ = (
        Index("idx_alg_bundles_job_id", "job_id"),
        {"schema": _ALG},
    )

    bundle_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_jobs.job_id"),
        nullable=False,
    )
    algorithm_result_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_results.algorithm_result_id"),
    )
    bundle_name: Mapped[str | None] = mapped_column(Text)
    storage_uri: Mapped[str | None] = mapped_column(Text)
    public_download_path: Mapped[str | None] = mapped_column(Text)
    checksum_sha256: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    manifest_json: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AlgWebhookDelivery(AlgBase):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        Index("idx_alg_webhook_job_id", "job_id"),
        {"schema": _ALG},
    )

    delivery_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_jobs.job_id"),
        nullable=False,
    )
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    response_status_code: Mapped[int | None] = mapped_column(Integer)
    response_body: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


# ---------------------------------------------------------------------------
# Algorithm-specific summary tables
# ---------------------------------------------------------------------------

class AlgCultivationSummary(AlgBase):
    __tablename__ = "cultivation_plan_summaries"
    __table_args__ = ({"schema": _ALG},)

    algorithm_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_results.algorithm_result_id"),
        primary_key=True,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_jobs.job_id"),
        nullable=False,
    )
    crop_name: Mapped[str] = mapped_column(Text, nullable=False, default="水稻")
    variety_name: Mapped[str | None] = mapped_column(Text)
    planting_region: Mapped[str | None] = mapped_column(Text)
    weather_summary: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    soil_summary: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    stage_plan_summary: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    fertilizer_plan_summary: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    has_full_plan: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_fertilizer_plan: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_pdf_report: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    report_pdf_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    result_json_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AlgRgbSummary(AlgBase):
    __tablename__ = "rgb_prescription_summaries"
    __table_args__ = ({"schema": _ALG},)

    algorithm_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_results.algorithm_result_id"),
        primary_key=True,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_jobs.job_id"),
        nullable=False,
    )
    image_date: Mapped[datetime | None] = mapped_column(Date)
    image_source: Mapped[str] = mapped_column(Text, nullable=False, default="UAV RGB")
    vegetation_indices: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    covered_area_mu: Mapped[float | None] = mapped_column(Numeric)
    zone_count: Mapped[int | None] = mapped_column(Integer)
    prescription_mode: Mapped[str | None] = mapped_column(Text)
    diagnosis_summary: Mapped[str | None] = mapped_column(Text)
    has_prescription_map: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_thematic_figure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    prescription_map_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    thematic_figure_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    zip_bundle_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AlgMultispectralSummary(AlgBase):
    __tablename__ = "multispectral_prescription_summaries"
    __table_args__ = ({"schema": _ALG},)

    algorithm_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_results.algorithm_result_id"),
        primary_key=True,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_jobs.job_id"),
        nullable=False,
    )
    image_date: Mapped[datetime | None] = mapped_column(Date)
    image_source: Mapped[str] = mapped_column(Text, nullable=False, default="UAV multispectral")
    bands: Mapped[list] = mapped_column(RuntimeJSON, nullable=False, default=list)
    vegetation_indices: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    covered_area_mu: Mapped[float | None] = mapped_column(Numeric)
    zone_count: Mapped[int | None] = mapped_column(Integer)
    prescription_mode: Mapped[str | None] = mapped_column(Text)
    diagnosis_summary: Mapped[str | None] = mapped_column(Text)
    has_prescription_map: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_thematic_figure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_multispectral_diagnosis: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    prescription_map_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    thematic_figure_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    diagnosis_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    zip_bundle_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AlgSatelliteSummary(AlgBase):
    __tablename__ = "satellite_prescription_summaries"
    __table_args__ = ({"schema": _ALG},)

    algorithm_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_results.algorithm_result_id"),
        primary_key=True,
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(f"{_ALG}.algorithm_jobs.job_id"),
        nullable=False,
    )
    satellite_source: Mapped[str] = mapped_column(Text, nullable=False, default="Sentinel-2")
    acquisition_date: Mapped[datetime | None] = mapped_column(Date)
    cloud_cover_percent: Mapped[float | None] = mapped_column(Numeric)
    aoi_summary: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    aoi_bbox: Mapped[dict] = mapped_column(RuntimeJSON, nullable=False, default=dict)
    covered_area_mu: Mapped[float | None] = mapped_column(Numeric)
    zone_count: Mapped[int | None] = mapped_column(Integer)
    prescription_mode: Mapped[str | None] = mapped_column(Text)
    diagnosis_summary: Mapped[str | None] = mapped_column(Text)
    has_aoi_preview: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_prescription_map: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_thematic_figure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    aoi_preview_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    prescription_map_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    thematic_figure_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    zip_bundle_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey(f"{_ALG}.algorithm_artifacts.artifact_id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
