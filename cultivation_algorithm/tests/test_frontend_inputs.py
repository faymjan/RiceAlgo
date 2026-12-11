from models import InputModel
from calculations import prepare_db_record_with_results


def test_frontend_payload_mapping_and_compute():
    # 模拟前端输入（与 README/截图示例相同的字段名与格式）
    payload = {
        "weatherStartYear": 2020,
        "decisionField": "Field A",
        "prevHarvestPeriod": "2022-10-15",
        "prevCrop": "Wheat",
        "plantingSystem": "transplant",
        "plantingMethod": "mechanical",
        "avgYield3Years": 600,   # kg/亩 -> 9 t/ha
        "localMaxYield": 800,    # kg/亩 -> 12 t/ha
        "growthDays": 120,
        "lodgingResistance": "High",
        "riceQuality": "Grade A",
        "bphResistance": "Medium",
        "targetYield": 900,      # kg/亩 -> 13.5 t/ha
        "actualSowingDate": "2023-05-01",
        "actualTransplantDate": "2023-06-01",
        "sowingDepth": 2.5,
        # 添加部分培养/肥水信息以覆盖更多字段
        "chlorineUtilization": 0.4,
        "phosphorusUtilization": 0.3,
        "potassiumUtilization": 0.5,
        "seedPurity": 0.95,
        "germinationRate": 0.9,
        "emergenceRate": 0.85,
        "cultivar": {
            "gw": 24.0,
            "panicle_grain_number": 110,
            "LASSh": 120.0,
            "LAI_max": 3.0,
            "k_ext": 0.5,
            "Io": 180.0
        }
    }

    im = InputModel.model_validate(payload)
    rec = prepare_db_record_with_results(im)

    # 检查字段映射：targetYield(kg/亩) -> target_yield_t_ha (t/ha)
    assert 'target_yield_t_ha' in rec
    assert abs(rec['target_yield_t_ha'] - (900 * 0.015)) < 1e-9

    # sowingDepth 应映射到 rec['sowingDepth']（units preserved）
    assert 'sowingDepth' in rec
    assert rec['sowingDepth'] == 2.5

    # nutrient_utilization_rates 应合并存在
    assert 'nutrient_utilization_rates' in rec
    assert rec['nutrient_utilization_rates'].get('N') == 0.4

    # computed 字段被填充
    assert 'computed' in rec
    assert rec['computed'].get('SR_seeds_per_ha') is not None
    assert rec['computed'].get('OPD_plants_per_m2') is not None

