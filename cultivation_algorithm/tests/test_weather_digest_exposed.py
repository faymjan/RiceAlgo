from fastapi.testclient import TestClient

import main as api_main


client = TestClient(api_main.app)


def test_weather_digest_exposed_in_response_and_strict_flag_reflected():
    payload = {
        "location": "上海",
        "targetYield": 900,
        "seedPurity": 98.0,
        "germinationRate": 90.0,
        "emergenceRate": 85.0,
        "cultivar": {"gw": 24.0},
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
        "options": {"strict_weather": False},
        "externalWeather": {
            "avg_temp_C": 24.0,
            "avg_rh_percent": 78.0,
            "solar_MJ_m2": 18.0,
            "daily": [
                # need to cover sowing -> maturity (growthDays) + buffer(12) => 10 + 12 + 1 end day = 23 days
                {"doy": i + 1, "temp_C": 24.0, "rh_percent": 78.0, "solar_MJ_m2": 18.0}
                for i in range(23)
            ],
        },
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 200, resp.text
    data = resp.json()

    digest = (
        data.get("recommendations", {})
        .get("external", {})
        .get("weather_digest")
    )
    # For backward compatibility if nested differently, allow summary as well.
    if digest is None:
        digest = data.get("summary", {}).get("weather_digest")

    assert isinstance(digest, dict)
    assert digest.get("require_daily") is True
    assert digest.get("strict_weather") is False
    assert digest.get("requested_range", {}).get("start") == "2025-05-15"
