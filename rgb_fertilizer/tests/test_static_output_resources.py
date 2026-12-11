from pathlib import Path

from fastapi.testclient import TestClient

import web_app


def test_existing_output_overlay_png_is_served_from_resources_route(tmp_path, monkeypatch):
    resources = tmp_path / 'resources'
    overlay = resources / 'output' / 'golden-task' / 'fertilizer_overlay.png'
    overlay.parent.mkdir(parents=True)
    overlay.write_bytes(b'\x89PNG\r\n\x1a\n')
    monkeypatch.setattr(web_app, 'RESOURCES_DIR', str(resources))
    client = TestClient(web_app.app)
    resp = client.get('/resources/output/golden-task/fertilizer_overlay.png')
    assert resp.status_code == 200
    ctype = (resp.headers.get('content-type') or '').lower()
    assert 'image/png' in ctype or 'application/octet-stream' in ctype


def test_missing_output_resource_returns_404(tmp_path, monkeypatch):
    resources = tmp_path / 'resources'
    resources.mkdir()
    monkeypatch.setattr(web_app, 'RESOURCES_DIR', str(resources))
    client = TestClient(web_app.app, raise_server_exceptions=False)
    resp = client.get('/resources/output/golden-task/not_exists.tif')
    assert resp.status_code == 404
