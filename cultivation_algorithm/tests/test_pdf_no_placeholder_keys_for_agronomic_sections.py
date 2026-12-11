from generate_full_plan import build_full_plan


def test_pdf_agronomic_key_paths_are_populated(offline_weather_http):
    raw = {
        "location": "上海市",
        "latitude": 31.2304,
        "longitude": 121.4737,
        "avgYield3Years": 700,
        "localMaxYield": 900,
        "growthDays": 160,
        "plantingSystem": "单季稻",
        "plantingMethod": "机插",
        "plantingVariety": "南粳46",
        "targetYield": 900,
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "varietyParams": {
            "SP": 98.0,
            "GR": 90.0,
            "ER": 85.0,
            "GW": 25.0,
            "OPD": 12.5,
        },
        "options": {
            "enable_diagnostics": True,
            "strict_weather": False,
            "fertilizer_ratios": {
                "strict": False,
                "npk_ratio": {"N": 1, "P2O5": 0.45, "K2O": 0.8},
                "phase_ratio": {"基施": 0.4, "分蘖肥": 0.35, "穗肥": 0.25},
            },
        },
    }

    result = build_full_plan(raw)
    tables = result["tables"]
    summary = result["summary"]

    pop_table = tables["群体指标"]
    yd = summary["yield_derivation_detail"]

    assert pop_table["目标有效穗数(穗/㎡)"] == 337.5
    assert pop_table["LAI最大值"] == 7.0
    assert yd["有效穗数_株每平方米"] == 337.5
    assert yd["每穗粒数_粒每穗"] == 175.7
    assert yd["估算结实率_组成法"] == 0.85
    assert yd["千粒重_g每千粒"] == 25.0
    assert yd["组成法预测产量_kg每亩"] == 840.0
