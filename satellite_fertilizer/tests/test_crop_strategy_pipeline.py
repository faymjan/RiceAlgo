import numpy as np

from agronomy_config import get_agronomy_config_snapshot
from crops import CropIndexPolicy, build_primary_index, get_crop_strategy, _normalize_texture_window_size
from processing import generate_nfoa_prescription
from rx_service import PrescriptionEngine


def _bands() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    h, w = 10, 10
    red = np.full((h, w), 0.22, dtype=np.float32)
    nir = np.full((h, w), 0.60, dtype=np.float32)
    rededge = np.tile(np.linspace(0.10, 0.42, w, dtype=np.float32), (h, 1))
    return red, nir, rededge


def test_strategy_registry_returns_crop_specific_strategy():
    assert get_crop_strategy("rice").name == "rice"
    assert get_crop_strategy("wheat").name == "wheat"
    assert get_crop_strategy("unknown").name == "rice"


def test_wheat_early_stage_uses_score_fusion_primary_index_policy():
    red, nir, rededge = _bands()
    ndvi = (nir - red) / (nir + red + 1e-8)
    ndre = (nir - rededge) / (nir + rededge + 1e-8)
    snap = get_agronomy_config_snapshot(20, crop_type="wheat")

    wheat_policy = get_crop_strategy("wheat").build_index_policy(
        dat=20,
        stage_name="tillering",
        algo_cfg=snap.get("crop_algo"),
    )
    blended = build_primary_index(ndvi=ndvi, ndre=ndre, policy=wheat_policy)

    assert wheat_policy.primary_index == "score_fusion"
    fusion = dict(wheat_policy.score_fusion or {})
    assert bool(fusion.get("enabled", False))
    assert float(fusion.get("ndre_weight", 0.0)) > 0.5
    assert not np.allclose(blended, ndre)
    assert np.all(np.isfinite(blended))
    assert float(np.nanmin(blended)) >= 0.0
    assert float(np.nanmax(blended)) <= 1.0


def test_generate_nfoa_prescription_emits_crop_policy_diagnostics():
    red, nir, rededge = _bands()

    *_rest, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=20,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        crop_type="wheat",
        has_true_red=True,
    )

    index_policy = diagnostics.get("index_policy") or {}
    assert index_policy.get("crop_type") == "wheat"
    assert index_policy.get("strategy") == "wheat"
    assert index_policy.get("primary_index") in ("ndre", "ndre_blend_ndvi", "score_fusion")
    assert "segment" in index_policy
    assert "ndvi_guard_min" in index_policy
    assert isinstance(index_policy.get("score_fusion"), dict)
    idx_diag = diagnostics.get("index_diagnostics") or {}
    assert idx_diag.get("score_fusion_osavi_source") in ("real", "ndvi_proxy", None)
    assert "execution_policy" in diagnostics
    assert "reference_policy" in diagnostics
    assert "response_policy" in diagnostics


def test_response_policy_curve_override_is_applied():
    red, nir, rededge = _bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type="wheat")
    snapshot["crop_algo"]["response_policy"]["curve"] = [
        {"dat_min": 0, "dat_max": 1000, "gain": 0.55},
    ]

    *_rest, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )

    resp = diagnostics.get("response_policy") or {}
    seg = resp.get("segment") or {}
    assert resp.get("source") == "curve"
    assert abs(float(resp.get("gain") or 0.0) - 0.55) < 1e-6
    assert seg.get("dat_min") == 0


def test_wheat_response_gain_is_smooth_near_stage_boundary_without_curve_override():
    red, nir, rededge = _bands()
    snapshot = get_agronomy_config_snapshot(35, crop_type="wheat")
    snapshot["crop_algo"]["response_policy"]["curve"] = []
    snapshot["crop_algo"]["response_policy"]["transition_days"] = 4.0

    *_rest34, diag34 = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=34,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )
    *_rest35, diag35 = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=35,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )

    g34 = float((diag34.get("response_policy") or {}).get("gain") or 0.0)
    g35 = float((diag35.get("response_policy") or {}).get("gain") or 0.0)
    rule = str((diag35.get("response_policy") or {}).get("rule") or "")
    assert "smooth" in rule
    assert abs(g35 - g34) < 0.2


def test_rx_core_exposes_crop_strategy_and_primary_index_policy():
    red, nir, rededge = _bands()
    snapshot = get_agronomy_config_snapshot(20, crop_type="wheat")

    core = PrescriptionEngine._compute_rx_core(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=20,
        month_hint=None,
        n_target_kg_ha=120.0,
        n_fraction=0.46,
        crop_type="wheat",
        smooth_size=5,
        gsd_m=10.0,
        crop_mask=np.ones_like(red, dtype=bool),
        quality_mask=np.ones_like(red, dtype=bool),
        agronomy_snapshot=snapshot,
    )

    assert core.get("crop_strategy") == "wheat"
    assert core.get("primary_index") in ("ndre", "ndre_blend_ndvi", "score_fusion")
    policy = core.get("primary_index_policy") or {}
    assert policy.get("crop_type") == "wheat"
    assert policy.get("strategy") == "wheat"


def test_score_fusion_disabled_falls_back_to_ndre_path():
    red, nir, rededge = _bands()
    ndvi = (nir - red) / (nir + red + 1e-8)
    ndre = (nir - rededge) / (nir + rededge + 1e-8)

    policy = CropIndexPolicy(
        primary_index="score_fusion",
        ndvi_weight=0.2,
        ndvi_guard_min=0.0,
        notes="test",
        segment={},
        score_fusion={
            "enabled": False,
            "ndre_weight": 0.7,
            "ndvi_weight": 0.2,
            "osavi_weight": 0.1,
            "texture_weight": 0.1,
        },
    )
    out = build_primary_index(ndvi=ndvi, ndre=ndre, policy=policy)

    assert bool((policy.score_fusion or {}).get("enabled", True)) is False
    assert np.allclose(out, ndre)


def test_score_fusion_clips_when_score_min_ge_score_max():
    red, nir, rededge = _bands()
    ndvi = (nir - red) / (nir + red + 1e-8)
    ndre = (nir - rededge) / (nir + rededge + 1e-8)

    policy = CropIndexPolicy(
        primary_index="score_fusion",
        ndvi_weight=0.2,
        ndvi_guard_min=0.0,
        notes="test",
        segment={},
        score_fusion={
            "enabled": True,
            "ndre_weight": 0.8,
            "ndvi_weight": 0.2,
            "osavi_weight": 0.0,
            "texture_weight": 0.0,
            "score_min": 1.0,
            "score_max": 1.0,
        },
    )
    out = build_primary_index(ndvi=ndvi, ndre=ndre, policy=policy)

    assert np.all(np.isfinite(out))
    assert float(np.min(out)) >= 1.0
    assert float(np.max(out)) <= 1.000001


def test_texture_window_normalization_handles_even_negative_and_extreme_values():
    assert _normalize_texture_window_size(4) == 5
    assert _normalize_texture_window_size(-3) == 3
    assert _normalize_texture_window_size(1000) == 1001


