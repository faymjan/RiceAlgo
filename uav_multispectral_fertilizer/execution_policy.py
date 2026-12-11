"""Stage-safe execution policy for the legacy UAV prescription runtime.

This module intentionally contains only unit conversion, bounded mean
conservation, and zone-mean quantization.  The rice stage table remains owned
by ``satellite_fertilizer/agronomy_config.py`` and is loaded directly so the UAV
service does not create a second agronomy configuration.
"""

from __future__ import annotations

import importlib.util
import os
import tempfile
import threading
from contextvars import ContextVar, Token
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
from algorithm_runtime.bounded_raster import exact_quantiles_disk_backed
from dji_prescription_contract import (
    jin_per_mu_to_kg_per_mu as _contract_jin_per_mu_to_kg_per_mu,
    kg_per_ha_to_kg_per_mu as _contract_kg_per_ha_to_kg_per_mu,
    kg_per_mu_to_jin_per_mu as _contract_kg_per_mu_to_jin_per_mu,
    kg_per_mu_to_kg_per_ha as _contract_kg_per_mu_to_kg_per_ha,
)


KG_HA_PER_KG_MU = 15.0
JIN_PER_KG = 2.0
KG_PER_JIN = 1.0 / JIN_PER_KG
KG_HA_PER_JIN_MU = KG_PER_JIN * KG_HA_PER_KG_MU
DOSE_CONTROL_AUTO = 'AUTO'
# Compatibility symbol: callers may still import the old name, but the
# canonical public/result value is AUTO.
DOSE_CONTROL_AUTO_STAGE = DOSE_CONTROL_AUTO
DOSE_CONTROL_USER_RANGE = 'USER_RANGE'
_AGRONOMY_MODULE: ModuleType | None = None
_AGRONOMY_LOCK = threading.Lock()
_BOUNDED_WORKSPACE: ContextVar[str | None] = ContextVar('m3m_policy_workspace', default=None)


def set_bounded_workspace(path: str | None) -> Token:
    return _BOUNDED_WORKSPACE.set(path)


def reset_bounded_workspace(token: Token) -> None:
    _BOUNDED_WORKSPACE.reset(token)


def _tiles(shape: tuple[int, int], edge: int = 512):
    for row0 in range(0, shape[0], edge):
        for col0 in range(0, shape[1], edge):
            yield slice(row0, min(shape[0], row0 + edge)), slice(col0, min(shape[1], col0 + edge))


def _disk_array(name: str, shape: tuple[int, int], dtype=np.float32) -> np.memmap:
    workspace = _BOUNDED_WORKSPACE.get()
    if workspace is None:
        raise RuntimeError('M3M bounded execution-policy workspace is not active')
    fd, path = tempfile.mkstemp(prefix=f'{name}_', suffix=f'.{np.dtype(dtype).name}', dir=workspace)
    os.close(fd)
    return np.memmap(path, mode='w+', dtype=dtype, shape=shape)


def _is_disk_mode(*arrays: np.ndarray) -> bool:
    return _BOUNDED_WORKSPACE.get() is not None and any(isinstance(value, np.memmap) for value in arrays)


def _disk_summary(
    values: np.ndarray,
    valid_mask: np.ndarray,
    *,
    scale: float = 1.0,
    offset: float = 0.0,
) -> dict[str, float | int | None]:
    count = 0
    total = 0.0
    minimum = float('inf')
    maximum = float('-inf')
    for rows, cols in _tiles(values.shape):
        block = np.asarray(values[rows, cols], dtype=np.float32)
        valid = np.asarray(valid_mask[rows, cols], dtype=bool) & np.isfinite(block)
        selected = block[valid].astype(np.float64) * float(scale) + float(offset)
        if selected.size:
            count += int(selected.size)
            total += float(np.sum(selected, dtype=np.float64))
            minimum = min(minimum, float(np.min(selected)))
            maximum = max(maximum, float(np.max(selected)))
    if not count:
        return {'count': 0, 'min': None, 'p05': None, 'p25': None, 'mean': None, 'p50': None, 'p75': None, 'p95': None, 'max': None}
    quantiles = exact_quantiles_disk_backed(
        values,
        [0.05, 0.25, 0.5, 0.75, 0.95],
        workspace=_BOUNDED_WORKSPACE.get(),
        valid_mask=valid_mask,
    )
    quantiles = quantiles * float(scale) + float(offset)
    return {
        'count': count,
        'min': minimum,
        'p05': float(quantiles[0]),
        'p25': float(quantiles[1]),
        'mean': total / count,
        'p50': float(quantiles[2]),
        'p75': float(quantiles[3]),
        'p95': float(quantiles[4]),
        'max': maximum,
    }


class DoseControlValidationError(ValueError):
    """Invalid public dose-control input suitable for a PARAM_INVALID response."""

    code = 'PARAM_INVALID'


def _finite_float(value: Any, field_name: str) -> float:
    if value is None or isinstance(value, (bool, np.bool_)):
        raise DoseControlValidationError(f'{field_name} 必须是有限数值')
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise DoseControlValidationError(f'{field_name} 必须是有限数值') from exc
    if not np.isfinite(parsed):
        raise DoseControlValidationError(f'{field_name} 必须是有限数值')
    return parsed


def jin_mu_to_kg_mu(value: Any) -> float:
    """Convert jin of product per mu to kg of product per mu."""
    return _contract_jin_per_mu_to_kg_per_mu(_finite_float(value, 'jin_per_mu'))


def kg_mu_to_jin_mu(value: Any) -> float:
    """Convert kg of product per mu to jin of product per mu."""
    return _contract_kg_per_mu_to_jin_per_mu(_finite_float(value, 'kg_per_mu'))


def kg_mu_to_kg_ha(value: Any) -> float:
    """Convert canonical kg of product per mu to internal kg product/ha."""
    return _contract_kg_per_mu_to_kg_per_ha(_finite_float(value, 'kg_per_mu'))


def jin_mu_to_kg_ha(value: Any) -> float:
    """Convert jin of product per mu to kg of product per hectare."""
    return kg_mu_to_kg_ha(jin_mu_to_kg_mu(value))


def kg_ha_to_kg_mu(value: Any) -> float:
    """Convert kg of product per hectare to kg of product per mu."""
    return _contract_kg_per_ha_to_kg_per_mu(_finite_float(value, 'kg_per_ha'))


def kg_ha_to_jin_mu(value: Any) -> float:
    """Convert kg of product per hectare to jin of product per mu."""
    return kg_mu_to_jin_mu(kg_ha_to_kg_mu(value))


def convert_dji_machine_values_to_kg_mu(
    values_kg_ha: np.ndarray,
    *,
    nodata: float = -9999.0,
) -> np.ndarray:
    """Adapt an internal execution matrix to the DJI ``kg product/mu`` contract.

    Internal prescription values remain ``kg product/ha``.  Only finite,
    non-nodata pixels are converted for the machine-export boundary; every
    background or non-finite pixel is emitted as the requested nodata value.
    The float32 output is ready for the machine GeoTIFF without altering shape
    or the valid-pixel mask.
    """
    nodata_value = _finite_float(nodata, 'nodata')
    if _is_disk_mode(values_kg_ha):
        source = values_kg_ha
        machine = _disk_array('m3m_dji_values', source.shape)
        factor = np.float32(kg_ha_to_kg_mu(1.0))
        for rows, cols in _tiles(source.shape):
            block = np.asarray(source[rows, cols], dtype=np.float32)
            valid = np.isfinite(block) & (block != np.float32(nodata_value))
            output = np.full(block.shape, np.float32(nodata_value), dtype=np.float32)
            output[valid] = block[valid] * factor
            machine[rows, cols] = output
        machine.flush()
        return machine
    source = np.asarray(values_kg_ha)
    source_float = source.astype(np.float64, copy=False)
    valid = np.isfinite(source_float) & (source_float != nodata_value)

    machine = np.full(source.shape, np.float32(nodata_value), dtype=np.float32)
    # Reuse the public scalar helper as the single conversion fact source.
    kg_ha_to_kg_mu_factor = kg_ha_to_kg_mu(1.0)
    machine[valid] = (
        source_float[valid] * kg_ha_to_kg_mu_factor
    ).astype(np.float32)
    return machine


def normalize_dose_control_mode(mode: Any = None) -> str:
    """Normalize the optional API mode; AUTO_STAGE remains a deprecated alias."""
    if mode is None:
        return DOSE_CONTROL_AUTO_STAGE
    normalized = str(mode).strip().upper()
    if not normalized:
        return DOSE_CONTROL_AUTO_STAGE
    if normalized == 'AUTO_STAGE':
        normalized = DOSE_CONTROL_AUTO_STAGE
    if normalized not in {DOSE_CONTROL_AUTO_STAGE, DOSE_CONTROL_USER_RANGE}:
        raise DoseControlValidationError(
            'dose_control_mode 必须为 AUTO 或 USER_RANGE'
        )
    return normalized


def resolve_dose_control_request(
    mode: Any = None,
    min_rate_kg_per_mu: Any = None,
    max_rate_kg_per_mu: Any = None,
    dose_min_kg_per_mu: Any = None,
    dose_max_kg_per_mu: Any = None,
    dose_min_jin_mu: Any = None,
    dose_max_jin_mu: Any = None,
) -> dict[str, Any]:
    """Validate and normalize dose-control input into the execution unit.

    AUTO_STAGE deliberately ignores stale min/max form values.  USER_RANGE is
    the only mode that parses and validates them.
    """
    normalized_mode = normalize_dose_control_mode(mode)
    if normalized_mode == DOSE_CONTROL_AUTO_STAGE:
        return {
            'mode': DOSE_CONTROL_AUTO_STAGE,
            'requested': None,
            'unit': 'kg/mu',
            'rate_semantics': 'fertilizer_product',
        }

    has_canonical_kg = min_rate_kg_per_mu is not None or max_rate_kg_per_mu is not None
    has_kg = dose_min_kg_per_mu is not None or dose_max_kg_per_mu is not None
    has_jin = dose_min_jin_mu is not None or dose_max_jin_mu is not None
    if has_canonical_kg and (min_rate_kg_per_mu is None or max_rate_kg_per_mu is None):
        raise DoseControlValidationError('USER_RANGE 必须同时提供 min_rate_kg_per_mu 和 max_rate_kg_per_mu')
    if has_kg and (dose_min_kg_per_mu is None or dose_max_kg_per_mu is None):
        raise DoseControlValidationError('USER_RANGE 必须同时提供 min_kg_per_mu 和 max_kg_per_mu')
    if has_jin and (dose_min_jin_mu is None or dose_max_jin_mu is None):
        raise DoseControlValidationError('旧版 USER_RANGE 必须同时提供 dose_min_jin_mu 和 dose_max_jin_mu')
    if not has_canonical_kg and not has_kg and not has_jin:
        raise DoseControlValidationError('USER_RANGE 必须提供最低和最高商品肥施用量（公斤/亩）')

    if has_canonical_kg:
        minimum_kg_mu = _finite_float(min_rate_kg_per_mu, 'min_rate_kg_per_mu')
        maximum_kg_mu = _finite_float(max_rate_kg_per_mu, 'max_rate_kg_per_mu')
    elif has_kg:
        minimum_kg_mu = _finite_float(dose_min_kg_per_mu, 'min_kg_per_mu')
        maximum_kg_mu = _finite_float(dose_max_kg_per_mu, 'max_kg_per_mu')
    else:
        minimum_kg_mu = jin_mu_to_kg_mu(dose_min_jin_mu)
        maximum_kg_mu = jin_mu_to_kg_mu(dose_max_jin_mu)

    if has_canonical_kg and has_kg:
        alias_min_kg_mu = _finite_float(dose_min_kg_per_mu, 'min_kg_per_mu')
        alias_max_kg_mu = _finite_float(dose_max_kg_per_mu, 'max_kg_per_mu')
        if not (
            np.isclose(minimum_kg_mu, alias_min_kg_mu, rtol=0.0, atol=1e-6)
            and np.isclose(maximum_kg_mu, alias_max_kg_mu, rtol=0.0, atol=1e-6)
        ):
            raise DoseControlValidationError('canonical 与 deprecated kg/mu USER_RANGE 输入冲突')

    legacy_min_jin = _finite_float(dose_min_jin_mu, 'dose_min_jin_mu') if has_jin else None
    legacy_max_jin = _finite_float(dose_max_jin_mu, 'dose_max_jin_mu') if has_jin else None
    if (has_canonical_kg or has_kg) and has_jin:
        legacy_min_kg_mu = jin_mu_to_kg_mu(legacy_min_jin)
        legacy_max_kg_mu = jin_mu_to_kg_mu(legacy_max_jin)
        if not (
            np.isclose(minimum_kg_mu, legacy_min_kg_mu, rtol=0.0, atol=1e-6)
            and np.isclose(maximum_kg_mu, legacy_max_kg_mu, rtol=0.0, atol=1e-6)
        ):
            raise DoseControlValidationError('kg/mu 与 deprecated jin/mu USER_RANGE 输入冲突')

    if minimum_kg_mu < 0.0 or maximum_kg_mu < 0.0:
        raise DoseControlValidationError(
            'USER_RANGE 的最低和最高商品肥施用量不能为负数'
        )
    if minimum_kg_mu > maximum_kg_mu:
        raise DoseControlValidationError(
            'USER_RANGE 的最低商品肥施用量不能大于最高施用量'
        )

    return {
        'mode': DOSE_CONTROL_USER_RANGE,
        'unit': 'kg/mu',
        'rate_semantics': 'fertilizer_product',
        'requested': {
            'min_kg_mu': minimum_kg_mu,
            'max_kg_mu': maximum_kg_mu,
            'min_rate_kg_per_mu': minimum_kg_mu,
            'max_rate_kg_per_mu': maximum_kg_mu,
            'min_kg_ha': kg_mu_to_kg_ha(minimum_kg_mu),
            'max_kg_ha': kg_mu_to_kg_ha(maximum_kg_mu),
            'min_jin_mu': kg_mu_to_jin_mu(minimum_kg_mu),
            'max_jin_mu': kg_mu_to_jin_mu(maximum_kg_mu),
            'legacy_jin_per_mu_input_used': bool(has_jin and not has_canonical_kg and not has_kg),
        },
    }


def _load_agronomy_module() -> ModuleType:
    global _AGRONOMY_MODULE
    if _AGRONOMY_MODULE is not None:
        return _AGRONOMY_MODULE
    with _AGRONOMY_LOCK:
        if _AGRONOMY_MODULE is not None:
            return _AGRONOMY_MODULE
        path = Path(__file__).resolve().parents[1] / 'satellite_fertilizer' / 'agronomy_config.py'
        spec = importlib.util.spec_from_file_location('_rice_shared_agronomy_config', path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f'无法加载正式农学配置: {path}')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _AGRONOMY_MODULE = module
        return module


def get_rice_agronomy_snapshot(dat: int) -> dict[str, Any]:
    module = _load_agronomy_module()
    return dict(module.get_agronomy_config_snapshot(int(dat), crop_type='rice'))


def product_baseline(ns_kg_ha: float, nitrogen_fraction: float) -> dict[str, float]:
    ns = float(ns_kg_ha)
    fraction = float(nitrogen_fraction)
    if not np.isfinite(ns) or ns <= 0.0:
        raise ValueError('Ns 必须为大于0的 kg N/ha 数值')
    if not np.isfinite(fraction) or fraction <= 0.0 or fraction > 1.0:
        raise ValueError('nitrogen_fraction 必须为 (0, 1] 的比例值')
    product_kg_ha = ns / fraction
    product_kg_mu = product_kg_ha / KG_HA_PER_KG_MU
    return {
        'n_target_kg_ha': ns,
        'nitrogen_fraction': fraction,
        'baseline_product_kg_ha': product_kg_ha,
        'baseline_product_kg_mu': product_kg_mu,
        'baseline_product_jin_mu': product_kg_mu * JIN_PER_KG,
    }


def summarize_values(values: np.ndarray, valid_mask: np.ndarray) -> dict[str, float | int | None]:
    if _is_disk_mode(values, valid_mask):
        return _disk_summary(values, valid_mask)
    arr = np.asarray(values, dtype=np.float32)
    valid = np.asarray(valid_mask, dtype=bool) & np.isfinite(arr)
    vals = arr[valid]
    if vals.size == 0:
        return {
            'count': 0, 'min': None, 'p05': None, 'p25': None,
            'mean': None, 'p50': None, 'p75': None, 'p95': None, 'max': None,
        }
    p05, p25, p50, p75, p95 = np.percentile(vals, [5, 25, 50, 75, 95])
    return {
        'count': int(vals.size),
        'min': float(np.min(vals)),
        'p05': float(p05),
        'p25': float(p25),
        'mean': float(np.mean(vals)),
        'p50': float(p50),
        'p75': float(p75),
        'p95': float(p95),
        'max': float(np.max(vals)),
    }


def _summaries_in_product_units(
    values_kg_ha: np.ndarray,
    valid_mask: np.ndarray,
) -> dict[str, dict[str, float | int | None]]:
    if _is_disk_mode(values_kg_ha, valid_mask):
        return {
            'kg_ha': _disk_summary(values_kg_ha, valid_mask),
            'kg_mu': _disk_summary(values_kg_ha, valid_mask, scale=1.0 / KG_HA_PER_KG_MU),
            'jin_mu': _disk_summary(values_kg_ha, valid_mask, scale=1.0 / KG_HA_PER_JIN_MU),
        }
    values = np.asarray(values_kg_ha, dtype=np.float32)
    return {
        'kg_ha': summarize_values(values, valid_mask),
        'kg_mu': summarize_values(values / KG_HA_PER_KG_MU, valid_mask),
        'jin_mu': summarize_values(values / KG_HA_PER_JIN_MU, valid_mask),
    }


def apply_dose_control(
    auto_continuous: np.ndarray,
    valid_mask: np.ndarray,
    *,
    mode: Any = None,
    min_rate_kg_per_mu: Any = None,
    max_rate_kg_per_mu: Any = None,
    dose_min_kg_per_mu: Any = None,
    dose_max_kg_per_mu: Any = None,
    dose_min_jin_mu: Any = None,
    dose_max_jin_mu: Any = None,
    epsilon: float = 1e-6,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Apply AUTO_STAGE identity or USER_RANGE monotonic dose control.

    USER_RANGE maps the actual valid AUTO_STAGE continuous min/max onto the
    requested product-dose interval.  It does not classify pixels, alter a
    zone map, or restore the AUTO_STAGE baseline mean.
    """
    request = resolve_dose_control_request(
        mode,
        min_rate_kg_per_mu=min_rate_kg_per_mu,
        max_rate_kg_per_mu=max_rate_kg_per_mu,
        dose_min_kg_per_mu=dose_min_kg_per_mu,
        dose_max_kg_per_mu=dose_max_kg_per_mu,
        dose_min_jin_mu=dose_min_jin_mu,
        dose_max_jin_mu=dose_max_jin_mu,
    )
    if _is_disk_mode(auto_continuous, valid_mask):
        arr = auto_continuous
        mask = valid_mask
        source_summary = _disk_summary(arr, mask)
        if not source_summary['count']:
            raise ValueError('dose control 没有有效像元')
        source_min = float(source_summary['min'])
        source_max = float(source_summary['max'])
        source_units = _summaries_in_product_units(arr, mask)
        controlled = _disk_array('m3m_dose_controlled', arr.shape)
        if request['mode'] == DOSE_CONTROL_AUTO_STAGE:
            for rows, cols in _tiles(arr.shape):
                controlled[rows, cols] = np.asarray(arr[rows, cols], dtype=np.float32)
            mapping = {
                'method': 'AUTO_STAGE_IDENTITY',
                'source_min_kg_ha': source_min,
                'source_max_kg_ha': source_max,
                'fallback': None,
            }
            controlled_units = source_units
            guard_applied = False
        else:
            epsilon_value = _finite_float(epsilon, 'epsilon')
            if epsilon_value < 0.0:
                raise ValueError('epsilon 不能为负数')
            requested = request['requested']
            destination_min = float(requested['min_kg_ha'])
            destination_max = float(requested['max_kg_ha'])
            source_span = source_max - source_min
            lower32 = np.float32(destination_min)
            if float(lower32) < destination_min:
                lower32 = np.nextafter(lower32, np.float32(np.inf))
            upper32 = np.float32(destination_max)
            if float(upper32) > destination_max:
                upper32 = np.nextafter(upper32, np.float32(-np.inf))
            for rows, cols in _tiles(arr.shape):
                block = np.asarray(arr[rows, cols], dtype=np.float32)
                valid = np.asarray(mask[rows, cols], dtype=bool) & np.isfinite(block)
                output = np.full(block.shape, np.nan, dtype=np.float32)
                if source_span <= epsilon_value:
                    output[valid] = np.float32((destination_min + destination_max) / 2.0)
                else:
                    mapped = destination_min + np.clip(
                        (block[valid].astype(np.float64) - source_min) / source_span, 0.0, 1.0
                    ) * (destination_max - destination_min)
                    output[valid] = np.clip(mapped.astype(np.float32), lower32, upper32)
                controlled[rows, cols] = output
            fallback = 'CONSTANT_AUTO_PRESCRIPTION' if source_span <= epsilon_value else None
            mapping = {
                'method': 'MONOTONIC_AUTO_RANGE_TO_USER_RANGE',
                'source_min_kg_ha': source_min,
                'source_max_kg_ha': source_max,
                'source_min_jin_mu': kg_ha_to_jin_mu(source_min),
                'source_max_jin_mu': kg_ha_to_jin_mu(source_max),
                'epsilon_kg_ha': epsilon_value,
                'fallback': fallback,
            }
            controlled_units = _summaries_in_product_units(controlled, mask)
            guard_applied = False
        controlled.flush()
        trace = {
            **request,
            'mapping': mapping,
            'auto_continuous': source_units,
            'controlled_continuous': controlled_units,
            'actual_execution': {
                'min_kg_per_mu': controlled_units['kg_mu']['min'],
                'mean_kg_per_mu': controlled_units['kg_mu']['mean'],
                'max_kg_per_mu': controlled_units['kg_mu']['max'],
                'min_jin_mu': controlled_units['jin_mu']['min'],
                'mean_jin_mu': controlled_units['jin_mu']['mean'],
                'max_jin_mu': controlled_units['jin_mu']['max'],
            },
            'zone_map_preserved': True,
            'spatial_order_preserved': True,
            'guard_applied': guard_applied,
        }
        return controlled, trace

    arr = np.asarray(auto_continuous, dtype=np.float32)
    mask = np.asarray(valid_mask, dtype=bool)
    if arr.shape != mask.shape:
        raise ValueError('auto_continuous 与 valid_mask 形状必须一致')
    valid = mask & np.isfinite(arr)
    if not np.any(valid):
        raise ValueError('dose control 没有有效像元')

    source_values = arr[valid].astype(np.float64)
    source_min = float(np.min(source_values))
    source_max = float(np.max(source_values))
    source_units = _summaries_in_product_units(arr, valid)

    if request['mode'] == DOSE_CONTROL_AUTO_STAGE:
        controlled = arr.copy()
        trace = {
            **request,
            'mapping': {
                'method': 'AUTO_STAGE_IDENTITY',
                'source_min_kg_ha': source_min,
                'source_max_kg_ha': source_max,
                'fallback': None,
            },
            'auto_continuous': source_units,
            'controlled_continuous': source_units,
            'actual_execution': {
                'min_kg_per_mu': source_units['kg_mu']['min'],
                'mean_kg_per_mu': source_units['kg_mu']['mean'],
                'max_kg_per_mu': source_units['kg_mu']['max'],
                'min_jin_mu': source_units['jin_mu']['min'],
                'mean_jin_mu': source_units['jin_mu']['mean'],
                'max_jin_mu': source_units['jin_mu']['max'],
            },
            'zone_map_preserved': True,
            'spatial_order_preserved': True,
            'guard_applied': False,
        }
        return controlled, trace

    epsilon_value = _finite_float(epsilon, 'epsilon')
    if epsilon_value < 0.0:
        raise ValueError('epsilon 不能为负数')
    requested = request['requested']
    destination_min = float(requested['min_kg_ha'])
    destination_max = float(requested['max_kg_ha'])
    source_span = source_max - source_min

    if source_span <= epsilon_value:
        fallback = 'CONSTANT_AUTO_PRESCRIPTION'
        mapped_values = np.full(
            source_values.shape,
            (destination_min + destination_max) / 2.0,
            dtype=np.float64,
        )
    else:
        fallback = None
        normalized = np.clip(
            (source_values - source_min) / source_span,
            0.0,
            1.0,
        )
        mapped_values = destination_min + normalized * (
            destination_max - destination_min
        )

    tolerance = max(1e-9, abs(destination_max) * 1e-9)
    guard_applied = bool(
        np.any(mapped_values < destination_min - tolerance)
        or np.any(mapped_values > destination_max + tolerance)
    )
    mapped_values = np.clip(mapped_values, destination_min, destination_max)

    # Keep float32 output strictly inside the requested decimal bounds even
    # when converting an endpoint would otherwise round one ULP outwards.
    lower32 = np.float32(destination_min)
    if float(lower32) < destination_min:
        lower32 = np.nextafter(lower32, np.float32(np.inf))
    upper32 = np.float32(destination_max)
    if float(upper32) > destination_max:
        upper32 = np.nextafter(upper32, np.float32(-np.inf))
    controlled = np.full(arr.shape, np.nan, dtype=np.float32)
    controlled[valid] = np.clip(
        mapped_values.astype(np.float32),
        lower32,
        upper32,
    )
    controlled_units = _summaries_in_product_units(controlled, valid)

    trace = {
        **request,
        'mapping': {
            'method': 'MONOTONIC_AUTO_RANGE_TO_USER_RANGE',
            'source_min_kg_ha': source_min,
            'source_max_kg_ha': source_max,
            'source_min_jin_mu': kg_ha_to_jin_mu(source_min),
            'source_max_jin_mu': kg_ha_to_jin_mu(source_max),
            'epsilon_kg_ha': epsilon_value,
            'fallback': fallback,
        },
        'auto_continuous': source_units,
        'controlled_continuous': controlled_units,
        'actual_execution': {
            'min_kg_per_mu': controlled_units['kg_mu']['min'],
            'mean_kg_per_mu': controlled_units['kg_mu']['mean'],
            'max_kg_per_mu': controlled_units['kg_mu']['max'],
            'min_jin_mu': controlled_units['jin_mu']['min'],
            'mean_jin_mu': controlled_units['jin_mu']['mean'],
            'max_jin_mu': controlled_units['jin_mu']['max'],
        },
        'zone_map_preserved': True,
        'spatial_order_preserved': True,
        'guard_applied': guard_applied,
    }
    return controlled, trace


def restore_bounded_mean(
    values: np.ndarray,
    valid_mask: np.ndarray,
    *,
    lower: float,
    upper: float,
    target_mean: float,
    tolerance: float = 1e-6,
    max_iter: int = 32,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Restore a target mean without violating hard bounds or spatial order."""
    if not (np.isfinite(lower) and np.isfinite(upper) and lower <= target_mean <= upper):
        raise ValueError('mean conservation target 必须位于 execution bounds 内')
    if _is_disk_mode(values, valid_mask):
        arr = _disk_array('m3m_conserved', values.shape)
        valid_count = 0
        total = 0.0
        for rows, cols in _tiles(values.shape):
            block = np.asarray(values[rows, cols], dtype=np.float32)
            valid = np.asarray(valid_mask[rows, cols], dtype=bool) & np.isfinite(block)
            output = np.full(block.shape, np.nan, dtype=np.float32)
            output[valid] = np.clip(block[valid], float(lower), float(upper))
            arr[rows, cols] = output
            valid_count += int(np.count_nonzero(valid))
            total += float(np.sum(output[valid], dtype=np.float64))
        if not valid_count:
            raise ValueError('mean conservation 没有有效像元')
        before_mean = total / valid_count
        tol_abs = max(float(tolerance), abs(float(target_mean)) * float(tolerance))
        iterations = 0
        for iterations in range(1, max(1, int(max_iter)) + 1):
            total = 0.0
            active_count = 0
            residual_sign = 0
            for rows, cols in _tiles(arr.shape):
                block = np.asarray(arr[rows, cols], dtype=np.float32)
                valid = np.asarray(valid_mask[rows, cols], dtype=bool) & np.isfinite(block)
                total += float(np.sum(block[valid], dtype=np.float64))
            residual = float(target_mean) - total / valid_count
            if abs(residual) <= tol_abs:
                break
            residual_sign = 1 if residual > 0.0 else -1
            for rows, cols in _tiles(arr.shape):
                block = np.asarray(arr[rows, cols], dtype=np.float32)
                valid = np.asarray(valid_mask[rows, cols], dtype=bool) & np.isfinite(block)
                active = valid & ((block < float(upper) - 1e-12) if residual_sign > 0 else (block > float(lower) + 1e-12))
                active_count += int(np.count_nonzero(active))
            if not active_count:
                break
            share = abs(residual) * valid_count / active_count
            for rows, cols in _tiles(arr.shape):
                block = np.asarray(arr[rows, cols], dtype=np.float32)
                valid = np.asarray(valid_mask[rows, cols], dtype=bool) & np.isfinite(block)
                active = valid & ((block < float(upper) - 1e-12) if residual_sign > 0 else (block > float(lower) + 1e-12))
                if residual_sign > 0:
                    block[active] += np.minimum(float(upper) - block[active], share).astype(np.float32)
                else:
                    block[active] -= np.minimum(block[active] - float(lower), share).astype(np.float32)
                arr[rows, cols] = block
        after_summary = _disk_summary(arr, valid_mask)
        after_mean = float(after_summary['mean'])
        arr.flush()
        return arr, {
            'before_mean': before_mean,
            'after_mean': after_mean,
            'target_mean': float(target_mean),
            'absolute_error': float(after_mean - float(target_mean)),
            'relative_error': float((after_mean - float(target_mean)) / float(target_mean)),
            'iterations': int(iterations),
            'lower': float(lower),
            'upper': float(upper),
        }
    arr = np.asarray(values, dtype=np.float32).copy()
    valid = np.asarray(valid_mask, dtype=bool) & np.isfinite(arr)
    if not np.any(valid):
        raise ValueError('mean conservation 没有有效像元')

    vals = np.clip(arr[valid].astype(np.float64), float(lower), float(upper))
    before_mean = float(np.mean(vals))
    tol_abs = max(float(tolerance), abs(float(target_mean)) * float(tolerance))
    iterations = 0

    for iterations in range(1, max(1, int(max_iter)) + 1):
        residual = float(target_mean) - float(np.mean(vals))
        if abs(residual) <= tol_abs:
            break
        if residual > 0.0:
            capacity = float(upper) - vals
            active = capacity > 1e-12
            if not np.any(active):
                break
            share = residual * vals.size / int(np.count_nonzero(active))
            vals[active] += np.minimum(capacity[active], share)
        else:
            capacity = vals - float(lower)
            active = capacity > 1e-12
            if not np.any(active):
                break
            share = (-residual) * vals.size / int(np.count_nonzero(active))
            vals[active] -= np.minimum(capacity[active], share)

    vals = np.clip(vals, float(lower), float(upper))
    arr[valid] = vals.astype(np.float32)
    after_mean = float(np.mean(arr[valid], dtype=np.float64))
    return arr, {
        'before_mean': before_mean,
        'after_mean': after_mean,
        'target_mean': float(target_mean),
        'absolute_error': float(after_mean - float(target_mean)),
        'relative_error': float((after_mean - float(target_mean)) / float(target_mean)),
        'iterations': int(iterations),
        'lower': float(lower),
        'upper': float(upper),
    }


def apply_stage_execution_policy(
    adjustment_ratio: np.ndarray,
    valid_mask: np.ndarray,
    *,
    ns_kg_ha: float,
    nitrogen_fraction: float,
    dat: int,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Convert the legacy spatial signal into a bounded, conserved product rate."""
    baseline = product_baseline(ns_kg_ha, nitrogen_fraction)
    snapshot = get_rice_agronomy_snapshot(int(dat))
    stage_name = str(snapshot.get('stage_name') or '')
    stage_cfg = dict(snapshot.get('stage_params') or snapshot.get('effective') or {})
    l_clip = float(stage_cfg['L'])
    u_clip = float(stage_cfg['U'])
    base = float(baseline['baseline_product_kg_ha'])
    lower = base * l_clip
    upper = base * u_clip

    if _is_disk_mode(adjustment_ratio, valid_mask):
        signal = adjustment_ratio
        valid = valid_mask
        raw = _disk_array('m3m_stage_raw', signal.shape)
        for rows, cols in _tiles(signal.shape):
            block = np.asarray(signal[rows, cols], dtype=np.float32)
            block_valid = np.asarray(valid[rows, cols], dtype=bool) & np.isfinite(block)
            output = np.full(block.shape, np.nan, dtype=np.float32)
            output[block_valid] = base * (1.0 + block[block_valid])
            raw[rows, cols] = output
        continuous, conservation = restore_bounded_mean(
            raw, valid, lower=lower, upper=upper, target_mean=base
        )
        trace = {
            **baseline,
            'unit_contract': {
                'Ns': 'kg N/ha', 'nitrogen_fraction': 'ratio',
                'adjustment_ratio': 'dimensionless spatial response',
                'm_raw': 'dimensionless multiplier', 'n_matrix': 'kg N/ha',
                'product_rx_raw': 'kg product/ha', 'rx_continuous': 'kg product/ha',
                'rx_execution_quantized': 'kg product/ha',
                'internal_analysis_tiff': 'kg product/ha', 'dji_machine_tiff': 'kg product/mu',
                'dji_machine_conversion': 'kg product/ha divided by 15',
            },
            'stage_name': stage_name,
            'stage_cfg': stage_cfg,
            'execution_lower_kg_ha': lower,
            'execution_upper_kg_ha': upper,
            'adjustment_ratio_summary': _disk_summary(signal, valid),
            'm_raw_summary': _disk_summary(signal, valid, offset=1.0),
            'n_matrix_raw_summary_kg_n_ha': _disk_summary(raw, valid, scale=float(nitrogen_fraction)),
            'raw_product_summary_kg_ha': _disk_summary(raw, valid),
            'continuous_n_summary_kg_n_ha': _disk_summary(continuous, valid, scale=float(nitrogen_fraction)),
            'continuous_summary_kg_ha': _disk_summary(continuous, valid),
            'conservation': conservation,
        }
        return continuous, trace

    signal = np.asarray(adjustment_ratio, dtype=np.float32)
    valid = np.asarray(valid_mask, dtype=bool) & np.isfinite(signal)
    raw = np.full(signal.shape, np.nan, dtype=np.float32)
    raw[valid] = base * (1.0 + signal[valid])
    continuous, conservation = restore_bounded_mean(
        raw,
        valid,
        lower=lower,
        upper=upper,
        target_mean=base,
    )
    continuous[~valid] = np.nan

    trace = {
        **baseline,
        'unit_contract': {
            'Ns': 'kg N/ha',
            'nitrogen_fraction': 'ratio',
            'adjustment_ratio': 'dimensionless spatial response',
            'm_raw': 'dimensionless multiplier',
            'n_matrix': 'kg N/ha',
            'product_rx_raw': 'kg product/ha',
            'rx_continuous': 'kg product/ha',
            'rx_execution_quantized': 'kg product/ha',
            'internal_analysis_tiff': 'kg product/ha',
            'dji_machine_tiff': 'kg product/mu',
            'dji_machine_conversion': 'kg product/ha divided by 15',
        },
        'stage_name': stage_name,
        'stage_cfg': stage_cfg,
        'execution_lower_kg_ha': lower,
        'execution_upper_kg_ha': upper,
        'adjustment_ratio_summary': summarize_values(signal, valid),
        'm_raw_summary': summarize_values(1.0 + signal, valid),
        'n_matrix_raw_summary_kg_n_ha': summarize_values(raw * float(nitrogen_fraction), valid),
        'raw_product_summary_kg_ha': summarize_values(raw, valid),
        'continuous_n_summary_kg_n_ha': summarize_values(continuous * float(nitrogen_fraction), valid),
        'continuous_summary_kg_ha': summarize_values(continuous, valid),
        'conservation': conservation,
    }
    return continuous, trace


def finalize_stage_safe_continuous(
    values: np.ndarray,
    valid_mask: np.ndarray,
    trace: dict[str, Any],
) -> tuple[np.ndarray, dict[str, Any]]:
    """Re-close bounds and mean after smoothing."""
    if _is_disk_mode(values, valid_mask):
        final, conservation = restore_bounded_mean(
            values,
            valid_mask,
            lower=float(trace['execution_lower_kg_ha']),
            upper=float(trace['execution_upper_kg_ha']),
            target_mean=float(trace['baseline_product_kg_ha']),
        )
        return final, conservation
    valid = np.asarray(valid_mask, dtype=bool) & np.isfinite(values)
    final, conservation = restore_bounded_mean(
        values,
        valid,
        lower=float(trace['execution_lower_kg_ha']),
        upper=float(trace['execution_upper_kg_ha']),
        target_mean=float(trace['baseline_product_kg_ha']),
    )
    final[~valid] = np.nan
    return final, conservation


def derive_zone_mean_rates(
    continuous: np.ndarray,
    level_map: np.ndarray,
    valid_mask: np.ndarray,
    levels: int,
) -> tuple[list[float], np.ndarray]:
    """Quantize each zone to its continuous mean; this preserves field total."""
    if _is_disk_mode(continuous, level_map, valid_mask):
        totals = np.zeros(int(levels), dtype=np.float64)
        counts = np.zeros(int(levels), dtype=np.int64)
        total = 0.0
        total_count = 0
        for rows, cols in _tiles(continuous.shape):
            block = np.asarray(continuous[rows, cols], dtype=np.float32)
            zones = np.asarray(level_map[rows, cols])
            valid = np.asarray(valid_mask[rows, cols], dtype=bool) & np.isfinite(block)
            selected = block[valid]
            total += float(np.sum(selected, dtype=np.float64))
            total_count += int(selected.size)
            for zone_id in range(int(levels)):
                zone_values = block[valid & (zones == zone_id)]
                totals[zone_id] += np.sum(zone_values, dtype=np.float64)
                counts[zone_id] += zone_values.size
        fallback = total / total_count
        rates = [float(totals[zone] / counts[zone]) if counts[zone] else fallback for zone in range(int(levels))]
        quantized = _disk_array('m3m_quantized', continuous.shape)
        for rows, cols in _tiles(continuous.shape):
            block = np.asarray(continuous[rows, cols], dtype=np.float32)
            zones = np.asarray(level_map[rows, cols])
            valid = np.asarray(valid_mask[rows, cols], dtype=bool) & np.isfinite(block)
            output = np.full(block.shape, np.nan, dtype=np.float32)
            for zone_id, rate in enumerate(rates):
                output[valid & (zones == zone_id)] = np.float32(rate)
            output[valid & ~np.isfinite(output)] = np.float32(fallback)
            quantized[rows, cols] = output
        quantized.flush()
        return rates, quantized
    arr = np.asarray(continuous, dtype=np.float32)
    zones = np.asarray(level_map)
    valid = np.asarray(valid_mask, dtype=bool) & np.isfinite(arr)
    rates: list[float] = []
    quantized = np.full(arr.shape, np.nan, dtype=np.float32)
    fallback = float(np.mean(arr[valid], dtype=np.float64))
    for zone_id in range(int(levels)):
        zone_mask = valid & (zones == zone_id)
        rate = float(np.mean(arr[zone_mask], dtype=np.float64)) if np.any(zone_mask) else fallback
        rates.append(rate)
        quantized[zone_mask] = np.float32(rate)
    uncovered = valid & (~np.isfinite(quantized))
    quantized[uncovered] = np.float32(fallback)
    return rates, quantized


__all__ = [
    'DOSE_CONTROL_AUTO_STAGE',
    'DOSE_CONTROL_AUTO',
    'DOSE_CONTROL_USER_RANGE',
    'DoseControlValidationError',
    'apply_dose_control',
    'apply_stage_execution_policy',
    'derive_zone_mean_rates',
    'finalize_stage_safe_continuous',
    'get_rice_agronomy_snapshot',
    'convert_dji_machine_values_to_kg_mu',
    'jin_mu_to_kg_ha',
    'jin_mu_to_kg_mu',
    'kg_ha_to_kg_mu',
    'kg_ha_to_jin_mu',
    'kg_mu_to_kg_ha',
    'kg_mu_to_jin_mu',
    'normalize_dose_control_mode',
    'product_baseline',
    'resolve_dose_control_request',
    'set_bounded_workspace',
    'reset_bounded_workspace',
    'restore_bounded_mean',
    'summarize_values',
]
