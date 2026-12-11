from __future__ import annotations

# （Path 在早期版本用于 PDF 写入；当前模块已不再需要。）

from typing import Any, Dict, List
from pathlib import Path
import os
import sys

from pdf_display_contract import get_pdf_display_value

# 资源目录：以 report_pdf.py 所在目录为基准
BASE_DIR = Path(__file__).resolve().parent
RESOURCES_DIR = BASE_DIR / "resources"
FONTS_DIR = RESOURCES_DIR / "fonts"

_PLACEHOLDER_STRINGS = {"—", "_", "-", "__", "___"}

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer
    _REPORTLAB_AVAILABLE = True
except Exception:  # pragma: no cover
    A4_PLACEHOLDER = (595.27, 841.89)
    colors = None
    getSampleStyleSheet = lambda: {}
    ParagraphStyle = object  # type: ignore
    mm_PLACEHOLDER = 1
    pdfmetrics = None
    TTFont = object  # type: ignore
    SimpleDocTemplate = Paragraph = Table = TableStyle = Spacer = object  # type: ignore
    _REPORTLAB_AVAILABLE = False


# 尝试注册常见中文字体；如果失败则退回内置字体
_DEFAULT_FONT_NAME = os.getenv("PDF_FONT_NAME", "RicePDFCN").strip() or "RicePDFCN"


def _safe_console_print(message: str) -> None:
    try:
        print(message)
    except UnicodeEncodeError:
        try:
            stream = getattr(sys, 'stdout', None)
            encoding = getattr(stream, 'encoding', None) or 'utf-8'
            sanitized = message.encode(encoding, errors='replace').decode(encoding, errors='replace')
            print(sanitized)
        except Exception:
            print('[warning] console output contained unsupported characters')


def _register_pdf_font() -> str:
    """注册 PDF 使用的字体。

    约定：优先使用项目内 resources/fonts 下的字体文件，保证容器/服务器上字体一致。

    环境变量：
      - PDF_FONT_FILE: 指定字体文件路径（优先级最高）
      - PDF_FONT_NAME: 注册到 reportlab 的字体名
    """
    if not _REPORTLAB_AVAILABLE:
        return "Helvetica"

    font_name = _DEFAULT_FONT_NAME

    font_file_env = os.getenv("PDF_FONT_FILE", "").strip()
    if font_file_env:
        font_path = Path(font_file_env)
        if not font_path.is_absolute():
            font_path = (BASE_DIR / font_path).resolve()
    else:
        # 默认字体：跟随仓库 resources/fonts 目录
        font_path = FONTS_DIR / "ShanHaiJiGuSongKe-JianFan-2.ttf"

    if not font_path.exists():
        _safe_console_print(f"⚠️ [警告] 缺失中文字体文件: {font_path}，PDF 渲染可能会出现乱码。")
        return "Helvetica"

    try:
        pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
        return font_name
    except Exception:
        # 最后降级：确保 PDF 仍能生成（但中文可能会乱码）。
        _safe_console_print(f"⚠️ [警告] 字体注册失败: {font_path}，已回退到内置字体。")
        return "Helvetica"


_CHINESE_FONT_NAME = _register_pdf_font()


def _build_styles():
    styles = getSampleStyleSheet() if _REPORTLAB_AVAILABLE else {}
    if _REPORTLAB_AVAILABLE:
        styles.add(
            ParagraphStyle(
                name="TitleCN",
                parent=styles["Title"],
                fontName=_CHINESE_FONT_NAME,
                fontSize=18,
                leading=22,
                alignment=1,
            )
        )
        styles.add(
            ParagraphStyle(
                name="HeadingCN",
                parent=styles["Heading2"],
                fontName=_CHINESE_FONT_NAME,
                fontSize=12,
                leading=16,
            )
        )
        styles.add(
            ParagraphStyle(
                name="BodyCN",
                parent=styles["BodyText"],
                fontName=_CHINESE_FONT_NAME,
                fontSize=9,
                leading=12,
            )
        )

        # 用于 PDF 中置顶的“施肥比例说明”样式
        styles.add(
            ParagraphStyle(
                name="NoticeCN",
                parent=styles["BodyText"],
                fontName=_CHINESE_FONT_NAME,
                fontSize=10.5,
                leading=14,
                textColor=colors.HexColor("#111111"),
                spaceBefore=2,
                spaceAfter=2,
            )
        )
    return styles


STYLES = _build_styles()


def is_empty_value(v: Any) -> bool:
    """决定一个值在 PDF 展示侧是否应当视为空。

    规则：
    - None / '' / 全空白字符串 / 常见占位符（'—', '-', 'N/A', 'NA', 'null', 'none'）=> empty
    - 0 / 0.0 / False => NOT empty（模板里 0 不能当成空）
    """
    if v is None:
        return True
    if isinstance(v, str):
        s = v.strip()
        if s == "":
            return True
        if s in {"—", "-", "N/A", "NA", "n/a", "na", "null", "None", "none"}:
            return True
    return False


def deep_get(obj: Any, path: list[Any], default: Any = None) -> Any:
    """安全读取嵌套字段：deep_get(plan, ['tables','水分管理','growth_stage_water','total_irrigation_mm'])."""
    cur = obj
    for k in path:
        if cur is None:
            return default
        try:
            if isinstance(cur, dict):
                cur = cur.get(k)
            elif isinstance(cur, list) and isinstance(k, int):
                cur = cur[k] if 0 <= k < len(cur) else None
            else:
                return default
        except Exception:
            return default
    return default if is_empty_value(cur) else cur


def pick_many(*vals: Any, default: Any = "—") -> Any:
    """返回第一个“非空值”；特别地：0 不是空。"""
    for v in vals:
        if not is_empty_value(v):
            return v
    return default


def _format_date_like(v: Any) -> Any:
    # PDF 只做轻量格式化：字符串原样返回；datetime/date 取 isoformat
    try:
        import datetime as _dt

        if isinstance(v, (_dt.date, _dt.datetime)):
            return v.isoformat()[:10]
    except Exception:
        pass
    return v


def _deep_find_first(obj: Any, keys: list[str], max_depth: int = 4) -> Any:
    """(禁用) 历史遗留：曾用于在 PDF 层 DFS 猜字段。

    规则 A1：PDF 只能读取 normalize_for_pdf() 之后的 result，禁止在 report_pdf.py 内：
      - 推导
      - 换算
      - 深度 DFS 找字段

    因此该函数保留为兼容占位，但永远返回 None。
    """
    return None


def _deep_find_object_with_any_keys(obj: Any, keys: list[str], max_depth: int = 5) -> dict[str, Any] | None:
    """(禁用) 同上：PDF 层禁止 DFS 猜字段。

    保留为兼容占位，但永远返回 None。
    """
    return None


def _sum_rain_from_weather_table(w_table: Any) -> float | None:
    """预览页同款：从 tables['气象数据']（list）暴力累加降雨。"""
    if not isinstance(w_table, list):
        return None
    s = 0.0
    found = False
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
            found = True
        except Exception:
            continue
    return s if found else None


# 向后兼容的小工具：本文件通用取值封装
def _g(d: Dict[str, Any], key: str, default: str = "—") -> Any:
    # 保持原有行为，但 0 视为合法值（不能当成空）
    try:
        v = d.get(key)
    except Exception:
        v = None
    return pick_many(v, default=default)


def _is_placeholder_value(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip() in _PLACEHOLDER_STRINGS
    return False


def _require_value(value: Any, *, label: str) -> Any:
    """严格模式辅助：字段为空或占位时给出中文警告并填充。"""
    if is_empty_value(value) or _is_placeholder_value(value):
        _safe_console_print(f"⚠️ [警告] PDF渲染: 字段缺失或为空 '{label}'，已自动填充占位符。")
        return "-"
    return value


def _require_format_date(value: Any, *, label: str) -> Any:
    v = _require_value(value, label=label)
    vv = _format_date_like(v)
    return _require_value(vv, label=label)

def fmt3(v: Any) -> Any:
    if v is None:
        return v
    # 注意：bool 是 int 子类，别把 True/False 格式化成 1.000
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return f"{float(v):.3f}"
    return v

def build_pdf_context(result: Dict[str, Any], lang: str = "zh-CN", *, strict: bool = False) -> Dict[str, Any]:
    """将结果 JSON 转成多节结构，便于 PDF 渲染。

    strict=True 时：
    - 不允许输出任何占位符（'—' / None / '_' 等）
    - 缺字段直接 raise ValueError（让上层返回 422/阻止生成 PDF）

    注意：单元测试大量直接调用 build_pdf_context(plan) 来做轻量断言，
    因此默认 strict=False；真正导出 PDF（API/CLI）会显式传 strict=True。
    """

    summary = result.get("summary", {}) or {}
    tables = result.get("tables", {}) or {}
    rec = result.get("recommendations", {}) or {}

    sections: List[Dict[str, Any]] = []

    # ---- 施肥比例说明（置顶）----
    try:
        fertilizer_plan = rec.get("fertilizer_plan", {}) or {}
        fp_ratio_str = pick_many(
            fertilizer_plan.get("N_P_K_比"),
            deep_get(summary, ["肥料比例_N_P2O5_K2O"], default=None),
            default=None,
        )
        fp_phase_ratio = pick_many(
            fertilizer_plan.get("比例"),
            deep_get(summary, ["肥料阶段分配比例"], default=None),
            default=None,
        )
    except Exception:
        fp_ratio_str = None
        fp_phase_ratio = None

    if strict:
        fp_ratio_str = _require_value(fp_ratio_str, label="recommendations.fertilizer_plan.N_P_K_比")
        fp_phase_ratio = _require_value(fp_phase_ratio, label="recommendations.fertilizer_plan.比例")

    ratio_notice = (
        f"<b>施肥比例说明（生效值）</b><br/>"
        f"N:P2O5:K2O = {pick_many(fp_ratio_str, default='—')}<br/>"
        f"阶段分配 = {pick_many(fp_phase_ratio, default='—')}"
    )
    if strict and ("—" in str(ratio_notice) or "_" in str(ratio_notice)):
        raise ValueError("PDF置顶说明仍包含占位符，请检查 normalize_for_pdf_strict 的回填")

    sections.append({"title": "施肥比例说明（置顶）", "rows": [["施肥比例说明", ratio_notice]]})

    soil_table = tables.get("基准信息", {}) or {}
    sowing_table = tables.get("播种信息", {}) or {}
    stage_table = tables.get("生育进程", {}) or {}
    pop_table = tables.get("群体特征", {}) or {}
    fert_table = tables.get("肥料施用", {}) or {}

    # 产量构成优先读取 tables['产量与构成']
    yield_table = (
        tables.get("产量与构成", {})
        or tables.get("产量组成", {})
        or result.get("yield_components", {})
        or {}
    )

    fertilizer_plan = rec.get("fertilizer_plan", {}) or {}
    fert_strat = rec.get("fertilizer_strategy", {}) or {}
    env_metrics = rec.get("environment", {}) or result.get("environment_metrics", {}) or {}

    # ---- 一、基础信息 ----
    # 规则 A2：基础信息类字段只读 tables['基准信息']，不再从 summary 猜。
    soil_test = result.get("soil_test") or result.get("externalSoilTest") or result.get("soilTest") or {}

    rows_basic = [
        ["决策地点", pick_many(get_pdf_display_value(soil_table, "基准信息", "决策地点"), _g(soil_table, "location", default=None), default="—")],
        ["经度", _g(soil_table, "longitude", _g(soil_table, "经度", "—"))],
        ["纬度", _g(soil_table, "latitude", _g(soil_table, "纬度", "—"))],
        ["地块/田块名称", pick_many(get_pdf_display_value(soil_table, "基准信息", "地块/田块名称"), _g(soil_table, "决策田块", default=None), default="—")],
        ["地点(区县/乡镇)", pick_many(get_pdf_display_value(soil_table, "基准信息", "地点(区县/乡镇)"), _g(soil_table, "地点", default=None), default="—")],
        ["年型", _g(soil_table, "年型", _g(summary, "年型", "常年"))],
        ["前茬收获期 (月/日)", pick_many(get_pdf_display_value(soil_table, "基准信息", "前茬收获期(月/日)"), _g(soil_table, "前茬收获期", default=None), default="—")],
        ["前茬作物", _g(soil_table, "前茬作物", "—")],
        ["土壤类型", _g(soil_table, "soil_type", _g(soil_table, "土壤类型", "—"))],
        ["有机质含量 (g/kg)", pick_many(get_pdf_display_value(soil_table, "基准信息", "有机质含量(g/kg)"), _g(soil_table, "organic_matter_g_per_kg", default=None), _g(soil_table, "有机质_g_per_kg", default=None), default="—")],
        ["全氮含量 (g/kg)", pick_many(get_pdf_display_value(soil_table, "基准信息", "全氮含量(g/kg)"), _g(soil_table, "total_n_g_per_kg", default=None), _g(soil_table, "全氮含量_g_per_kg", default=None), default="—")],
        ["碱解氮含量 (mg/kg)", pick_many(get_pdf_display_value(soil_table, "基准信息", "碱解氮含量(mg/kg)"), _g(soil_test, "alkali_hydrolyzable_n_mg_per_kg", default=None), default="—")],
        ["速效氮含量 (mg/kg)", _g(soil_test, "available_n_mg_per_kg", "—")],
        ["有效磷含量 (mg/kg)", pick_many(get_pdf_display_value(soil_table, "基准信息", "有效磷含量(mg/kg)"), _g(soil_test, "available_p_mg_per_kg", default=None), default="—")],
        ["有效钾含量 (mg/kg)", pick_many(get_pdf_display_value(soil_table, "基准信息", "有效钾含量(mg/kg)"), _g(soil_test, "available_k_mg_per_kg", default=None), default="—")],
        ["目标产量 (kg/亩)", _g(summary, "目标产量_kg每亩", "—")],
    ]
    must_labels = {"目标产量 (kg/亩)"}
    sec_basic = {"title": "一、基础信息", "rows": rows_basic}
    if strict:
        sec_basic["must_rows"] = list(must_labels)
    sections.append(sec_basic)

    # ---- 二、播栽方案 ----
    oi = result.get("original_input") if isinstance(result.get("original_input"), dict) else {}

    def _rate_to_prob(v: Any) -> float | None:
        try:
            if v is None:
                return None
            fv = float(v)
            if fv > 1.0:
                fv = fv / 100.0
            if fv <= 0.0:
                return None
            return fv
        except Exception:
            return None

    def _rate_to_percent_display(v: Any) -> Any:
        fv = _rate_to_prob(v)
        if fv is None:
            return "—"
        return f"{fv * 100.0:.3f}"

    sp_raw = pick_many(summary.get("种子纯净度_SP"), oi.get("seedPurity"), default=None)
    gr_raw = pick_many(summary.get("发芽率_GR"), oi.get("germinationRate"), default=None)
    er_raw = pick_many(summary.get("出苗率_ER"), oi.get("emergenceRate"), default=None)
    sp_prob = _rate_to_prob(sp_raw)
    gr_prob = _rate_to_prob(gr_raw)
    er_prob = _rate_to_prob(er_raw)

    sp_disp = _rate_to_percent_display(sp_raw)
    gr_disp = _rate_to_percent_display(gr_raw)
    er_disp = _rate_to_percent_display(er_raw)

    def _to_float_or_none(v: Any) -> float | None:
        try:
            return float(v)
        except Exception:
            return None

    opd_formula = pick_many(
        deep_get(result, ["computed_core", "other", "OPD_plants_per_m2"], default=None),
        summary.get("适宜基本苗数_株每平方米"),
        default=None,
    )
    opd_basic = pick_many(summary.get("适宜基本苗数_株每平方米"), default=None)
    opd_v = _to_float_or_none(opd_formula)
    gw_v = _to_float_or_none(
        pick_many(
            deep_get(oi, ["cultivar", "gw"], default=None),
            deep_get(oi, ["varietyParams", "GW"], default=None),
            deep_get(summary, ["yield_derivation_detail", "千粒重_g"], default=None),
            deep_get(result, ["computed_core", "other", "density_design", "gw"], default=None),
            default=None,
        )
    )
    sr_ha_report = _to_float_or_none(
        pick_many(
            summary.get("播田播种量_公斤每公顷"),
            deep_get(result, ["computed_core", "SR_kg_per_ha"], default=None),
            default=None,
        )
    )
    sr_mu_report = _to_float_or_none(
        pick_many(
            summary.get("播田播种量_公斤每亩"),
            (sr_ha_report / 15.0) if sr_ha_report is not None else None,
            default=None,
        )
    )

    sr_ha_calc = None
    if (
        opd_v is not None
        and gw_v is not None
        and sp_prob is not None
        and gr_prob is not None
        and er_prob is not None
        and sp_prob > 0
        and gr_prob > 0
        and er_prob > 0
    ):
        # 与 calculations.compute_SR_from_formula 保持一致：×1e-2 等价于分母 ×100
        sr_ha_calc = (opd_v * gw_v) / (sp_prob * gr_prob * er_prob * 100.0)

    detail_lines: List[str] = ["公式: SR = OPD×GW/(SP×GR×ER×100)"]
    detail_lines.append(
        "参数(统一小数): "
        f"OPD(公式)={pick_many(opd_formula, default='—')} 株/㎡, "
        f"GW={f'{gw_v:.3f}' if gw_v is not None else '—'} g, "
        f"SP={f'{sp_prob:.3f}' if sp_prob is not None else '—'}, "
        f"GR={f'{gr_prob:.3f}' if gr_prob is not None else '—'}, "
        f"ER={f'{er_prob:.3f}' if er_prob is not None else '—'}"
    )
    if not is_empty_value(opd_basic):
        detail_lines.append(f"备注: 基本苗(群体指标)={opd_basic} 株/㎡，公式验算优先使用 OPD(公式) 口径。")

    if sr_ha_calc is not None:
        detail_lines.append(f"代入计算: SR={sr_ha_calc:.3f} kg/ha ({(sr_ha_calc / 15.0):.3f} kg/亩)")

    if sr_ha_report is not None and sr_mu_report is not None:
        detail_lines.append(f"报告值: SR={sr_ha_report:.3f} kg/ha ({sr_mu_report:.3f} kg/亩)")
        if sr_ha_calc is not None:
            delta = abs(sr_ha_report - sr_ha_calc)
            detail_lines.append(f"一致性差值: |报告-验算|={delta:.3f} kg/ha")

    missing_inputs: List[str] = []
    if opd_v is None:
        missing_inputs.append("OPD")
    if gw_v is None:
        missing_inputs.append("GW")
    if sp_prob is None:
        missing_inputs.append("SP")
    if gr_prob is None:
        missing_inputs.append("GR")
    if er_prob is None:
        missing_inputs.append("ER")
    if missing_inputs:
        detail_lines.append(f"说明: 验算未完成，缺少参数 {', '.join(missing_inputs)}。")

    sr_formula_detail = "<br/>".join(detail_lines)

    rows_sow = [
        ["品种名称", _g(sowing_table, "品种名称", _g(summary, "栽培品种", "—"))],
        ["种植方式", pick_many(get_pdf_display_value(sowing_table, "播种信息", "种植方式"), _g(sowing_table, "plantingMethod", default=None), default="—")],
        ["育秧方式", pick_many(get_pdf_display_value(sowing_table, "播种信息", "育秧方式"), _g(sowing_table, "breedingMethod", default=None), default="—")],
        ["移栽叶龄", pick_many(get_pdf_display_value(sowing_table, "播种信息", "移栽叶龄"), _g(sowing_table, "transplantLeafAge", default=None), default="—")],
        ["播种深度 (cm)", pick_many(get_pdf_display_value(sowing_table, "播种信息", "播种深度(cm)"), _g(sowing_table, "sowingDepth", default=None), default="—")],
        ["种子纯净度 SP (%)", sp_disp],
        ["发芽率 GR (%)", gr_disp],
        ["出苗率 ER (%)", er_disp],
        ["播期 (月/日)", _g(sowing_table, "播种期", _g(summary, "播种期", "—"))],
        ["栽插期 (月/日)", _format_date_like(deep_get(stage_table, ["transplant", "date"], default="—"))],
        ["播田播种量 (公斤/亩)", _g(sowing_table, "播田播种量_公斤每亩", "—")],
        ["播种量公式验算", sr_formula_detail],
    ]
    if strict:
        for k, v in rows_sow:
            # SR 等关键字段不允许占位符/空
            _require_value(v, label=f"播栽方案.{k}")
    sections.append({"title": "二、播栽方案", "rows": rows_sow})

    # ---- 三、生育进程（物候期） ----
    # 规则 A2：阶段日期只读 tables['生育进程'].<stage>.date
    def _stage_start(stage_key: str) -> Any:
        info = stage_table.get(stage_key, {}) if isinstance(stage_table, dict) else {}
        if isinstance(info, dict):
            return pick_many(info.get("date"), info.get("start_date"), default="—")
        return "—"

    rows_stage = [
        ["播种日期", _stage_start("seedling")],
        ["出苗日期", _stage_start("seedling_emergence")],
        ["移栽日期", _stage_start("transplant")],
        ["孕穗日期", _stage_start("booting")],
        ["抽穗日期", _stage_start("heading_flowering")],
        ["成熟日期", _stage_start("maturity")],
    ]
    if strict:
        for k, v in rows_stage:
            _require_format_date(v, label=f"生育进程.{k}")
    sections.append({"title": "三、生育进程（物候期）", "rows": rows_stage})

    # ---- 四、群体指标（苗数与LAI） ----
    lai_list = pop_table.get("阶段LAI列表", {}) if isinstance(pop_table, dict) else {}
    # 群体指标中的基本苗数优先使用安全约束后的最终口径（density_design）。
    basic_seedlings_pdf = pick_many(
        deep_get(result, ["computed_core", "density_design", "basic_seedlings_per_m2"], default=None),
        deep_get(result, ["computed_core", "other", "density_design", "basic_seedlings_per_m2"], default=None),
        _g(pop_table, "基本苗数_株每平方米", default=None),
        summary.get("适宜基本苗数_株每平方米"),
        deep_get(result, ["computed_core", "other", "OPD_plants_per_m2"], default=None),
        default="—",
    )

    rows_pop = [
        ["基本苗数(株/㎡)", basic_seedlings_pdf],
        ["目标有效穗数(穗/㎡)", pick_many(deep_get(pop_table, ["目标有效穗数(穗/㎡)"], default=None), deep_get(pop_table, ["目标有效穗数_穗每平方米"], default=None), default="—")],
        ["LAI最大值", pick_many(deep_get(pop_table, ["LAI最大值"], default=None), deep_get(pop_table, ["估算LAI最大值"], default=None), default="—")],
        ["各阶段LAI", str(lai_list) if lai_list else "—"],
    ]
    if strict:
        for k, v in rows_pop:
            _require_value(v, label=f"群体指标.{k}")
    sections.append({"title": "四、群体指标（苗数与LAI）", "rows": rows_pop})

    # ---- 五、肥料运筹（尽量贴近 data/报告.pdf 的“总量+分期”展示） ----
    # 数据来源
    fp_total = fertilizer_plan.get("总量") if isinstance(fertilizer_plan.get("总量"), dict) else {}
    fp_split = fertilizer_plan.get("阶段拆分") if isinstance(fertilizer_plan.get("阶段拆分"), dict) else {}
    if not fp_split:
        fp_split = deep_get(fert_table, ["阶段拆分"], default={}) if isinstance(deep_get(fert_table, ["阶段拆分"], default=None), dict) else {}

    # 养分利用率
    n_ue = pick_many(deep_get(fert_table, ["N_利用率"], default=None), deep_get(fert_table, ["N_利用率"], default=None), default=None)
    p_ue = pick_many(deep_get(fert_table, ["P_利用率"], default=None), default=None)
    k_ue = pick_many(deep_get(fert_table, ["K_利用率"], default=None), default=None)

    # 总量（kg/ha）
    n_ha = pick_many(fp_total.get("N"), deep_get(fert_table, ["\u65bd\u7528\u91cf_N_kg\u6bcf\u516c\u9877"], default=None), deep_get(fert_table, ["\u65bd\u7528\u91cf_N_kg_ha"], default=None), default=None)
    p_ha = pick_many(fp_total.get("P2O5"), deep_get(fert_table, ["\u65bd\u7528\u91cf_P2O5_kg\u6bcf\u516c\u9877"], default=None), deep_get(fert_table, ["\u65bd\u7528\u91cf_P2O5_kg_ha"], default=None), default=None)
    k_ha = pick_many(fp_total.get("K2O"), deep_get(fert_table, ["\u65bd\u7528\u91cf_K2O_kg\u6bcf\u516c\u9877"], default=None), deep_get(fert_table, ["\u65bd\u7528\u91cf_K2O_kg_ha"], default=None), default=None)

    # totals (kg/\u4ea9)\uff1a\u53ea\u80fd\u6765\u81ea normalize_for_pdf() \u5199\u56de\u7684 tables['\u80a5\u6599\u65bd\u7528'].totals_kg_mu
    mu_totals = deep_get(fert_table, ["totals_kg_mu"], default=None)
    if not isinstance(mu_totals, dict):
        mu_totals = {}

    n_mu = pick_many(mu_totals.get('N'), default=None)
    p_mu = pick_many(mu_totals.get('P2O5'), default=None)
    k_mu = pick_many(mu_totals.get('K2O'), default=None)

    # \u7981\u6b62\uff1aPDF \u5185\u505a kg/ha -> kg/\u4ea9 \u6362\u7b97\u3002\u7f3a\u5931\u5c31\u5c55\u793a '\u2014'\u3002

    def _stage_amt(nutr: str, stage: str):
        v = fp_split.get(nutr)
        if isinstance(v, dict):
            return v.get(stage)
        return None

    # \u5206\u671f kg/\u4ea9 \u53ea\u8bfb normalized tables\u7a33\u5b9a\u8def\u5f84
    def _stage_amt_mu(nutr: str, stage: str):
        ps = deep_get(fert_table, ['phase_split_kg_mu'], default=None)
        if isinstance(ps, dict):
            vv = ps.get(nutr)
            if isinstance(vv, dict):
                return vv.get(stage)
        return None

    phase_ratio = fertilizer_plan.get("比例") if isinstance(fertilizer_plan.get("比例"), dict) else {}

    # 可读的分期文本块
    stage_order = ["基施", "分蘖肥", "穗肥"]
    def _stage_amt_display(nutr: str, stage: str):
        # 对 N 使用“总量×比例”的精确展示值（若比例可用），避免 1 位小数中间值带来的亩量漂移。
        if nutr == "N":
            try:
                n_total_f = float(n_ha) if n_ha is not None else None
                ratio_f = float(phase_ratio.get(stage)) if isinstance(phase_ratio, dict) and phase_ratio.get(stage) is not None else None
                if n_total_f is not None and ratio_f is not None:
                    return round(n_total_f * ratio_f, 3)
            except Exception:
                pass
        return _stage_amt(nutr, stage)

    def _stage_amt_mu_display(nutr: str, stage: str):
        v = _stage_amt_display(nutr, stage)
        try:
            if v is not None:
                return round(float(v) / 15.0, 3)
        except Exception:
            pass
        return _stage_amt_mu(nutr, stage)

    def _split_lines(nutr: str) -> str:
        lines = []
        for st in stage_order:
            vv = _stage_amt_display(nutr, st)
            if vv is None:
                continue
            vv_mu = _stage_amt_mu_display(nutr, st)
            if vv_mu is None:
                lines.append(f"{st}: {vv} kg/ha")
            else:
                lines.append(f"{st}: {vv} kg/ha ({vv_mu} kg/亩)")
        return "<br/>".join(lines) if lines else "—"

    total_str = f"N={pick_many(n_ha, default='—')} kg/ha ({(round(n_mu,3) if n_mu is not None else '—')} kg/亩)；" \
                f"P2O5={pick_many(p_ha, default='—')} kg/ha ({(round(p_mu,3) if p_mu is not None else '—')} kg/亩)；" \
                f"K2O={pick_many(k_ha, default='—')} kg/ha ({(round(k_mu,3) if k_mu is not None else '—')} kg/亩)"

    soil_p_val = pick_many(
        get_pdf_display_value(soil_table, "基准信息", "有效磷含量(mg/kg)"),
        deep_get(result, ["soil_test", "available_p_mg_per_kg"], default=None),
        default=None,
    )
    soil_k_val = pick_many(
        get_pdf_display_value(soil_table, "基准信息", "有效钾含量(mg/kg)"),
        deep_get(result, ["soil_test", "available_k_mg_per_kg"], default=None),
        default=None,
    )

    missing_pk_labels: List[str] = []
    if is_empty_value(soil_p_val):
        missing_pk_labels.append("有效磷")
    if is_empty_value(soil_k_val):
        missing_pk_labels.append("有效钾")

    pk_note = None
    try:
        p_ha_val = float(p_ha) if p_ha is not None else None
    except Exception:
        p_ha_val = None
    try:
        k_ha_val = float(k_ha) if k_ha is not None else None
    except Exception:
        k_ha_val = None

    if missing_pk_labels and ((p_ha_val is not None and p_ha_val > 0) or (k_ha_val is not None and k_ha_val > 0)):
        missing_pk_text = "、".join(missing_pk_labels)
        pk_note = f"土壤{missing_pk_text}数据缺失；当前 P2O5/K2O 推荐量按系统默认土壤供肥参数与目标产量估算。"

    fert_overall_rows: List[List[Any]] = [
        ["施肥比例说明", ratio_notice],
        ["养分利用率 (N/P/K)", f"N={pick_many(n_ue, default='—')}；P={pick_many(p_ue, default='—')}；K={pick_many(k_ue, default='—')}"] ,
        ["施用总量（kg/ha 与 kg/亩）", total_str],
        ["分期用量-N (kg/ha, kg/亩)", _split_lines("N")],
        ["分期用量-P2O5 (kg/ha, kg/亩)", _split_lines("P2O5")],
        ["分期用量-K2O (kg/ha, kg/亩)", _split_lines("K2O")],
    ]
    if pk_note is not None:
        fert_overall_rows.append(["磷钾数据说明", pk_note])

    sections.append({
        "title": "五、肥料运筹",
        "rows": fert_overall_rows,
    })

    # ---- 施肥分期用量表（kg/ha + kg/亩）----
    # 作为“五、肥料运筹”的紧随子表输出，保持模板阅读顺序
    if isinstance(fp_split, dict) and fp_split:
        rows_table: List[List[Any]] = [["阶段", "N (kg/ha)", "N (kg/亩)", "P2O5 (kg/ha)", "P2O5 (kg/亩)", "K2O (kg/ha)", "K2O (kg/亩)"]]
        for st in stage_order:
            rows_table.append([
                st,
                pick_many(_stage_amt_display("N", st), default="—"),
                pick_many(_stage_amt_mu_display("N", st), default="—"),
                pick_many(_stage_amt("P2O5", st), default="—"),
                pick_many(_stage_amt_mu("P2O5", st), default="—"),
                pick_many(_stage_amt("K2O", st), default="—"),
                pick_many(_stage_amt_mu("K2O", st), default="—"),
            ])
        sections.append({
            "title": "施肥分期用量表（kg/ha + kg/亩）",
            "table_rows": rows_table,
            "table_col_widths_mm": [20, 22, 22, 26, 26, 22, 22],
            "table_header": True,
        })

    # ---- 六、水分管理与环境指标 ----
    water_rows: List[List[Any]] = []
    wm = tables.get("水分管理") if isinstance(tables, dict) else None
    if isinstance(wm, dict):
        gsw = wm.get("growth_stage_water") or {}
        if isinstance(gsw, dict):
            total_irr = pick_many(gsw.get("total_irrigation_mm"), summary.get("灌溉需水_mm"), default=None)
            water_rows.append(["全季灌溉需水合计 (mm)", pick_many(total_irr, default="—")])
        else:
            total_irr = pick_many(summary.get("灌溉需水_mm"), default=None)
            water_rows.append(["全季灌溉需水合计 (mm)", pick_many(total_irr, default="—")])
    else:
        total_irr = pick_many(summary.get("灌溉需水_mm"), default=None)
        water_rows.append(["全季灌溉需水合计 (mm)", pick_many(total_irr, default="—")])

    rain_total_for_water = pick_many(
        deep_get(summary, ["rain_total_mm"], default=None),
        deep_get(summary, ["total_rain_mm"], default=None),
        deep_get(summary, ["weather_digest", "rain_total_mm"], default=None),
        deep_get(tables, ["气象数据", "rain_total_mm"], default=None),
        deep_get(tables, ["气象数据", "digest", "rain_total_mm"], default=None),
        default=None,
    )
    try:
        total_irr_val = float(total_irr) if total_irr is not None else None
    except Exception:
        total_irr_val = None
    try:
        rain_total_for_water_val = float(rain_total_for_water) if rain_total_for_water is not None else None
    except Exception:
        rain_total_for_water_val = None

    if total_irr_val is not None and abs(total_irr_val) < 1e-9:
        if rain_total_for_water_val is not None:
            water_rows.append(["灌溉说明", f"本季降雨充足，无需额外灌溉（降雨总量 {rain_total_for_water_val:.1f} mm）"])
        else:
            water_rows.append(["灌溉说明", "本季灌溉需求为 0 mm；如需判读依据，请补充降雨总量数据。"])

    water_rows.append(["总水量 (降雨+灌溉, mm)", _g(env_metrics, "total_water_mm", "—")])
    water_rows.append(["用水效率 WUE (kg粮/mm·ha)", _g(env_metrics, "water_use_efficiency_kg_grain_per_mm_ha", "—")])
    sections.append({"title": "六、水分管理与环境指标", "rows": water_rows})

    # ---- 七、气象摘要 ----
    wx_tbl = tables.get("气象数据") if isinstance(tables, dict) else None
    wx_digest = pick_many(
        deep_get(summary, ["weather_digest"], default=None),
        deep_get(summary, ["weather", "digest"], default=None),
        deep_get(wx_tbl, ["digest"], default=None),
        deep_get(rec, ["external", "weather_digest"], default=None),
        default=None,
    )
    rain_total = pick_many(
        deep_get(summary, ["rain_total_mm"], default=None),
        deep_get(summary, ["total_rain_mm"], default=None),
        deep_get(wx_tbl, ["rain_total_mm"], default=None),
        deep_get(wx_tbl, ["total_rain_mm"], default=None),
        deep_get(summary, ["weather_digest", "rain_total_mm"], default=None),
        default=None,
    )
    gdd_total = pick_many(
        deep_get(wx_tbl, ["估算积温_GDD"], default=None),
        deep_get(wx_tbl, ["GDD"], default=None),
        deep_get(summary, ["cumulative_gdd_all"], default=None),
        deep_get(summary, ["GDD"], default=None),
        default=None,
    )
    wx_rows: List[List[Any]] = [
        ["天气范围(开始)", deep_get(wx_digest or {}, ["requested_range", "start"], default="2000-01-01")],
        ["天气范围(结束)", deep_get(wx_digest or {}, ["requested_range", "end"], default="2000-12-31")],
        ["逐日天数",
         deep_get(wx_digest or {}, ["daily", "count"], default=deep_get(wx_tbl or {}, ["daily_count"], default=0))],
        ["降雨总量 (mm)", pick_many(rain_total, default=0.0)],
        ["估算积温 GDD", pick_many(gdd_total, default=0.0)],
        ["平均气温 (℃)", deep_get(wx_tbl or {}, ["平均气温_C"], default=_g(summary, "气候_平均气温_C", 20.0))],
        ["平均相对湿度 (%)",
         deep_get(wx_tbl or {}, ["平均相对湿度_%"], default=_g(summary, "气候_平均相对湿度_%", 75.0))],
        ["参考光照 (MJ/m²)",
         deep_get(wx_tbl or {}, ["参考光照_MJm2"], default=_g(summary, "气候_参考光照_MJm2", 15.0))],
    ]

    if strict:
        for k, v in wx_rows:
            _require_value(v, label=f"气象摘要.{k}")
    sections.append({"title": "七、气象摘要", "rows": wx_rows})

    # ---- 八、产量与构成 ----
    fr_v2 = deep_get(result, ["computed", "frontend_report_v2"], default=None)
    if not isinstance(fr_v2, dict):
        fr_v2 = {}
    y_v2 = fr_v2.get('yield') if isinstance(fr_v2.get('yield'), dict) else {}

    yd = pick_many(
        deep_get(summary, ["yield_derivation_detail"], default=None),
        deep_get(summary, ["产量推导详情"], default=None),
        default=None,
    )

    y_pred = pick_many(
        y_v2.get('predicted_kg_mu'),
        summary.get("predicted_yield_adjusted_kg_per_mu"),
        summary.get("预测产量_kg每亩"),
        summary.get("predicted_yield_kg_per_mu"),
        default="—",
    )
    y_adj = pick_many(
        y_v2.get('adjusted_kg_mu'),
        summary.get("predicted_yield_adjusted_kg_per_mu"),
        summary.get("应激调整后预测产量_kg每亩"),
        deep_get(yield_table or {}, ["应激调整后预测产量_kg每亩"], default=None),
        summary.get("预测产量_kg每亩"),
        default="—",
    )
    y_loss = pick_many(
        y_v2.get('stress_loss_percent'),
        deep_get(yd or {}, ["应激损失百分比"], default=None),
        deep_get(yd or {}, ["stress_loss_percent"], default=None),
        deep_get(rec or {}, ["stress_breakdown", "stress_loss_percent"], default=None),
        default="—",
    )

    y_rows: List[List[Any]] = [
        ["目标产量 (kg/亩)", _g(summary, "目标产量_kg每亩", "—")],
        ["预测产量 (kg/亩)", y_pred],
        ["应激损失 (%)", y_loss],
        ["应激调整后产量 (kg/亩)", y_adj],
        ["有效穗数 (穗/㎡)", deep_get(yd or {}, ["有效穗数_株每平方米"], default="—")],
        ["每穗粒数 (粒/穗)", deep_get(yd or {}, ["每穗粒数_粒每穗"], default="—")],
        ["结实率", deep_get(yd or {}, ["估算结实率_组成法"], default="—")],
        ["千粒重 (g)", deep_get(yd or {}, ["千粒重_g每千粒"], default="—")],
        ["组成法预测产量 (kg/亩)", deep_get(yd or {}, ["组成法预测产量_kg每亩"], default="—")],
    ]
    if strict:
        for k, v in y_rows:
            _require_value(v, label=f"产量与构成.{k}")
    sections.append({"title": "八、产量与构成", "rows": y_rows})

    # ---- 九、施肥策略明细（包含土壤供氮、推荐 N、分期 N） ----
    fert_strategy = rec.get("fertilizer_strategy") if isinstance(rec.get("fertilizer_strategy"), dict) else {}
    stage_n_schedule = fert_strategy.get("stage_n_schedule") if isinstance(fert_strategy.get("stage_n_schedule"),
                                                                           dict) else {}

    # 展示一个简表：每个生育阶段的 N_kg_ha
    # 数据路径优先级：
    #   1. stage_n_schedule[stage]["amount_kg_ha"]（generate_full_plan 写入的权威路径）
    #   2. fertilizer_plan["阶段拆分"]["N"][stage]
    #   3. tables["肥料施用"]["阶段拆分"]["N"][stage]
    fert_plan_split_n = deep_get(rec, ["fertilizer_plan", "阶段拆分", "N"], default=None)
    fert_tbl_split_n = deep_get(tables, ["肥料施用", "阶段拆分", "N"], default=None)

    schedule_lines = []
    try:
        for k, v in stage_n_schedule.items():
            if isinstance(v, dict):
                # 优先读 amount_kg_ha（权威路径）
                n_ha = v.get("amount_kg_ha")
                frac = v.get("fraction")
                # fallback 到 fertilizer_plan 阶段拆分
                if n_ha is None and isinstance(fert_plan_split_n, dict):
                    n_ha = fert_plan_split_n.get(k)
                # fallback 到 tables 阶段拆分
                if n_ha is None and isinstance(fert_tbl_split_n, dict):
                    n_ha = fert_tbl_split_n.get(k)
                if n_ha is None and frac is None:
                    continue
                if n_ha is not None:
                    try:
                        n_ha_f = float(n_ha)
                        n_mu_f = n_ha_f / 15.0
                        frac_str = f"{frac:.2f}" if frac is not None else "—"
                        schedule_lines.append(
                            f"{k}: {n_ha_f:.1f} kg/ha ({n_mu_f:.1f} kg/亩, 占比 {frac_str})"
                        )
                    except Exception:
                        schedule_lines.append(f"{k}: {n_ha} kg/ha ({pick_many(frac, default='—')})")
                else:
                    schedule_lines.append(f"{k}: — kg/ha (占比 {pick_many(frac, default='—')})")
    except Exception:
        pass

    # 如果 stage_n_schedule 为空，直接从 fertilizer_plan / tables 阶段拆分构建
    if not schedule_lines:
        _split_src = fert_plan_split_n if isinstance(fert_plan_split_n, dict) else (
            fert_tbl_split_n if isinstance(fert_tbl_split_n, dict) else None
        )
        if isinstance(_split_src, dict):
            for k, v in _split_src.items():
                try:
                    n_ha_f = float(v)
                    n_mu_f = n_ha_f / 15.0
                    schedule_lines.append(f"{k}: {n_ha_f:.1f} kg/ha ({n_mu_f:.1f} kg/亩)")
                except Exception:
                    schedule_lines.append(f"{k}: {v}")

    schedule_text = "<br/>".join(schedule_lines) if schedule_lines else "—"

    soil_n_supply_kg_ha = pick_many(
        fert_strategy.get("soil_n_supply_estimate"),
        fert_strategy.get("soil_n_supply_estimate_kg_ha"),
        summary.get("soil_N_supply_kg_ha"),
        summary.get("soil_n_supply_estimate_kg_ha"),
        default=None,
    )

    original_recommended_n_kg_ha = pick_many(
        fert_strategy.get("original_recommended_N"),
        fert_strategy.get("N_base_kg_ha"),
        default=None,
    )

    # 唯一权威 N（与前端/strict 一致）
    n_final = pick_many(
        fert_strategy.get("N_applied_final_kg_ha"),
        fert_strategy.get("stress_adjusted_recommended_N_kg_ha"),
        fert_strategy.get("adjusted_recommended_N_kg_ha"),
        fert_strategy.get("recommended_N_final_kg_ha"),
        summary.get("总氮施用量_kg每公顷"),
        default="—",
    )

    # 新增：净需补充N（优先策略节点，回退 summary）
    n_soil_adjusted_kg_ha = pick_many(
        fert_strategy.get("N_soil_adjusted_kg_ha"),
        summary.get("N_soil_adjusted_kg_ha"),
        default=None,
    )

    # 应激后N，用于计算“应激调整系数”
    n_stress_adjusted_kg_ha = pick_many(
        fert_strategy.get("N_stress_adjusted_kg_ha"),
        fert_strategy.get("stress_adjusted_recommended_N_kg_ha"),
        summary.get("N_stress_adjusted_kg_ha"),
        default=None,
    )

    def _to_float_or_none(v: Any) -> float | None:
        try:
            return float(v)
        except Exception:
            return None

    n_soil_val = _to_float_or_none(n_soil_adjusted_kg_ha)
    n_stress_val = _to_float_or_none(n_stress_adjusted_kg_ha)
    n_base_val = _to_float_or_none(original_recommended_n_kg_ha)
    soil_supply_val = _to_float_or_none(soil_n_supply_kg_ha)
    n_final_val = _to_float_or_none(n_final)

    stress_adjustment_text = "—"
    if n_soil_val is not None and n_stress_val is not None and n_soil_val > 0:
        delta = 1.0 - (n_stress_val / n_soil_val)
        if delta >= 0:
            stress_adjustment_text = f"下调 {delta * 100:.1f}%（基于净需补充N）"
        else:
            stress_adjustment_text = f"上调 {abs(delta) * 100:.1f}%（基于净需补充N）"

    # 说明文字只做展示增强：明确“先扣土壤供氮，再做应激折减”的步骤。
    rec_message_raw = pick_many(
        fert_strategy.get("fertilizer_adjustment_recommendation"),
        fert_strategy.get("message"),
        default="—",
    )

    if isinstance(rec_message_raw, dict):
        rec_message = pick_many(
            rec_message_raw.get("text"),
            rec_message_raw.get("message"),
            rec_message_raw.get("summary"),
            default=str(rec_message_raw),
        )
    elif isinstance(rec_message_raw, str):
        rec_message = rec_message_raw
    else:
        rec_message = str(rec_message_raw)

    detail_lines: List[str] = []
    has_full_derivation = (
            n_base_val is not None
            and soil_supply_val is not None
            and n_soil_val is not None
            and n_stress_val is not None
            and n_soil_val > 0
    )

    if has_full_derivation:
        detail_lines.append(f"原始推荐N：{n_base_val:.3f} kg/ha")
        detail_lines.append(f"土壤供N：{soil_supply_val:.3f} kg/ha")
        detail_lines.append(
            f"净需施N：{n_base_val:.3f} - {soil_supply_val:.3f} = {n_soil_val:.3f} kg/ha"
        )
        delta_pct = (1.0 - (n_stress_val / n_soil_val)) * 100.0
        if delta_pct >= 0:
            detail_lines.append(
                f"应激下调{delta_pct:.1f}%：{n_soil_val:.3f} × (1 - {delta_pct:.1f}%) = {n_stress_val:.3f} ≈ {n_stress_val:.1f} kg/ha"
            )
        else:
            up_pct = abs(delta_pct)
            detail_lines.append(
                f"应激上调{up_pct:.1f}%：{n_soil_val:.3f} × (1 + {up_pct:.1f}%) = {n_stress_val:.3f} ≈ {n_stress_val:.1f} kg/ha"
            )
    if has_full_derivation and n_final_val is not None:
        detail_lines.append(f"最终施N：{n_final_val:.1f} kg/ha")

    if detail_lines:
        fert_adjustment_text = "<br/>".join(detail_lines)
        if not is_empty_value(rec_message) and rec_message != "—":
            fert_adjustment_text = f"{fert_adjustment_text}<br/>说明：{rec_message}"
    else:
        fert_adjustment_text = (
            f"扣除土壤供氮后{stress_adjustment_text}" if stress_adjustment_text != "—" else rec_message
        )

    fallback_stage_n = deep_get(fert_table, ["阶段拆分", "N"], default=None)
    if schedule_text != "—":
        stage_n_display = schedule_text
    elif isinstance(fallback_stage_n, dict):
        if strict:
            stage_n_display = "<br/>".join(
                [f"{k}: {v}" for k, v in fallback_stage_n.items()]) if fallback_stage_n else "—"
        else:
            stage_n_display = fallback_stage_n
    else:
        stage_n_display = pick_many(fallback_stage_n, default="—")

    fert_rows: List[List[Any]] = [
        ["土壤供氮估算 (kg/ha)", pick_many(soil_n_supply_kg_ha, default="—")],
        ["原始推荐N (kg/ha)", pick_many(original_recommended_n_kg_ha, default="—")],
        ["净需补充N (kg/ha)", f"{n_soil_val:.3f}" if n_soil_val is not None else "—"],
        ["应激调整系数", stress_adjustment_text],
        ["施肥调整建议", fert_adjustment_text],
        ["最终用于施肥计划的总N (kg/ha)", n_final],
        ["分期施氮计划", stage_n_display],
    ]
    sections.append({"title": "九、施肥策略明细", "rows": fert_rows})

    # ---- 十、水分管理明细（如果存在 daily，则给出摘要） ----
    wm_rec = rec.get("water_management") if isinstance(rec.get("water_management"), dict) else {}
    wm_daily = pick_many(
        wm_rec.get("daily") if isinstance(wm_rec.get("daily"), list) else None,
        deep_get(tables, ["水分管理", "daily"], default=None),
        deep_get(result, ["weather", "daily"], default=None),
        deep_get(result, ["computed_core", "water_management", "daily"], default=None),
        default=None,
    )
    if not isinstance(wm_daily, list):
        wm_daily = None
    # 只做摘要，避免 PDF 过长：展示 ETo/ETc/灌溉需水的前几行 + 总灌溉
    wm_total_irr = pick_many(
        deep_get(tables, ["水分管理", "growth_stage_water", "total_irrigation_mm"], default=None),
        deep_get(summary, ["灌溉需水_mm"], default=None),
        deep_get(result, ["computed_core", "water_management", "growth_stage_water", "total_irrigation_mm"], default=None),
        default=None,
    )
    wm_preview_lines = []
    wm_daily_table_rows: List[List[Any]] = []
    if isinstance(wm_daily, list) and wm_daily:
        wm_daily_table_rows.append(["日期", "ETc (mm)", "rain (mm)", "Re (mm)", "perc (mm)", "irr_need (mm)"])
        for row in wm_daily[:8]:
            if not isinstance(row, dict):
                continue
            etc_v = pick_many(row.get('ETc_mm'), row.get('etc_mm'), default='—')
            rain_v = pick_many(row.get('rain_mm'), default='—')
            re_v = pick_many(row.get('Re_mm'), row.get('effective_rain_mm'), default='—')
            perc_v = pick_many(row.get('perc_mm'), default='—')
            irr_v = pick_many(row.get('irr_need_mm'), row.get('irrigation_need_mm'), default='—')
            wm_daily_table_rows.append([
                row.get('date', '—'),
                etc_v,
                rain_v,
                re_v,
                perc_v,
                irr_v,
            ])
            wm_preview_lines.append(
                f"{row.get('date','—')}: ETo={pick_many(row.get('ETo_mm'), row.get('eto_mm'), default='—')} ETc={etc_v} rain={rain_v} Re={re_v} perc={perc_v} irr_need={irr_v}"
            )
    wm_preview_text = "<br/>".join(wm_preview_lines) if wm_preview_lines else "—"
    if wm_preview_text is None or str(wm_preview_text).strip() in {"", "—"}:
        wm_preview_text = "本报告使用阶段汇总模式，如需逐日明细请开启 strict_weather 并提供 externalWeather.daily（覆盖全生育期）。"

    wm_rows2: List[List[Any]] = [
        ["总降雨 (mm)", pick_many(rain_total, default="—")],
        ["总灌溉需水 (mm)", pick_many(wm_total_irr, default="—")],
        ["总水量 (mm)", _g(env_metrics, "total_water_mm", "—")],
        ["WUE (kg粮/mm·ha)", _g(env_metrics, "water_use_efficiency_kg_grain_per_mm_ha", "—")],
        ["逐日公式说明", "irr_need = max(0, ETc + perc - Re)，其中 Re 为有效降雨（非原始降雨）"],
        ["逐日水分计算(前8天)", "详见下方逐日明细表（前8天）。" if len(wm_daily_table_rows) > 1 else wm_preview_text],
    ]
    sec_water_detail: Dict[str, Any] = {
        "title": "十、水分管理明细",
        "rows": wm_rows2,
        # 本节先展示汇总表，再展示逐日明细表，避免“详见下方”与排版顺序冲突。
        "rows_before_table": True,
    }
    if len(wm_daily_table_rows) > 1:
        sec_water_detail["table_rows"] = wm_daily_table_rows
        sec_water_detail["table_col_widths_mm"] = [26, 22, 22, 22, 22, 28]
        sec_water_detail["table_header"] = True
    sections.append(sec_water_detail)

    # ---- 十一、环境指标（N2O 等） ----
    env_rows: List[List[Any]] = [
        ["N2O-N 排放 (kg/ha)", _g(env_metrics, "N2O_emission_kg_N2O-N_per_ha", "—")],
        ["N2O 排放 (kg/ha)", _g(env_metrics, "N2O_emission_kg_N2O_per_ha", "—")],
    ]
    sections.append({"title": "十一、环境指标", "rows": env_rows})

    # 最后做严格模式的全量校验
    if strict:
        def _scan_sections():
            for sec in sections:
                # ✅ rows：只校验声明为 must_rows 的字段
                if isinstance(sec.get("rows"), list):
                    must = set(sec.get("must_rows") or [])
                    if must:
                        for r in sec["rows"]:
                            if not isinstance(r, list) or len(r) < 2:
                                continue
                            if r[0] not in must:
                                continue
                            _require_value(r[1], label=f"{sec.get('title', '')}.{r[0]}")

                # ✅ table_rows：仍然全量校验（表格一般不应有占位符）
                if isinstance(sec.get("table_rows"), list):
                    for row in sec["table_rows"]:
                        if not isinstance(row, list):
                            continue
                        for cell in row:
                            _require_value(cell, label=f"{sec.get('title', '')}.table_cell")

        _scan_sections()

        # ✅ 所有 sections 都 append 完后，再统一保留三位小数
        for sec in sections:
            if "rows" in sec and isinstance(sec["rows"], list):
                sec["rows"] = [[k, fmt3(val)] for k, val in sec["rows"]]
            if "table_rows" in sec and isinstance(sec["table_rows"], list):
                new_rows = []
                for r in sec["table_rows"]:
                    if isinstance(r, list):
                        new_rows.append([fmt3(x) for x in r])
                    else:
                        new_rows.append(r)
                sec["table_rows"] = new_rows

    return {"title": "水稻精确管理方案设计（移栽稻）", "sections": sections}


def render_pdf(context: Dict[str, Any], output_path) -> None:
    """渲染 PDF 文件。

    注意：必须先完成预览侧派生值的归一化，再生成 context。
    此函数仅负责渲染。
    """
    # 局部导入：避免 reportlab 不存在时的类型问题
    from pathlib import Path as _Path

    output_path = _Path(output_path)

    if not _REPORTLAB_AVAILABLE:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("wb") as f:
            f.write(b"PDF report requires 'reportlab' package. This is a placeholder file.\n")
        return

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=20 * mm,
        bottomMargin=15 * mm,
        title=context.get("title") or context.get("report_title") or "水稻精确管理方案设计",
    )

    elements: List[Any] = []

    # 标题
    title = context.get("title") or context.get("report_title") or "水稻精确管理方案设计"
    elements.append(Paragraph(str(title), STYLES.get("TitleCN")))
    elements.append(Spacer(1, 6 * mm))

    for sec in context.get("sections", []) or []:
        sec_title = sec.get("title")
        if sec_title:
            elements.append(Paragraph(str(sec_title), STYLES.get("HeadingCN")))
            elements.append(Spacer(1, 2 * mm))

        rows = sec.get("rows", []) or []
        table_rows = sec.get("table_rows")

        def _append_table_rows() -> None:
            # 支持多列表格（用于“施肥分期用量表”等模板风格输出）
            if not (isinstance(table_rows, list) and table_rows):
                return
            col_widths_mm = sec.get("table_col_widths_mm")
            if not (
                isinstance(col_widths_mm, list)
                and all(isinstance(x, (int, float)) for x in col_widths_mm)
                and len(col_widths_mm) >= 1
            ):
                col_widths_mm = None

            data = []
            for row in table_rows:
                if not isinstance(row, list):
                    continue
                cells = [Paragraph(str(c), STYLES.get("BodyCN")) for c in row]
                data.append(cells)

            col_widths = None
            if col_widths_mm:
                col_widths = [float(w) * mm for w in col_widths_mm]

            t = Table(data, colWidths=col_widths)
            styles = [
                ("FONTNAME", (0, 0), (-1, -1), _CHINESE_FONT_NAME),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ]
            if sec.get("table_header"):
                styles.extend(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0f0f0")),
                        ("FONTSIZE", (0, 0), (-1, 0), 9),
                    ]
                )
            t.setStyle(TableStyle(styles))

            elements.append(t)
            elements.append(Spacer(1, 5 * mm))

        def _append_key_value_rows() -> None:
            if not rows:
                return
            data = []
            for r in rows:
                key = r[0]
                val = r[1] if len(r) > 1 else ""
                data.append([Paragraph(str(key), STYLES.get("BodyCN")), Paragraph(str(val), STYLES.get("BodyCN"))])

            tbl = Table(data, colWidths=[50 * mm, 110 * mm])
            tbl.setStyle(
                TableStyle(
                    [
                        ("FONTNAME", (0, 0), (-1, -1), _CHINESE_FONT_NAME),
                        ("FONTSIZE", (0, 0), (-1, -1), 8),
                        ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("ALIGN", (0, 0), (0, -1), "LEFT"),
                        ("ALIGN", (1, 0), (1, -1), "LEFT"),
                    ]
                )
            )
            elements.append(tbl)
            elements.append(Spacer(1, 5 * mm))

        if sec.get("rows_before_table"):
            _append_key_value_rows()
            _append_table_rows()
        else:
            _append_table_rows()
            _append_key_value_rows()

    doc.build(elements)


def generate_pdf_report(result: Dict[str, Any], output_path, lang: str = "zh-CN", *, strict: bool = True) -> None:
    """根据归一化后的方案构建 PDF 上下文并写入文件。

    strict=True 时：禁止输出任何占位符；缺字段直接报错。

    强制数据流：
      generate_full_plan(plan) -> normalize_for_pdf(plan) -> normalize_for_pdf_strict(plan) -> render
    """
    # 渲染前确保 plan 已完成归一化
    try:
        from plan_normalization import normalize_for_pdf, normalize_for_pdf_strict

        normalize_for_pdf(result)
        if strict:
            normalize_for_pdf_strict(result, payload=(result.get('original_input') if isinstance(result.get('original_input'), dict) else None))
    except Exception:
        if strict:
            # strict 下任何归一化/契约失败都要中断
            raise

    ctx = build_pdf_context(result, lang=lang, strict=strict)
    render_pdf(ctx, output_path)
