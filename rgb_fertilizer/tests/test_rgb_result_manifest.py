from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from algorithm_runtime.result_manifest import (
    ResultMetadataReferenceOutsideRoot,
    ResultMetadataStagingReference,
    public_local_absolute_path_count,
    resolve_artifact_reference,
    staging_reference_count,
)
from algorithm_runtime.result_promotion import write_result_identity
from result_manifest import (
    RGB_METADATA_ARTIFACT_FIELDS,
    RGB_REQUIRED_ARTIFACTS,
    normalize_and_write_rgb_metadata,
    public_rgb_result,
    repair_rgb_result_metadata,
    validate_rgb_result_manifest,
)
from result_promotion import promote_rgb_result_directory, rgb_result_identity


TASK_ID = "9ae448bec6e6422ca9bf8208fff25261"
DISPLAY_NAME = "nyygfx_20260912205556_rgb"
PROVENANCE = {
    "algorithm_commit": "a" * 40,
    "manifest_contract_sha256": "b" * 64,
}


def _files(root: Path) -> None:
    root.mkdir(parents=True)
    for name, content in {
        "analysis_report_rgb.pdf": b"%PDF-test",
        "fertilizer_rgb.tif": b"II*\x00test",
        "prescription_machine.zip": b"PK\x03\x04test",
        "prescription_preview_rgb.png": b"png-preview",
        "agb_vis_rgb.png": b"png-agb",
        "pnc_vis_rgb.png": b"png-pnc",
        "nni_vis_rgb.png": b"png-nni",
        "cluster_vis_rgb.png": b"png-cluster",
        "rice_n_req_rgb.tif": b"tif-n",
        "rice_prescription_rgb_dji.tif": b"tif-dji",
    }.items():
        (root / name).write_bytes(content)


def _legacy_metadata(root: Path, staging: Path) -> dict:
    return {
        "field_boundary_path": r"E:\private\field.shp",
        "multi_band_path": r"E:\private\input.tif",
        "stats": {
            "preview_png": str(staging / "prescription_preview_rgb.png"),
            "preview_png_rel": f"resources/task/{DISPLAY_NAME}/prescription_preview_rgb.png",
            "agb_png_rel": f"resources/output/{DISPLAY_NAME}/agb_vis_rgb.png",
            "pnc_png_rel": f"resources/output/{DISPLAY_NAME}/pnc_vis_rgb.png",
            "nni_png_rel": f"resources/output/{DISPLAY_NAME}/nni_vis_rgb.png",
            "cluster_png_rel": f"resources/output/{DISPLAY_NAME}/cluster_vis_rgb.png",
            "scientific_value": 42,
        },
    }


def _write_legacy_metadata(root: Path, staging: Path) -> None:
    (root / "metadata.json").write_text(
        json.dumps(_legacy_metadata(root, staging)), encoding="utf-8"
    )


def test_recovered_task_metadata_repair_and_all_references_exist(tmp_path):
    final = tmp_path / "output" / f"{DISPLAY_NAME}__{TASK_ID}"
    staging = tmp_path / "output" / ".staging" / TASK_ID / DISPLAY_NAME
    _files(final)
    (final / "project_all_bundle.zip").write_bytes(b"dynamic-download-cache")
    _write_legacy_metadata(final, staging)
    before = {
        name: hashlib.sha256((final / name).read_bytes()).hexdigest()
        for name in RGB_REQUIRED_ARTIFACTS if name != "metadata.json"
    }
    identity = rgb_result_identity(TASK_ID, DISPLAY_NAME)
    write_result_identity(final, identity, RGB_REQUIRED_ARTIFACTS)

    repaired = repair_rgb_result_metadata(
        final,
        expected_identity=identity,
        provenance=PROVENANCE,
        legacy_staging_root=staging,
    )

    assert repaired["stats"]["scientific_value"] == 42
    assert staging_reference_count(repaired) == 0
    assert public_local_absolute_path_count(repaired) == 0
    assert repaired["field_boundary_path"] == "input:field.shp"
    assert repaired["multi_band_path"] == "input:input.tif"
    manifest_references = {
        record["reference"] for record in repaired["result_manifest"]["artifacts"]
    }
    assert "project_all_bundle.zip" not in manifest_references
    for field, expected_name in RGB_METADATA_ARTIFACT_FIELDS.items():
        assert repaired["stats"][field] == expected_name
        assert resolve_artifact_reference(final, repaired["stats"][field]).is_file()
    after = {
        name: hashlib.sha256((final / name).read_bytes()).hexdigest()
        for name in RGB_REQUIRED_ARTIFACTS if name != "metadata.json"
    }
    assert before == after


def test_no_staging_reference_after_promote_and_new_rgb_task_manifest_valid(tmp_path):
    output = tmp_path / "output"
    staging = output / ".staging" / TASK_ID / DISPLAY_NAME
    _files(staging)
    _write_legacy_metadata(staging, staging)
    result = {
        "output_dir": str(staging),
        "fertilizer_n_tif": str(staging / "rice_n_req_rgb.tif"),
        "fertilizer_f_tif": str(staging / "fertilizer_rgb.tif"),
        "dji_machine_tif": str(staging / "rice_prescription_rgb_dji.tif"),
        "dji_machine_zip": str(staging / "prescription_machine.zip"),
        "metadata": str(staging / "metadata.json"),
        "stats": _legacy_metadata(staging, staging)["stats"],
        "zip_urls": {},
        "zip_bundles": {},
        "fertilizer_overlay_png_url": None,
    }

    promoted, outcome = promote_rgb_result_directory(
        staging, output, TASK_ID, result, provenance=PROVENANCE
    )
    metadata = validate_rgb_result_manifest(
        outcome.destination,
        expected_identity=rgb_result_identity(TASK_ID, DISPLAY_NAME),
    )

    assert staging_reference_count(metadata) == 0
    assert staging_reference_count(promoted) == 0
    assert public_local_absolute_path_count(metadata) == 0
    assert promoted["task_dir"].endswith(TASK_ID)
    assert all(TASK_ID in route for route in promoted["zip_bundles"].values())


def test_public_local_absolute_path_count_zero(tmp_path):
    final = tmp_path / "output" / "display__task"
    final.mkdir(parents=True)
    (final / "fertilizer_rgb.tif").write_bytes(b"tif")
    (final / "metadata.json").write_text("{}", encoding="utf-8")
    result = {
        "output_dir": str(final),
        "task_dir": "display__task",
        "fertilizer_f_tif": str(final / "fertilizer_rgb.tif"),
        "metadata": str(final / "metadata.json"),
        "metadata_rel": f"resources/output/{DISPLAY_NAME}/metadata.json",
        "stats": {"preview_png": "prescription_preview_rgb.png"},
        "download_readiness": {"ok": True},
        "fertilizer_overlay_png_url": "/resources/output/old-display/fertilizer_overlay.png",
    }

    public = public_rgb_result(result)

    assert "output_dir" not in public
    assert public["fertilizer_f_tif"] == "artifact:fertilizer_rgb.tif"
    assert public["metadata"] == "artifact:metadata.json"
    assert public["fertilizer_overlay_png_url"] == (
        "/resources/output/display__task/fertilizer_overlay.png"
    )
    assert public_local_absolute_path_count(public) == 0


def test_recovered_task_sidecars_are_repaired_atomically(tmp_path):
    final = tmp_path / "output" / f"{DISPLAY_NAME}__{TASK_ID}"
    staging = tmp_path / "output" / ".staging" / TASK_ID / DISPLAY_NAME
    _files(final)
    _write_legacy_metadata(final, staging)
    write_result_identity(
        final,
        rgb_result_identity(TASK_ID, DISPLAY_NAME),
        RGB_REQUIRED_ARTIFACTS,
    )
    legacy_result = {
        "task_dir": DISPLAY_NAME,
        "output_dir": str(final),
        "fertilizer_f_tif": str(final / "fertilizer_rgb.tif"),
        "metadata": str(final / "metadata.json"),
        "metadata_rel": f"resources/output/{DISPLAY_NAME}/metadata.json",
        "stats": _legacy_metadata(final, staging)["stats"],
        "zip_bundles": {"project_all": f"api/download-zip/{DISPLAY_NAME}"},
    }
    (final / "result_metadata.json").write_text(
        json.dumps({"result_summary": legacy_result, "metrics": legacy_result["stats"]}),
        encoding="utf-8",
    )
    (final / "summary.json").write_text(
        json.dumps({"artifacts": [{"public_download_path": str(final / "fertilizer_rgb.tif")}] }),
        encoding="utf-8",
    )

    repair_rgb_result_metadata(
        final,
        expected_identity=rgb_result_identity(TASK_ID, DISPLAY_NAME),
        provenance=PROVENANCE,
        legacy_staging_root=staging,
    )

    for filename in ("metadata.json", "result_metadata.json", "summary.json"):
        payload = json.loads((final / filename).read_text(encoding="utf-8"))
        assert staging_reference_count(payload) == 0
        assert public_local_absolute_path_count(payload) == 0
    sidecar = json.loads((final / "result_metadata.json").read_text(encoding="utf-8"))
    assert sidecar["result_summary"]["task_dir"].endswith(TASK_ID)
    assert sidecar["result_summary"]["fertilizer_f_tif"] == "artifact:fertilizer_rgb.tif"


def test_unknown_staging_path_is_not_repaired(tmp_path):
    final = tmp_path / "output" / f"{DISPLAY_NAME}__{TASK_ID}"
    expected_staging = tmp_path / "output" / ".staging" / TASK_ID / DISPLAY_NAME
    unknown_staging = tmp_path / "other" / ".staging" / TASK_ID / DISPLAY_NAME
    _files(final)
    payload = _legacy_metadata(final, unknown_staging)
    (final / "metadata.json").write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ResultMetadataStagingReference):
        normalize_and_write_rgb_metadata(
            final,
            expected_identity=rgb_result_identity(TASK_ID, DISPLAY_NAME),
            provenance=PROVENANCE,
            legacy_staging_root=expected_staging,
        )


def test_known_basename_outside_governed_roots_is_not_repaired(tmp_path):
    final = tmp_path / "output" / f"{DISPLAY_NAME}__{TASK_ID}"
    staging = tmp_path / "output" / ".staging" / TASK_ID / DISPLAY_NAME
    _files(final)
    payload = _legacy_metadata(final, staging)
    outside = tmp_path / "outside" / "prescription_preview_rgb.png"
    outside.parent.mkdir()
    outside.write_bytes(b"outside")
    payload["stats"]["preview_png"] = str(outside)
    (final / "metadata.json").write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ResultMetadataReferenceOutsideRoot):
        normalize_and_write_rgb_metadata(
            final,
            expected_identity=rgb_result_identity(TASK_ID, DISPLAY_NAME),
            provenance=PROVENANCE,
            legacy_staging_root=staging,
        )


def test_public_artifact_reference_traversal_is_rejected():
    with pytest.raises(ResultMetadataReferenceOutsideRoot):
        public_rgb_result({"metadata": "artifact:../metadata.json"})
