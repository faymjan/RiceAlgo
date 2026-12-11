from fastapi.testclient import TestClient

import main as api_main


client = TestClient(api_main.app)


def test_health_endpoint():
    r = client.get("/v1/health")
    assert r.status_code == 200
    assert r.json().get("status") == "ok"


def test_metrics_endpoint_tracks_requests():
    # generate some traffic
    payload = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "seedPurity": 98.0,
        "germinationRate": 90.0,
        "emergenceRate": 85.0,
        "cultivar": {"gw": 24.0},
    }
    r1 = client.post("/v1/full-plan", json=payload)
    assert r1.status_code == 200

    r2 = client.get("/v1/metrics")
    assert r2.status_code == 200
    data = r2.json()
    assert "uptime_s" in data
    assert "paths" in data
    assert "/v1/full-plan" in data["paths"]
    assert data["paths"]["/v1/full-plan"]["count"] >= 1


