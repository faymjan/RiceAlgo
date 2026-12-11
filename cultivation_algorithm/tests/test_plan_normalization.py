from plan_normalization import normalize_for_pdf_strict, normalize_plan_in_place


def test_plan_normalization_applies_fertilizer_synonyms_and_writes_warnings():
    plan = {
        "tables": {
            "基准信息": {},
            "肥料施用": {
                # 只给同义字段，不给 canonical
                "施用量_P205_kg每公顷": 90.0,
                "施用量_K20_kg每公顷": 120.0,
            },
        },
        "recommendations": {
            "fertilizer_plan": {
                "总量": {"N": 100.0, "P2O5": 90.0, "K2O": 120.0},
                # 故意让 N 的阶段合计不等于总量，触发 warnings
                "阶段拆分": {
                    "N": {"基施": 40.0, "分蘖肥": 40.0, "穗肥": 10.0},
                    "P2O5": {"基施": 36.0, "分蘖肥": 31.5, "穗肥": 22.5},
                    "K2O": {"基施": 48.0, "分蘖肥": 42.0, "穗肥": 30.0},
                },
            }
        },
    }

    normalize_plan_in_place(plan)

    fert = plan["tables"]["肥料施用"]
    assert fert["施用量_P2O5_kg每公顷"] == 90.0
    assert fert["施用量_P205_kg每公顷"] == 90.0
    assert fert["施用量_K2O_kg每公顷"] == 120.0
    assert fert["施用量_K20_kg每公顷"] == 120.0

    assert isinstance(plan.get("warnings"), list)
    assert any("FERT_CHECK_WARN" in w for w in plan["warnings"])

    assert plan["tables"]["基准信息"].get("warning_count") == len(plan["warnings"])


def test_normalize_for_pdf_backfills_exact_default_stage_splits_without_rounding_drift():
    plan = {
        "summary": {
            "预测产量_kg每亩": 800,
            "recommended_N_final_kg_ha": 150,
        },
        "tables": {
            "肥料施用": {},
            "基准信息": {},
            "水分管理": {"growth_stage_water": {"total_irrigation_mm": 5}},
        },
        "weather": {
            "daily": [
                {"date": "2026-01-01", "rain_mm": 1.0},
                {"date": "2026-01-02", "rain_mm": 2.0},
            ]
        },
        "recommendations": {
            "fertilizer_plan": {
                "总量": {"N": 100.1, "P2O5": 90.1, "K2O": 120.1},
                "阶段拆分": {
                    "N": {"基施": 40.0, "分蘖肥": 35.0, "穗肥": 25.0},
                },
            }
        },
    }

    normalize_for_pdf_strict(
        plan,
        payload={
            "nutrient_utilization_rates": {"N": 0.9, "P": 0.8, "K": 0.7},
        },
    )

    split = plan["recommendations"]["fertilizer_plan"]["阶段拆分"]
    assert sum(split["N"].values()) == 100.1
    assert split["P2O5"] == {"基施": 90.1, "分蘖肥": 0.0, "穗肥": 0.0}
    assert split["K2O"] == {"基施": 60.0, "分蘖肥": 0.0, "穗肥": 60.1}
    assert plan["tables"]["肥料施用"]["phase_split_kg_mu"]["K2O"]["穗肥"] == round(60.1 / 15.0, 3)


def test_normalize_plan_in_place_only_warns_on_split_drift_without_mutating_split():
    plan = {
        "tables": {"基准信息": {}, "肥料施用": {}},
        "recommendations": {
            "fertilizer_plan": {
                "总量": {"N": 100.1, "P2O5": 90.1, "K2O": 120.1},
                "阶段拆分": {
                    "N": {"基施": 40.0, "分蘖肥": 35.0, "穗肥": 25.0},
                    "P2O5": {"基施": 36.0, "分蘖肥": 32.1, "穗肥": 22.5},
                    "K2O": {"基施": 48.0, "分蘖肥": 42.0, "穗肥": 30.0},
                },
            }
        },
    }

    normalize_plan_in_place(plan)

    assert any("FERT_CHECK_WARN" in w for w in plan["warnings"])
    assert plan["recommendations"]["fertilizer_plan"]["阶段拆分"]["P2O5"]["分蘖肥"] == 32.1
