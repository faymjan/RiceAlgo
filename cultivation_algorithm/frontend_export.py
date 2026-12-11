from __future__ import annotations

"""前端稳定出口块（后端统一写入）。

目标：预览页/PDF 不再到处猜字段名。

输出位置：plan['computed']['frontend_report_v2']

注意：不要替换之前的 computed.frontend_report（Pydantic 结构），而是在 plan 层提供一个“扁平化、面向 UI 的稳定字段集合”。
"""

from typing import Any, Dict


def _as_num(x: Any) -> float | None:
    try:
        if x is None or x == "—":
            return None
        return float(x)
    except Exception:
        return None


def _safe_get(d: Any, key: str) -> Any:
    return d.get(key) if isinstance(d, dict) else None


def build_frontend_report_v2(plan: Dict[str, Any], *, payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
    payload = payload if isinstance(payload, dict) else {}
    summary = plan.get('summary') if isinstance(plan.get('summary'), dict) else {}
    tables = plan.get('tables') if isinstance(plan.get('tables'), dict) else {}
    rec = plan.get('recommendations') if isinstance(plan.get('recommendations'), dict) else {}
    base = tables.get('基准信息') if isinstance(tables.get('基准信息'), dict) else {}

    fert_plan = _safe_get(rec, 'fertilizer_plan') or {}
    fert_total = _safe_get(fert_plan, '总量') or {}
    fert_split = _safe_get(fert_plan, '阶段拆分') or {}

    # warnings：确保是 list（前端只读这一个字段）
    warnings = plan.get('warnings') if isinstance(plan.get('warnings'), list) else []

    # --- 小工具：kg/ha -> kg/亩（严格 /15）---
    # 禁止在 v2 export 中做单位换算。v2 必须只反映稳定字段（tables/summary）里的最终值。

    def _sum_split(split_obj: Any) -> float | None:
        if not isinstance(split_obj, dict):
            return None
        s = 0.0
        found = False
        for v in split_obj.values():
            nv = _as_num(v)
            if nv is None:
                continue
            s += nv
            found = True
        return s if found else None

    # fertilizer totals (kg/ha)
    tot_N_ha = _as_num(fert_total.get('N'))
    tot_P_ha = _as_num(fert_total.get('P2O5'))
    tot_K_ha = _as_num(fert_total.get('K2O'))

    # fertilizer totals (kg/亩)
    fert_tbl = tables.get('肥料施用') if isinstance(tables.get('肥料施用'), dict) else {}
    totals_kg_mu_src = fert_tbl.get('totals_kg_mu') if isinstance(fert_tbl.get('totals_kg_mu'), dict) else {}
    tot_N_mu = _as_num(totals_kg_mu_src.get('N'))
    tot_P_mu = _as_num(totals_kg_mu_src.get('P2O5'))
    tot_K_mu = _as_num(totals_kg_mu_src.get('K2O'))

    # phase split (kg/亩)：只透传已存在的稳定字段，不做换算
    phase_split_mu: Dict[str, Any] = {}
    phase_split_kg_mu_src = fert_tbl.get('phase_split_kg_mu') if isinstance(fert_tbl.get('phase_split_kg_mu'), dict) else None
    if isinstance(phase_split_kg_mu_src, dict):
        phase_split_mu = phase_split_kg_mu_src

    # 一致性校验（后端兜底写 warnings，避免 UI/PDF 看起来对但数据漂）
    try:
        # 1) totals vs split sum（kg/ha）
        if isinstance(fert_split, dict):
            for nutr, tot in (('N', tot_N_ha), ('P2O5', tot_P_ha), ('K2O', tot_K_ha)):
                if tot is None:
                    continue
                ss = _sum_split(_safe_get(fert_split, nutr))
                if ss is None:
                    continue
                diff = abs(tot - ss)
                # 容忍 0.2kg/ha 或 0.5%
                if diff > 0.2 and diff / max(1e-9, abs(tot)) > 0.005:
                    warnings.append(
                        f"FERT_CHECK_WARN(v2): {nutr} 总量与阶段拆分合计不一致: total={tot} kg/ha, split_sum={ss} kg/ha"
                    )

        # 2) kg/亩 totals vs split sum（只做一致性检查，不做换算）
        if isinstance(phase_split_mu, dict):
            for nutr, tot_mu in (('N', tot_N_mu), ('P2O5', tot_P_mu), ('K2O', tot_K_mu)):
                if tot_mu is None:
                    continue
                ss_mu = _sum_split(_safe_get(phase_split_mu, nutr))
                if ss_mu is None:
                    continue
                diff = abs(tot_mu - ss_mu)
                if diff > 0.05 and diff / max(1e-9, abs(tot_mu)) > 0.01:
                    warnings.append(
                        f"FERT_CHECK_WARN(v2_mu): {nutr}（kg/亩）总量与阶段拆分合计不一致: total={tot_mu} kg/亩, split_sum={ss_mu} kg/亩"
                    )
    except Exception:
        pass

    # 位置信息：优先 original_input，其次 tables['基准信息']，最后 payload
    oi = plan.get('original_input') if isinstance(plan.get('original_input'), dict) else {}
    lat = _as_num(_safe_get(oi, 'latitude'))
    lon = _as_num(_safe_get(oi, 'longitude'))
    if lat is None:
        lat = _as_num(_safe_get(base, 'latitude'))
    if lon is None:
        lon = _as_num(_safe_get(base, 'longitude'))
    if lat is None:
        lat = _as_num(payload.get('latitude'))
    if lon is None:
        lon = _as_num(payload.get('longitude'))

    loc = _safe_get(oi, 'location') or base.get('location') or payload.get('location')
    if (not loc) and lat is not None and lon is not None:
        loc = f"{lat},{lon}"

    # 统一权威 N
    fs = _safe_get(rec, 'fertilizer_strategy') or {}
    n_final = _as_num(fs.get('N_applied_final_kg_ha'))
    if n_final is None:
        n_final = _as_num(fert_total.get('N'))

    # ---- 天气摘要：严格只从 plan 的 weather_digest / tables['气象数据'].digest 取 ----
    wx_tbl = tables.get('气象数据') if isinstance(tables.get('气象数据'), dict) else {}
    wx_tbl_digest = wx_tbl.get('digest') if isinstance(wx_tbl.get('digest'), dict) else {}

    wd = _safe_get(summary, 'weather_digest')
    if not isinstance(wd, dict):
        wd = {}

    # 如果 summary 里没有（例如部分路径仅写在 recommendations.external / diagnostics），则回退到这些位置
    if not wd:
        try:
            ext = rec.get('external') if isinstance(rec.get('external'), dict) else {}
            wd = ext.get('weather_digest') if isinstance(ext.get('weather_digest'), dict) else wd
        except Exception:
            pass
    if not wd:
        try:
            diag = plan.get('diagnostics') if isinstance(plan.get('diagnostics'), dict) else {}
            wd = diag.get('weather_digest') if isinstance(diag.get('weather_digest'), dict) else wd
        except Exception:
            pass

    # 覆盖区间
    rng = wd.get('requested_range') if isinstance(wd.get('requested_range'), dict) else (wd.get('range') if isinstance(wd.get('range'), dict) else {})
    start = rng.get('start') if rng else None
    end = rng.get('end') if rng else None
    if start is None:
        start = wx_tbl_digest.get('requested_range', {}).get('start') if isinstance(wx_tbl_digest.get('requested_range'), dict) else None
    if end is None:
        end = wx_tbl_digest.get('requested_range', {}).get('end') if isinstance(wx_tbl_digest.get('requested_range'), dict) else None

    # 逐日天数
    daily_count = None
    try:
        daily = wd.get('daily') if isinstance(wd.get('daily'), dict) else {}
        daily_count = _as_num(daily.get('count'))
    except Exception:
        daily_count = None
    if daily_count is None:
        daily_count = _as_num(wx_tbl.get('daily_count'))
    if daily_count is None:
        daily_count = _as_num(wx_tbl.get('dailyCount'))

    # 平均气温与总降雨
    avg_temp_C = _as_num(wd.get('avg_temp_C'))
    if avg_temp_C is None:
        avg_temp_C = _as_num(wx_tbl_digest.get('avg_temp_C'))
    if avg_temp_C is None:
        # 回退：部分路径把汇总写在 recommendations.external.weather
        try:
            ext = rec.get('external') if isinstance(rec.get('external'), dict) else {}
            w1 = ext.get('weather') if isinstance(ext.get('weather'), dict) else {}
            avg_temp_C = _as_num(w1.get('avg_temp_C'))
        except Exception:
            pass
    if avg_temp_C is None:
        # 最后兜底：external_data 默认值，保证 UI 不空（但不用于 strict PDF 的硬校验）
        try:
            from external_data import _DEFAULT_WEATHER

            avg_temp_C = _as_num(_DEFAULT_WEATHER.get('avg_temp_C'))
        except Exception:
            pass

    rain_total_mm = _as_num(wd.get('rain_total_mm'))
    if rain_total_mm is None:
        rain_total_mm = _as_num(wd.get('total_rain_mm'))
    if rain_total_mm is None:
        rain_total_mm = _as_num(wx_tbl_digest.get('rain_total_mm'))
    if rain_total_mm is None:
        rain_total_mm = _as_num(wx_tbl_digest.get('total_rain_mm'))
    if rain_total_mm is None:
        try:
            ext = rec.get('external') if isinstance(rec.get('external'), dict) else {}
            w1 = ext.get('weather') if isinstance(ext.get('weather'), dict) else {}
            rain_total_mm = _as_num(w1.get('rain_total_mm'))
            if rain_total_mm is None:
                rain_total_mm = _as_num(w1.get('total_rain_mm'))
        except Exception:
            pass
    if rain_total_mm is None:
        try:
            from external_data import _DEFAULT_WEATHER

            rain_total_mm = _as_num(_DEFAULT_WEATHER.get('rain_total_mm'))
            if rain_total_mm is None:
                rain_total_mm = _as_num(_DEFAULT_WEATHER.get('total_rain_mm'))
        except Exception:
            pass

    # 灌溉需水（mm）：优先 summary，其次 tables['水分']['灌溉需水_mm']，再回退 recommendations.water_management
    irrig_mm = _as_num(summary.get('灌溉需水_mm'))
    if irrig_mm is None:
        try:
            water_tbl = tables.get('水分') if isinstance(tables.get('水分'), dict) else {}
            irrig_mm = _as_num(water_tbl.get('灌溉需水_mm'))
        except Exception:
            pass
    if irrig_mm is None:
        try:
            wm = rec.get('water_management') if isinstance(rec.get('water_management'), dict) else {}
            irrig_mm = _as_num(wm.get('灌溉需水_mm'))
        except Exception:
            pass

    weather_source = base.get('weather_source')
    weather_station = base.get('weather_station')

    # 基础信息：品种 & 目标产量
    variety = (
        _safe_get(oi, 'plantingVariety')
        or payload.get('plantingVariety')
        or summary.get('栽培品种')
        or summary.get('品种')
        or None
    )

    target_yield_kg_mu = _as_num(_safe_get(oi, 'targetYield'))
    if target_yield_kg_mu is None:
        target_yield_kg_mu = _as_num(payload.get('targetYield'))
    if target_yield_kg_mu is None:
        target_yield_kg_mu = _as_num(summary.get('目标产量'))

    # 产量与应激（kg/亩）
    y_pred_kg_mu = _as_num(summary.get('预测产量_kg每亩'))
    if y_pred_kg_mu is None:
        try:
            y_tbl = tables.get('产量与构成') if isinstance(tables.get('产量与构成'), dict) else {}
            y_pred_kg_mu = _as_num(y_tbl.get('预测产量_kg每亩'))
        except Exception:
            pass

    y_adj_kg_mu = _as_num(summary.get('predicted_yield_adjusted_kg_per_mu'))
    if y_adj_kg_mu is None:
        try:
            y_tbl = tables.get('产量与构成') if isinstance(tables.get('产量与构成'), dict) else {}
            y_adj_kg_mu = _as_num(y_tbl.get('应激调整后预测产量_kg每亩'))
        except Exception:
            pass

    stress_loss_percent = None
    try:
        yd = summary.get('产量推导详情') if isinstance(summary.get('产量推导详情'), dict) else {}
        if not yd:
            yd = summary.get('yield_derivation_detail') if isinstance(summary.get('yield_derivation_detail'), dict) else {}
        loss = yd.get('应激损失百分比')
        if loss is None:
            loss = yd.get('stress_loss_percent')
        if loss is not None:
            stress_loss_percent = float(loss)
    except Exception:
        stress_loss_percent = None

    # 如果 summary 没有损失百分比，则回退到 recommendations.stress_breakdown
    if stress_loss_percent is None:
        try:
            sb = rec.get('stress_breakdown') if isinstance(rec.get('stress_breakdown'), dict) else {}
            loss = sb.get('stress_loss_percent')
            if loss is not None:
                stress_loss_percent = float(loss)
        except Exception:
            pass

    # 如果 summary / rec 都没有损失百分比，默认认为“无应激影响”
    # 这样前端/PDF 不会出现占位符，同时语义合理。
    if stress_loss_percent is None:
        stress_loss_percent = 0.0

    # 气象站点：很多 provider 不提供 station，给一个稳定的展示值
    if not weather_station:
        # 优先使用 weather_source 作为展示，避免 None
        weather_station = weather_source or "N/A"

    # ------------------------------
    # v2 固定契约输出
    # ------------------------------
    out = {
        # 顶层位置字段（契约）
        'location': loc,
        'latitude': lat,
        'longitude': lon,

        # 契约：basic
        'basic': {
            'target_yield_kg_mu': target_yield_kg_mu,
            'variety': variety,
        },

        # 契约：dates
        'dates': {
            'sowing': _safe_get(oi, 'actualSowingDate') or summary.get('播种期') or payload.get('actualSowingDate'),
            'transplant': _safe_get(oi, 'actualTransplantDate') or summary.get('移栽期') or payload.get('actualTransplantDate'),
        },

        # 契约：weather
        'weather': {
            'rain_total_mm': rain_total_mm,
            'avg_temp_C': avg_temp_C,
            'daily_count': daily_count,
        },

        # 契约：water
        'water': {
            'total_irrigation_mm': irrig_mm,
        },

        # 契约：fertilizer
        'fertilizer': {
            'totals_kg_ha': {
                'N': tot_N_ha,
                'P2O5': tot_P_ha,
                'K2O': tot_K_ha,
            },
            'phase_split_kg_ha': fert_split,
        },

        # 契约：warnings
        'warnings': warnings,

        # --- 下面是非契约字段：允许 UI/调试用，但不要在 PDF 模板里依赖它们 ---
        'weather_source': weather_source or None,
        'weather_station': weather_station or None,
        'yield': {
            'predicted_kg_mu': y_pred_kg_mu,
            'stress_loss_percent': stress_loss_percent,
            'adjusted_kg_mu': y_adj_kg_mu,
        },
        'fertilizer_extras': {
            'N_applied_final_kg_ha': n_final,
            'totals_kg_mu': {
                'N': tot_N_mu,
                'P2O5': tot_P_mu,
                'K2O': tot_K_mu,
            },
            'phase_split_kg_mu': phase_split_mu,
        },
        'weather_extras': {
            'cover_range': {'start': start, 'end': end},
            'source': weather_source or None,
            'station': weather_station or None,
        },
    }

    # Mirror stable seed rate for UI convenience (source: tables['播种信息'])
    try:
        tables = plan.get('tables') if isinstance(plan.get('tables'), dict) else {}
        sow = tables.get('播种信息') if isinstance(tables.get('播种信息'), dict) else {}
        if isinstance(sow, dict) and sow.get('播田播种量_公斤每亩') is not None:
            out.setdefault('density', {})
            if isinstance(out.get('density'), dict):
                out['density'].setdefault('sr_kg_per_mu', sow.get('播田播种量_公斤每亩'))
    except Exception:
        pass

    return out
