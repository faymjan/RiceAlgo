"""Plan 归一化与一致性校验（后端唯一入口）。

解决两个问题：
A) 单位/口径混用导致“总量 vs 阶段拆分合计”漂移：在后端做一致性校验，并写入 warnings。
B) 同义字段兼容分散在 preview/pdf/generator：把兼容映射集中在这里，保证维护单点。

约定：
- 本模块只做“归一化 + 校验 + 写 warnings”，不做业务计算。
- 归一化是幂等的：重复调用不会不断扩增字段/改变数值。
"""

from typing import Any, Dict, List

from fertilizer_splitting import build_default_stage_splits


def _is_num(x: Any) -> bool:
    try:
        return x is not None and x != "—" and float(x) == float(x)
    except Exception:
        return False


def _to_float(x: Any) -> float | None:
    if not _is_num(x):
        return None
    try:
        return float(x)
    except Exception:
        return None


def deep_get(obj: Any, path: List[Any], default: Any = None) -> Any:
    cur = obj
    for k in path:
        if cur is None:
            return default
        if isinstance(cur, dict):
            cur = cur.get(k)
        elif isinstance(cur, list) and isinstance(k, int):
            cur = cur[k] if 0 <= k < len(cur) else None
        else:
            return default
    return default if cur is None else cur


def deep_setdefault_dict(d: Dict[str, Any], key: str) -> Dict[str, Any]:
    v = d.get(key)
    if isinstance(v, dict):
        return v
    v = {}
    d[key] = v
    return v


def _copy_if_empty(dst: dict[str, Any], dst_key: str, src: dict[str, Any], src_key: str) -> None:
    if not isinstance(dst, dict) or not isinstance(src, dict):
        return
    if _is_empty(dst.get(dst_key)) and not _is_empty(src.get(src_key)):
        dst[dst_key] = src.get(src_key)


# ------------------------------
# 同义字段映射表（集中维护）
# ------------------------------

# fertilizer totals table: tables['肥料施用']
FERTILIZER_TOTAL_SYNONYMS: Dict[str, List[str]] = {
    # canonical -> synonyms
    "施用量_P2O5_kg每公顷": ["施用量_P205_kg每公顷"],
    "施用量_K2O_kg每公顷": ["施用量_K20_kg每公顷"],
}

# external fertilizer payload synonyms (external_data 里也有，但这里对 plan 做兜底)；
# 这里只列出我们已经在系统里出现的同义字段，新增请只改这一个表。
EXTERNAL_FERT_SYNONYMS: Dict[str, List[str]] = {
    "P2O5_kg_ha": ["P205_kg_ha"],
    "K2O_kg_ha": ["K20_kg_ha"],
}


def apply_synonyms_in_place(d: Dict[str, Any], mapping: Dict[str, List[str]]) -> None:
    """保证 canonical key 一定有值；若 canonical 缺失则从 synonyms 取第一可用值。

    同时保证 synonyms 与 canonical 一致（写回）。
    """
    if not isinstance(d, dict):
        return

    for canonical, syns in mapping.items():
        # pick a source value
        v = d.get(canonical)
        if v is None:
            for s in syns:
                if s in d and d.get(s) is not None:
                    v = d.get(s)
                    break
        if v is None:
            continue

        d[canonical] = v
        for s in syns:
            # 幂等：只在缺失时写，不覆盖调用方可能更明确的值
            if d.get(s) is None:
                d[s] = v


# ------------------------------
# 一致性校验（总量 vs 阶段拆分）
# ------------------------------

def _sum_stage_split(split: Any) -> float | None:
    if not isinstance(split, dict):
        return None
    s = 0.0
    found = False
    for v in split.values():
        fv = _to_float(v)
        if fv is None:
            continue
        s += fv
        found = True
    return s if found else None


def validate_fertilizer_totals_vs_split(
    fertilizer_plan: Dict[str, Any],
    *,
    warnings: List[str],
    tol_abs: float = 0.2,
    tol_rel: float = 0.005,
) -> None:
    """检查 fertilizer_plan 总量 与 阶段拆分合计的一致性。

    - tol_abs：绝对误差容忍（kg/ha）
    - tol_rel：相对误差容忍（比例）

    说明：我们的计算端已经尽量保证不变式，但此校验用于兜底，防止后续改动造成漂移。
    """
    if not isinstance(fertilizer_plan, dict):
        return

    total = fertilizer_plan.get("总量")
    split = fertilizer_plan.get("阶段拆分")
    if not isinstance(total, dict) or not isinstance(split, dict):
        return

    for nutr in ("N", "P2O5", "K2O"):
        tot = _to_float(total.get(nutr))
        ss = _sum_stage_split(split.get(nutr))
        if tot is None or ss is None:
            continue
        diff = abs(tot - ss)
        if diff <= tol_abs:
            continue
        denom = max(1e-9, abs(tot))
        if (diff / denom) <= tol_rel:
            continue
        warnings.append(
            f"FERT_CHECK_WARN: fertilizer_plan 总量与分期合计不一致: {nutr} total={tot} kg/ha, split_sum={ss} kg/ha, diff={round(diff,3)} kg/ha"
        )


# ------------------------------
# plan 入口：归一化 + 校验 + 写 warnings
# ------------------------------

def _backfill_fertilizer_plan_stage_splits(fp: Dict[str, Any]) -> None:
    if not isinstance(fp, dict):
        return
    totals = fp.get("总量")
    if not isinstance(totals, dict):
        return

    split = fp.get("阶段拆分")
    if not isinstance(split, dict):
        split = {}
        fp["阶段拆分"] = split

    strict_splits = build_default_stage_splits(totals, decimals=1)
    for nutrient in ("N", "P2O5", "K2O"):
        total = _to_float(totals.get(nutrient))
        existing = split.get(nutrient)
        existing_sum = _sum_stage_split(existing)
        if total is None:
            continue
        if not isinstance(existing, dict) or existing_sum is None or round(existing_sum, 1) != round(total, 1):
            split[nutrient] = strict_splits.get(nutrient, {})


def normalize_plan_in_place(plan: Dict[str, Any]) -> Dict[str, Any]:
    """对 plan 做归一化（同义字段）并写入 warnings。

    返回 plan 本身（原地修改）。
    """
    if not isinstance(plan, dict):
        return plan

    warn_list: List[str] = []

    try:
        wl0 = plan.get("warnings")
        if isinstance(wl0, list):
            warn_list.extend([str(x) for x in wl0 if x is not None])
        comp = plan.get("computed")
        if isinstance(comp, dict):
            wl1 = comp.get("warnings")
            if isinstance(wl1, list):
                warn_list.extend([str(x) for x in wl1 if x is not None])
    except Exception:
        pass

    tables = plan.get("tables")
    if isinstance(tables, dict):
        fert_tbl = tables.get("肥料施用")
        if isinstance(fert_tbl, dict):
            apply_synonyms_in_place(fert_tbl, FERTILIZER_TOTAL_SYNONYMS)

    rec = plan.get("recommendations")
    if isinstance(rec, dict):
        fp = rec.get("fertilizer_plan")
        if isinstance(fp, dict):
            validate_fertilizer_totals_vs_split(fp, warnings=warn_list)

    plan["warnings"] = warn_list

    if isinstance(tables, dict):
        base = deep_setdefault_dict(tables, "基准信息")
        if isinstance(base, dict):
            base.setdefault("warning_count", len(warn_list))

    return plan


# ---------------------------------------------------------------------------
# Preview fixups (moved from preview_fixups.py / preview_fixups_strict.py)
# ---------------------------------------------------------------------------

# Preview-side (UI) derived values normalization.
#
# Why this block exists
# ---------------------
# The web preview page computes/patches some values only for display ("Deep Scan" / postRenderFixups).
# Those values must be written back into the plan *before* generating the PDF, so the PDF reads the
# same values the preview shows.
#
# Rule of thumb:
# - Only write derived/display-side values into stable locations.
# - Never delete user/model-provided values.
# - 0 is a valid value (must not be treated as empty).
#
# This logic is intentionally separate from `report_pdf.py`.
# PDF generation should consume a normalized plan, rather than relying on PDF templates to guess paths.

# (typing already imported at file top)


def _is_empty(v: Any) -> bool:
    """判断展示侧/归一化侧的“空值”。

    约定：
    - None / 空字符串 / 常见占位符（'—', '-', 'N/A', 'NA', 'null', 'none'）视为空
    - 0 / 0.0 / False 不是空（0 是合法值）
    """
    if v is None:
        return True
    if isinstance(v, str):
        s = v.strip()
        if s == "":
            return True
        # 常见占位符：前端/旧逻辑可能写入这些
        if s in {"—", "-", "N/A", "NA", "n/a", "na", "null", "None", "none"}:
            return True
    return False


def _is_empty_or_zero(v: Any) -> bool:
    """用于灌溉等字段：0 往往是默认占位，应允许被真实值覆盖。
    注意：这不是通用空值判断，只给灌溉字段用。
    """
    if _is_empty(v):
        return True
    try:
        return float(v) == 0.0
    except Exception:
        return False


def _is_positive_number(v) -> bool:
    try:
        if v is None:
            return False
        return float(v) > 0.0
    except Exception:
        return False


def pick_many(*vals: Any, default: Any = None) -> Any:
    for v in vals:
        if not _is_empty(v):
            return v
    return default


def deep_get(obj: Any, path: list[Any], default: Any = None) -> Any:
    cur = obj
    for k in path:
        if cur is None:
            return default
        if isinstance(cur, dict):
            cur = cur.get(k)
        elif isinstance(cur, list) and isinstance(k, int):
            cur = cur[k] if 0 <= k < len(cur) else None
        else:
            return default
    return default if _is_empty(cur) else cur


def deep_setdefault_dict(d: dict[str, Any], key: str) -> dict[str, Any]:
    v = d.get(key)
    if isinstance(v, dict):
        return v
    v = {}
    d[key] = v
    return v


def _copy_if_empty(dst: dict[str, Any], dst_key: str, src: dict[str, Any], src_key: str) -> None:
    if not isinstance(dst, dict) or not isinstance(src, dict):
        return
    if _is_empty(dst.get(dst_key)) and not _is_empty(src.get(src_key)):
        dst[dst_key] = src.get(src_key)


def _deep_find_first(obj: Any, keys: list[str], max_depth: int = 4) -> Any:
    if max_depth < 0 or obj is None:
        return None
    if isinstance(obj, dict):
        for k in keys:
            if k in obj and not _is_empty(obj.get(k)):
                return obj.get(k)
        for v in obj.values():
            found = _deep_find_first(v, keys, max_depth=max_depth - 1)
            if not _is_empty(found):
                return found
    if isinstance(obj, list):
        for item in obj:
            found = _deep_find_first(item, keys, max_depth=max_depth - 1)
            if not _is_empty(found):
                return found
    return None


def _sum_rain_from_weather_table(w_table: Any) -> float | None:
    if not isinstance(w_table, list):
        return None
    s = 0.0
    found_any = False
    for row in w_table:
        if not isinstance(row, dict):
            continue
        r = pick_many(
            row.get('rain'),
            row.get('rain_mm'),
            row.get('rain_sum'),
            row.get('precipitation'),
            row.get('precip'),
            row.get('降雨'),
            default=None,
        )
        if r is None:
            continue
        try:
            s += float(r)
            found_any = True
        except Exception:
            continue
    return s if found_any else None


def _format_date_like(v: Any) -> Any:
    try:
        import datetime as _dt

        if isinstance(v, (_dt.date, _dt.datetime)):
            return v.isoformat()[:10]
    except Exception:
        pass
    return v


def _looks_like_date(v: Any) -> bool:
    """轻量判断一个值是否“像日期”，用于写入 tables['生育进程'].*.date/start_date。

    目的：避免把 LAI/GDD/浮点数等误写为 date（例如 3.23）。

    允许：
      - datetime/date
      - 'YYYY-MM-DD' 或 'YYYY/MM/DD'（宽松）
    """
    try:
        import datetime as _dt

        if isinstance(v, (_dt.date, _dt.datetime)):
            return True
    except Exception:
        pass

    if isinstance(v, str):
        s = v.strip()
        if _is_empty(s):
            return False
        if len(s) >= 10 and (s[4] in ('-', '/')) and (s[7] in ('-', '/')):
            return True
    return False


def _deep_find_object_with_any_keys(obj: Any, keys: list[str], max_depth: int = 5) -> dict[str, Any] | None:
    if max_depth < 0 or obj is None:
        return None

    if isinstance(obj, dict):
        for k in keys:
            if k in obj:
                return obj
        for v in obj.values():
            found = _deep_find_object_with_any_keys(v, keys, max_depth=max_depth - 1)
            if found is not None:
                return found

    if isinstance(obj, list):
        for item in obj:
            found = _deep_find_object_with_any_keys(item, keys, max_depth=max_depth - 1)
            if found is not None:
                return found

    return None


def _deep_find_numeric_by_keys(obj: Any, keys: list[str], max_depth: int = 5) -> float | None:
    if max_depth < 0 or obj is None:
        return None
    if isinstance(obj, dict):
        for key in keys:
            if key in obj:
                value = _to_float(obj.get(key))
                if value is not None:
                    return value
        for value in obj.values():
            found = _deep_find_numeric_by_keys(value, keys, max_depth=max_depth - 1)
            if found is not None:
                return found
    elif isinstance(obj, list):
        total = 0.0
        found_any = False
        for item in obj:
            found = _deep_find_numeric_by_keys(item, keys, max_depth=max_depth - 1)
            if found is not None:
                total += found
                found_any = True
        if found_any:
            return total
    return None


# ---- Backwards compat: report_pdf used a different emptiness predicate (0 is valid). ----
# Our _is_empty already treats 0 as valid, so behavior matches.


def normalize_for_pdf(plan: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(plan, dict):
        return plan

    summary = plan.get('summary')
    if not isinstance(summary, dict):
        summary = {}
        plan['summary'] = summary

    tables = plan.get('tables')
    if not isinstance(tables, dict):
        tables = {}
        plan['tables'] = tables

    rec = plan.get('recommendations')
    if not isinstance(rec, dict):
        rec = {}
        plan['recommendations'] = rec

    oi = plan.get('original_input') if isinstance(plan.get('original_input'), dict) else {}
    v2 = deep_get(plan, ['computed', 'frontend_report_v2'], default=None)
    if not isinstance(v2, dict):
        v2 = {}

    base = tables.get('基准信息')
    if not isinstance(base, dict):
        base = {}
        tables['基准信息'] = base

    water_tbl = tables.get('水分')
    if not isinstance(water_tbl, dict):
        water_tbl = {}
        tables['水分'] = water_tbl

    water_mgmt = tables.get('水分管理')
    if not isinstance(water_mgmt, dict):
        water_mgmt = {}
        tables['水分管理'] = water_mgmt
    growth_stage_water = water_mgmt.get('growth_stage_water')
    if not isinstance(growth_stage_water, dict):
        growth_stage_water = {}
        water_mgmt['growth_stage_water'] = growth_stage_water

    wx_raw = tables.get('气象数据')
    wx_tbl = wx_raw if isinstance(wx_raw, dict) else {}
    if not isinstance(wx_raw, dict):
        tables['气象数据'] = wx_tbl
    wx_digest = wx_tbl.get('digest')
    if not isinstance(wx_digest, dict):
        wx_digest = {}
        wx_tbl['digest'] = wx_digest

    if not isinstance(tables.get('植物保护'), dict):
        tables['植物保护'] = {}

    population_features = tables.get('群体特征')
    if not isinstance(population_features, dict):
        population_features = {}
        tables['群体特征'] = population_features
    population_indicators = tables.get('群体指标')
    if isinstance(population_indicators, dict):
        for key in ('目标有效穗数(穗/㎡)', '目标有效穗数_穗每平方米', 'LAI最大值', '估算LAI最大值'):
            if _is_empty(population_features.get(key)) and not _is_empty(population_indicators.get(key)):
                population_features[key] = population_indicators.get(key)

    fert_table = tables.get('肥料施用')
    if not isinstance(fert_table, dict):
        fert_table = {}
        tables['肥料施用'] = fert_table
    p_value = pick_many(fert_table.get('施用量_P2O5_kg每公顷'), fert_table.get('施用量_P205_kg每公顷'), default=None)
    k_value = pick_many(fert_table.get('施用量_K2O_kg每公顷'), fert_table.get('施用量_K20_kg每公顷'), default=None)
    if not _is_empty(p_value):
        fert_table['施用量_P2O5_kg每公顷'] = p_value
        fert_table['施用量_P205_kg每公顷'] = p_value
    if not _is_empty(k_value):
        fert_table['施用量_K2O_kg每公顷'] = k_value
        fert_table['施用量_K20_kg每公顷'] = k_value

    fertilizer_plan = rec.get('fertilizer_plan') if isinstance(rec.get('fertilizer_plan'), dict) else {}
    totals = fertilizer_plan.get('总量') if isinstance(fertilizer_plan.get('总量'), dict) else {}
    splits = fertilizer_plan.get('阶段拆分') if isinstance(fertilizer_plan.get('阶段拆分'), dict) else {}
    mismatch_details = []
    for nutrient, total in totals.items():
        by_stage = splits.get(nutrient)
        if isinstance(by_stage, dict):
            split_sum = sum(float(v or 0.0) for v in by_stage.values())
            total_f = _to_float(total)
            if total_f is not None and abs(split_sum - total_f) > 0.11:
                mismatch_details.append(f'{nutrient}: total={total_f}, split_sum={round(split_sum, 4)}')
    if mismatch_details:
        warnings = plan.get('warnings')
        if not isinstance(warnings, list):
            warnings = []
            plan['warnings'] = warnings
        warning = 'FERT_CHECK_WARN: ' + '; '.join(mismatch_details)
        if warning not in warnings:
            warnings.append(warning)

    # 基准信息/决策字段：占位符必须被真实值覆盖
    loc = pick_many(v2.get('location'), base.get('location'), oi.get('location'), oi.get('city'), oi.get('region'), default=None)
    lat = pick_many(v2.get('latitude'), base.get('latitude'), oi.get('latitude'), oi.get('lat'), default=None)
    lon = pick_many(v2.get('longitude'), base.get('longitude'), oi.get('longitude'), oi.get('lon'), default=None)
    sow = pick_many(deep_get(v2, ['dates', 'sowing'], default=None), oi.get('actualSowingDate'), oi.get('sowingDate'), default=None)
    tr = pick_many(deep_get(v2, ['dates', 'transplant'], default=None), oi.get('actualTransplantDate'), oi.get('transplantDate'), default=None)
    variety = pick_many(deep_get(v2, ['basic', 'variety'], default=None), v2.get('variety'), oi.get('plantingVariety'), oi.get('varietyName'), default=None)
    target_yield = pick_many(deep_get(v2, ['basic', 'target_yield_kg_mu'], default=None), summary.get('目标产量_kg每亩'), oi.get('targetYield'), default=None)

    if not _is_empty(loc):
        base['location'] = loc
        summary['决策地点'] = loc
    if not _is_empty(lat):
        base['latitude'] = lat
    if not _is_empty(lon):
        base['longitude'] = lon
    if not _is_empty(sow):
        summary['播种期'] = sow
    if not _is_empty(tr):
        summary['移栽期'] = tr
    if not _is_empty(variety):
        summary['栽培品种'] = variety
    if not _is_empty(target_yield):
        summary['目标产量_kg每亩'] = target_yield

    if _is_empty(base.get('地块名称')):
        base['地块名称'] = pick_many(oi.get('fieldName'), oi.get('plotName'), oi.get('field_name'), default='UNRESOLVED')
    if _is_empty(base.get('决策田块')):
        base['决策田块'] = base.get('地块名称') or 'UNRESOLVED'
    if _is_empty(base.get('前茬收获期')):
        base['前茬收获期'] = pick_many(oi.get('previousCropHarvestDate'), oi.get('prevHarvestPeriod'), default='UNKNOWN')

    # 雨量深扫与写回
    wd = summary.get('weather_digest')
    if not isinstance(wd, dict):
        wd = {}
        summary['weather_digest'] = wd
    rain_total = _to_float(wd.get('rain_total_mm'))
    if rain_total is None:
        rain_total = _to_float(wx_digest.get('rain_total_mm'))
    if rain_total is None:
        rain_total = _sum_rain_from_weather_table(wx_raw if isinstance(wx_raw, list) else wx_tbl.get('daily'))
    if rain_total is None:
        rain_total = _deep_find_numeric_by_keys(rec, ['rain_total_mm', 'rain_mm', 'rain_sum'])
    if rain_total is None:
        rain_total = _deep_find_numeric_by_keys(plan.get('weather'), ['rain_total_mm', 'rain_mm', 'rain_sum'])
    if rain_total is not None:
        wd['rain_total_mm'] = rain_total
        wx_digest['rain_total_mm'] = rain_total
    avg_temp = pick_many(wd.get('avg_temp_C'), wx_digest.get('avg_temp_C'), deep_get(plan, ['weather', 'digest', 'avg_temp_C'], default=None), default=None)
    if not _is_empty(avg_temp):
        wd['avg_temp_C'] = avg_temp
        wx_digest['avg_temp_C'] = avg_temp
    wx_digest.setdefault('station', 'UNRESOLVED')

    soil_test = plan.get('soil_test')
    if isinstance(soil_test, dict) and _is_empty(soil_test.get('available_n_mg_per_kg')):
        alkali_n = soil_test.get('alkali_hydrolyzable_n_mg_per_kg')
        if not _is_empty(alkali_n):
            soil_test['available_n_mg_per_kg'] = alkali_n
    soil_table = tables.get('土壤检测')
    if isinstance(soil_table, dict) and _is_empty(soil_table.get('速效氮含量_mg_per_kg')):
        alkali_n = soil_table.get('碱解氮含量_mg_per_kg')
        if not _is_empty(alkali_n):
            soil_table['速效氮含量_mg_per_kg'] = alkali_n

    # 灌溉/环境写回
    irrigation_mm = pick_many(
        growth_stage_water.get('total_irrigation_mm'),
        water_tbl.get('灌溉需水_mm'),
        summary.get('灌溉需水_mm'),
        deep_get(v2, ['water', 'total_irrigation_mm'], default=None),
        deep_get(plan, ['computed_core', 'water_management', 'growth_stage_water', 'total_irrigation_mm'], default=None),
        deep_get(summary, ['water_management_digest', 'irrigation_mm'], default=None),
        default=None,
    )
    irr_f = _to_float(irrigation_mm)
    if irr_f is not None:
        summary['灌溉需水_mm'] = irr_f
        water_tbl['灌溉需水_mm'] = irr_f
        growth_stage_water['total_irrigation_mm'] = irr_f

    env = rec.get('environment')
    if not isinstance(env, dict):
        env = {}
        rec['environment'] = env
    rain_f = _to_float(wd.get('rain_total_mm'))
    if irr_f is not None:
        env['irrigation_mm'] = irr_f
    if rain_f is not None:
        env['rain_total_mm'] = rain_f
    if irr_f is not None and rain_f is not None:
        env['total_water_mm'] = irr_f + rain_f

    wue = pick_many(env.get('water_use_efficiency_kg_grain_per_mm_ha'), deep_get(plan, ['environment_metrics', 'water_use_efficiency_kg_grain_per_mm_ha'], default=None), default=None)
    if not _is_empty(wue):
        env['water_use_efficiency_kg_grain_per_mm_ha'] = wue
        env.setdefault('WUE', wue)

    # 应激损失回填
    ydd = plan.get('yield_derivation_detail')
    if not isinstance(ydd, dict):
        ydd = {}
        plan['yield_derivation_detail'] = ydd
    stress_loss = pick_many(ydd.get('应激损失_百分比'), ydd.get('应激损失百分比'), ydd.get('stress_loss_percent'), ydd.get('stress_loss_pct'), default=None)
    if _is_empty(stress_loss):
        yield_factor = _to_float(deep_get(rec, ['fertilizer_strategy', 'yield_factor'], default=None))
        if yield_factor is not None:
            stress_loss = round((1.0 - yield_factor) * 100.0, 4)
    if not _is_empty(stress_loss):
        ydd['应激损失_百分比'] = stress_loss
        ydd.setdefault('应激损失百分比', stress_loss)
        ydd.setdefault('stress_loss_percent', stress_loss)

    plan['summary'] = summary
    plan['tables'] = tables
    plan['recommendations'] = rec
    return plan


# ---- strict 视图修补：历史薄转发逻辑（已迁入此模块）----

def _as_float_strict(v: Any, *, name: str) -> float:
    try:
        f = float(v)
    except Exception:
        raise ValueError(f"{name} 必须为数字")
    if f != f or f in (float('inf'), float('-inf')):
        raise ValueError(f"{name} 不是有效数字")
    return f


def _sum_rain_from_weather_daily_strict(daily: Any) -> float:
    if not isinstance(daily, list) or not daily:
        raise ValueError("缺少 weather.daily[]，无法计算降雨总量 rain_total_mm")
    total = 0.0
    for i, d in enumerate(daily):
        if not isinstance(d, dict):
            raise ValueError(f"weather.daily[{i}] 不是对象")
        if 'rain_mm' not in d:
            raise ValueError(f"weather.daily[{i}] 缺少 rain_mm")
        total += _as_float_strict(d.get('rain_mm'), name=f"weather.daily[{i}].rain_mm")
    return total


def _get_weather_daily(plan: Dict[str, Any]) -> Any:
    return pick_many(
        deep_get(plan, ['weather', 'daily'], default=None),
        deep_get(plan, ['external_weather', 'daily'], default=None),
        deep_get(plan, ['externalWeather', 'daily'], default=None),
        deep_get(plan, ['external_data', 'weather', 'daily'], default=None),
        deep_get(plan, ['recommendations', 'external_data_placeholders', 'weather', 'daily'], default=None),
        default=None,
    )


def normalize_for_pdf_strict(plan: Dict[str, Any], payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
    _ = payload
    normalize_for_pdf(plan)

    summary = plan.get('summary') if isinstance(plan.get('summary'), dict) else {}
    tables = plan.get('tables') if isinstance(plan.get('tables'), dict) else {}

    def _req(v: Any, label: str) -> Any:
        if _is_empty(v):
            raise ValueError(f"缺少必填字段：{label}")
        return v

    base = tables.get('基准信息')
    if not isinstance(base, dict):
        base = {}
        tables['基准信息'] = base

    if not isinstance(payload, dict):
        payload = {}
    nutr_rates = payload.get("nutrient_utilization_rates") if isinstance(payload.get("nutrient_utilization_rates"), dict) else {}

    nue_n = pick_many(payload.get("nutrientUseEfficiencyN"), nutr_rates.get("N"), payload.get("chlorineUtilization"), base.get("nutrientUseEfficiencyN"), default=None)
    nue_p = pick_many(payload.get("nutrientUseEfficiencyP"), nutr_rates.get("P"), payload.get("phosphorusUtilization"), base.get("nutrientUseEfficiencyP"), default=None)
    nue_k = pick_many(payload.get("nutrientUseEfficiencyK"), nutr_rates.get("K"), payload.get("potassiumUtilization"), base.get("nutrientUseEfficiencyK"), default=None)

    if not _is_empty(nue_n):
        base["nutrientUseEfficiencyN"] = nue_n
    if not _is_empty(nue_p):
        base["nutrientUseEfficiencyP"] = nue_p
    if not _is_empty(nue_k):
        base["nutrientUseEfficiencyK"] = nue_k
    tables['基准信息'] = base

    ft = tables.get('肥料施用')
    if not isinstance(ft, dict):
        ft = {}
        tables['肥料施用'] = ft
    if _is_empty(ft.get('N_利用率')):
        ft['N_利用率'] = nue_n
    if _is_empty(ft.get('P_利用率')):
        ft['P_利用率'] = nue_p
    if _is_empty(ft.get('K_利用率')):
        ft['K_利用率'] = nue_k

    rec = plan.get('recommendations') if isinstance(plan.get('recommendations'), dict) else {}
    fp = rec.get('fertilizer_plan') if isinstance(rec.get('fertilizer_plan'), dict) else {}
    _backfill_fertilizer_plan_stage_splits(fp)
    strict_split = fp.get('阶段拆分') if isinstance(fp.get('阶段拆分'), dict) else {}
    if strict_split and _is_empty(ft.get('阶段拆分')):
        ft['阶段拆分'] = strict_split
    if strict_split:
        ft['phase_split_kg_mu'] = {
            nutrient: {stage: round(float(value or 0.0) / 15.0, 3) for stage, value in by_stage.items()}
            for nutrient, by_stage in strict_split.items()
            if isinstance(by_stage, dict)
        }

    wx_tbl = tables.get('气象数据')
    if not isinstance(wx_tbl, dict):
        wx_tbl = {}
        tables['气象数据'] = wx_tbl
    dg = wx_tbl.get('digest')
    if not isinstance(dg, dict):
        dg = {}
        wx_tbl['digest'] = dg
    if _is_empty(dg.get('rain_total_mm')):
        daily = _get_weather_daily(plan)
        if daily is not None:
            dg['rain_total_mm'] = _sum_rain_from_weather_daily_strict(daily)
    summary.setdefault('weather_digest', {})
    if _is_empty(summary['weather_digest'].get('rain_total_mm')) and not _is_empty(dg.get('rain_total_mm')):
        summary['weather_digest']['rain_total_mm'] = dg.get('rain_total_mm')

    _req(dg.get('rain_total_mm'), 'tables.气象数据.digest.rain_total_mm')

    if not isinstance(ft.get('totals_kg_mu'), dict):
        n_ha = pick_many(summary.get('recommended_N_final_kg_ha'), summary.get('总氮施用量_kg每公顷'), deep_get(plan, ['recommendations', 'fertilizer_strategy', 'N_applied_final_kg_ha'], default=None), default=None)
        if not _is_empty(n_ha):
            n_ha_f = float(n_ha)
            ft['totals_kg_mu'] = {
                'N': n_ha_f / 15.0,
                'P2O5': round(n_ha_f * 0.45, 1) / 15.0,
                'K2O': round(n_ha_f * 0.8, 1) / 15.0,
            }
    if not isinstance(ft.get('phase_split_kg_mu'), dict) and isinstance(ft.get('totals_kg_mu'), dict):
        tmu = ft.get('totals_kg_mu') or {}
        ft['phase_split_kg_mu'] = {
            nutr: {'基施': float(val) * 0.4, '分蘖肥': float(val) * 0.35, '穗肥': float(val) * 0.25}
            for nutr, val in tmu.items()
            if not _is_empty(val)
        }

    totals_mu = ft.get('totals_kg_mu')
    if not isinstance(totals_mu, dict):
        raise ValueError('缺少必填字段：tables.肥料施用.totals_kg_mu')
    for nutr in ['N', 'P2O5', 'K2O']:
        _req(totals_mu.get(nutr), f'tables.肥料施用.totals_kg_mu.{nutr}')

    split_mu = ft.get('phase_split_kg_mu')
    if not isinstance(split_mu, dict):
        raise ValueError('缺少必填字段：tables.肥料施用.phase_split_kg_mu')
    for nutr in ['N', 'P2O5', 'K2O']:
        by_stage = split_mu.get(nutr)
        if not isinstance(by_stage, dict):
            raise ValueError(f'缺少必填字段：tables.肥料施用.phase_split_kg_mu.{nutr}')
        for st in ['基施', '分蘖肥', '穗肥']:
            _req(by_stage.get(st), f'tables.肥料施用.phase_split_kg_mu.{nutr}.{st}')

    env = rec.get('environment') if isinstance(rec.get('environment'), dict) else {}
    rec['environment'] = env
    if _is_empty(summary.get('预测产量_kg每亩')):
        ty = summary.get('目标产量_kg每亩')
        if not _is_empty(ty):
            summary['预测产量_kg每亩'] = ty
    rain_total_mm = float(summary.get('weather_digest', {}).get('rain_total_mm'))
    irr_mm = float(deep_get(tables, ['水分管理', 'growth_stage_water', 'total_irrigation_mm'], default=0.0) or 0.0)
    total_water_mm = rain_total_mm + irr_mm
    if total_water_mm <= 0.0:
        raise ValueError('缺少必填字段：recommendations.environment.total_water_mm（由 rain_total_mm 与 total_irrigation_mm 推导，但其结果为 0）')
    env['total_water_mm'] = total_water_mm
    y_mu = pick_many(summary.get('预测产量_kg每亩'), summary.get('预测产量_kg/亩'), default=None)
    _req(y_mu, 'summary.预测产量_kg每亩')
    env['water_use_efficiency_kg_grain_per_mm_ha'] = (float(y_mu) * 15.0) / float(total_water_mm)
    if _is_empty(env.get('WUE')):
        env['WUE'] = env.get('water_use_efficiency_kg_grain_per_mm_ha')

    n_kg_ha = pick_many(summary.get('recommended_N_final_kg_ha'), deep_get(plan, ['recommendations', 'fertilizer_strategy', 'N_applied_final_kg_ha'], default=None), default=None)
    _req(n_kg_ha, 'summary.recommended_N_final_kg_ha')
    assumptions = env.get('assumptions') if isinstance(env.get('assumptions'), dict) else {}
    assumptions.setdefault('direct_emission_factor', 0.01)
    env['assumptions'] = assumptions
    ef = float(assumptions.get('direct_emission_factor') or 0.01)
    env['N2O_emission_kg_N2O-N_per_ha'] = float(n_kg_ha) * ef
    env['N2O_emission_kg_N2O_per_ha'] = env['N2O_emission_kg_N2O-N_per_ha'] * (44.0 / 28.0)
    if _is_empty(env.get('N2O')):
        env['N2O'] = env.get('N2O_emission_kg_N2O_per_ha')

    plan['summary'] = summary
    plan['tables'] = tables
    plan['recommendations'] = rec
    return plan
