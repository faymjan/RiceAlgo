from generate_full_plan import build_full_plan


def test_agronomic_forward_derivation_reality_constrained_outputs():
    plan = build_full_plan({
        "targetYield": 900,
        "avgYield3Years": 700,
        "localMaxYield": 1000,
        "settingRate": 0.85,
        "maxLAI": 7.0,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "seedPurity": 98.0,
        "germinationRate": 90.0,
        "emergenceRate": 85.0,
        "varietyParams": {
            "GW": 25.0,
            "OPD": 12.5,
        },
        "cultivar": {"gw": 25.0},
    })

    pop_tbl = plan["tables"]["群体指标"]
    yield_tbl = plan["tables"]["产量与构成"]
    pred = plan["recommendations"]["predicted_yield"]
    summary = plan["summary"]

    assert pop_tbl["目标有效穗数(穗/㎡)"] == 337.5
    assert pop_tbl["LAI最大值"] == 7.0
    assert yield_tbl["每穗粒数 (粒/穗)"] == 175.7
    assert yield_tbl["千粒重 (g)"] == 25.0
    assert yield_tbl["组成法预测产量 (kg/亩)"] == 840.0
    assert yield_tbl["组成法预测产量_kg每亩"] == 840.0
    assert yield_tbl["预测产量_kg每亩"] == 840.0
    assert pred["realistic_kg_per_mu"] == 840.0
    assert pred["adjusted_kg_per_mu"] == 840.0
    assert summary["产能校准预测产量_kg每亩"] == 840.0
