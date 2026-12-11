from __future__ import annotations

import math

import pytest

from algorithm_runtime.fertilizer_control import (
    ABSOLUTE_RANGE,
    KG_PER_HA,
    KG_PER_MU,
    RELATIVE_PERCENT,
    FertilizerControlValidationError,
    normalize_fertilizer_control,
)


def test_absolute_kg_mu_and_kg_ha_inputs_normalize_identically():
    per_mu = normalize_fertilizer_control(
        display_unit=KG_PER_MU,
        base_rate=12,
        input_mode=ABSOLUTE_RANGE,
        min_rate=9,
        max_rate=15,
    )
    per_ha = normalize_fertilizer_control(
        display_unit=KG_PER_HA,
        base_rate=180,
        input_mode=ABSOLUTE_RANGE,
        min_rate=135,
        max_rate=225,
    )
    assert per_mu.base_rate_kg_per_mu == pytest.approx(12)
    assert per_mu.min_rate_kg_per_mu == pytest.approx(9)
    assert per_mu.max_rate_kg_per_mu == pytest.approx(15)
    assert per_ha.base_rate_kg_per_mu == pytest.approx(per_mu.base_rate_kg_per_mu)
    assert per_ha.min_rate_kg_per_mu == pytest.approx(per_mu.min_rate_kg_per_mu)
    assert per_ha.max_rate_kg_per_mu == pytest.approx(per_mu.max_rate_kg_per_mu)


@pytest.mark.parametrize(
    ("unit", "base"),
    [(KG_PER_MU, 12), (KG_PER_HA, 180)],
)
def test_relative_percentage_normalizes_to_existing_user_range(unit, base):
    normalized = normalize_fertilizer_control(
        display_unit=unit,
        base_rate=base,
        input_mode=RELATIVE_PERCENT,
        lower_adjustment_percent=20,
        upper_adjustment_percent=25,
    )
    assert normalized.min_rate_kg_per_mu == pytest.approx(9.6)
    assert normalized.max_rate_kg_per_mu == pytest.approx(15.0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"display_unit": KG_PER_MU, "base_rate": 0, "input_mode": ABSOLUTE_RANGE, "min_rate": 1, "max_rate": 2},
        {"display_unit": KG_PER_MU, "base_rate": 12, "input_mode": ABSOLUTE_RANGE, "min_rate": 15, "max_rate": 9},
        {"display_unit": KG_PER_MU, "base_rate": 12, "input_mode": RELATIVE_PERCENT, "lower_adjustment_percent": 100, "upper_adjustment_percent": 1},
        {"display_unit": KG_PER_HA, "base_rate": math.nan, "input_mode": ABSOLUTE_RANGE, "min_rate": 1, "max_rate": 2},
        {"display_unit": KG_PER_HA, "base_rate": math.inf, "input_mode": ABSOLUTE_RANGE, "min_rate": 1, "max_rate": 2},
        {"display_unit": KG_PER_MU, "base_rate": "", "input_mode": ABSOLUTE_RANGE, "min_rate": 1, "max_rate": 2},
        {"display_unit": KG_PER_MU, "base_rate": 12, "input_mode": ABSOLUTE_RANGE, "min_rate": -1, "max_rate": 2},
        {"display_unit": KG_PER_MU, "base_rate": 12, "input_mode": RELATIVE_PERCENT, "lower_adjustment_percent": 20, "upper_adjustment_percent": -1},
        {"display_unit": "", "base_rate": 12, "input_mode": ABSOLUTE_RANGE, "min_rate": 1, "max_rate": 2},
    ],
)
def test_invalid_values_fail_closed(kwargs):
    with pytest.raises(FertilizerControlValidationError):
        normalize_fertilizer_control(**kwargs)


def test_absolute_range_preserves_existing_baseline_outside_range_compatibility():
    normalized = normalize_fertilizer_control(
        display_unit=KG_PER_MU,
        base_rate=20,
        input_mode=ABSOLUTE_RANGE,
        min_rate=9,
        max_rate=15,
    )
    assert normalized.min_rate_kg_per_mu == 9
    assert normalized.max_rate_kg_per_mu == 15
