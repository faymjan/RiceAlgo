from typing import Optional, List, Dict, Any
from datetime import date
from enum import Enum

from pydantic import BaseModel, Field
from pydantic import ConfigDict, field_validator, model_validator


class PlantingSystem(str, Enum):
    direct = "direct"
    transplant = "transplant"


class InputModel(BaseModel):
    # 地块信息（支持 camelCase alias 从前端接收）
    climate_start_year: Optional[int] = Field(None, alias="weatherStartYear", description="气象资料开始年份")
    prev_harvest_period: Optional[date] = Field(None, alias="prevHarvestPeriod", description="前茬收获期（YYYY-MM-DD）")
    previous_crop: Optional[str] = Field(None, alias="prevCrop", description="前茬作物")
    planting_system: Optional[PlantingSystem] = Field(None, alias="plantingSystem", description="种植制度/体系")
    planting_method: Optional[str] = Field(None, alias="plantingMethod", description="种植方式（机插、直播等）")
    decision_field: Optional[str] = Field(None, alias="decisionField", description="决策田块")

    # 品种选择（产量等）
    agy_three_year_avg: Optional[float] = Field(None, alias="avgYield3Years", description="前三年平均产量(AGY)，单位 kg/亩")
    gymax: Optional[float] = Field(None, alias="localMaxYield", description="本地最高产量 (GYmax)，单位 kg/亩")
    growing_days: Optional[int] = Field(None, alias="growthDays", description="本季提供生育期天数")

    # 抗性/品质（接受前端多种字段映射）
    lodging_resistance: Optional[Any] = Field(None, alias="lodgingResistance")
    rice_quality: Optional[Any] = Field(None, alias="riceQuality")
    bph_resistance: Optional[Any] = Field(None, alias="bphResistance")
    blast_resistance: Optional[Any] = Field(None, alias="blastResistance")
    sheath_blight_resistance: Optional[Any] = Field(None, alias="sheathBlightResistance")
    stemborer_resistance: Optional[Any] = Field(None, alias="stemborerResistance")
    bacterial_blight_resistance: Optional[Any] = Field(None, alias="bacterialBlightResistance")

    # 肥水运筹（利用率以 0-1 小数）
    # nitrogenUtilization 是推荐字段（表示氮肥利用率 NUE）；
    # chlorineUtilization 是历史兼容字段，实际含义也是氮肥利用率，不推荐新前端继续使用。
    nitrogen_utilization: Optional[float] = Field(None, alias="nitrogenUtilization", description="氮肥利用率 NUE (0-1)，推荐字段")
    chlorine_utilization: Optional[float] = Field(None, alias="chlorineUtilization", description="氮肥利用率 NUE (0-1)，历史兼容字段，实际含义同 nitrogenUtilization")
    phosphorus_utilization: Optional[float] = Field(None, alias="phosphorusUtilization", description="磷肥利用率 (0-1)")
    potassium_utilization: Optional[float] = Field(None, alias="potassiumUtilization", description="钾肥利用率 (0-1)")

    sowing_depth_mm: Optional[float] = Field(None, alias="sowingDepth", description="播种深度，单位 mm")
    straw_return: Optional[str] = Field(None, alias="strawReturn", description="秸秆还田方式")
    organic_fertilizer_type: Optional[str] = Field(None, alias="organicFertilizerType", description="有机肥种类")

    # 密度设计
    breeding_method: Optional[str] = Field(None, alias="breedingMethod", description="育秧方式")
    seedling_rate: Optional[float] = Field(None, alias="seedlingRate", description="成秧率 (0-1)")
    seed_purity: Optional[float] = Field(None, alias="seedPurity", description="种子纯净度 SP (0-1)")
    germination_rate: Optional[float] = Field(None, alias="germinationRate", description="发芽率 GR (0-1)")
    emergence_rate: Optional[float] = Field(0.8, alias="emergenceRate", description="出苗率（0-1），若未填写使用默认0.8")

    transplant_age_days: Optional[int] = Field(None, alias="transplantLeafAge", description="移栽叶龄（天）")
    tiller_count_3plus: Optional[int] = Field(None, alias="transplantLeafAbove3", description="移栽时3叶以上分蘖数")
    tiller_count_2less: Optional[int] = Field(None, alias="transplantLeafBelow2", description="移栽时2叶以下分蘖数")

    # 实际操作信息
    planting_variety: Optional[str] = Field(None, alias="plantingVariety", description="栽培品种")
    # 接受前端 targetYield（单位 kg/亩），并在模型解析时转换为 target_yield_t_ha
    target_yield_t_ha: Optional[float] = Field(None, description="目标产量 TGY，单位 t/ha")
    target_yield_kg_per_mu: Optional[float] = Field(None, alias="targetYield", description="目标产量，前端单位 kg/亩，可自动转换为 t/ha")

    actual_sowing_date: Optional[date] = Field(None, alias="actualSowingDate", description="实际播期，日期格式 YYYY-MM-DD")
    actual_transplant_date: Optional[date] = Field(None, alias="actualTransplantDate", description="实际移栽期，日期格式 YYYY-MM-DD")

    # 现有模型字段与参数（保留原有结构）
    resistance_requirements: Optional[List[str]] = Field(None, description="抗性要求列表")
    nutrient_utilization_rates: Optional[Dict[str, float]] = Field(None, description="肥料利用率，例如 {'N':0.45,'P':0.3,'K':0.5}")

    maturity_rate: Optional[float] = Field(0.9, description="成熟率/填充率（0-1），若未填写使用默认0.9")

    cultivar: Optional[Dict[str, Any]] = Field(None, description="栽培品种信息，例如 {'type':'indica','gw':25.0,'panicle_grain_number':120}")

    # TTMN / mineralization inputs
    Na: Optional[float] = Field(None, description="易矿化氮潜力 Na")
    Ns: Optional[float] = Field(None, description="缓慢矿化氮潜力 Ns")
    k_na: Optional[float] = Field(None, description="矿化速率 k")
    n_ns: Optional[float] = Field(None, description="矿化速率 n")
    t_days: Optional[float] = Field(None, description="时间 t（天）用于矿化模型）")

    # Nutout inputs
    STR: Optional[float] = Field(None, description="秸秆氮素离田量 STR (kg/ha)")
    Nut_str: Optional[float] = Field(None, description="秸秆含氮率 (%)")
    Nutgw: Optional[float] = Field(None, description="籽粒含氮率 (%)")

    # Other optional helpers
    TTMN: Optional[float] = Field(None, description="用户提供的土壤氮矿化量（可选）")
    Seedin: Optional[float] = Field(None, description="秧苗自带氮量（kg/ha）")

    # Nitrogen input and loss components for TNRin (formula 3-2)
    TNR: Optional[float] = Field(None, description="施氮总量 TNR (kg/ha)")
    VBNout: Optional[float] = Field(None, description="挥发损失 VBNout (kg/ha)")
    DNout: Optional[float] = Field(None, description="反硝化损失 DNout (kg/ha)")
    LNout: Optional[float] = Field(None, description="淋失损失 LNout (kg/ha)")
    RNout: Optional[float] = Field(None, description="径流/径流损失 RNout (kg/ha)")

    # 行列/距等
    row_spacing_cm: Optional[float] = Field(None, description="行距 cm")
    plant_spacing_cm: Optional[float] = Field(None, description="株距 cm")
    PHR: Optional[float] = Field(None, description="每穴株数 PHR")

    Dt16: Optional[int] = Field(None, description="连续6天均温达到16C的历日索引(占位)")
    Dt17: Optional[int] = Field(None, description="连续6天均温达到17C的历日索引(占位)")
    Dt18: Optional[int] = Field(None, description="连续6天均温达到18C的历日索引(占位)")

    temperature_series: Optional[List[float]] = Field(None, description="每日平均温度序列，用于 GDD 计算")
    base_temp: Optional[float] = Field(10.0, description="GDD 基温")

    theta: Optional[float] = Field(None, description="移栽秧龄校正参数 theta")
    recommended_date: Optional[str] = Field(None, description="推荐播期日期（字符串）")

    model_config = ConfigDict(populate_by_name=True)

    @field_validator(
        'seed_purity',
        'germination_rate',
        'emergence_rate',
        'seedling_rate',
        'chlorine_utilization',
        'nitrogen_utilization',
        'phosphorus_utilization',
        'potassium_utilization',
        mode='before',
    )
    @classmethod
    def check_rates_in_unit(cls, v, info):
        if v is None:
            return v
        try:
            val = float(v)
        except Exception:
            raise ValueError(f"{info.field_name} 必须是数值")

        # 允许 0-1 或 0-100；若看起来像百分数则归一化为小数
        if val > 1.0:
            val = val / 100.0

        # 对利用率做严格校验：必须在 (0, 1]（0 不允许）
        if info.field_name in (
            'chlorine_utilization',
            'nitrogen_utilization',
            'phosphorus_utilization',
            'potassium_utilization',
            'seed_purity',
            'germination_rate',
            'emergence_rate',
            'seedling_rate',
        ):
            if not (0.0 < val <= 1.0):
                raise ValueError(f"{info.field_name} 必须在 (0,1]（或 0-100 的百分数）；得到 {v}")
        else:
            if not (0.0 <= val <= 1.0):
                raise ValueError(f"{info.field_name} 必须在 0 到 1 之间（或 0 到 100 的百分数）；得到 {v}")

        return val

    @field_validator('cultivar', mode='before')
    @classmethod
    def validate_cultivar_gw(cls, v):
        if v is None:
            return v
        if isinstance(v, dict) and 'gw' in v:
            try:
                gwv = float(v.get('gw'))
            except Exception:
                raise ValueError("cultivar['gw'] 必须为数值（千粒重，单位 g）")
            if gwv <= 0:
                raise ValueError("cultivar['gw'] 必须为正数（千粒重，单位 g）")
            v['gw'] = gwv
        return v

    @field_validator('prev_harvest_period', 'actual_sowing_date', 'actual_transplant_date', mode='before')
    @classmethod
    def parse_date_fields(cls, v, info):
        if v is None:
            return v
        if isinstance(v, date):
            return v
        # 期望 YYYY-MM-DD 格式
        try:
            return date.fromisoformat(v)
        except Exception:
            raise ValueError(f"{info.field_name} 必须是 YYYY-MM-DD 格式的日期字符串")

    @model_validator(mode='before')
    @classmethod
    def handle_aliases_and_conversions(cls, values):
        if not isinstance(values, dict):
            return values

        # 如果前端提供了肥料利用率的简写字段，合并到 nutrient_utilization_rates
        nutr = values.get('nutrient_utilization_rates') or {}

        def _norm01(v: Any) -> float:
            fv = float(v)
            if fv > 1.0:
                fv = fv / 100.0
            return fv

        if 'chlorineUtilization' in values and values.get('chlorineUtilization') is not None:
            # 统一语义（重要）：chlorineUtilization 实际承载”氮肥利用率 NUE”（历史兼容字段）
            nutr['N'] = _norm01(values.get('chlorineUtilization'))
        # nitrogenUtilization 优先级高于 chlorineUtilization（推荐字段）
        if 'nitrogenUtilization' in values and values.get('nitrogenUtilization') is not None:
            nutr['N'] = _norm01(values.get('nitrogenUtilization'))
        # nutrientUseEfficiencyN 优先级高于 chlorineUtilization，低于 nitrogenUtilization
        if 'nutrientUseEfficiencyN' in values and values.get('nutrientUseEfficiencyN') is not None:
            if 'nitrogenUtilization' not in values or values.get('nitrogenUtilization') is None:
                nutr['N'] = _norm01(values.get('nutrientUseEfficiencyN'))
        if 'phosphorusUtilization' in values and values.get('phosphorusUtilization') is not None:
            nutr['P'] = _norm01(values.get('phosphorusUtilization'))
        if 'potassiumUtilization' in values and values.get('potassiumUtilization') is not None:
            nutr['K'] = _norm01(values.get('potassiumUtilization'))

        # 向后兼容：如果老前端还写了 Cl 但没写 N，则把 Cl 当作 N 使用（仅兼容，不鼓励）
        if ('N' not in nutr or nutr.get('N') is None) and ('Cl' in nutr and nutr.get('Cl') is not None):
            nutr['N'] = _norm01(nutr.get('Cl'))

        if nutr:
            values['nutrient_utilization_rates'] = nutr

        # 将 targetYield（kg/亩）转换为 target_yield_t_ha（t/ha）。1 亩 = 1/15 ha, 所以乘以15并除以1000
        if 'targetYield' in values and values.get('targetYield') is not None:
            try:
                val = float(values.get('targetYield'))
                # kg/mu -> t/ha : *15/1000 = *0.015
                values['target_yield_t_ha'] = val * 0.015
            except Exception:
                raise ValueError('targetYield 必须为数值（单位 kg/亩）')

        # 将 avgYield3Years（kg/亩）转换为 agy_three_year_avg（t/ha）
        if 'avgYield3Years' in values and values.get('avgYield3Years') is not None:
            try:
                val = float(values.get('avgYield3Years'))
                values['agy_three_year_avg'] = val * 0.015
            except Exception:
                raise ValueError('avgYield3Years 必须为数值（单位 kg/亩）')

        # 将 localMaxYield（kg/亩）转换为 gymax（t/ha）
        if 'localMaxYield' in values and values.get('localMaxYield') is not None:
            try:
                val = float(values.get('localMaxYield'))
                values['gymax'] = val * 0.015
            except Exception:
                raise ValueError('localMaxYield 必须为数值（单位 kg/亩）')

        return values


class SowingRecommendation(BaseModel):
    safe_start: Optional[str] = None
    optimal_start: Optional[str] = None
    comments: Optional[str] = None


class TransplantRecommendation(BaseModel):
    safe_start: Optional[str] = None
    optimal_start: Optional[str] = None
    comments: Optional[str] = None


class NitrogenUsage(BaseModel):
    recommended_N_kg_ha: Optional[float] = None
    NUE_estimate: Optional[float] = None
    notes: Optional[str] = None


class OutputModel(BaseModel):
    """后端对外的核心输出模型（新版契约）。

    字段说明：
    - SR_kg_per_ha：公式法播种量，kg/ha（主输出）
    - SR_seeds_per_ha：密度估算法播种量，seeds/ha（真正的粒/ha）
    - SR_density_kg_per_ha：密度估算法播种量，kg/ha（由 seeds/ha + 千粒重换算）
    - warnings：告警/提示信息列表（用于解释“为何被约束/回退”）
    - SR_legacy：旧前端兼容字段（deprecated）
    """

    SR_kg_per_ha: float = Field(..., description="公式法播种量，kg/ha")
    SR_seeds_per_ha: float = Field(..., description="密度估算法播种量，seeds/ha（真正的粒/ha）")
    SR_density_kg_per_ha: float = Field(..., description="密度估算法播种量，kg/ha")

    warnings: List[str] = Field(
        default_factory=list,
        description="告警/提示信息列表（例如：株距被约束导致目标穗数被重算并钳制）。",
    )

    SR_legacy: Optional[float] = Field(
        None,
        description="[DEPRECATED] 旧字段（历史兼容）。建议后续删除。",
    )

    OPD_plants_per_m2: float = Field(..., description="适宜基本苗数，单位：株/m2")

    sowing_recommendation: Optional[SowingRecommendation] = None
    transplant_recommendation: Optional[TransplantRecommendation] = None

    nitrogen_usage: Optional[NitrogenUsage] = None

    other: Optional[Dict[str, Any]] = Field(None, description="其他返回信息")


# ============================== 前端统一出口模型（Frontend Report） ==============================

# 注意：models.py 已经定义了 BaseModel，这里不要重复定义同名基类。
# 兼容 pydantic v1/v2：统一提供 to_dict()。

class FrontendBaseModel(BaseModel):
    """FrontendReport 系列模型公共基类。

    - pydantic v1: 使用 .dict()
    - pydantic v2: 使用 .model_dump()
    """

    def to_dict(self) -> Dict[str, Any]:
        if hasattr(self, "model_dump"):
            return getattr(self, "model_dump")()
        return self.dict()


class SummaryReport(FrontendBaseModel):
    """核心氮素摘要：供氮、缺口、NUE 与总需氮（用于解释）。"""

    soil_N_supply_kg_ha: float = Field(
        0.0,
        description="土壤供氮量（有效供氮），单位 kg/ha。通常 = 秧苗带氮 + 矿化供氮。",
        json_schema_extra={"example": 60.0}
    )
    soil_N_supply_label: str = Field(
        "地力贡献: 0.0 kg/ha",
        description="前端展示用的地力标签（已格式化，含单位）。",
        json_schema_extra={"example": "地力贡献: 60.0 kg/ha"},
    )
    N_gap_kg_ha: float = Field(
        0.0,
        description="纯氮缺口（作物需氮 - 土壤供氮），单位 kg/ha。",
        json_schema_extra={"example": 120.0}
    )
    N_gap_label: str = Field(
        "纯氮缺口: 0.0 kg/ha",
        description="前端展示用的缺口标签（已格式化，含单位）。",
        json_schema_extra={"example": "纯氮缺口: 120.0 kg/ha",},
    )
    NUE_val: Optional[float] = Field(
        None,
        description="采用的氮肥利用率 NUE（0-1）。用于把纯氮缺口换算为需要施入的化肥氮。",
        json_schema_extra={"example": 0.4}
    )
    total_demand: Optional[float] = Field(
        None,
        description="总需氮量（作物需求），单位 kg/ha。用于解释模型推导过程。",
        json_schema_extra={"example": 280.0}
    )


class DensityReport(FrontendBaseModel):
    """密度与播种建议（农户易读口径）。"""

    mode: str = Field(
        "",
        description="种植模式（例如：机插秧 / 直播）。",
        json_schema_extra={"example": "机插秧"}
    )
    sr_kg_per_mu: Optional[float] = Field(
        None,
        description="建议播种量，单位 kg/亩。",
        json_schema_extra={"example": 3.5}
    )
    sr_label: str = Field(
        "0.00 kg/亩",
        description="播种量展示文本（已格式化，含单位）。",
        json_schema_extra={"example": "3.50 kg/亩"}
    )
    plant_spacing_cm: Optional[float] = Field(
        None,
        description="株距，单位 cm。",
        json_schema_extra={"example": 16.0}
    )
    basic_seedlings: Optional[float] = Field(
        None,
        description="基本苗（设计值），单位 株/m2。",
        json_schema_extra={"example": 100.0}
    )


class FertilizerReport(FrontendBaseModel):
    """化肥实物量估算：把纯氮缺口映射到常见肥料用量。

    单位契约（非常重要）：
    - pure_N_kg_ha / N_gap 等所有“纯氮”字段统一为 kg/ha
    - 尿素估算同时输出两种单位：kg/ha 与 kg/亩
    - 禁止前端自行做 *15 或 /15 的隐式换算（避免口径漂移）
    """

    pure_N_kg_ha: float = Field(
        0.0,
        description="推荐施用的纯氮量（以纯氮计），单位 kg/ha。通常等于纯氮缺口。",
        json_schema_extra={"example": 120.0}
    )

    urea_estimate_kg_ha: float = Field(
        0.0,
        description="尿素用量估算（假设全用尿素 46%N），单位 kg/ha。",
        json_schema_extra={"example": 260.9}
    )

    urea_estimate_kg_mu: float = Field(
        0.0,
        description="尿素用量估算（假设全用尿素 46%N），单位 kg/亩。",
        json_schema_extra={"example": 17.4}
    )


class WaterReport(FrontendBaseModel):
    """水分管理摘要。

    说明：目前系统 water_management 结构较复杂，可能需要单独建模。
    这里先以“可选任意 dict”挂载，保证接口契约稳定、未来可逐步细化。
    """

    payload: Optional[Dict[str, Any]] = Field(
        None,
        description="水分管理原始结构（water_management）。若未计算则为 null。",
    )


class FrontendReport(FrontendBaseModel):
    """这是前端报表的统一出口结构。

    前端直接读取此对象渲染页面，无需二次计算。
    """

    summary: SummaryReport = Field(..., description="核心指标汇总")
    density: DensityReport = Field(..., description="密度与播种建议")
    fertilizer: FertilizerReport = Field(..., description="化肥用量估算")
    water: WaterReport = Field(default_factory=WaterReport, description="水分管理摘要")

    status: str = Field(
        'success',
        description="计算状态：success / warning / error",
        json_schema_extra={"example": 'success'}
    )
    message_list: List[str] = Field(
        default_factory=list,
        description="消息列表（warnings/info）。前端可直接展示。",
    )
