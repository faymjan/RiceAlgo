from __future__ import annotations

import math
from typing import Mapping

DEFAULT_FERTILIZER_DECIMALS = 1
DEFAULT_N_STAGE_RATIOS: dict[str, float] = {"基施": 0.40, "分蘖肥": 0.35, "穗肥": 0.25}
DEFAULT_P2O5_STAGE_RATIOS: dict[str, float] = {"基施": 1.0, "分蘖肥": 0.0, "穗肥": 0.0}
DEFAULT_K2O_STAGE_RATIOS: dict[str, float] = {"基施": 0.50, "分蘖肥": 0.0, "穗肥": 0.50}
DEFAULT_NUTRIENT_STAGE_RATIOS: dict[str, dict[str, float]] = {
    "N": DEFAULT_N_STAGE_RATIOS,
    "P2O5": DEFAULT_P2O5_STAGE_RATIOS,
    "K2O": DEFAULT_K2O_STAGE_RATIOS,
}


def split_amount_exact(total: float, ratios: Mapping[str, float], *, decimals: int = DEFAULT_FERTILIZER_DECIMALS) -> dict[str, float]:
    """按权重精确拆分总量，并保证四舍五入后的求和严格守恒。"""
    keys = list(ratios.keys())
    if not keys:
        return {}

    try:
        total_f = float(total or 0.0)
    except Exception:
        total_f = 0.0

    target_sum = round(total_f, decimals)
    if target_sum <= 0:
        return {k: round(0.0, decimals) for k in keys}

    try:
        cleaned: dict[str, float] = {}
        weight_sum = 0.0
        for k in keys:
            value = float(ratios.get(k, 0.0) or 0.0)
            if (not math.isfinite(value)) or value < 0:
                raise ValueError("ratio must be finite and >= 0")
            cleaned[k] = value
            weight_sum += value
        if weight_sum <= 0:
            raise ValueError("ratio sum must be > 0")
        normalized = {k: cleaned[k] / weight_sum for k in keys}
    except Exception:
        normalized = {k: 1.0 / len(keys) for k in keys}

    unit = 10 ** (-decimals)
    raw = {k: target_sum * normalized[k] for k in keys}
    rounded = {k: round(raw[k], decimals) for k in keys}
    diff = round(target_sum - round(sum(rounded.values()), decimals), decimals)
    steps = int(round(diff / unit))
    if steps == 0:
        return rounded

    remainder = {k: raw[k] - rounded[k] for k in keys}
    indexed_keys = list(enumerate(keys))
    # 并列时把尾差留给更靠后的时期（如穗肥），避免默认偏到第一期。
    order = [
        key for _, key in sorted(
            indexed_keys,
            key=lambda item: (remainder[item[1]], item[0]),
            reverse=(steps > 0),
        )
    ]

    i = 0
    while steps != 0 and order:
        key = order[i % len(order)]
        candidate = rounded[key] + (unit if steps > 0 else -unit)
        if candidate >= 0:
            rounded[key] = round(candidate, decimals)
            steps += -1 if steps > 0 else 1
        i += 1

    final_sum = round(sum(rounded.values()), decimals)
    if final_sum != target_sum:
        last_key = keys[-1]
        rounded[last_key] = round(rounded[last_key] + (target_sum - final_sum), decimals)

    return rounded


def build_default_stage_splits(totals: Mapping[str, float | int | None], *, decimals: int = DEFAULT_FERTILIZER_DECIMALS) -> dict[str, dict[str, float]]:
    """按农学默认规则生成 N/P2O5/K2O 分期，并保证每种养分拆分求和等于总量。"""
    splits: dict[str, dict[str, float]] = {}
    for nutrient, ratios in DEFAULT_NUTRIENT_STAGE_RATIOS.items():
        total = totals.get(nutrient, 0.0)
        try:
            total_f = float(total or 0.0)
        except Exception:
            total_f = 0.0
        splits[nutrient] = split_amount_exact(total_f, ratios, decimals=decimals)
    return splits
