import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "fixtures" / "algorithm_golden_cases" / "multispectral_fertilization"


def _load(name: str) -> dict:
    return json.loads((CASE_DIR / name).read_text(encoding="utf-8"))


def test_m3m_candidate_manifest_is_traceable_and_distinct_from_rgb():
    asset = _load("candidate_asset_manifest.json")
    assert asset["case_id"] == "m3m_case_002"
    assert asset["asset_id"] == "img_multispectral_camera_UNKNOWN_7c1711e6"
    assert asset["asset_type"] == "UAV_MULTISPECTRAL_ORTHOMOSAIC"
    assert asset["sensor_type"] == "MULTISPECTRAL_CAMERA"
    assert asset["sensor_model"] == "DJI_M3M"
    assert asset["asset_type"] != "UAV_RGB_ORTHOMOSAIC"
    assert asset["modality_confirmed"] is True
    assert not Path(asset["external_asset_reference"]).is_absolute()


def test_m3m_candidate_band_mapping_remains_unresolved():
    asset = _load("candidate_asset_manifest.json")
    assert asset["band_count"] == 5
    assert asset["band_descriptions"] == [None, None, None, None, None]
    assert asset["band_mapping"] is None
    assert asset["band_mapping_status"] == "UNRESOLVED"
    assert asset["alpha_band"] is None
    assert asset["algorithm_contract_status"] == "NOT_ELIGIBLE_BAND_MAPPING_UNRESOLVED"
    assert asset["algorithm_smoke"]["status"] == "NOT_RUN"


def test_m3m_candidate_provenance_keeps_unknown_fields_unresolved():
    asset = _load("candidate_asset_manifest.json")
    assert asset["provenance_status"] == "PARTIALLY_CONFIRMED"
    assert asset["source_origin_status"] == "UNRESOLVED"
    assert asset["usage_rights"] == "USER_PROVIDED_FOR_RESEARCH"
    assert asset["scientific_validation_status"] == "LIMITED"
    assert asset["radiometric_calibration_status"] == "UNKNOWN"
    assert asset["reflectance_calibration_status"] == "UNKNOWN"
    assert set(asset["source_fields"].values()) == {"UNKNOWN"}
    assert asset["source_manifest"]["status"] == "FOUND_AND_VALIDATED"
    assert asset["source_manifest"]["source_case_id"] == "m3m_case_001"
    assert asset["source_manifest"]["band_layout_declaration"] == "AUTO_DETECT_FROM_FILE"
    assert asset["source_manifest"]["band_layout_evidence_status"] == "INSUFFICIENT_FOR_MAPPING"
    assert asset["band_mapping"] is None
    assert asset["band_mapping_status"] == "UNRESOLVED"


def test_m3m_candidate_does_not_replace_fixed_golden_asset():
    candidate = _load("candidate_asset_manifest.json")
    golden = _load("input_asset_manifest.json")
    assert candidate["sha256"] == "7c1711e653ff9078363979011e81860cd8d825cdee259d614c323ab22ecfaf1a"
    assert golden["sha256"] == "c0315f41108b6ea3a0736e86a12e2a5684d78334ced0369993fc318c55855fe1"
    assert candidate["sha256"] != golden["sha256"]
    assert candidate["golden_asset_comparison"]["same_file"] is False
    assert candidate["default_golden_asset_replaced"] is False
