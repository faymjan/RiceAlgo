#!/usr/bin/env python
"""Check artifact storage configuration and read/write/delete access.

Tests the configured artifact storage backend by writing, reading, and deleting
a small sentinel file.  Does not require a running algorithm job or database.

Checks:
  1. Backend and config summary
  2. Write a test sentinel file
  3. Read back and verify content
  4. Delete the sentinel file
  5. (S3/MinIO only) bucket existence check

Usage
-----
    # Use whatever ARTIFACT_STORAGE_* vars are already set:
    python scripts/check_artifact_storage.py

    # Override for a quick local test:
    ARTIFACT_STORAGE_BACKEND=local ARTIFACT_STORAGE_ROOT=/tmp/rice-test \\
        python scripts/check_artifact_storage.py

Exit: 0 = all checks passed, 1 = one or more checks failed.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# Pass / fail tracker
# ---------------------------------------------------------------------------

_results: list[tuple[str, str, str]] = []  # (label, PASS/FAIL/SKIP, note)


def _pass(label: str, note: str = "") -> None:
    _results.append((label, "PASS", note))
    print(f"  PASS  {label}" + (f"  [{note}]" if note else ""))


def _fail(label: str, reason: str) -> None:
    _results.append((label, "FAIL", reason))
    print(f"  FAIL  {label}  — {reason}")


def _skip(label: str, reason: str = "") -> None:
    _results.append((label, "SKIP", reason))
    print(f"  SKIP  {label}" + (f"  [{reason}]" if reason else ""))


def _section(title: str) -> None:
    print(f"\n{'=' * 64}")
    print(f"  {title}")
    print("=" * 64)


# ---------------------------------------------------------------------------
# Local backend checks
# ---------------------------------------------------------------------------

def check_local(root: Path) -> bool:
    _section("Local filesystem backend")
    ok = True

    # 1. Root directory
    label = "storage_root_exists"
    if root.exists():
        if root.is_dir():
            _pass(label, str(root))
        else:
            _fail(label, f"{root} exists but is not a directory")
            return False
    else:
        try:
            root.mkdir(parents=True, exist_ok=True)
            _pass(label, f"created {root}")
        except Exception as exc:
            _fail(label, f"cannot create {root}: {exc}")
            return False

    # 2. Write sentinel
    sentinel_key = f"_check_sentinel/{int(time.time())}/test.txt"
    sentinel_path = root / sentinel_key
    sentinel_content = b"rice-algorithms artifact storage check OK"
    label_w = "write_sentinel"
    try:
        sentinel_path.parent.mkdir(parents=True, exist_ok=True)
        sentinel_path.write_bytes(sentinel_content)
        _pass(label_w, str(sentinel_path))
    except Exception as exc:
        _fail(label_w, str(exc))
        return False

    # 3. Read back
    label_r = "read_sentinel"
    try:
        data = sentinel_path.read_bytes()
        if data == sentinel_content:
            _pass(label_r, f"{len(data)} bytes match")
        else:
            _fail(label_r, f"content mismatch: got {data!r}")
            ok = False
    except Exception as exc:
        _fail(label_r, str(exc))
        ok = False

    # 4. Delete
    label_d = "delete_sentinel"
    try:
        sentinel_path.unlink(missing_ok=True)
        # clean up the parent dir if empty
        try:
            sentinel_path.parent.rmdir()
            sentinel_path.parent.parent.rmdir()
        except Exception:
            pass
        _pass(label_d)
    except Exception as exc:
        _fail(label_d, str(exc))
        ok = False

    # 5. Writable check via tempfile
    label_tmp = "tempfile_write"
    try:
        with tempfile.NamedTemporaryFile(dir=root, delete=True, suffix=".tmp") as tf:
            tf.write(b"tmp")
        _pass(label_tmp)
    except Exception as exc:
        _fail(label_tmp, str(exc))
        ok = False

    return ok


# ---------------------------------------------------------------------------
# S3-compatible backend checks (MinIO / S3 / OSS / COS)
# ---------------------------------------------------------------------------

def check_s3(backend: str, endpoint: str, bucket: str, access_key: str, secret_key: str) -> bool:
    _section(f"S3-compatible backend ({backend})")
    ok = True

    # Dependency check
    label_dep = "boto3_import"
    try:
        import boto3
        from botocore.config import Config
        _pass(label_dep, f"boto3 {boto3.__version__}")
    except ImportError:
        _fail(label_dep, "boto3 not installed — run: pip install boto3")
        return False

    # Client creation
    label_client = "s3_client"
    try:
        kwargs: dict = {
            "region_name": os.environ.get("ARTIFACT_STORAGE_REGION", "us-east-1"),
            "aws_access_key_id": access_key or None,
            "aws_secret_access_key": secret_key or None,
        }
        if endpoint:
            kwargs["endpoint_url"] = endpoint
        client = boto3.client("s3", **kwargs)
        _pass(label_client)
    except Exception as exc:
        _fail(label_client, str(exc))
        return False

    # Bucket head check
    label_bucket = "bucket_accessible"
    try:
        client.head_bucket(Bucket=bucket)
        _pass(label_bucket, bucket)
    except Exception as exc:
        err = str(exc)
        if "NoSuchBucket" in err or "404" in err:
            _fail(label_bucket, f"bucket {bucket!r} does not exist — create it first")
        elif "403" in err or "Forbidden" in err:
            _fail(label_bucket, f"access denied to bucket {bucket!r} — check credentials")
        else:
            _fail(label_bucket, err[:120])
        return False

    # Write sentinel object
    sentinel_key = f"_check_sentinel/{int(time.time())}/test.txt"
    sentinel_content = b"rice-algorithms artifact storage check OK"
    label_put = "put_object"
    try:
        client.put_object(Bucket=bucket, Key=sentinel_key, Body=sentinel_content,
                          ContentType="text/plain")
        _pass(label_put, f"s3://{bucket}/{sentinel_key}")
    except Exception as exc:
        _fail(label_put, str(exc))
        return False

    # Read back
    label_get = "get_object"
    try:
        resp = client.get_object(Bucket=bucket, Key=sentinel_key)
        data = resp["Body"].read()
        if data == sentinel_content:
            _pass(label_get, f"{len(data)} bytes match")
        else:
            _fail(label_get, f"content mismatch: got {data!r}")
            ok = False
    except Exception as exc:
        _fail(label_get, str(exc))
        ok = False

    # Delete sentinel
    label_del = "delete_object"
    try:
        client.delete_object(Bucket=bucket, Key=sentinel_key)
        _pass(label_del)
    except Exception as exc:
        _fail(label_del, str(exc))
        ok = False

    return ok


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    _section("Artifact Storage Check")

    backend = os.environ.get("ARTIFACT_STORAGE_BACKEND", "local").lower().strip()
    local_root = Path(os.environ.get("ARTIFACT_STORAGE_ROOT",
                                     "/opt/rice-algorithms/storage/artifacts"))
    bucket = os.environ.get("ARTIFACT_STORAGE_BUCKET", "rice-artifacts")
    endpoint = os.environ.get("ARTIFACT_STORAGE_ENDPOINT", "")
    access_key = os.environ.get("ARTIFACT_STORAGE_ACCESS_KEY", "")
    secret_key = os.environ.get("ARTIFACT_STORAGE_SECRET_KEY", "")

    print(f"  ARTIFACT_STORAGE_BACKEND : {backend}")
    if backend == "local":
        print(f"  ARTIFACT_STORAGE_ROOT    : {local_root}")
    else:
        print(f"  ARTIFACT_STORAGE_BUCKET  : {bucket}")
        print(f"  ARTIFACT_STORAGE_ENDPOINT: {endpoint or '(default)'}")
        print(f"  ACCESS_KEY configured    : {'YES' if access_key else 'NO'}")
        print(f"  SECRET_KEY configured    : {'YES' if secret_key else 'NO'}")

    if backend == "local":
        check_local(local_root)
    elif backend in ("s3", "minio", "oss", "cos"):
        check_s3(backend, endpoint, bucket, access_key, secret_key)
    else:
        _fail("backend_recognized", f"Unknown backend {backend!r}. "
              "Valid values: local, minio, s3, oss, cos")

    # Summary
    print(f"\n{'=' * 64}")
    print("  ARTIFACT STORAGE CHECK SUMMARY")
    print("=" * 64)
    passed = sum(1 for _, s, _ in _results if s == "PASS")
    failed = [(l, r) for l, s, r in _results if s == "FAIL"]
    skipped = sum(1 for _, s, _ in _results if s == "SKIP")
    print(f"  {passed}/{len(_results)} checks passed  "
          f"({skipped} skipped, {len(failed)} failed)")
    if failed:
        print(f"\n  Failed checks ({len(failed)}):")
        for lbl, reason in failed:
            print(f"    FAIL {lbl}: {reason[:120]}")
    print()
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
