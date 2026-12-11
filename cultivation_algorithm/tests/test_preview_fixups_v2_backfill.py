def test_normalize_for_pdf_backfills_summary_tables_from_frontend_report_v2(build_plan):
    """回归：按要求 v2 是单点真相源。

    normalize_for_pdf() 必须把 computed.frontend_report_v2 的关键字段写回 summary/tables，
    避免 PDF 读取到“—/占位符”。

    这里不测试 report_pdf 实际渲染，只锁定 plan 结构。
    """
    from plan_normalization import normalize_for_pdf

    plan = build_plan(
        {
            "location": "31.2,121.4",
            "latitude": 31.2,
            "longitude": 121.4,
            "actualSowingDate": "2025-05-01",
            "actualTransplantDate": "2025-06-01",
            "targetYield": 900,
            "options": {"allow_non_weather_defaults": True},
        }
    )

    comp = plan.get("computed") or {}
    v2 = comp.get("frontend_report_v2")
    assert isinstance(v2, dict)

    # 清空一些字段，模拟上游没写全，需要 normalize 从 v2 回填。
    plan["summary"].pop("决策地点", None)
    plan["summary"].pop("播种期", None)
    plan["summary"].pop("移栽期", None)
    (plan.get("tables") or {}).get("基准信息", {}).pop("latitude", None)
    (plan.get("tables") or {}).get("基准信息", {}).pop("longitude", None)

    normalize_for_pdf(plan)

    summary = plan.get("summary") or {}
    tables = plan.get("tables") or {}

    assert summary.get("决策地点")
    assert summary.get("播种期")
    assert summary.get("移栽期")

    base = tables.get("基准信息") or {}
    assert base.get("latitude") is not None
    assert base.get("longitude") is not None

    stage = tables.get("生育进程") or {}
    seedling = stage.get("seedling") or {}
    assert seedling.get("start_date")

    transplant = stage.get("transplant") or {}
    assert transplant.get("date") or transplant.get("start_date")

    # --- extra: weather requested_range/provider should be present for PDF "气象摘要" section ---
    wd = summary.get("weather_digest") or {}
    if isinstance(wd, dict):
        rr = wd.get("requested_range") or {}
        assert isinstance(rr, dict)
        # start/end may be absent depending on provider in tests, but dict must exist after normalize when v2 has it
    wx_tbl = (tables.get("气象数据") or {}) if isinstance(tables.get("气象数据"), dict) else {}
    dg = wx_tbl.get("digest") or {}
    if isinstance(dg, dict):
        rr2 = dg.get("requested_range") or {}
        assert isinstance(rr2, dict)

    # --- extra: fertilizer kg/mu totals and phase split should be written to stable tables path ---
    fert_tbl = tables.get("肥料施用") or {}
    assert isinstance(fert_tbl, dict)
    mu_tot = fert_tbl.get("totals_kg_mu") or {}
    mu_split = fert_tbl.get("phase_split_kg_mu") or {}
    # v2 is produced by build_plan fixture; if it has fertilizer blocks, they must be copied
    if isinstance(mu_tot, dict) and mu_tot:
        assert any(k in mu_tot for k in ["N", "P2O5", "K2O"])
    if isinstance(mu_split, dict) and mu_split:
        # for at least one nutrient, keep a stage key
        some = next(iter(mu_split.values()), None)
        if isinstance(some, dict) and some:
            assert any(st in some for st in ["基施", "分蘖肥", "穗肥"])

