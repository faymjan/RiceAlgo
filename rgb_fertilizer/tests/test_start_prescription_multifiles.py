import io
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine
from fastapi.testclient import TestClient

import web_app


def _make_single_band_tif_bytes(value: float, *, width: int = 4, height: int = 3) -> bytes:
    buf = io.BytesIO()
    profile = {
        'driver': 'GTiff',
        'height': height,
        'width': width,
        'count': 1,
        'dtype': 'float32',
        'crs': 'EPSG:4326',
        'transform': Affine(1, 0, 100, 0, -1, 30),
    }
    with rasterio.open(buf, 'w', **profile) as dst:
        dst.write(np.full((height, width), value, dtype=np.float32), 1)
    return buf.getvalue()


def test_start_prescription_multifiles_route_registered_once():
    router = getattr(web_app.app, 'router')
    paths = [getattr(r, 'path', None) for r in router.routes]
    assert paths.count('/api/start-prescription-multifiles') == 1


def test_start_prescription_multifiles_rejects_missing_rgb_band():
    client = TestClient(web_app.app)
    resp = client.post(
        '/api/start-prescription-multifiles',
        files=[
            ('files', ('plot_Red.tif', _make_single_band_tif_bytes(11), 'image/tiff')),
            ('files', ('plot_Green.tif', _make_single_band_tif_bytes(22), 'image/tiff')),
            ('files', ('plot_NIR.tif', _make_single_band_tif_bytes(44), 'image/tiff')),
        ],
    )

    assert resp.status_code == 200 or resp.status_code == 400
    payload = resp.json()
    assert '缺失必要的波段文件' in (payload.get('msg') or payload.get('message') or '')


def test_start_prescription_multifiles_stores_inputs_and_merged_file(tmp_path, monkeypatch):
    tmp_root = tmp_path / 'tmp'
    tmp_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, 'TMP_ROOT', str(tmp_root))

    captured = {}

    class DummyProgress:
        def create_task(self):
            return 'task-123'

        def fail(self, task_id, message):
            captured['fail'] = (task_id, message)

    monkeypatch.setattr(web_app, 'progress_manager', DummyProgress())
    monkeypatch.setattr(web_app, '_submit_background_task', lambda target, **kwargs: captured.setdefault('thread_kwargs', kwargs))

    client = TestClient(web_app.app)
    resp = client.post(
        '/api/start-prescription-multifiles',
        data={'Ns': '110', 'DAT': '35', 'fertilizer_type': 'compound'},
        files=[
            ('files', ('m3m_Red.tif', _make_single_band_tif_bytes(11), 'image/tiff')),
            ('files', ('m3m_Green.tif', _make_single_band_tif_bytes(22), 'image/tiff')),
            ('files', ('m3m_Blue.tif', _make_single_band_tif_bytes(33), 'image/tiff')),
            ('files', ('m3m_NIR.tif', _make_single_band_tif_bytes(44), 'image/tiff')),
            ('files', ('m3m_RedEdge.tif', _make_single_band_tif_bytes(55), 'image/tiff')),
        ],
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload['task_id'] == 'task-123'

    task_tmp_dir = Path(captured['thread_kwargs']['tmp_dir'])
    assert task_tmp_dir.parent == tmp_root

    stored_names = sorted(p.name for p in task_tmp_dir.iterdir())
    assert 'm3m_Red.tif' in stored_names
    assert 'm3m_Green.tif' in stored_names
    assert 'm3m_Blue.tif' in stored_names
    assert 'm3m_NIR.tif' in stored_names
    assert 'm3m_RedEdge.tif' in stored_names
    merged = [name for name in stored_names if name.startswith('merged_rgb_') and name.endswith('.tif')]
    assert merged
    assert captured['thread_kwargs']['task_id'] == 'task-123'
    assert captured['thread_kwargs']['params']['fertilizer_type'] == 'compound'
    assert captured['thread_kwargs']['params']['Ns'] == 110.0
    assert captured['thread_kwargs']['params']['DAT'] == 35
    assert Path(captured['thread_kwargs']['tif_path']).name in merged

