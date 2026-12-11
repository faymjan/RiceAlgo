import numpy as np
import pytest

from execution_policy import (
    apply_stage_execution_policy,
    derive_zone_mean_rates,
    get_rice_agronomy_snapshot,
    product_baseline,
)


def test_urea_baseline_and_unit_chain_for_ns_70():
    baseline = product_baseline(70.0, 0.46)

    assert baseline['n_target_kg_ha'] == 70.0
    assert baseline['nitrogen_fraction'] == 0.46
    assert baseline['baseline_product_kg_ha'] == pytest.approx(152.17391304347825)
    assert baseline['baseline_product_kg_mu'] == pytest.approx(10.144927536231883)
    assert baseline['baseline_product_jin_mu'] == pytest.approx(20.289855072463766)


def test_dat_55_resolves_stem_elongation_stage_bounds():
    snapshot = get_rice_agronomy_snapshot(55)
    stage = snapshot['stage_params']

    assert snapshot['stage_name'] == 'stem_elongation'
    assert stage['L'] == pytest.approx(0.85)
    assert stage['U'] == pytest.approx(1.15)


def test_legacy_extreme_adjustments_are_stage_bounded_ordered_and_conserved():
    # Legacy raw product multipliers are 0.60 / 1.00 / 1.40.  The first value
    # represents a strong zone (low dose), and the last a weak zone (high dose).
    adjustment = np.array([[-0.4, 0.0, 0.4]], dtype=np.float32)
    valid = np.ones_like(adjustment, dtype=bool)

    final, trace = apply_stage_execution_policy(
        adjustment,
        valid,
        ns_kg_ha=70.0,
        nitrogen_fraction=0.46,
        dat=55,
    )

    base = trace['baseline_product_kg_ha']
    ratios = final[valid] / base
    assert np.all(ratios >= 0.85 - 1e-6)
    assert np.all(ratios <= 1.15 + 1e-6)
    assert ratios[0] < ratios[1] < ratios[2]
    assert float(np.mean(final[valid])) / base == pytest.approx(1.0, abs=1e-6)
    assert trace['raw_product_summary_kg_ha']['min'] / base == pytest.approx(0.6)
    assert trace['raw_product_summary_kg_ha']['max'] / base == pytest.approx(1.4)


def test_stage_policy_conserves_skewed_field_mean_within_one_percent():
    adjustment = np.array(
        [[-0.4, -0.4, -0.4, -0.2, 0.0, 0.1, 0.4]],
        dtype=np.float32,
    )
    valid = np.ones_like(adjustment, dtype=bool)

    final, trace = apply_stage_execution_policy(
        adjustment,
        valid,
        ns_kg_ha=83.0,
        nitrogen_fraction=0.37,
        dat=55,
    )

    base = trace['baseline_product_kg_ha']
    assert float(np.min(final[valid])) >= base * 0.85 - 1e-5
    assert float(np.max(final[valid])) <= base * 1.15 + 1e-5
    assert abs(float(np.mean(final[valid])) / base - 1.0) <= 0.01


def test_zone_mean_quantization_stays_inside_continuous_range_and_conserves_mean():
    continuous = np.array(
        [[130.0, 132.0, 149.0, 153.0, 170.0, 174.0]],
        dtype=np.float32,
    )
    zones = np.array([[0, 0, 1, 1, 2, 2]], dtype=np.int16)
    valid = np.ones_like(zones, dtype=bool)

    rates, quantized = derive_zone_mean_rates(continuous, zones, valid, levels=3)

    assert rates == pytest.approx([131.0, 151.0, 172.0])
    assert min(rates) >= float(np.min(continuous[valid]))
    assert max(rates) <= float(np.max(continuous[valid]))
    assert float(np.mean(quantized[valid])) == pytest.approx(float(np.mean(continuous[valid])))
    assert rates[0] < rates[1] < rates[2]
