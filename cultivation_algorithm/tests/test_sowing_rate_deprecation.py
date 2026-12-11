import warnings

from calculations import calculate_sowing_rate, compute_SR_from_formula


def test_calculate_sowing_rate_emits_deprecation_warning_and_matches_formula_div_15():
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always", DeprecationWarning)
        sr_mu = calculate_sowing_rate(SP=98, GR=90, ER=85, GW=25.0, OPD=83.3333)

    assert any(isinstance(item.message, DeprecationWarning) for item in captured)

    sr_ha = compute_SR_from_formula(SP=98, GR=90, ER=85, GW=25.0, OPD_value=83.3333)
    assert abs(float(sr_mu) - float(sr_ha) / 15.0) < 1e-9

