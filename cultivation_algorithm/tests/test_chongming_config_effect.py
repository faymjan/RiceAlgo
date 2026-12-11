from models import InputModel
import calculations


def _build_min_payload():
    return {
        "cultivar": {
            "gw": 25.0,
            "panicle_grain_number": 120,
        },
        "targetYield": 600,  # kg/亩 -> 9 t/ha
        "seed_purity": 0.95,
        "germination_rate": 0.9,
        "emergence_rate": 0.85,
        "plantingMethod": "机插",  # force transplant branch
    }


def test_config_tillering_factor_affects_density_design(monkeypatch):
    # baseline
    payload = InputModel.model_validate(_build_min_payload())
    d0 = calculations.design_density_and_sowing_rate(payload)

    # change config and ensure it changes result
    old = calculations.CHONGMING_CONFIG["TILLERING_FACTOR"]
    try:
        calculations.CHONGMING_CONFIG["TILLERING_FACTOR"] = 3.5
        d1 = calculations.design_density_and_sowing_rate(payload)
        assert d1["basic_seedlings_per_m2"] < d0["basic_seedlings_per_m2"]
    finally:
        calculations.CHONGMING_CONFIG["TILLERING_FACTOR"] = old


def test_config_n_req_per_ton_affects_n_demand(monkeypatch):
    # Use calculate_all and check nitrogen_usage_detail demand field
    payload = InputModel.model_validate(_build_min_payload())

    old = calculations.CHONGMING_CONFIG["N_REQ_PER_TON"]
    try:
        calculations.CHONGMING_CONFIG["N_REQ_PER_TON"] = 10.0
        out_low = calculations.calculate_all(payload)
        d_low = (out_low.other or {}).get("nitrogen_usage_detail", {})
        demand_low = d_low.get("n_requirement_total_kg_ha")

        calculations.CHONGMING_CONFIG["N_REQ_PER_TON"] = 30.0
        out_high = calculations.calculate_all(payload)
        d_high = (out_high.other or {}).get("nitrogen_usage_detail", {})
        demand_high = d_high.get("n_requirement_total_kg_ha")

        assert demand_low is not None and demand_high is not None
        assert demand_high > demand_low
    finally:
        calculations.CHONGMING_CONFIG["N_REQ_PER_TON"] = old
