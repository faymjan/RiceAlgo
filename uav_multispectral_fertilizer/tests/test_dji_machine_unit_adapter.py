import numpy as np
import pytest

from execution_policy import (
    convert_dji_machine_values_to_kg_mu,
    kg_ha_to_jin_mu,
    kg_ha_to_kg_mu,
)


NODATA = -9999.0


def test_dji_machine_adapter_converts_verified_execution_rates_to_kg_mu():
    internal_kg_ha = np.array(
        [124.773209, 131.780197, 141.671616],
        dtype=np.float64,
    )

    machine_kg_mu = convert_dji_machine_values_to_kg_mu(internal_kg_ha)

    np.testing.assert_allclose(
        machine_kg_mu,
        [8.318213933333333, 8.785346466666666, 9.4447744],
        rtol=0.0,
        atol=2e-6,
    )
    assert machine_kg_mu.dtype == np.float32
    assert kg_ha_to_kg_mu(124.773209) == pytest.approx(8.318213933333333)
    # UI and USER_RANGE continue to use jin/mu; this helper is intentionally unchanged.
    assert kg_ha_to_jin_mu(124.773209) == pytest.approx(16.636427866666667)


def test_dji_machine_adapter_preserves_nodata_instead_of_converting_it():
    internal_kg_ha = np.array(
        [124.773209, NODATA, 141.671616],
        dtype=np.float32,
    )

    machine_kg_mu = convert_dji_machine_values_to_kg_mu(
        internal_kg_ha,
        nodata=NODATA,
    )

    assert machine_kg_mu[0] == pytest.approx(8.318213933333333, abs=2e-6)
    assert machine_kg_mu[1] == NODATA
    assert machine_kg_mu[1] != pytest.approx(NODATA / 15.0)
    assert machine_kg_mu[2] == pytest.approx(9.4447744, abs=2e-6)


def test_dji_machine_adapter_preserves_valid_mask_and_maps_nonfinite_to_nodata():
    internal_kg_ha = np.array(
        [
            [121.5, NODATA, np.nan],
            [146.25, np.inf, -np.inf],
        ],
        dtype=np.float64,
    )
    source_valid = np.isfinite(internal_kg_ha) & (internal_kg_ha != NODATA)

    machine_kg_mu = convert_dji_machine_values_to_kg_mu(
        internal_kg_ha,
        nodata=NODATA,
    )
    machine_valid = np.isfinite(machine_kg_mu) & (machine_kg_mu != NODATA)

    np.testing.assert_array_equal(machine_valid, source_valid)
    np.testing.assert_array_equal(machine_kg_mu[~machine_valid], NODATA)
    assert machine_kg_mu.shape == internal_kg_ha.shape


def test_dji_machine_adapter_has_pixelwise_divide_by_15_contract():
    internal_kg_ha = np.array(
        [
            [124.773209, 131.780197, NODATA],
            [141.671616, 121.5, 146.25],
        ],
        dtype=np.float32,
    )
    source_valid = internal_kg_ha != NODATA

    machine_kg_mu = convert_dji_machine_values_to_kg_mu(
        internal_kg_ha,
        nodata=NODATA,
    )

    np.testing.assert_allclose(
        machine_kg_mu[source_valid],
        internal_kg_ha[source_valid].astype(np.float64) / 15.0,
        rtol=1e-7,
        atol=1e-6,
    )
    assert np.all(machine_kg_mu[source_valid] >= 8.1)
    assert np.all(machine_kg_mu[source_valid] <= 9.75)
