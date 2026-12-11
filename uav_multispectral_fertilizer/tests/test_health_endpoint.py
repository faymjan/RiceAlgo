import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    # Import here so tests run with repo local module resolution
    from web_app import app

    return TestClient(app)


def test_health_endpoint(client: TestClient):
    resp = client.get('/health')
    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get('code') == 200
    data = payload.get('data') or {}
    assert data.get('ok') is True
