"""肥料施用量区间计算逻辑

核心公式（本模块唯一核心）：

    基础肥料量 = 土壤肥力(soil_fertility) × 肥料系数(fertilizer_coefficient)

其中：
- soil_fertility: 田块/像元/样点的土壤肥力指标（约定必须为非负数）
- fertilizer_coefficient: 由肥料类型决定的系数（可在 FERTILIZER_COEFFICIENTS 扩展）

本模块职责（高内聚）：
- 仅负责“肥料量计算 + 区间夹取 + 批量/并行计算 + 统计信息”，不负责影像处理/输出。
"""

from __future__ import annotations

from typing import Sequence, Dict, Any, Iterable
import math
import os
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

from log_utils import setup_logger

# 可扩展肥料类型系数映射
FERTILIZER_COEFFICIENTS = {
    'urea': 0.8,
    'default': 0.6
}

def _base_coefficient(fertilizer_type: str) -> float:
    return FERTILIZER_COEFFICIENTS.get(fertilizer_type.lower(), FERTILIZER_COEFFICIENTS['default'])

def _validate_rates(min_rate: float, max_rate: float) -> tuple[float, float]:
    """校验施肥上下限并返回 float 化后的值。"""
    min_f = float(min_rate)
    max_f = float(max_rate)
    if min_f < 0 or max_f < 0:
        raise ValueError("施肥量的最小值和最大值必须为非负数")
    if min_f >= max_f:
        raise ValueError("最小施肥量必须小于最大施肥量")
    return min_f, max_f

def _validate_soil_fertilities(soil_fertilities: Sequence[float]) -> list[float]:
    """校验土壤肥力序列。

    约束：
    - 必须可转为 float
    - 必须为非负值（<0 直接报错，避免静默产生错误处方）
    """
    vals: list[float] = []
    for i, x in enumerate(soil_fertilities):
        v = float(x)
        if v < 0:
            raise ValueError(f"土壤肥力必须为非负数，发现 soil_fertilities[{i}]={v}")
        vals.append(v)
    return vals


def calculate_fertilizer_amount_single(
    soil_fertility: float,
    fertilizer_type: str,
    min_rate: float,
    max_rate: float,
) -> float:
    """计算单个田块的施肥量（kg/ha）。

    计算步骤：
    1) 校验参数：min_rate/max_rate 非负且 min_rate < max_rate
    2) 校验 soil_fertility：必须为非负数
    3) 计算基础肥料量：soil_fertility * coefficient
    4) 夹取到区间：[min_rate, max_rate]

    返回：
      float: 施肥量（kg/ha）
    """
    min_rate, max_rate = _validate_rates(min_rate, max_rate)

    soil = float(soil_fertility)
    if soil < 0:
        raise ValueError(f"土壤肥力必须为非负数，得到: {soil}")

    coeff = _base_coefficient(fertilizer_type)
    raw_amount = soil * coeff  # 核心公式
    clamped = max(min_rate, min(raw_amount, max_rate))
    return float(clamped)


def parallel_fertilizer_calc(
    soil_fertilities: Sequence[float],
    fertilizer_type: str,
    min_rate: float,
    max_rate: float,
    *,
    use_processes: bool = True,
    max_workers: int | None = None,
    chunksize: int | None = None,
) -> list[float]:
    """并行计算批量施肥量。

    默认使用 ProcessPoolExecutor：
    - 适合纯 Python 循环/CPU 计算
    - 对大数据集更稳定

    动态调参：
    - max_workers: 不传则按 CPU 数与数据量折中设置
    - chunksize: 不传则按数据量估算，减少进程间调度开销
    """
    min_rate, max_rate = _validate_rates(min_rate, max_rate)
    fert_list = _validate_soil_fertilities(soil_fertilities)
    if not fert_list:
        return []

    n = len(fert_list)
    if use_processes:
        # 动态 workers：小数据集不要开太多进程；大数据集尽量利用 CPU
        cpu = (os.cpu_count() or 1)
        if max_workers is None:
            max_workers = min(cpu, max(1, n // 2000))
            # n 很小时至少 1；n 中等时逐步增大；n 很大时上限 cpu
            max_workers = max(1, min(cpu, max_workers))

        if chunksize is None:
            # 粗略让每个 worker 至少拿到 ~8 个 chunk，避免调度过细
            denom = max_workers * 8
            chunksize = max(1, n // denom)
    else:
        if max_workers is None:
            max_workers = min(32, (os.cpu_count() or 1) * 4)
        if chunksize is None:
            chunksize = 1

    executor_cls = ProcessPoolExecutor if use_processes else ThreadPoolExecutor
    with executor_cls(max_workers=max_workers) as executor:
        results = executor.map(
            calculate_fertilizer_amount_single,
            fert_list,
            [fertilizer_type] * n,
            [min_rate] * n,
            [max_rate] * n,
            chunksize=chunksize if use_processes else 1,
        )
        return list(results)


def calculate_fertilizer_range(
    soil_fertilities: Sequence[float],
    fertilizer_type: str,
    min_rate: float,
    max_rate: float,
    *,
    parallel: bool = False,
    parallel_backend: str = "process",
    max_workers: int | None = None,
) -> Dict[str, Any]:
    """批量计算施肥量并返回结果与统计信息。

    - 支持单值/序列输入
    - 支持串行或并行（parallel=True）

    返回:
      {
        'fertilizer_type': str,
        'min_rate': float,
        'max_rate': float,
        'input_count': int,
        'rates': [float, ...],
        'stats': {'min':float,'max':float,'mean':float}
      }
    """
    logger = setup_logger()
    min_rate, max_rate = _validate_rates(min_rate, max_rate)

    if not isinstance(soil_fertilities, (list, tuple)):
        soil_fert_list = _validate_soil_fertilities([soil_fertilities])
    else:
        soil_fert_list = _validate_soil_fertilities(soil_fertilities)

    logger.info(
        "fertilizer_calc | start | n=%s type=%s min=%.3f max=%.3f parallel=%s backend=%s",
        len(soil_fert_list),
        fertilizer_type,
        min_rate,
        max_rate,
        parallel,
        parallel_backend,
    )

    if not soil_fert_list:
        rates: list[float] = []
    elif parallel:
        use_processes = str(parallel_backend).lower() not in {"thread", "threads", "t"}
        rates = parallel_fertilizer_calc(
            soil_fert_list,
            fertilizer_type,
            min_rate,
            max_rate,
            use_processes=use_processes,
            max_workers=max_workers,
        )
    else:
        # 串行：用局部变量缓存，避免循环里重复查找全局名称
        calc_one = calculate_fertilizer_amount_single
        ftype = fertilizer_type
        mn = min_rate
        mx = max_rate
        rates = [calc_one(s, ftype, mn, mx) for s in soil_fert_list]

    stats = {
        "min": float(min(rates)) if rates else math.nan,
        "max": float(max(rates)) if rates else math.nan,
        "mean": float(sum(rates) / len(rates)) if rates else math.nan,
    }

    logger.info(
        "fertilizer_calc | done | n=%s stats(min/max/mean)=%.3f/%.3f/%.3f",
        len(rates),
        stats["min"] if math.isfinite(stats["min"]) else float("nan"),
        stats["max"] if math.isfinite(stats["max"]) else float("nan"),
        stats["mean"] if math.isfinite(stats["mean"]) else float("nan"),
    )

    return {
        "fertilizer_type": fertilizer_type,
        "min_rate": float(min_rate),
        "max_rate": float(max_rate),
        "input_count": len(soil_fert_list),
        "rates": rates,
        "stats": stats,
    }


__all__ = [
    "calculate_fertilizer_amount_single",
    "calculate_fertilizer_range",
    "parallel_fertilizer_calc",
]
