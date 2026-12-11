import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CASE_ROOT = ROOT / "fixtures" / "algorithm_golden_cases"
ALGORITHMS = {
    "cultivation",
    "phenology",
    "rgb_fertilization",
    "multispectral_fertilization",
    "satellite_fertilization",
}
REQUIRED = {
    "README.md",
    "valid_request.json",
    "expected_response_schema.json",
    "invalid_or_incomplete_request.json",
    "not_applicable_or_failure_request.json",
}


def test_all_five_algorithm_case_directories_exist():
    assert {path.name for path in CASE_ROOT.iterdir() if path.is_dir()} == ALGORITHMS


def test_each_case_has_required_parseable_files():
    for algorithm in sorted(ALGORITHMS):
        case_dir = CASE_ROOT / algorithm
        assert REQUIRED <= {path.name for path in case_dir.iterdir() if path.is_file()}
        assert (case_dir / "README.md").read_text(encoding="utf-8").strip()
        for name in REQUIRED - {"README.md"}:
            payload = json.loads((case_dir / name).read_text(encoding="utf-8"))
            assert isinstance(payload, dict) and payload


def test_referenced_real_imagery_exists():
    expected = {
        ROOT / "uav_multispectral_fertilizer/resources/input/task_89873f516ade47ff8af162eccf45a11d/one.tif",
        ROOT / "satellite_fertilizer/resources/outputs/e2e_3e30acc0/algorithm_input_source_clip.tif",
    }
    assert all(path.is_file() and path.stat().st_size > 0 for path in expected)


def test_multispectral_asset_manifest_and_aoi_are_fixed():
    case_dir = CASE_ROOT / "multispectral_fertilization"
    asset = json.loads((case_dir / "input_asset_manifest.json").read_text(encoding="utf-8"))
    assert asset["sha256"] == "c0315f41108b6ea3a0736e86a12e2a5684d78334ced0369993fc318c55855fe1"
    assert asset["aoi_source"] == "raster_footprint"
    assert asset["is_manual_field_boundary"] is False
    assert asset["asset_type"] == "UAV_MULTISPECTRAL_ORTHOMOSAIC"
    assert asset["sensor_model"] == "DJI_M3M"
    assert asset["processing_level"] == "ORTHOMOSAIC"
    assert asset["provenance_status"] == "CONFIRMED"
    assert asset["has_valid_pixels"] is True
    aoi_path = ROOT / asset["aoi_path"]
    aoi = json.loads(aoi_path.read_text(encoding="utf-8"))
    assert aoi["type"] == "FeatureCollection"
    assert aoi["features"][0]["properties"]["aoi_source"] == "raster_footprint"


def test_rgb_external_asset_manifest_is_traceable_and_not_multispectral():
    case_dir = CASE_ROOT / "rgb_fertilization"
    asset = json.loads((case_dir / "asset_manifest.json").read_text(encoding="utf-8"))
    assert asset["sha256"] == "9cd887ae181e8fa9d7238bc2b89a5fb0e1cf2f5505a59518ef7a284b59708be6"
    assert asset["asset_type"] == "UAV_RGB_ORTHOMOSAIC"
    assert asset["sensor_type"] == "RGB_CAMERA"
    assert asset["band_mapping"] == {"1": "red", "2": "green", "3": "blue", "4": "alpha"}
    assert asset["multispectral_composite"] is False
    assert asset["provenance_status"] == "PARTIALLY_CONFIRMED"
    assert asset["source_origin_status"] == "UNRESOLVED"
    assert asset["modality_confirmed"] is True
    assert asset["scientific_validation_status"] == "LIMITED"
    assert asset["has_valid_pixels"] is True
    assert not Path(asset["external_asset_path_hint"]).is_absolute()

    consistency = json.loads((case_dir / "execution_consistency_report.json").read_text(encoding="utf-8"))
    assert consistency["execution_mode"] == "real"
    assert consistency["input_asset_sha256"] == asset["sha256"]
    assert len(consistency["corrected_runs"]) >= 2
    assert consistency["consistent"] is True
    assert consistency["core_result_sha256"]

    validation = json.loads((case_dir / "engineering_validation_report.json").read_text(encoding="utf-8"))
    assert validation["current_contract_regression"] == 0
    assert validation["unexplained_engineering_failure"] == 0
    assert validation["core_formula_or_model_changed"] is False
