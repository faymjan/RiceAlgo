from fastapi.testclient import TestClient

import web_app


def test_pack_info_returns_on_demand_zip_url_even_when_zip_missing(tmp_path, monkeypatch):
    # Arrange: point OUTPUT_BASE_STR to a temp directory with a fake task folder
    task = '20260102_075743_c7d38471'
    out_dir = tmp_path / task
    out_dir.mkdir(parents=True)
    # put a dummy file to ensure non-empty output dir
    (out_dir / 'metadata.json').write_text('{"ok":true}', encoding='utf-8')
    # A pre-existing package may have been generated before the kg/mu export
    # contract; pack-info must never publish it as a static download.
    (out_dir / 'prescription_machine.zip').write_bytes(b'legacy jin/mu zip')

    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(tmp_path))

    c = TestClient(web_app.app)

    # Act
    r = c.get(f'/api/pack-info/{task}')

    # Assert
    assert r.status_code == 200
    payload = r.json()
    assert payload.get('code') == 200
    data = payload.get('data') or {}
    bundles = data.get('bundles') or {}
    assert bundles.get('project_all', {}).get('zip_url') == f'/api/download-zip/{task}'
    assert bundles.get('rasters_all', {}).get('zip_url') == f'/api/download-hd-zip/{task}'
    assert bundles.get('prescription_machine', {}).get('zip_url') == f'/api/download-pack/prescription_machine/{task}'
