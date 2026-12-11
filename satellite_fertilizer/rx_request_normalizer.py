from __future__ import annotations

import os
from typing import Any

from agronomy_config import normalize_crop_type

VALID_CROP_TYPES = {'rice', 'wheat'}
VALID_REGION_CODES = {'default', 'jiangsu', 'shanghai'}
VALID_OUTPUT_MODES = {'quantitative', 'qualitative'}
VALID_BASELINE_MODES = {'nitrogen_target', 'product_rate'}


def normalize_crop_type_strict(crop_type: Any, *, default: str = 'rice') -> str:
    key = str(crop_type if crop_type is not None else default).strip().lower() or default
    if key not in VALID_CROP_TYPES:
        raise ValueError(
            f"[CROP_TYPE_INVALID] crop_type 仅支持 {', '.join(sorted(VALID_CROP_TYPES))}，收到: {crop_type!r}"
        )
    return key


def normalize_region_code_strict(region_code: Any, *, default: str = 'default') -> str:
    key = str(region_code if region_code is not None else default).strip().lower() or default
    if key not in VALID_REGION_CODES:
        raise ValueError(
            f"[REGION_CODE_INVALID] region_code 仅支持 {', '.join(sorted(VALID_REGION_CODES))}，收到: {region_code!r}"
        )
    return key


def normalize_output_mode_strict(output_mode: Any, *, default: str = 'quantitative') -> str:
    key = str(output_mode if output_mode is not None else default).strip().lower() or default
    if key not in VALID_OUTPUT_MODES:
        raise ValueError(
            f"[OUTPUT_MODE_INVALID] output_mode 仅支持 {', '.join(sorted(VALID_OUTPUT_MODES))}，收到: {output_mode!r}"
        )
    return key


def normalize_baseline_mode_strict(baseline_mode: Any, *, default: str = 'nitrogen_target') -> str:
    key = str(baseline_mode if baseline_mode is not None else default).strip().lower() or default
    if key not in VALID_BASELINE_MODES:
        raise ValueError(
            f"[BASELINE_MODE_INVALID] baseline_mode 仅支持 {', '.join(sorted(VALID_BASELINE_MODES))}，收到: {baseline_mode!r}"
        )
    return key


def is_empty_like(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, tuple, dict, set)):
        return len(v) == 0
    return False


def validate_unsupported_legacy_params(params: dict[str, Any]) -> None:
    unsupported: list[str] = []
    if params.get('global_min') is not None:
        unsupported.append('global_min')
    if params.get('global_max') is not None:
        unsupported.append('global_max')
    if int(params.get('levels') or 3) != 3:
        unsupported.append('levels')
    if not is_empty_like(params.get('level_rates')):
        unsupported.append('level_rates')
    if str(params.get('classification_mode') or 'kmeans').strip().lower() not in ('', 'kmeans'):
        unsupported.append('classification_mode')
    if bool(params.get('generate_level_raster')):
        unsupported.append('generate_level_raster')
    if not is_empty_like(params.get('level_ranges')):
        unsupported.append('level_ranges')
    if bool(params.get('skip_classification')):
        unsupported.append('skip_classification')
    if unsupported:
        raise ValueError(
            '[LEGACY_PARAM_UNSUPPORTED] 统一处方内核不支持以下旧参数改写：' + ', '.join(sorted(set(unsupported)))
        )


def normalize_unified_rx_params(params: dict[str, Any], *, default_output_root: str) -> dict[str, Any]:
    src = dict(params or {})
    validate_unsupported_legacy_params(src)
    normalized: dict[str, Any] = {
        'output_root': os.path.realpath(os.path.abspath(str(src.get('output_root') or default_output_root))),
        'fertilizer_type': str(src.get('fertilizer_type') or 'urea').strip().lower() or 'urea',
        'nitrogen_percent': src.get('nitrogen_percent'),
        'Ns': float(src.get('Ns') or 100.0),
        'DAT': int(src.get('DAT') or src.get('dat') or 30),
        'crop_type': normalize_crop_type_strict(src.get('crop_type')),
        'baseline_mode': normalize_baseline_mode_strict(src.get('baseline_mode')),
        'R_product': None,
        'output_mode': normalize_output_mode_strict(src.get('output_mode')),
        'crop_geojson': src.get('crop_geojson'),
        'band_mapping': src.get('band_mapping'),
        'region_code': normalize_region_code_strict(src.get('region_code') if src.get('region_code') is not None else src.get('province')),
        'dose_control_mode': src.get('dose_control_mode', 'AUTO'),
        'min_rate_kg_per_mu': src.get('min_rate_kg_per_mu'),
        'max_rate_kg_per_mu': src.get('max_rate_kg_per_mu'),
        'min_rate_jin_per_mu': src.get('min_rate_jin_per_mu'),
        'max_rate_jin_per_mu': src.get('max_rate_jin_per_mu'),
    }
    r_product = src.get('R_product') if src.get('R_product') is not None else src.get('product_dose_kg_mu')
    if r_product is not None:
        normalized['R_product'] = float(r_product)
    return normalized

