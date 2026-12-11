import numpy as np
import pytest

from dose_control import (
    DOSE_CONTROL_AUTO,
    DOSE_CONTROL_USER_RANGE,
    DoseControlValidationError,
    apply_final_rate_mapping,
    resolve_dose_control_request,
)


def test_auto_is_identity_and_canonical_contract():
    source = np.array([[8.0, 10.0, 12.0, np.nan]], dtype=np.float32)
    valid = np.isfinite(source)
    request = resolve_dose_control_request('AUTO')
    actual, trace = apply_final_rate_mapping(source, valid, request)
    np.testing.assert_array_equal(actual, source)
    assert trace['mode'] == DOSE_CONTROL_AUTO
    assert trace['unit'] == 'kg/mu'
    assert trace['rate_semantics'] == 'fertilizer_product'


def test_user_range_preserves_order_mask_and_maps_endpoints():
    source = np.array([[7.0, 9.0, 11.0, np.nan]], dtype=np.float32)
    valid = np.isfinite(source)
    request = resolve_dose_control_request(
        'USER_RANGE', min_rate_kg_per_mu=8, max_rate_kg_per_mu=12
    )
    actual, trace = apply_final_rate_mapping(source, valid, request)
    assert actual[0, :3].tolist() == pytest.approx([8.0, 10.0, 12.0])
    assert np.isnan(actual[0, 3])
    assert trace['zone_map_preserved'] is True
    assert trace['spatial_order_preserved'] is True


def test_degenerate_and_constant_requested_ranges():
    valid = np.ones((1, 3), dtype=bool)
    constant_source = np.full((1, 3), 10.0, dtype=np.float32)
    ranged = resolve_dose_control_request(
        'USER_RANGE', min_rate_kg_per_mu=8, max_rate_kg_per_mu=12
    )
    actual, trace = apply_final_rate_mapping(constant_source, valid, ranged)
    assert actual[valid] == pytest.approx([10.0, 10.0, 10.0])
    assert trace['mapping']['mapping_degenerate'] is True

    source = np.array([[8.0, 10.0, 12.0]], dtype=np.float32)
    fixed = resolve_dose_control_request(
        DOSE_CONTROL_USER_RANGE, min_rate_kg_per_mu=9, max_rate_kg_per_mu=9
    )
    actual, trace = apply_final_rate_mapping(source, valid, fixed)
    assert actual[valid] == pytest.approx([9.0, 9.0, 9.0])
    assert trace['mapping']['requested_constant'] is True


def test_legacy_jin_converts_once_and_conflict_fails_closed():
    request = resolve_dose_control_request(
        'USER_RANGE', min_rate_jin_per_mu=16, max_rate_jin_per_mu=24
    )
    assert request['requested']['min_rate_kg_per_mu'] == pytest.approx(8)
    assert request['requested']['max_rate_kg_per_mu'] == pytest.approx(12)
    with pytest.raises(DoseControlValidationError, match='输入冲突'):
        resolve_dose_control_request(
            'USER_RANGE',
            min_rate_kg_per_mu=8,
            max_rate_kg_per_mu=12,
            min_rate_jin_per_mu=18,
            max_rate_jin_per_mu=24,
        )


@pytest.mark.parametrize('minimum,maximum', [(None, 12), (8, None), (-1, 2), (3, 2), (np.nan, 2), (1, np.inf), ('x', 2)])
def test_invalid_user_range_fails_closed(minimum, maximum):
    with pytest.raises(DoseControlValidationError):
        resolve_dose_control_request(
            'USER_RANGE', min_rate_kg_per_mu=minimum, max_rate_kg_per_mu=maximum
        )
