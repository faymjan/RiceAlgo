import pytest

from agronomy_config import (
    CROP_STAGE_CONFIG_MAP,
    RICE_STAGE_CONFIG,
    WHEAT_STAGE_CONFIG,
    get_agronomy_config_snapshot,
    get_crop_stage_params,
    get_rice_stage_params,
    get_wheat_stage_params,
    normalize_crop_type,
)
from rx_request_normalizer import (
    normalize_baseline_mode_strict,
    normalize_crop_type_strict,
    normalize_output_mode_strict,
    normalize_region_code_strict,
    normalize_unified_rx_params,
)


def test_crop_configs_are_independent_objects():
    assert CROP_STAGE_CONFIG_MAP["rice"] is RICE_STAGE_CONFIG
    assert CROP_STAGE_CONFIG_MAP["wheat"] is WHEAT_STAGE_CONFIG
    assert RICE_STAGE_CONFIG is not WHEAT_STAGE_CONFIG


def test_normalize_crop_type_defaults_to_rice():
    assert normalize_crop_type(None) == "rice"
    assert normalize_crop_type("unknown") == "rice"
    assert normalize_crop_type("WHEAT") == "wheat"


def test_strict_api_enums_reject_silent_crop_region_and_mode_fallbacks():
    assert normalize_crop_type_strict("WHEAT") == "wheat"
    assert normalize_region_code_strict(None) == "default"
    assert normalize_output_mode_strict(None) == "quantitative"
    assert normalize_baseline_mode_strict(None) == "nitrogen_target"

    with pytest.raises(ValueError, match="CROP_TYPE_INVALID"):
        normalize_crop_type_strict("wheatt")
    with pytest.raises(ValueError, match="CROP_TYPE_INVALID"):
        normalize_crop_type_strict("maize")
    with pytest.raises(ValueError, match="REGION_CODE_INVALID"):
        normalize_region_code_strict("unknown")
    with pytest.raises(ValueError, match="OUTPUT_MODE_INVALID"):
        normalize_output_mode_strict("quantiative")
    with pytest.raises(ValueError, match="BASELINE_MODE_INVALID"):
        normalize_baseline_mode_strict("nitorgen")


def test_unified_rx_normalizer_uses_strict_enums_for_formal_tasks():
    with pytest.raises(ValueError, match="CROP_TYPE_INVALID"):
        normalize_unified_rx_params({"crop_type": "wheatt"}, default_output_root="resources/outputs")
    with pytest.raises(ValueError, match="OUTPUT_MODE_INVALID"):
        normalize_unified_rx_params({"output_mode": "quantiative"}, default_output_root="resources/outputs")
    with pytest.raises(ValueError, match="REGION_CODE_INVALID"):
        normalize_unified_rx_params({"region_code": "unknown"}, default_output_root="resources/outputs")
    with pytest.raises(ValueError, match="BASELINE_MODE_INVALID"):
        normalize_unified_rx_params({"baseline_mode": "auto"}, default_output_root="resources/outputs")


def test_stage_routing_works_for_both_crops():
    rice_stage, _ = get_crop_stage_params("rice", 30)
    wheat_stage, _ = get_crop_stage_params("wheat", 30)

    assert rice_stage in RICE_STAGE_CONFIG
    assert wheat_stage in WHEAT_STAGE_CONFIG
    assert get_rice_stage_params(30)[0] == rice_stage
    assert get_wheat_stage_params(30)[0] == wheat_stage


def test_snapshot_contains_crop_type_and_growth_days():
    rice = get_agronomy_config_snapshot(35, crop_type="rice")
    wheat = get_agronomy_config_snapshot(35, crop_type="wheat")

    assert rice["crop_type"] == "rice"
    assert wheat["crop_type"] == "wheat"
    assert int(rice["growth_days"]) == 35
    assert int(wheat["growth_days"]) == 35
    assert isinstance(rice.get("crop_algo"), dict)
    assert isinstance(wheat.get("crop_algo"), dict)
    assert rice["crop_algo"].get("index_policy") != wheat["crop_algo"].get("index_policy")
    assert isinstance(rice.get("crop_schema"), dict)
    assert isinstance(wheat.get("crop_schema"), dict)
    assert rice["stage_params"] == (rice.get("crop_schema") or {}).get("stage_config")
    assert wheat["crop_algo"] == (wheat.get("crop_schema") or {}).get("algo")


def test_snapshot_exposes_reference_policy_defaults_for_strategy_layer():
    rice = get_agronomy_config_snapshot(30, crop_type="rice")
    wheat = get_agronomy_config_snapshot(30, crop_type="wheat")

    rice_ref = ((rice.get("crop_algo") or {}).get("reference_policy") or {})
    wheat_ref = ((wheat.get("crop_algo") or {}).get("reference_policy") or {})

    assert "edge_buffer_pixels" in rice_ref
    assert "bright_cap_percentile" in rice_ref
    assert "min_ref_pixels" in rice_ref
    assert "texture_var_percentile" in wheat_ref
    assert "texture_window" in wheat_ref
    assert "min_ref_pixels" in wheat_ref


def test_snapshot_exposes_scene_policy_for_crop_aware_stac_scoring():
    rice = get_agronomy_config_snapshot(30, crop_type="rice")
    wheat = get_agronomy_config_snapshot(50, crop_type="wheat")

    rice_scene = ((rice.get("crop_algo") or {}).get("scene_policy") or {})
    wheat_scene = ((wheat.get("crop_algo") or {}).get("scene_policy") or {})

    assert "age_weight" in rice_scene
    assert "cloud_weight" in rice_scene
    assert "coverage_weight" in rice_scene
    assert "stage_segments" in wheat_scene
    assert isinstance(wheat_scene.get("stage_segments"), list)


def test_snapshot_exposes_score_fusion_policy_for_index_upgrade_path():
    wheat = get_agronomy_config_snapshot(20, crop_type="wheat")
    idx = ((wheat.get("crop_algo") or {}).get("index_policy") or {})
    segments = list(idx.get("stage_segments") or [])
    assert isinstance(idx.get("score_fusion"), dict)
    early = next((seg for seg in segments if int(seg.get("dat_min", 0)) == 0), {})
    assert str(early.get("primary_index") or "") == "score_fusion"
    assert bool(((early.get("score_fusion") or {}).get("enabled", False)))


