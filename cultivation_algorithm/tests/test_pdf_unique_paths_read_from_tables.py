def test_pdf_unique_paths_lat_lon_and_stage_dates_read_from_tables():
    """回归 A2：PDF 展示字段必须有唯一读路径（tables.*）。

    这里验证两类字段：
    - 经纬度：只要写入 tables['基准信息']，PDF context 必须读到
    - 出苗/移栽日期：只要写入 tables['生育进程']，PDF context 必须读到
    """
    from report_pdf import build_pdf_context

    plan = {
        'summary': {'目标产量_kg每亩': 500},
        'tables': {
            '基准信息': {'latitude': 31.2, 'longitude': 121.5, 'location': '31.2,121.5', '决策地点': '31.2,121.5'},
            '生育进程': {
                'seedling_emergence': {'date': '2025-05-21', 'duration_days': 0},
                'transplant': {'date': '2025-06-01', 'duration_days': 0},
            },
            '播种信息': {},
            '群体特征': {},
            '肥料施用': {},
        },
        'recommendations': {'fertilizer_plan': {}, 'fertilizer_strategy': {}, 'environment': {}},
    }

    ctx = build_pdf_context(plan)
    # 找到“一、基础信息”
    sec1 = next(s for s in ctx['sections'] if s.get('title') == '一、基础信息')
    rows = {r[0]: r[1] for r in sec1['rows']}
    assert rows['经度'] == 121.5
    assert rows['纬度'] == 31.2

    sec3 = next(s for s in ctx['sections'] if s.get('title') == '三、生育进程（物候期）')
    rows3 = {r[0]: r[1] for r in sec3['rows']}
    assert rows3['出苗日期'] == '2025-05-21'
    assert rows3['移栽日期'] == '2025-06-01'


def test_pdf_population_fields_merge_from_population_indicators_table():
    from plan_normalization import normalize_for_pdf
    from report_pdf import build_pdf_context

    plan = {
        'summary': {'目标产量_kg每亩': 840.0},
        'tables': {
            '群体特征': {'基本苗数_株每平方米': 187.5, '阶段LAI列表': {'seedling': 0.5}},
            '群体指标': {'目标有效穗数(穗/㎡)': 337.5, 'LAI最大值': 7.0},
            '基准信息': {},
            '播种信息': {},
            '生育进程': {},
            '肥料施用': {},
        },
        'recommendations': {'fertilizer_plan': {}, 'fertilizer_strategy': {}, 'environment': {}},
    }

    normalize_for_pdf(plan)
    # This focused mapping fixture intentionally omits the fertilizer contract;
    # strict=True validates the entire PDF and is covered by the end-to-end PDF
    # contract tests.
    ctx = build_pdf_context(plan)
    sec4 = next(s for s in ctx['sections'] if s.get('title') == '四、群体指标（苗数与LAI）')
    rows4 = {r[0]: r[1] for r in sec4['rows']}

    assert rows4['目标有效穗数(穗/㎡)'] == 337.5
    assert rows4['LAI最大值'] == 7.0


def test_pdf_population_basic_seedlings_prefers_computed_core_density_design():
    from report_pdf import build_pdf_context

    plan = {
        'summary': {'目标产量_kg每亩': 840.0, '适宜基本苗数_株每平方米': 187.5},
        'computed_core': {
            'density_design': {'basic_seedlings_per_m2': 83.33},
            'other': {'OPD_plants_per_m2': 187.5},
        },
        'tables': {
            '群体指标': {'基本苗数_株每平方米': 187.5},
            '基准信息': {},
            '播种信息': {},
            '生育进程': {},
            '肥料施用': {},
        },
        'recommendations': {'fertilizer_plan': {}, 'fertilizer_strategy': {}, 'environment': {}},
    }

    ctx = build_pdf_context(plan)
    sec4 = next(s for s in ctx['sections'] if s.get('title') == '四、群体指标（苗数与LAI）')
    rows4 = {r[0]: r[1] for r in sec4['rows']}
    assert rows4['基本苗数(株/㎡)'] == 83.33

