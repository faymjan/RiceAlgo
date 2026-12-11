from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np

from config import PrescriptionError


def legacy_parse_band_order_to_mapping(order_text: str | None) -> dict[str, int] | None:
    raw = str(order_text or '').strip()
    if not raw or raw.upper() == 'AUTO':
        return None
    parts = [x.strip().upper() for x in raw.split(',') if str(x).strip()]
    if not parts:
        return None
    required = {'R': 'red', 'RE': 'rededge', 'NIR': 'nir'}
    mapping: dict[str, int] = {}
    for tag, key in required.items():
        if tag not in parts:
            raise PrescriptionError('BAND_IDENTIFY_FAILED', f'band_order 缺少必要波段标识: {tag}')
        mapping[key] = int(parts.index(tag) + 1)
    return mapping


def legacy_compat_payload_from_service(
    service_result: dict[str, Any],
    out_dir: str,
    out_dir_name: str,
    output_url_prefix: str,
    *,
    legacy_band_order_raw: str,
    legacy_band_mapping_resolved: dict[str, int] | None,
) -> dict[str, Any]:
    output_file = str(service_result.get('output_file') or '').strip()
    preview_file = str(service_result.get('preview_file') or '').strip() or None
    zip_path = str(service_result.get('prescription_zip_path') or '').strip() or None
    stats = dict(service_result.get('statistics') or {})
    stats['legacy_compat_mode'] = 'engine_delegate'
    stats['nitrogen_statistics'] = dict(service_result.get('nitrogen_statistics') or {})
    stats['recommendation_summary'] = dict(service_result.get('recommendation_summary') or {})
    stats['recommendation_units'] = dict(service_result.get('recommendation_units') or {})
    stats['mode_decision'] = dict(service_result.get('mode_decision') or {})
    stats['legacy_band_order_raw'] = str(legacy_band_order_raw or '').strip()
    stats['legacy_band_mapping_resolved'] = dict(legacy_band_mapping_resolved or {})
    stats['output_dir'] = out_dir
    stats['output_dir_name'] = out_dir_name
    stats['output_url_prefix'] = output_url_prefix
    outputs: list[dict[str, str]] = []
    if output_file:
        outputs.append({'name': 'fertilizer_f_tif', 'path': output_file, 'rel_path': os.path.basename(output_file), 'url': f"{output_url_prefix}{os.path.basename(output_file)}"})
    if preview_file:
        outputs.append({'name': 'preview_tif', 'path': preview_file, 'rel_path': os.path.basename(preview_file), 'url': f"{output_url_prefix}{os.path.basename(preview_file)}"})
    if zip_path:
        outputs.append({'name': 'prescription_zip', 'path': zip_path, 'rel_path': os.path.basename(zip_path), 'url': f"{output_url_prefix}{os.path.basename(zip_path)}"})
    return {
        'output_dir': out_dir,
        'output_dir_abs': out_dir,
        'output_dir_name': out_dir_name,
        'output_url_prefix': output_url_prefix,
        'outputs': outputs,
        'fertilizer_n_tif': output_file or None,
        'fertilizer_f_tif': output_file or None,
        'shapefile': None,
        'colored_tif': preview_file,
        'metadata': None,
        'level_raster_uint8': None,
        'stats': stats,
        'fertilizer_plan': dict(service_result.get('recommendation_summary') or {}),
        'zip_bundles': ({'prescription': zip_path} if zip_path else {}),
        'zip_urls': dict(((service_result.get('cloud_outputs') or {}).get('urls') or {})),
        'output_file': output_file or None,
        'preview_file': preview_file,
        'prescription_zip_path': zip_path,
        'warning': 'legacy_compat_delegated_to_engine',
    }


def delegate_legacy_prescription_to_unified_kernel(
    *,
    multi_band_path: str,
    output_root: str,
    fertilizer_type: str,
    nitrogen_percent: float | None,
    Ns: float,
    DAT: int,
    band_order: str,
    default_rate: float | None,
    progress_cb,
    make_output_dir_fn,
    generate_prescription_service_fn,
) -> dict[str, Any]:
    progress_cb(2, '兼容入口已切换至统一内核，准备委托 PrescriptionEngine...', 0)
    output_root_abs = os.path.realpath(os.path.abspath(os.path.expanduser(output_root)))
    out_dir, out_dir_name, output_url_prefix = make_output_dir_fn(base=Path(output_root_abs))
    output_tif = os.path.join(out_dir, 'fertilizer_prescription_f_mu.tif')
    band_mapping = legacy_parse_band_order_to_mapping(band_order)
    service_result = generate_prescription_service_fn(
        input_tif=str(multi_band_path),
        output_tif=output_tif,
        fertilizer_type=str(fertilizer_type),
        nitrogen_percent=nitrogen_percent,
        dat=int(DAT),
        product_dose_kg_mu=(float(default_rate) if default_rate is not None else None),
        ns_kg_ha=float(Ns),
        output_mode='quantitative',
        crop_geojson=None,
        band_mapping=band_mapping,
        scene_month_hint=None,
        crop_type='rice',
        quality_decision=None,
    )
    progress_cb(90, '统一内核计算完成，正在返回兼容结果...', 0)
    return legacy_compat_payload_from_service(
        service_result,
        out_dir=out_dir,
        out_dir_name=out_dir_name,
        output_url_prefix=output_url_prefix,
        legacy_band_order_raw=str(band_order or ''),
        legacy_band_mapping_resolved=dict(band_mapping or {}),
    )


def read_latest_fertilizer_plan(output_root: str) -> Dict[str, Any]:
    root = output_root or 'resources/outputs'
    if not os.path.isdir(root):
        return {
            'has_plan': False,
            'output_dir': None,
            'metadata_path': None,
            'stats': None,
            'fertilizer_plan': None,
        }
    candidates: List[Tuple[float, str]] = []
    for name in os.listdir(root):
        full = os.path.join(root, name)
        if os.path.isdir(full):
            try:
                mtime = os.path.getmtime(full)
            except OSError:
                continue
            candidates.append((mtime, full))
    if not candidates:
        return {
            'has_plan': False,
            'output_dir': None,
            'metadata_path': None,
            'stats': None,
            'fertilizer_plan': None,
        }
    candidates.sort(key=lambda x: x[0], reverse=True)
    latest_dir = candidates[0][1]
    meta_path = os.path.join(latest_dir, 'metadata.json')
    if not os.path.exists(meta_path):
        return {
            'has_plan': False,
            'output_dir': latest_dir,
            'metadata_path': None,
            'stats': None,
            'fertilizer_plan': None,
        }
    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            stats = json.load(f)
    except Exception:
        stats = None
    if isinstance(stats, dict):
        plan = stats.get('fertilizer_plan')
    else:
        plan = None
    return {
        'has_plan': bool(plan),
        'output_dir': latest_dir,
        'metadata_path': meta_path,
        'stats': stats,
        'fertilizer_plan': plan,
    }


def standard_response(code: int, message: str, data: dict | None) -> dict:
    return {
        'code': int(code),
        'message': message,
        'data': data or {},
    }


def standard_health_status(ndre_mean: float | None) -> str:
    if ndre_mean is None or not np.isfinite(ndre_mean):
        return '未知'
    if ndre_mean < 0.15:
        return '重度缺氮'
    if ndre_mean < 0.25:
        return '轻度缺氮'
    return '健康'


def standard_data_payload(
    *,
    health_status: str,
    recommended_amount: float | None,
    confidence_score: float | None,
    raw_features: dict | None,
) -> dict:
    return {
        'health_status': health_status,
        'recommended_amount': round(float(recommended_amount), 2) if recommended_amount is not None else 0.0,
        'confidence_score': confidence_score,
        'raw_features': raw_features or {},
    }

