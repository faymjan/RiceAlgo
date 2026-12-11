"""Shared user-input normalization for spatial fertilizer controls.

This module does not alter any scientific prescription algorithm.  It turns
the two UI input forms (absolute range or percentages around a baseline) into
the existing canonical USER_RANGE contract: fertilizer product kg/mu.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


KG_PER_MU = "KG_PER_MU"
KG_PER_HA = "KG_PER_HA"
ABSOLUTE_RANGE = "ABSOLUTE_RANGE"
RELATIVE_PERCENT = "RELATIVE_PERCENT"
MU_PER_HECTARE = 15.0


class FertilizerControlValidationError(ValueError):
    """Raised when a user-facing fertilizer control value is invalid."""


def _finite(value: Any, name: str) -> float:
    if value is None or isinstance(value, bool):
        raise FertilizerControlValidationError(f"{name} 必须是有限数值")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise FertilizerControlValidationError(f"{name} 必须是有限数值") from exc
    if not math.isfinite(parsed):
        raise FertilizerControlValidationError(f"{name} 必须是有限数值")
    return parsed


def normalize_display_unit(value: Any) -> str:
    unit = str(value or "").strip().upper()
    aliases = {
        "KG/MU": KG_PER_MU,
        "KG_PER_MU": KG_PER_MU,
        "公斤/亩": KG_PER_MU,
        "KG/HA": KG_PER_HA,
        "KG_PER_HA": KG_PER_HA,
        "公斤/公顷": KG_PER_HA,
    }
    try:
        return aliases[unit]
    except KeyError as exc:
        raise FertilizerControlValidationError("display_unit 必须为 KG_PER_MU 或 KG_PER_HA") from exc


def to_kg_per_mu(value: Any, display_unit: Any) -> float:
    parsed = _finite(value, "施肥量")
    return parsed / MU_PER_HECTARE if normalize_display_unit(display_unit) == KG_PER_HA else parsed


def from_kg_per_mu(value: Any, display_unit: Any) -> float:
    parsed = _finite(value, "施肥量")
    return parsed * MU_PER_HECTARE if normalize_display_unit(display_unit) == KG_PER_HA else parsed


@dataclass(frozen=True)
class NormalizedFertilizerControl:
    display_unit: str
    input_mode: str
    base_rate_display: float
    min_rate_display: float
    max_rate_display: float
    base_rate_kg_per_mu: float
    min_rate_kg_per_mu: float
    max_rate_kg_per_mu: float

    def as_dict(self) -> dict[str, float | str]:
        return {
            "display_unit": self.display_unit,
            "input_mode": self.input_mode,
            "base_rate_display": self.base_rate_display,
            "min_rate_display": self.min_rate_display,
            "max_rate_display": self.max_rate_display,
            "base_rate_kg_per_mu": self.base_rate_kg_per_mu,
            "min_rate_kg_per_mu": self.min_rate_kg_per_mu,
            "max_rate_kg_per_mu": self.max_rate_kg_per_mu,
        }


def normalize_fertilizer_control(
    *,
    display_unit: Any,
    base_rate: Any,
    input_mode: Any,
    min_rate: Any = None,
    max_rate: Any = None,
    lower_adjustment_percent: Any = None,
    upper_adjustment_percent: Any = None,
) -> NormalizedFertilizerControl:
    """Normalize one custom-control UI request to canonical product kg/mu.

    Existing backend USER_RANGE semantics allow the baseline to sit outside an
    absolute range, so this helper intentionally preserves that compatibility.
    """

    unit = normalize_display_unit(display_unit)
    base = _finite(base_rate, "基准施肥量")
    if base <= 0:
        raise FertilizerControlValidationError("基准施肥量必须大于 0")

    mode = str(input_mode or "").strip().upper()
    if mode == ABSOLUTE_RANGE:
        minimum = _finite(min_rate, "最低施肥量")
        maximum = _finite(max_rate, "最高施肥量")
        if minimum < 0 or maximum <= 0:
            raise FertilizerControlValidationError("最低施肥量必须大于等于 0，最高施肥量必须大于 0")
        if minimum > maximum:
            raise FertilizerControlValidationError("最低施肥量不能大于最高施肥量")
    elif mode == RELATIVE_PERCENT:
        down = _finite(lower_adjustment_percent, "最大下调比例")
        up = _finite(upper_adjustment_percent, "最大上调比例")
        if down < 0 or down >= 100:
            raise FertilizerControlValidationError("最大下调比例必须大于等于 0 且小于 100")
        if up < 0:
            raise FertilizerControlValidationError("最大上调比例必须大于等于 0")
        minimum = base * (1.0 - down / 100.0)
        maximum = base * (1.0 + up / 100.0)
    else:
        raise FertilizerControlValidationError(
            "input_mode 必须为 ABSOLUTE_RANGE 或 RELATIVE_PERCENT"
        )

    return NormalizedFertilizerControl(
        display_unit=unit,
        input_mode=mode,
        base_rate_display=base,
        min_rate_display=minimum,
        max_rate_display=maximum,
        base_rate_kg_per_mu=to_kg_per_mu(base, unit),
        min_rate_kg_per_mu=to_kg_per_mu(minimum, unit),
        max_rate_kg_per_mu=to_kg_per_mu(maximum, unit),
    )


__all__ = [
    "ABSOLUTE_RANGE",
    "KG_PER_HA",
    "KG_PER_MU",
    "MU_PER_HECTARE",
    "RELATIVE_PERCENT",
    "FertilizerControlValidationError",
    "NormalizedFertilizerControl",
    "from_kg_per_mu",
    "normalize_display_unit",
    "normalize_fertilizer_control",
    "to_kg_per_mu",
]
