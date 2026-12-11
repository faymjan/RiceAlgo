-- =============================================================================
-- Migration 001: alg schema — Algorithm Runtime PostgreSQL tables
-- Database : rice_algorithms_runtime  (dev / test / prod variants)
-- Schema   : alg
-- Run once : psql $RICE_ALGORITHMS_DATABASE_URL -f 001_alg_schema.sql
-- Safe     : all CREATE TABLE / INDEX use IF NOT EXISTS; no DROP; no TRUNCATE
-- =============================================================================

BEGIN;

-- ---------------------------------------------------------------------------
-- Schema
-- ---------------------------------------------------------------------------

CREATE SCHEMA IF NOT EXISTS alg;

-- ---------------------------------------------------------------------------
-- 1. alg.algorithm_services
--    Registry of known algorithm services. Upserted by algorithm_hub on probe.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.algorithm_services (
    algorithm_key           TEXT        PRIMARY KEY,
    display_name            TEXT        NOT NULL,
    service_name            TEXT        NOT NULL,
    service_url             TEXT,
    algorithm_version       TEXT        NOT NULL DEFAULT 'v0.1.0',
    execution_mode          TEXT        NOT NULL DEFAULT 'sync',  -- sync | async
    capability_tags         JSONB       NOT NULL DEFAULT '[]',
    manifest_json           JSONB       NOT NULL DEFAULT '{}',
    input_schema_json       JSONB       NOT NULL DEFAULT '{}',
    output_schema_json      JSONB       NOT NULL DEFAULT '{}',
    is_active               BOOLEAN     NOT NULL DEFAULT TRUE,
    last_health_status      TEXT,
    last_health_latency_ms  NUMERIC,
    last_health_checked_at  TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE alg.algorithm_services IS
    'Registry of algorithm services. Upserted by algorithm_hub health probes.';

-- ---------------------------------------------------------------------------
-- 2. alg.algorithm_jobs
--    One row per algorithm invocation (async tasks). Shared by all four
--    async algorithms: cultivation, rgb, uav, satellite.
--    rice_phenology writes here too when batch logging is enabled (optional).
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.algorithm_jobs (
    job_id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    algorithm_key       TEXT        NOT NULL REFERENCES alg.algorithm_services(algorithm_key),
    algorithm_version   TEXT,

    -- caller context (opaque references — not FK, not RBAC)
    caller_system       TEXT,
    caller_task_id      TEXT,       -- platform-side task id
    caller_user_id      TEXT,
    caller_org_id       TEXT,
    caller_farm_id      TEXT,
    caller_field_id     TEXT,
    caller_season_id    TEXT,

    -- algorithm-side ids
    external_task_id    TEXT,       -- task_id returned by the algorithm service
    external_report_id  TEXT,       -- report_id returned by the algorithm service

    -- lifecycle
    status              TEXT        NOT NULL DEFAULT 'queued'
                            CHECK (status IN ('queued','pending','running',
                                              'succeeded','failed','cancelled','expired')),
    progress_percent    INTEGER     NOT NULL DEFAULT 0 CHECK (progress_percent BETWEEN 0 AND 100),

    -- input snapshot (no large blobs)
    input_summary       JSONB       NOT NULL DEFAULT '{}',
    input_hash          TEXT,       -- SHA-256 of canonical input for dedup
    request_payload     JSONB,      -- full request body (sanitized, no secrets)

    -- timing
    started_at          TIMESTAMPTZ,
    completed_at        TIMESTAMPTZ,
    failed_at           TIMESTAMPTZ,

    -- error detail
    error_code          TEXT,
    error_message       TEXT,
    error_detail        JSONB,

    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE alg.algorithm_jobs IS
    'One row per algorithm task invocation. Shared by all async algorithms.';
COMMENT ON COLUMN alg.algorithm_jobs.caller_task_id IS
    'Platform-side task id — opaque reference, not a FK into any business table.';
COMMENT ON COLUMN alg.algorithm_jobs.external_task_id IS
    'task_id as returned by the algorithm service API (≠ caller_task_id).';

CREATE INDEX IF NOT EXISTS idx_alg_jobs_algorithm_key
    ON alg.algorithm_jobs (algorithm_key);
CREATE INDEX IF NOT EXISTS idx_alg_jobs_status
    ON alg.algorithm_jobs (status);
CREATE INDEX IF NOT EXISTS idx_alg_jobs_created_at
    ON alg.algorithm_jobs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_alg_jobs_caller_context
    ON alg.algorithm_jobs (caller_org_id, caller_farm_id, caller_field_id, caller_season_id);
CREATE INDEX IF NOT EXISTS idx_alg_jobs_caller_task_id
    ON alg.algorithm_jobs (caller_task_id)
    WHERE caller_task_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_alg_jobs_external_task_id
    ON alg.algorithm_jobs (external_task_id)
    WHERE external_task_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 3. alg.algorithm_results
--    Result record created when a job reaches succeeded.
--    Carries the safety/risk metadata that external systems need.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.algorithm_results (
    algorithm_result_id     UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id                  UUID        NOT NULL REFERENCES alg.algorithm_jobs(job_id),
    algorithm_key           TEXT        NOT NULL REFERENCES alg.algorithm_services(algorithm_key),

    result_type             TEXT,       -- cultivation_plan | prescription_map | phenology | …
    result_summary_json     JSONB       NOT NULL DEFAULT '{}',

    -- safety metadata (must be present in every result bundle summary.json)
    numeric_result_allowed  BOOLEAN     NOT NULL DEFAULT FALSE,
    review_required         BOOLEAN     NOT NULL DEFAULT TRUE,
    confidence_level        TEXT        NOT NULL DEFAULT 'unknown',
    blocked_actions         JSONB       NOT NULL DEFAULT '[]',
    limitations             JSONB       NOT NULL DEFAULT '[]',
    result_scope            JSONB       NOT NULL DEFAULT '{}',

    output_schema_version   TEXT        NOT NULL DEFAULT 'v1',
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE alg.algorithm_results IS
    'Result record per succeeded job. Includes safety metadata required by all consumers.';
COMMENT ON COLUMN alg.algorithm_results.numeric_result_allowed IS
    'If FALSE, downstream LLM must not use numeric values directly without human review.';
COMMENT ON COLUMN alg.algorithm_results.blocked_actions IS
    'Actions the LLM must not take based on this result alone (JSON array of strings).';

CREATE INDEX IF NOT EXISTS idx_alg_results_job_id
    ON alg.algorithm_results (job_id);
CREATE INDEX IF NOT EXISTS idx_alg_results_algorithm_key
    ON alg.algorithm_results (algorithm_key);
CREATE INDEX IF NOT EXISTS idx_alg_results_summary_gin
    ON alg.algorithm_results USING GIN (result_summary_json);

-- ---------------------------------------------------------------------------
-- 4. alg.algorithm_artifacts
--    One row per output file. Large files live in file/object storage;
--    only metadata + storage_uri stored here.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.algorithm_artifacts (
    artifact_id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id                  UUID        NOT NULL REFERENCES alg.algorithm_jobs(job_id),
    algorithm_result_id     UUID        REFERENCES alg.algorithm_results(algorithm_result_id),

    -- classification
    artifact_type           TEXT        NOT NULL,
    -- manifest_json | summary_json | result_json | report_pdf |
    -- prescription_map | thematic_figure | geojson | zip_bundle |
    -- aoi_preview | diagnosis_report | checksums_json

    display_name            TEXT,
    file_name               TEXT,

    -- storage (file/object storage; NOT the DB)
    storage_uri             TEXT,
    public_download_path    TEXT,

    -- metadata
    mime_type               TEXT,
    size_bytes              BIGINT,
    checksum_sha256         TEXT,
    is_primary              BOOLEAN     NOT NULL DEFAULT FALSE,

    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE alg.algorithm_artifacts IS
    'Output file metadata. Actual files live in file/object storage.';
COMMENT ON COLUMN alg.algorithm_artifacts.storage_uri IS
    'Filesystem path or object-storage URI (s3://, /data/…). Not a web URL.';
COMMENT ON COLUMN alg.algorithm_artifacts.public_download_path IS
    'API path for external download, e.g. /api/download/pdf/{id}.';

CREATE INDEX IF NOT EXISTS idx_alg_artifacts_job_id
    ON alg.algorithm_artifacts (job_id);
CREATE INDEX IF NOT EXISTS idx_alg_artifacts_result_id
    ON alg.algorithm_artifacts (algorithm_result_id)
    WHERE algorithm_result_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 5. alg.algorithm_events
--    Append-only audit log per job.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.algorithm_events (
    event_id        UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          UUID        NOT NULL REFERENCES alg.algorithm_jobs(job_id),
    event_type      TEXT        NOT NULL,
    event_message   TEXT,
    event_payload   JSONB       NOT NULL DEFAULT '{}',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE alg.algorithm_events IS
    'Append-only event log per job (submitted, running, progress, succeeded, failed, …).';

CREATE INDEX IF NOT EXISTS idx_alg_events_job_created
    ON alg.algorithm_events (job_id, created_at DESC);

-- ---------------------------------------------------------------------------
-- 6. alg.result_bundles
--    Packaged result: zip or manifest pointing to all artifacts.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.result_bundles (
    bundle_id               UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id                  UUID        NOT NULL REFERENCES alg.algorithm_jobs(job_id),
    algorithm_result_id     UUID        REFERENCES alg.algorithm_results(algorithm_result_id),

    bundle_name             TEXT,
    storage_uri             TEXT,
    public_download_path    TEXT,
    checksum_sha256         TEXT,
    size_bytes              BIGINT,

    -- manifest listing all artifacts in the bundle
    manifest_json           JSONB       NOT NULL DEFAULT '{}',

    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE alg.result_bundles IS
    'Packaged result bundle. manifest_json lists all included artifacts.';

CREATE INDEX IF NOT EXISTS idx_alg_bundles_job_id
    ON alg.result_bundles (job_id);

-- ---------------------------------------------------------------------------
-- 7. alg.webhook_deliveries
--    Outbound webhook delivery log. Reserved for future async notifications.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.webhook_deliveries (
    delivery_id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id              UUID        NOT NULL REFERENCES alg.algorithm_jobs(job_id),
    target_url          TEXT        NOT NULL,
    event_type          TEXT        NOT NULL,
    payload             JSONB       NOT NULL DEFAULT '{}',
    status              TEXT        NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending','delivered','failed','cancelled')),
    attempt_count       INTEGER     NOT NULL DEFAULT 0,
    last_attempt_at     TIMESTAMPTZ,
    next_retry_at       TIMESTAMPTZ,
    response_status_code INTEGER,
    response_body       TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_alg_webhook_job_id
    ON alg.webhook_deliveries (job_id);
CREATE INDEX IF NOT EXISTS idx_alg_webhook_next_retry
    ON alg.webhook_deliveries (next_retry_at)
    WHERE status = 'pending';

-- ---------------------------------------------------------------------------
-- 8-11. Algorithm-specific summary tables
-- ---------------------------------------------------------------------------

-- 8. cultivation
CREATE TABLE IF NOT EXISTS alg.cultivation_plan_summaries (
    algorithm_result_id         UUID    PRIMARY KEY
                                            REFERENCES alg.algorithm_results(algorithm_result_id),
    job_id                      UUID    NOT NULL REFERENCES alg.algorithm_jobs(job_id),

    crop_name                   TEXT    NOT NULL DEFAULT '水稻',
    variety_name                TEXT,
    planting_region             TEXT,

    weather_summary             JSONB   NOT NULL DEFAULT '{}',
    soil_summary                JSONB   NOT NULL DEFAULT '{}',
    stage_plan_summary          JSONB   NOT NULL DEFAULT '{}',
    fertilizer_plan_summary     JSONB   NOT NULL DEFAULT '{}',

    has_full_plan               BOOLEAN NOT NULL DEFAULT FALSE,
    has_fertilizer_plan         BOOLEAN NOT NULL DEFAULT FALSE,
    has_pdf_report              BOOLEAN NOT NULL DEFAULT FALSE,

    report_pdf_artifact_id      UUID    REFERENCES alg.algorithm_artifacts(artifact_id),
    result_json_artifact_id     UUID    REFERENCES alg.algorithm_artifacts(artifact_id),

    created_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 9. rgb
CREATE TABLE IF NOT EXISTS alg.rgb_prescription_summaries (
    algorithm_result_id             UUID    PRIMARY KEY
                                                REFERENCES alg.algorithm_results(algorithm_result_id),
    job_id                          UUID    NOT NULL REFERENCES alg.algorithm_jobs(job_id),

    image_date                      DATE,
    image_source                    TEXT    NOT NULL DEFAULT 'UAV RGB',
    vegetation_indices              JSONB   NOT NULL DEFAULT '{}',
    covered_area_mu                 NUMERIC,
    zone_count                      INTEGER,
    prescription_mode               TEXT,
    diagnosis_summary               TEXT,

    has_prescription_map            BOOLEAN NOT NULL DEFAULT FALSE,
    has_thematic_figure             BOOLEAN NOT NULL DEFAULT FALSE,

    prescription_map_artifact_id    UUID    REFERENCES alg.algorithm_artifacts(artifact_id),
    thematic_figure_artifact_id     UUID    REFERENCES alg.algorithm_artifacts(artifact_id),
    zip_bundle_artifact_id          UUID    REFERENCES alg.algorithm_artifacts(artifact_id),

    created_at                      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 10. uav multispectral
CREATE TABLE IF NOT EXISTS alg.multispectral_prescription_summaries (
    algorithm_result_id             UUID    PRIMARY KEY
                                                REFERENCES alg.algorithm_results(algorithm_result_id),
    job_id                          UUID    NOT NULL REFERENCES alg.algorithm_jobs(job_id),

    image_date                      DATE,
    image_source                    TEXT    NOT NULL DEFAULT 'UAV multispectral',
    bands                           JSONB   NOT NULL DEFAULT '[]',
    vegetation_indices              JSONB   NOT NULL DEFAULT '{}',
    covered_area_mu                 NUMERIC,
    zone_count                      INTEGER,
    prescription_mode               TEXT,
    diagnosis_summary               TEXT,

    has_prescription_map            BOOLEAN NOT NULL DEFAULT FALSE,
    has_thematic_figure             BOOLEAN NOT NULL DEFAULT FALSE,
    has_multispectral_diagnosis     BOOLEAN NOT NULL DEFAULT FALSE,

    prescription_map_artifact_id    UUID    REFERENCES alg.algorithm_artifacts(artifact_id),
    thematic_figure_artifact_id     UUID    REFERENCES alg.algorithm_artifacts(artifact_id),
    diagnosis_artifact_id           UUID    REFERENCES alg.algorithm_artifacts(artifact_id),
    zip_bundle_artifact_id          UUID    REFERENCES alg.algorithm_artifacts(artifact_id),

    created_at                      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 11. satellite
CREATE TABLE IF NOT EXISTS alg.satellite_prescription_summaries (
    algorithm_result_id             UUID    PRIMARY KEY
                                                REFERENCES alg.algorithm_results(algorithm_result_id),
    job_id                          UUID    NOT NULL REFERENCES alg.algorithm_jobs(job_id),

    satellite_source                TEXT    NOT NULL DEFAULT 'Sentinel-2',
    acquisition_date                DATE,
    cloud_cover_percent             NUMERIC,
    aoi_summary                     JSONB   NOT NULL DEFAULT '{}',
    aoi_bbox                        JSONB   NOT NULL DEFAULT '{}',
    covered_area_mu                 NUMERIC,
    zone_count                      INTEGER,
    prescription_mode               TEXT,
    diagnosis_summary               TEXT,

    has_aoi_preview                 BOOLEAN NOT NULL DEFAULT FALSE,
    has_prescription_map            BOOLEAN NOT NULL DEFAULT FALSE,
    has_thematic_figure             BOOLEAN NOT NULL DEFAULT FALSE,

    aoi_preview_artifact_id         UUID    REFERENCES alg.algorithm_artifacts(artifact_id),
    prescription_map_artifact_id    UUID    REFERENCES alg.algorithm_artifacts(artifact_id),
    thematic_figure_artifact_id     UUID    REFERENCES alg.algorithm_artifacts(artifact_id),
    zip_bundle_artifact_id          UUID    REFERENCES alg.algorithm_artifacts(artifact_id),

    created_at                      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ---------------------------------------------------------------------------
-- Seed: alg.algorithm_services
-- ---------------------------------------------------------------------------

INSERT INTO alg.algorithm_services
    (algorithm_key, display_name, service_name, service_url,
     algorithm_version, execution_mode, capability_tags)
VALUES
    ('rice_cultivation_plan',
     '水稻栽培方案',
     'cultivation-algorithm',
     'https://cultivation.rice.vin',
     'v0.1.0', 'async',
     '["full_plan","pdf_report","async_task"]'),

    ('rgb_fertilizer_prescription',
     'RGB 影像施肥处方',
     'rgb-fertilizer',
     'https://rgb.rice.vin',
     'v0.1.0', 'async',
     '["prescription_map","thematic_figure","async_task"]'),

    ('uav_multispectral_fertilizer_prescription',
     '无人机多光谱施肥处方',
     'uav-multispectral-fertilizer',
     'https://uav.rice.vin',
     'v0.1.0', 'async',
     '["prescription_map","thematic_figure","async_task","multispectral_diagnosis"]'),

    ('satellite_fertilizer_prescription',
     '卫星遥感施肥处方',
     'satellite-fertilizer',
     'https://satellite.rice.vin',
     'v0.1.0', 'async',
     '["prescription_map","thematic_figure","async_task","stac_auto","aoi_preview"]'),

    ('rice_phenology_prediction',
     '水稻生育期预测',
     'rice-phenology-algorithm',
     'https://phenology.rice.vin',
     'v0.1.0', 'sync',
     '["phenology_prediction","direct_seeded","transplanted"]')

ON CONFLICT (algorithm_key) DO UPDATE
    SET display_name     = EXCLUDED.display_name,
        service_name     = EXCLUDED.service_name,
        service_url      = EXCLUDED.service_url,
        algorithm_version = EXCLUDED.algorithm_version,
        execution_mode   = EXCLUDED.execution_mode,
        capability_tags  = EXCLUDED.capability_tags,
        updated_at       = NOW();

COMMIT;
