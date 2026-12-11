import asyncio
import logging
import os
import sys
import zipfile
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from affine import Affine
from rasterio.transform import from_bounds
from rasterio.warp import transform_bounds

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from api_rx import _http_status_for_error_code, _json_safe, _persist_auto_source_imagery, _resolve_baseline_inputs, run_gen_rx_from_auto
from config import PrescriptionError
from rx_service import _aoi_mask_from_dataarray, compute_scl_field_cloud_stats, utm_epsg_for_lon_lat, validate_geotiff_matches_aoi


TARGET_AOI = {
    'type': 'Polygon',
    'coordinates': [[
        [117.890, 34.015],
        [117.911, 34.015],
        [117.911, 34.037],
        [117.890, 34.037],
        [117.890, 34.015],
    ]],
}

REAL_IRREGULAR_AOI = {
    'type': 'Polygon',
    'coordinates': [[
        [117.895317, 34.025669],
        [117.903385, 34.025918],
        [117.902033, 34.022939],
        [117.901754, 34.021901],
        [117.902248, 34.019625],
        [117.884974, 34.018597],
        [117.886863, 34.036377],
        [117.893600, 34.036697],
        [117.895317, 34.025669],
    ]],
}


def _write_test_tif(path, *, crs='EPSG:4326', bounds=(117.890, 34.015, 117.911, 34.037), count=3):
    path.parent.mkdir(parents=True, exist_ok=True)
    transform = from_bounds(*bounds, 8, 8)
    data = np.ones((count, 8, 8), dtype=np.float32)
    with rasterio.open(
        path,
        'w',
        driver='GTiff',
        width=8,
        height=8,
        count=count,
        dtype='float32',
        crs=crs,
        transform=transform,
    ) as dst:
        dst.write(data)


def test_json_safe_replaces_non_finite_numbers():
    payload = {
        'nan': float('nan'),
        'inf': float('inf'),
        'np_nan': np.float32(np.nan),
        'arr': np.array([1.0, np.nan, np.inf], dtype=np.float32),
        'nested': [{'v': -float('inf')}],
    }

    assert _json_safe(payload) == {
        'nan': None,
        'inf': None,
        'np_nan': None,
        'arr': [1.0, None, None],
        'nested': [{'v': None}],
    }


def test_baseline_mode_makes_ns_and_product_rate_explicit():
    by_ns = _resolve_baseline_inputs(
        baseline_mode=None,
        ns_kg_ha=100,
        r_product_kg_mu=15,
        fertilizer_type='urea',
        nitrogen_percent=None,
    )
    assert by_ns['baseline_source'] == 'nitrogen_target'
    assert by_ns['effective_ns_kg_ha'] == 100
    assert round(by_ns['effective_product_rate_kg_mu'], 4) == round(100 / 0.46 / 15, 4)

    by_product = _resolve_baseline_inputs(
        baseline_mode='product_rate',
        ns_kg_ha=100,
        r_product_kg_mu=15,
        fertilizer_type='urea',
        nitrogen_percent=None,
    )
    assert by_product['baseline_source'] == 'product_rate'
    assert by_product['input_ns_kg_ha'] == 100
    assert by_product['effective_product_rate_kg_mu'] == 15
    assert by_product['effective_ns_kg_ha'] == 103.5


def test_stac_network_error_maps_to_bad_gateway():
    assert _http_status_for_error_code('STAC_NETWORK_ERROR') == 502
    assert _http_status_for_error_code('STAC_SCENE_NOT_FOUND') == 400


def test_persist_auto_source_imagery_keeps_diagnostics_out_of_machine_zip(tmp_path):
    output_base = tmp_path / 'outputs'
    output_dir = output_base / 'auto_rx_demo'
    output_dir.mkdir(parents=True)

    source_tif = tmp_path / 'tmp_source.tif'
    source_tif.write_bytes(b'sentinel-source')

    output_tif = output_dir / 'auto_RX_demo.tif'
    output_tif.write_bytes(b'prescription')

    prescription_zip = output_dir / 'auto_RX_demo_DJI_Prescription.zip'
    with zipfile.ZipFile(prescription_zip, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('auto_RX_demo.tif', b'prescription')

    def output_rel(path):
        return os.path.relpath(path, output_base).replace('\\', '/')

    def download_url(rel):
        return f'/download/{rel}' if rel else ''

    result = _persist_auto_source_imagery(
        source_tif_path=str(source_tif),
        rx_result={
            'output_file': str(output_tif),
            'prescription_zip_path': str(prescription_zip),
        },
        output_rel=output_rel,
        download_url=download_url,
        logger=None,
    )

    copied = output_dir / 'source_original_clip.tif'
    assert copied.read_bytes() == b'sentinel-source'
    assert result['source_imagery_file'] == 'auto_rx_demo/source_original_clip.tif'
    assert result['source_imagery_url'] == '/download/auto_rx_demo/source_original_clip.tif'
    assert result['source_imagery_zip_url'] == '/download/auto_rx_demo/source_imagery_bundle.zip'

    with zipfile.ZipFile(prescription_zip, 'r') as zf:
        assert zf.namelist() == ['auto_RX_demo.tif']
        assert 'source_imagery/source_original_clip.tif' not in zf.namelist()

    with zipfile.ZipFile(output_dir / 'source_imagery_bundle.zip', 'r') as zf:
        assert zf.read('source_imagery/source_original_clip.tif') == b'sentinel-source'


def test_persist_auto_source_imagery_uses_independent_task_directories(tmp_path):
    output_base = tmp_path / 'outputs'

    def output_rel(path):
        return os.path.relpath(path, output_base).replace('\\', '/')

    def download_url(rel):
        return f'/download/{rel}' if rel else ''

    urls = []
    for task_name, payload in [('auto_rx_task_a', b'a'), ('auto_rx_task_b', b'b')]:
        output_dir = output_base / task_name
        output_dir.mkdir(parents=True)
        source_tif = tmp_path / f'{task_name}_source.tif'
        source_tif.write_bytes(payload)
        output_tif = output_dir / 'prescription.tif'
        output_tif.write_bytes(b'prescription')
        result = _persist_auto_source_imagery(
            source_tif_path=str(source_tif),
            rx_result={'output_file': str(output_tif)},
            output_rel=output_rel,
            download_url=download_url,
            logger=None,
        )
        urls.append(result['source_imagery_url'])
        assert (output_dir / 'source_original_clip.tif').read_bytes() == payload

    assert urls == [
        '/download/auto_rx_task_a/source_original_clip.tif',
        '/download/auto_rx_task_b/source_original_clip.tif',
    ]
    assert (output_base / 'auto_rx_task_a' / 'source_original_clip.tif').read_bytes() == b'a'
    assert (output_base / 'auto_rx_task_b' / 'source_original_clip.tif').read_bytes() == b'b'


def test_persist_auto_source_imagery_can_use_task_output_dir_without_rx_result(tmp_path):
    output_base = tmp_path / 'outputs'
    output_dir = output_base / 'auto_rx_source_only'
    source_tif = tmp_path / 'source_only.tif'
    source_tif.write_bytes(b'source-only')

    result = _persist_auto_source_imagery(
        source_tif_path=str(source_tif),
        rx_result={},
        output_rel=lambda path: os.path.relpath(path, output_base).replace('\\', '/'),
        download_url=lambda rel: f'/download/{rel}' if rel else '',
        logger=None,
        output_dir_path=str(output_dir),
    )

    assert (output_dir / 'source_original_clip.tif').read_bytes() == b'source-only'
    assert result['source_imagery_file'] == 'auto_rx_source_only/source_original_clip.tif'
    assert result['source_imagery_url'] == '/download/auto_rx_source_only/source_original_clip.tif'


def test_scl_field_cloud_stats_use_aoi_field_pixels_as_denominator():
    height, width = 101, 85
    field_pixel_count = 5068
    scl = np.zeros((height, width), dtype=np.float32)
    field_mask = np.zeros((height, width), dtype=bool)
    field_mask.flat[:field_pixel_count] = True

    field_scl = np.full(field_pixel_count, 4, dtype=np.float32)
    field_scl[:3440] = 3
    field_scl[3440:3908] = 8
    field_scl[3908:4880] = 9
    scl.flat[:field_pixel_count] = field_scl

    stats = compute_scl_field_cloud_stats(
        scl,
        field_mask,
        bounding_raster_pixel_count=height * width,
        scl_asset_key='SCL',
    )

    assert stats['bounding_raster_pixel_count'] == 8585
    assert stats['outside_aoi_pixel_count'] == 3517
    assert stats['field_pixel_count'] == 5068
    assert stats['cloud_shadow_pixel_count'] == 4880
    assert stats['valid_non_cloud_pixel_count'] == 188
    assert stats['scl_class_counts']['3'] == 3440
    assert stats['scl_class_counts']['8'] == 468
    assert stats['scl_class_counts']['9'] == 972
    assert stats['field_cloud_ratio'] == pytest.approx(4880 / 5068, abs=1e-6)
    assert stats['valid_non_cloud_ratio'] == pytest.approx(188 / 5068, abs=1e-6)
    assert stats['old_bounding_cloud_ratio'] == pytest.approx(4880 / 8585, abs=1e-6)
    assert stats['field_cloud_ratio'] != pytest.approx(stats['old_bounding_cloud_ratio'], abs=1e-3)


class _DummyRio:
    def __init__(self, transform, crs):
        self._transform = transform
        self.crs = crs

    def transform(self):
        return self._transform


class _DummyRaster:
    def __init__(self, values, transform, crs='EPSG:4326'):
        self.values = values
        self.rio = _DummyRio(transform, crs)


def test_irregular_polygon_aoi_mask_has_outside_pixels():
    raster = _DummyRaster(
        np.ones((1, 10, 10), dtype=np.float32),
        Affine.translation(0, 10) * Affine.scale(1, -1),
    )
    triangle = {
        'type': 'Polygon',
        'coordinates': [[
            [1.0, 1.0],
            [9.0, 1.0],
            [1.0, 9.0],
            [1.0, 1.0],
        ]],
    }

    aoi_mask, meta = _aoi_mask_from_dataarray(
        raster,
        triangle,
        task_id='unit',
        scene_id='scene',
        label='scl',
    )

    assert aoi_mask.shape == (10, 10)
    assert meta['field_pixel_count'] < meta['bounding_pixel_count']
    assert meta['outside_pixel_count'] > 0


def test_real_irregular_aoi_mask_has_outside_pixels():
    west, south, east, north = 117.884974, 34.018597, 117.903385, 34.036697
    raster = _DummyRaster(
        np.ones((1, 101, 85), dtype=np.float32),
        from_bounds(west, south, east, north, 85, 101),
    )

    aoi_mask, meta = _aoi_mask_from_dataarray(
        raster,
        REAL_IRREGULAR_AOI,
        task_id='unit-real-aoi',
        scene_id='S2C_50SNC_20260714_0_L2A',
        label='SCL_clip',
    )

    assert aoi_mask.shape == (101, 85)
    assert meta['field_pixel_count'] < meta['bounding_pixel_count']
    assert meta['outside_pixel_count'] > 0
    assert meta['field_pixel_count'] + meta['outside_pixel_count'] == meta['bounding_pixel_count']
    assert meta['polygon_bbox_fill_ratio'] < 0.92


def test_cloud_ratio_ignores_cloud_pixels_outside_aoi():
    field_mask = np.zeros((4, 4), dtype=bool)
    field_mask[:2, :2] = True
    scl = np.full((4, 4), 9, dtype=np.float32)
    scl[:2, :2] = np.array([[9, 4], [4, 4]], dtype=np.float32)

    stats = compute_scl_field_cloud_stats(
        scl,
        field_mask,
        bounding_raster_pixel_count=16,
        scl_asset_key='SCL',
    )

    assert stats['bounding_raster_pixel_count'] == 16
    assert stats['field_pixel_count'] == 4
    assert stats['outside_aoi_pixel_count'] == 12
    assert stats['cloud_shadow_pixel_count'] == 1
    assert stats['field_cloud_ratio'] == pytest.approx(0.25)
    assert stats['old_bounding_cloud_ratio'] == pytest.approx(1 / 16)


def test_log_sanitizer_masks_sensitive_query_values():
    import web_app

    secret_values = {
        'key': 'secret-key-value',
        'token': 'secret-token-value',
        'access_token': 'secret-access-token-value',
        'client_secret': 'secret-client-value',
        'api_key': 'secret-api-value',
    }
    query = (
        f"keywords=rice&key={secret_values['key']}&token={secret_values['token']}"
        f"&access_token={secret_values['access_token']}&client_secret={secret_values['client_secret']}"
        f"&api_key={secret_values['api_key']}"
    )
    sanitized = web_app._sanitize_query_for_log(query)

    for value in secret_values.values():
        assert value not in sanitized
    assert 'key=%2A%2A%2A' in sanitized or 'key=***' in sanitized
    assert 'keywords=rice' in sanitized


def test_auto_rx_response_assembly_accepts_numpy_arrays(tmp_path):
    source_tif = tmp_path / 'source.tif'
    source_tif.write_bytes(b'source')
    output_base = tmp_path / 'outputs'
    output_base.mkdir()

    req = SimpleNamespace(
        aoi_geojson=TARGET_AOI,
        date_start='2026-07-01',
        date_end='2026-07-17',
        max_cloud_cover=31,
        target_fertilization_date='2026-07-17',
        max_scene_age_days=10,
        qualitative_cloud_threshold=31.0,
        preferred_scene_id=None,
        crop_type='rice',
        DAT=45,
        fertilizer_type='urea',
        nitrogen_percent=46.0,
        baseline_mode='product_rate',
        R_product=10.0,
        Ns=0.0,
        push_mode='download',
        drone_sn='',
        region_code=None,
    )

    async def _run_in_threadpool(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    def _fetch_stac(*_args, **_kwargs):
        return {
            'local_tif_path': str(source_tif),
            'source_original_tif_path': str(source_tif),
            'scene_info': {'id': 'S2C_50SNC_20260714_0_L2A'},
            'candidate_scenes': [],
            'source_imagery_bands': ['blue', 'green', 'red', 'rededge', 'nir', 'scl'],
        }

    def _generate_rx(*_args, **_kwargs):
        out = output_base / 'auto_rx_test' / 'rx.tif'
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b'rx')
        return {
            'output_file': str(out),
            'preview_file': str(out),
            'prescription_zip_path': '',
            'mode': 'qualitative',
            'allow_quant': np.array([False]),
            'statistics': np.array([1.0, 2.0]),
            'nitrogen_statistics': {'avg_n_kg_ha': 0.0},
            'recommendation_summary': {'recommended_n_kg_ha': 0.0},
            'recommendation_units': {},
            'mode_decision': {'mode': 'qualitative', 'final_mode': 'qualitative'},
            'execution_layer': np.array([1, 2, 3]),
        }

    def _output_rel(path):
        if not path:
            return ''
        return os.path.relpath(str(path), output_base).replace('\\', '/')

    deps = {
        'logger': logging.getLogger('test.auto_rx'),
        'api_ok': lambda data, msg='OK': {'ok': True, 'code': 200, 'data': data, 'message': msg},
        'api_err': lambda status, code, message, detail=None: {'ok': False, 'status': status, 'code': code, 'message': message},
        'parse_tagged_error': lambda e: (getattr(e, 'code', 'PARAM_INVALID'), str(e)),
        'tmp_root_getter': lambda: str(tmp_path),
        'output_base_getter': lambda: str(output_base),
        'run_in_threadpool': _run_in_threadpool,
        'fetch_stac_getter': lambda: _fetch_stac,
        'generate_prescription_service': _generate_rx,
        'normalize_crop_type': lambda x: x,
        'normalize_push_mode': lambda x: 'download',
        'output_rel': _output_rel,
        'download_url': lambda rel: f'/_out/{rel}' if rel else '',
        'register_task_download': lambda path: 'task-download',
        'external_base_url': lambda request: 'http://testserver',
        'generate_qr_base64': lambda url: '',
        'normalize_execution_layer_payload': lambda layer, crop: layer if isinstance(layer, dict) else {},
        'build_download_assets': lambda **kwargs: {
            'execution': {'url': kwargs.get('execution_url') or ''},
            'preview': {'url': kwargs.get('preview_url') or ''},
            'render': {'url': kwargs.get('render_url') or ''},
            'package': {'url': kwargs.get('package_url') or ''},
        },
        'build_quality_trace_payload': lambda decision: {},
        'build_actionable_explain': lambda decision, scenes: {},
        'choose_rx_mode_from_scene': lambda scene, **kwargs: ('qualitative', {'mode': 'qualitative', 'final_mode': 'qualitative'}),
        'scene_month_hint': lambda scene: 7,
        'merge_mode_decisions': lambda scene_decision, rx_decision: {**scene_decision, **rx_decision},
        'format_candidate_scenes_for_ui': lambda scenes, selected_scene_id='': scenes,
    }

    result = asyncio.run(run_gen_rx_from_auto(req, SimpleNamespace(), deps))

    assert result['ok'] is True
    assert result['code'] == 200
    assert result['data']['allow_quant'] is True
    assert result['data']['statistics'] == [1.0, 2.0]


def test_auto_rx_returns_downloadable_source_when_prescription_generation_fails(tmp_path):
    source_tif = tmp_path / 'source.tif'
    source_tif.write_bytes(b'source')
    output_base = tmp_path / 'outputs'
    output_base.mkdir()

    req = SimpleNamespace(
        aoi_geojson=TARGET_AOI,
        date_start='2026-07-01',
        date_end='2026-07-17',
        max_cloud_cover=31,
        target_fertilization_date='2026-07-17',
        max_scene_age_days=10,
        qualitative_cloud_threshold=31.0,
        preferred_scene_id=None,
        crop_type='rice',
        DAT=45,
        fertilizer_type='urea',
        nitrogen_percent=46.0,
        baseline_mode='product_rate',
        R_product=10.0,
        Ns=0.0,
        push_mode='download',
        drone_sn='',
        region_code=None,
    )

    async def _run_in_threadpool(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    def _fetch_stac(*_args, **_kwargs):
        return {
            'local_tif_path': str(source_tif),
            'source_original_tif_path': str(source_tif),
            'scene_info': {'id': 'S2C_50SNC_20260714_0_L2A'},
            'candidate_scenes': [],
            'source_imagery_bands': ['blue', 'green', 'red', 'rededge', 'nir', 'scl'],
            'source_imagery_mode': 'enhanced_6band',
        }

    def _generate_rx(*_args, **_kwargs):
        raise PrescriptionError('VALID_MASK_EMPTY', '有效作物像素为空')

    def _output_rel(path):
        if not path:
            return ''
        return os.path.relpath(str(path), output_base).replace('\\', '/')

    deps = {
        'logger': logging.getLogger('test.auto_rx.source_only'),
        'api_ok': lambda data, msg='OK': {'ok': True, 'code': 200, 'data': data, 'message': msg},
        'api_err': lambda status, code, message, detail=None: {'ok': False, 'status': status, 'code': code, 'message': message},
        'parse_tagged_error': lambda e: (getattr(e, 'code', 'PARAM_INVALID'), str(e)),
        'tmp_root_getter': lambda: str(tmp_path),
        'output_base_getter': lambda: str(output_base),
        'run_in_threadpool': _run_in_threadpool,
        'fetch_stac_getter': lambda: _fetch_stac,
        'generate_prescription_service': _generate_rx,
        'normalize_crop_type': lambda x: x,
        'normalize_push_mode': lambda x: 'download',
        'output_rel': _output_rel,
        'download_url': lambda rel: f'/_out/{rel}' if rel else '',
        'register_task_download': lambda path: 'task-download',
        'external_base_url': lambda request: 'http://testserver',
        'generate_qr_base64': lambda url: '',
        'normalize_execution_layer_payload': lambda layer, crop: layer if isinstance(layer, dict) else {},
        'build_download_assets': lambda **kwargs: {},
        'build_quality_trace_payload': lambda decision: {},
        'build_actionable_explain': lambda decision, scenes: {},
        'choose_rx_mode_from_scene': lambda scene, **kwargs: ('qualitative', {'mode': 'qualitative', 'final_mode': 'qualitative'}),
        'scene_month_hint': lambda scene: 7,
        'merge_mode_decisions': lambda scene_decision, rx_decision: {**scene_decision, **rx_decision},
        'format_candidate_scenes_for_ui': lambda scenes, selected_scene_id='': scenes,
    }

    result = asyncio.run(run_gen_rx_from_auto(req, SimpleNamespace(), deps))

    assert result['ok'] is True
    assert result['code'] == 200
    assert result['message'] == '原始卫星影像已下载，处方图未生成'
    assert result['data']['prescription_failed'] is True
    assert result['data']['prescription_error']['code'] == 'VALID_MASK_EMPTY'
    assert result['data']['source_imagery_url'].endswith('/source_original_clip.tif')
    assert result['data']['source_imagery_bands'] == ['blue', 'green', 'red', 'rededge', 'nir', 'scl']
    assert result['data']['download_assets']['source_imagery']['kind'] == 'source_original_clip'
    source_rel = result['data']['source_imagery_file']
    assert source_rel.startswith('auto_rx_')
    assert (output_base / source_rel).read_bytes() == b'source'


def test_auto_rx_rejects_invalid_crop_type_before_stac_fetch(tmp_path):
    output_base = tmp_path / 'outputs'
    output_base.mkdir()
    req = SimpleNamespace(
        aoi_geojson=TARGET_AOI,
        date_start='2026-07-01',
        date_end='2026-07-17',
        max_cloud_cover=31,
        target_fertilization_date='2026-07-17',
        max_scene_age_days=10,
        qualitative_cloud_threshold=31.0,
        preferred_scene_id=None,
        crop_type='wheatt',
        DAT=45,
        fertilizer_type='urea',
        nitrogen_percent=46.0,
        R_product=10.0,
        Ns=0.0,
        push_mode='download',
        drone_sn='',
        region_code=None,
    )

    def _fetch_stac(*_args, **_kwargs):
        raise AssertionError('STAC should not run for invalid crop_type')

    deps = {
        'logger': logging.getLogger('test.auto_rx.invalid_enum'),
        'api_ok': lambda data, msg='OK': {'ok': True, 'code': 200, 'data': data, 'message': msg},
        'api_err': lambda status, code, message, detail=None: {'ok': False, 'status': status, 'code': code, 'message': message},
        'parse_tagged_error': lambda e: (str(e)[1:str(e).find(']')] if str(e).startswith('[') else getattr(e, 'code', 'PARAM_INVALID'), str(e)),
        'tmp_root_getter': lambda: str(tmp_path),
        'output_base_getter': lambda: str(output_base),
        'run_in_threadpool': lambda fn, *args, **kwargs: fn(*args, **kwargs),
        'fetch_stac_getter': lambda: _fetch_stac,
        'generate_prescription_service': lambda *_args, **_kwargs: {},
        'normalize_crop_type': lambda x: x,
        'normalize_push_mode': lambda x: 'download',
        'output_rel': lambda path: '',
        'download_url': lambda rel: '',
        'register_task_download': lambda path: 'task-download',
        'external_base_url': lambda request: 'http://testserver',
        'generate_qr_base64': lambda url: '',
        'normalize_execution_layer_payload': lambda layer, crop: {},
        'build_download_assets': lambda **kwargs: {},
        'build_quality_trace_payload': lambda decision: {},
        'build_actionable_explain': lambda decision, scenes: {},
        'choose_rx_mode_from_scene': lambda scene, **kwargs: ('qualitative', {'mode': 'qualitative', 'final_mode': 'qualitative'}),
        'scene_month_hint': lambda scene: 7,
        'merge_mode_decisions': lambda scene_decision, rx_decision: {**scene_decision, **rx_decision},
        'format_candidate_scenes_for_ui': lambda scenes, selected_scene_id='': scenes,
    }

    result = asyncio.run(run_gen_rx_from_auto(req, SimpleNamespace(), deps))

    assert result['ok'] is False
    assert result['status'] == 400
    assert result['code'] == 'CROP_TYPE_INVALID'


def test_frontend_clears_old_results_on_request_failure():
    html_path = os.path.join(ROOT_DIR, 'web', 'index.html')
    html = open(html_path, encoding='utf-8').read()

    assert 'function clearGeneratedResultState' in html
    assert 'clearGeneratedResultState({ clearPreferredScene: false });' in html
    assert 'clearGeneratedResultState({ clearPreferredScene: true });' in html
    assert "fieldMaskInfo.style.display = 'none';" in html
    assert "downloadTifBtn.style.display = 'none';" in html


def test_frontend_auto_date_defaults_and_quick_ranges_are_dynamic():
    html_path = os.path.join(ROOT_DIR, 'web', 'index.html')
    html = open(html_path, encoding='utf-8').read()

    assert 'value="2026-02-01"' not in html
    assert 'value="2026-03-31"' not in html
    assert 'function initializeDateDefaults' in html
    assert 'applyDateRangeFromToday(30' in html
    assert 'data-days="7"' in html
    assert 'data-days="15"' in html
    assert 'data-days="30"' in html
    assert 'data-days="60"' in html
    assert 'data-range="today"' in html
    assert 'targetFertilizationDateEl.value = dateEndEl.value' in html
    assert "throw new Error(dateRangeSummaryEl.textContent || '请检查日期范围')" in html


def test_frontend_baseline_mode_does_not_always_submit_product_rate():
    html_path = os.path.join(ROOT_DIR, 'web', 'index.html')
    html = open(html_path, encoding='utf-8').read()

    assert 'id="baselineMode"' in html
    assert 'value="nitrogen_target" selected' in html
    assert "const RProductKgMu = R_product / (displayUnit === 'KG_PER_HA' ? 15 : 1)" in html
    assert "baselineMode === 'product_rate' ? RProductKgMu : null" in html
    assert 'baseline_mode: fertilizerParams.baseline_mode' in html
    assert "fd.append('baseline_mode', fertilizerParams.baseline_mode);" in html
    assert "fd.append('R_product', String(fertilizerParams.R_product));" in html


def test_frontend_locate_panel_defaults_to_coordinate_mode_and_lazy_loads_admin():
    html_path = os.path.join(ROOT_DIR, 'web', 'index.html')
    html = open(html_path, encoding='utf-8').read()

    assert 'data-locate-mode="coord"' in html
    assert 'id="locateCoordPanel" class="locate-panel active"' in html
    assert 'id="locateAdminPanel" class="locate-panel"' in html
    assert 'let districtRootLoaded = false' in html
    assert 'function switchLocateMode' in html
    assert "if (isAdmin && !districtRootLoaded)" in html
    assert "scheduleLoadDistricts('中国', selProvince, [selCity, selDistrict, selStreet]);" in html
    assert "document.addEventListener('DOMContentLoaded', async () => {\n        await loadRuntimeConfig();\n    });" in html
    assert '粘贴：117.900000,34.026000' in html


def test_target_aoi_utm_zone_is_50():
    zone, epsg = utm_epsg_for_lon_lat(117.900, 34.026)
    assert zone == 50
    assert epsg == 32650


def test_validate_geotiff_matches_target_aoi_accepts_epsg_32650(tmp_path):
    west, south, east, north = 117.890, 34.015, 117.911, 34.037
    bounds_utm50 = transform_bounds('EPSG:4326', 'EPSG:32650', west, south, east, north, densify_pts=21)
    tif_path = tmp_path / 'target_utm50.tif'
    _write_test_tif(tif_path, crs='EPSG:32650', bounds=bounds_utm50)

    meta = validate_geotiff_matches_aoi(str(tif_path), TARGET_AOI, label='source_imagery')

    assert meta['aoi']['expected_utm_epsg'] == 32650
    assert meta['tif']['epsg'] == 32650
    assert abs(meta['tif']['center_wgs84']['lon'] - 117.9005) < 0.02
    assert abs(meta['tif']['center_wgs84']['lat'] - 34.026) < 0.02


def test_validate_geotiff_matches_target_aoi_rejects_old_epsg_32651_file(tmp_path):
    tif_path = tmp_path / 'old_source_clip_utm51.tif'
    _write_test_tif(
        tif_path,
        crs='EPSG:32651',
        bounds=(259860.0, 3503360.0, 261040.0, 3504380.0),
    )

    with pytest.raises(PrescriptionError) as ei:
        validate_geotiff_matches_aoi(str(tif_path), TARGET_AOI, label='source_imagery')

    assert ei.value.code in {'STAC_OUTPUT_SPATIAL_MISMATCH', 'STAC_OUTPUT_UTM_MISMATCH'}


def test_validate_geotiff_matches_legitimate_utm51_aoi_accepts_epsg_32651(tmp_path):
    aoi_utm51 = {
        'type': 'Polygon',
        'coordinates': [[
            [120.4670, 31.6400],
            [120.4805, 31.6400],
            [120.4805, 31.6500],
            [120.4670, 31.6500],
            [120.4670, 31.6400],
        ]],
    }
    west, south, east, north = 120.4670, 31.6400, 120.4805, 31.6500
    bounds_utm51 = transform_bounds('EPSG:4326', 'EPSG:32651', west, south, east, north, densify_pts=21)
    tif_path = tmp_path / 'legitimate_utm51.tif'
    _write_test_tif(tif_path, crs='EPSG:32651', bounds=bounds_utm51)

    meta = validate_geotiff_matches_aoi(str(tif_path), aoi_utm51, label='algorithm_input')

    assert meta['aoi']['expected_utm_zone'] == 51
    assert meta['aoi']['expected_utm_epsg'] == 32651
    assert meta['tif']['epsg'] == 32651
    assert abs(meta['tif']['center_wgs84']['lon'] - 120.47375) < 0.02
    assert abs(meta['tif']['center_wgs84']['lat'] - 31.645) < 0.02
