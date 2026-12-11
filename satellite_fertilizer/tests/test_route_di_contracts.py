from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from api_aoi_extract import register_aoi_extract_routes
from api_aoi_preview import register_aoi_preview_routes
from api_download import register_download_routes
from api_rx import register_rx_routes, run_gen_rx_from_auto


class _DummyAutoReq(BaseModel):
    aoi_geojson: dict[str, Any] = {}
    date_start: str = '2026-01-01'
    date_end: str = '2026-01-31'
    max_cloud_cover: int = 20
    target_fertilization_date: str | None = None
    max_scene_age_days: int = 10
    qualitative_cloud_threshold: float = 25.0
    preferred_scene_id: str | None = None
    crop_type: str = 'rice'
    DAT: int = 30
    fertilizer_type: str = 'urea'
    nitrogen_percent: float | None = None
    R_product: float = 15.0
    Ns: float = 100.0
    push_mode: str = 'local_qr'
    drone_sn: str = ''


def _noop(*args, **kwargs):
    return None


async def _async_noop(*args, **kwargs):
    return None


def _assert_missing_key_fails(register_fn, base_deps: dict[str, Any], required_keys: set[str]) -> None:
    for key in sorted(required_keys):
        app = FastAPI()
        deps = dict(base_deps)
        deps.pop(key)
        with pytest.raises(KeyError) as ex:
            register_fn(app, deps)
        assert ex.value.args and ex.value.args[0] == key


RX_REGISTER_KEYS = {
    'internal_tag',
    'ext_tag',
    'mvp_tag',
    'logger',
    'api_ok',
    'api_err',
    'parse_tagged_error',
    'prescription_error_cls',
    'tmp_root_getter',
    'output_base_getter',
    'run_in_threadpool',
    'run_threadpool_with_timeout',
    'upload_rx_timeout_sec_getter',
    'save_as_cog',
    'render_cog_tile_png',
    'bounds_to_wgs84',
    'estimate_preview_zoom_range',
    'fetch_stac_getter',
    'generate_prescription_service',
    'dual_channel_engine',
    'normalize_crop_type',
    'normalize_push_mode',
    'to_float_or_none',
    'output_rel',
    'download_url',
    'register_task_download',
    'external_base_url',
    'generate_qr_base64',
    'rx_download_url_from_path',
    'normalize_execution_layer_payload',
    'build_download_assets',
    'build_quality_trace_payload',
    'build_actionable_explain',
    'choose_rx_mode_from_scene',
    'scene_month_hint',
    'merge_mode_decisions',
    'format_candidate_scenes_for_ui',
    'save_upload_file_async',
    'aoi_stage_dir',
    'parse_band_mapping_json',
    'resolve_red_re_nir_mapping',
    'gen_rx_auto_req_model',
}


RX_RUN_AUTO_KEYS = {
    'logger',
    'api_ok',
    'api_err',
    'parse_tagged_error',
    'tmp_root_getter',
    'output_base_getter',
    'run_in_threadpool',
    'fetch_stac_getter',
    'generate_prescription_service',
    'normalize_crop_type',
    'normalize_push_mode',
    'output_rel',
    'download_url',
    'register_task_download',
    'external_base_url',
    'generate_qr_base64',
    'normalize_execution_layer_payload',
    'build_download_assets',
    'build_quality_trace_payload',
    'build_actionable_explain',
    'choose_rx_mode_from_scene',
    'scene_month_hint',
    'merge_mode_decisions',
    'format_candidate_scenes_for_ui',
}


AOI_EXTRACT_KEYS = {
    'internal_tag',
    'ext_tag',
    'logger',
    'progress_manager',
    'api_ok',
    'api_err',
    'parse_tagged_error',
    'prescription_error_cls',
    'cleanup_aoi_stage_dirs',
    'aoi_stage_dir',
    'aoi_max_window_wh',
    'save_upload_file_async',
    'input_base_str',
    'output_base_str',
    'output_url_prefix',
    'collect_shapefile_sidecar_rels',
    'resolve_sr_result_links',
    'download_url',
}


AOI_PREVIEW_KEYS = {
    'internal_tag',
    'logger',
    'progress_manager',
    'cleanup_aoi_stage_dirs',
    'aoi_stage_dir',
    'save_upload_file_async',
    'make_preview_rgb_u8',
    'aoi_max_preview_side',
    'bounds_to_wgs84',
    'estimate_preview_zoom_range',
    'aoi_preview_mode',
    'save_as_cog',
    'aoi_retention_seconds',
    'api_ok',
    'api_err',
    'parse_tagged_error',
    'render_cog_tile_png',
    'prescription_error_cls',
}


DOWNLOAD_KEYS = {
    'api_ok',
    'ensure_task_output_dir',
    'output_base_str',
    'download_url',
    'resolve_overlay_pack_rels_from_metadata',
    'resolve_manifest_rel_from_metadata',
    'resolve_group_pack_rels',
    'internal_tag',
    'logger',
}


def _base_rx_deps() -> dict[str, Any]:
    return {
        'internal_tag': 'internal',
        'ext_tag': 'ext',
        'mvp_tag': 'mvp',
        'logger': logging.getLogger('test.rx'),
        'api_ok': _noop,
        'api_err': _noop,
        'parse_tagged_error': _noop,
        'prescription_error_cls': Exception,
        'tmp_root_getter': lambda: 'tmp',
        'output_base_getter': lambda: 'out',
        'run_in_threadpool': _async_noop,
        'run_threadpool_with_timeout': _async_noop,
        'upload_rx_timeout_sec_getter': lambda: 900,
        'save_as_cog': _noop,
        'render_cog_tile_png': _noop,
        'bounds_to_wgs84': lambda *args, **kwargs: [[30.0, 120.0], [31.0, 121.0]],
        'estimate_preview_zoom_range': lambda *args, **kwargs: (0, 18),
        'fetch_stac_getter': _noop,
        'generate_prescription_service': _noop,
        'dual_channel_engine': SimpleNamespace(process_and_generate_prescription=_noop),
        'normalize_crop_type': lambda x: x,
        'normalize_push_mode': lambda x: x,
        'to_float_or_none': lambda x: x,
        'output_rel': lambda x: '',
        'download_url': lambda x: '',
        'register_task_download': lambda x: 'task',
        'external_base_url': lambda req: '',
        'generate_qr_base64': lambda x: '',
        'rx_download_url_from_path': lambda x: '',
        'normalize_execution_layer_payload': lambda x, y: x,
        'build_download_assets': lambda **kwargs: {},
        'build_quality_trace_payload': lambda x: {},
        'build_actionable_explain': lambda *args, **kwargs: {},
        'choose_rx_mode_from_scene': lambda *args, **kwargs: ('quantitative', {}),
        'scene_month_hint': lambda x: None,
        'merge_mode_decisions': lambda a, b: {},
        'format_candidate_scenes_for_ui': lambda x, selected_scene_id='': [],
        'save_upload_file_async': _async_noop,
        'aoi_stage_dir': lambda x: 'stage',
        'parse_band_mapping_json': lambda x: None,
        'resolve_red_re_nir_mapping': lambda *args, **kwargs: {'red': 1, 'rededge': 2, 'nir': 3},
        'gen_rx_auto_req_model': _DummyAutoReq,
    }


def _base_aoi_extract_deps() -> dict[str, Any]:
    return {
        'internal_tag': 'internal',
        'ext_tag': 'ext',
        'logger': logging.getLogger('test.aoi.extract'),
        'progress_manager': SimpleNamespace(create_task=lambda: 't'),
        'api_ok': _noop,
        'api_err': _noop,
        'parse_tagged_error': _noop,
        'prescription_error_cls': Exception,
        'cleanup_aoi_stage_dirs': _noop,
        'aoi_stage_dir': lambda x: 'stage',
        'aoi_max_window_wh': lambda: (3000, 3000),
        'save_upload_file_async': _async_noop,
        'input_base_str': 'in',
        'output_base_str': 'out',
        'output_url_prefix': '/_out',
        'collect_shapefile_sidecar_rels': lambda *args, **kwargs: [],
        'resolve_sr_result_links': lambda *args, **kwargs: {},
        'download_url': lambda x: '',
    }


def _base_aoi_preview_deps() -> dict[str, Any]:
    return {
        'internal_tag': 'internal',
        'logger': logging.getLogger('test.aoi.preview'),
        'progress_manager': SimpleNamespace(create_task=lambda: 't'),
        'cleanup_aoi_stage_dirs': _noop,
        'aoi_stage_dir': lambda x: 'stage',
        'save_upload_file_async': _async_noop,
        'make_preview_rgb_u8': _noop,
        'aoi_max_preview_side': lambda: 1024,
        'bounds_to_wgs84': _noop,
        'estimate_preview_zoom_range': lambda *args, **kwargs: (0, 18),
        'aoi_preview_mode': lambda: 'image',
        'save_as_cog': _noop,
        'aoi_retention_seconds': lambda: 86400,
        'api_ok': _noop,
        'api_err': _noop,
        'parse_tagged_error': _noop,
        'render_cog_tile_png': _noop,
        'prescription_error_cls': Exception,
    }


def _base_download_deps() -> dict[str, Any]:
    return {
        'api_ok': _noop,
        'ensure_task_output_dir': lambda x: 'out',
        'output_base_str': 'out',
        'download_url': lambda x: '',
        'resolve_overlay_pack_rels_from_metadata': lambda *args, **kwargs: [],
        'resolve_manifest_rel_from_metadata': lambda *args, **kwargs: '',
        'resolve_group_pack_rels': lambda *args, **kwargs: ('group', []),
        'internal_tag': 'internal',
        'logger': logging.getLogger('test.download'),
    }


def test_register_rx_routes_deps_contract():
    _assert_missing_key_fails(register_rx_routes, _base_rx_deps(), RX_REGISTER_KEYS)


@pytest.mark.anyio
@pytest.mark.parametrize('missing_key', sorted(RX_RUN_AUTO_KEYS))
async def test_run_gen_rx_from_auto_deps_contract(missing_key: str):
    deps = _base_rx_deps()
    deps.pop(missing_key)
    with pytest.raises(KeyError) as ex:
        await run_gen_rx_from_auto(SimpleNamespace(), None, deps)
    assert ex.value.args and ex.value.args[0] == missing_key


def test_register_aoi_extract_routes_deps_contract():
    _assert_missing_key_fails(register_aoi_extract_routes, _base_aoi_extract_deps(), AOI_EXTRACT_KEYS)


def test_register_aoi_preview_routes_deps_contract():
    _assert_missing_key_fails(register_aoi_preview_routes, _base_aoi_preview_deps(), AOI_PREVIEW_KEYS)


def test_register_download_routes_deps_contract():
    _assert_missing_key_fails(register_download_routes, _base_download_deps(), DOWNLOAD_KEYS)


def test_register_route_modules_add_expected_paths():
    app = FastAPI()
    register_download_routes(app, _base_download_deps())
    register_aoi_preview_routes(app, _base_aoi_preview_deps())
    register_aoi_extract_routes(app, _base_aoi_extract_deps())
    register_rx_routes(app, _base_rx_deps())

    route_paths = {route.path for route in app.routes}
    assert '/api/rx-download/{filename}' in route_paths
    assert '/api/gen-rx-from-upload' in route_paths
    assert '/api/gen-rx-from-auto' in route_paths
    assert '/api/rx-render-tiles/meta' in route_paths
    assert '/api/rx-render-tiles/{z}/{x}/{y}.png' in route_paths
    assert '/api/upload-preview-sr' in route_paths
    assert '/api/extract-boundary-sr-aoi' in route_paths
    assert '/api/extract-boundary-sr' in route_paths
    assert '/api/download-pack/{group}/{task_basename}' in route_paths

