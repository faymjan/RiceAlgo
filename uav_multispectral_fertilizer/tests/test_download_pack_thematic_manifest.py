from fastapi.testclient import TestClient

import web_app


def test_download_pack_rejects_legacy_thematic_all_group(tmp_path, monkeypatch):
    task = '20260306_manifest_pack'
    out_dir = tmp_path / task
    out_dir.mkdir(parents=True)
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(tmp_path))

    client = TestClient(web_app.app)
    resp = client.get(f'/api/download-pack/thematic_all/{task}')

    assert resp.status_code == 400
    assert resp.json()['code'] == 'PARAM_INVALID'


def test_download_pack_rejects_legacy_single_theme_group(tmp_path, monkeypatch):
    task = '20260306_single_agb'
    out_dir = tmp_path / task
    out_dir.mkdir(parents=True)
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(tmp_path))

    client = TestClient(web_app.app)
    resp = client.get(f'/api/download-pack/AGB/{task}')

    assert resp.status_code == 400
    assert resp.json()['code'] == 'PARAM_INVALID'
