from fastapi.testclient import TestClient
import json

import web_app


def test_download_pack_pres_alias_returns_prescription_zip(tmp_path, monkeypatch):
    out_base = tmp_path / 'outputs'
    task_dir = out_base / 'task_pack_1'
    (task_dir / 'prescription_tif').mkdir(parents=True, exist_ok=True)
    (task_dir / 'prescription_tif' / 'crop_prescription_ms.tif').write_bytes(b'FAKE')

    monkeypatch.setenv('OUTPUT_BASE', str(out_base))
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(out_base))
    client = TestClient(web_app.app)
    resp = client.get('/api/download-pack/pres/task_pack_1')

    assert resp.status_code == 200
    cd = resp.headers.get('content-disposition', '').lower()
    assert 'prescription.zip' in cd


def test_download_pack_unknown_group_returns_400(tmp_path, monkeypatch):
    out_base = tmp_path / 'outputs'
    task_dir = out_base / 'task_pack_2'
    task_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv('OUTPUT_BASE', str(out_base))
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(out_base))
    client = TestClient(web_app.app)
    resp = client.get('/api/download-pack/unknown/task_pack_2')

    assert resp.status_code == 400


def test_download_pack_prescription_with_overlay_uses_metadata_overlay(tmp_path, monkeypatch):
    out_base = tmp_path / 'outputs'
    task_dir = out_base / 'task_pack_3'
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / 'prescription_tif').mkdir(parents=True, exist_ok=True)
    (task_dir / 'prescription_tif' / 'crop_prescription_ms.tif').write_bytes(b'FAKE')
    (task_dir / 'custom_overlay.png').write_bytes(b'PNG')
    meta = {
        'outputs': {
            'fertilizer_overlay_png': {
                'path': str(task_dir / 'custom_overlay.png')
            }
        }
    }
    (task_dir / 'metadata.json').write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')

    monkeypatch.setenv('OUTPUT_BASE', str(out_base))
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(out_base))
    client = TestClient(web_app.app)
    resp = client.get('/api/download-pack/prescription_with_overlay/task_pack_3')

    assert resp.status_code == 200
    cd = resp.headers.get('content-disposition', '').lower()
    assert 'prescription_with_overlay.zip' in cd


