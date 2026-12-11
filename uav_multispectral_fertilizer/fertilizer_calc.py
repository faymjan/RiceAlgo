"""肥料施用量区间计算逻辑 (依据图片说明实现)

核心功能:
1. 计算基础施肥量: 根据土壤肥力 soil_fertility 与肥料类型 fertilizer_type 进行动态调整。
   示例: urea 使用 0.8 系数, 其它类型使用 0.6 系数 (可后续扩展映射表)。
2. 校验区间上限/下限: 保证 min_rate < max_rate 且二者均为非负。
3. 对计算结果做 clamp: fertilizer_amount = max(min_rate, min(fertilizer_amount, max_rate))
4. 支持单值与数组输入。数组输入返回对应列表并提供统计值。
5. 后续可扩展不同肥料类型的系数、基于作物生长模型的调节等。

函数:
- calculate_fertilizer_amount_single(soil_fertility, fertilizer_type, min_rate, max_rate)
- calculate_fertilizer_range(soil_fertilities, fertilizer_type, min_rate, max_rate)  # 对列表批量处理

返回结构(批量): {
  'fertilizer_type': str,
  'min_rate': float,
  'max_rate': float,
  'input_count': int,
  'rates': [float,...],
  'stats': {'min':float,'max':float,'mean':float}
}
"""
from __future__ import annotations
from typing import List, Sequence, Dict, Any
import math

# 可扩展肥料类型系数映射
FERTILIZER_COEFFICIENTS = {
    'urea': 0.8,
    'default': 0.6
}

def _base_coefficient(fertilizer_type: str) -> float:
    return FERTILIZER_COEFFICIENTS.get(fertilizer_type.lower(), FERTILIZER_COEFFICIENTS['default'])

def calculate_fertilizer_amount_single(soil_fertility: float, fertilizer_type: str, min_rate: float, max_rate: float) -> float:
    if min_rate < 0 or max_rate < 0:
        raise ValueError('min_rate 与 max_rate 必须为非负数')
    if min_rate >= max_rate:
        raise ValueError('min_rate 必须小于 max_rate')
    if soil_fertility < 0:
        soil_fertility = 0.0  # 自动下限矫正
    coeff = _base_coefficient(fertilizer_type)
    raw_amount = soil_fertility * coeff
    # clamp
    clamped = max(min_rate, min(raw_amount, max_rate))
    return float(clamped)

def calculate_fertilizer_range(soil_fertilities: Sequence[float], fertilizer_type: str, min_rate: float, max_rate: float) -> Dict[str, Any]:
    # 支持单值传入 (包装为列表)
    if not isinstance(soil_fertilities, (list, tuple)):
        soil_fert_list = [float(soil_fertilities)]
    else:
        soil_fert_list = [float(x) for x in soil_fertilities]
    rates = [calculate_fertilizer_amount_single(s, fertilizer_type, min_rate, max_rate) for s in soil_fert_list]
    stats = {
        'min': float(min(rates)) if rates else math.nan,
        'max': float(max(rates)) if rates else math.nan,
        'mean': float(sum(rates)/len(rates)) if rates else math.nan
    }
    return {
        'fertilizer_type': fertilizer_type,
        'min_rate': float(min_rate),
        'max_rate': float(max_rate),
        'input_count': len(soil_fert_list),
        'rates': rates,
        'stats': stats
    }

__all__ = ['calculate_fertilizer_amount_single', 'calculate_fertilizer_range']

