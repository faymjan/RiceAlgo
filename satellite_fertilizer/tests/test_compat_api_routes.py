
from fastapi.testclient import TestClient
from fastapi import FastAPI
import numpy as np
import rasterio
from rasterio.transform import from_origin

from compat_api import register_compat_routes
import web_app


def test_health_compat_route_ok():
    client = TestClient(web_app.app)
    resp = client.get('/health')
    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get('code') == 200
    assert (payload.get('data') or {}).get('ok') is True


def test_style_css_compat_prefers_static(tmp_path, monkeypatch):
    base_dir = tmp_path / 'compat_base'
    (base_dir / 'static').mkdir(parents=True, exist_ok=True)
    (base_dir / 'web_static').mkdir(parents=True, exist_ok=True)
    (base_dir / 'static' / 'style.css').write_text('body{color:#111;}', encoding='utf-8')
    (base_dir / 'web_static' / 'style.css').write_text('body{color:#999;}', encoding='utf-8')

    monkeypatch.setattr(web_app, 'BASE_DIR', str(base_dir))
    client = TestClient(web_app.app)
    resp = client.get('/style.css')

    assert resp.status_code == 200
    assert 'color:#111' in resp.text


def test_icon_compat_uses_legacy_resource_fallback(tmp_path, monkeypatch):
    base_dir = tmp_path / 'compat_icon_base'
    (base_dir / 'resources' / 'icon').mkdir(parents=True, exist_ok=True)
    icon_path = base_dir / 'resources' / 'icon' / 'rice.png'
    icon_path.write_bytes(b'PNG')

    monkeypatch.setattr(web_app, 'BASE_DIR', str(base_dir))
    client = TestClient(web_app.app)
    resp = client.get('/resources/icon/rice.png')

    assert resp.status_code == 200


def test_delegated_compat_post_routes_present_in_openapi():
    schema = web_app.app.openapi()
    paths = schema.get('paths') or {}
    expected = (
        '/api/generate-prescription-local',
        '/api/generate-prescription-auto',
        '/api/start-prescription',
        '/api/start-prescription-multifiles',
        '/api/start-prescription-path-compat',
        '/api/start-prescription-compat',
    )
    for path in expected:
        assert path in paths
        post_meta = (paths.get(path) or {}).get('post') or {}
        assert post_meta.get('deprecated') is True


def test_start_prescription_compat_still_enqueues_task(tmp_path, monkeypatch):
    input_base = tmp_path / 'inputs'
    output_base = tmp_path / 'outputs'
    input_base.mkdir(parents=True, exist_ok=True)
    output_base.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(input_base))
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_base))

    called = {'task_id': ''}

    def _fake_enqueue_generate_prescription(**kwargs):
        called['task_id'] = str(kwargs.get('task_id') or '')

    monkeypatch.setattr(web_app, 'enqueue_generate_prescription', _fake_enqueue_generate_prescription)

    client = TestClient(web_app.app)
    resp = client.post(
        '/api/start-prescription-compat',
        files={'image': ('demo.tif', b'II*\x00FAKE', 'image/tiff')},
        data={
            'fertilizer_type': 'urea',
            'Ns': '100',
            'DAT': '30',
            'crop_type': 'rice',
        },
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get('code') == 200
    assert called['task_id']


def test_start_prescription_path_rejects_relative_input_path():
    client = TestClient(web_app.app)
    resp = client.post(
        '/api/start-prescription-path',
        json={
            'input_file_path': 'relative/demo.tif',
            'output_folder': '',
            'crop_type': 'rice',
        },
    )
    assert resp.status_code == 400
    payload = resp.json()
    assert payload.get('code') == 'PARAM_INVALID'


def test_start_prescription_path_success_still_enqueues_task(tmp_path, monkeypatch):
    output_base = tmp_path / 'outputs'
    output_base.mkdir(parents=True, exist_ok=True)
    input_tif = tmp_path / 'input_ok.tif'
    input_tif.write_bytes(b'II*\x00FAKE')

    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_base))
    monkeypatch.setattr(web_app, '_is_path_allowed', lambda _p: True)
    monkeypatch.setattr(web_app, '_is_output_root_allowed', lambda _p: True)

    called = {'task_id': '', 'keep_input_file': False}

    def _fake_enqueue_generate_prescription(**kwargs):
        called['task_id'] = str(kwargs.get('task_id') or '')
        called['keep_input_file'] = bool(kwargs.get('keep_input_file'))

    monkeypatch.setattr(web_app, 'enqueue_generate_prescription', _fake_enqueue_generate_prescription)

    client = TestClient(web_app.app)
    resp = client.post(
        '/api/start-prescription-path',
        json={
            'input_file_path': str(input_tif),
            'output_folder': str(output_base),
            'crop_type': 'rice',
        },
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get('code') == 200
    assert called['task_id']
    assert called['keep_input_file'] is True


def test_generate_prescription_local_delegated_success(tmp_path, monkeypatch):
    output_base = tmp_path / 'outputs'
    tmp_root = tmp_path / 'tmp'
    output_base.mkdir(parents=True, exist_ok=True)
    tmp_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_base))
    monkeypatch.setattr(web_app, 'TMP_ROOT_STR', str(tmp_root))

    async def _fake_save_upload_file_async(upload, target_path: str, chunk_size: int = 1024 * 1024):
        _ = (upload, chunk_size)
        import os

        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        with open(target_path, 'wb') as f:
            f.write(b'II*\x00FAKE')

    async def _fake_run_in_threadpool(fn, *args, **kwargs):
        _ = (fn, args, kwargs)
        return {
            'output_file': str(output_base / 'local_rx' / 'RX_demo.tif'),
            'preview_file': str(output_base / 'local_rx' / 'RX_demo_preview.tif'),
            'statistics': {},
            'nitrogen_statistics': {},
            'recommendation_summary': {},
            'recommendation_units': {},
            'mode': 'quantitative',
            'crop_type': 'rice',
            'diagnosis_layer': {},
            'execution_layer': {},
            'mode_decision': {'requested_mode': 'quantitative', 'final_mode': 'quantitative', 'mode': 'quantitative'},
        }

    monkeypatch.setattr(web_app, '_save_upload_file_async', _fake_save_upload_file_async)
    monkeypatch.setattr(web_app, 'run_in_threadpool', _fake_run_in_threadpool)

    client = TestClient(web_app.app)
    resp = client.post(
        '/api/generate-prescription-local',
        files={'file': ('demo.tif', b'II*\x00FAKE', 'image/tiff')},
        data={
            'fertilizer_type': 'urea',
            'DAT': '30',
            'crop_type': 'rice',
            'Ns': '100',
        },
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get('code') == 200
    assert str((payload.get('data') or {}).get('prescription_url') or '').strip()


def test_generate_prescription_auto_dji_cloud_requires_drone_sn(monkeypatch):
    calls = {'n': 0}

    async def _fake_run_in_threadpool(fn, *args, **kwargs):
        _ = (fn, kwargs)
        calls['n'] += 1
        if calls['n'] == 1:
            return {
                'scene_info': {'shoot_date': '2026-03-20', 'cloud_cover': 8.0},
                'candidate_scenes': [],
                'local_tif_path': 'dummy_local.tif',
            }
        return {
            'output_file': 'dummy_rx.tif',
            'prescription_zip_path': '',
            'crop_type': 'rice',
            'mode': 'quantitative',
            'allow_quant': True,
            'statistics': {},
            'nitrogen_statistics': {},
            'recommendation_summary': {},
            'recommendation_units': {},
            'diagnosis_layer': {},
            'execution_layer': {},
            'mode_decision': {'requested_mode': 'quantitative', 'final_mode': 'quantitative', 'mode': 'quantitative'},
            'index_type': 'NDRE',
        }

    monkeypatch.setattr(web_app, 'run_in_threadpool', _fake_run_in_threadpool)

    client = TestClient(web_app.app)
    resp = client.post(
        '/api/generate-prescription-auto',
        json={
            'aoi_geojson': {
                'type': 'Polygon',
                'coordinates': [[[120.0, 31.0], [120.01, 31.0], [120.01, 31.01], [120.0, 31.01], [120.0, 31.0]]],
            },
            'date_start': '2026-03-01',
            'date_end': '2026-03-31',
            'push_mode': 'dji_cloud',
            'drone_sn': '',
        },
    )

    assert resp.status_code == 400
    payload = resp.json()
    assert payload.get('code') == 'PARAM_INVALID'


def test_rx_render_tiles_meta_and_etag_cache(tmp_path, monkeypatch):
    output_base = tmp_path / 'outputs'
    case_dir = output_base / 'rx_case'
    case_dir.mkdir(parents=True, exist_ok=True)
    rx_tif = case_dir / 'rx_demo.tif'

    profile = {
        'driver': 'GTiff',
        'height': 64,
        'width': 64,
        'count': 1,
        'dtype': 'float32',
        'crs': 'EPSG:4326',
        'transform': from_origin(120.0, 31.0, 0.0002, 0.0002),
    }
    arr = np.linspace(0.1, 1.2, num=64 * 64, dtype=np.float32).reshape(64, 64)
    with rasterio.open(str(rx_tif), 'w', **profile) as dst:
        dst.write(arr, 1)

    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_base))
    client = TestClient(web_app.app)

    rel = 'rx_case/rx_demo.tif'
    meta_resp = client.get('/api/rx-render-tiles/meta', params={'render_rel': rel})
    assert meta_resp.status_code == 200
    meta_payload = meta_resp.json()
    meta_data = (meta_payload.get('data') or {}) if isinstance(meta_payload, dict) else {}
    tile_tpl = str(meta_data.get('tile_url_template') or '')
    assert tile_tpl
    assert '/api/rx-render-tiles/{z}/{x}/{y}.png' in tile_tpl

    tile_resp = client.get('/api/rx-render-tiles/0/0/0.png', params={'render_rel': rel})
    assert tile_resp.status_code == 200
    assert str(tile_resp.headers.get('content-type') or '').startswith('image/png')
    etag = str(tile_resp.headers.get('etag') or '')
    assert etag
    assert 'max-age=' in str(tile_resp.headers.get('cache-control') or '')

    not_modified_resp = client.get(
        '/api/rx-render-tiles/0/0/0.png',
        params={'render_rel': rel},
        headers={'If-None-Match': etag},
    )
    assert not_modified_resp.status_code == 304


def _write_one_band_tif(path):
    profile = {
        'driver': 'GTiff',
        'height': 8,
        'width': 8,
        'count': 1,
        'dtype': 'float32',
        'crs': 'EPSG:4326',
        'transform': from_origin(120.0, 31.0, 0.0001, 0.0001),
    }
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(np.ones((8, 8), dtype=np.float32), 1)


def test_start_prescription_multifiles_rejects_missing_re_nir(tmp_path, monkeypatch):
    input_base = tmp_path / 'inputs'
    output_base = tmp_path / 'outputs'
    input_base.mkdir(parents=True, exist_ok=True)
    output_base.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(input_base))
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_base))

    called = {'n': 0}

    def _fake_enqueue_generate_prescription(**kwargs):
        _ = kwargs
        called['n'] += 1

    async def _fake_collect_named_band_uploads_async(files, input_dir):
        _ = (files, input_dir)
        return {'R': 'dummy_r.tif', 'G': 'dummy_g.tif', 'B': 'dummy_b.tif'}

    monkeypatch.setattr(web_app, 'enqueue_generate_prescription', _fake_enqueue_generate_prescription)
    monkeypatch.setattr(web_app, '_collect_named_band_uploads_async', _fake_collect_named_band_uploads_async)

    client = TestClient(web_app.app)
    resp = client.post(
        '/api/start-prescription-multifiles',
        files=[('files', ('a_red.tif', b'II*\x00FAKE', 'image/tiff'))],
        data={'crop_type': 'rice', 'Ns': '100', 'DAT': '30'},
    )

    assert resp.status_code == 400
    payload = resp.json()
    assert payload.get('code') == 'BAND_COUNT_INSUFFICIENT'
    detail = payload.get('detail') or {}
    assert detail.get('missing_tags') == ['RE', 'NIR']
    assert detail.get('required_tags') == ['R', 'G', 'RE', 'NIR']
    assert called['n'] == 0


def test_start_prescription_multifiles_merge_valueerror_returns_400(tmp_path, monkeypatch):
    input_base = tmp_path / 'inputs'
    output_base = tmp_path / 'outputs'
    input_base.mkdir(parents=True, exist_ok=True)
    output_base.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(input_base))
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_base))

    called = {'n': 0}

    def _fake_enqueue_generate_prescription(**kwargs):
        _ = kwargs
        called['n'] += 1

    async def _fake_collect_named_band_uploads_async(files, input_dir):
        _ = (files, input_dir)
        return {
            'R': str(tmp_path / 'missing_r.tif'),
            'G': str(tmp_path / 'missing_g.tif'),
            'RE': str(tmp_path / 'missing_re.tif'),
            'NIR': str(tmp_path / 'missing_nir.tif'),
        }

    monkeypatch.setattr(web_app, 'enqueue_generate_prescription', _fake_enqueue_generate_prescription)
    monkeypatch.setattr(web_app, '_collect_named_band_uploads_async', _fake_collect_named_band_uploads_async)

    client = TestClient(web_app.app)
    resp = client.post(
        '/api/start-prescription-multifiles',
        files=[('files', ('a_red.tif', b'II*\x00FAKE', 'image/tiff'))],
        data={'crop_type': 'rice', 'Ns': '100', 'DAT': '30'},
    )

    assert resp.status_code == 400
    payload = resp.json()
    assert payload.get('code') == 'PARAM_INVALID'
    assert '波段合并失败' in str(payload.get('message') or '')
    detail = payload.get('detail') or {}
    assert detail.get('merge_stage') == 'single_bands_to_multiband'
    assert detail.get('required_tags') == ['R', 'G', 'RE', 'NIR']
    assert called['n'] == 0


def test_start_prescription_multifiles_success_still_enqueues_task(tmp_path, monkeypatch):
    input_base = tmp_path / 'inputs'
    output_base = tmp_path / 'outputs'
    input_base.mkdir(parents=True, exist_ok=True)
    output_base.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(input_base))
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_base))

    r = tmp_path / 'ok_red.tif'
    g = tmp_path / 'ok_green.tif'
    re = tmp_path / 'ok_rededge.tif'
    nir = tmp_path / 'ok_nir.tif'
    _write_one_band_tif(r)
    _write_one_band_tif(g)
    _write_one_band_tif(re)
    _write_one_band_tif(nir)

    called = {'task_id': ''}

    def _fake_enqueue_generate_prescription(**kwargs):
        called['task_id'] = str(kwargs.get('task_id') or '')

    async def _fake_collect_named_band_uploads_async(files, input_dir):
        _ = (files, input_dir)
        return {'R': str(r), 'G': str(g), 'RE': str(re), 'NIR': str(nir)}

    monkeypatch.setattr(web_app, 'enqueue_generate_prescription', _fake_enqueue_generate_prescription)
    monkeypatch.setattr(web_app, '_collect_named_band_uploads_async', _fake_collect_named_band_uploads_async)

    client = TestClient(web_app.app)
    resp = client.post(
        '/api/start-prescription-multifiles',
        files=[('files', ('a_red.tif', b'II*\x00FAKE', 'image/tiff'))],
        data={'crop_type': 'rice', 'Ns': '100', 'DAT': '30'},
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get('code') == 200
    assert called['task_id']


def test_register_compat_routes_disabled_mode_blocks_access(monkeypatch):
    monkeypatch.setenv('COMPAT_API_MODE', 'disabled')
    app = FastAPI()

    async def _dummy_post():
        return web_app._api_ok({'ok': True})

    register_compat_routes(
        app,
        {
            'api_ok': web_app._api_ok,
            'api_err': web_app._api_err,
            'compat_tag': 'compat',
            'compat_logger': web_app.logger,
            'get_base_dir': lambda: web_app.BASE_DIR,
            'api_generate_prescription_local': _dummy_post,
            'api_generate_prescription_auto': _dummy_post,
            'api_start_prescription': _dummy_post,
            'start_prescription_multifiles': _dummy_post,
            'api_start_prescription_path': _dummy_post,
        },
    )

    client = TestClient(app)
    resp_health = client.get('/health')
    assert resp_health.status_code == 410
    assert '兼容接口已停用' in str((resp_health.json() or {}).get('detail') or '')

    resp_task = client.post('/api/start-prescription-multifiles')
    assert resp_task.status_code == 410


def test_register_compat_routes_warn_mode_hides_from_openapi(monkeypatch):
    monkeypatch.setenv('COMPAT_API_MODE', 'warn')
    app = FastAPI()

    async def _dummy_post():
        return web_app._api_ok({'ok': True})

    register_compat_routes(
        app,
        {
            'api_ok': web_app._api_ok,
            'api_err': web_app._api_err,
            'compat_tag': 'compat',
            'compat_logger': web_app.logger,
            'get_base_dir': lambda: web_app.BASE_DIR,
            'api_generate_prescription_local': _dummy_post,
            'api_generate_prescription_auto': _dummy_post,
            'api_start_prescription': _dummy_post,
            'start_prescription_multifiles': _dummy_post,
            'api_start_prescription_path': _dummy_post,
        },
    )

    schema = app.openapi()
    assert '/api/start-prescription-path-compat' not in (schema.get('paths') or {})

    client = TestClient(app)
    resp = client.get('/health')
    assert resp.status_code == 200


def test_register_compat_routes_logs_deprecated_usage(monkeypatch, caplog):
    import logging

    monkeypatch.setenv('COMPAT_API_MODE', 'maintain')
    app = FastAPI()
    compat_logger = logging.getLogger('tests.compat_lifecycle')

    register_compat_routes(
        app,
        {
            'api_ok': web_app._api_ok,
            'api_err': web_app._api_err,
            'compat_tag': 'compat',
            'compat_logger': compat_logger,
            'get_base_dir': lambda: web_app.BASE_DIR,
        },
    )

    client = TestClient(app)
    with caplog.at_level(logging.WARNING, logger='tests.compat_lifecycle'):
        resp = client.get('/health')
    assert resp.status_code == 200
    assert 'DEPRECATED_COMPAT_ROUTE_USED phase=maintain path=/health method=GET' in caplog.text


