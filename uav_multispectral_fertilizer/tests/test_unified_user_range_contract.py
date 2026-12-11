import numpy as np
import pytest

from execution_policy import (
    DOSE_CONTROL_AUTO,
    DoseControlValidationError,
    apply_dose_control,
    resolve_dose_control_request,
)


def test_canonical_auto_and_user_range_fields():
    assert resolve_dose_control_request('AUTO')['mode'] == DOSE_CONTROL_AUTO
    assert resolve_dose_control_request('AUTO_STAGE')['mode'] == DOSE_CONTROL_AUTO
    request = resolve_dose_control_request(
        'USER_RANGE', min_rate_kg_per_mu=8, max_rate_kg_per_mu=12
    )
    assert request['requested']['min_rate_kg_per_mu'] == pytest.approx(8)
    assert request['requested']['max_rate_kg_per_mu'] == pytest.approx(12)


def test_min_equals_max_constant_execution_and_order_contract():
    source = np.array([[120.0, 150.0, 180.0]], dtype=np.float32)
    valid = np.ones_like(source, dtype=bool)
    actual, trace = apply_dose_control(
        source,
        valid,
        mode='USER_RANGE',
        min_rate_kg_per_mu=9,
        max_rate_kg_per_mu=9,
    )
    assert actual[valid] == pytest.approx([135, 135, 135])
    assert trace['actual_execution']['min_kg_per_mu'] == pytest.approx(9)
    assert trace['actual_execution']['max_kg_per_mu'] == pytest.approx(9)


def test_canonical_and_legacy_conflict_fails_closed():
    with pytest.raises(DoseControlValidationError, match='输入冲突'):
        resolve_dose_control_request(
            'USER_RANGE',
            min_rate_kg_per_mu=8,
            max_rate_kg_per_mu=12,
            dose_min_jin_mu=18,
            dose_max_jin_mu=24,
        )
