"""Final fertilizer-product dose control shared by the RGB execution boundary.

The functions in this module operate only after the scientific prescription
and its spatial zones have been produced.  Values are canonical kg product/mu.
"""

from __future__ import annotations

from typing import Any

import numpy as np


DOSE_CONTROL_AUTO = "AUTO"
DOSE_CONTROL_USER_RANGE = "USER_RANGE"
USER_RANGE_POLICY = "MONOTONIC_FINAL_RATE_MAPPING"


class DoseControlValidationError(ValueError):
    code = "PARAM_INVALID"


def _finite(value: Any, name: str) -> float:
    if value is None or isinstance(value, (bool, np.bool_)):
        raise DoseControlValidationError(f"{name} 必须是有限数值")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise DoseControlValidationError(f"{name} 必须是有限数值") from exc
    if not np.isfinite(parsed):
        raise DoseControlValidationError(f"{name} 必须是有限数值")
    return parsed


def normalize_dose_control_mode(mode: Any = None) -> str:
    normalized = str(mode or DOSE_CONTROL_AUTO).strip().upper() or DOSE_CONTROL_AUTO
    if normalized == "AUTO_STAGE":  # deprecated compatibility input
        normalized = DOSE_CONTROL_AUTO
    if normalized not in {DOSE_CONTROL_AUTO, DOSE_CONTROL_USER_RANGE}:
        raise DoseControlValidationError("dose_control_mode 必须为 AUTO 或 USER_RANGE")
    return normalized


def _pair(minimum: Any, maximum: Any, min_name: str, max_name: str) -> tuple[float, float] | None:
    if minimum is None and maximum is None:
        return None
    if minimum is None or maximum is None:
        raise DoseControlValidationError(f"USER_RANGE 必须同时提供 {min_name} 和 {max_name}")
    return _finite(minimum, min_name), _finite(maximum, max_name)


def resolve_dose_control_request(
    mode: Any = None,
    *,
    min_rate_kg_per_mu: Any = None,
    max_rate_kg_per_mu: Any = None,
    min_kg_per_mu: Any = None,
    max_kg_per_mu: Any = None,
    dose_min_kg_per_mu: Any = None,
    dose_max_kg_per_mu: Any = None,
    min_rate_jin_per_mu: Any = None,
    max_rate_jin_per_mu: Any = None,
    dose_min_jin_mu: Any = None,
    dose_max_jin_mu: Any = None,
) -> dict[str, Any]:
    normalized_mode = normalize_dose_control_mode(mode)
    if normalized_mode == DOSE_CONTROL_AUTO:
        return {
            "mode": DOSE_CONTROL_AUTO,
            "requested": None,
            "unit": "kg/mu",
            "rate_semantics": "fertilizer_product",
        }

    kg_pairs = [
        _pair(min_rate_kg_per_mu, max_rate_kg_per_mu, "min_rate_kg_per_mu", "max_rate_kg_per_mu"),
        _pair(min_kg_per_mu, max_kg_per_mu, "min_kg_per_mu", "max_kg_per_mu"),
        _pair(dose_min_kg_per_mu, dose_max_kg_per_mu, "dose_min_kg_per_mu", "dose_max_kg_per_mu"),
    ]
    jin_pairs = [
        _pair(min_rate_jin_per_mu, max_rate_jin_per_mu, "min_rate_jin_per_mu", "max_rate_jin_per_mu"),
        _pair(dose_min_jin_mu, dose_max_jin_mu, "dose_min_jin_mu", "dose_max_jin_mu"),
    ]
    candidates: list[tuple[float, float, str]] = [
        (pair[0], pair[1], "kg/mu") for pair in kg_pairs if pair is not None
    ] + [
        (pair[0] * 0.5, pair[1] * 0.5, "jin/mu") for pair in jin_pairs if pair is not None
    ]
    if not candidates:
        raise DoseControlValidationError(
            "USER_RANGE 必须提供 min_rate_kg_per_mu 和 max_rate_kg_per_mu"
        )

    minimum, maximum, source_unit = candidates[0]
    for candidate_min, candidate_max, _ in candidates[1:]:
        if not (
            np.isclose(minimum, candidate_min, rtol=0.0, atol=1e-6)
            and np.isclose(maximum, candidate_max, rtol=0.0, atol=1e-6)
        ):
            raise DoseControlValidationError("kg/mu 与 deprecated jin/mu USER_RANGE 输入冲突")
    if minimum < 0.0 or maximum < 0.0:
        raise DoseControlValidationError("USER_RANGE 商品肥施用量不能为负数")
    if minimum > maximum:
        raise DoseControlValidationError("USER_RANGE 最低商品肥施用量不能大于最高施用量")

    return {
        "mode": DOSE_CONTROL_USER_RANGE,
        "requested": {
            "min_rate_kg_per_mu": minimum,
            "max_rate_kg_per_mu": maximum,
            "min_kg_mu": minimum,
            "max_kg_mu": maximum,
            "legacy_jin_per_mu_input_used": source_unit == "jin/mu" and not any(kg_pairs),
        },
        "unit": "kg/mu",
        "rate_semantics": "fertilizer_product",
    }


def _summary(values: np.ndarray) -> dict[str, float]:
    return {
        "min_rate_kg_per_mu": float(np.min(values)),
        "mean_rate_kg_per_mu": float(np.mean(values, dtype=np.float64)),
        "max_rate_kg_per_mu": float(np.max(values)),
    }


def apply_final_rate_mapping(
    auto_rates_kg_per_mu: np.ndarray,
    valid_mask: np.ndarray,
    request: dict[str, Any],
    *,
    epsilon: float = 1e-9,
) -> tuple[np.ndarray, dict[str, Any]]:
    rates = np.asarray(auto_rates_kg_per_mu, dtype=np.float32)
    valid = np.asarray(valid_mask, dtype=bool) & np.isfinite(rates)
    if rates.shape != valid.shape or not np.any(valid):
        raise ValueError("dose control 需要形状一致且非空的有效执行剂量")
    source = rates[valid].astype(np.float64)
    auto_summary = _summary(source)

    if request["mode"] == DOSE_CONTROL_AUTO:
        actual = rates.copy()
        trace = {
            **request,
            "policy": USER_RANGE_POLICY,
            "mapping": {"method": "AUTO_IDENTITY", "mapping_degenerate": False},
            "auto": auto_summary,
            "actual": auto_summary,
            "zone_map_preserved": True,
            "spatial_order_preserved": True,
        }
        return actual, trace

    requested = request["requested"]
    target_min = float(requested["min_rate_kg_per_mu"])
    target_max = float(requested["max_rate_kg_per_mu"])
    source_min = float(np.min(source))
    source_max = float(np.max(source))
    source_span = source_max - source_min
    mapping_degenerate = source_span <= float(epsilon)
    if mapping_degenerate:
        mapped = np.full(source.shape, (target_min + target_max) / 2.0, dtype=np.float64)
    elif target_min == target_max:
        mapped = np.full(source.shape, target_min, dtype=np.float64)
    else:
        mapped = target_min + ((source - source_min) / source_span) * (target_max - target_min)

    output = np.full(rates.shape, np.nan, dtype=np.float32)
    output[valid] = mapped.astype(np.float32)
    actual_summary = _summary(output[valid].astype(np.float64))
    trace = {
        **request,
        "policy": USER_RANGE_POLICY,
        "mapping": {
            "method": USER_RANGE_POLICY,
            "source_min_rate_kg_per_mu": source_min,
            "source_max_rate_kg_per_mu": source_max,
            "mapping_degenerate": mapping_degenerate,
            "requested_constant": target_min == target_max,
        },
        "auto": auto_summary,
        "actual": actual_summary,
        "zone_map_preserved": True,
        "spatial_order_preserved": True,
    }
    return output, trace


__all__ = [
    "DOSE_CONTROL_AUTO",
    "DOSE_CONTROL_USER_RANGE",
    "USER_RANGE_POLICY",
    "DoseControlValidationError",
    "apply_final_rate_mapping",
    "normalize_dose_control_mode",
    "resolve_dose_control_request",
]
