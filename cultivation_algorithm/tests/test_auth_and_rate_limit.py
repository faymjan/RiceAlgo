import pytest
from fastapi.testclient import TestClient

import main as api_main


@pytest.fixture(autouse=True)
def _reset_env(monkeypatch):
    # Ensure defaults for each test
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("API_KEYS", raising=False)
    monkeypatch.delenv("AUTH_EXEMPT_PATHS", raising=False)
    monkeypatch.delenv("RATE_LIMIT_IP_PER_MIN", raising=False)
    monkeypatch.delenv("RATE_LIMIT_GLOBAL_PER_MIN", raising=False)
    monkeypatch.delenv("RATE_LIMIT_HEAVY_IP_PER_MIN", raising=False)
    monkeypatch.delenv("RATE_LIMIT_EXEMPT_PATHS", raising=False)


def test_auth_disabled_by_default_allows_requests():
    client = TestClient(api_main.app)
    r = client.post(
        "/v1/full-plan",
        json={
            "targetYield": 900,
            "plantingVariety": "南粳46",
            "cultivar": {"gw": 24.0},
            "options": {"allow_non_weather_defaults": True},
        },
    )
    assert r.status_code == 200


def test_auth_enabled_requires_api_key(monkeypatch):
    monkeypatch.setenv("ENABLE_AUTH", "1")
    monkeypatch.setenv("API_KEY", "secret")
    client = TestClient(api_main.app)

    r1 = client.post(
        "/v1/full-plan",
        json={
            "targetYield": 900,
            "plantingVariety": "南粳46",
            "cultivar": {"gw": 24.0},
            "options": {"allow_non_weather_defaults": True},
        },
    )
    assert r1.status_code == 401

    r2 = client.post(
        "/v1/full-plan",
        json={
            "targetYield": 900,
            "plantingVariety": "南粳46",
            "cultivar": {"gw": 24.0},
            "options": {"allow_non_weather_defaults": True},
        },
        headers={"X-API-Key": "wrong"},
    )
    assert r2.status_code == 403

    r3 = client.post(
        "/v1/full-plan",
        json={
            "targetYield": 900,
            "plantingVariety": "南粳46",
            "cultivar": {"gw": 24.0},
            "options": {"allow_non_weather_defaults": True},
        },
        headers={"X-API-Key": "secret"},
    )
    assert r3.status_code == 200


def test_health_exempt_from_auth_by_default(monkeypatch):
    monkeypatch.setenv("ENABLE_AUTH", "1")
    monkeypatch.setenv("API_KEY", "secret")
    client = TestClient(api_main.app)

    r = client.get("/v1/health")
    assert r.status_code == 200


def test_rate_limit_blocks_when_over_limit(monkeypatch):
    # Disable auth to focus on rate limiting behavior
    monkeypatch.delenv("API_KEY", raising=False)

    monkeypatch.setenv("ENABLE_RATE_LIMIT", "1")

    # Set a very small global limit so we can trip it
    monkeypatch.setenv("RATE_LIMIT_GLOBAL_PER_MIN", "2")
    monkeypatch.setenv("RATE_LIMIT_IP_PER_MIN", "100")

    client = TestClient(api_main.app)

    assert client.get("/v1/metrics").status_code == 200  # exempt by default

    payload = {"targetYield": 900, "plantingVariety": "南粳46", "cultivar": {"gw": 24.0}, "options": {"allow_non_weather_defaults": True}}
    r1 = client.post("/v1/full-plan", json=payload)
    r2 = client.post("/v1/full-plan", json=payload)
    r3 = client.post("/v1/full-plan", json=payload)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 429


def test_openapi_marks_legacy_routes_deprecated():
    client = TestClient(api_main.app)
    spec = client.get("/openapi.json").json()

    # legacy paths are present and deprecated
    assert spec["paths"]["/full-plan"]["post"].get("deprecated") is True
    assert spec["paths"]["/calculate"]["post"].get("deprecated") is True

    # v1 paths are present and not deprecated
    assert spec["paths"]["/v1/full-plan"]["post"].get("deprecated") in (None, False)
    assert spec["paths"]["/v1/calculate"]["post"].get("deprecated") in (None, False)
