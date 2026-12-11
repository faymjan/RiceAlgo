import numpy as np
import pytest

from execution_policy import (
    DOSE_CONTROL_AUTO_STAGE,
    DOSE_CONTROL_USER_RANGE,
    DoseControlValidationError,
    apply_dose_control,
    derive_zone_mean_rates,
    jin_mu_to_kg_ha,
    jin_mu_to_kg_mu,
    kg_ha_to_jin_mu,
    kg_mu_to_jin_mu,
    normalize_dose_control_mode,
    resolve_dose_control_request,
)


def test_user_range_unit_helpers_and_normalized_request():
    request = resolve_dose_control_request(
        'user_range',
        dose_min_kg_per_mu='8.1',
        dose_max_kg_per_mu=9.75,
    )

    assert request['mode'] == DOSE_CONTROL_USER_RANGE
    requested = request['requested']
    assert requested['min_kg_mu'] == pytest.approx(8.1)
    assert requested['max_kg_mu'] == pytest.approx(9.75)
    assert requested['min_kg_ha'] == pytest.approx(121.5)
    assert requested['max_kg_ha'] == pytest.approx(146.25)
    assert requested['min_jin_mu'] == pytest.approx(16.2)
    assert requested['max_jin_mu'] == pytest.approx(19.5)
    assert requested['legacy_jin_per_mu_input_used'] is False
    assert jin_mu_to_kg_mu(16.2) == pytest.approx(8.1)
    assert kg_mu_to_jin_mu(8.1) == pytest.approx(16.2)
    assert jin_mu_to_kg_ha(16.2) == pytest.approx(121.5)
    assert kg_ha_to_jin_mu(121.5) == pytest.approx(16.2)


def test_deprecated_jin_input_converts_once_and_conflicts_fail_closed():
    request = resolve_dose_control_request(
        'USER_RANGE',
        dose_min_jin_mu=16.2,
        dose_max_jin_mu=19.5,
    )
    assert request['requested']['min_kg_mu'] == pytest.approx(8.1)
    assert request['requested']['max_kg_mu'] == pytest.approx(9.75)
    assert request['requested']['legacy_jin_per_mu_input_used'] is True

    with pytest.raises(DoseControlValidationError, match='输入冲突'):
        resolve_dose_control_request(
            'USER_RANGE',
            dose_min_kg_per_mu=8.1,
            dose_max_kg_per_mu=9.75,
            dose_min_jin_mu=20.0,
            dose_max_jin_mu=24.0,
        )


def test_auto_stage_is_default_and_ignores_stale_range_values():
    assert normalize_dose_control_mode(None) == DOSE_CONTROL_AUTO_STAGE
    assert normalize_dose_control_mode('') == DOSE_CONTROL_AUTO_STAGE
    request = resolve_dose_control_request(
        'AUTO_STAGE',
        dose_min_jin_mu=float('nan'),
        dose_max_jin_mu=-100,
    )
    assert request == {
        'mode': DOSE_CONTROL_AUTO_STAGE,
        'requested': None,
        'unit': 'kg/mu',
        'rate_semantics': 'fertilizer_product',
    }

    auto = np.array([[130.0, np.nan, 170.0]], dtype=np.float32)
    valid = np.array([[True, False, True]])
    controlled, trace = apply_dose_control(
        auto,
        valid,
        dose_min_jin_mu='not parsed in AUTO',
        dose_max_jin_mu=float('inf'),
    )
    np.testing.assert_array_equal(controlled, auto)
    assert trace['mode'] == DOSE_CONTROL_AUTO_STAGE
    assert trace['requested'] is None
    assert trace['mapping']['method'] == 'AUTO_STAGE_IDENTITY'


@pytest.mark.parametrize(
    ('minimum', 'maximum'),
    [
        (None, 19.5),
        (16.2, None),
        (float('nan'), 19.5),
        (16.2, float('nan')),
        (float('inf'), 19.5),
        (16.2, float('-inf')),
        (-1, 19.5),
        (16.2, -1),
        (20, 18),
        (True, 19.5),
    ],
)
def test_user_range_rejects_invalid_bounds(minimum, maximum):
    with pytest.raises(DoseControlValidationError) as caught:
        resolve_dose_control_request(
            DOSE_CONTROL_USER_RANGE,
            dose_min_jin_mu=minimum,
            dose_max_jin_mu=maximum,
        )
    assert caught.value.code == 'PARAM_INVALID'


def test_unknown_dose_control_mode_is_param_invalid():
    with pytest.raises(DoseControlValidationError) as caught:
        normalize_dose_control_mode('FIXED_TEMPLATE')
    assert caught.value.code == 'PARAM_INVALID'


def test_zero_and_equal_bounds_are_allowed_by_execution_contract():
    zero_to_positive = resolve_dose_control_request(
        DOSE_CONTROL_USER_RANGE,
        min_rate_kg_per_mu=0,
        max_rate_kg_per_mu=2,
    )
    assert zero_to_positive['requested']['min_rate_kg_per_mu'] == 0
    fixed = resolve_dose_control_request(
        DOSE_CONTROL_USER_RANGE,
        min_rate_kg_per_mu=9,
        max_rate_kg_per_mu=9,
    )
    assert fixed['requested']['min_rate_kg_per_mu'] == 9
    assert fixed['requested']['max_rate_kg_per_mu'] == 9


def test_user_range_maps_actual_auto_min_max_monotonically_and_keeps_mask():
    auto = np.array(
        [[999.0, 138.0, 150.0, 175.0, -9999.0]],
        dtype=np.float32,
    )
    valid = np.array([[False, True, True, True, False]])

    controlled, trace = apply_dose_control(
        auto,
        valid,
        mode=DOSE_CONTROL_USER_RANGE,
        dose_min_jin_mu=16.2,
        dose_max_jin_mu=19.5,
    )
    values = controlled[valid]

    assert values[0] < values[1] < values[2]
    assert float(np.min(values)) >= 121.5
    assert float(np.max(values)) <= 146.25
    assert np.isnan(controlled[0, 0])
    assert np.isnan(controlled[0, 4])
    assert trace['mapping']['method'] == 'MONOTONIC_AUTO_RANGE_TO_USER_RANGE'
    assert trace['mapping']['source_min_kg_ha'] == pytest.approx(138.0)
    assert trace['mapping']['source_max_kg_ha'] == pytest.approx(175.0)
    assert trace['mapping']['fallback'] is None
    assert trace['guard_applied'] is False
    assert trace['actual_execution']['min_jin_mu'] >= 16.2
    assert trace['actual_execution']['max_jin_mu'] <= 19.5


def test_constant_auto_prescription_maps_to_user_midpoint_without_gradient():
    auto = np.full((2, 3), 152.0, dtype=np.float32)
    valid = np.ones_like(auto, dtype=bool)

    controlled, trace = apply_dose_control(
        auto,
        valid,
        mode=DOSE_CONTROL_USER_RANGE,
        dose_min_jin_mu=16.2,
        dose_max_jin_mu=19.5,
    )

    assert controlled[valid] == pytest.approx(np.full(6, 133.875))
    assert trace['mapping']['fallback'] == 'CONSTANT_AUTO_PRESCRIPTION'
    assert trace['actual_execution']['mean_jin_mu'] == pytest.approx(17.85)


def test_user_range_preserves_zone_map_and_zone_mean_quantization_mean():
    auto = np.array(
        [[138.0, 142.0, 150.0, 154.0, 168.0, 175.0]],
        dtype=np.float32,
    )
    zone_map = np.array([[0, 0, 1, 1, 2, 2]], dtype=np.int16)
    original_zone_map = zone_map.copy()
    valid = np.ones_like(zone_map, dtype=bool)

    controlled, _ = apply_dose_control(
        auto,
        valid,
        mode=DOSE_CONTROL_USER_RANGE,
        dose_min_jin_mu=16.2,
        dose_max_jin_mu=19.5,
    )
    rates, quantized = derive_zone_mean_rates(
        controlled,
        zone_map,
        valid,
        levels=3,
    )

    np.testing.assert_array_equal(zone_map, original_zone_map)
    assert rates[0] < rates[1] < rates[2]
    assert min(rates) >= 121.5
    assert max(rates) <= 146.25
    assert float(np.mean(quantized[valid], dtype=np.float64)) == pytest.approx(
        float(np.mean(controlled[valid], dtype=np.float64)),
        abs=1e-5,
    )
    # USER_RANGE is conserved to its mapped mean, not the 152.17 kg/ha AUTO baseline.
    assert float(np.mean(quantized[valid])) < 146.25


def test_float32_mapping_endpoints_do_not_round_outside_arbitrary_user_range():
    auto = np.array([[1.0, 2.0, 3.0]], dtype=np.float32)
    valid = np.ones_like(auto, dtype=bool)
    minimum_jin_mu = 16.23
    maximum_jin_mu = 19.57

    controlled, _ = apply_dose_control(
        auto,
        valid,
        mode=DOSE_CONTROL_USER_RANGE,
        dose_min_jin_mu=minimum_jin_mu,
        dose_max_jin_mu=maximum_jin_mu,
    )

    assert float(np.min(controlled[valid])) >= jin_mu_to_kg_ha(minimum_jin_mu)
    assert float(np.max(controlled[valid])) <= jin_mu_to_kg_ha(maximum_jin_mu)
