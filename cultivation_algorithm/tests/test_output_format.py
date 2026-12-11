from models import InputModel
from calculations import prepare_db_record_with_results


def test_rec_computed_contains_required_fields():
    payload = {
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

    im = InputModel.model_validate(payload)
    rec = prepare_db_record_with_results(im)

    # 顶层字段
    assert 'targetYield_kg_per_mu' in rec
    assert 'target_yield_t_ha' in rec

    # computed 子字典存在
    assert 'computed' in rec and isinstance(rec['computed'], dict)

    comp = rec['computed']
    # 必须包含的计算结果字段
    expected_fields = [
        'SR_seeds_per_ha', 'OPD_plants_per_m2', 'TNRin_kg_ha',
        # 新增：SR 新字段扁平化输出
        'SR_kg_per_ha', 'SR_density_kg_per_ha', 'SR_legacy',
        'EPA', 'EPI', 'SR_by_formula', 'TTMN_computed', 'TTRN_computed', 'Nutout_kg_ha', 'other_summary', 'warnings',
        'fertilizer_usage', 'density_design', 'water_management'
    ]
    for f in expected_fields:
        assert f in comp, f"missing computed field: {f}"

    # 值类型基本检查（若存在非 None）
    if comp['SR_seeds_per_ha'] is not None:
        assert isinstance(comp['SR_seeds_per_ha'], (int, float))
    if comp['OPD_plants_per_m2'] is not None:
        assert isinstance(comp['OPD_plants_per_m2'], (int, float))
    if comp['TNRin_kg_ha'] is not None:
        assert isinstance(comp['TNRin_kg_ha'], (int, float))
    # other_summary 应为 dict 或 None
    assert (comp['other_summary'] is None) or isinstance(comp['other_summary'], dict)
    # fertilizer_usage 应为 dict 或 None
    assert (comp['fertilizer_usage'] is None) or isinstance(comp['fertilizer_usage'], dict)
    # density_design 应为 dict 或 None
    assert (comp['density_design'] is None) or isinstance(comp['density_design'], dict)
    # water_management 应为 dict 或 None
    assert (comp['water_management'] is None) or isinstance(comp['water_management'], dict)

    # 回归：TTRN_computed 不应错误地等于 TTMN_computed（如果其中任一为 None 则跳过）
    if comp.get('TTMN_computed') is not None and comp.get('TTRN_computed') is not None:
        assert comp.get('TTRN_computed') != comp.get('TTMN_computed')
