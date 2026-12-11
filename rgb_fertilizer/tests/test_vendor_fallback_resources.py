from fastapi.testclient import TestClient

import web_app


def test_packaged_vendor_asset_is_served_from_resources_route():
    client = TestClient(web_app.app)
    resp = client.get('/resources/vendor/leaflet/leaflet.css')
    assert resp.status_code == 200
    assert '.leaflet-' in resp.text.lower()


def test_root_contains_vendor_fallback_paths():
    client = TestClient(web_app.app)
    resp = client.get('/')
    assert resp.status_code == 200
    assert '/resources/vendor/leaflet/leaflet.js' in resp.text
    assert '/resources/vendor/georaster/georaster.browser.bundle.min.js' in resp.text
