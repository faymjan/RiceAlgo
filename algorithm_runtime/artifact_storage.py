"""Artifact storage backend abstraction — Claude-C6.

Provides a uniform interface for saving and retrieving algorithm output files
across two backends:

  local   — files on the local filesystem (Phase 1 / development)
  s3      — S3-compatible object storage: AWS S3, MinIO, Alibaba OSS, Tencent COS

Configuration (environment variables):

  ARTIFACT_STORAGE_BACKEND   local | minio | s3 | oss | cos   (default: local)
  ARTIFACT_STORAGE_ROOT      Absolute path for local backend   (default: /opt/rice-algorithms/storage/artifacts)
  ARTIFACT_STORAGE_BUCKET    Bucket name for object storage    (default: rice-artifacts)
  ARTIFACT_STORAGE_ENDPOINT  Endpoint URL for MinIO / OSS / COS (not needed for AWS S3)
  ARTIFACT_STORAGE_ACCESS_KEY  Access key ID
  ARTIFACT_STORAGE_SECRET_KEY  Secret access key
  ARTIFACT_STORAGE_REGION    Region (default: us-east-1, ignored for MinIO)

Security contract:
  - storage_uri is an INTERNAL field — callers must never return it to external clients.
  - public_download_path is the ONLY path exposed in external API responses.
  - open_artifact_stream() is called server-side by the download endpoint; the stream
    is piped to the HTTP response without exposing any internal path.
"""
from __future__ import annotations

import hashlib
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Generator

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_BACKEND = os.environ.get("ARTIFACT_STORAGE_BACKEND", "local").lower().strip()
_LOCAL_ROOT = Path(
    os.environ.get("ARTIFACT_STORAGE_ROOT", "/opt/rice-algorithms/storage/artifacts")
)
_BUCKET = os.environ.get("ARTIFACT_STORAGE_BUCKET", "rice-artifacts")
_ENDPOINT = os.environ.get("ARTIFACT_STORAGE_ENDPOINT", "")
_ACCESS_KEY = os.environ.get("ARTIFACT_STORAGE_ACCESS_KEY", "")
_SECRET_KEY = os.environ.get("ARTIFACT_STORAGE_SECRET_KEY", "")
_REGION = os.environ.get("ARTIFACT_STORAGE_REGION", "us-east-1")

_S3_BACKENDS = {"s3", "minio", "oss", "cos"}


def get_backend() -> str:
    return _BACKEND


# ---------------------------------------------------------------------------
# Path / key builders
# ---------------------------------------------------------------------------

def _date_parts() -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    return f"{now.year:04d}", f"{now.month:02d}"


def build_storage_key(algorithm_key: str, job_id: str, file_name: str) -> str:
    """Build the canonical object key / relative path for an artifact.

    Pattern: {algorithm_key}/{yyyy}/{mm}/{job_id}/{file_name}
    This is used as:
      - The object key in S3/MinIO/OSS/COS
      - The relative path appended to _LOCAL_ROOT for the local backend
    """
    yyyy, mm = _date_parts()
    return f"{algorithm_key}/{yyyy}/{mm}/{job_id}/{file_name}"


def build_storage_uri(algorithm_key: str, job_id: str, file_name: str) -> str:
    """Build the internal storage URI.

    Local:  /opt/rice-algorithms/storage/artifacts/{algorithm_key}/yyyy/mm/{job_id}/{file}
    S3:     s3://{bucket}/{algorithm_key}/yyyy/mm/{job_id}/{file}
    MinIO:  s3://{bucket}/{algorithm_key}/yyyy/mm/{job_id}/{file}  (same scheme)
    OSS:    oss://{bucket}/{algorithm_key}/yyyy/mm/{job_id}/{file}
    COS:    cos://{bucket}/{algorithm_key}/yyyy/mm/{job_id}/{file}

    IMPORTANT: This URI is INTERNAL. Never include it in external API responses.
    """
    key = build_storage_key(algorithm_key, job_id, file_name)
    if _BACKEND == "local":
        return str(_LOCAL_ROOT / key)
    if _BACKEND in ("s3", "minio"):
        return f"s3://{_BUCKET}/{key}"
    if _BACKEND == "oss":
        return f"oss://{_BUCKET}/{key}"
    if _BACKEND == "cos":
        return f"cos://{_BUCKET}/{key}"
    return str(_LOCAL_ROOT / key)


def build_public_download_path(artifact_id: str) -> str:
    """Build the external-facing API path for artifact download.

    This is the ONLY path that may be returned to external clients.
    It contains no storage backend details, no bucket name, no filesystem path.
    """
    return f"/api/external/algorithm-artifacts/{artifact_id}/download"


# ---------------------------------------------------------------------------
# SHA-256 checksum
# ---------------------------------------------------------------------------

def calculate_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def calculate_sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Local backend
# ---------------------------------------------------------------------------

def _local_save(key: str, data: bytes) -> str:
    """Save bytes to local filesystem. Returns absolute path."""
    dest = _LOCAL_ROOT / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    logger.debug("Artifact saved locally: %s (%d bytes)", dest, len(data))
    return str(dest)


def _local_open_stream(storage_uri: str, chunk_size: int = 65536) -> Generator[bytes, None, None]:
    """Yield file chunks from a local storage URI."""
    path = Path(storage_uri)
    if not path.exists():
        raise FileNotFoundError(f"Artifact file not found: {storage_uri}")
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            yield chunk


# ---------------------------------------------------------------------------
# S3-compatible backend (MinIO / AWS S3 / OSS / COS)
# ---------------------------------------------------------------------------

def _s3_client():
    """Return a boto3 S3 client configured for the current backend."""
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:
        raise RuntimeError(
            "boto3 is required for S3/MinIO/OSS/COS storage backend. "
            "Install with: pip install boto3"
        ) from exc

    kwargs: dict = {
        "region_name": _REGION,
        "aws_access_key_id": _ACCESS_KEY or None,
        "aws_secret_access_key": _SECRET_KEY or None,
        "config": Config(connect_timeout=3, read_timeout=3, retries={"max_attempts": 1}),
    }
    if _ENDPOINT:
        kwargs["endpoint_url"] = _ENDPOINT

    return boto3.client("s3", **kwargs)


def artifact_storage_ready() -> bool:
    """Probe the configured artifact backend without exposing credentials."""
    try:
        if _BACKEND == "local":
            _LOCAL_ROOT.mkdir(parents=True, exist_ok=True)
            return _LOCAL_ROOT.is_dir() and os.access(_LOCAL_ROOT, os.W_OK)
        if _BACKEND in _S3_BACKENDS:
            _s3_client().head_bucket(Bucket=_BUCKET)
            return True
        return False
    except Exception as exc:
        logger.warning("artifact storage readiness failed: %s", type(exc).__name__)
        return False


def _s3_save(key: str, data: bytes, mime_type: str | None = None) -> str:
    """Upload bytes to S3-compatible storage. Returns s3:// URI."""
    client = _s3_client()
    extra: dict = {}
    if mime_type:
        extra["ContentType"] = mime_type
    client.put_object(Bucket=_BUCKET, Key=key, Body=data, **extra)
    scheme = {"minio": "s3", "s3": "s3", "oss": "oss", "cos": "cos"}.get(_BACKEND, "s3")
    uri = f"{scheme}://{_BUCKET}/{key}"
    logger.debug("Artifact uploaded to %s", uri)
    return uri


def _s3_open_stream(storage_uri: str, chunk_size: int = 65536) -> Generator[bytes, None, None]:
    """Stream object from S3-compatible storage."""
    # Parse URI: s3://bucket/key  or  oss://bucket/key
    rest = storage_uri.split("://", 1)[1] if "://" in storage_uri else storage_uri
    bucket, _, key = rest.partition("/")
    client = _s3_client()
    response = client.get_object(Bucket=bucket, Key=key)
    body: IO[bytes] = response["Body"]
    try:
        while True:
            chunk = body.read(chunk_size)
            if not chunk:
                break
            yield chunk
    finally:
        body.close()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def save_artifact(
    *,
    algorithm_key: str,
    job_id: str,
    file_name: str,
    data: bytes,
    mime_type: str | None = None,
) -> dict:
    """Save artifact bytes to the configured backend.

    Returns a dict with storage metadata suitable for inserting into
    alg.algorithm_artifacts (all internal fields — never return storage_uri
    to external callers).

    Returned keys:
      storage_backend, storage_bucket, storage_key, storage_uri,
      size_bytes, checksum_sha256
    """
    key = build_storage_key(algorithm_key, job_id, file_name)
    size_bytes = len(data)
    checksum = calculate_sha256(data)

    if _BACKEND == "local":
        uri = _local_save(key, data)
        bucket = None
    elif _BACKEND in _S3_BACKENDS:
        uri = _s3_save(key, data, mime_type)
        bucket = _BUCKET
    else:
        logger.warning("Unknown storage backend %r, falling back to local", _BACKEND)
        uri = _local_save(key, data)
        bucket = None

    return {
        "storage_backend": _BACKEND,
        "storage_bucket": bucket,
        "storage_key": key,
        "storage_uri": uri,          # INTERNAL ONLY — never expose to external callers
        "size_bytes": size_bytes,
        "checksum_sha256": checksum,
    }


def save_artifact_from_path(
    *,
    algorithm_key: str,
    job_id: str,
    file_name: str,
    source_path: Path | str,
    mime_type: str | None = None,
) -> dict:
    """Save artifact from an existing local file path to the configured backend.

    Avoids loading the entire file into memory — reads in chunks for large files.
    """
    source_path = Path(source_path)
    if not source_path.exists():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    key = build_storage_key(algorithm_key, job_id, file_name)
    size_bytes = source_path.stat().st_size
    checksum = calculate_sha256_file(source_path)

    if _BACKEND == "local":
        # For local → local: write file to canonical storage path
        dest = _LOCAL_ROOT / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(str(source_path), str(dest))
        uri = str(dest)
        bucket = None
    elif _BACKEND in _S3_BACKENDS:
        # Stream upload for large files
        client = _s3_client()
        extra: dict = {}
        if mime_type:
            extra["ContentType"] = mime_type
        with open(source_path, "rb") as f:
            client.upload_fileobj(f, _BUCKET, key, ExtraArgs=extra if extra else None)
        scheme = {"minio": "s3", "s3": "s3", "oss": "oss", "cos": "cos"}.get(_BACKEND, "s3")
        uri = f"{scheme}://{_BUCKET}/{key}"
        bucket = _BUCKET
    else:
        dest = _LOCAL_ROOT / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        import shutil
        shutil.copy2(str(source_path), str(dest))
        uri = str(dest)
        bucket = None

    logger.debug("Artifact stored: %s → %s (%d bytes)", source_path.name, uri, size_bytes)
    return {
        "storage_backend": _BACKEND,
        "storage_bucket": bucket,
        "storage_key": key,
        "storage_uri": uri,          # INTERNAL ONLY
        "size_bytes": size_bytes,
        "checksum_sha256": checksum,
    }


def open_artifact_stream(
    storage_uri: str,
    chunk_size: int = 65536,
) -> Generator[bytes, None, None]:
    """Open an artifact for streaming download.

    This is called server-side by the HTTP download endpoint.
    The resulting byte chunks are piped to the HTTP response.
    The storage_uri is NEVER sent to the client.

    Raises FileNotFoundError if the artifact cannot be found.
    """
    if storage_uri.startswith(("s3://", "oss://", "cos://")):
        yield from _s3_open_stream(storage_uri, chunk_size)
    else:
        # Local path
        yield from _local_open_stream(storage_uri, chunk_size)


def delete_artifact(storage_uri: str) -> None:
    """Delete one internal artifact URI without accepting caller-controlled paths."""
    if storage_uri.startswith(("s3://", "oss://", "cos://")):
        rest = storage_uri.split("://", 1)[1]
        bucket, separator, key = rest.partition("/")
        if not separator or not bucket or not key or ".." in Path(key).parts:
            raise ValueError("invalid governed object storage URI")
        _s3_client().delete_object(Bucket=bucket, Key=key)
        return

    root = _LOCAL_ROOT.expanduser().resolve()
    path = Path(storage_uri).expanduser().resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("local artifact URI is outside ARTIFACT_STORAGE_ROOT") from exc
    path.unlink(missing_ok=True)
