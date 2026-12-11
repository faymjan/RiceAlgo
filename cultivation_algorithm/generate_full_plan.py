import json
import math
import logging
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, Any
from external_data import integrate_external_payload  # fetch_external_soil not used here
from report_pdf import generate_pdf_report
from artifact_paths import artifact_alias_paths, canonical_task_artifact_path
from config import OUTPUT_DIR
from fertilizer_splitting import (
    DEFAULT_FERTILIZER_DECIMALS,
    DEFAULT_N_STAGE_RATIOS,
    build_default_stage_splits,
    split_amount_exact,
)

# small constant inlined to reduce extra module count
# 说明：本层统一按 kg/ha 真值工作；若外部/历史数据为 15 倍口径，需在 external_data.py 中换算。
FERT_SCALE = 1.0

# Default ratios (kept here to reduce extra small modules)
DEFAULT_NPK_RATIO: dict[str, float] = {"N": 1.0, "P2O5": 0.45, "K2O": 0.8}
DEFAULT_PHASE_RATIO: dict[str, float] = dict(DEFAULT_N_STAGE_RATIOS)

# ---------------------------------------------------------------------------
# 江苏/上海区域农艺安全约束
# ---------------------------------------------------------------------------
# 目标：防止因目标产量、养分利用率、土壤默认参数等组合导致施肥量异常放大。
# 单位统一为 kg/ha；kg/亩 = kg/ha / 15。
# 默认开启，可通过 options.enable_regional_guardrails=false 关闭。
# 可通过 options.regional_fertilizer_caps_kg_ha 覆盖。
REGIONAL_FERTILIZER_CAPS_KG_HA: dict[str, float] = {
    "N": 330.0,      # 22.0 kg/亩
    "P2O5": 150.0,  # 10.0 kg/亩
    "K2O": 270.0,   # 18.0 kg/亩
}

_ENGINE_OUTPUT_DIR = OUTPUT_DIR

# We reuse existing calculation core without modifying model constraints.
from models import InputModel
from calculations import calculate_all, compute_water_management_from_daily

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# CLI / tests compatibility exports
# ---------------------------------------------------------------------------
# 一些 tests 会直接 `from generate_full_plan import save_plan`。
# save_plan 的实现放在 generate_full_plan_legacy.py 中，避免把 CLI 落盘/PDF 逻辑搅进 build_full_plan。
try:
    from generate_full_plan_legacy import save_plan  # type: ignore
    from generate_full_plan_legacy import main  # type: ignore
except Exception:  # pragma: no cover
    save_plan = None  # type: ignore
    main = None  # type: ignore


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def safe_float(v: Any, default: float | None = None) -> float | None:
    """尽力把值转换为 float。

    - 当值缺失/非法/NaN/inf 时返回 default（或 None）。
    """
    try:
        if v is None:
            return default
        f = float(v)
        if not math.isfinite(f):
            return default
        return f
    except Exception:
        return default


def kg_ha_to_kg_mu(v: Any, decimals: int = 3) -> float | None:
    """统一 kg/ha -> kg/亩 的换算与舍入规则，避免各处浮点漂移。"""
    f = safe_float(v)
    if f is None:
        return None
    return round(float(f) / 15.0, decimals)


def deep_get(obj: Any, path: list[Any], default: Any = None) -> Any:
    """安全获取嵌套 dict/list 路径。"""
    cur = obj
    try:
        for k in path:
            if isinstance(cur, dict):
                cur = cur.get(k)
            elif isinstance(cur, list) and isinstance(k, int):
                cur = cur[k]
            else:
                return default
        return default if cur is None else cur
    except Exception:
        return default


def _is_empty_agronomic_value(val: Any) -> bool:
    try:
        if val in (None, "", "-"):
            return True
        if isinstance(val, str) and not val.strip():
            return True
        fv = float(val)
        return fv == 0.0
    except Exception:
        return False


def _compute_agronomic_primitives(plan_original_input: Dict[str, Any]) -> Dict[str, float]:
    """内部权威农学原语计算：只做现实约束 + 结构闭环，不关心对外键名。"""
    try:
        input_target = safe_float(plan_original_input.get("targetYield"), 0.0) or 0.0
        input_avg = safe_float(plan_original_input.get("avgYield3Years"), 0.0) or 0.0
        input_max = safe_float(plan_original_input.get("localMaxYield"), 0.0) or 0.0

        variety_params = plan_original_input.get("varietyParams") or {}
        if not isinstance(variety_params, dict):
            variety_params = {}

        cultivar = plan_original_input.get("cultivar") or {}
        if not isinstance(cultivar, dict):
            cultivar = {}

        gw = safe_float(variety_params.get("GW"), None)
        if gw is None:
            gw = safe_float(cultivar.get("gw"), 0.0)
        gw = gw or 0.0
        opd_wan_mu = safe_float(variety_params.get("OPD"), 0.0) or 0.0

        setting_rate = safe_float(plan_original_input.get("settingRate"), None)
        if setting_rate is None:
            setting_rate = safe_float(variety_params.get("ER"), 85.0)
            if setting_rate is not None and setting_rate > 1.0:
                setting_rate = setting_rate / 100.0
        if setting_rate is None or setting_rate <= 0:
            setting_rate = 0.85
        if setting_rate > 1.0:
            setting_rate = setting_rate / 100.0 if setting_rate <= 100.0 else 0.85
        setting_rate = max(0.01, min(0.99, float(setting_rate)))

        if input_target <= 0 or gw <= 0:
            return {}

        realistic_yield = float(input_target)
        if input_avg > 0:
            realistic_yield = min(realistic_yield, float(input_avg) * 1.20)
        if input_max > 0:
            realistic_yield = min(realistic_yield, float(input_max))

        if opd_wan_mu > 0:
            panicles_wan_mu = float(opd_wan_mu) * 1.8
        else:
            panicles_wan_mu = realistic_yield / 45.0
        panicles_wan_mu = max(0.1, panicles_wan_mu)

        panicles_m2 = panicles_wan_mu * 10000.0 / 666.67
        if panicles_m2 <= 0:
            return {}

        spikelets = (realistic_yield * 100.0) / (panicles_wan_mu * setting_rate * gw)
        if spikelets <= 0:
            return {}

        lai_override = safe_float(plan_original_input.get("maxLAI"), None)
        if lai_override is not None and lai_override > 0:
            lai_max = float(lai_override)
        else:
            lai_max = realistic_yield / 120.0
            lai_max = max(6.0, min(8.5, lai_max))

        basic_seedlings_m2 = (float(opd_wan_mu) * 10000.0 / 666.67) if opd_wan_mu > 0 else 0.0

        return {
            "realistic_yield_mu": round(realistic_yield, 1),
            "panicles_m2": round(panicles_m2, 1),
            "panicles_wan_mu": round(panicles_wan_mu, 2),
            "spikelets_per_panicle": round(spikelets, 1),
            "setting_rate": round(float(setting_rate), 4),
            "gw_g": round(float(gw), 2),
            "lai_max": round(float(lai_max), 2),
            "basic_seedlings_m2": round(basic_seedlings_m2, 2),
            "opd_wan_per_mu": round(float(opd_wan_mu), 3),
            "calculation_basis": "closed_form_agronomic_equation",
        }
    except Exception as e:
        logger.warning("Agronomic primitive computation skipped: %s", e)
        return {}


def derive_agronomic_forward_metrics(plan_original_input: Dict[str, Any]) -> Dict[str, Any]:
    """基于现实约束做产能校准，并正向推演群体与产量结构。"""
    primitives = _compute_agronomic_primitives(plan_original_input)
    if not primitives:
        return {}
    return {
        "realistic_yield_mu": primitives["realistic_yield_mu"],
        "panicles_m2": primitives["panicles_m2"],
        "spikelets_per_panicle": primitives["spikelets_per_panicle"],
        "setting_rate": primitives["setting_rate"],
        "max_lai": round(float(primitives["lai_max"]), 1),
        "gw_g": round(float(primitives["gw_g"]), 1),
        "opd_wan_per_mu": primitives["opd_wan_per_mu"],
        "calculation_basis": "reality_constrained_forward",
    }


def build_population_and_yield_tables(*,
    plan_original_input: Dict[str, Any],
    **_: Any,
) -> dict[str, dict[str, Any]]:
    """兼容薄壳：保留旧调用位点，只以原始输入为单一真实依赖。"""
    return derive_agronomic_indicators(plan_original_input)


def derive_agronomic_indicators(plan_original_input: dict) -> dict:
    """纯函数：基于现实输入，严密推演群体结构与产量构成。"""
    output = {
        "群体指标": {},
        "产量与构成": {},
        "产量推导详情": {},
        "meta": {},
    }

    primitives = _compute_agronomic_primitives(plan_original_input)
    if not primitives:
        return output

    realistic_yield = float(primitives["realistic_yield_mu"])
    panicles_m2 = float(primitives["panicles_m2"])
    panicles_wan_mu = float(primitives["panicles_wan_mu"])
    spikelets = float(primitives["spikelets_per_panicle"])
    lai_max = float(primitives["lai_max"])
    gw = float(primitives["gw_g"])
    setting_rate = float(primitives["setting_rate"])
    basic_seedlings_m2 = float(primitives["basic_seedlings_m2"])

    output["群体指标"] = {
        "目标有效穗数(穗/㎡)": panicles_m2,
        "目标有效穗数_穗每平方米": panicles_m2,
        "LAI最大值": lai_max,
        "估算LAI最大值": lai_max,
        "基本苗数_株每平方米": basic_seedlings_m2,
    }

    output["产量与构成"] = {
        "组成法预测产量 (kg/亩)": realistic_yield,
        "组成法预测产量_kg每亩": realistic_yield,
        "预测产量_kg每亩": realistic_yield,
        "应激调整后预测产量_kg每亩": realistic_yield,
        "亩穗数_万每亩": panicles_wan_mu,
        "有效穗数_穗每平方米": panicles_m2,
        "有效穗数_株每平方米": panicles_m2,
        "基本苗数_株每平方米": basic_seedlings_m2,
        "每穗粒数_粒每穗": spikelets,
        "每穗粒数 (粒/穗)": spikelets,
        "千粒重_g每1000粒": gw,
        "千粒重_g每千粒": gw,
        "千粒重 (g)": gw,
        "结实率": setting_rate,
        "估算结实率_组成法": setting_rate,
    }

    output["产量推导详情"] = {
        "有效穗数_株每平方米": panicles_m2,
        "每穗粒数_粒每穗": spikelets,
        "估算结实率_组成法": setting_rate,
        "千粒重_g": gw,
        "千粒重_g每千粒": gw,
        "组成法预测产量_kg每亩": realistic_yield,
        "应激调整后预测产量_kg每亩": realistic_yield,
        "亩穗数_万每亩": panicles_wan_mu,
        "产能校准预测产量_kg每亩": realistic_yield,
        "群体推演依据": "closed_form_agronomic_equation",
    }

    output["meta"] = {**primitives}

    return output
# ---------------------------------------------------------------------------
# Helper: normalize front-end (Chinese) payload so it can pass into InputModel.
# ---------------------------------------------------------------------------

def normalize_payload(raw: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(raw)  # shallow copy

    target_yield = safe_float(data.get("targetYield"))
    if target_yield is not None and target_yield < 0:
        raise ValueError("targetYield 必须大于或等于 0（单位 kg/亩）")
    latitude = safe_float(data.get("latitude", data.get("lat")))
    longitude = safe_float(data.get("longitude", data.get("lon")))
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        raise ValueError("latitude 必须在 -90 到 90 之间")
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        raise ValueError("longitude 必须在 -180 到 180 之间")

    # weatherStartYear: allow '常年' -> omit so Pydantic accepts None
    wsy = data.get("weatherStartYear")
    if isinstance(wsy, str) and not wsy.isdigit():
        data.pop("weatherStartYear", None)

    # plantingSystem: map Chinese -> allowed enum values (direct/transplant)
    ps = data.get("plantingSystem")
    if isinstance(ps, str):
        if "插" in data.get("plantingMethod", ""):  # machine transplant implies transplant
            data["plantingSystem"] = "transplant"
        elif ps in ("直播", "直播稻"):
            data["plantingSystem"] = "direct"
        else:
            # default to transplant for single-season rice context
            data["plantingSystem"] = "transplant"

    # If actualTransplantDate is provided but plantingMethod/plantingSystem is missing, infer transplant
    if data.get("actualTransplantDate") and not data.get("plantingMethod"):
        data["plantingMethod"] = "机插"
    if data.get("actualTransplantDate") and not data.get("plantingSystem"):
        data["plantingSystem"] = "transplant"

    # Provide cultivar defaults if missing gw / panicle_grain_number.
    # Red-line: do NOT fabricate non-weather inputs. If cultivar parameters are required,
    # the caller must supply them (e.g., filled from DB).
    cultivar = data.get("cultivar") or {}
    data["cultivar"] = cultivar

    # targetYield already accepted (kg/mu). Keep as is; root_validator converts.

    # ---- varietyParams -> cultivar (for SR formula inputs) ----
    # Frontend may send a compact varietyParams block with:
    # SP (seed purity), GR (germination), ER (emergence), GW (thousand grain weight, g/1000), OPD (plants/m2)
    vp = data.get("varietyParams")
    if isinstance(vp, dict):
        cultivar = data.get("cultivar") or {}
        if not isinstance(cultivar, dict):
            cultivar = {}
        # Map GW into cultivar.gw
        if "GW" in vp and "gw" not in cultivar:
            cultivar["gw"] = vp.get("GW")
        # Store SR formula inputs in standard locations
        for k_src, k_dst in [("SP", "SP"), ("GR", "GR"), ("ER", "ER"), ("OPD", "OPD")]:
            if k_src in vp and k_dst not in cultivar:
                cultivar[k_dst] = vp.get(k_src)
        data["cultivar"] = cultivar

    # ---- Seed purity / germination / emergence (for core density design) ----
    # 规则：只做“来源打通”，不做默认造数。
    # 优先级：payload 顶层字段 > varietyParams > cultivar(兼容写法)
    # 若三者都没有，则保持缺失，让上层明确报缺失。
    try:
        # NOTE: calculations.InputModel 通过 alias 接收 seedPurity/germinationRate/emergenceRate
        if data.get('seedPurity') is None:
            if isinstance(vp, dict) and vp.get('SP') is not None:
                data['seedPurity'] = vp.get('SP')
            else:
                cult0 = data.get('cultivar') if isinstance(data.get('cultivar'), dict) else {}
                if isinstance(cult0, dict) and cult0.get('SP') is not None:
                    data['seedPurity'] = cult0.get('SP')

        if data.get('germinationRate') is None:
            if isinstance(vp, dict) and vp.get('GR') is not None:
                data['germinationRate'] = vp.get('GR')
            else:
                cult0 = data.get('cultivar') if isinstance(data.get('cultivar'), dict) else {}
                if isinstance(cult0, dict) and cult0.get('GR') is not None:
                    data['germinationRate'] = cult0.get('GR')

        # emergenceRate：InputModel 有默认 0.8，但这里也允许外部显式给出
        if data.get('emergenceRate') is None:
            if isinstance(vp, dict) and vp.get('ER') is not None:
                data['emergenceRate'] = vp.get('ER')
            else:
                cult0 = data.get('cultivar') if isinstance(data.get('cultivar'), dict) else {}
                if isinstance(cult0, dict) and cult0.get('ER') is not None:
                    data['emergenceRate'] = cult0.get('ER')
    except Exception:
        pass


    # Non-weather defaults are forbidden by red-line in production.
    # For backwards compatibility in demo/tests, allow explicit opt-in via options.allow_non_weather_defaults=true.
    options = data.get('options') or {}
    allow_non_weather_defaults = bool(options.get('allow_non_weather_defaults')) if isinstance(options, dict) else False

    cultivar = data.get("cultivar") or {}
    if allow_non_weather_defaults:
        # Minimal cultivar defaults needed by core validators
        if "gw" not in cultivar:
            cultivar["gw"] = 25.0
        if "panicle_grain_number" not in cultivar:
            cultivar["panicle_grain_number"] = 120

        # Minimal density-design inputs: allow seed purity / germination / emergence defaults
        # (These are required by core density formula in tests/CLI, but forbidden as implicit production defaults.)
        data.setdefault('seedPurity', 98.0)
        data.setdefault('germinationRate', 90.0)
        data.setdefault('emergenceRate', 85.0)

    data["cultivar"] = cultivar

    # ---- 顶层 Na/Ns/k_na/n_ns/t_days 同步到 cultivar（避免静默丢弃） ----
    cultivar = data.get("cultivar") or {}
    if not isinstance(cultivar, dict):
        cultivar = {}
    for _k in ("Na", "Ns", "k_na", "n_ns", "t_days"):
        if data.get(_k) is not None and cultivar.get(_k) is None:
            cultivar[_k] = data.get(_k)
    data["cultivar"] = cultivar

    # ---- 显式校验必需参数（生产环境不允许自动默认） ----
    _allow_defaults = bool((data.get('options') or {}).get('allow_non_weather_defaults'))
    if not _allow_defaults:
        _missing_params: list[str] = []
        if safe_float(data.get('seedPurity')) is None:
            _missing_params.append('seedPurity/SP（种子纯净度）')
        if safe_float(data.get('germinationRate')) is None:
            _missing_params.append('germinationRate/GR（发芽率）')
        if safe_float(data.get('emergenceRate')) is None:
            _missing_params.append('emergenceRate/ER（出苗率）')
        _cult_check = data.get('cultivar') if isinstance(data.get('cultivar'), dict) else {}
        _vp_check = data.get('varietyParams') if isinstance(data.get('varietyParams'), dict) else {}
        if safe_float(_cult_check.get('gw')) is None and safe_float(_vp_check.get('GW')) is None:
            _missing_params.append('cultivar.gw/varietyParams.GW（千粒重）')
        if _missing_params:
            raise ValueError(
                f"缺少播种量计算必需参数：{', '.join(_missing_params)}。"
                "请由前端或品种库提供，不允许生产环境自动默认。"
            )

    return data

# ---------------------------------------------------------------------------
# Growth stage timeline estimation
# ---------------------------------------------------------------------------

def estimate_growth_stages(
    sowing_date: datetime,
    transplant_date: datetime | None,
    total_days: int,
    *,
    daily: list[dict] | None = None,
    emergence_window_days: int = 5,
) -> Dict[str, Dict[str, Any]]:
    """Distribute total growth days into typical rice phenological phases.

    说明（按报告展示口径补齐物候节点）：
    - seedling_emergence（出苗）：用积温近似，缺日序列时用平均温度估算天数。
    - booting（孕穗）：位于 panicle_initiation 与 heading_flowering 之间，用固定比例切点。
    - transplant（移栽）：若提供实际移栽期，作为硬锚点。
    - greenup（缓苗/返青）：移栽后 bn 天进入返青；为最小改动，直接把 tillering.start_date 对齐到 greenup_date。
    """
    # Ensure minimum sensible duration
    td = max(80, total_days)
    ratios = {
        "seedling": 0.20,
        "tillering": 0.25,
        "panicle_initiation": 0.20,
        "heading_flowering": 0.10,
        "grain_filling": 0.20,
        "maturity": 0.05,
    }
    # Adjust ratios to sum to 1.0 exactly (avoid float drift)
    total_ratio = sum(ratios.values())
    for k in ratios:
        ratios[k] = ratios[k] / total_ratio

    current = sowing_date
    stages: Dict[str, Dict[str, Any]] = {}

    def add_stage(key: str, days: int):
        nonlocal current
        start = current
        end = start + timedelta(days=days)
        stages[key] = {
            "start_date": start.date().isoformat(),
            "end_date": end.date().isoformat(),
            "duration_days": days,
        }
        current = end

    for name, ratio in ratios.items():
        dur = int(round(td * ratio))
        add_stage(name, dur)

    # Adjust last stage end to align with sowing + total_days
    final_target_end = sowing_date + timedelta(days=td)
    stages["maturity"]["end_date"] = final_target_end.date().isoformat()
    stages["maturity"]["duration_days"] = (
        final_target_end.date() - datetime.fromisoformat(stages["maturity"]["start_date"]).date()
    ).days

    # ---- 补齐报告所需节点：出苗（seedling_emergence）----
    # 积温法（无逐日数据时用平均温度近似）
    tb = 10.0
    gdd_emerge = 50.0
    # 出苗均温：优先使用播种后前 N 天的真实逐日气温（tmean_c/temp_C）。
    t_mean = 24.0
    try:
        temps: list[float] = []
        if isinstance(daily, list) and daily:
            # 前 N 天均温；若 daily 不是从播种日开始（含 buffer），也能作为近似。
            n = max(1, int(emergence_window_days or 5))
            for d in daily[:n]:
                if not isinstance(d, dict):
                    continue
                v = d.get('tmean_c')
                if v is None:
                    v = d.get('temp_C')
                if v is None:
                    continue
                temps.append(float(v))
        if temps:
            t_mean = sum(temps) / len(temps)
        t_mean = float(t_mean)
    except Exception:
        t_mean = 24.0
    gdd_day = max(0.0, t_mean - tb)
    if gdd_day <= 0:
        emerge_days = 7
    else:
        emerge_days = int((gdd_emerge + gdd_day - 1e-9) // gdd_day)
        if (gdd_emerge % gdd_day) > 1e-9:
            emerge_days += 1
    emerge_days = max(3, min(12, emerge_days))
    emergence_date = sowing_date + timedelta(days=emerge_days)
    stages["seedling_emergence"] = {"date": emergence_date.date().isoformat(), "duration_days": 0}

    # ---- 插入移栽节点（transplant）并做缓苗/返青对齐 ----
    if transplant_date:
        stages["transplant"] = {
            "date": transplant_date.date().isoformat(),
            "leaf_age": 0.0,
        }

        # 让苗期明确结束于移栽日（时间轴不打架）
        if "seedling" in stages:
            stages["seedling"]["end_date"] = transplant_date.date().isoformat()
            try:
                s0 = datetime.fromisoformat(stages["seedling"]["start_date"]).date()
                stages["seedling"]["duration_days"] = max(0, (transplant_date.date() - s0).days)
            except Exception:
                pass

        # bn（缓苗期天数）做成规则表：最小改动实现
        # 可从 raw_input/breedingMethod 进一步细分，但在此函数内只看 transplant_date 是否存在
        bn = 3  # 机插最常见
        greenup_date = transplant_date + timedelta(days=bn)

        # 不单独新增 greenup 阶段，直接把 tillering.start_date 对齐到 greenup_date
        if "tillering" in stages:
            try:
                till_end = datetime.fromisoformat(stages["tillering"]["end_date"])  # datetime
            except Exception:
                till_end = greenup_date + timedelta(days=max(1, int(stages["tillering"].get("duration_days", 1))))

            stages["tillering"]["start_date"] = greenup_date.date().isoformat()
            stages["tillering"]["end_date"] = till_end.date().isoformat()
            stages["tillering"]["duration_days"] = max(0, (till_end.date() - greenup_date.date()).days)

    # ---- 补齐孕穗（booting）：位于拔节与抽穗之间 ----
    if "panicle_initiation" in stages and "heading_flowering" in stages:
        try:
            pi_start = datetime.fromisoformat(stages["panicle_initiation"]["start_date"]).date()
            hf_start = datetime.fromisoformat(stages["heading_flowering"]["start_date"]).date()
            d_pi = max(1, (hf_start - pi_start).days)
            p = 0.6
            booting_date = pi_start + timedelta(days=int(round(p * d_pi)))
            stages["booting"] = {"date": booting_date.isoformat(), "duration_days": 0}
        except Exception:
            # 保底：给个可展示的日期，不让 PDF 空
            stages["booting"] = {"date": stages["panicle_initiation"].get("start_date"), "duration_days": 0}

    return stages

# ---------------------------------------------------------------------------
# Fertilizer & soil placeholders (since not in incoming payload)
# ---------------------------------------------------------------------------

def default_soil_section() -> Dict[str, Any]:
    return {
        "soil_type": "壤土",  # placeholder
        "soil_moisture_g_per_kg": 20.0,  # simulated
        "total_n_g_per_kg": 1.4,  # simulated
        "total_p_mg_per_kg": 25.0,
        "total_k_mg_per_kg": 90.0,
        "organic_matter_g_per_kg": 30.0,
    }

def compute_mineralization(om_g_per_kg: float, mean_temp: float) -> float:
    """简易土壤氮素矿化量估算 (kg/ha): 用有机质 * (0.1 + T/300) * 10 作为启发式.
    om_g_per_kg: 有机质 g/kg
    mean_temp: 平均气温 (°C)
    返回值保留两位小数.
    """
    if om_g_per_kg is None:
        return 0.0
    return round(om_g_per_kg * (0.1 + (mean_temp or 20) / 300.0) * 10.0, 2)

def _normalize_positive_ratio(mapping: dict, *, keys: list[str], default: dict[str, float]) -> dict[str, float]:
    """归一化用户提供的比例/权重。

    语义约定：
    - 对 NPK 比例输入：tests/前端把它当作“以 N 为基准的倍数”（N=1 基线），不是必须 sum=1 的份额。
      例如 {N:1,P2O5:0.45,K2O:0.8}。
      因此这里不做 sum=1 归一化，只校验正数后，把 N 缩放为 1.0。
    - 对阶段比例输入：tests/前端把它当作权重/份额，需要归一化到 sum=1。

    回退规则：任何 <=0/NaN/inf/缺字段 都回退到 default。
    """
    try:
        out: dict[str, float] = {}
        for k in keys:
            v = mapping.get(k, default.get(k))
            if v is None:
                raise ValueError("ratio value is None")
            fv = float(v)
            if (not math.isfinite(fv)) or fv <= 0:
                raise ValueError("ratio must be finite and > 0")
            out[k] = fv

        # NPK ratio: normalize by N baseline, not by sum.
        if "N" in keys:
            n = float(out.get("N") or 0.0)
            if (not math.isfinite(n)) or n <= 0:
                raise ValueError("N must be finite and > 0")
            return {k: out[k] / n for k in keys}

        # Phase ratio: normalize to sum=1
        s = sum(out.values())
        if s <= 0 or (not math.isfinite(s)):
            raise ValueError("ratio sum must be finite and > 0")
        return {k: out[k] / s for k in keys}
    except Exception:
        # default already expected sane
        if "N" in keys:
            n0 = float(default.get("N") or 1.0)
            if not math.isfinite(n0) or n0 <= 0:
                n0 = 1.0
            return {k: float(default[k]) / n0 for k in keys}
        s = sum(default.values()) or 1.0
        return {k: float(default[k]) / s for k in keys}


def _split_amount_exact(total: float, ratios: dict[str, float], *, decimals: int = 1) -> dict[str, float]:
    """兼容旧调用位点：委托给共享的精确拆分实现。"""
    return split_amount_exact(total, ratios, decimals=decimals)


def compute_fertilizer_plan(
    recommended_N: float | None,
    *,
    base_N_for_ratio: float | None = None,
    npk_ratio: dict[str, float] | None = None,
    phase_ratio: dict[str, float | None] | None,
    decimals: int = DEFAULT_FERTILIZER_DECIMALS,
    n_utilization: float | None = None,
    p_utilization: float | None = None,
    k_utilization: float | None = None,
    options: dict[str, Any] | None = None,
) -> dict:
    """生成 N/P2O5/K2O 施肥总量及阶段拆分。

    约定（和 tests 一致）：
    - npk_ratio 是“以 N 为基准的比例”（N=1），不是必须和为 1 的 share。
      例如：N:P2O5:K2O = 1:0.45:0.8
    - phase_ratio 是阶段权重，会被归一化到和=1。

    四舍五入策略：
    - N 总量先四舍五入到 `decimals`。
    - P/K 基于“ratio 基准 N（已四舍五入）”进行换算，并保证拆分求和精确等于总量（同精度）。
    """
    # ---- recommended_N 兜底：None/异常/负数都视为 0 ----
    try:
        n_total = float(recommended_N) if recommended_N is not None else 0.0
    except Exception:
        n_total = 0.0
    if n_total < 0:
        n_total = 0.0

    try:
        base_n = float(base_N_for_ratio) if base_N_for_ratio is not None else n_total
    except Exception:
        base_n = n_total
    if base_n < 0:
        base_n = 0.0

    # ---- 比例（允许 options 覆盖）----
    # npk_ratio：按 N=1 基准归一化（不按 sum=1）
    r_npk = _normalize_positive_ratio(
        npk_ratio or {},
        keys=["N", "P2O5", "K2O"],
        default=DEFAULT_NPK_RATIO,
    )

    n_total_r = round(n_total, decimals)
    base_n_r = round(base_n, decimals)

    # ---- 江苏/上海区域施肥安全约束：先约束 N，再按比例推 P/K ----
    options = options or {}
    regional_cap_notes: list[str] = []
    regional_guardrails_enabled = bool(options.get("enable_regional_guardrails", True))

    regional_caps = dict(REGIONAL_FERTILIZER_CAPS_KG_HA)
    custom_caps = options.get("regional_fertilizer_caps_kg_ha")
    if isinstance(custom_caps, dict):
        for _k in ("N", "P2O5", "K2O"):
            try:
                _v = custom_caps.get(_k)
                if _v is not None and float(_v) > 0:
                    regional_caps[_k] = float(_v)
            except Exception:
                pass

    if regional_guardrails_enabled:
        _n_cap = float(regional_caps.get("N", REGIONAL_FERTILIZER_CAPS_KG_HA["N"]))
        if n_total_r > _n_cap:
            regional_cap_notes.append(
                f"江苏/上海区域施肥上限已启用：N 从 {n_total_r} kg/ha 下调至 {_n_cap} kg/ha"
            )
            n_total_r = round(_n_cap, decimals)
        if base_n_r > _n_cap:
            base_n_r = round(_n_cap, decimals)

    def _norm_util(v: float | None) -> float | None:
        try:
            if v is None:
                return None
            fv = float(v)
            if fv > 1.0:
                fv = fv / 100.0
            if fv <= 0:
                return None
            return fv
        except Exception:
            return None

    n_util = _norm_util(n_utilization)
    p_util = _norm_util(p_utilization)
    k_util = _norm_util(k_utilization)
    apply_util = (n_util is not None) or (p_util is not None) or (k_util is not None)
    if apply_util:
        if n_util is None:
            n_util = 1.0
        if p_util is None:
            p_util = 0.3
        if k_util is None:
            k_util = 0.5

    p_ratio = float(r_npk.get("P2O5", DEFAULT_NPK_RATIO["P2O5"]))
    k_ratio = float(r_npk.get("K2O", DEFAULT_NPK_RATIO["K2O"]))

    # 对外输出契约：P/K 总量应与最终展示的 N 总量保持同一比例基准，避免 summary/table 口径分裂。
    ratio_base_n_r = n_total_r if n_total_r > 0 else base_n_r
    p_total_r = round(ratio_base_n_r * p_ratio, decimals)
    k_total_r = round(ratio_base_n_r * k_ratio, decimals)

    # ---- 江苏/上海区域施肥安全约束：P/K 二次兜底 ----
    if regional_guardrails_enabled:
        _p_cap = float(regional_caps.get("P2O5", REGIONAL_FERTILIZER_CAPS_KG_HA["P2O5"]))
        _k_cap = float(regional_caps.get("K2O", REGIONAL_FERTILIZER_CAPS_KG_HA["K2O"]))

        # Preserve an explicitly requested N:P2O5:K2O ratio without relaxing any
        # regional nutrient ceiling.  The tightest ceiling scales the shared N
        # basis down first; clipping P/K independently would silently change the
        # accepted request contract.
        ratio_limited_n = n_total_r
        if p_ratio > 0:
            ratio_limited_n = min(ratio_limited_n, _p_cap / p_ratio)
        if k_ratio > 0:
            ratio_limited_n = min(ratio_limited_n, _k_cap / k_ratio)
        ratio_limited_n = round(max(0.0, ratio_limited_n), decimals)
        if ratio_limited_n < n_total_r:
            regional_cap_notes.append(
                "区域养分上限已按请求的 N:P2O5:K2O 比例联动缩放施肥总量"
            )
            n_total_r = ratio_limited_n
            ratio_base_n_r = ratio_limited_n
            p_total_r = round(ratio_base_n_r * p_ratio, decimals)
            k_total_r = round(ratio_base_n_r * k_ratio, decimals)

        if p_total_r > _p_cap:
            regional_cap_notes.append(
                f"江苏/上海区域施肥上限已启用：P2O5 从 {p_total_r} kg/ha 下调至 {_p_cap} kg/ha"
            )
            p_total_r = round(_p_cap, decimals)

        if k_total_r > _k_cap:
            regional_cap_notes.append(
                f"江苏/上海区域施肥上限已启用：K2O 从 {k_total_r} kg/ha 下调至 {_k_cap} kg/ha"
            )
            k_total_r = round(_k_cap, decimals)

    # phase_ratio：权重归一化
    r_phase = _normalize_positive_ratio(
        phase_ratio or {},
        keys=["基施", "分蘖肥", "穗肥"],
        default=DEFAULT_PHASE_RATIO,
    )
    phase_ratio_out = {k: round(v, 4) for k, v in r_phase.items()}

    use_stage_efficiency = False
    try:
        options = options or {}
        use_stage_efficiency = bool(options.get('use_stage_efficiency_correction', False))
    except Exception:
        use_stage_efficiency = False

    def split(total_r: float, nutrient: str) -> dict[str, float]:
        if nutrient == "N":
            return _split_amount_exact(total_r, r_phase, decimals=decimals)
        return build_default_stage_splits({nutrient: total_r}, decimals=decimals).get(nutrient, {})

    n_stage_split = split(n_total_r, "N")
    if use_stage_efficiency:
        n_basal_raw = n_total_r * float(r_phase.get("基施", DEFAULT_PHASE_RATIO["基施"]))
        n_tillering_raw = n_total_r * float(r_phase.get("分蘖肥", DEFAULT_PHASE_RATIO["分蘖肥"]))
        n_panicle_raw = n_total_r * float(r_phase.get("穗肥", DEFAULT_PHASE_RATIO["穗肥"]))

        basal_compensation = n_basal_raw * 0.15
        n_basal_raw += basal_compensation
        n_panicle_raw = max(0.0, n_panicle_raw - basal_compensation)

        n_basal = round(n_basal_raw, decimals)
        n_tillering = round(n_tillering_raw, decimals)
        n_panicle = round(max(0.0, n_total_r - n_basal - n_tillering), decimals)

        n_stage_split = {"基施": n_basal, "分蘖肥": n_tillering, "穗肥": n_panicle}

    ratio_str = f"1:{round(float(r_npk.get('P2O5', 0.0)), 4)}:{round(float(r_npk.get('K2O', 0.0)), 4)}"

    return {
        "总量": {"N": n_total_r, "P2O5": p_total_r, "K2O": k_total_r},
        "阶段拆分": {"N": n_stage_split, "P2O5": split(p_total_r, "P2O5"), "K2O": split(k_total_r, "K2O")},
        "比例": phase_ratio_out,
        "N_P_K_比": ratio_str,
        "区域施肥约束": {
            "enabled": bool(regional_guardrails_enabled),
            "region": "江苏/上海",
            "caps_kg_ha": regional_caps,
            "caps_kg_mu": {k: round(v / 15.0, 3) for k, v in regional_caps.items()},
            "notes": regional_cap_notes,
        },
        "warnings": regional_cap_notes,
    }


def _collect_output_base_fields(raw_input: Dict[str, Any], soil_info: Dict[str, Any], soil_test: Dict[str, Any]) -> Dict[str, Any]:
    def _pick(*vals: Any) -> Any:
        for v in vals:
            if v not in (None, '', '-', '—'):
                return v
        return None
    lat = safe_float(_pick(raw_input.get('latitude'), raw_input.get('lat')))
    lon = safe_float(_pick(raw_input.get('longitude'), raw_input.get('lon')))
    loc = _pick(raw_input.get('location'), raw_input.get('city'), raw_input.get('region'), raw_input.get('siteName'))
    if not loc and lat is not None and lon is not None:
        loc = f"{lat},{lon}"
    return {
        'lat': lat,
        'lon': lon,
        'loc': loc,
        'field_name': _pick(raw_input.get('decisionField'), raw_input.get('fieldName'), raw_input.get('plotName')) or 'UNRESOLVED',
        'prev_harvest_period': _pick(raw_input.get('previousCropHarvestDate'), raw_input.get('previousHarvestDate'), raw_input.get('prevCropHarvestDate'), raw_input.get('prevHarvestPeriod'), raw_input.get('前茬收获期')) or 'UNKNOWN',
        'prev_crop': _pick(raw_input.get('previousCrop'), raw_input.get('prevCrop'), raw_input.get('前茬作物')) or 'UNKNOWN',
        'soil_type_val': _pick(raw_input.get('soilType'), raw_input.get('土壤类型'), soil_info.get('soil_type'), soil_info.get('soilType')) or 'UNKNOWN',
        'organic_matter_val': safe_float(_pick(raw_input.get('organicMatter'), raw_input.get('organicMatter_g_per_kg'), raw_input.get('organic_matter_g_per_kg'), soil_info.get('organic_matter_g_per_kg'))),
        'total_n_val': safe_float(_pick(raw_input.get('totalNitrogen'), raw_input.get('total_n_g_per_kg'), soil_info.get('total_n_g_per_kg'))),
        'soil_test_out': {
            '碱解氮含量_mg_per_kg': safe_float(_pick(soil_test.get('alkali_hydrolyzable_n_mg_per_kg'), soil_test.get('alkaliHydrolyzableN'))),
            '速效氮含量_mg_per_kg': safe_float(_pick(soil_test.get('available_n_mg_per_kg'), soil_test.get('availableN'))),
            '有效磷含量_mg_per_kg': safe_float(_pick(soil_test.get('available_p_mg_per_kg'), soil_test.get('availableP'))),
            '有效钾含量_mg_per_kg': safe_float(_pick(soil_test.get('available_k_mg_per_kg'), soil_test.get('availableK'))),
        },
    }


def _build_summary_block(*, raw_input: Dict[str, Any], ty_val: Any, predicted_yield_components_kg_per_mu: Any, predicted_yield_used_kg_per_mu: Any, mu_panicles_wan: Any, opd: Any, agronomic_population: Dict[str, Any], authoritative_agronomic: Dict[str, Any], fert_total: Dict[str, Any], N_applied_final_kg_ha: Any, soil_n_supply_estimate: Any, soil_n_supply_source: Any, N_soil_adjusted_kg_ha: Any, stress_adjusted_recommended_N: Any, mean_temp_assumed: Any, weather_info: Dict[str, Any], humidity_assumed: Any, mineralization_val: Any, stage_summary_list: Any, cumulative_gdd_all: Any, fert_npk_ratio_str: Any, fert_ratio: Dict[str, Any], _water_mm: Any, total_rain: Any, options: Dict[str, Any]) -> Dict[str, Any]:
    realistic_yield = safe_float(
        authoritative_agronomic.get('realistic_yield_mu') if isinstance(authoritative_agronomic, dict) else None,
        safe_float(
            predicted_yield_used_kg_per_mu,
            safe_float(
                predicted_yield_components_kg_per_mu,
                safe_float(ty_val, 0.0) or 0.0,
            ) or 0.0,
        ) or 0.0
    ) or 0.0
    effective_panicles_m2 = safe_float(
        (agronomic_population or {}).get('目标有效穗数(穗/㎡)'),
        safe_float((authoritative_agronomic or {}).get('panicles_m2'), 0.0) or 0.0,
    ) or 0.0
    basic_seedlings_m2 = safe_float(
        (agronomic_population or {}).get('基本苗数_株每平方米'),
        safe_float(
            (authoritative_agronomic or {}).get('basic_seedlings_m2'),
            safe_float(opd, 0.0) or 0.0,
        ) or 0.0,
    ) or 0.0

    target_t_ha = (safe_float(ty_val, 0.0) or 0.0) * 0.015
    predicted_t_ha = (safe_float(realistic_yield, 0.0) or 0.0) * 0.015
    basic_seedlings_ha = round(float(basic_seedlings_m2) * 10000.0, 1)

    solar_ref = safe_float(weather_info.get('solar_MJ_m2')) if isinstance(weather_info, dict) else None
    if solar_ref is None and isinstance(weather_info, dict) and isinstance(weather_info.get('daily'), list):
        try:
            vals = [safe_float(d.get('solar_MJ_m2')) for d in weather_info.get('daily') if isinstance(d, dict)]
            vals = [v for v in vals if v is not None]
            if vals:
                solar_ref = sum(vals) / len(vals)
        except Exception:
            solar_ref = None
    if solar_ref is None:
        solar_ref = 0.0

    cultivar_name = raw_input.get('plantingVariety') or raw_input.get('varietyName') or raw_input.get('variety') or ""
    breeding_method = raw_input.get('breedingMethod') or ""

    return {
        '决策地点': raw_input.get('location') or raw_input.get('city') or raw_input.get('region'),
        '播种期': raw_input.get('actualSowingDate') or raw_input.get('sowingDate'),
        '移栽期': raw_input.get('actualTransplantDate') or raw_input.get('transplantDate'),
        '育秧方式': breeding_method,
        '栽培品种': cultivar_name,
        '目标产量_kg每亩': safe_float(ty_val, 0.0) or 0.0,
        '目标产量_t每公顷': round(float(target_t_ha), 3),
        '适宜播种量_株每公顷': basic_seedlings_ha,
        '预测产量_kg每亩': realistic_yield,
        '预测产量_t每公顷': round(float(predicted_t_ha), 3),
        'recommended_N_final_kg_ha': safe_float(N_applied_final_kg_ha, 0.0) or 0.0,
        '总氮施用量_kg每公顷': safe_float((fert_total or {}).get('N'), 0.0) or 0.0,
        'soil_n_supply_estimate_kg_ha': safe_float(soil_n_supply_estimate, 0.0) or 0.0,
        'soil_n_supply_source': soil_n_supply_source,
        'N_soil_adjusted_kg_ha': safe_float(N_soil_adjusted_kg_ha, 0.0) or 0.0,
        '土壤供氮估算_kg每公顷': safe_float(soil_n_supply_estimate, 0.0) or 0.0,
        '调整后推荐N_kg每公顷': safe_float(N_soil_adjusted_kg_ha, 0.0) or 0.0,
        'N_stress_adjusted_kg_ha': safe_float(stress_adjusted_recommended_N, safe_float(N_applied_final_kg_ha, 0.0) or 0.0) or 0.0,
        '亩穗数_万每亩': safe_float(mu_panicles_wan, 0.0) or 0.0,
        '适宜基本苗数_株每平方米': basic_seedlings_m2,
        '目标有效穗数_穗每平方米': effective_panicles_m2,
        '群体LAI最大值': safe_float((agronomic_population or {}).get('LAI最大值'), safe_float((authoritative_agronomic or {}).get('lai_max'))),
        '气候_平均气温_C': safe_float(mean_temp_assumed, 0.0) or 0.0,
        '气候_平均相对湿度_%': safe_float(humidity_assumed, 0.0) or 0.0,
        '气候_参考光照_MJm2': round(float(solar_ref), 3),
        '土壤氮素矿化量_TTMN_kg每公顷': safe_float(mineralization_val, 0.0) or 0.0,
        'mean_temp_C': safe_float(mean_temp_assumed),
        'humidity_assumed_percent': safe_float(humidity_assumed),
        'mineralization_estimate_kg_ha': safe_float(mineralization_val),
        'growth_stage_summary': stage_summary_list if isinstance(stage_summary_list, list) else [],
        '阶段汇总': stage_summary_list if isinstance(stage_summary_list, list) else [],
        'cumulative_gdd_all': safe_float(cumulative_gdd_all),
        'fertilizer_ratio_total': fert_npk_ratio_str,
        'fertilizer_ratio_phase': fert_ratio if isinstance(fert_ratio, dict) else {},
        '肥料比例_N_P2O5_K2O': fert_npk_ratio_str,
        '肥料阶段分配比例': fert_ratio if isinstance(fert_ratio, dict) else {},
        'weather_digest': {
            'rain_total_mm': safe_float(total_rain, 0.0) or 0.0,
            'avg_temp_C': safe_float(mean_temp_assumed),
            'provider': deep_get(weather_info, ['digest', 'provider'], default=weather_info.get('provider') if isinstance(weather_info, dict) else None),
            'requested_range': deep_get(weather_info, ['digest', 'requested_range'], default={}) or {},
            'require_daily': True,
            'strict_weather': bool(options.get('strict_weather', False)) if isinstance(options, dict) else False,
        },
        'water_management_digest': {
            'irrigation_mm': safe_float(_water_mm),
            'rain_total_mm': safe_float(total_rain),
            'total_water_mm': (safe_float(_water_mm, 0.0) or 0.0) + (safe_float(total_rain, 0.0) or 0.0),
        },
        '灌溉需水_mm': safe_float(_water_mm, 0.0) or 0.0,
        'yield_derivation_detail': {
            '有效穗数_株每平方米': effective_panicles_m2,
            '每穗粒数_粒每穗': safe_float((authoritative_agronomic or {}).get('spikelets_per_panicle')),
            '估算结实率_组成法': safe_float((authoritative_agronomic or {}).get('setting_rate')),
            '千粒重_g': safe_float((authoritative_agronomic or {}).get('gw_g')),
            '千粒重_g每千粒': safe_float((authoritative_agronomic or {}).get('gw_g')),
            '组成法预测产量_kg每亩': realistic_yield,
            '亩穗数_万每亩': safe_float(mu_panicles_wan, 0.0) or 0.0,
            '环境应激因子': None,
        },
        'applied_fertilizer_totals_kg_ha': {
            'N': safe_float((fert_total or {}).get('N'), 0.0) or 0.0,
            'P2O5': safe_float((fert_total or {}).get('P2O5'), 0.0) or 0.0,
            'K2O': safe_float((fert_total or {}).get('K2O'), 0.0) or 0.0,
        },
        'options_digest': options if isinstance(options, dict) else {},
    }


def _build_recommendations_and_diagnostics(*, fertilizer_plan: Dict[str, Any], fert_ratio: Dict[str, Any], fert_total: Dict[str, Any], stress_breakdown_final: Dict[str, Any], N_base_kg_ha: Any, soil_n_supply_estimate: Any, N_soil_adjusted_kg_ha: Any, stress_adjusted_recommended_N: Any, N_applied_final_kg_ha: Any, fert_adjust_msg: Any, total_rain: Any, _water_mm: Any, predicted_yield_used_kg_per_mu: Any, predicted_yield_components_kg_per_mu: Any, ty_val: Any, diagnostics: Any, weather_info: Dict[str, Any], soil_n_supply_source: Any, adjusted_yield_components_kg_per_mu: Any, y_components_kg_per_mu: Any, authoritative_agronomic: Dict[str, Any], optimization_block: Any) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    irrigation_mm = safe_float(_water_mm, 0.0) or 0.0
    rain_mm = safe_float(total_rain, 0.0) or 0.0
    total_water_mm = irrigation_mm + rain_mm
    predicted_yield = safe_float(
        (authoritative_agronomic or {}).get('realistic_yield_mu'),
        safe_float(
            predicted_yield_used_kg_per_mu,
            safe_float(
                predicted_yield_components_kg_per_mu,
                safe_float(ty_val, 0.0) or 0.0,
            ) or 0.0,
        ) or 0.0
    ) or 0.0
    n_final = safe_float(N_applied_final_kg_ha, 0.0) or 0.0
    env = {
        'rain_total_mm': rain_mm,
        'irrigation_mm': irrigation_mm,
        'total_water_mm': total_water_mm,
        'water_use_efficiency_kg_grain_per_mm_ha': (float(predicted_yield) * 15.0 / float(total_water_mm)) if total_water_mm > 0 else None,
        'N2O_emission_kg_N2O-N_per_ha': round(n_final * 0.01, 4),
        'N2O_emission_kg_N2O_per_ha': round(n_final * 0.01 * (44.0 / 28.0), 4),
        'assumptions': {
            'direct_emission_factor': 0.01,
            'provider': deep_get(weather_info, ['digest', 'provider'], default=weather_info.get('provider') if isinstance(weather_info, dict) else None),
        },
    }
    effective_ratio = {
        'npk_ratio_str': (fertilizer_plan or {}).get('N_P_K_比'),
        'phase_ratio': fert_ratio if isinstance(fert_ratio, dict) else {},
        'summary_text': f"总量比 {(fertilizer_plan or {}).get('N_P_K_比') or '1:0.45:0.8'}；阶段分配 {fert_ratio if isinstance(fert_ratio, dict) else {}}",
    }

    def _build_stage_n_schedule() -> dict[str, dict[str, Any]]:
        schedule: dict[str, dict[str, Any]] = {}
        stage_split = deep_get(fertilizer_plan, ['阶段拆分', 'N'], default=None)
        total_n = safe_float(deep_get(fertilizer_plan, ['总量', 'N'], default=None), 0.0) or 0.0
        if isinstance(stage_split, dict) and stage_split:
            denom = total_n
            if denom <= 0:
                denom = sum(float(v) for v in stage_split.values() if safe_float(v) is not None)
            denom = denom if denom > 0 else 1.0
            for stage, amt in stage_split.items():
                amt_f = safe_float(amt, 0.0) or 0.0
                schedule[stage] = {
                    'amount_kg_ha': amt_f,
                    'fraction': round(float(amt_f) / float(denom), 4) if denom else 0.0,
                }
            return schedule
        if isinstance(fert_ratio, dict) and fert_ratio:
            denom = sum(float(v) for v in fert_ratio.values() if safe_float(v) is not None)
            denom = denom if denom > 0 else 1.0
            for stage, ratio in fert_ratio.items():
                r = safe_float(ratio, 0.0) or 0.0
                schedule[stage] = {
                    'amount_kg_ha': None,
                    'fraction': round(float(r) / float(denom), 4) if denom else 0.0,
                }
            return schedule
        denom = sum(DEFAULT_PHASE_RATIO.values()) or 1.0
        for stage, ratio in DEFAULT_PHASE_RATIO.items():
            schedule[stage] = {
                'amount_kg_ha': None,
                'fraction': round(float(ratio) / float(denom), 4),
            }
        return schedule

    recommendations = {
        'fertilizer_plan': fertilizer_plan if isinstance(fertilizer_plan, dict) else {},
        'fertilizer_strategy': {
            'N_base_kg_ha': safe_float(N_base_kg_ha, 0.0) or 0.0,
            'N_soil_adjusted_kg_ha': safe_float(N_soil_adjusted_kg_ha, 0.0) or 0.0,
            'N_stress_adjusted_kg_ha': safe_float(stress_adjusted_recommended_N, n_final) or n_final,
            'N_applied_final_kg_ha': n_final,
            'soil_n_supply_estimate_kg_ha': safe_float(soil_n_supply_estimate, 0.0) or 0.0,
            'soil_n_supply_source': soil_n_supply_source,
            'message': fert_adjust_msg,
            'ratio': fert_ratio if isinstance(fert_ratio, dict) else {},
            'fertilizer_ratios_config': {
                'effective': effective_ratio,
            },
            'totals_kg_ha': {
                'N': safe_float((fert_total or {}).get('N'), 0.0) or 0.0,
                'P2O5': safe_float((fert_total or {}).get('P2O5'), 0.0) or 0.0,
                'K2O': safe_float((fert_total or {}).get('K2O'), 0.0) or 0.0,
            },
            'original_recommended_N': safe_float(N_base_kg_ha, 0.0) or 0.0,
            'soil_n_supply_estimate': safe_float(soil_n_supply_estimate, 0.0) or 0.0,
            'adjusted_recommended_N': safe_float(N_soil_adjusted_kg_ha, 0.0) or 0.0,
            'stage_n_schedule': _build_stage_n_schedule(),
            'stress_factor': safe_float((stress_breakdown_final or {}).get('total_stress_factor'), 1.0) or 1.0,
            'stress_loss_percent': safe_float((stress_breakdown_final or {}).get('stress_loss_percent'), 0.0) or 0.0,
            'stress_adjusted_recommended_N': safe_float(stress_adjusted_recommended_N, n_final) or n_final,
            'adjusted_recommended_N': safe_float(N_soil_adjusted_kg_ha, 0.0) or 0.0,
            'fertilizer_adjustment_recommendation': fert_adjust_msg,
        },
        'environment': env,
        'predicted_yield': {
            'realistic_kg_per_mu': predicted_yield,
            'adjusted_kg_per_mu': safe_float(adjusted_yield_components_kg_per_mu, predicted_yield) or predicted_yield,
        },
    }
    if optimization_block is not None:
        recommendations['optimization'] = optimization_block
    diagnostics_out = diagnostics if isinstance(diagnostics, dict) else {}
    diagnostics_out.setdefault('stress', stress_breakdown_final if isinstance(stress_breakdown_final, dict) else {})
    diagnostics_out.setdefault('stress_breakdown', stress_breakdown_final if isinstance(stress_breakdown_final, dict) else {})
    stress_contract = diagnostics_out.get('stress_breakdown')
    if isinstance(stress_contract, dict):
        stress_contract.setdefault('temperature_humidity_component_pct', round(float(stress_contract.get('temperature_humidity_component') or 0.0) * 100.0, 2))
        stress_contract.setdefault('wind_component_pct', round(float(stress_contract.get('wind_component') or 0.0) * 100.0, 2))
        stress_contract.setdefault('water_component_pct', round(float(stress_contract.get('water_component') or 0.0) * 100.0, 2))
        loss_percent = float(stress_contract.get('stress_loss_percent') or 0.0)
        diagnostics_out.setdefault(
            'yield_risk',
            '低风险' if loss_percent < 5.0 else ('中风险' if loss_percent < 10.0 else ('高风险' if loss_percent < 25.0 else '极高风险')),
        )
    diagnostics_out.setdefault('yield', {
        'target_kg_mu': safe_float(ty_val, 0.0) or 0.0,
        'predicted_kg_mu': predicted_yield,
        'predicted_closed_form_kg_mu': safe_float(y_components_kg_per_mu),
        'adjusted_kg_mu': safe_float(adjusted_yield_components_kg_per_mu, predicted_yield) or predicted_yield,
    })
    return recommendations, diagnostics_out, env


def _populate_frontend_report_v2(*, computed_out: Dict[str, Any], summary: Dict[str, Any], tables: Dict[str, Any], fertilizer_plan: Dict[str, Any], fert_strategy: Dict[str, Any], weather_info: Dict[str, Any], raw_input: Dict[str, Any], loc: Any, lat: Any, lon: Any, ty_val: Any, total_days: Any) -> None:
    computed_out.setdefault('frontend_report_v2', {})
    v2 = computed_out['frontend_report_v2']
    fert_tbl = tables.get('肥料施用') if isinstance(tables.get('肥料施用'), dict) else {}
    weather_digest = deep_get(weather_info, ['digest'], default={}) if isinstance(weather_info, dict) else {}
    if not isinstance(weather_digest, dict):
        weather_digest = {}
    phase_split_kg_ha = (fertilizer_plan or {}).get('阶段拆分') or {}

    v2['location'] = loc
    v2['latitude'] = lat
    v2['longitude'] = lon

    v2['meta'] = {'location': loc, 'latitude': lat, 'longitude': lon, 'target_yield_kg_mu': safe_float(ty_val, 0.0) or 0.0, 'growth_days': safe_float(total_days), 'sowing_date': raw_input.get('actualSowingDate') or raw_input.get('sowingDate'), 'transplant_date': raw_input.get('actualTransplantDate') or raw_input.get('transplantDate')}
    v2['basic'] = {
        'target_yield_kg_mu': safe_float(ty_val, 0.0) or 0.0,
        'variety': raw_input.get('plantingVariety') or raw_input.get('varietyName') or raw_input.get('variety') or raw_input.get('cultivarName') or raw_input.get('riceVariety') or raw_input.get('品种名称'),
    }
    v2['dates'] = {
        'sowing': raw_input.get('actualSowingDate') or raw_input.get('sowingDate'),
        'transplant': raw_input.get('actualTransplantDate') or raw_input.get('transplantDate'),
    }
    predicted_v2 = safe_float(summary.get('预测产量_kg每亩'), 0.0) or 0.0
    v2['yield'] = {
        'predicted_kg_mu': predicted_v2,
        'adjusted_kg_mu': safe_float(summary.get('predicted_yield_adjusted_kg_per_mu'), predicted_v2) or predicted_v2,
        'target_kg_mu': safe_float(ty_val, 0.0) or 0.0,
    }
    stress = computed_out.get('stress') if isinstance(computed_out.get('stress'), dict) else {}
    if isinstance(stress, dict) and stress.get('stress_loss_percent') is not None:
        v2['yield']['stress_loss_percent'] = stress.get('stress_loss_percent')
    v2['population'] = {'basic_seedlings_per_m2': deep_get(tables, ['群体指标', '基本苗数_株每平方米'], default=None), 'panicles_per_m2': deep_get(tables, ['群体指标', '目标有效穗数(穗/㎡)'], default=None), 'lai_max': deep_get(tables, ['群体指标', 'LAI最大值'], default=None)}
    v2['fertilizer'] = {'totals_kg_ha': (fertilizer_plan or {}).get('总量') or {}, 'phase_split_kg_ha': phase_split_kg_ha, 'ratio': (fertilizer_plan or {}).get('比例') or {}, 'strategy': fert_strategy if isinstance(fert_strategy, dict) else {}}
    v2['fertilizer_extras'] = {
        'totals_kg_mu': fert_tbl.get('totals_kg_mu') or {},
        'phase_split_kg_mu': {
            nutr: {stage: (kg_ha_to_kg_mu(val) if kg_ha_to_kg_mu(val) is not None else 0.0) for stage, val in by_stage.items()}
            for nutr, by_stage in phase_split_kg_ha.items()
            if isinstance(by_stage, dict)
        },
        'N_applied_final_kg_ha': deep_get(fert_strategy, ['N_applied_final_kg_ha'], default=None) if isinstance(fert_strategy, dict) else None,
    }
    v2['weather'] = {
        'digest': weather_digest,
        'requested_range': weather_digest.get('requested_range') or {},
        'rain_total_mm': weather_digest.get('rain_total_mm') if weather_digest.get('rain_total_mm') is not None else deep_get(summary, ['weather_digest', 'rain_total_mm'], default=0.0),
        'avg_temp_C': weather_digest.get('avg_temp_C') if weather_digest.get('avg_temp_C') is not None else deep_get(summary, ['weather_digest', 'avg_temp_C'], default='UNRESOLVED'),
        'daily_count': len((weather_info.get('daily') or [])) if isinstance(weather_info, dict) else 0,
    }
    v2['weather_extras'] = {
        'cover_range': weather_digest.get('requested_range') or {},
        'source': weather_digest.get('provider') or weather_info.get('provider') if isinstance(weather_info, dict) else None,
        'station': (weather_digest.get('station') or weather_info.get('station') or 'UNRESOLVED') if isinstance(weather_info, dict) else 'UNRESOLVED',
    }
    v2['water'] = {
        'total_irrigation_mm': deep_get(tables, ['水分管理', 'growth_stage_water', 'total_irrigation_mm'], default=None),
    }
    v2['warnings'] = list((computed_out.get('warnings') or [])) if isinstance(computed_out, dict) else []
    v2['stages'] = tables.get('生育进程') if isinstance(tables.get('生育进程'), dict) else {}


def _apply_final_agronomic_output_rules(plan_out: Dict[str, Any]) -> None:
    if not isinstance(plan_out, dict):
        return
    # =====================================================================
    # 农学法则强制修正与 PDF 契约对齐层 (终极映射版)
    # =====================================================================
    try:
        # 1. 统一基本苗为 Single Source of Truth
        real_seedlings = deep_get(plan_out, ["tables", "产量与构成", "基本苗数_株每平方米"])
        if real_seedlings:
            plan_out.setdefault("tables", {}).setdefault("群体特征", {})["基本苗数_株每平方米"] = real_seedlings
            plan_out.setdefault("summary", {})["适宜基本苗数_株每平方米"] = real_seedlings

        # 2. 同步肥料阶段拆分，并修复 kg/ha 和 kg/亩 两个维度的一致性
        # 权威来源：recommendations["fertilizer_plan"]["阶段拆分"]（已含用户自定义 phase_ratio）
        # 不再用 build_default_stage_splits 重算 N，避免覆盖用户配置的比例。
        fert_tbl = deep_get(plan_out, ["tables", "肥料施用"])
        if fert_tbl and "阶段拆分" in fert_tbl:
            splits = fert_tbl["阶段拆分"]
            total_p = fert_tbl.get("施用量_P2O5_kg每公顷", 0.0)
            total_k = fert_tbl.get("施用量_K2O_kg每公顷", 0.0)
            # 从 recommendations 读取权威 N 阶段拆分（已按实际 phase_ratio 计算）
            authoritative_n_split = deep_get(
                plan_out, ["recommendations", "fertilizer_plan", "阶段拆分", "N"], default=None
            )
            # P2O5 / K2O 无用户自定义比例，仍用默认拆分
            default_pk_splits = build_default_stage_splits({"P2O5": total_p, "K2O": total_k}, decimals=1)

            # 建立 phase_split_kg_mu 缓存字典
            splits_mu = fert_tbl.setdefault("phase_split_kg_mu", {"N": {}, "P2O5": {}, "K2O": {}})

            if isinstance(authoritative_n_split, dict) and authoritative_n_split:
                splits["N"] = authoritative_n_split
                splits_mu["N"] = {k: round(v / 15.0, 3) for k, v in authoritative_n_split.items()}
            for nutrient in ("P2O5", "K2O"):
                if nutrient in splits:
                    splits[nutrient] = default_pk_splits.get(nutrient, {})
                    splits_mu[nutrient] = {k: round(v / 15.0, 3) for k, v in splits[nutrient].items()}

        # 3. 🎯 PDF 专属“迷路字段”强制翻译桥梁
        summary_node = plan_out.get("summary", {})
        pdf_ext_node = plan_out.setdefault("tables", {}).setdefault("扩展计算", {})
        pop_node = plan_out.setdefault("tables", {}).setdefault("群体特征", {})
        sow_node = plan_out.setdefault("tables", {}).setdefault("播种信息", {})
        population_table_node = plan_out.setdefault("tables", {}).setdefault("群体指标", {})
        sow_scheme_node = plan_out.setdefault("tables", {}).setdefault("播栽方案", {})
        stage_table = plan_out.setdefault("tables", {}).setdefault("生育进程", {})

        lai_by_stage = pop_node.get("阶段LAI列表") or population_table_node.get("阶段LAI列表") or {
            k: v.get("估算LAI")
            for k, v in stage_table.items()
            if isinstance(v, dict) and v.get("估算LAI") not in (None, "", "-", "—")
        }
        seeding_rate_mu = (
            sow_node.get("播田播种量_公斤每亩")
            or sow_scheme_node.get("播田播种量 (公斤/亩)")
            or summary_node.get("适宜播种量_公斤每亩")
            or summary_node.get("播田播种量_公斤每亩")
        )
        if seeding_rate_mu in (None, "", "-", "—"):
            seeding_rate_per_ha = summary_node.get("适宜播种量_公斤每公顷") or summary_node.get("播田播种量_公斤每公顷")
            try:
                seeding_rate_mu = round(float(seeding_rate_per_ha) / 15.0, 2) if seeding_rate_per_ha not in (None, "", "-", "—") else None
            except Exception:
                seeding_rate_mu = None

        # 只在拿到了真实 SR 时才桥接到 PDF/前端稳定路径，禁止写入 0.0 占位值
        if seeding_rate_mu not in (None, "", "-", "—"):
            if "播田播种量_公斤每亩" not in sow_node or sow_node.get("播田播种量_公斤每亩") in (None, "", "-", "—", 0, 0.0):
                sow_node["播田播种量_公斤每亩"] = seeding_rate_mu
            if "播田播种量 (公斤/亩)" not in sow_scheme_node or sow_scheme_node.get("播田播种量 (公斤/亩)") in (None, "", "-", "—", 0, 0.0):
                sow_scheme_node["播田播种量 (公斤/亩)"] = seeding_rate_mu

        if lai_by_stage:
            pop_node["阶段LAI列表"] = lai_by_stage
            population_table_node["阶段LAI列表"] = lai_by_stage
            pop_node["阶段LAI"] = lai_by_stage
            population_table_node["阶段LAI"] = lai_by_stage
        if "各阶段LAI" not in pop_node or pop_node.get("各阶段LAI") in (None, "", "-", "—", {}):
            pop_node["各阶段LAI"] = lai_by_stage
        if "各阶段LAI" not in population_table_node or population_table_node.get("各阶段LAI") in (None, "", "-", "—", {}):
            population_table_node["各阶段LAI"] = lai_by_stage

        density_basic = deep_get(plan_out, ["computed_core", "other", "density_design", "basic_seedlings_per_m2"])
        if density_basic not in (None, "", "-", "—", 0, 0.0):
            plan_out.setdefault("summary", {})["适宜基本苗数_株每平方米"] = density_basic
            plan_out.setdefault("tables", {}).setdefault("群体指标", {})["基本苗数_株每平方米"] = density_basic
            plan_out.setdefault("tables", {}).setdefault("产量与构成", {})["基本苗数_株每平方米"] = density_basic

        if "原始推荐N (kg/ha)" not in pdf_ext_node:
            pdf_ext_node["原始推荐N (kg/ha)"] = deep_get(plan_out, ["recommendations", "fertilizer_strategy", "original_recommended_N"], 0.0)
    except Exception:
        pass


def _finalize_plan_postprocessing(*, plan_out: Dict[str, Any], computed_out: Dict[str, Any], agronomic_yield: Dict[str, Any], predicted_yield_components_kg_per_mu: Any, predicted_yield_used_kg_per_mu: Any, ty_val: Any, adjusted_yield_components_kg_per_mu: Any, stress_breakdown_final: Dict[str, Any], plan_original_input: Dict[str, Any]) -> None:
    if not isinstance(plan_out, dict):
        return
    try:
        plan_out["computed"] = computed_out if isinstance(computed_out, dict) else {}
        if isinstance(agronomic_yield, dict) and agronomic_yield:
            plan_out.setdefault("tables", {}).setdefault("产量与构成", {}).update(agronomic_yield)

        summary = plan_out.setdefault("summary", {})
        yield_detail = summary.setdefault("yield_derivation_detail", {})
        realistic_yield = safe_float(
            deep_get(plan_out, ["recommendations", "predicted_yield", "realistic_kg_per_mu"], default=None),
            safe_float(predicted_yield_used_kg_per_mu, safe_float(ty_val, 0.0) or 0.0) or 0.0,
        ) or 0.0
        adjusted_yield = safe_float(adjusted_yield_components_kg_per_mu, realistic_yield) or realistic_yield
        summary["产能校准预测产量_kg每亩"] = realistic_yield
        summary["predicted_yield_adjusted_kg_per_mu"] = adjusted_yield
        summary.setdefault("应激调整后预测产量_kg每亩", adjusted_yield)
        yield_detail.setdefault("应激调整后预测产量_kg每亩", adjusted_yield)
        if isinstance(stress_breakdown_final, dict) and stress_breakdown_final:
            stress_factor = stress_breakdown_final.get("total_stress_factor")
            stress_loss = stress_breakdown_final.get("stress_loss_percent")
            if yield_detail.get("环境应激因子") in (None, "", "-", "—") and stress_factor is not None:
                yield_detail["环境应激因子"] = stress_factor
            if stress_loss is not None:
                plan_out.setdefault("computed", {}).setdefault("frontend_report_v2", {}).setdefault("yield", {})["stress_loss_percent"] = stress_loss
                plan_out.setdefault("diagnostics", {}).setdefault("stress_breakdown", stress_breakdown_final)
    except Exception:
        pass


# Early helper bridges: keep build_full_plan callable even if compatibility helpers also exist later in file.
def _prepare_plan_input_context(raw_input: Dict[str, Any]) -> dict[str, Any]:
    plan_original_input = raw_input.copy() if isinstance(raw_input, dict) else {}
    try:
        nur0 = plan_original_input.get('nutrient_utilization_rates')
        nur: dict[str, Any] = nur0 if isinstance(nur0, dict) else {}

        def _norm01(v):
            if v is None:
                return None
            fv = float(v)
            return fv / 100.0 if fv > 1.0 else fv

        # 优先级：nitrogenUtilization > nutrientUseEfficiencyN > chlorineUtilization（历史兼容）
        n = plan_original_input.get('nitrogenUtilization')
        if n is None:
            n = plan_original_input.get('nutrientUseEfficiencyN')
        if n is None:
            n = plan_original_input.get('chlorineUtilization')
        p = plan_original_input.get('nutrientUseEfficiencyP')
        k = plan_original_input.get('nutrientUseEfficiencyK')
        if p is None:
            p = plan_original_input.get('phosphorusUtilization')
        if k is None:
            k = plan_original_input.get('potassiumUtilization')

        nn, pp, kk = _norm01(n), _norm01(p), _norm01(k)
        if nn is not None:
            nur['N'] = nn
        if pp is not None:
            nur['P'] = pp
        if kk is not None:
            nur['K'] = kk
        if nur:
            plan_original_input['nutrient_utilization_rates'] = nur
    except Exception:
        pass

    options = raw_input.get('options') or {}
    water_mm = safe_float(raw_input.get('total_irrigation_mm'))
    if water_mm is None:
        water_mm = safe_float(deep_get(raw_input, ['water', 'total_irrigation_mm'], default=None))
    if water_mm is None:
        water_mm = safe_float(deep_get(raw_input, ['water_management', 'growth_stage_water', 'total_irrigation_mm'], default=None))
    if water_mm is None:
        water_mm = safe_float(deep_get(raw_input, ['waterManagement', 'growthStageWater', 'totalIrrigationMm'], default=None))
    try:
        if water_mm is None and isinstance(options, dict) and options.get('allow_non_weather_defaults'):
            water_mm = 0.0
    except Exception:
        pass
    allow_non_weather_defaults = bool(options.get('allow_non_weather_defaults')) if isinstance(options, dict) else False
    return {
        'plan_original_input': plan_original_input,
        'options': options,
        'water_mm': water_mm,
        'allow_non_weather_defaults': allow_non_weather_defaults,
    }


def _parse_fertilizer_ratio_overrides(options: Dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    fertilizer_ratio_overrides = options.get('fertilizer_ratios') or {}
    npk_ratio_override = fertilizer_ratio_overrides.get('npk_ratio') if isinstance(fertilizer_ratio_overrides, dict) else None
    phase_ratio_override = fertilizer_ratio_overrides.get('phase_ratio') if isinstance(fertilizer_ratio_overrides, dict) else None
    if isinstance(fertilizer_ratio_overrides, dict) and fertilizer_ratio_overrides.get('strict'):
        def _require_pos_map(m: Any, keys: list[str], label: str) -> dict[str, float]:
            if not isinstance(m, dict):
                raise ValueError(f"{label} 必须是对象")
            missing = [k for k in keys if k not in m]
            if missing:
                raise ValueError(f"{label} 缺少字段: {missing}")
            out: dict[str, float] = {}
            for k in keys:
                v = float(m.get(k))
                if (not math.isfinite(v)) or v <= 0:
                    raise ValueError(f"{label}.{k} 必须 > 0")
                out[k] = v
            return out
        npk_ratio_override = _require_pos_map(npk_ratio_override, ['N', 'P2O5', 'K2O'], 'options.fertilizer_ratios.npk_ratio')
        phase_ratio_override = _require_pos_map(phase_ratio_override, ['基施', '分蘖肥', '穗肥'], 'options.fertilizer_ratios.phase_ratio')
    else:
        npk_ratio_override = {k: v for k, v in npk_ratio_override.items()} if isinstance(npk_ratio_override, dict) else None
        phase_ratio_override = {k: v for k, v in phase_ratio_override.items()} if isinstance(phase_ratio_override, dict) else None
    return npk_ratio_override, phase_ratio_override


def _initialize_stage_context(raw_input: Dict[str, Any]) -> dict[str, Any]:
    sowing_str = raw_input.get('actualSowingDate')
    transplant_str = raw_input.get('actualTransplantDate')

    def parse_date(s: str | None):
        if not s:
            return None
        try:
            return datetime.fromisoformat(s)
        except Exception:
            return None

    sowing_dt = parse_date(sowing_str) or datetime.now(timezone.utc)
    transplant_dt = parse_date(transplant_str)
    total_days = raw_input.get('growthDays') or 160
    try:
        total_days = int(total_days)
    except Exception:
        total_days = 160
    stages = estimate_growth_stages(sowing_dt, transplant_dt, total_days)
    return {'sowing_dt': sowing_dt, 'transplant_dt': transplant_dt, 'total_days': total_days, 'stages': stages}

# ---------------------------------------------------------------------------
# Core plan building
# ---------------------------------------------------------------------------

def build_full_plan(raw_input: Dict[str, Any]) -> Dict[str, Any]:
    plan_ctx = _prepare_plan_input_context(raw_input)
    plan_original_input = plan_ctx['plan_original_input']
    options = plan_ctx['options']
    _water_mm = plan_ctx['water_mm']
    _allow_non_weather_defaults = plan_ctx['allow_non_weather_defaults']

    ty_val = safe_float(plan_original_input.get('targetYield'), 0.0) or 0.0
    variety_params = plan_original_input.get('varietyParams') or {}
    if not isinstance(variety_params, dict):
        variety_params = {}
    enable_variety_parameters = bool(options.get('enable_variety_parameters', True)) if isinstance(options, dict) else True
    enable_dynamic_fertilizer = bool(options.get('enable_dynamic_fertilizer', True)) if isinstance(options, dict) else True
    enable_diagnostics = bool(options.get('enable_diagnostics', True)) if isinstance(options, dict) else True

    predicted_yield_components_kg_per_mu = None
    predicted_yield_components_t_per_ha = None
    predicted_yield_used_kg_per_mu = None
    predicted_yield_used_t_ha = None
    adjusted_yield_components_kg_per_mu = None
    yield_derivation_detail: Dict[str, Any] = {}
    optimization_block = None
    if isinstance(options, dict) and options.get('enable_npk_optimization'):
        optimization_block = {
            'enabled': True,
            'mode': 'contract_exposure_only',
            'note': 'Uses the fertilizer plan produced by the existing cultivation calculation pipeline.',
        }
    tables: Dict[str, Any] = {}
    computed_out: dict[str, Any] = {'frontend_report_v2': {}}

    npk_ratio_override, phase_ratio_override = _parse_fertilizer_ratio_overrides(options)
    normalized = normalize_payload(raw_input)
    if not _allow_non_weather_defaults:
        missing_sr_inputs: list[str] = []
        if safe_float(normalized.get('seedPurity')) is None:
            missing_sr_inputs.append('SP(种子纯净度/seedPurity)')
        if safe_float(normalized.get('germinationRate')) is None:
            missing_sr_inputs.append('GR(发芽率/germinationRate)')
        if safe_float(normalized.get('emergenceRate')) is None:
            missing_sr_inputs.append('ER(出苗率/emergenceRate)')
        if missing_sr_inputs:
            raise ValueError(
                f"缺少 SR 计算必需输入: {', '.join(missing_sr_inputs)}。"
                "请在请求体填写 seedPurity/germinationRate/emergenceRate，"
                "或在 varietyParams 中提供 SP/GR/ER。"
            )
    diagnostics: dict[str, Any] = {'enable': enable_diagnostics}

    validation_error = None
    try:
        inp = InputModel.model_validate(normalized)
    except Exception as e:
        inp = None
        validation_error = str(e)
        diagnostics['input_validation'] = {'ok': False, 'error': validation_error}
    else:
        diagnostics['input_validation'] = {'ok': True, 'error': None}

    computed_core = None
    density_design = None
    if inp:
        try:
            out_model = calculate_all(inp)
            computed_core = out_model.model_dump()
            if isinstance(computed_core, dict):
                computed_core.pop('error', None)
            other_block = computed_core.get('other') or {}
            if isinstance(other_block, dict):
                density_design = other_block.get('density_design') or None

            yc = computed_core.get('yield_components') or {}
            predicted_yield_components_kg_per_mu = safe_float(yc.get('predicted_yield_kg_per_mu'))
            if predicted_yield_components_kg_per_mu is None:
                predicted_yield_components_kg_per_mu = safe_float(yc.get('predicted_yield_kg_mu'))

            predicted_yield_components_t_per_ha = safe_float(yc.get('predicted_yield_t_per_ha'))
            if predicted_yield_components_t_per_ha is None and predicted_yield_components_kg_per_mu is not None:
                predicted_yield_components_t_per_ha = float(predicted_yield_components_kg_per_mu) * (3.0 / 200.0)

            adjusted_yield_components_kg_per_mu = safe_float(yc.get('adjusted_yield_kg_per_mu'))
            if adjusted_yield_components_kg_per_mu is None:
                adjusted_yield_components_kg_per_mu = safe_float(yc.get('adjusted_predicted_yield_kg_per_mu'))

            if predicted_yield_components_kg_per_mu is None:
                avg3 = safe_float(normalized.get('avgYield3Years'))
                local_max = safe_float(normalized.get('localMaxYield'))
                base = avg3 if (avg3 is not None and avg3 > 0) else float(ty_val or 0.0)
                if local_max is not None and local_max > 0:
                    base = min(base, local_max * 0.9)
                predicted_yield_components_kg_per_mu = round(float(base), 2) if base else 0.0
            if predicted_yield_components_t_per_ha is None and predicted_yield_components_kg_per_mu is not None:
                predicted_yield_components_t_per_ha = float(predicted_yield_components_kg_per_mu) * (3.0 / 200.0)
        except Exception as e:
            computed_core = {'error': f'core calculation failed: {e}'}
            diagnostics['core_error'] = str(e)

    if predicted_yield_used_kg_per_mu is None:
        predicted_yield_used_kg_per_mu = predicted_yield_components_kg_per_mu if predicted_yield_components_kg_per_mu is not None else ty_val
        predicted_yield_used_t_ha = round(float(predicted_yield_used_kg_per_mu or 0.0) * (3.0 / 200.0), 3) if predicted_yield_used_kg_per_mu is not None else None

    stage_ctx = _initialize_stage_context(raw_input)
    sowing_dt = stage_ctx['sowing_dt']
    transplant_dt = stage_ctx['transplant_dt']
    total_days = stage_ctx['total_days']
    stages = stage_ctx['stages']

    if enable_variety_parameters and isinstance(variety_params, dict):
        try:
            ratio_override = variety_params.get('stage_ratios')
            day_adjust = variety_params.get('stage_day_adjust')
            if ratio_override and isinstance(ratio_override, dict):
                total_ratio = sum(float(v) for v in ratio_override.values() if isinstance(v, (int, float)))
                if total_ratio > 0:
                    ordered = [k for k in ['seedling', 'tillering', 'panicle_initiation', 'heading_flowering', 'grain_filling', 'maturity'] if k in stages]
                    cursor = sowing_dt
                    for k in ordered:
                        r = float(ratio_override.get(k, 0)) / total_ratio
                        dur = max(1, int(round(total_days * r)))
                        stages[k]['duration_days'] = dur
                        stages[k]['start_date'] = cursor.date().isoformat()
                        end_dt = cursor + timedelta(days=dur)
                        stages[k]['end_date'] = end_dt.date().isoformat()
                        cursor = end_dt
            if day_adjust and isinstance(day_adjust, dict):
                for k, delta in day_adjust.items():
                    if k in stages and k != 'transplant':
                        try:
                            dd = int(stages[k]['duration_days']) + int(delta)
                            stages[k]['duration_days'] = max(1, dd)
                        except Exception:
                            pass
                ordered = [k for k in ['seedling', 'tillering', 'panicle_initiation', 'heading_flowering', 'grain_filling', 'maturity'] if k in stages]
                cursor = sowing_dt
                for k in ordered:
                    dur = stages[k]['duration_days']
                    stages[k]['start_date'] = cursor.date().isoformat()
                    end_dt = cursor + timedelta(days=dur)
                    stages[k]['end_date'] = end_dt.date().isoformat()
                    cursor = end_dt
        except Exception:
            pass

    logs: list[str] = []
    def _log(level, msg):
        logs.append(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}][{level}] {msg}")
    log_info = lambda m: _log('INFO', m)
    log_warn = lambda m: _log('WARN', m)

    log_info('开始构建全量方案')

    external = integrate_external_payload(raw_input)
    weather_info = external['weather']
    soil_info = external['soil']
    soil_test = external.get('soil_test') or {}
    for w in external.get('warnings', []):
        log_warn(w)

    try:
        stages = estimate_growth_stages(
            sowing_dt,
            transplant_dt,
            total_days,
            daily=weather_info.get('daily') if isinstance(weather_info, dict) else None,
            emergence_window_days=int((options.get('emergence_window_days') or 5)),
        )
    except Exception:
        pass

    mean_temp_assumed = float(weather_info.get('avg_temp_C') or weather_info.get('tmean_c') or 24.0)
    humidity_assumed = float(weather_info.get('avg_rh_percent') or 78.0)
    mean_wind = float(weather_info.get('wind_m_s') or weather_info.get('avg_wind_m_s') or 1.5)
    total_rain = float(weather_info.get('rain_total_mm') or weather_info.get('total_rain_mm') or 160.0)
    log_info(f"外部气象: T={mean_temp_assumed}C RH={humidity_assumed}% Wind={mean_wind}m/s Rain={total_rain}mm")

    daily_series = weather_info.get('daily') or []
    stage_spans = []
    cum = 0
    for k, info in stages.items():
        if k == 'transplant':
            continue
        dur = int(info.get('duration_days', 0))
        stage_spans.append((k, cum, cum + dur))
        cum += dur

    water_management_calc = None
    water_daily_rows = daily_series if isinstance(daily_series, list) else []
    water_growth_stage = {'total_irrigation_mm': (float(_water_mm) if _water_mm is not None else None)}
    try:
        if isinstance(daily_series, list) and daily_series:
            stage_of_day: list[str] = []
            for stage_name, a, b in stage_spans:
                if b <= a:
                    continue
                stage_of_day.extend([stage_name] * max(0, b - a))

            if len(stage_of_day) < len(daily_series):
                tail_stage = stage_of_day[-1] if stage_of_day else 'maturity'
                stage_of_day.extend([tail_stage] * (len(daily_series) - len(stage_of_day)))
            elif len(stage_of_day) > len(daily_series):
                stage_of_day = stage_of_day[:len(daily_series)]

            lat_for_water = safe_float(raw_input.get('latitude'))
            if lat_for_water is None:
                lat_for_water = safe_float(raw_input.get('lat'))

            water_management_calc = compute_water_management_from_daily(
                daily_series,
                lat_deg=lat_for_water,
                soil_type=(soil_info.get('soil_type') if isinstance(soil_info, dict) else None),
                stage_of_day=stage_of_day,
                strict=False,
            )
            calc_irr = safe_float(deep_get(water_management_calc, ['growth_stage_water', 'total_irrigation_mm'], default=None))

            if (_water_mm is None or float(_water_mm) <= 0.0) and calc_irr is not None and calc_irr > 0.0:
                _water_mm = round(float(calc_irr), 1)

            calc_daily = deep_get(water_management_calc, ['daily'], default=None)
            if isinstance(calc_daily, list) and calc_daily:
                water_daily_rows = calc_daily

            calc_stage = deep_get(water_management_calc, ['growth_stage_water'], default=None)
            if isinstance(calc_stage, dict):
                water_growth_stage = dict(calc_stage)
                if _water_mm is not None:
                    water_growth_stage['total_irrigation_mm'] = float(_water_mm)
    except Exception as e:
        log_warn(f"水分逐日计算失败，回退到输入/汇总口径: {e}")

    def daily_stress(d):
        t = float(d.get('temp_C', mean_temp_assumed) or mean_temp_assumed)
        rh = float(d.get('rh_percent', humidity_assumed) or humidity_assumed)
        wind = float(d.get('wind_m_s', mean_wind) or mean_wind)
        tp = abs(t - 25.0) * 0.01
        rp = abs(rh - 75.0) * 0.005
        wp = max(0.0, (wind - 5.0) * 0.03)
        total = tp + rp + wp
        sf = 1.0 if total < 0.02 else max(0.0, 1.0 - total)
        return {'th': round(tp + rp, 4), 'wind': round(wp, 4), 'water': 0.0, 'lin': round(total, 4), 'sf': round(sf, 4)}

    stage_stress = {}
    for name, a, b in stage_spans:
        slice_days = daily_series[a:b] or ([{}] * max(1, b - a))
        agg = {'th': 0.0, 'wind': 0.0, 'water': 0.0, 'lin': 0.0, 'prod': 1.0, 'count': 0}
        for d in slice_days:
            s = daily_stress(d)
            agg['th'] += s['th']
            agg['wind'] += s['wind']
            agg['water'] += s['water']
            agg['lin'] += s['lin']
            agg['prod'] *= s['sf']
            agg['count'] += 1
        c = max(1, agg['count'])
        stage_stress[name] = {
            'avg_temp_humidity_component': round(agg['th'] / c, 4),
            'avg_wind_component': round(agg['wind'] / c, 4),
            'avg_water_component': round(agg['water'] / c, 4),
            'avg_linear_total': round(agg['lin'] / c, 4),
            'combined_stage_stress_factor': round(agg['prod'] ** (1.0 / c), 4),
        }
    stress_breakdown_placeholder = {
        'temperature_humidity_component': round(sum(v['avg_temp_humidity_component'] for v in stage_stress.values()) / max(1, len(stage_stress)), 4) if stage_stress else 0.0,
        'wind_component': round(sum(v['avg_wind_component'] for v in stage_stress.values()) / max(1, len(stage_stress)), 4) if stage_stress else 0.0,
        'water_component': 0.0,
        'total_linear': round(sum(v['avg_linear_total'] for v in stage_stress.values()) / max(1, len(stage_stress)), 4) if stage_stress else 0.0,
    }
    _sf_from_linear = max(0.0, min(1.0, 1.0 - float(stress_breakdown_placeholder.get('total_linear', 0.0) or 0.0)))
    stress_breakdown_final = {
        'temperature_humidity_component': float(stress_breakdown_placeholder.get('temperature_humidity_component', 0.0) or 0.0),
        'wind_component': float(stress_breakdown_placeholder.get('wind_component', 0.0) or 0.0),
        'water_component': 0.0,
        'total_linear': float(stress_breakdown_placeholder.get('total_linear', 0.0) or 0.0),
        'total_stress_factor': float(_sf_from_linear),
        'stress_loss_percent': round(max(0.0, min(100.0, (1.0 - float(_sf_from_linear)) * 100.0)), 2),
    }

    lai_peak = 4.5
    cumulative_gdd_stage = 0.0
    daily_len = len(daily_series) or 1
    stage_details = {}
    for k, info in stages.items():
        if k == 'transplant':
            stage_details[k] = info
            continue
        dur = info['duration_days']
        gdd = 0.0
        for i in range(dur):
            t = float(daily_series[i % daily_len].get('temp_C', mean_temp_assumed) if daily_series else mean_temp_assumed)
            gdd += max(0.0, t - 10.0)
        cumulative_gdd_stage += gdd
        progress = cumulative_gdd_stage / (cumulative_gdd_stage + 800.0)
        lai = round(lai_peak * progress, 2)
        mg = {'seedling': '保温与水层管理, 防病促壮', 'tillering': '控氮促蘖, 水层浅灌', 'panicle_initiation': '穗肥追施, 病虫监测', 'heading_flowering': '防高温与倒伏, 合理水层', 'grain_filling': '后期水肥调控, 防早衰', 'maturity': '排水露田, 适时收获'}.get(k, '阶段管理')
        d = dict(info)
        d.update({'平均温度_C': mean_temp_assumed, '阶段GDD': round(gdd, 1), '累计GDD': round(cumulative_gdd_stage, 1), '估算LAI': lai, '管理要点': mg, '应激_阶段平均因子': stage_stress.get(k, {}).get('combined_stage_stress_factor')})
        stage_details[k] = d

    stage_summary_list = []
    for name, info in stage_details.items():
        if name == 'transplant' or ('date' in (info or {})):
            stage_summary_list.append({'阶段': name, '日期': info.get('date'), '持续天数': info.get('duration_days', 0), '阶段GDD': info.get('阶段GDD', 0), '累计GDD': info.get('累计GDD', 0), '估算LAI': info.get('估算LAI') if info.get('估算LAI') is not None else 'NOT_APPLICABLE', '管理要点': info.get('管理要点') or 'NOT_APPLICABLE'})
        else:
            stage_summary_list.append({'阶段': name, '开始': info.get('start_date'), '结束': info.get('end_date'), '持续天数': info.get('duration_days', 0), '阶段GDD': info.get('阶段GDD', 0), '累计GDD': info.get('累计GDD', 0), '估算LAI': info.get('估算LAI'), '管理要点': info.get('管理要点')})
    cumulative_gdd_all = sum(float(v.get('阶段GDD', 0) or 0) for k, v in stage_details.items() if k != 'transplant')

    sr_kg_per_ha = safe_float(deep_get(computed_core, ['SR_kg_per_ha'], default=None), None)
    # 报告口径统一使用公式法 SR_kg_per_ha 换算到 kg/亩，避免与业务展示口径混淆。
    sr_kg_per_mu = kg_ha_to_kg_mu(sr_kg_per_ha, decimals=3) if sr_kg_per_ha is not None else None

    if density_design and isinstance(density_design, dict):
        opd_val = density_design.get('basic_seedlings_per_m2')
        try:
            opd = float(opd_val) if opd_val is not None else 25.0
        except Exception:
            opd = 25.0
    else:
        opd = safe_float(deep_get(computed_core, ['other', 'OPD_plants_per_m2']), 25.0) or 25.0

    N_base_kg_ha = 0.0
    try:
        nu = computed_core.get('nitrogen_usage') if isinstance(computed_core, dict) else {}
        if isinstance(nu, dict) and nu.get('recommended_N_kg_ha') is not None:
            N_base_kg_ha = float(nu.get('recommended_N_kg_ha'))
    except Exception:
        pass
    if N_base_kg_ha <= 0:
        try:
            from calculations import CHONGMING_CONFIG
            n_req_per_ton = float(CHONGMING_CONFIG.get('N_REQ_PER_TON', 20.5))
        except Exception:
            n_req_per_ton = 20.5
        ty_t_ha = float(ty_val or 0.0) * (3.0 / 200.0)
        N_base_kg_ha = max(0.0, round(ty_t_ha * n_req_per_ton, 1))

    bulk_density = 1.3
    depth_cm = 20
    soil_mass_kg_per_ha = float(bulk_density) * (float(depth_cm) / 100.0) * 10_000.0 * 1_000.0
    try:
        om = float(soil_info.get('organic_matter_g_per_kg')) if soil_info.get('organic_matter_g_per_kg') is not None else None
    except Exception:
        om = None
    mineralization_val = compute_mineralization(om or 0.0, mean_temp_assumed)
    total_n = safe_float(soil_info.get('total_n_g_per_kg'), 0.0) or 0.0
    soil_total_n_kg_ha = float(total_n) * (soil_mass_kg_per_ha / 1000.0)
    soil_n_supply_estimate = round(max(0.0, min(80.0, soil_total_n_kg_ha * 0.005 + float(mineralization_val or 0.0))), 1)
    soil_n_supply_source = 'total_n_background'
    total_demand_n = float(N_base_kg_ha)
    adjusted_recommended_N = 0.0 if float(ty_val or 0) <= 0 else max(0.0, round(float(total_demand_n) - float(soil_n_supply_estimate or 0.0), 1))
    N_soil_adjusted_kg_ha = float(adjusted_recommended_N or 0.0)

    _loss_pct = float(stress_breakdown_final.get('stress_loss_percent') or 0.0)
    if _loss_pct < 5:
        stress_adjusted_recommended_N = float(adjusted_recommended_N)
        fert_adjust_msg = '无显著减产（<5%），保持原氮肥策略。'
    else:
        micro = min(0.35, max(0.05, 0.006 * _loss_pct))
        stress_adjusted_recommended_N = round(float(adjusted_recommended_N) * (1.0 - float(micro)), 1)
        fert_adjust_msg = f"检测到应激风险（预计减产{round(_loss_pct, 1)}%），建议减少氮肥施用量，下调总施氮约{round(micro * 100, 1)}%。"
    log_info(f"氮肥微调: {fert_adjust_msg}" if _loss_pct < 5 else f"氮肥微调（{ adjusted_recommended_N} -> {stress_adjusted_recommended_N} kg/ha）：{fert_adjust_msg}")

    N_applied_final_kg_ha = float(stress_adjusted_recommended_N if enable_dynamic_fertilizer else N_soil_adjusted_kg_ha)
    if float(ty_val or 0) <= 0:
        N_applied_final_kg_ha = 0.0
    N_applied_final_kg_ha = round(float(N_applied_final_kg_ha), 1)

    planting_method = plan_original_input.get('planting_method') or plan_original_input.get('plantingMethod') or plan_original_input.get('planting_method_code') or 'transplanting'
    planting_method_norm = str(planting_method).strip().lower()
    is_direct_seeding = ('direct' in planting_method_norm) or ('直播' in str(planting_method))
    if not phase_ratio_override:
        phase_ratio_override = {'基施': 0.15, '分蘖肥': 0.55, '穗肥': 0.30} if is_direct_seeding else dict(DEFAULT_PHASE_RATIO)

    nur = plan_original_input.get('nutrient_utilization_rates') if isinstance(plan_original_input.get('nutrient_utilization_rates'), dict) else {}
    n_nue = nur.get('N')
    p_nue = nur.get('P')
    k_nue = nur.get('K')
    if n_nue is None and isinstance(computed_core, dict):
        n_nue = deep_get(computed_core, ['nitrogen_usage_detail', 'NUE_used'], default=None)
    base_N_for_ratio = 0.0 if float(ty_val or 0) <= 0 else float(N_soil_adjusted_kg_ha or 0.0)

    fertilizer_plan = compute_fertilizer_plan(
        N_applied_final_kg_ha,
        base_N_for_ratio=base_N_for_ratio,
        npk_ratio=npk_ratio_override if isinstance(npk_ratio_override, dict) else None,
        phase_ratio=phase_ratio_override if isinstance(phase_ratio_override, dict) else None,
        decimals=DEFAULT_FERTILIZER_DECIMALS,
        n_utilization=n_nue,
        p_utilization=p_nue,
        k_utilization=k_nue,
        options=(
            {
                **options,
                "use_stage_efficiency_correction": bool(options.get("use_stage_efficiency_correction")),
            }
            if isinstance(options, dict)
            else None
        ),
    )
    try:
        log_info(f"肥料比例生效: N:P2O5:K2O={fertilizer_plan.get('N_P_K_比')}; phase={fertilizer_plan.get('比例')}")
    except Exception:
        pass

    if enable_diagnostics:
        diagnostics.setdefault('density_design', {'基本苗数_OPD': opd, '参考施氮量': N_base_kg_ha})

    P = float(yield_derivation_detail.get('有效穗数_株每平方米') or 60.0)
    G = float((normalized.get('cultivar') or {}).get('panicle_grain_number') or 120.0)
    F = max(0.0, min(1.0, float(yield_derivation_detail.get('估算结实率_组成法') or 0.9)))
    W = float((normalized.get('cultivar') or {}).get('gw') or 25.0)
    mu_panicles_wan = P * (2.0 / 30.0)

    agronomic_bundle = derive_agronomic_indicators(plan_original_input)
    agronomic_population = agronomic_bundle.get('群体指标') if isinstance(agronomic_bundle, dict) else {}
    agronomic_yield = agronomic_bundle.get('产量与构成') if isinstance(agronomic_bundle, dict) else {}
    agronomic_detail = agronomic_bundle.get('产量推导详情') if isinstance(agronomic_bundle, dict) else {}
    agronomic_meta = agronomic_bundle.get('meta') if isinstance(agronomic_bundle, dict) else {}
    agronomic_forward = derive_agronomic_forward_metrics(plan_original_input)
    authoritative_agronomic = agronomic_meta if isinstance(agronomic_meta, dict) and agronomic_meta else agronomic_forward
    if authoritative_agronomic:
        P = float(authoritative_agronomic.get('panicles_m2') or P)
        G = float(authoritative_agronomic.get('spikelets_per_panicle') or G)
        F = float(authoritative_agronomic.get('setting_rate') or F)
        W = float(authoritative_agronomic.get('gw_g') or W)
        y_components_kg_per_mu = float(authoritative_agronomic.get('realistic_yield_mu') or 0.0)
        predicted_yield_components_kg_per_mu = y_components_kg_per_mu
        predicted_yield_used_kg_per_mu = y_components_kg_per_mu
        mu_panicles_wan = float(authoritative_agronomic.get('panicles_wan_mu') or mu_panicles_wan)
        if adjusted_yield_components_kg_per_mu is None:
            adjusted_yield_components_kg_per_mu = y_components_kg_per_mu
    else:
        y_components_kg_per_mu = P * G * F * W * 0.0006666667

    if agronomic_detail:
        for k, v in agronomic_detail.items():
            yield_derivation_detail.setdefault(k, v)
    yield_derivation_detail.setdefault('有效穗数_株每平方米', float(P))
    yield_derivation_detail.setdefault('每穗粒数_粒每穗', float(G))
    yield_derivation_detail.setdefault('估算结实率_组成法', float(F))
    yield_derivation_detail.setdefault('千粒重_g', float(W))
    yield_derivation_detail.setdefault('千粒重_g每千粒', float(W))
    yield_derivation_detail.setdefault('环境应激因子', float(stress_breakdown_final.get('total_stress_factor') or 1.0))
    yield_derivation_detail.setdefault('应激调整后预测产量_kg每亩', float(adjusted_yield_components_kg_per_mu or predicted_yield_used_kg_per_mu or 0.0))
    yield_derivation_detail.setdefault('亩穗数_万每亩', float(mu_panicles_wan))

    fert_total = (fertilizer_plan or {}).get('总量') or {}
    fert_split = (fertilizer_plan or {}).get('阶段拆分') or {}
    fert_ratio = (fertilizer_plan or {}).get('比例') or {}

    # 区域上限约束后的最终施氮量：后续 summary / PDF / 环境排放都必须用这个值
    final_n_for_output_kg_ha = safe_float(
        (fert_total or {}).get("N"),
        safe_float(N_applied_final_kg_ha, 0.0) or 0.0,
    ) or 0.0
    final_n_for_output_kg_ha = round(float(final_n_for_output_kg_ha), 1)

    # 如果触发了江苏/上海区域上限，把说明补进施肥调整建议
    regional_notes = deep_get(fertilizer_plan, ["区域施肥约束", "notes"], default=[])
    if isinstance(regional_notes, list) and regional_notes:
        note_text = "；".join(str(x) for x in regional_notes if x)
        if note_text:
            fert_adjust_msg = (
                f"{fert_adjust_msg}\n{note_text}\n"
                f"区域约束后最终施N：{final_n_for_output_kg_ha} kg/ha"
            ).strip()

    fert_npk_ratio_str = (fertilizer_plan or {}).get('N_P_K_比')
    fertilizer_table = {
        '施用量_N_kg每公顷': float(fert_total.get('N') or 0.0),
        '施用量_P2O5_kg每公顷': float(fert_total.get('P2O5') or 0.0),
        '施用量_K2O_kg每公顷': float(fert_total.get('K2O') or 0.0),
        '施用量_P205_kg每公顷': float(fert_total.get('P2O5') or 0.0),
        '施用量_K20_kg每公顷': float(fert_total.get('K2O') or 0.0),
        '阶段拆分': fert_split,
        '施肥比例': fert_ratio,
        'N_P_K_总量比': fert_npk_ratio_str,
        'totals_kg_mu': {
            'N': (kg_ha_to_kg_mu(fert_total.get('N')) if kg_ha_to_kg_mu(fert_total.get('N')) is not None else 0.0),
            'P2O5': (kg_ha_to_kg_mu(fert_total.get('P2O5')) if kg_ha_to_kg_mu(fert_total.get('P2O5')) is not None else 0.0),
            'K2O': (kg_ha_to_kg_mu(fert_total.get('K2O')) if kg_ha_to_kg_mu(fert_total.get('K2O')) is not None else 0.0),
        },
        'phase_split_kg_mu': {
            nutr: {
                stage: (kg_ha_to_kg_mu(val) if kg_ha_to_kg_mu(val) is not None else 0.0)
                for stage, val in by_stage.items()
            }
            for nutr, by_stage in (fert_split or {}).items()
            if isinstance(by_stage, dict)
        },
    }

    output_base = _collect_output_base_fields(raw_input, soil_info if isinstance(soil_info, dict) else {}, soil_test if isinstance(soil_test, dict) else {})
    lat = output_base['lat']
    lon = output_base['lon']
    loc = output_base['loc']
    soil_test_out = output_base['soil_test_out']

    summary = _build_summary_block(
        raw_input=raw_input,
        ty_val=ty_val,
        predicted_yield_components_kg_per_mu=predicted_yield_components_kg_per_mu,
        predicted_yield_used_kg_per_mu=predicted_yield_used_kg_per_mu,
        mu_panicles_wan=mu_panicles_wan,
        opd=opd,
        agronomic_population=agronomic_population,
        authoritative_agronomic=authoritative_agronomic if isinstance(authoritative_agronomic, dict) else {},
        fert_total=fert_total if isinstance(fert_total, dict) else {},
        N_applied_final_kg_ha=final_n_for_output_kg_ha,
        soil_n_supply_estimate=soil_n_supply_estimate,
        soil_n_supply_source=soil_n_supply_source,
        N_soil_adjusted_kg_ha=N_soil_adjusted_kg_ha,
        stress_adjusted_recommended_N=stress_adjusted_recommended_N,
        mean_temp_assumed=mean_temp_assumed,
        weather_info=weather_info if isinstance(weather_info, dict) else {},
        humidity_assumed=humidity_assumed,
        mineralization_val=mineralization_val,
        stage_summary_list=stage_summary_list,
        cumulative_gdd_all=cumulative_gdd_all,
        fert_npk_ratio_str=fert_npk_ratio_str,
        fert_ratio=fert_ratio if isinstance(fert_ratio, dict) else {},
        _water_mm=_water_mm,
        total_rain=total_rain,
        options=options if isinstance(options, dict) else {},
    )

    if sr_kg_per_mu is not None:
        summary['适宜播种量_公斤每亩'] = round(float(sr_kg_per_mu), 3)
        summary['播田播种量_公斤每亩'] = round(float(sr_kg_per_mu), 3)
    if sr_kg_per_ha is not None:
        summary['适宜播种量_公斤每公顷'] = round(float(sr_kg_per_ha), 3)
        summary['播田播种量_公斤每公顷'] = round(float(sr_kg_per_ha), 3)
    sp_val = safe_float(normalized.get('seedPurity'))
    gr_val = safe_float(normalized.get('germinationRate'))
    er_val = safe_float(normalized.get('emergenceRate'))
    if sp_val is not None:
        summary['种子纯净度_SP'] = round(float(sp_val), 4)
    if gr_val is not None:
        summary['发芽率_GR'] = round(float(gr_val), 4)
    if er_val is not None:
        summary['出苗率_ER'] = round(float(er_val), 4)

    recommendations, diagnostics_out, environment_metrics_out = _build_recommendations_and_diagnostics(
        fertilizer_plan=fertilizer_plan,
        fert_ratio=fert_ratio if isinstance(fert_ratio, dict) else {},
        fert_total=fert_total if isinstance(fert_total, dict) else {},
        stress_breakdown_final=stress_breakdown_final,
        N_base_kg_ha=N_base_kg_ha,
        soil_n_supply_estimate=soil_n_supply_estimate,
        N_soil_adjusted_kg_ha=N_soil_adjusted_kg_ha,
        stress_adjusted_recommended_N=stress_adjusted_recommended_N,
        N_applied_final_kg_ha=final_n_for_output_kg_ha,
        fert_adjust_msg=fert_adjust_msg,
        total_rain=total_rain,
        _water_mm=_water_mm,
        predicted_yield_used_kg_per_mu=predicted_yield_used_kg_per_mu,
        predicted_yield_components_kg_per_mu=predicted_yield_components_kg_per_mu,
        ty_val=ty_val,
        diagnostics=diagnostics,
        weather_info=weather_info if isinstance(weather_info, dict) else {},
        soil_n_supply_source=soil_n_supply_source,
        adjusted_yield_components_kg_per_mu=adjusted_yield_components_kg_per_mu,
        y_components_kg_per_mu=y_components_kg_per_mu,
        authoritative_agronomic=authoritative_agronomic if isinstance(authoritative_agronomic, dict) else {},
        optimization_block=optimization_block,
    )

    def _placeholder_info(blob: Any) -> dict[str, Any]:
        src = ''
        try:
            if isinstance(blob, dict):
                src = str(blob.get('source') or '')
        except Exception:
            src = ''
        src_l = src.lower()
        return {
            'used_placeholder': ('placeholder' in src_l) or ('dev-generated' in src_l),
            'source': src or None,
        }

    recommendations.setdefault('external_data_placeholders', {}).update({
        'weather': _placeholder_info(weather_info if isinstance(weather_info, dict) else {}),
        'soil': _placeholder_info(soil_info if isinstance(soil_info, dict) else {}),
    })

    tables['肥料施用'] = fertilizer_table
    tables['产量与构成'] = dict(agronomic_yield) if isinstance(agronomic_yield, dict) else {}
    tables['群体指标'] = dict(agronomic_population) if isinstance(agronomic_population, dict) else {}
    tables['群体特征'] = dict(agronomic_population) if isinstance(agronomic_population, dict) else {}
    tables.setdefault('产量推导详情', {}).update(yield_derivation_detail if isinstance(yield_derivation_detail, dict) else {})
    tables['生育进程'] = stage_details if isinstance(stage_details, dict) else {}
    tables['基准信息'] = {
        'location': loc,
        '决策地点': loc or 'UNRESOLVED',
        '决策田块': output_base.get('field_name') or 'UNRESOLVED',
        '地点': loc or 'UNRESOLVED',
        'latitude': lat,
        'longitude': lon,
        '前茬收获期': output_base.get('prev_harvest_period'),
        '前茬作物': output_base.get('prev_crop'),
        '土壤类型': output_base.get('soil_type_val'),
        '有机质含量_g_per_kg': output_base.get('organic_matter_val'),
        '有机质_g_per_kg': output_base.get('organic_matter_val') if output_base.get('organic_matter_val') is not None else 'UNKNOWN',
        'organic_matter_g_per_kg': output_base.get('organic_matter_val') if output_base.get('organic_matter_val') is not None else 'UNKNOWN',
        '全氮含量_g_per_kg': output_base.get('total_n_val'),
        'total_n_g_per_kg': output_base.get('total_n_val') if output_base.get('total_n_val') is not None else 'UNKNOWN',
    }
    tables['土壤检测'] = soil_test_out if isinstance(soil_test_out, dict) else {}
    tables['播种信息'] = {
        '品种名称': raw_input.get('plantingVariety') or raw_input.get('varietyName') or raw_input.get('variety'),
        '播种期': raw_input.get('actualSowingDate') or raw_input.get('sowingDate'),
        '种植方式': raw_input.get('plantingMethod') or raw_input.get('plantingSystem'),
        '育秧方式': raw_input.get('breedingMethod'),
        '移栽叶龄': raw_input.get('transplantLeafAge'),
        '播种深度(cm)': raw_input.get('sowingDepth'),
        '播田播种量_公斤每亩': round(float(sr_kg_per_mu), 3) if sr_kg_per_mu is not None else None,
        '播田播种量_公斤每公顷': round(float(sr_kg_per_ha), 3) if sr_kg_per_ha is not None else None,
    }
    tables['气象数据'] = {
        'digest': {
            'rain_total_mm': float(total_rain) if total_rain is not None else None,
            'avg_temp_C': float(mean_temp_assumed) if mean_temp_assumed is not None else None,
            'provider': deep_get(weather_info, ['digest', 'provider'], default=weather_info.get('provider') if isinstance(weather_info, dict) else None),
        },
        'daily_count': len(weather_info.get('daily') or []) if isinstance(weather_info, dict) else 0,
    }
    tables['水分管理'] = {
        'growth_stage_water': water_growth_stage if isinstance(water_growth_stage, dict) else {'total_irrigation_mm': (float(_water_mm) if _water_mm is not None else None)},
        'daily': water_daily_rows if isinstance(water_daily_rows, list) else [],
        'mode': 'daily_computed' if isinstance(water_management_calc, dict) and water_management_calc.get('daily') else 'stage_summary',
    }
    tables['水分'] = {'灌溉需水_mm': safe_float(_water_mm, 0.0) or 0.0}
    tables.setdefault('植物保护', {})
    tables.setdefault('扩展计算', {}).update({
        '土壤氮素矿化量_TTMN_kg每公顷': safe_float(mineralization_val, 0.0) or 0.0,
        '土壤氮素矿化速率_占位': 0.0,
    })

    plan_out = {
        'summary': summary,
        'tables': tables,
        'recommendations': recommendations,
        'diagnostics': diagnostics_out,
        'logs': logs,
        'original_input': plan_original_input,
        'computed_core': computed_core if isinstance(computed_core, dict) else (computed_core or {}),
        'computed': {**computed_out},
        'environment_metrics': environment_metrics_out,
    }
    plan_out['soil_test'] = {
        'alkali_hydrolyzable_n_mg_per_kg': soil_test_out.get('碱解氮含量_mg_per_kg') if soil_test_out.get('碱解氮含量_mg_per_kg') is not None else 'UNKNOWN',
        'available_n_mg_per_kg': soil_test_out.get('速效氮含量_mg_per_kg') if soil_test_out.get('速效氮含量_mg_per_kg') is not None else 'UNKNOWN',
        'available_p_mg_per_kg': soil_test_out.get('有效磷含量_mg_per_kg') if soil_test_out.get('有效磷含量_mg_per_kg') is not None else 'UNKNOWN',
        'available_k_mg_per_kg': soil_test_out.get('有效钾含量_mg_per_kg') if soil_test_out.get('有效钾含量_mg_per_kg') is not None else 'UNKNOWN',
    }
    recommendations['water_management'] = tables.get('水分管理')
    plan_out['weather'] = {}
    if isinstance(weather_info, dict):
        plan_out['weather']['daily'] = weather_info.get('daily')
        if isinstance(weather_info.get('digest'), dict):
            plan_out['weather']['digest'] = weather_info['digest']

    _populate_frontend_report_v2(
        computed_out=computed_out,
        summary=summary,
        tables=tables,
        fertilizer_plan=fertilizer_plan,
        fert_strategy=recommendations.get('fertilizer_strategy') or {},
        weather_info=weather_info if isinstance(weather_info, dict) else {},
        raw_input=raw_input,
        loc=loc,
        lat=lat,
        lon=lon,
        ty_val=ty_val,
        total_days=total_days,
    )
    _apply_final_agronomic_output_rules(plan_out)
    _finalize_plan_postprocessing(
        plan_out=plan_out,
        computed_out=computed_out,
        agronomic_yield=agronomic_yield if isinstance(agronomic_yield, dict) else {},
        predicted_yield_components_kg_per_mu=predicted_yield_components_kg_per_mu,
        predicted_yield_used_kg_per_mu=predicted_yield_used_kg_per_mu,
        ty_val=ty_val,
        adjusted_yield_components_kg_per_mu=adjusted_yield_components_kg_per_mu,
        stress_breakdown_final=stress_breakdown_final,
        plan_original_input=plan_original_input,
    )

    return plan_out


def _default_cli_payload() -> dict:
    return {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "seedPurity": 98.0,
        "germinationRate": 90.0,
        "emergenceRate": 85.0,
        "varietyParams": {"SP": 98, "GR": 90, "ER": 85, "GW": 24.0},
        "cultivar": {"gw": 24.0},
        "options": {"allow_non_weather_defaults": True},
    }


def now_beijing() -> datetime:
    return datetime.now(timezone(timedelta(hours=8)))


def execute_prescription_task(payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
    raw_payload = payload if isinstance(payload, dict) else _default_cli_payload()
    task_id = f"prescription_{now_beijing().strftime('%Y%m%d_%H%M%S_%f')}"
    task_dir = Path(_ENGINE_OUTPUT_DIR) / task_id
    task_dir.mkdir(parents=True, exist_ok=True)

    input_path = canonical_task_artifact_path(task_dir, "input")
    result_path = canonical_task_artifact_path(task_dir, "json")
    pdf_path = canonical_task_artifact_path(task_dir, "pdf")

    input_path.write_text(
        json.dumps(raw_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    plan_out = build_full_plan(raw_payload)
    result_path.write_text(
        json.dumps(plan_out, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    generate_pdf_report(plan_out, str(pdf_path))

    artifacts: dict[str, dict[str, Any]] = {}
    for artifact_type, canonical_path in {
        "input": input_path,
        "json": result_path,
        "pdf": pdf_path,
    }.items():
        alias_paths = artifact_alias_paths(task_dir, artifact_type)
        for alias_path in alias_paths:
            if artifact_type == "pdf":
                alias_path.write_bytes(canonical_path.read_bytes())
            else:
                alias_path.write_text(canonical_path.read_text(encoding="utf-8"), encoding="utf-8")
        artifacts[artifact_type] = {
            "name": canonical_path.name,
            "path": str(canonical_path.resolve()),
            "aliases": [str(p.resolve()) for p in alias_paths],
        }

    return {
        "status": "success",
        "task_id": task_id,
        "task_dir": str(task_dir.resolve()),
        "input_file": artifacts["input"]["path"],
        "result_file": artifacts["json"]["path"],
        "pdf_file": artifacts["pdf"]["path"],
        "artifacts": artifacts,
    }

if __name__ == '__main__':
    try:
        from generate_full_plan_legacy import main as _legacy_main
    except Exception:
        _legacy_main = None
    if _legacy_main is None:
        raise SystemExit(1)
    raise SystemExit(_legacy_main())

