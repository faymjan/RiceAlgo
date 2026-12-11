import pytest
from fastapi.testclient import TestClient

import main as api_main


client = TestClient(api_main.app)


def test_strict_weather_requires_lat_lon_returns_400_when_missing(monkeypatch):
    monkeypatch.setenv("WEATHER_PROVIDER", "visualcrossing")
    monkeypatch.setenv("VISUAL_CROSSING_API_KEY", "dummy")

    payload = {
        "location": "上海",
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
        "options": {"strict_weather": True, "allow_non_weather_defaults": True},
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 400
    body = resp.json()
    assert "detail" in body
    assert "latitude/longitude" in body["detail"]


@pytest.mark.parametrize(
    "lat,lon",
    [
        ("bad", 121.47),
        (31.23, "bad"),
    ],
)
def test_strict_weather_requires_lat_lon_numeric_returns_400(monkeypatch, lat, lon):
    # ensure provider is enabled for this request path
    monkeypatch.setenv("WEATHER_PROVIDER", "visualcrossing")
    monkeypatch.setenv("VISUAL_CROSSING_API_KEY", "dummy")

    payload = {
        "location": "上海",
        "latitude": lat,
        "longitude": lon,
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
        "options": {"strict_weather": True, "allow_non_weather_defaults": True},
    }

    resp = client.post("/full-plan", json=payload)
    assert resp.status_code == 400
    body = resp.json()
    assert "detail" in body
    assert "latitude/longitude" in body["detail"]
