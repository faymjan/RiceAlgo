def test_stage_dates_are_not_written_when_value_is_float():
    """回归 B1：禁止把 LAI/GDD/浮点数写进 tables['生育进程'].*.date。"""
    from plan_normalization import normalize_for_pdf

    # 模拟“上游某处把 LAI 写成了 seedling_emergence / booting 的可疑值”
    plan = {
        'summary': {},
        'tables': {'生育进程': {}},
        # 这类错误值常见于深层字段污染，这里直接放到 plan 顶层以触发 _deep_find_first
        'seedling_emergence': {'date': 3.23},
        'booting': {'date': 3.23},
        'recommendations': {},
    }

    normalize_for_pdf(plan)

    stage = plan['tables']['生育进程']
    assert 'seedling_emergence' not in stage
    assert 'booting' not in stage
