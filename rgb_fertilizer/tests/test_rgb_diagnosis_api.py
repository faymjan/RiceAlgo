from fastapi.testclient import TestClient

import web_app


def test_rgb_diagnosis_api_returns_standard_payload(monkeypatch):
    expected = {
        "code": 200,
        "message": "RGB 诊断计算完成",
        "data": {
            "health_status": "轻度缺氮",
            "recommended_amount": 25.5,
            "confidence_score": 0.85,
            "raw_features": {"g_mean": 120.5, "r_mean": 105.2},
        },
    }

    monkeypatch.setattr(web_app, "_assert_safe_tif", lambda p: p)
    monkeypatch.setattr(web_app, "_is_path_allowed", lambda p: True)
    monkeypatch.setattr(web_app, "generate_prescription_diagnosis", lambda **_: expected)

    client = TestClient(web_app.app)
    resp = client.post("/api/rgb-diagnosis", json={"path": "resources/input/dummy.tif"})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload == expected
    assert "health_status" in payload["data"]
    assert "recommended_amount" in payload["data"]
    assert "confidence_score" in payload["data"]
    assert "raw_features" in payload["data"]
