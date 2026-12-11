def test_plan_normalization_is_empty_treats_placeholder_as_empty():
    from plan_normalization import _is_empty

    assert _is_empty(None)
    assert _is_empty("")
    assert _is_empty("   ")
    assert _is_empty("—")
    assert _is_empty(" - ")
    assert _is_empty("N/A")
    assert _is_empty("na")

    # 0 是合法值
    assert _is_empty(0) is False
    assert _is_empty(0.0) is False


def test_report_pdf_is_empty_value_treats_placeholder_as_empty():
    from report_pdf import is_empty_value

    assert is_empty_value(None)
    assert is_empty_value("")
    assert is_empty_value("   ")
    assert is_empty_value("—")
    assert is_empty_value("-")
    assert is_empty_value("N/A")

    assert is_empty_value(0) is False
    assert is_empty_value(0.0) is False


def test_v2_backfill_overwrites_placeholder_dash(build_plan):
    """当 old 值是 '—' 时，v2 回填必须能覆盖掉它。"""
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

    # 人为注入旧占位符
    plan.setdefault('summary', {})
    plan['summary']['决策地点'] = '—'
    plan['summary']['播种期'] = '—'
    plan['summary']['移栽期'] = '—'
    plan['summary']['目标产量_kg每亩'] = '—'
    plan['summary']['栽培品种'] = '—'

    tables = plan.setdefault('tables', {})
    base = tables.setdefault('基准信息', {})
    base['location'] = '—'
    base['latitude'] = '—'
    base['longitude'] = '—'

    wd = plan['summary'].setdefault('weather_digest', {})
    wd['rain_total_mm'] = '—'
    wd['avg_temp_C'] = '—'

    wx = tables.setdefault('气象数据', {})
    wx['daily_count'] = '—'
    dg = wx.setdefault('digest', {})
    dg['rain_total_mm'] = '—'

    water = tables.setdefault('水分', {})
    water['灌溉需水_mm'] = '—'
    plan['summary']['灌溉需水_mm'] = '—'

    normalize_for_pdf(plan)

    # 期望被 v2/oi 回填覆盖
    assert plan['summary']['决策地点'] != '—'
    assert plan['summary']['播种期'] != '—'
    assert plan['summary']['移栽期'] != '—'
    assert plan['summary']['目标产量_kg每亩'] != '—'

    base2 = plan['tables']['基准信息']
    assert base2['location'] != '—'
    assert base2['latitude'] != '—'
    assert base2['longitude'] != '—'

    wd2 = plan['summary']['weather_digest']
    assert wd2['rain_total_mm'] != '—'

    dg2 = plan['tables']['气象数据']['digest']
    assert dg2['rain_total_mm'] != '—'

    assert plan['summary']['灌溉需水_mm'] != '—'
    assert plan['tables']['水分']['灌溉需水_mm'] != '—'
