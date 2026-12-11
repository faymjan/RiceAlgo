"""Retention executor for governed Algorithm Platform artifacts."""

from __future__ import annotations

import argparse
import json
import logging
from typing import Any

from .artifact_storage import delete_artifact
from .platform_store import PlatformJobStore


logger = logging.getLogger(__name__)


def purge_expired_artifacts(
    store: PlatformJobStore | None = None, *, as_of: str | None = None, dry_run: bool = False
) -> dict[str, Any]:
    """Delete expired objects first, then their metadata; retain failed rows for retry."""
    store = store or PlatformJobStore()
    expired = store.expired_artifacts(as_of=as_of)
    purged: list[str] = []
    failures: list[dict[str, str]] = []
    for artifact in expired:
        artifact_id = str(artifact["artifact_id"])
        if dry_run:
            continue
        try:
            delete_artifact(str(artifact["storage_uri"]))
            store.delete_artifact_record(artifact_id)
            purged.append(artifact_id)
        except Exception as exc:
            logger.exception("expired artifact purge failed: %s", artifact_id)
            failures.append({"artifact_id": artifact_id, "error_type": type(exc).__name__})
    return {
        "dry_run": dry_run,
        "expired_count": len(expired),
        "purged_count": len(purged),
        "purged_artifact_ids": purged,
        "failures": failures,
    }


__all__ = ["purge_expired_artifacts"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    result = purge_expired_artifacts(dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 1 if result["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
