import numpy as np
import pytest

from agronomy_config import get_agronomy_config_snapshot
from processing import generate_nfoa_prescription, _water_filling_mean_restore


def _sample_bands() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    h, w = 8, 8
    red = np.full((h, w), 0.20, dtype=np.float32)
    nir = np.full((h, w), 0.60, dtype=np.float32)
    rededge = np.tile(np.linspace(0.10, 0.40, w, dtype=np.float32), (h, 1))
    return red, nir, rededge


def test_water_filling_reaches_target_mean_when_feasible():
    vals = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32)
    mask = np.ones_like(vals, dtype=bool)
    out, meta = _water_filling_mean_restore(
        vals,
        mask,
        lower=1.0,
        upper=5.0,
        target_mean=3.5,
        max_iter=12,
        tol=1e-6,
    )
    assert meta.get('applied') is True
    assert meta.get('hit_bound') is False
    assert abs(float(np.mean(out[mask])) - 3.5) <= 1e-3


def test_water_filling_reports_hit_bound_when_target_unreachable():
    vals = np.array([[2.5, 2.8], [2.9, 3.0]], dtype=np.float32)
    mask = np.ones_like(vals, dtype=bool)
    out, meta = _water_filling_mean_restore(
        vals,
        mask,
        lower=1.0,
        upper=3.0,
        target_mean=10.0,
        max_iter=8,
        tol=1e-6,
    )
    assert meta.get('applied') is True
    assert meta.get('hit_bound') is True
    assert float(np.max(out[mask])) <= 3.0 + 1e-6


def test_water_filling_empty_mask_returns_without_apply():
    vals = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32)
    mask = np.zeros_like(vals, dtype=bool)
    out, meta = _water_filling_mean_restore(
        vals,
        mask,
        lower=0.0,
        upper=5.0,
        target_mean=2.0,
    )
    assert np.array_equal(out, vals)
    assert meta.get('applied') is False


def test_water_filling_single_pixel_respects_bounds():
    vals = np.array([[1.0]], dtype=np.float32)
    mask = np.array([[True]], dtype=bool)
    out, meta = _water_filling_mean_restore(
        vals,
        mask,
        lower=0.0,
        upper=2.0,
        target_mean=1.8,
        max_iter=8,
        tol=1e-6,
    )
    assert meta.get('applied') is True
    assert abs(float(out[0, 0]) - 1.8) <= 1e-3


def _large_sample_bands(h: int, w: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    red = np.full((h, w), 0.20, dtype=np.float32)
    nir = np.full((h, w), 0.60, dtype=np.float32)
    rededge = np.tile(np.linspace(0.10, 0.40, w, dtype=np.float32), (h, 1))
    return red, nir, rededge


@pytest.mark.parametrize(
    ('shape_hw', 'expected_strategy'),
    [
        ((30, 30), 'default_dense'),
        ((20, 20), 'mid_widen'),
        ((10, 10), 'sparse_widen'),
    ],
)
def test_reference_window_adaptive_strategy_switches_by_sample_density(shape_hw, expected_strategy):
    h, w = shape_hw
    red, nir, rededge = _large_sample_bands(h, w)
    snapshot = get_agronomy_config_snapshot(30, crop_type='wheat')
    snapshot['thresholds']['ndre_reference_percentiles']['adaptive'] = {
        'enabled': True,
        'min_samples': 500,
        'coverage_gate': 0.12,
        'mid_low': 85,
        'mid_high': 95,
        'sparse_low': 80,
        'sparse_high': 92,
    }

    _rx_cont, _rx_exec, _zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )

    assert np.count_nonzero(valid_mask) > 0
    ref_adapt = diagnostics.get('reference_window_adaptive') or {}
    assert ref_adapt.get('strategy') == expected_strategy


def test_empty_valid_mask_returns_reason_metadata():
    red, nir, rededge = _sample_bands()
    crop_mask = np.zeros_like(red, dtype=bool)

    rx_cont, rx_exec, zone_map, valid_mask, allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        crop_mask=crop_mask,
        has_true_red=True,
    )

    assert np.count_nonzero(valid_mask) == 0
    assert diagnostics.get('empty_reason') == 'no_valid_pixels_after_joint_constraints'
    assert (diagnostics.get('mask_constraints') or {}).get('crop_mask_used') is True
    assert float(diagnostics.get('valid_ratio') or 0.0) == 0.0
    assert rx_cont.shape == red.shape
    assert rx_exec.shape == red.shape
    assert zone_map.shape == red.shape
    assert isinstance(allow_quant, bool)


def test_joint_valid_mask_applies_ndre_threshold_even_with_true_red():
    red, nir, rededge = _sample_bands()
    rededge = rededge.copy()
    rededge[:, 0] = 0.59  # Makes NDRE very low while NDVI remains high.

    _rx_cont, _rx_exec, _zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        has_true_red=True,
    )

    assert np.count_nonzero(valid_mask[:, 0]) == 0
    assert np.count_nonzero(valid_mask[:, 1:]) > 0
    constraints = diagnostics.get('mask_constraints') or {}
    assert int(constraints.get('threshold_count') or 0) < red.size


def test_joint_valid_mask_reports_crop_quality_constraint_coverage():
    red, nir, rededge = _sample_bands()
    crop_mask = np.ones_like(red, dtype=bool)
    quality_mask = np.ones_like(red, dtype=bool)
    crop_mask[:, :2] = False
    quality_mask[:2, :] = False

    _rx_cont, _rx_exec, _zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        crop_mask=crop_mask,
        quality_mask=quality_mask,
        has_true_red=True,
    )

    constraints = diagnostics.get('mask_constraints') or {}
    assert constraints.get('crop_mask_used') is True
    assert constraints.get('quality_mask_used') is True
    assert int(constraints.get('joint_count') or -1) == int(np.count_nonzero(valid_mask))
    assert int(constraints.get('joint_count') or 0) < int(constraints.get('threshold_count') or 0)


def test_execution_rate_mode_fixed_template_uses_stage_template_values():
    red, nir, rededge = _sample_bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type='wheat')
    snapshot['thresholds']['execution_rate_mode'] = 'fixed_template'

    rx_cont, rx_exec, _zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )

    assert np.count_nonzero(valid_mask) > 0
    vals = np.unique(rx_exec[valid_mask])
    base_product = 120.0 / (15.0 * 0.46)
    stage = snapshot['stage_params']
    expected = np.array(
        [base_product * float(stage['L']), base_product, base_product * float(stage['U'])],
        dtype=np.float32,
    )
    assert float(np.min(vals)) >= float(np.min(expected)) - 1e-3
    assert float(np.max(vals)) <= float(np.max(expected)) + 1e-3
    mean_guard = ((diagnostics.get('execution_policy') or {}).get('mean_conservation') or {})
    assert mean_guard.get('enabled') is True
    assert mean_guard.get('applied') is True
    target_mean = float(mean_guard.get('target_mean') or 0.0)
    before_mean = float(mean_guard.get('before_mean') or 0.0)
    after_mean = float(mean_guard.get('after_mean') or 0.0)
    assert abs(target_mean - after_mean) <= abs(target_mean - before_mean) + 1e-6
    assert diagnostics.get('execution_rate_mode') == 'fixed_template'
    assert rx_cont.shape == red.shape


def test_sparse_scene_reference_estimator_switches_to_median():
    red, nir, rededge = _sample_bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type='wheat')
    snapshot['thresholds']['ndre_reference_percentiles']['adaptive'] = {
        'enabled': True,
        'min_samples': 500,
        'coverage_gate': 0.9,
        'mid_low': 85,
        'mid_high': 95,
        'sparse_low': 80,
        'sparse_high': 92,
    }
    snapshot['thresholds']['reference_estimator']['sparse_method'] = 'median'

    _rx_cont, _rx_exec, _zone_map, _valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )

    vi_ref_details = diagnostics.get('vi_ref_details') or {}
    ref_adapt = diagnostics.get('reference_window_adaptive') or {}
    assert vi_ref_details.get('method') == 'median'
    assert ref_adapt.get('strategy') in ('mid_widen', 'sparse_widen')


def test_monotonic_guard_can_skip_second_conservation_when_threshold_is_low():
    red, nir, rededge = _sample_bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type='wheat')
    snapshot['thresholds']['monotonic_guard'] = {
        'enabled': True,
        'min_negative_corr': -1.1,
    }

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

    guard = diagnostics.get('monotonic_guard') or {}
    assert guard.get('enabled') is True
    assert guard.get('skip_second_conservation') is True


def test_conservation_diagnostics_expose_continuous_and_execution_relative_error():
    red, nir, rededge = _sample_bands()

    _rx_cont, _rx_exec, _zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        crop_type='wheat',
        has_true_red=True,
    )

    assert np.count_nonzero(valid_mask) > 0
    cons = diagnostics.get('conservation') or {}
    assert cons.get('target_base_product') is not None
    assert cons.get('continuous_mean') is not None
    assert cons.get('execution_mean') is not None
    assert abs(float(cons.get('continuous_relative_error') or 0.0)) <= 0.01
    assert abs(float(cons.get('execution_relative_error') or 0.0)) <= 0.03


def test_rank_guard_can_revert_water_filling_when_rank_corr_is_below_threshold():
    red, nir, rededge = _sample_bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type='wheat')
    snapshot['thresholds']['monotonic_guard'] = {
        'enabled': True,
        'min_negative_corr': 1.0,
        'min_rank_corr_after_restore': 1.1,
    }

    _rx_cont, _rx_exec, _zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )

    assert np.count_nonzero(valid_mask) > 0
    guard = diagnostics.get('monotonic_guard') or {}
    cons = diagnostics.get('conservation') or {}
    restore = cons.get('post_clip_restore') or {}
    assert guard.get('skip_second_conservation') is False
    assert restore.get('reason') == 'rank_guard_revert'
    assert restore.get('rank_corr_after_restore') is not None


def test_stress_model_enabled_reports_si0_metadata():
    red, nir, rededge = _sample_bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type='wheat')
    snapshot['thresholds']['stress_model'] = {
        'enabled': True,
        'low_percentile': 5.0,
    }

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

    stress = diagnostics.get('stress_model') or {}
    assert stress.get('enabled') is True
    assert stress.get('si0') is not None


def test_spatial_adaptive_switches_sigma_by_gsd_profile():
    red, nir, rededge = _sample_bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type='wheat')
    snapshot['thresholds']['smoothing']['mask_aware'] = {
        'enabled': True,
        'sigma': 1.0,
        'kernel_min': 3,
    }

    *_sat_rest, sat_diag = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        smooth_size=5,
        gsd_m=10.0,
        has_true_red=True,
    )
    *_uav_rest, uav_diag = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        smooth_size=5,
        gsd_m=0.05,
        has_true_red=True,
    )

    sat_spatial = sat_diag.get('spatial_adaptive') or {}
    uav_spatial = uav_diag.get('spatial_adaptive') or {}
    assert sat_spatial.get('strategy') == 'satellite_profile'
    assert sat_spatial.get('apply_erosion') is False
    assert float(sat_spatial.get('gaussian_sigma') or 0.0) == 0.5
    assert uav_spatial.get('strategy') == 'uav_profile'
    assert uav_spatial.get('apply_erosion') is True
    assert float(uav_spatial.get('gaussian_sigma') or 0.0) == 1.5


def test_wheat_execution_policy_can_enable_five_zone_quantization():
    red, nir, rededge = _sample_bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type='wheat')
    snapshot['crop_algo']['execution_policy']['zone_count'] = 5

    _rx_cont, _rx_exec, zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )

    assert np.count_nonzero(valid_mask) > 0
    policy = diagnostics.get('execution_policy') or {}
    assert int(policy.get('zone_count') or 0) == 5
    assert len(policy.get('zone_ratio_thresholds') or []) >= 4
    assert int(np.max(zone_map[valid_mask])) <= 5


def test_valid_mask_component_filter_removes_tiny_islands_when_enabled():
    red, nir, rededge = _sample_bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type='rice')
    snapshot['crop_algo']['valid_pixel_policy']['connected_min_pixels'] = 4

    crop_mask = np.zeros_like(red, dtype=bool)
    crop_mask[2:5, 2:5] = True  # 9-pixel core block
    crop_mask[6, 6] = True      # isolated 1-pixel island

    _rx_cont, _rx_exec, _zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        crop_mask=crop_mask,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )

    assert int(np.count_nonzero(valid_mask)) == 9
    comp = (((diagnostics.get('mask_constraints') or {}).get('policy_refine') or {}).get('component_filter') or {})
    assert comp.get('enabled') is True
    assert int(comp.get('removed_by_size_pixels') or 0) >= 1


def test_wheat_valid_threshold_uses_stage_segment_relaxation():
    red, nir, rededge = _sample_bands()

    _rx_cont, _rx_exec, _zone_map, _valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=20,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        crop_type='wheat',
        has_true_red=True,
    )

    threshold_policy = diagnostics.get('threshold_policy') or {}
    assert threshold_policy.get('source') == 'segment'
    assert float(diagnostics.get('ndvi_min_used') or 1.0) < 0.25


def test_wheat_jointing_segment_drives_reference_and_execution_policies():
    red, nir, rededge = _sample_bands()

    _rx_cont, _rx_exec, zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=50,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        crop_type='wheat',
        has_true_red=True,
    )

    ref_policy = diagnostics.get('reference_policy') or {}
    exec_policy = diagnostics.get('execution_policy') or {}
    assert ref_policy.get('source') == 'segment'
    assert exec_policy.get('source') == 'segment'
    assert int(exec_policy.get('zone_count') or 0) == 5
    assert int(np.max(zone_map[valid_mask])) <= 5


def test_rice_reference_mask_diagnostics_follow_snapshot_reference_policy():
    red, nir, rededge = _sample_bands()
    snapshot = get_agronomy_config_snapshot(30, crop_type='rice')
    snapshot['crop_algo']['reference_policy']['edge_buffer_pixels'] = 1
    snapshot['crop_algo']['reference_policy']['bright_cap_percentile'] = 95.0
    snapshot['crop_algo']['reference_policy']['min_ref_pixels'] = 10

    _rx_cont, _rx_exec, _zone_map, _valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        agronomy_snapshot=snapshot,
        has_true_red=True,
    )

    ref_mask_policy = diagnostics.get('reference_mask_policy') or {}
    assert int(ref_mask_policy.get('edge_buffer_pixels') or 0) == 1
    assert abs(float(ref_mask_policy.get('bright_cap_percentile') or 0.0) - 95.0) < 1e-6
    assert int(ref_mask_policy.get('min_ref_pixels') or 0) == 10


def test_debug_env_probe_runs_once_without_recursive_reentry(monkeypatch):
    red, nir, rededge = _sample_bands()

    call_count = {'n': 0}
    original_debug_probe = generate_nfoa_prescription.__globals__['debug_nfoa_prescription']

    def _spy_debug_probe(*args, **kwargs):
        call_count['n'] += 1
        return original_debug_probe(*args, **kwargs)

    monkeypatch.setenv('DEBUG_NDRE_PRESCRIPTION', '1')
    monkeypatch.setitem(generate_nfoa_prescription.__globals__, 'debug_nfoa_prescription', _spy_debug_probe)

    generate_nfoa_prescription(
        red=red,
        nir=nir,
        rededge=rededge,
        dat=30,
        n_target_kg_ha=120.0,
        n_content_ratio=0.46,
        has_true_red=True,
    )

    assert call_count['n'] == 1


