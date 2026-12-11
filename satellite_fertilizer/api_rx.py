import asyncio
import hashlib
import json
import math
import os
import shutil
import time
import uuid
import zipfile
from urllib.parse import quote, unquote, urlparse
from typing import Any

from fastapi import File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from rx_request_normalizer import (
    normalize_baseline_mode_strict,
    normalize_crop_type_strict,
    normalize_region_code_strict,
)
from dji_prescription_contract import kg_per_ha_to_kg_per_mu, kg_per_mu_to_kg_per_ha


_DEFAULT_FERTILIZER_N_PERCENT = {
    'urea': 46.0,
    'ammonium_sulfate': 21.0,
    'mono_ammonium_phosphate': 11.0,
}


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if hasattr(value, 'item'):
        try:
            return _json_safe(value.item())
        except Exception:
            pass
    if hasattr(value, 'tolist'):
        try:
            return _json_safe(value.tolist())
        except Exception:
            pass
    return value


def _dict_or_empty(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list_or_empty(value: Any) -> list:
    return value if isinstance(value, list) else []


def _none_to(value: Any, default: Any) -> Any:
    return default if value is None else value


def _path_text(value: Any) -> str:
    return '' if value is None else str(value)


def _bool_or_default(value: Any, default: bool) -> bool:
    if value is None:
        return bool(default)
    if hasattr(value, 'shape') and hasattr(value, 'size'):
        return bool(default)
    return bool(value)


def _resolve_nitrogen_percent_value(fertilizer_type: Any, nitrogen_percent: Any) -> float:
    ftype = str(fertilizer_type or 'urea').strip().lower() or 'urea'
    if ftype == 'custom':
        if nitrogen_percent is None:
            raise ValueError('[NITROGEN_PERCENT_REQUIRED] 选择自定义肥料时必须填写含氮量(%)。')
        pct = float(nitrogen_percent)
    else:
        if ftype not in _DEFAULT_FERTILIZER_N_PERCENT:
            raise ValueError('[FERTILIZER_TYPE_INVALID] 肥料类型不支持，请选择预设类型或 custom。')
        pct = float(_DEFAULT_FERTILIZER_N_PERCENT[ftype])
    if pct <= 0 or pct > 100:
        raise ValueError('[NITROGEN_PERCENT_INVALID] 肥料含氮量必须在 0~100 之间。')
    return pct


def _resolve_baseline_inputs(
    *,
    baseline_mode: Any,
    ns_kg_ha: Any,
    r_product_kg_mu: Any,
    fertilizer_type: Any,
    nitrogen_percent: Any,
) -> dict[str, Any]:
    mode = normalize_baseline_mode_strict(baseline_mode)
    input_ns = float(ns_kg_ha)
    if mode == 'nitrogen_target' and input_ns <= 0:
        raise ValueError('[NS_INVALID] Ns 必须大于 0。')
    n_percent = _resolve_nitrogen_percent_value(fertilizer_type, nitrogen_percent)
    n_fraction = n_percent / 100.0
    if mode == 'product_rate':
        if r_product_kg_mu is None:
            raise ValueError('[R_PRODUCT_REQUIRED] baseline_mode=product_rate 时必须提供 R_product。')
        product_rate = float(r_product_kg_mu)
        if product_rate <= 0:
            raise ValueError('[PRODUCT_DOSE_INVALID] 商品肥基准施用量必须大于 0。')
        effective_ns = kg_per_mu_to_kg_per_ha(product_rate) * n_fraction
    else:
        effective_ns = input_ns
        product_rate = kg_per_ha_to_kg_per_mu(effective_ns / n_fraction)
    return {
        'baseline_source': mode,
        'input_ns_kg_ha': round(float(input_ns), 6),
        'effective_ns_kg_ha': round(float(effective_ns), 6),
        'effective_product_rate_kg_mu': round(float(product_rate), 6),
        'nitrogen_percent': round(float(n_percent), 6),
    }


def _http_status_for_error_code(code: str) -> int:
    code_norm = str(code or '').strip().upper()
    if code_norm in {'STAC_NETWORK_ERROR', 'STAC_UPSTREAM_ERROR', 'SATELLITE_DATA_SOURCE_UNAVAILABLE', 'SATELLITE_ASSET_UNAVAILABLE', 'SATELLITE_DOWNLOAD_FAILED'}:
        return 502
    if code_norm == 'SATELLITE_CACHE_INVALID':
        return 409
    if code_norm in {'STAC_DEPENDENCY_MISSING', 'INTERNAL_ERROR'}:
        return 500
    if code_norm == 'TIMEOUT':
        return 504
    return 400


def _append_file_to_zip(zip_path: str, file_path: str, arcname: str) -> None:
    zip_abs = os.path.realpath(os.path.abspath(str(zip_path or '')))
    file_abs = os.path.realpath(os.path.abspath(str(file_path or '')))
    arc = os.path.normpath(str(arcname or '').replace('\\', '/')).replace('\\', '/')
    if not zip_abs or not file_abs or not arc:
        return
    if arc.startswith('/') or arc.startswith('..') or '/..' in arc or ':' in arc:
        raise ValueError(f'ZIP 路径非法: {arcname}')
    if not os.path.isfile(file_abs):
        return
    os.makedirs(os.path.dirname(zip_abs), exist_ok=True)

    existing_names: set[str] = set()
    if os.path.isfile(zip_abs):
        try:
            with zipfile.ZipFile(zip_abs, 'r') as zf:
                existing_names = set(zf.namelist())
        except zipfile.BadZipFile:
            existing_names = set()
    if arc in existing_names:
        return

    with zipfile.ZipFile(zip_abs, 'a', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(file_abs, arc)


def _persist_auto_source_imagery(
    *,
    source_tif_path: str,
    rx_result: dict[str, Any],
    output_rel,
    download_url,
    logger,
    output_dir_path: str | None = None,
) -> dict[str, str]:
    """Keep the STAC source clip as a downloadable output and add it to ZIP bundles."""
    source_abs = os.path.realpath(os.path.abspath(str(source_tif_path or '')))
    if not source_abs or not os.path.isfile(source_abs):
        return {}

    output_file = str((rx_result or {}).get('output_file') or '').strip()
    zip_path = str((rx_result or {}).get('prescription_zip_path') or '').strip()
    anchor = output_file or zip_path
    if anchor:
        output_dir = os.path.dirname(os.path.realpath(os.path.abspath(anchor)))
    else:
        output_dir = os.path.realpath(os.path.abspath(str(output_dir_path or '')))
    if not output_dir:
        return {}
    os.makedirs(output_dir, exist_ok=True)

    source_copy = os.path.join(output_dir, 'source_original_clip.tif')
    if os.path.realpath(source_abs) != os.path.realpath(source_copy):
        shutil.copy2(source_abs, source_copy)

    source_rel = output_rel(source_copy)
    source_url = download_url(source_rel)

    source_zip_path = os.path.join(output_dir, 'source_imagery_bundle.zip')
    _append_file_to_zip(source_zip_path, source_copy, 'source_imagery/source_original_clip.tif')

    # Source imagery belongs only to its human/diagnostic bundle.  The machine
    # prescription ZIP is intentionally immutable after DJI/RX validation.

    source_zip_rel = output_rel(source_zip_path)
    source_zip_url = download_url(source_zip_rel)

    if logger:
        logger.info(
            '[AUTO_RX] source imagery persisted source=%s copy=%s rel=%s zip=%s',
            source_abs,
            source_copy,
            source_rel,
            source_zip_rel,
        )

    return {
        'source_imagery_file': source_rel,
        'source_imagery_url': source_url,
        'source_imagery_zip_file': source_zip_rel,
        'source_imagery_zip_url': source_zip_url,
        'source_imagery_name': os.path.basename(source_copy),
    }


def _persist_auto_aux_tif(
    *,
    source_tif_path: str,
    rx_result: dict[str, Any],
    output_rel,
    download_url,
    output_name: str,
) -> dict[str, str]:
    source_abs = os.path.realpath(os.path.abspath(str(source_tif_path or '')))
    if not source_abs or not os.path.isfile(source_abs):
        return {}
    output_file = str((rx_result or {}).get('output_file') or '').strip()
    zip_path = str((rx_result or {}).get('prescription_zip_path') or '').strip()
    anchor = output_file or zip_path
    if not anchor:
        return {}
    safe_name = os.path.basename(str(output_name or '').strip())
    if not safe_name or safe_name != output_name or not safe_name.lower().endswith(('.tif', '.tiff')):
        return {}
    output_dir = os.path.dirname(os.path.realpath(os.path.abspath(anchor)))
    os.makedirs(output_dir, exist_ok=True)
    dst_path = os.path.join(output_dir, safe_name)
    if os.path.realpath(source_abs) != os.path.realpath(dst_path):
        shutil.copy2(source_abs, dst_path)
    rel = output_rel(dst_path)
    return {
        'file': rel,
        'url': download_url(rel),
        'name': safe_name,
    }


async def run_gen_rx_from_auto(req: Any, request: Request, deps: dict[str, Any]):
    """Shared implementation for auto RX generation (route + compat service)."""

    logger = deps['logger']
    api_ok = deps['api_ok']
    api_err = deps['api_err']
    parse_tagged_error = deps['parse_tagged_error']

    tmp_root_getter = deps['tmp_root_getter']
    output_base_getter = deps['output_base_getter']
    run_in_threadpool = deps['run_in_threadpool']
    run_threadpool_with_timeout = deps.get('run_threadpool_with_timeout')
    auto_stac_timeout_sec_getter = deps.get('auto_stac_timeout_sec_getter')
    auto_rx_timeout_sec_getter = deps.get('auto_rx_timeout_sec_getter')
    fetch_stac_getter = deps['fetch_stac_getter']
    generate_prescription_service = deps['generate_prescription_service']

    normalize_crop_type = deps['normalize_crop_type']
    normalize_push_mode = deps['normalize_push_mode']

    output_rel = deps['output_rel']
    download_url = deps['download_url']
    register_task_download = deps['register_task_download']
    external_base_url = deps['external_base_url']
    generate_qr_base64 = deps['generate_qr_base64']

    normalize_execution_layer_payload = deps['normalize_execution_layer_payload']
    build_download_assets = deps['build_download_assets']
    build_quality_trace_payload = deps['build_quality_trace_payload']
    build_actionable_explain = deps['build_actionable_explain']

    choose_rx_mode_from_scene = deps['choose_rx_mode_from_scene']
    scene_month_hint = deps['scene_month_hint']
    merge_mode_decisions = deps['merge_mode_decisions']
    format_candidate_scenes_for_ui = deps['format_candidate_scenes_for_ui']

    uid = uuid.uuid4().hex
    task_id = f'auto_rx_{uid}'
    selected_scene_id = ''
    stac_result: dict[str, Any] = {}
    source_imagery: dict[str, str] = {}
    analysis_cloud_masked: dict[str, str] = {}
    source_imagery_bands: list[str] = ['red', 'rededge', 'nir']
    source_imagery_mode = 'algorithm_3band'
    tmp_root_str = str(tmp_root_getter())
    output_base_str = str(output_base_getter())
    raw_tif_path = os.path.join(tmp_root_str, f'auto_stac_raw_{uid}.tif')
    rx_output_dir = os.path.join(output_base_str, task_id)
    os.makedirs(rx_output_dir, exist_ok=True)
    rx_tif_path = os.path.join(rx_output_dir, f'auto_RX_{uid}.tif')

    async def _run_with_timeout(timeout_sec: int | None, fn, *args, **kwargs):
        if callable(run_threadpool_with_timeout) and timeout_sec and int(timeout_sec) > 0:
            return await run_threadpool_with_timeout(int(timeout_sec), fn, *args, **kwargs)
        return await run_in_threadpool(fn, *args, **kwargs)

    try:
        if str(getattr(req, 'push_mode', 'local_qr')).lower() == 'dji_cloud':
            return api_err(400, 'SATELLITE_CLOUD_DISPATCH_UNAVAILABLE', 'Cloud/machinery dispatch is not integrated. Use local download.')
        strict_crop_type = normalize_crop_type_strict(getattr(req, 'crop_type', 'rice'))
        strict_region_code = normalize_region_code_strict(getattr(req, 'region_code', None))
        baseline_info = _resolve_baseline_inputs(
            baseline_mode=getattr(req, 'baseline_mode', None),
            ns_kg_ha=getattr(req, 'Ns', 100.0),
            r_product_kg_mu=getattr(req, 'R_product', None),
            fertilizer_type=getattr(req, 'fertilizer_type', 'urea'),
            nitrogen_percent=getattr(req, 'nitrogen_percent', None),
        )
        stac_fetch = fetch_stac_getter()
        try:
            stac_timeout = auto_stac_timeout_sec_getter() if callable(auto_stac_timeout_sec_getter) else None
            t0 = time.perf_counter()
            logger.info(
                '[AUTO_RX] STAC start task_id=%s date=%s~%s cloud<=%s crop=%s region=%s raw_aoi=%s',
                task_id,
                req.date_start,
                req.date_end,
                req.max_cloud_cover,
                strict_crop_type,
                strict_region_code,
                json.dumps(req.aoi_geojson, ensure_ascii=False),
            )

            stac_result = await _run_with_timeout(
                stac_timeout,
                stac_fetch,
                req.aoi_geojson,
                req.date_start,
                req.date_end,
                raw_tif_path,
                int(req.max_cloud_cover),
                req.target_fertilization_date,
                int(req.max_scene_age_days),
                float(req.qualitative_cloud_threshold),
                req.preferred_scene_id,
                strict_crop_type,
                int(req.DAT),
                task_id=task_id,
            )

            logger.info(
                '[AUTO_RX] STAC done task_id=%s elapsed=%.2fs local_tif=%s source_tif=%s scene=%s candidates=%s spatial=%s',
                task_id,
                time.perf_counter() - t0,
                stac_result.get('local_tif_path'),
                stac_result.get('source_imagery_tif_path'),
                _dict_or_empty(stac_result.get('scene_info')).get('id'),
                len(_list_or_empty(stac_result.get('candidate_scenes'))),
                json.dumps(_none_to(stac_result.get('source_imagery_spatial'), _none_to(stac_result.get('local_tif_spatial'), {})), ensure_ascii=False),
            )
        except asyncio.TimeoutError:
            return api_err(504, 'TIMEOUT', '自动检索超时，请缩小 AOI 或稍后重试。')

        requested_mode, scene_mode_decision = choose_rx_mode_from_scene(
            _dict_or_empty(stac_result.get('scene_info')),
            date_end=req.date_end,
            target_fertilization_date=req.target_fertilization_date,
            max_scene_age_days=req.max_scene_age_days,
            qualitative_cloud_threshold=float(req.qualitative_cloud_threshold),
        )
        selected_scene_id = str(_dict_or_empty(stac_result.get('scene_info')).get('id') or '')
        scene_month = scene_month_hint(_dict_or_empty(stac_result.get('scene_info')))
        source_imagery = _persist_auto_source_imagery(
            source_tif_path=_path_text(
                stac_result.get('source_original_tif_path')
                if stac_result.get('source_original_tif_path') is not None
                else (
                    stac_result.get('source_imagery_tif_path')
                    if stac_result.get('source_imagery_tif_path') is not None
                    else stac_result.get('local_tif_path')
                )
            ),
            rx_result={'output_file': rx_tif_path},
            output_rel=output_rel,
            download_url=download_url,
            logger=logger,
            output_dir_path=rx_output_dir,
        )
        analysis_cloud_masked = _persist_auto_aux_tif(
            source_tif_path=str(stac_result.get('analysis_cloud_masked_tif_path') or ''),
            rx_result={'output_file': rx_tif_path},
            output_rel=output_rel,
            download_url=download_url,
            output_name='analysis_cloud_masked.tif',
        )
        source_bands_value = stac_result.get('source_imagery_bands')
        source_imagery_bands = list(source_bands_value) if isinstance(source_bands_value, list) else ['red', 'rededge', 'nir']
        source_imagery_mode = str(_none_to(stac_result.get('source_imagery_mode'), 'algorithm_3band'))

        def _source_only_payload(error_code: str, error_message: str) -> dict[str, Any]:
            source_assets: dict[str, Any] = {}
            if source_imagery.get('source_imagery_url'):
                source_assets['source_imagery'] = {
                    'url': source_imagery.get('source_imagery_url') or '',
                    'zip_url': source_imagery.get('source_imagery_zip_url') or '',
                    'role': 'source_multiband_clip',
                    'bands': source_imagery_bands,
                    'mode': source_imagery_mode,
                    'kind': 'source_original_clip',
                }
            if analysis_cloud_masked.get('url'):
                source_assets['analysis_cloud_masked'] = {
                    'url': analysis_cloud_masked.get('url') or '',
                    'role': 'analysis_cloud_masked_clip',
                    'bands': source_imagery_bands,
                }
            source_mode_decision = dict(scene_mode_decision or {})
            source_mode_decision['final_mode'] = 'source_only'
            source_mode_decision['mode'] = 'source_only'
            source_mode_decision.setdefault('reasons', [])
            if isinstance(source_mode_decision['reasons'], list):
                source_mode_decision['reasons'] = list(source_mode_decision['reasons']) + ['prescription_generation_failed']
            return {
                'message': '原始卫星影像已下载，处方图未生成',
                'task_id': task_id,
                'selected_scene_id': selected_scene_id,
                'scene_metadata': _dict_or_empty(stac_result.get('scene_info')),
                'aoi_spatial': _dict_or_empty(stac_result.get('aoi_spatial')),
                'local_tif_spatial': _dict_or_empty(stac_result.get('local_tif_spatial')),
                'source_imagery_spatial': _dict_or_empty(stac_result.get('source_imagery_spatial')),
                'candidate_scenes': format_candidate_scenes_for_ui(
                    _list_or_empty(stac_result.get('candidate_scenes')),
                    selected_scene_id=selected_scene_id,
                ),
                'mode': 'source_only',
                'allow_quant': False,
                'prescription_status': 'failed',
                'prescription_failed': True,
                'prescription_error': {'code': error_code, 'message': error_message},
                'mode_decision': source_mode_decision,
                'decision': source_mode_decision,
                'quality_trace': build_quality_trace_payload(source_mode_decision),
                'actionable_explain': build_actionable_explain(source_mode_decision, []),
                'statistics': {},
                'nitrogen_statistics': {},
                'recommendation_summary': {},
                'recommendation_units': {},
                'baseline_source': baseline_info['baseline_source'],
                'input_ns_kg_ha': baseline_info['input_ns_kg_ha'],
                'effective_ns_kg_ha': baseline_info['effective_ns_kg_ha'],
                'effective_product_rate_kg_mu': baseline_info['effective_product_rate_kg_mu'],
                'execution_layer': {},
                'prescription_file': '',
                'prescription_url': '',
                'prescription_download_url': '',
                'prescription_zip_file': '',
                'prescription_zip_url': '',
                'preview_download_url': '',
                'render_download_url': '',
                'download_assets': source_assets,
                'source_imagery_file': source_imagery.get('source_imagery_file') or '',
                'source_imagery_url': source_imagery.get('source_imagery_url') or '',
                'source_imagery_zip_file': source_imagery.get('source_imagery_zip_file') or '',
                'source_imagery_zip_url': source_imagery.get('source_imagery_zip_url') or '',
                'source_imagery_name': source_imagery.get('source_imagery_name') or '',
                'source_original_file': source_imagery.get('source_imagery_file') or '',
                'source_original_url': source_imagery.get('source_imagery_url') or '',
                'analysis_cloud_masked_file': analysis_cloud_masked.get('file') or '',
                'analysis_cloud_masked_url': analysis_cloud_masked.get('url') or '',
                'source_imagery_bands': source_imagery_bands,
                'source_imagery_mode': source_imagery_mode,
            }

        try:
            rx_timeout = auto_rx_timeout_sec_getter() if callable(auto_rx_timeout_sec_getter) else None
            t1 = time.perf_counter()
            logger.info('[AUTO_RX] RX start task_id=%s tif=%s output=%s', task_id, stac_result.get('local_tif_path'), rx_tif_path)

            rx_result = await _run_with_timeout(
                rx_timeout,
                generate_prescription_service,
                stac_result['local_tif_path'],
                rx_tif_path,
                req.fertilizer_type,
                req.nitrogen_percent,
                int(req.DAT),
                float(baseline_info['effective_product_rate_kg_mu']),
                float(baseline_info['effective_ns_kg_ha']),
                requested_mode,
                req.aoi_geojson,
                None,
                scene_month,
                strict_crop_type,
                scene_mode_decision,
                region_code=strict_region_code,
                task_id=task_id,
                scene_id=selected_scene_id,
                baseline_source=baseline_info['baseline_source'],
                dose_control_mode=getattr(req, 'dose_control_mode', 'AUTO'),
                min_rate_kg_per_mu=getattr(req, 'min_rate_kg_per_mu', None),
                max_rate_kg_per_mu=getattr(req, 'max_rate_kg_per_mu', None),
            )

            logger.info(
                '[AUTO_RX] RX done task_id=%s elapsed=%.2fs output=%s mode=%s',
                task_id,
                time.perf_counter() - t1,
                rx_result.get('output_file'),
                rx_result.get('mode'),
            )
        except asyncio.TimeoutError:
            if source_imagery.get('source_imagery_url'):
                logger.warning(
                    '[AUTO_RX] RX timeout but source imagery is available task_id=%s scene_id=%s source=%s',
                    task_id,
                    selected_scene_id,
                    source_imagery.get('source_imagery_file') or '',
                )
                return api_ok(
                    _json_safe(_source_only_payload('RX_TIMEOUT', '处方计算超时，已保留原始卫星影像供下载。')),
                    msg='原始卫星影像已下载，处方图未生成',
                )
            return api_err(504, 'TIMEOUT', '处方计算超时，请稍后重试。')
        except Exception as e:
            code, msg = parse_tagged_error(e)
            if source_imagery.get('source_imagery_url'):
                if hasattr(e, 'code'):
                    logger.warning(
                        '[AUTO_RX] RX failed but source imagery is available task_id=%s scene_id=%s code=%s msg=%s source=%s',
                        task_id,
                        selected_scene_id,
                        code,
                        msg,
                        source_imagery.get('source_imagery_file') or '',
                    )
                else:
                    logger.exception(
                        '[AUTO_RX] RX unexpected failure but source imagery is available task_id=%s scene_id=%s source=%s',
                        task_id,
                        selected_scene_id,
                        source_imagery.get('source_imagery_file') or '',
                    )
                    code = 'RX_INTERNAL_ERROR'
                    msg = f'处方图生成失败，已保留原始卫星影像供下载: {e}'
                return api_ok(
                    _json_safe(_source_only_payload(code, msg)),
                    msg='原始卫星影像已下载，处方图未生成',
                )
            raise

        source_imagery = _persist_auto_source_imagery(
            source_tif_path=_path_text(
                stac_result.get('source_original_tif_path')
                if stac_result.get('source_original_tif_path') is not None
                else (
                    stac_result.get('source_imagery_tif_path')
                    if stac_result.get('source_imagery_tif_path') is not None
                    else stac_result.get('local_tif_path')
                )
            ),
            rx_result=rx_result,
            output_rel=output_rel,
            download_url=download_url,
            logger=logger,
            output_dir_path=rx_output_dir,
        )
        analysis_cloud_masked = _persist_auto_aux_tif(
            source_tif_path=str(stac_result.get('analysis_cloud_masked_tif_path') or ''),
            rx_result=rx_result,
            output_rel=output_rel,
            download_url=download_url,
            output_name='analysis_cloud_masked.tif',
        )
        source_bands_value = stac_result.get('source_imagery_bands')
        source_imagery_bands = list(source_bands_value) if isinstance(source_bands_value, list) else ['red', 'rededge', 'nir']
        source_imagery_mode = str(_none_to(stac_result.get('source_imagery_mode'), 'algorithm_3band'))

        rel = output_rel(rx_result.get('output_file'))
        preview_rel = output_rel(rx_result.get('preview_file'))
        zip_rel = output_rel(rx_result.get('prescription_zip_path'))
        resolved_crop_type = _none_to(rx_result.get('crop_type'), strict_crop_type)
        mode_decision = merge_mode_decisions(scene_mode_decision, _dict_or_empty(rx_result.get('mode_decision')))
        candidate_scenes_ui = format_candidate_scenes_for_ui(
            _list_or_empty(stac_result.get('candidate_scenes')),
            selected_scene_id=selected_scene_id,
        )
        actionable_explain = build_actionable_explain(mode_decision, candidate_scenes_ui)
        push_mode_resolved = normalize_push_mode(req.push_mode)
        drone_sn_val = str(req.drone_sn or '').strip()
        qr_code_base64 = ''
        download_task_url = ''
        push_message = ''

        if push_mode_resolved == 'dji_cloud':
            if not drone_sn_val:
                return api_err(400, 'PARAM_INVALID', '云端推送必须填写无人机编号 drone_sn。')
            return api_err(400, 'SATELLITE_CLOUD_DISPATCH_UNAVAILABLE', 'Cloud/machinery dispatch is not integrated. Use local download.')
        else:
            zip_abs = str(rx_result.get('prescription_zip_path') or '').strip()
            if zip_abs and os.path.isfile(zip_abs):
                qr_task_id = register_task_download(zip_abs)
                download_task_url = f"{external_base_url(request)}/download_task/{qr_task_id}"
            elif rel:
                download_task_url = f"{external_base_url(request)}{download_url(rel)}"
            if download_task_url:
                qr_code_base64 = f'data:image/png;base64,{generate_qr_base64(download_task_url)}'
                push_message = '结果已生成，可扫码本地下载。'

        final_mode = str(mode_decision.get('final_mode', rx_result.get('mode', requested_mode))).strip().lower()
        exec_url = download_url(rel)
        preview_url = download_url(preview_rel) if preview_rel else exec_url
        render_url = exec_url if final_mode == 'qualitative' else preview_url
        download_assets = build_download_assets(
            execution_url=exec_url,
            preview_url=preview_url,
            render_url=render_url,
            package_url=download_url(zip_rel),
            mode=final_mode,
        )
        if source_imagery.get('source_imagery_url'):
            download_assets['source_imagery'] = {
                'url': source_imagery.get('source_imagery_url') or '',
                'zip_url': source_imagery.get('source_imagery_zip_url') or '',
                'role': 'source_multiband_clip',
                'bands': source_imagery_bands,
                'mode': source_imagery_mode,
                'kind': 'source_original_clip',
            }
        if analysis_cloud_masked.get('url'):
            download_assets['analysis_cloud_masked'] = {
                'url': analysis_cloud_masked.get('url') or '',
                'role': 'analysis_cloud_masked_clip',
                'bands': source_imagery_bands,
            }
        render_rel_for_tiles = rel if final_mode == 'qualitative' else (preview_rel or rel)
        if render_rel_for_tiles:
            render_rel_encoded = quote(str(render_rel_for_tiles).strip().lstrip('/'), safe='')
            download_assets['render_tiles'] = {
                'role': 'map_render_tiles',
                'meta_url': f'/api/rx-render-tiles/meta?render_rel={render_rel_encoded}',
                'tile_url_template': f'/api/rx-render-tiles/{{z}}/{{x}}/{{y}}.png?render_rel={render_rel_encoded}',
            }

        response_payload = {
            'message': '智能检索与处方生成成功',
            'task_id': task_id,
            'selected_scene_id': selected_scene_id,
            'scene_metadata': _dict_or_empty(stac_result.get('scene_info')),
            'aoi_spatial': _dict_or_empty(stac_result.get('aoi_spatial')),
            'local_tif_spatial': _dict_or_empty(stac_result.get('local_tif_spatial')),
            'source_imagery_spatial': _dict_or_empty(stac_result.get('source_imagery_spatial')),
            'candidate_scenes': candidate_scenes_ui,
            'mode_decision': mode_decision,
            'decision': mode_decision,
            'quality_trace': build_quality_trace_payload(mode_decision),
            'actionable_explain': actionable_explain,
            'mode': final_mode,
            'allow_quant': _bool_or_default(rx_result.get('allow_quant'), True),
            'crop_type': resolved_crop_type,
            'statistics': _none_to(rx_result.get('statistics'), {}),
            'dose_control_mode': _none_to(rx_result.get('dose_control_mode'), 'AUTO'),
            'dose_control': _none_to(rx_result.get('dose_control'), {}),
            'nitrogen_statistics': _none_to(rx_result.get('nitrogen_statistics'), {}),
            'recommendation_summary': _none_to(rx_result.get('recommendation_summary'), {}),
            'recommendation_units': _none_to(rx_result.get('recommendation_units'), {}),
            'baseline_source': baseline_info['baseline_source'],
            'input_ns_kg_ha': baseline_info['input_ns_kg_ha'],
            'effective_ns_kg_ha': baseline_info['effective_ns_kg_ha'],
            'effective_product_rate_kg_mu': baseline_info['effective_product_rate_kg_mu'],
            'crop_strategy': _none_to(rx_result.get('crop_strategy'), ''),
            'primary_index_policy': _none_to(rx_result.get('primary_index_policy'), {}),
            'agronomy_config_version': rx_result.get('agronomy_config_version'),
            'agronomy_threshold_snapshot': _none_to(rx_result.get('agronomy_threshold_snapshot'), {}),
            'crop_calibration': _none_to(rx_result.get('crop_calibration'), {}),
            'region_code': _none_to(rx_result.get('region_code'), _dict_or_empty(rx_result.get('agronomy_threshold_snapshot')).get('region_code')),
            'prescription_semantics': _none_to(rx_result.get('prescription_semantics'), {}),
            'diagnosis_layer': _none_to(rx_result.get('diagnosis_layer'), {}),
            'execution_layer': normalize_execution_layer_payload(_dict_or_empty(rx_result.get('execution_layer')), resolved_crop_type),
            'prescription_file': rel,
            'prescription_url': download_url(rel),
            'prescription_download_url': download_url(rel),
            'prescription_zip_file': zip_rel,
            'prescription_zip_url': download_url(zip_rel),
            'source_imagery_file': source_imagery.get('source_imagery_file') or '',
            'source_imagery_url': source_imagery.get('source_imagery_url') or '',
            'source_imagery_zip_file': source_imagery.get('source_imagery_zip_file') or '',
            'source_imagery_zip_url': source_imagery.get('source_imagery_zip_url') or '',
            'source_imagery_name': source_imagery.get('source_imagery_name') or '',
            'source_original_file': source_imagery.get('source_imagery_file') or '',
            'source_original_url': source_imagery.get('source_imagery_url') or '',
            'analysis_cloud_masked_file': analysis_cloud_masked.get('file') or '',
            'analysis_cloud_masked_url': analysis_cloud_masked.get('url') or '',
            'source_imagery_bands': source_imagery_bands,
            'source_imagery_mode': source_imagery_mode,
            'preview_download_url': preview_url,
            'render_download_url': render_url,
            'download_assets': download_assets,
            'index_type': rx_result.get('index_type', 'NDRE'),
            'push_mode': push_mode_resolved,
            'drone_sn': drone_sn_val,
            'push_message': push_message,
            'download_task_url': download_task_url,
            'qr_code_base64': qr_code_base64,
        }
        logger.info(
            '[AUTO_RX] result paths task_id=%s scene_id=%s result_path=%s preview_path=%s zip_path=%s source_path=%s analysis_path=%s db_result_path=not_applicable_sync_response',
            task_id,
            selected_scene_id,
            rx_result.get('output_file'),
            rx_result.get('preview_file'),
            rx_result.get('prescription_zip_path'),
            source_imagery.get('source_imagery_file') or '',
            analysis_cloud_masked.get('file') or '',
        )
        return api_ok(_json_safe(response_payload), msg='智能检索与处方生成成功')
    except Exception as e:
        code, msg = parse_tagged_error(e)
        if hasattr(e, 'code') or (isinstance(e, ValueError) and str(e).strip().startswith('[')):
            logger.warning('auto rx bad request: code=%s msg=%s', code, msg)
            return api_err(_http_status_for_error_code(code), code, msg)
        logger.exception(
            'AUTO_RX unexpected failure task_id=%s scene_id=%s',
            task_id,
            selected_scene_id,
        )
        return api_err(500, 'INTERNAL_ERROR', f'自动化链路运行失败: {e}')
    finally:
        try:
            if os.path.exists(raw_tif_path):
                os.remove(raw_tif_path)
        except Exception:
            pass
        try:
            source_tmp_path = os.path.splitext(raw_tif_path)[0] + '_source_clip.tif'
            if os.path.exists(source_tmp_path):
                os.remove(source_tmp_path)
        except Exception:
            pass


def register_rx_routes(app: Any, deps: dict[str, Any]) -> None:
    """Register RX-related routes extracted from web_app."""

    internal_tag = deps['internal_tag']
    ext_tag = deps['ext_tag']
    mvp_tag = deps['mvp_tag']
    logger = deps['logger']

    api_ok = deps['api_ok']
    api_err = deps['api_err']
    parse_tagged_error = deps['parse_tagged_error']
    prescription_error_cls = deps['prescription_error_cls']

    tmp_root_getter = deps['tmp_root_getter']
    output_base_getter = deps['output_base_getter']
    run_in_threadpool = deps['run_in_threadpool']
    run_threadpool_with_timeout = deps['run_threadpool_with_timeout']
    upload_rx_timeout_sec_getter = deps['upload_rx_timeout_sec_getter']
    save_as_cog = deps['save_as_cog']
    render_cog_tile_png = deps['render_cog_tile_png']
    bounds_to_wgs84 = deps['bounds_to_wgs84']
    estimate_preview_zoom_range = deps['estimate_preview_zoom_range']

    fetch_stac_getter = deps['fetch_stac_getter']
    generate_prescription_service = deps['generate_prescription_service']
    dual_channel_engine = deps['dual_channel_engine']

    normalize_crop_type = deps['normalize_crop_type']
    normalize_push_mode = deps['normalize_push_mode']
    to_float_or_none = deps['to_float_or_none']

    output_rel = deps['output_rel']
    download_url = deps['download_url']
    register_task_download = deps['register_task_download']
    external_base_url = deps['external_base_url']
    generate_qr_base64 = deps['generate_qr_base64']
    rx_download_url_from_path = deps['rx_download_url_from_path']

    normalize_execution_layer_payload = deps['normalize_execution_layer_payload']
    build_download_assets = deps['build_download_assets']
    build_quality_trace_payload = deps['build_quality_trace_payload']
    build_actionable_explain = deps['build_actionable_explain']

    choose_rx_mode_from_scene = deps['choose_rx_mode_from_scene']
    scene_month_hint = deps['scene_month_hint']
    merge_mode_decisions = deps['merge_mode_decisions']
    format_candidate_scenes_for_ui = deps['format_candidate_scenes_for_ui']

    save_upload_file_async = deps['save_upload_file_async']
    aoi_stage_dir = deps['aoi_stage_dir']
    parse_band_mapping_json = deps['parse_band_mapping_json']
    resolve_red_re_nir_mapping = deps['resolve_red_re_nir_mapping']

    gen_rx_auto_req_model = deps['gen_rx_auto_req_model']

    def _extract_render_rel(render_rel: str | None = None, render_url_like: str | None = None) -> str:
        raw = str(render_rel or '').strip()
        if not raw:
            raw = str(render_url_like or '').strip()
        if not raw:
            return ''

        if raw.startswith('http://') or raw.startswith('https://'):
            raw = str(urlparse(raw).path or '')
        if raw.startswith('/download/'):
            raw = raw[len('/download/'):]
        elif raw.startswith('download/'):
            raw = raw[len('download/'):]
        raw = unquote(raw).lstrip('/').strip()
        return raw

    def _resolve_render_abs_path(render_rel: str) -> str:
        rel = str(render_rel or '').strip().lstrip('/').replace('\\', '/')
        if not rel:
            raise ValueError('render_rel 不能为空。')
        base = os.path.realpath(str(output_base_getter()))
        target = os.path.realpath(os.path.join(base, rel))
        if not target.startswith(base + os.sep):
            raise ValueError('render_rel 越界。')
        if not os.path.isfile(target):
            raise FileNotFoundError('渲染源文件不存在。')
        return target

    def _ensure_render_cog(render_rel: str) -> dict[str, Any]:
        tif_path = _resolve_render_abs_path(render_rel)
        tif_dir = os.path.dirname(tif_path)
        tif_stem = os.path.splitext(os.path.basename(tif_path))[0]
        cache_dir = os.path.join(tif_dir, '_tile_cache')
        cog_path = os.path.join(cache_dir, f'{tif_stem}.cog.tif')
        os.makedirs(cache_dir, exist_ok=True)

        tif_mtime = os.path.getmtime(tif_path)
        cog_missing_or_stale = (not os.path.isfile(cog_path)) or (os.path.getmtime(cog_path) < tif_mtime)
        if cog_missing_or_stale:
            save_as_cog(tif_path, cog_path)

        import rasterio

        with rasterio.open(cog_path) as src:
            bounds_wgs84 = bounds_to_wgs84(src.bounds, src.crs)
            min_zoom, max_zoom = estimate_preview_zoom_range(bounds_wgs84, int(src.width), int(src.height))
            return {
                'render_rel': render_rel,
                'cog_path': cog_path,
                'bounds': bounds_wgs84,
                'min_zoom': int(min_zoom),
                'max_zoom': int(max_zoom),
            }

    def _build_render_tiles_asset(render_rel: str) -> dict[str, str]:
        rel = str(render_rel or '').strip().lstrip('/').replace('\\', '/')
        if not rel:
            return {}
        encoded = quote(rel, safe='')
        return {
            'role': 'map_render_tiles',
            'meta_url': f'/api/rx-render-tiles/meta?render_rel={encoded}',
            'tile_url_template': f'/api/rx-render-tiles/{{z}}/{{x}}/{{y}}.png?render_rel={encoded}',
        }

    def _tile_cache_max_age_sec() -> int:
        raw = str(os.environ.get('RX_TILE_CACHE_MAX_AGE_SEC', '300')).strip()
        try:
            return max(0, int(float(raw)))
        except Exception:
            return 300

    def _build_tile_etag(cog_path: str, z: int, x: int, y: int) -> str:
        st = os.stat(cog_path)
        seed = f'{cog_path}|{int(st.st_mtime)}|{int(st.st_size)}|{int(z)}|{int(x)}|{int(y)}'
        digest = hashlib.md5(seed.encode('utf-8')).hexdigest()
        return f'"{digest}"'

    @app.get(
        '/api/rx-download/{filename}',
        tags=[internal_tag],
        summary='按文件名下载临时结果',
        description='按临时目录文件名下载结果，通常用于旧链路返回的下载地址。',
    )
    async def api_rx_download(filename: str):
        tmp_root_str = str(tmp_root_getter())
        safe_name = os.path.basename(str(filename or '').strip())
        if not safe_name or safe_name != filename or any(x in safe_name for x in ('..', '/', '\\', ':')):
            raise HTTPException(status_code=400, detail='invalid filename')
        target = os.path.realpath(os.path.join(tmp_root_str, safe_name))
        base = os.path.realpath(tmp_root_str)
        if not target.startswith(base + os.sep):
            raise HTTPException(status_code=403, detail='path traversal blocked')
        if not os.path.isfile(target):
            raise HTTPException(status_code=404, detail='file not found')
        logger.info('RX_DOWNLOAD task_id=- result_id=%s target=%s', safe_name, target)
        return FileResponse(target, filename=safe_name)

    @app.post(
        '/api/gen-rx-from-upload',
        tags=[ext_tag],
        summary='上传本地影像并按 AOI 生成处方图',
        description='扩展链路入口：手动上传影像并基于 AOI 裁剪后生成处方结果。\n\n适用时机：不走自动遥感检索、已有本地影像时调用。\n主要入参：file、clip_aoi_geojson、fertilizer_type、nitrogen_percent、DAT、Ns、R_product。\n关键返回字段：prescription_download_url、preview_download_url、prescription_zip_url、mode_decision。\n下一步：使用 /api/rx-download/{filename} 或 /download/{rel_path} 下载产物。',
    )
    async def api_gen_rx_from_upload(
        request: Request,
        file: UploadFile | None = File(None),
        file_id: str | None = Form(None),
        cloud_mask_image: UploadFile | None = File(None),
        qa_band: UploadFile | None = File(None),
        clip_aoi_geojson: str = Form(...),
        fertilizer_type: str = Form('urea'),
        nitrogen_percent: str | None = Form(None),
        band_mapping_json: str | None = Form(None),
        DAT: int = Form(30),
        crop_type: str = Form('rice'),
        baseline_mode: str = Form('nitrogen_target'),
        Ns: float = Form(100.0),
        R_product: float | None = Form(None),
        dose_control_mode: str = Form('AUTO'),
        min_rate_kg_per_mu: float | None = Form(None),
        max_rate_kg_per_mu: float | None = Form(None),
        push_mode: str = Form('local_qr'),
        drone_sn: str = Form(''),
        region_code: str | None = Form(None),
    ):
        """Channel A: local upload + user AOI clip + prescription generation."""
        uid = uuid.uuid4().hex
        safe_file_id = str(file_id or '').strip()
        tmp_root_str = str(tmp_root_getter())
        upload_path = ''
        upload_from_stage = False
        aux_mask_path = ''
        try:
            if str(push_mode).lower() == 'dji_cloud':
                return api_err(400, 'SATELLITE_CLOUD_DISPATCH_UNAVAILABLE', 'Cloud/machinery dispatch is not integrated. Use local download.')
            if safe_file_id:
                stage_dir = aoi_stage_dir(safe_file_id)
                meta_path = os.path.join(stage_dir, 'meta.json')
                if not os.path.isfile(meta_path):
                    return api_err(404, 'NOT_FOUND', 'file_id 不存在或已过期，请重新上传。')
                with open(meta_path, 'r', encoding='utf-8') as f:
                    stage_meta = json.load(f)
                staged_source = str(stage_meta.get('source_path') or '')
                if not staged_source or not os.path.isfile(staged_source):
                    return api_err(404, 'NOT_FOUND', 'file_id 对应原始影像不存在或已清理，请重新上传。')
                upload_path = staged_source
                upload_from_stage = True
            else:
                if file is None:
                    return api_err(400, 'PARAM_INVALID', '请上传 file，或先调用 /api/upload-preview-sr 获取 file_id。')
                safe_name = os.path.basename(file.filename or f'upload_{uid}.tif')
                upload_path = os.path.join(tmp_root_str, f'upload_{uid}_{safe_name}')
                await save_upload_file_async(file, upload_path)

            aux_upload = qa_band if qa_band is not None else cloud_mask_image
            if aux_upload is not None:
                aux_name = os.path.basename(aux_upload.filename or f'quality_mask_{uid}.tif')
                aux_mask_path = os.path.join(tmp_root_str, f'qualitymask_{uid}_{aux_name}')
                await save_upload_file_async(aux_upload, aux_mask_path)

            try:
                crop_json = json.loads(clip_aoi_geojson)
            except Exception:
                return api_err(400, 'AOI_GEOJSON_INVALID', 'AOI GeoJSON 解析失败，请检查上传参数。')

            strict_upload_crop_type = normalize_crop_type_strict(crop_type)
            strict_upload_region_code = normalize_region_code_strict(region_code)
            baseline_info = _resolve_baseline_inputs(
                baseline_mode=baseline_mode,
                ns_kg_ha=Ns,
                r_product_kg_mu=R_product,
                fertilizer_type=fertilizer_type,
                nitrogen_percent=to_float_or_none(nitrogen_percent),
            )
            manual_mapping = parse_band_mapping_json(band_mapping_json)
            band_mapping = resolve_red_re_nir_mapping(upload_path, manual_mapping=manual_mapping)

            result = await run_threadpool_with_timeout(
                int(upload_rx_timeout_sec_getter()),
                dual_channel_engine.process_and_generate_prescription,
                raw_tif_path=upload_path,
                output_prefix=f'RX_upload_{uid}',
                crop_geojson=crop_json,
                band_mapping=band_mapping,
                fertilizer_type=fertilizer_type,
                nitrogen_percent=to_float_or_none(nitrogen_percent),
                dat=int(DAT),
                crop_type=strict_upload_crop_type,
                product_dose_kg_mu=float(baseline_info['effective_product_rate_kg_mu']),
                quality_mask_path=(aux_mask_path or None),
                region_code=strict_upload_region_code,
                dose_control_mode=dose_control_mode,
                min_rate_kg_per_mu=min_rate_kg_per_mu,
                max_rate_kg_per_mu=max_rate_kg_per_mu,
            )
            cloud_urls = dict(((result.get('cloud_outputs') or {}).get('urls') or {}))
            tif_url = cloud_urls.get('prescription_tif_url') or rx_download_url_from_path(result.get('prescription_tif_path'))
            preview_url = cloud_urls.get('preview_tif_url') or rx_download_url_from_path(result.get('preview_tif_path')) or tif_url
            zip_url = cloud_urls.get('prescription_zip_url') or rx_download_url_from_path(result.get('prescription_zip_path'))
            push_mode_resolved = normalize_push_mode(push_mode)
            drone_sn_val = str(drone_sn or '').strip()
            qr_code_base64 = ''
            download_task_url = ''
            push_message = ''

            if push_mode_resolved == 'dji_cloud':
                if not drone_sn_val:
                    return api_err(400, 'PARAM_INVALID', '云端推送必须填写无人机编号 drone_sn。')
                return api_err(400, 'SATELLITE_CLOUD_DISPATCH_UNAVAILABLE', 'Cloud/machinery dispatch is not integrated. Use local download.')
            else:
                zip_abs = str(result.get('prescription_zip_path') or '').strip()
                if zip_url and str(zip_url).startswith('http'):
                    download_task_url = str(zip_url)
                elif zip_abs and os.path.isfile(zip_abs):
                    qr_task_id = register_task_download(zip_abs)
                    download_task_url = f"{external_base_url(request)}/download_task/{qr_task_id}"
                else:
                    fallback_rel = tif_url if isinstance(tif_url, str) else rx_download_url_from_path(result.get('prescription_tif_path'))
                    if fallback_rel:
                        if str(fallback_rel).startswith('http'):
                            download_task_url = str(fallback_rel)
                        else:
                            download_task_url = f"{external_base_url(request)}{fallback_rel}"
                if download_task_url:
                    qr_code_base64 = f"data:image/png;base64,{generate_qr_base64(download_task_url)}"
                    push_message = '结果已生成，可扫码本地下载。'

            resolved_crop_type = result.get('crop_type', strict_upload_crop_type)
            mode_decision = result.get('mode_decision') or {
                'requested_mode': 'quantitative',
                'final_mode': result.get('mode', 'quantitative'),
                'reason_source': 'engine',
                'reasons': [],
                'confidence': 'medium',
                'mode': result.get('mode', 'quantitative'),
            }
            final_mode = str(mode_decision.get('final_mode', result.get('mode', 'quantitative'))).strip().lower()
            render_url = tif_url if final_mode == 'qualitative' else preview_url
            download_assets = build_download_assets(
                execution_url=tif_url,
                preview_url=preview_url,
                render_url=render_url,
                package_url=zip_url,
                mode=final_mode,
            )
            rel_execution = output_rel(result.get('prescription_tif_path'))
            rel_preview = output_rel(result.get('preview_tif_path'))
            render_rel_for_tiles = rel_execution if final_mode == 'qualitative' else (rel_preview or rel_execution)
            render_tiles_asset = _build_render_tiles_asset(render_rel_for_tiles)
            if render_tiles_asset:
                download_assets['render_tiles'] = render_tiles_asset
            return {
                'message': '本地影像计算完成 (已根据 AOI 裁剪)',
                'source_provenance': {'source_mode': 'UPLOAD', 'file_id': safe_file_id or None, 'band_mapping': band_mapping},
                'statistics': result.get('statistics') or {},
                'dose_control_mode': result.get('dose_control_mode', 'AUTO'),
                'dose_control': result.get('dose_control') or {},
                'nitrogen_statistics': result.get('nitrogen_statistics') or {},
                'recommendation_summary': result.get('recommendation_summary') or {},
                'recommendation_units': result.get('recommendation_units') or {},
                'crop_strategy': result.get('crop_strategy') or '',
                'primary_index_policy': result.get('primary_index_policy') or {},
                'agronomy_config_version': result.get('agronomy_config_version'),
                'agronomy_threshold_snapshot': result.get('agronomy_threshold_snapshot') or {},
                'crop_calibration': result.get('crop_calibration') or {},
                'region_code': result.get('region_code') or (result.get('agronomy_threshold_snapshot') or {}).get('region_code'),
                'prescription_semantics': result.get('prescription_semantics') or {},
                'legend_config': result.get('legend_config') or {},
                'diagnosis_layer': result.get('diagnosis_layer') or {},
                'execution_layer': normalize_execution_layer_payload(result.get('execution_layer') or {}, resolved_crop_type),
                'prescription_tif_name': os.path.basename(result.get('prescription_tif_path') or ''),
                'prescription_download_url': tif_url,
                'preview_download_url': preview_url,
                'render_download_url': render_url,
                'prescription_zip_url': zip_url,
                'download_assets': download_assets,
                'cloud_outputs': result.get('cloud_outputs') or {},
                'fertilizer_type': result.get('fertilizer_type'),
                'nitrogen_percent': result.get('nitrogen_percent'),
                'mode': result.get('mode', 'quantitative'),
                'allow_quant': result.get('allow_quant', True),
                'crop_type': resolved_crop_type,
                'mode_decision': mode_decision,
                'quality_trace': build_quality_trace_payload(mode_decision),
                'actionable_explain': build_actionable_explain(mode_decision, []),
                'dat': result.get('dat'),
                'baseline_source': baseline_info['baseline_source'],
                'input_ns_kg_ha': baseline_info['input_ns_kg_ha'],
                'effective_ns_kg_ha': baseline_info['effective_ns_kg_ha'],
                'effective_product_rate_kg_mu': baseline_info['effective_product_rate_kg_mu'],
                'product_dose_kg_mu': result.get('product_dose_kg_mu'),
                'push_mode': push_mode_resolved,
                'drone_sn': drone_sn_val,
                'push_message': push_message,
                'download_task_url': download_task_url,
                'qr_code_base64': qr_code_base64,
            }
        except HTTPException:
            raise
        except prescription_error_cls as e:
            code, msg = parse_tagged_error(e)
            logger.warning('upload rx bad request: code=%s msg=%s', code, msg)
            return api_err(400, code, msg)
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            logger.warning('upload rx bad request: code=%s msg=%s', code, msg)
            return api_err(400, code, msg)
        except asyncio.TimeoutError:
            return api_err(
                504,
                'TIMEOUT',
                f'本地影像处方计算超时（>{int(upload_rx_timeout_sec_getter())}s），请缩小 AOI 或稍后重试。',
            )
        except Exception as e:
            return api_err(500, 'INTERNAL_ERROR', f'本地影像处方计算失败: {e}')
        finally:
            try:
                if upload_path and (not upload_from_stage) and os.path.exists(upload_path):
                    os.remove(upload_path)
            except Exception:
                pass
            try:
                if aux_mask_path and os.path.exists(aux_mask_path):
                    os.remove(aux_mask_path)
            except Exception:
                pass

    @app.post(
        '/api/gen-rx-from-auto',
        tags=[mvp_tag],
        summary='自动拉取 Sentinel-2 并生成处方图',
        description='自动链路主入口：根据 AOI 与时间窗口检索 Sentinel-2 影像，裁剪后生成施肥处方结果。\n\n适用时机：无需手动上传影像，希望系统自动选景并产出处方图时调用。\n主要入参：aoi_geojson、date_start、date_end、max_cloud_cover，以及 DAT / fertilizer_type / nitrogen_percent / R_product。\n关键返回字段：prescription_download_url、preview_download_url、prescription_zip_url、mode_decision（模式决策说明）。\n下一步：拿到下载 URL 后调用 /download/{rel_path} 或 /api/rx-download/{filename} 下载文件。',
    )
    async def api_gen_rx_from_auto(req: gen_rx_auto_req_model, request: Request):
        return await run_gen_rx_from_auto(req, request, deps)

    @app.get(
        '/api/rx-render-tiles/meta',
        tags=[internal_tag],
        summary='获取处方图瓦片元数据',
        description='根据处方图路径返回瓦片模板、边界与缩放级别。',
    )
    async def api_get_rx_render_tiles_meta(
        request: Request,
        render_rel: str | None = Query(default=None),
        render_url: str | None = Query(default=None),
    ):
        try:
            resolved_rel = _extract_render_rel(render_rel=render_rel, render_url_like=render_url)
            if not resolved_rel:
                return api_err(400, 'PARAM_INVALID', 'render_rel 或 render_url 不能为空。')
            meta = await run_in_threadpool(_ensure_render_cog, resolved_rel)
            encoded = quote(str(meta.get('render_rel') or ''), safe='')
            return api_ok(
                {
                    'render_rel': meta.get('render_rel'),
                    'tile_url_template': f"{external_base_url(request)}/api/rx-render-tiles/{{z}}/{{x}}/{{y}}.png?render_rel={encoded}",
                    'bounds': meta.get('bounds') or [],
                    'min_zoom': int(meta.get('min_zoom') or 0),
                    'max_zoom': int(meta.get('max_zoom') or 18),
                }
            )
        except FileNotFoundError:
            return api_err(404, 'NOT_FOUND', '渲染源文件不存在。')
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)
        except Exception as e:
            logger.warning('rx render tile meta failed: rel=%s err=%s', render_rel, e)
            return api_err(500, 'INTERNAL_ERROR', f'处方瓦片元数据生成失败: {e}')

    @app.get(
        '/api/rx-render-tiles/{z}/{x}/{y}.png',
        tags=[internal_tag],
        summary='获取处方图瓦片',
        description='按 z/x/y 返回处方图 PNG 瓦片。',
    )
    async def api_get_rx_render_tile(
        request: Request,
        z: int,
        x: int,
        y: int,
        render_rel: str | None = Query(default=None),
        render_url: str | None = Query(default=None),
    ):
        try:
            resolved_rel = _extract_render_rel(render_rel=render_rel, render_url_like=render_url)
            if not resolved_rel:
                return api_err(400, 'PARAM_INVALID', 'render_rel 或 render_url 不能为空。')
            meta = await run_in_threadpool(_ensure_render_cog, resolved_rel)
            cog_path = str(meta.get('cog_path') or '')
            if not cog_path or not os.path.isfile(cog_path):
                return api_err(404, 'NOT_FOUND', '瓦片缓存文件不存在。')

            etag = _build_tile_etag(cog_path, int(z), int(x), int(y))
            inm = str(request.headers.get('if-none-match') or '').strip()
            cache_control = f'public, max-age={_tile_cache_max_age_sec()}'
            if inm and inm == etag:
                return Response(status_code=304, headers={'ETag': etag, 'Cache-Control': cache_control})

            png_bytes = await run_in_threadpool(render_cog_tile_png, cog_path, int(z), int(x), int(y), 256)
            return Response(content=png_bytes, media_type='image/png', headers={'ETag': etag, 'Cache-Control': cache_control})
        except FileNotFoundError:
            return api_err(404, 'NOT_FOUND', '渲染源文件不存在。')
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)
        except Exception as e:
            logger.warning('rx render tile failed: rel=%s z/x/y=%s/%s/%s err=%s', render_rel, z, x, y, e)
            return api_err(500, 'INTERNAL_ERROR', f'处方瓦片渲染失败: {e}')

