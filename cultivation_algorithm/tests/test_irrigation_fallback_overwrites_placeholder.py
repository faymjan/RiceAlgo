def test_irrigation_fallback_overwrites_placeholder_dash():
    """回归：步骤 2（灌溉需水兜底）不能被旧占位符 '—' 卡死。

    这里用最小 plan（不依赖 build_plan 外部链路），专注验证 normalize_for_pdf 的兜底逻辑。
    """
    from plan_normalization import normalize_for_pdf

    plan = {
        'summary': {'灌溉需水_mm': '—'},
        'tables': {'水分': {'灌溉需水_mm': '—'}},
        'computed_core': {
            'water_management': {
                'growth_stage_water': {'total_irrigation_mm': 123.0}
            }
        },
        'recommendations': {},
    }

    normalize_for_pdf(plan)

    assert float(plan['summary']['灌溉需水_mm']) == 123.0
    assert float(plan['tables']['水分']['灌溉需水_mm']) == 123.0
