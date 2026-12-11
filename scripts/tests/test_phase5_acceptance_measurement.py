from __future__ import annotations

import json
from pathlib import Path
import zipfile

import psutil
import rasterio

from scripts import generate_satellite_phase2_fixture as fixture
from scripts import real_data_acceptance as acceptance


def test_phase2_satellite_fixture_reproduces_recorded_output_grid_identity(tmp_path):
    source = tmp_path / "satellite_phase2_256.tif"
    fixture.generate(source)
    with rasterio.open(source) as dataset:
        assert (dataset.width, dataset.height, dataset.count) == (256, 256, 3)
        assert dataset.dtypes == ("uint16", "uint16", "uint16")
        assert str(dataset.crs) == "EPSG:32650"
        assert dataset.descriptions == ("red", "rededge", "nir")


def test_acceptance_default_workspace_is_repo_local_and_ignored():
    root = acceptance.DEFAULT_ACCEPTANCE_ROOT
    assert root.is_relative_to(acceptance.REPO_ROOT)
    assert root.parent.name == "phase5"
    assert root.parent.parent.name == "acceptance"
    ignore_text = (acceptance.REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".runtime/acceptance/" in ignore_text


def test_measurement_helpers_report_private_and_validate_artifact_set(tmp_path):
    memory = acceptance._single_process_memory(psutil.Process())
    assert memory["rss"] > 0
    assert memory["private"] >= 0

    payload = tmp_path / "metadata.json"
    payload.write_text(json.dumps({"status": "ok"}), encoding="utf-8")
    archive = tmp_path / "artifact.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("result.txt", "ok")
    result = acceptance._validate_output_artifacts({}, tmp_path)
    assert result["valid"] is True
    assert result["artifact_count"] == 2


def test_temp_cleanup_allows_only_empty_coordination_directory(tmp_path):
    leases = tmp_path / ".rice_raster_reservations"
    leases.mkdir()
    assert acceptance._temp_workspace_is_clean(tmp_path) is True
    (leases / "live.json").write_text("{}", encoding="utf-8")
    assert acceptance._temp_workspace_is_clean(tmp_path) is False
