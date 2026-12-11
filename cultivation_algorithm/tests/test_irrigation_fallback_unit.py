def test_irrigation_fallback_prefers_computed_core_over_summary_placeholder():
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
