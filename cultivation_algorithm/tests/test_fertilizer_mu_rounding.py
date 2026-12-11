from generate_full_plan import kg_ha_to_kg_mu


def test_kg_ha_to_kg_mu_rounding_is_consistent():
    assert kg_ha_to_kg_mu(78.225) == 5.215
    assert kg_ha_to_kg_mu(55.875) == 3.725

