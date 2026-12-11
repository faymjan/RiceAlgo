import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    from web_app import app

    return TestClient(app)


def test_chrome_devtools_well_known_returns_200(client: TestClient):
    resp = client.get('/.well-known/appspecific/com.chrome.devtools.json')
    assert resp.status_code == 200
    assert resp.headers.get('content-type', '').startswith('application/json')
    assert resp.json() == {}

