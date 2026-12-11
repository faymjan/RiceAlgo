import copy

from external_data import integrate_external_payload, _build_dev_daily_series


def test_external_fertilizer_units_default_is_kg_ha_no_scaling():
    daily = _build_dev_daily_series(
        startdate=__import__("datetime").date(2025, 5, 15),
        enddate=__import__("datetime").date(2025, 6, 6),
    )
    payload = {
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
        "location": "31.2,121.4",
        "latitude": 31.2,
        "longitude": 121.4,
        "externalWeather": {"daily": daily},
        "externalFertilizer": {
            "N_kg_ha": 150,
            "P2O5_kg_ha": 67.5,
            "K2O_kg_ha": 120,
            # no fertilizer_units provided => treated as kg/ha true
        },
    }

    out = integrate_external_payload(copy.deepcopy(payload))
    fert = out["fertilizer"]
    assert abs(fert["N_kg_ha"] - 150.0) < 1e-6
    assert fert.get("fertilizer_units") == "kg_ha"


def test_external_fertilizer_units_legacy_x15_is_scaled_down():
    daily = _build_dev_daily_series(
        startdate=__import__("datetime").date(2025, 5, 15),
        enddate=__import__("datetime").date(2025, 6, 6),
    )
    payload = {
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
        "location": "31.2,121.4",
        "latitude": 31.2,
        "longitude": 121.4,
        "externalWeather": {"daily": daily},
        "externalFertilizer": {
            "fertilizer_units": "legacy_x15",
            "N_kg_ha": 1500,  # stored ×15
            "P2O5_kg_ha": 675,
            "K2O_kg_ha": 1200,
        },
    }

    out = integrate_external_payload(copy.deepcopy(payload))
    fert = out["fertilizer"]
    assert abs(fert["N_kg_ha"] - 100.0) < 1e-6
    assert fert.get("fertilizer_units") == "kg_ha"
