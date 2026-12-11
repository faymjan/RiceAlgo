"""RGB production identity wrapper for an immutable source checkout."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any


SOURCE_REPOSITORY = "https://github.com/faymjan/rice-algorithms"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(repo: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def stable_manifest_sha256(manifest: dict[str, Any]) -> str:
    payload = json.dumps(
        manifest,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def runtime_source_identity(entrypoint: str | os.PathLike[str]) -> dict[str, Any]:
    """Return auditable source/process identity without changing runtime state."""

    source = Path(entrypoint).resolve()
    repo = Path(__file__).resolve().parent.parent
    git_head = _git(repo, "rev-parse", "HEAD")
    built_commit = os.environ.get("ALGORITHM_GIT_COMMIT", "").strip()
    head = git_head or built_commit or "NOT_VERIFIABLE"
    branch = _git(repo, "branch", "--show-current") or (
        f"IMAGE_COMMIT:{built_commit}" if built_commit else "NOT_VERIFIABLE"
    )
    porcelain = _git(repo, "status", "--porcelain")
    return {
        "source_repo": SOURCE_REPOSITORY,
        "source_commit": head,
        "source_branch": branch,
        "source_worktree_dirty": (
            bool(porcelain) if porcelain is not None else False if built_commit else "NOT_VERIFIABLE"
        ),
        "entrypoint": source.relative_to(repo).as_posix(),
        "entrypoint_sha256": _sha256(source),
        "process_cwd": str(Path.cwd().resolve()),
        "process_id": os.getpid(),
    }


def with_runtime_identity(manifest: dict[str, Any], entrypoint: str | os.PathLike[str]) -> dict[str, Any]:
    """Attach current source identity and a checksum of the stable contract."""

    contract = dict(manifest)
    contract["manifest_contract_sha256"] = stable_manifest_sha256(contract)
    contract.update(runtime_source_identity(entrypoint))
    return contract
