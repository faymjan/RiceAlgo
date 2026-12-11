from __future__ import annotations

from fastapi.testclient import TestClient

from algorithm_hub.main import app


client = TestClient(app)


def test_v1_registry_lists_exactly_five_tools(monkeypatch):
    monkeypatch.delenv("RICE_EXTERNAL_API_KEY", raising=False)
    response = client.get("/api/tool-contract/v1/tools")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["tool_contract_version"] == "1"
    assert data["total"] == 5
    assert {item["tool_id"] for item in data["tools"]} == {
        "cultivation",
        "phenology",
        "rgb_fertilization",
        "multispectral_fertilization",
        "satellite_fertilization",
    }


def test_v1_manifest_accepts_legacy_alias(monkeypatch):
    monkeypatch.delenv("RICE_EXTERNAL_API_KEY", raising=False)
    response = client.get("/api/tool-contract/v1/tools/uav/manifest")
    assert response.status_code == 200
    assert response.json()["data"]["tool_id"] == "multispectral_fertilization"


def test_v1_normalize_request_is_validation_only(monkeypatch):
    monkeypatch.delenv("RICE_EXTERNAL_API_KEY", raising=False)
    response = client.post(
        "/api/tool-contract/v1/tools/rgb/normalize-request",
        json={"parameters": {"Ns": 100}, "execution": {"mode": "ASYNC"}},
    )
    assert response.status_code == 200
    assert response.json()["data"]["tool_id"] == "rgb_fertilization"
    assert response.json()["msg"] == "validated; task not submitted"


def test_v1_normalize_batch_is_validation_only_and_fail_closed(monkeypatch):
    monkeypatch.delenv("RICE_EXTERNAL_API_KEY", raising=False)
    response = client.post(
        "/api/tool-contract/v1/tools/cultivation/normalize-batch",
        json={"tool_id": "cultivation", "items": []},
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "BATCH_EMPTY"


def test_v1_unknown_tool_fails_closed(monkeypatch):
    monkeypatch.delenv("RICE_EXTERNAL_API_KEY", raising=False)
    response = client.get("/api/tool-contract/v1/tools/not-a-tool/manifest")
    assert response.status_code == 404
    assert response.json()["detail"]["category"] == "UNSUPPORTED_INPUT"


def test_external_manifest_keeps_legacy_and_adds_canonical_tools(monkeypatch):
    monkeypatch.delenv("RICE_EXTERNAL_API_KEY", raising=False)
    response = client.get("/api/external/manifest")
    assert response.status_code == 200
    data = response.json()["data"]
    assert len(data["capabilities"]) == 5
    assert len(data["tools"]) == 5
    assert data["capabilities"][0]["canonical_tool_id"] == "cultivation"


def test_legacy_routes_fail_closed_in_production_and_accept_consumer_key(monkeypatch):
    monkeypatch.setenv("SMART_ENV", "production")
    for name in ("RICE_EXTERNAL_API_KEY", "SMART_RICE_PLATFORM_API_KEY", "RICE_AGENT_PLATFORM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert client.get("/api/tool-contract/v1/tools").status_code == 503
    assert client.get("/api/services").status_code == 503

    monkeypatch.setenv("SMART_RICE_PLATFORM_API_KEY", "smart-production-key")
    accepted = client.get(
        "/api/tool-contract/v1/tools",
        headers={"X-API-Key": "smart-production-key"},
    )
    assert accepted.status_code == 200
    assert client.get("/api/external/docs", headers={"X-API-Key": "smart-production-key"}).status_code == 200
