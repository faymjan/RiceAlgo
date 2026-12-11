from plan_normalization import normalize_for_pdf


def test_normalize_for_pdf_adds_warning_when_fertilizer_total_split_mismatch():
    # 构造一个计划：fertilizer_plan 总量与阶段拆分不一致
    plan = {
        "summary": {},
        "tables": {"肥料施用": {}},
        "recommendations": {
            "fertilizer_plan": {
                "总量": {"N": 100.0, "P2O5": 90.0, "K2O": 120.0},
                "阶段拆分": {
                    "N": {"基施": 10.0, "分蘖肥": 10.0, "穗肥": 10.0},  # sum=30 != 100
                    "P2O5": {"基施": 30.0, "分蘖肥": 30.0, "穗肥": 30.0},  # sum=90 ok
                    "K2O": {"基施": 40.0, "分蘖肥": 40.0, "穗肥": 40.0},  # sum=120 ok
                },
            }
        },
    }

    normalize_for_pdf(plan)

    warns = plan.get("warnings")
    assert isinstance(warns, list)
    # 应该至少包含一条 FERT_CHECK_WARN
    assert any("FERT_CHECK_WARN" in str(w) for w in warns)


def test_normalize_for_pdf_applies_p205_k20_synonyms_in_tables():
    plan = {
        "summary": {},
        "tables": {
            "肥料施用": {
                "施用量_P205_kg每公顷": 90.0,
                "施用量_K20_kg每公顷": 120.0,
            }
        },
        "recommendations": {},
    }

    normalize_for_pdf(plan)

    fert = plan["tables"]["肥料施用"]
    assert fert["施用量_P2O5_kg每公顷"] == 90.0
    assert fert["施用量_K2O_kg每公顷"] == 120.0
    # 同义字段也保持一致
    assert fert["施用量_P205_kg每公顷"] == fert["施用量_P2O5_kg每公顷"]
    assert fert["施用量_K20_kg每公顷"] == fert["施用量_K2O_kg每公顷"]
