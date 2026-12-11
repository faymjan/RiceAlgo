from agronomy_config import get_agronomy_config_snapshot


def test_snapshot_exposes_unified_crop_schema_and_legacy_mirrors():
    snap = get_agronomy_config_snapshot(30, crop_type="wheat")

    schema = snap.get("crop_schema") or {}
    assert schema.get("crop_type") == "wheat"
    assert isinstance(schema.get("stage_config"), dict)
    assert isinstance(schema.get("thresholds"), dict)
    assert isinstance(schema.get("algo"), dict)

    assert snap.get("stage_params") == schema.get("stage_config")
    assert snap.get("thresholds") == schema.get("thresholds")
    assert snap.get("crop_algo") == schema.get("algo")

