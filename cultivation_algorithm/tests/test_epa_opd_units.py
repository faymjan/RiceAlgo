import pytest

from calculations import (
    compute_EPA_from_OPD,
    compute_EPA_spikes_per_ha_from_OPD_plants_per_m2,
)


def test_compute_EPA_from_OPD_is_deprecated_wrapper_and_units_are_spikes_per_ha():
    opd_plants_per_m2 = 25.0
    pr = 0.95

    want = opd_plants_per_m2 * 10000.0 * pr  # spikes/ha

    got_new = compute_EPA_spikes_per_ha_from_OPD_plants_per_m2(opd_plants_per_m2, pr)
    got_old = compute_EPA_from_OPD(opd_plants_per_m2, pr)

    assert got_new == pytest.approx(want)
    assert got_old == pytest.approx(want)

