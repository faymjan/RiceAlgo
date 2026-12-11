from report_pdf import build_pdf_context


def test_pdf_basic_info_fields_use_stable_plan_paths_without_placeholders():
    plan = {
        'summary': {'目标产量_kg每亩': 600},
        'tables': {
            '基准信息': {
                'location': '上海市崇明区',
                'longitude': 121.5,
                'latitude': 31.6,
                '前茬收获期': '10/25',
                '前茬作物': '小麦',
                'soil_type': '壤土',
                'organic_matter_g_per_kg': 28.5,
                'total_n_g_per_kg': 1.6,
            },
            '播种信息': {},
            '生育进程': {},
            '群体特征': {},
            '肥料施用': {},
        },
        'soil_test': {
            'alkali_hydrolyzable_n_mg_per_kg': 88.0,
            'available_n_mg_per_kg': 82.0,
            'available_p_mg_per_kg': 24.0,
            'available_k_mg_per_kg': 110.0,
        },
        'recommendations': {
            'fertilizer_plan': {'N_P_K_比': '1:0.45:0.8', '比例': {'基施': 0.4, '分蘖肥': 0.35, '穗肥': 0.25}},
            'fertilizer_strategy': {},
            'environment': {},
        },
    }

    ctx = build_pdf_context(plan, strict=True)
    sec1 = next(s for s in ctx['sections'] if s.get('title') == '一、基础信息')
    rows = {r[0]: r[1] for r in sec1['rows']}

    assert rows['前茬收获期 (月/日)'] == '10/25'
    assert rows['前茬作物'] == '小麦'
    assert rows['土壤类型'] == '壤土'
    assert rows['有机质含量 (g/kg)'] == '28.500'
    assert rows['全氮含量 (g/kg)'] == '1.600'
    assert rows['碱解氮含量 (mg/kg)'] == '88.000'
    assert rows['速效氮含量 (mg/kg)'] == '82.000'
    assert rows['有效磷含量 (mg/kg)'] == '24.000'
    assert rows['有效钾含量 (mg/kg)'] == '110.000'

def test_pdf_basic_info_fields_accept_new_prev_harvest_label_from_metadata_mapping():
    plan = {
        'summary': {'目标产量_kg每亩': 600},
        'tables': {
            '基准信息': {
                '地点': '上海市崇明区',
                '经度': 121.5,
                '纬度': 31.6,
                '前茬收获期(月/日)': '05/28',
                '前茬作物': '小麦',
            },
            '播种信息': {},
            '生育进程': {},
            '群体特征': {},
            '肥料施用': {
                'totals_kg_mu': {'N': 10, 'P2O5': 5, 'K2O': 5},
                'phase_split_kg_mu': {
                    'N': {'基施': 4, '分蘖肥': 3.5, '穗肥': 2.5},
                    'P2O5': {'基施': 2, '分蘖肥': 1.75, '穗肥': 1.25},
                    'K2O': {'基施': 2, '分蘖肥': 1.75, '穗肥': 1.25},
                },
            },
            '气象数据': {'digest': {'rain_total_mm': 88.8}},
            '水分管理': {'growth_stage_water': {'total_irrigation_mm': 5}},
            '产量与构成': {
                '有效穗数_穗每平方米': 280,
                '每穗粒数_粒每穗': 120,
                '结实率': 0.9,
                '千粒重_g每1000粒': 25,
                '亩穗数_万每亩': 18.6,
                '组成法预测产量_kg每亩': 500,
                '预测产量_kg每亩': 820,
                '应激调整后预测产量_kg每亩': 780,
                '基本苗数_株每平方米': 25,
                '结实率_%': 90,
            },
        },
        'soil_test': {
            'alkali_hydrolyzable_n_mg_per_kg': 88.0,
            'available_n_mg_per_kg': 82.0,
            'available_p_mg_per_kg': 24.0,
            'available_k_mg_per_kg': 110.0,
        },
        'recommendations': {
            'fertilizer_plan': {'N_P_K_比': '1:0.45:0.8', '比例': {'基施': 0.4, '分蘖肥': 0.35, '穗肥': 0.25}},
            'fertilizer_strategy': {},
            'environment': {},
        },
    }

    ctx = build_pdf_context(plan, strict=True)
    sec1 = next(s for s in ctx['sections'] if s.get('title') == '一、基础信息')
    rows = {r[0]: r[1] for r in sec1['rows']}

    assert rows['前茬收获期 (月/日)'] == '05/28'
    assert rows['前茬作物'] == '小麦'

def test_pdf_frontend_injected_metadata_fields_do_not_render_as_placeholders():
    plan = {
        'summary': {
            '目标产量_kg每亩': 900,
            '栽培品种': '南粳46',
            '播种期': '2026-03-01',
        },
        'tables': {
            '基准信息': {
                '地块/田块名称': '一号田',
                '地点(区县/乡镇)': '上海崇明',
                '年型': '常年',
                '前茬收获期(月/日)': '05/28',
                '前茬作物': '小麦',
                '有机质含量(g/kg)': 28.5,
                '全氮含量(g/kg)': 1.8,
                '碱解氮含量(mg/kg)': 145,
                '有效磷含量(mg/kg)': 32,
                '有效钾含量(mg/kg)': 118,
                '经度': 121.4,
                '纬度': 31.2,
            },
            '播种信息': {
                '品种名称': '南粳46',
                '种植方式': '机插',
                '育秧方式': '机插穴盘育秧',
                '移栽叶龄': 3.5,
                '播种深度(cm)': 2.2,
                '播种期': '2026-03-01',
                '播田播种量_公斤每亩': 3.2,
            },
            '生育进程': {'transplant': {'date': '2026-03-20'}},
            '群体特征': {},
            '肥料施用': {
                'totals_kg_mu': {'N': 10, 'P2O5': 5, 'K2O': 5},
                'phase_split_kg_mu': {
                    'N': {'基施': 4, '分蘖肥': 3.5, '穗肥': 2.5},
                    'P2O5': {'基施': 2, '分蘖肥': 1.75, '穗肥': 1.25},
                    'K2O': {'基施': 2, '分蘖肥': 1.75, '穗肥': 1.25},
                },
            },
            '气象数据': {'digest': {'rain_total_mm': 88.8}},
            '水分管理': {'growth_stage_water': {'total_irrigation_mm': 5}},
            '产量与构成': {
                '有效穗数_穗每平方米': 280,
                '每穗粒数_粒每穗': 120,
                '结实率': 0.9,
                '千粒重_g每1000粒': 25,
                '亩穗数_万每亩': 18.6,
                '组成法预测产量_kg每亩': 500,
                '预测产量_kg每亩': 820,
                '应激调整后预测产量_kg每亩': 780,
                '基本苗数_株每平方米': 25,
                '结实率_%': 90,
            },
        },
        'recommendations': {
            'fertilizer_plan': {'N_P_K_比': '1:0.45:0.8', '比例': {'基施': 0.4, '分蘖肥': 0.35, '穗肥': 0.25}},
            'fertilizer_strategy': {},
            'environment': {},
        },
    }

    ctx = build_pdf_context(plan, strict=True)
    sec_basic = next(s for s in ctx['sections'] if s.get('title') == '一、基础信息')
    basic_rows = {r[0]: r[1] for r in sec_basic['rows']}
    sec_sow = next(s for s in ctx['sections'] if s.get('title') == '二、播栽方案')
    sow_rows = {r[0]: r[1] for r in sec_sow['rows']}

    assert basic_rows['地块/田块名称'] == '一号田'
    assert basic_rows['地点(区县/乡镇)'] == '上海崇明'
    assert basic_rows['前茬收获期 (月/日)'] == '05/28'
    assert basic_rows['有机质含量 (g/kg)'] == '28.500'
    assert basic_rows['全氮含量 (g/kg)'] == '1.800'
    assert basic_rows['碱解氮含量 (mg/kg)'] == '145.000'
    assert basic_rows['有效磷含量 (mg/kg)'] == '32.000'
    assert basic_rows['有效钾含量 (mg/kg)'] == '118.000'

    assert sow_rows['种植方式'] == '机插'
    assert sow_rows['育秧方式'] == '机插穴盘育秧'
    assert sow_rows['移栽叶龄'] == '3.500'
    assert sow_rows['播种深度 (cm)'] == '2.200'
    assert sow_rows['播期 (月/日)'] == '2026-03-01'
    assert sow_rows['播田播种量 (公斤/亩)'] == '3.200'
