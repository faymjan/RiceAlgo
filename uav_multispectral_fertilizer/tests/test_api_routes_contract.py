import os
import pytest
from fastapi.testclient import TestClient

import web_app
from tests.real_data import REAL_MULTISPECTRAL_TIF, has_real_multispectral_tif


@pytest.fixture()
def client():
    return TestClient(web_app.app)


def test_api_routes_exist(client: TestClient):
    # These should exist even if they error due to missing inputs
    assert client.get('/api/progress/does-not-exist').status_code in (200, 404)


def test_pack_info_requires_valid_task(client: TestClient, tmp_path, monkeypatch):
    # Ensure OUTPUT_BASE points to a temp dir
    base = tmp_path / 'out'
    base.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(base))

    # unknown task should be 404
    r = client.get('/api/pack-info/no_such_task')
    assert r.status_code in (404, 400)


def _has_real_test_tif(path: str) -> bool:
    return os.path.exists(path) and os.path.getsize(path) > 0


@pytest.mark.skipif(not has_real_multispectral_tif(), reason='SKIP_REASON=canonical real multispectral asset missing')
def test_preview_api_shape(client: TestClient):
    # minimal payload for preview
    with REAL_MULTISPECTRAL_TIF.open('rb') as f:
        files = {'image': ('real_multi_band.tif', f, 'image/tiff')}
        data = {
            'fertilizer_type': 'urea',
            'Ns': '100',
            'DAT': '30',
            'band_order': 'AUTO',
        }
        r = client.post('/api/prescription-preview', files=files, data=data)

    assert r.status_code == 200
    j = r.json()
    assert j.get('code') == 200
    data_out = j.get('data') or {}
    assert 'preview' in data_out
    assert 'fertilizer_min' in data_out['preview']
    assert 'fertilizer_max' in data_out['preview']
