from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

import prescription_service as service


def _constant_rgb(shape):
    return {
        "red": np.full(shape, 0.2, dtype=np.float32),
        "green": np.full(shape, 0.6, dtype=np.float32),
        "blue": np.full(shape, 0.1, dtype=np.float32),
    }


def _config():
    return SimpleNamespace(
        x_mode="rb",
        pnc_scale=10.0,
        veg_index_mode="exg",
        Ns=100.0,
        DAT=30,
        crop_variety="general",
        nitrogen_fraction=0.46,
    )


def _run_constant_chain(tmp_path, shape, *, skip_classification=True):
    workspace = tmp_path / f"work_{shape[0]}_{shape[1]}_{int(skip_classification)}"
    workspace.mkdir()
    return service._rgb_compute_chain_disk_backed(
        _constant_rgb(shape),
        workspace=workspace,
        cfg=_config(),
        skip_classification=skip_classification,
    )


def test_unusable_nni_continuous_path_is_uniform_baseline(tmp_path):
    result = _run_constant_chain(tmp_path, (8, 11), skip_classification=True)

    assert result["nni_usable"] is False
    assert np.asarray(result["nni"]) == pytest.approx(1.0)
    assert np.asarray(result["nr"]) == pytest.approx(100.0)
    assert np.asarray(result["fert"]) == pytest.approx(100.0 / 0.46, rel=1e-6)


def test_unusable_nni_policy_does_not_depend_on_x_position_or_width(tmp_path):
    narrow = _run_constant_chain(tmp_path, (8, 11), skip_classification=True)
    wide = _run_constant_chain(tmp_path, (8, 23), skip_classification=True)

    narrow_fert = np.asarray(narrow["fert"])
    wide_fert = np.asarray(wide["fert"])
    assert np.unique(narrow_fert).size == 1
    assert np.unique(wide_fert).size == 1
    assert narrow_fert[0, 0] == pytest.approx(narrow_fert[0, -1])
    assert wide_fert[0, 0] == pytest.approx(wide_fert[0, -1])
    assert narrow_fert[0, 0] == pytest.approx(wide_fert[0, 0])


def test_unusable_nni_policy_does_not_depend_on_y_position(tmp_path):
    result = _run_constant_chain(tmp_path, (13, 11), skip_classification=True)
    fertilizer = np.asarray(result["fert"])

    assert fertilizer[0, 5] == pytest.approx(fertilizer[-1, 5])
    assert np.unique(fertilizer).size == 1


def test_unusable_nni_policy_is_same_for_continuous_and_classified_paths(tmp_path):
    continuous = _run_constant_chain(tmp_path, (8, 11), skip_classification=True)
    classified = _run_constant_chain(tmp_path, (8, 11), skip_classification=False)

    assert np.asarray(continuous["nni"]) == pytest.approx(np.asarray(classified["nni"]))
    assert np.asarray(continuous["fert"]) == pytest.approx(np.asarray(classified["fert"]))


def _write_constant_geotiff(path, *, west, north):
    profile = {
        "driver": "GTiff",
        "height": 8,
        "width": 11,
        "count": 3,
        "dtype": "float32",
        "crs": "EPSG:32650",
        "transform": from_origin(west, north, 1.0, 1.0),
    }
    bands = _constant_rgb((8, 11))
    with rasterio.open(path, "w", **profile) as dataset:
        dataset.write(bands["red"], 1)
        dataset.write(bands["green"], 2)
        dataset.write(bands["blue"], 3)


def _valid_machine_values(path):
    with rasterio.open(path) as dataset:
        values = dataset.read(1)
        return values[values != dataset.nodata]


def test_identical_image_translation_invariance_and_truthful_result(tmp_path, monkeypatch):
    monkeypatch.delenv("FAST_MODE", raising=False)
    monkeypatch.setenv("SMART_TEST_MODE", "1")
    source_a = tmp_path / "constant_a.tif"
    source_b = tmp_path / "constant_b.tif"
    _write_constant_geotiff(source_a, west=500000.0, north=3500000.0)
    _write_constant_geotiff(source_b, west=510000.0, north=3510000.0)

    result_a = service.generate_prescription(
        str(source_a), output_root=str(tmp_path / "out_a"), skip_classification=True
    )
    result_b = service.generate_prescription(
        str(source_b), output_root=str(tmp_path / "out_b"), skip_classification=True
    )
    values_a = _valid_machine_values(result_a["dji_machine_tif"])
    values_b = _valid_machine_values(result_b["dji_machine_tif"])

    assert np.unique(values_a).size == 1
    assert np.unique(values_b).size == 1
    assert values_a[0] == pytest.approx(values_b[0])
    assert values_a[0] == pytest.approx(100.0 / 0.46 / 15.0, rel=1e-5)
    assert result_a["stats"]["nni_unavailable_policy"] == "UNIFORM_BASELINE"
    assert result_a["stats"]["synthetic_gradient"] is False
    assert result_a["stats"]["continuous_spatial_variation"] is False
    assert result_a["stats"]["execution_levels"] == 1


def test_unavailable_nni_user_range_uses_uniform_midpoint(tmp_path, monkeypatch):
    monkeypatch.delenv("FAST_MODE", raising=False)
    monkeypatch.setenv("SMART_TEST_MODE", "1")
    source = tmp_path / "constant_user_range.tif"
    _write_constant_geotiff(source, west=500000.0, north=3500000.0)

    result = service.generate_prescription(
        str(source),
        output_root=str(tmp_path / "out_user_range"),
        skip_classification=True,
        dose_control_mode="USER_RANGE",
        min_rate_kg_per_mu=8.0,
        max_rate_kg_per_mu=12.0,
    )
    values = _valid_machine_values(result["dji_machine_tif"])

    assert np.unique(values).size == 1
    assert values[0] == pytest.approx(10.0)
    assert result["stats"]["dose_control_mode"] == "USER_RANGE"
    assert result["stats"]["continuous_spatial_variation"] is False
