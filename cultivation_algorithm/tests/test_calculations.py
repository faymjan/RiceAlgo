from models import InputModel
from calculations import calculate_all
from calculations import prepare_db_record_with_results
from calculations import to_prob
from datetime import date
import pytest


def test_formula_paths():
    payload = InputModel(
        climate_start_year=2020,
        previous_crop="wheat",
        planting_system="transplant",
        planting_method="mechanical",
        agy_three_year_avg=6.0,
        gymax=7.0,
        growing_days=90,
        resistance_requirements=["倒性", "稻瘟病"],
        nutrient_utilization_rates={"N": 0.45, "P": 0.3, "K": 0.5},
        straw_return_method="incorporation",
        organic_fertilizer="compost",
        sowing_depth_mm=20.0,
        seedling_method="tray",
        maturity_rate=0.9,
        emergence_rate=0.85,
        transplant_age_days=20,
        tiller_count_3plus=3,
        tiller_count_2less=1,
        # 品种字段包含多项公式相关参数
        cultivar={
            "type": "indica",
            "gw": 25.0,
            "panicle_grain_number": 120,
            "N": 12.0,          # 主茎叶片数，用于 EPI logistic
            "N0": 4.0,
            "k_epi": 0.2,
            "LASSh": 150.0,     # cm^2
            "LAI_max": 3.0,
            "k_ext": 0.5,
            "Io": 200.0,
            "Na": 10.0,
            "Ns": 5.0,
            "k_na": 0.01,
            "n_ns": 0.001,
            "t_days": 60,
            "Nutgw": 1.5,
            "Nut_str": 0.5,
        },
        target_yield_t_ha=6.0,
        actual_sowing_date=date(2025, 5, 1),
        actual_transplant_date=date(2025, 5, 25),
        # SR 公式的顶层输入
        seed_purity=0.95,            # 小数形式
        germination_rate=0.90,       # 小数形式
        STR=200.0,                   # kg/ha
        # TNR 及其损失用于 TNRin 测试
        TNR=300.0,
        VBNout=5.0,
        DNout=10.0,
        LNout=3.0,
        RNout=2.0,
    )

    out = calculate_all(payload)

    # 基本合理性断言
    assert out.SR_seeds_per_ha > 0
    assert out.OPD_plants_per_m2 > 0
    assert out.other is not None
    assert out.other.get("EPA", 0) > 0
    assert out.other.get("EPI", 0) > 0
    # 提供 Na/Ns 时应计算出 TTMN
    assert out.other.get("TTMN_computed", 0) is not None
    # Nutout 应被计算且非负
    assert out.other.get("Nutout_kg_ha", 0) >= 0
    # 氮肥推荐存在
    assert out.nitrogen_usage.recommended_N_kg_ha > 0
    # TNRin 应等于 TNR 减去各类损失（核心已统一 kg/ha，不再做 1/15 缩放）
    expected_tnrin = round((300.0 - (5.0 + 10.0 + 3.0 + 2.0)), 2)
    assert out.other.get("TNRin_kg_ha", 0) == expected_tnrin


def test_invalid_seed_purity_validation():
    # 现在允许 seed_purity 传 0-1 或 0-100；因此这里用真正越界值来触发校验错误。
    with pytest.raises(ValueError):
        InputModel(seed_purity=150)

    with pytest.raises(ValueError):
        InputModel(seed_purity=-1)


def test_opd_zero_edge_handling():
    # 提供 LASSh=0 以强制 EPA=0 -> OPD 可能为零；确保 calculate_all 能优雅处理
    payload = InputModel(
        cultivar={
            "gw": 25.0,
            "panicle_grain_number": 120,
            "LASSh": 0.0,
            "LAI_max": 3.0,
            "k_ext": 0.5,
            "Io": 200.0,
        },
        target_yield_t_ha=6.0,
        seed_purity=0.95,
        germination_rate=0.9,
        emergence_rate=0.85,
    )

    out = calculate_all(payload)
    # 确保 SR 是一个有限的正数（回退逻辑应计算出 SR）
    assert out.SR_seeds_per_ha > 0
    assert out.OPD_plants_per_m2 >= 0


# 新增测试：验证 prepare_db_record_with_results 能正确填充 rec['computed']（正常情况）
def test_prepare_db_record_with_results_normal():
    payload_dict = {
        "cultivar": {
            "gw": 25.0,
            "panicle_grain_number": 120,
            "LASSh": 150.0,
            "LAI_max": 3.0,
            "k_ext": 0.5,
            "Io": 200.0,
            "Na": 10.0,
            "Ns": 5.0,
            "k_na": 0.01,
            "n_ns": 0.001,
            "t_days": 60,
            "Nutgw": 1.5,
            "Nut_str": 0.5,
        },
        "targetYield": 400,  # kg/亩 -> 6 t/ha
        "STR": 200.0,
        "TNR": 300.0,
        "VBNout": 5.0,
        "DNout": 10.0,
        "LNout": 3.0,
        "RNout": 2.0,
        "seed_purity": 0.95,
        "germination_rate": 0.9,
        "emergence_rate": 0.85,
    }
    im = InputModel.model_validate(payload_dict)
    rec = prepare_db_record_with_results(im)
    # 检查 computed 字段存在并包含关键计算结果
    assert 'computed' in rec
    assert rec['computed'].get('SR_seeds_per_ha') is not None
    assert rec['computed'].get('OPD_plants_per_m2') is not None
    assert rec['computed'].get('TNRin_kg_ha') == round((300.0 - (5.0 + 10.0 + 3.0 + 2.0)), 2)


# 新增测试：验证 prepare_db_record_with_results 在 LASSh=0 时仍然返回 computed 并包含警告或回退结果
def test_prepare_db_record_with_results_opd_zero():
    payload_dict = {
        "cultivar": {
            "gw": 25.0,
            "panicle_grain_number": 120,
            "LASSh": 0.0,
            "LAI_max": 3.0,
            "k_ext": 0.5,
            "Io": 200.0,
        },
        "targetYield": 400,
        "seed_purity": 0.95,
        "germination_rate": 0.9,
        "emergence_rate": 0.85,
    }
    im = InputModel.model_validate(payload_dict)
    rec = prepare_db_record_with_results(im)
    assert 'computed' in rec
    # OPD 可能为 0 或使用回退值，但 SR 应为正数
    assert rec['computed'].get('SR_seeds_per_ha') is not None
    assert rec['computed'].get('SR_seeds_per_ha') > 0
    assert 'other_summary' in rec['computed']


def test_computed_flatten_sr_fields_and_percent_normalize_regression():
    # 1) computed 扁平化 SR 新字段必须存在（便于前端直接取）
    payload = {
        "cultivar": {
            "gw": 25.0,
            "panicle_grain_number": 120,
            "LASSh": 150.0,
            "LAI_max": 3.0,
            "k_ext": 0.5,
            "Io": 200.0,
        },
        "targetYield": 400,
        "STR": 200.0,
        "TNR": 300.0,
        "VBNout": 5.0,
        "DNout": 10.0,
        "LNout": 3.0,
        "RNout": 2.0,
        "seed_purity": 0.95,
        "germination_rate": 0.9,
        "emergence_rate": 0.85,
    }
    rec = prepare_db_record_with_results(InputModel.model_validate(payload))
    comp = rec.get('computed') or {}

    assert 'SR_kg_per_ha' in comp and comp['SR_kg_per_ha'] is not None
    assert 'SR_density_kg_per_ha' in comp and comp['SR_density_kg_per_ha'] is not None
    assert 'SR_legacy' in comp and comp['SR_legacy'] is not None

    # 2) to_prob 统一归一化：0-1 与 0-100 两种口径应一致
    assert abs(to_prob(0.95, 'seed_purity') - to_prob(95.0, 'seed_purity')) < 1e-12
    assert abs(to_prob(0.9, 'germination_rate') - to_prob(90.0, 'germination_rate')) < 1e-12
    assert abs(to_prob(0.85, 'emergence_rate') - to_prob(85.0, 'emergence_rate')) < 1e-12


def test_warnings_propagate_when_plant_spacing_constrained():
    # 构造一个“移栽 + 极端株距”场景，让密度模块触发株距约束，并验证 warnings 全链路透传。
    payload = {
        "plantingMethod": "transplant",
        "row_spacing_cm": 30.0,
        "PHR": 1.0,
        "cultivar": {"gw": 25.0, "panicle_grain_number": 120, "LASSh": 150.0, "LAI_max": 3.0, "k_ext": 0.5, "Io": 200.0},
        # 让目标产量极低，target_panicles_per_m2 会接近下限；配合 PHR=1 使株距计算更容易超范围
        "targetYield": 1.0,
        # 百分比口径：确保 to_prob 支持 0-100
        "seedPurity": 98,
        "germinationRate": 90,
        "emergenceRate": 85,
    }

    im = InputModel.model_validate(payload)

    out = calculate_all(im)
    assert isinstance(out.warnings, list)
    assert any("Plant spacing constrained; target_panicles recalculated and clamped." in w for w in out.warnings)

    rec = prepare_db_record_with_results(im)
    comp = rec.get('computed') or {}
    assert any("Plant spacing constrained; target_panicles recalculated and clamped." in w for w in (comp.get('warnings') or []))

    fr = (comp.get('frontend_report') or {})
    assert any("Plant spacing constrained; target_panicles recalculated and clamped." in w for w in (fr.get('message_list') or []))
