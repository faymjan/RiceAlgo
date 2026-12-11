import zipfile

from fastapi.testclient import TestClient

import web_app


client = TestClient(web_app.app)


def test_generate_qr_base64_returns_png_payload_fragment():
    payload = web_app.generate_qr_base64('https://example.com/download_task/task_123')
    assert isinstance(payload, str)
    assert len(payload) > 100


def test_download_task_rejects_invalid_task_id():
    resp = client.get('/download_task/bad:1')
    assert resp.status_code == 400
    body = resp.json()
    assert body.get('code') == 'PARAM_INVALID'


def test_download_task_serves_registered_zip(tmp_path):
    zip_path = tmp_path / 'demo.zip'
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('demo.txt', 'ok')

    task_id = web_app._register_task_download(str(zip_path))
    resp = client.get(f'/download_task/{task_id}')
    assert resp.status_code == 200
    assert resp.headers.get('content-type', '').startswith('application/zip')

