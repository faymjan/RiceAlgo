from __future__ import annotations

import json

import pytest

import algorithm_runtime.result_manifest as manifest_module
from algorithm_runtime.result_manifest import (
    ResultMetadataChecksumMismatch,
    ResultMetadataReferenceOutsideRoot,
    ResultMetadataStagingReference,
    atomic_write_json,
    build_artifact_manifest,
    normalize_artifact_reference,
    public_local_absolute_path_count,
    repair_legacy_artifact_reference,
    resolve_artifact_reference,
    validate_result_manifest,
)


def test_metadata_relative_reference_write_and_post_promote_reference_resolves(tmp_path):
    result = tmp_path / "result"
    result.mkdir()
    artifact = result / "preview" / "map.png"
    artifact.parent.mkdir()
    artifact.write_bytes(b"png")

    reference = normalize_artifact_reference(artifact, result)

    assert reference == "preview/map.png"
    assert resolve_artifact_reference(result, reference) == artifact.resolve()


@pytest.mark.parametrize(
    "reference",
    ["../secret.txt", "nested/../../secret.txt", "/etc/passwd", r"\\server\share\result.tif"],
)
def test_path_traversal_rejected_and_reference_stays_inside_result_root(tmp_path, reference):
    result = tmp_path / "result"
    result.mkdir()

    with pytest.raises(ResultMetadataReferenceOutsideRoot):
        resolve_artifact_reference(result, reference, require_exists=False)


def test_windows_drive_absolute_reference_rejected_for_new_metadata(tmp_path):
    result = tmp_path / "result"
    result.mkdir()

    with pytest.raises(ResultMetadataReferenceOutsideRoot):
        resolve_artifact_reference(result, r"C:\private\result.tif", require_exists=False)


def test_public_runtime_reference_is_counted_as_local_path_leak():
    assert public_local_absolute_path_count({"preview": ".runtime/output/preview.png"}) == 1


def test_symlink_escape_is_rejected(tmp_path):
    result = tmp_path / "result"
    result.mkdir()
    outside = tmp_path / "secret.bin"
    outside.write_bytes(b"secret")
    link = result / "linked.bin"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation is unavailable")

    with pytest.raises(ResultMetadataReferenceOutsideRoot):
        resolve_artifact_reference(result, "linked.bin")


def test_legacy_final_absolute_path_read_compat(tmp_path):
    result = tmp_path / "result"
    result.mkdir()
    artifact = result / "result.tif"
    artifact.write_bytes(b"tif")

    assert resolve_artifact_reference(
        result, artifact, allow_legacy_final_absolute=True
    ) == artifact.resolve()


def test_legacy_stale_staging_repair_safe(tmp_path):
    staging = tmp_path / "output" / ".staging" / "task" / "display"
    final = tmp_path / "output" / "display__task"
    staging.mkdir(parents=True)
    final.mkdir()
    stale = staging / "preview.png"
    (final / "preview.png").write_bytes(b"png")

    assert repair_legacy_artifact_reference(
        stale, final, legacy_staging_root=staging
    ) == "preview.png"


def test_unknown_staging_path_not_rewritten(tmp_path):
    final = tmp_path / "output" / "display__task"
    final.mkdir(parents=True)
    (final / "preview.png").write_bytes(b"png")
    unknown = tmp_path / "other" / ".staging" / "wrong" / "preview.png"

    with pytest.raises(ResultMetadataStagingReference):
        repair_legacy_artifact_reference(
            unknown,
            final,
            legacy_staging_root=tmp_path / "output" / ".staging" / "task" / "display",
        )


def test_metadata_atomic_rewrite_preserves_old_file_if_replace_fails(tmp_path, monkeypatch):
    metadata = tmp_path / "metadata.json"
    metadata.write_text('{"old":true}', encoding="utf-8")

    def fail_replace(source, destination):
        raise PermissionError("test replace failure")

    monkeypatch.setattr(manifest_module.os, "replace", fail_replace)
    with pytest.raises(PermissionError):
        atomic_write_json(metadata, {"new": True})

    assert json.loads(metadata.read_text(encoding="utf-8")) == {"old": True}
    assert not list(tmp_path.glob(".metadata.json.*.tmp"))


def test_manifest_validation_detects_checksum_mismatch(tmp_path):
    result = tmp_path / "result"
    result.mkdir()
    artifact = result / "artifact.bin"
    artifact.write_bytes(b"original")
    payload = {
        "result_manifest": {
            "schema": "rice-algorithms/result-manifest/v1",
            "artifacts": build_artifact_manifest(result),
        }
    }
    atomic_write_json(result / "metadata.json", payload)
    artifact.write_bytes(b"changed")

    with pytest.raises(ResultMetadataChecksumMismatch):
        validate_result_manifest(result, required_artifacts=("metadata.json", "artifact.bin"))
