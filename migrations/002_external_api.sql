-- =============================================================================
-- Migration 002: External API — clients, API keys, artifact storage columns,
--                download audit events
-- Database : rice_algorithms_runtime
-- Schema   : alg
-- Run once : psql $RICE_ALGORITHMS_DATABASE_URL -f 002_external_api.sql
-- Safe     : all CREATE TABLE / ADD COLUMN use IF NOT EXISTS; no DROP; no TRUNCATE
-- =============================================================================

BEGIN;

-- ---------------------------------------------------------------------------
-- 1. alg.external_clients
--    Registry of external departments / systems that consume algorithm APIs.
--    One row per integration partner.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.external_clients (
    client_id           UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    client_name         TEXT        NOT NULL UNIQUE,
    contact_name        TEXT,
    contact_phone       TEXT,
    allowed_algorithms  JSONB       NOT NULL DEFAULT '[]',
    -- JSON array of algorithm_key strings this client is permitted to call.
    -- Empty array means all algorithms are permitted.
    status              TEXT        NOT NULL DEFAULT 'active'
                            CHECK (status IN ('active', 'suspended', 'revoked')),
    notes               TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE alg.external_clients IS
    'Registry of external business systems / departments consuming algorithm APIs.';
COMMENT ON COLUMN alg.external_clients.allowed_algorithms IS
    'JSON array of algorithm_key strings. Empty array = all algorithms permitted.';

CREATE INDEX IF NOT EXISTS idx_ext_clients_status
    ON alg.external_clients (status);

-- Seed: placeholder row so FK constraints in api_keys can be created
-- (operators replace this with real client rows via admin tooling)
INSERT INTO alg.external_clients
    (client_name, status, notes)
VALUES
    ('_placeholder', 'suspended', 'System placeholder — replace with real client rows')
ON CONFLICT (client_name) DO NOTHING;

-- ---------------------------------------------------------------------------
-- 2. alg.external_api_keys
--    API keys issued to external clients.
--    Only the prefix + bcrypt/argon2 hash are stored; the full key is shown
--    once at issuance and not stored anywhere.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.external_api_keys (
    api_key_id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id           UUID        NOT NULL REFERENCES alg.external_clients(client_id),
    api_key_prefix      TEXT        NOT NULL,   -- first 8 chars, safe to show in logs
    api_key_hash        TEXT        NOT NULL,   -- bcrypt/argon2 hash of full key
    description         TEXT,
    status              TEXT        NOT NULL DEFAULT 'active'
                            CHECK (status IN ('active', 'expired', 'revoked')),
    expires_at          TIMESTAMPTZ,            -- NULL = no expiry
    last_used_at        TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE alg.external_api_keys IS
    'API keys for external client authentication. Only prefix + hash stored.';
COMMENT ON COLUMN alg.external_api_keys.api_key_prefix IS
    'First 8 characters of the issued key, safe to include in logs and UI.';
COMMENT ON COLUMN alg.external_api_keys.api_key_hash IS
    'bcrypt or argon2id hash of the full key. Full key is never stored.';

CREATE UNIQUE INDEX IF NOT EXISTS idx_ext_api_keys_prefix
    ON alg.external_api_keys (api_key_prefix);
CREATE INDEX IF NOT EXISTS idx_ext_api_keys_client
    ON alg.external_api_keys (client_id);
CREATE INDEX IF NOT EXISTS idx_ext_api_keys_status
    ON alg.external_api_keys (status);

-- ---------------------------------------------------------------------------
-- 3. alg.algorithm_artifacts — add missing columns (idempotent ADD COLUMN)
--    001_alg_schema.sql already created this table with:
--      artifact_id, job_id, algorithm_result_id, artifact_type, display_name,
--      file_name, storage_uri, public_download_path, mime_type, size_bytes,
--      checksum_sha256, is_primary, created_at
--    This migration adds: storage_backend, storage_bucket, storage_key,
--      algorithm_key, visibility, expires_at
-- ---------------------------------------------------------------------------

ALTER TABLE alg.algorithm_artifacts
    ADD COLUMN IF NOT EXISTS algorithm_key  TEXT,
    ADD COLUMN IF NOT EXISTS storage_backend TEXT NOT NULL DEFAULT 'local',
    -- local | minio | s3 | oss | cos
    ADD COLUMN IF NOT EXISTS storage_bucket  TEXT,
    -- Null for local backend. Bucket name for object storage.
    ADD COLUMN IF NOT EXISTS storage_key     TEXT,
    -- Object key within the bucket (without bucket prefix).
    -- For local: relative path within ARTIFACT_STORAGE_ROOT.
    ADD COLUMN IF NOT EXISTS visibility      TEXT NOT NULL DEFAULT 'client'
                                                 CHECK (visibility IN ('internal', 'client', 'public')),
    -- internal: service-to-service only
    -- client: accessible to authenticated external client
    -- public: no auth needed (reserved for future use)
    ADD COLUMN IF NOT EXISTS expires_at      TIMESTAMPTZ;
    -- Null = no expiry. Used for time-limited download links.

COMMENT ON COLUMN alg.algorithm_artifacts.storage_backend IS
    'Storage backend type: local | minio | s3 | oss | cos.';
COMMENT ON COLUMN alg.algorithm_artifacts.storage_bucket IS
    'Bucket name for object storage backends. NULL for local.';
COMMENT ON COLUMN alg.algorithm_artifacts.storage_key IS
    'Object key within bucket. For local: relative path within ARTIFACT_STORAGE_ROOT.';
COMMENT ON COLUMN alg.algorithm_artifacts.visibility IS
    'client = external clients with valid API key; internal = service-to-service only.';

-- ---------------------------------------------------------------------------
-- 4. alg.artifact_download_events
--    Append-only audit log of every file download attempt.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alg.artifact_download_events (
    download_event_id   UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    artifact_id         UUID        NOT NULL REFERENCES alg.algorithm_artifacts(artifact_id),
    job_id              UUID        NOT NULL REFERENCES alg.algorithm_jobs(job_id),
    client_id           UUID        REFERENCES alg.external_clients(client_id),
    api_key_id          UUID        REFERENCES alg.external_api_keys(api_key_id),
    download_status     TEXT        NOT NULL DEFAULT 'success'
                            CHECK (download_status IN ('success', 'failed', 'forbidden', 'not_found')),
    ip_address          TEXT,
    user_agent          TEXT,
    bytes_sent          BIGINT,
    duration_ms         INTEGER,
    error_message       TEXT,
    downloaded_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE alg.artifact_download_events IS
    'Append-only audit log: every artifact download attempt by external clients.';
COMMENT ON COLUMN alg.artifact_download_events.client_id IS
    'NULL if download was by an unauthenticated request (which should be rejected).';

CREATE INDEX IF NOT EXISTS idx_art_dl_events_artifact
    ON alg.artifact_download_events (artifact_id, downloaded_at DESC);
CREATE INDEX IF NOT EXISTS idx_art_dl_events_client
    ON alg.artifact_download_events (client_id, downloaded_at DESC)
    WHERE client_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_art_dl_events_downloaded_at
    ON alg.artifact_download_events (downloaded_at DESC);

-- ---------------------------------------------------------------------------
-- 5. Update CHECK constraint safety guard
--    (Existing constraint on storage_backend DEFAULT already enforced above.
--     This adds a formal check for existing rows if any already exist.)
-- ---------------------------------------------------------------------------

DO $$
BEGIN
    -- Add CHECK constraint on storage_backend if not already present
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_schema = 'alg'
          AND table_name = 'algorithm_artifacts'
          AND constraint_type = 'CHECK'
          AND constraint_name = 'chk_artifacts_storage_backend'
    ) THEN
        ALTER TABLE alg.algorithm_artifacts
            ADD CONSTRAINT chk_artifacts_storage_backend
            CHECK (storage_backend IN ('local','minio','s3','oss','cos'));
    END IF;
END
$$;

COMMIT;
