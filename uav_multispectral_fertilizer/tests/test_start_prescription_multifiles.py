import io

import numpy as np
import rasterio
from fastapi.testclient import TestClient
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

import web_app


def _single_band_tiff_bytes(value: int) -> bytes:
    profile = {
        'driver': 'GTiff',
        'height': 8,
        'width': 8,
        'count': 1,
        'dtype': 'uint16',
        'crs': 'EPSG:32651',
        'transform': from_origin(363000, 3504000, 0.1, 0.1),
    }
    with MemoryFile() as memfile:
        with memfile.open(**profile) as dataset:
            dataset.write(np.full((8, 8), value, dtype=np.uint16), 1)
        return memfile.read()


def _required_band_files(include_blue: bool = True, include_re: bool = True, include_nir: bool = True):
    files = [
        ('files', ('plot_Red.tif', io.BytesIO(b'R'), 'image/tiff')),
        ('files', ('plot_Green.tif', io.BytesIO(b'G'), 'image/tiff')),
    ]
    if include_re:
        files.append(('files', ('plot_RedEdge.tif', io.BytesIO(b'RE'), 'image/tiff')))
    if include_nir:
        files.append(('files', ('plot_NIR.tif', io.BytesIO(b'NIR'), 'image/tiff')))
    if include_blue:
        files.append(('files', ('plot_Blue.tif', io.BytesIO(b'B'), 'image/tiff')))
    return files


def test_start_prescription_multifiles_returns_task_id(client: TestClient, monkeypatch):
    merged_call = {}

    def fake_merge(band_paths_dict, output_path):
        merged_call['bands'] = set(band_paths_dict)
        merged_call['all_saved'] = all(web_app.os.path.isfile(path) for path in band_paths_dict.values())
        with open(output_path, 'wb') as f:
            f.write(b'MERGED')
        return output_path, ['R', 'G', 'B', 'RE', 'NIR']

    started = {}

    def fake_run_task(task_id, params, image_path, **kwargs):
        started['task_id'] = task_id
        started['params'] = params
        started['image_path'] = image_path
        started['kwargs'] = kwargs

    monkeypatch.setattr('file_utils.merge_single_bands_to_multiband', fake_merge)
    monkeypatch.setattr(web_app, '_run_task_generate_prescription', fake_run_task)

    resp = client.post(
        '/api/start-prescription-multifiles',
        files=_required_band_files(),
        data={'fertilizer_type': 'urea', 'levels': '3', 'Ns': '100', 'DAT': '30'},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get('code') == 200
    assert payload.get('msg')
    data = payload.get('data') or {}
    assert data.get('task_id')
    assert started.get('task_id') == data.get('task_id')
    assert started.get('params', {}).get('fertilizer_type') == 'urea'
    assert merged_call.get('bands') == {'R', 'G', 'B', 'RE', 'NIR'}
    assert merged_call.get('all_saved') is True
    assert web_app.os.path.isfile(started.get('image_path', ''))


def test_start_prescription_multifiles_uses_real_merge_then_enqueues(client: TestClient, monkeypatch, tmp_path):
    input_root = tmp_path / 'input'
    output_root = tmp_path / 'outputs'
    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(input_root))
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_root))

    enqueued = {}

    def fake_enqueue_generate_prescription(**kwargs):
        enqueued.update(kwargs)

    monkeypatch.setattr(web_app, 'enqueue_generate_prescription', fake_enqueue_generate_prescription)

    files = [
        ('files', ('result_Red.tif', io.BytesIO(_single_band_tiff_bytes(100)), 'image/tiff')),
        ('files', ('result_Green.tif', io.BytesIO(_single_band_tiff_bytes(200)), 'image/tiff')),
        ('files', ('result_RedEdge.tif', io.BytesIO(_single_band_tiff_bytes(300)), 'image/tiff')),
        ('files', ('result_NIR.tif', io.BytesIO(_single_band_tiff_bytes(400)), 'image/tiff')),
    ]
    response = client.post(
        '/api/start-prescription-multifiles',
        files=files,
        data={'fertilizer_type': 'urea', 'levels': '3', 'Ns': '100', 'DAT': '30'},
    )

    assert response.status_code == 200
    assert response.json().get('data', {}).get('task_id') == enqueued.get('task_id')
    merged_path = enqueued.get('img_path')
    assert merged_path and web_app.os.path.isfile(merged_path)
    with rasterio.open(merged_path) as merged:
        assert merged.count == 4
        assert list(merged.descriptions) == ['R', 'G', 'RE', 'NIR']
        assert merged.dtypes == ('uint16', 'uint16', 'uint16', 'uint16')
    assert enqueued.get('params', {}).get('band_order') == 'R,G,RE,NIR'


def test_start_prescription_multifiles_requires_rgb_files(client: TestClient):
    resp = client.post(
        '/api/start-prescription-multifiles',
        files=_required_band_files(include_nir=False),
        data={'levels': '3'},
    )
    assert resp.status_code == 400
    payload = resp.json()
    assert payload.get('code') == 'PARAM_INVALID'
    assert '缺失必要的波段文件' in payload.get('message', '')


def test_start_prescription_multifiles_merge_failure_returns_500(client: TestClient, monkeypatch):
    def fake_merge(*args, **kwargs):
        raise RuntimeError('boom')

    monkeypatch.setattr('file_utils.merge_single_bands_to_multiband', fake_merge)

    resp = client.post(
        '/api/start-prescription-multifiles',
        files=_required_band_files(),
        data={'levels': '3'},
    )
    assert resp.status_code == 500
    payload = resp.json()
    assert payload.get('code') == 'INTERNAL_ERROR'
    assert '波段合并失败' in payload.get('message', '')
