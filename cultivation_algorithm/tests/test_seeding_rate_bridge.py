from generate_full_plan import _apply_final_agronomic_output_rules


def test_seeding_rate_bridge_preserves_existing_computed_value():
    plan = {
        'summary': {},
        'tables': {
            '播种信息': {'播田播种量_公斤每亩': 3.2},
            '播栽方案': {},
            '群体特征': {},
            '群体指标': {},
            '生育进程': {},
        },
    }

    _apply_final_agronomic_output_rules(plan)

    assert plan['tables']['播种信息']['播田播种量_公斤每亩'] == 3.2
    assert plan['tables']['播栽方案']['播田播种量 (公斤/亩)'] == 3.2


def test_seeding_rate_bridge_does_not_fill_missing_value_with_zero():
    plan = {
        'summary': {},
        'tables': {
            '播种信息': {},
            '播栽方案': {},
            '群体特征': {},
            '群体指标': {},
            '生育进程': {},
        },
    }

    _apply_final_agronomic_output_rules(plan)

    assert '播田播种量_公斤每亩' not in plan['tables']['播种信息']
    assert '播田播种量 (公斤/亩)' not in plan['tables']['播栽方案']
