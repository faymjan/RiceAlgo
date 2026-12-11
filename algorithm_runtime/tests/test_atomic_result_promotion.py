from __future__ import annotations

import os
from pathlib import Path

import pytest

import algorithm_runtime.result_promotion as promotion
from algorithm_runtime.result_promotion import (
    ResultDestinationConflict,
    ResultPromotionPermissionDenied,
    ResultPromotionSourceMissing,
    atomic_promote_directory,
    write_result_identity,
)


REQUIRED_ARTIFACTS = ("artifact.bin", "report.pdf")


def _identity(task_id: str) -> dict[str, str]:
    return {"algorithm": "test", "task_id": task_id, "storage_id": task_id}


def _complete(directory: Path, identity: dict[str, str], *, artifact: bytes = b"result") -> Path:
    directory.mkdir(parents=True)
    (directory / "artifact.bin").write_bytes(artifact)
    (directory / "report.pdf").write_bytes(b"%PDF-test")
    write_result_identity(directory, identity, REQUIRED_ARTIFACTS)
    return directory


def test_promote_new_destination_pass(tmp_path):
    source = _complete(tmp_path / "staging" / "task-a", _identity("task-a"))
    destination = tmp_path / "output" / "task-a"

    outcome = atomic_promote_directory(
        source, destination, _identity("task-a"), required_artifacts=REQUIRED_ARTIFACTS
    )

    assert outcome.destination == destination.resolve()
    assert outcome.reused_existing is False
    assert not source.exists()
    assert (destination / "artifact.bin").read_bytes() == b"result"


def test_promote_existing_same_identity_idempotent(tmp_path):
    identity = _identity("task-a")
    source = _complete(tmp_path / "staging" / "task-a", identity, artifact=b"retry")
    destination = _complete(tmp_path / "output" / "task-a", identity, artifact=b"published")

    outcome = atomic_promote_directory(
        source, destination, identity, required_artifacts=REQUIRED_ARTIFACTS
    )

    assert outcome.reused_existing is True
    assert source.exists(), "caller may safely clean this retry staging tree after reuse"
    assert (destination / "artifact.bin").read_bytes() == b"published"


def test_promote_existing_different_identity_fail_closed(tmp_path):
    source = _complete(tmp_path / "staging" / "task-a", _identity("task-a"))
    destination = _complete(tmp_path / "output" / "shared-name", _identity("task-b"), artifact=b"keep")

    with pytest.raises(ResultDestinationConflict, match="RESULT_DESTINATION_CONFLICT"):
        atomic_promote_directory(
            source, destination, _identity("task-a"), required_artifacts=REQUIRED_ARTIFACTS
        )

    assert source.exists()
    assert (destination / "artifact.bin").read_bytes() == b"keep"


def test_promote_source_missing(tmp_path):
    with pytest.raises(ResultPromotionSourceMissing, match="RESULT_PROMOTION_SOURCE_MISSING"):
        atomic_promote_directory(
            tmp_path / "missing",
            tmp_path / "output" / "task-a",
            _identity("task-a"),
            required_artifacts=REQUIRED_ARTIFACTS,
        )


def test_promote_transient_sharing_retry(tmp_path, monkeypatch):
    source = _complete(tmp_path / "staging" / "task-a", _identity("task-a"))
    destination = tmp_path / "output" / "task-a"
    real_rename = os.rename
    attempts: list[tuple[Path, Path]] = []
    sleeps: list[float] = []

    def flaky_rename(src, dst):
        attempts.append((Path(src), Path(dst)))
        if len(attempts) < 3:
            raise OSError(32, "The process cannot access the file")
        return real_rename(src, dst)

    monkeypatch.setattr(promotion.os, "rename", flaky_rename)
    outcome = atomic_promote_directory(
        source,
        destination,
        _identity("task-a"),
        required_artifacts=REQUIRED_ARTIFACTS,
        sleep=sleeps.append,
    )

    assert outcome.reused_existing is False
    assert len(attempts) == 3
    assert sleeps == [0.1, 0.25]
    assert destination.is_dir()


def test_no_valid_destination_overwrite(tmp_path):
    source = _complete(tmp_path / "staging" / "task-a", _identity("task-a"), artifact=b"new")
    destination = _complete(tmp_path / "output" / "shared-name", _identity("task-b"), artifact=b"valid")

    with pytest.raises(ResultDestinationConflict):
        atomic_promote_directory(
            source, destination, _identity("task-a"), required_artifacts=REQUIRED_ARTIFACTS
        )

    assert (destination / "artifact.bin").read_bytes() == b"valid"
    assert source.exists()


def test_staging_preserved_on_promote_failure(tmp_path, monkeypatch):
    source = _complete(tmp_path / "staging" / "task-a", _identity("task-a"))
    destination = tmp_path / "output" / "task-a"

    def denied_rename(src, dst):
        raise PermissionError(5, "Access is denied", src, dst)

    monkeypatch.setattr(promotion.os, "rename", denied_rename)
    with pytest.raises(ResultPromotionPermissionDenied, match="RESULT_PROMOTION_PERMISSION_DENIED"):
        atomic_promote_directory(
            source, destination, _identity("task-a"), required_artifacts=REQUIRED_ARTIFACTS
        )

    assert source.is_dir()
    assert (source / "artifact.bin").read_bytes() == b"result"
    assert not destination.exists()
