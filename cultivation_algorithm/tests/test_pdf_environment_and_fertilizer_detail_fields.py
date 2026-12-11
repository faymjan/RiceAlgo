from report_pdf import build_pdf_context


def test_pdf_reads_environment_and_fertilizer_detail_fields_from_actual_plan_paths():
    plan = {
        'summary': {
            '目标产量_kg每亩': 900,
            'cumulative_gdd_all': 1688.4,
        },
        'tables': {
            '基准信息': {},
            '播种信息': {'品种名称': '南粳46', '播种期': '2026-03-01', '播田播种量_公斤每亩': 3.2},
            '生育进程': {'transplant': {'date': '2026-03-20'}},
            '群体特征': {'基本苗数_株每平方米': 25, '目标有效穗数_穗每平方米': 280, '估算LAI最大值': 5.2, '阶段LAI列表': {'返青': 1.2}},
            '肥料施用': {
                'totals_kg_mu': {'N': 10, 'P2O5': 5, 'K2O': 5},
                '阶段拆分': {'N': {'基施': 60.0, '分蘖肥': 45.0, '穗肥': 30.0}},
                'phase_split_kg_mu': {'N': {'基施': 4.0, '分蘖肥': 3.0, '穗肥': 2.0}},
            },
            '气象数据': {'digest': {'rain_total_mm': 88.8}},
            '水分管理': {'growth_stage_water': {'total_irrigation_mm': 42.5}},
            '产量与构成': {},
        },
        'recommendations': {
            'fertilizer_plan': {'N_P_K_比': '1:0.45:0.8', '比例': {'基施': 0.4, '分蘖肥': 0.35, '穗肥': 0.25}},
            'fertilizer_strategy': {
                'soil_n_supply_estimate_kg_ha': 48.0,
                'N_base_kg_ha': 150.0,
                'N_applied_final_kg_ha': 135.0,
                'message': '检测到应激风险，建议减氮。',
            },
            'environment': {'total_water_mm': 131.3, 'water_use_efficiency_kg_grain_per_mm_ha': 102.8},
        },
    }

    ctx = build_pdf_context(plan, strict=False)
    sec_weather = next(s for s in ctx['sections'] if s.get('title') == '七、气象摘要')
    weather_rows = {r[0]: r[1] for r in sec_weather['rows']}
    sec_fert = next(s for s in ctx['sections'] if s.get('title') == '九、施肥策略明细')
    fert_rows = {r[0]: r[1] for r in sec_fert['rows']}
    sec_water = next(s for s in ctx['sections'] if s.get('title') == '十、水分管理明细')
    water_rows = {r[0]: r[1] for r in sec_water['rows']}
    sec_water_sum = next(s for s in ctx['sections'] if s.get('title') == '六、水分管理与环境指标')
    water_sum_rows = {r[0]: r[1] for r in sec_water_sum['rows']}

    assert weather_rows['估算积温 GDD'] == 1688.4
    assert fert_rows['土壤供氮估算 (kg/ha)'] == 48.0
    assert fert_rows['原始推荐N (kg/ha)'] == 150.0
    assert fert_rows['施肥调整建议'] == '检测到应激风险，建议减氮。'
    stage_text = str(fert_rows['分期施氮计划'])
    assert '基施: 60.0 kg/ha (4.0 kg/亩)' in stage_text
    assert '分蘖肥: 45.0 kg/ha (3.0 kg/亩)' in stage_text
    assert '穗肥: 30.0 kg/ha (2.0 kg/亩)' in stage_text
    assert water_rows['总灌溉需水 (mm)'] == 42.5
    assert water_sum_rows['全季灌溉需水合计 (mm)'] == 42.5


def test_pdf_adds_pk_data_note_when_soil_pk_missing_but_pk_fertilizer_present():
    plan = {
        'summary': {'目标产量_kg每亩': 900},
        'tables': {
            '基准信息': {},
            '播种信息': {},
            '生育进程': {},
            '群体特征': {},
            '肥料施用': {
                'totals_kg_mu': {'N': 10.0, 'P2O5': 5.0, 'K2O': 5.0},
            },
            '产量与构成': {},
        },
        'recommendations': {
            'fertilizer_plan': {
                'N_P_K_比': '1:0.45:0.8',
                '比例': {'基施': 0.4, '分蘖肥': 0.35, '穗肥': 0.25},
                '总量': {'N': 150.0, 'P2O5': 67.5, 'K2O': 120.0},
                '阶段拆分': {'N': {'基施': 60.0, '分蘖肥': 52.5, '穗肥': 37.5}},
            },
            'environment': {},
            'fertilizer_strategy': {},
        },
    }

    ctx = build_pdf_context(plan, strict=False)
    sec_fert_plan = next(s for s in ctx['sections'] if s.get('title') == '五、肥料运筹')
    rows = {r[0]: r[1] for r in sec_fert_plan['rows']}

    assert '磷钾数据说明' in rows
    assert '土壤有效磷、有效钾数据缺失' in str(rows['磷钾数据说明'])


def test_pdf_shows_sr_inputs_and_daily_water_formula_hint():
    plan = {
        'summary': {
            '种子纯净度_SP': 0.98,
            '发芽率_GR': 0.90,
            '出苗率_ER': 0.85,
            '灌溉需水_mm': 20.0,
        },
        'tables': {
            '基准信息': {},
            '播种信息': {},
            '生育进程': {},
            '群体特征': {},
            '肥料施用': {},
            '水分管理': {
                'growth_stage_water': {'total_irrigation_mm': 20.0},
                'daily': [
                    {
                        'date': '2026-05-15',
                        'ETo_mm': 5.0,
                        'ETc_mm': 10.0,
                        'rain_mm': 8.0,
                        'Re_mm': 6.4,
                        'perc_mm': 4.0,
                        'irr_need_mm': 7.6,
                    }
                ],
            },
            '产量与构成': {},
        },
        'recommendations': {'fertilizer_plan': {}, 'fertilizer_strategy': {}, 'environment': {}},
        'original_input': {'seedPurity': 0.98, 'germinationRate': 0.90, 'emergenceRate': 0.85},
    }

    ctx = build_pdf_context(plan, strict=False)
    sec_sow = next(s for s in ctx['sections'] if s.get('title') == '二、播栽方案')
    rows_sow = {r[0]: r[1] for r in sec_sow['rows']}
    assert rows_sow['种子纯净度 SP (%)'] == '98.000'
    assert rows_sow['发芽率 GR (%)'] == '90.000'
    assert rows_sow['出苗率 ER (%)'] == '85.000'
    assert '播种量公式验算' in rows_sow

    sec_water = next(s for s in ctx['sections'] if s.get('title') == '十、水分管理明细')
    rows_water = {r[0]: r[1] for r in sec_water['rows']}
    assert '逐日公式说明' in rows_water
    assert 'ETc + perc - Re' in str(rows_water['逐日公式说明'])
    assert isinstance(sec_water.get('table_rows'), list)
    assert sec_water['table_rows'][0] == ['日期', 'ETc (mm)', 'rain (mm)', 'Re (mm)', 'perc (mm)', 'irr_need (mm)']
    assert sec_water['table_rows'][1][0] == '2026-05-15'
    assert sec_water['table_rows'][1][1] == 10.0
    assert sec_water['table_rows'][1][2] == 8.0
    assert sec_water['table_rows'][1][3] == 6.4
    assert sec_water['table_rows'][1][4] == 4.0
    assert sec_water['table_rows'][1][5] == 7.6


def test_pdf_stage_n_display_uses_precise_total_ratio_conversion():
    plan = {
        'summary': {'目标产量_kg每亩': 900},
        'tables': {
            '基准信息': {},
            '播种信息': {},
            '生育进程': {},
            '群体特征': {},
            '肥料施用': {
                '阶段拆分': {'N': {'基施': 89.4, '分蘖肥': 78.2, '穗肥': 55.9}},
                'phase_split_kg_mu': {'N': {'基施': 5.96, '分蘖肥': 5.213, '穗肥': 3.727}},
            },
            '产量与构成': {},
        },
        'recommendations': {
            'fertilizer_plan': {
                'N_P_K_比': '1:0.45:0.8',
                '总量': {'N': 223.5, 'P2O5': 100.6, 'K2O': 178.8},
                '比例': {'基施': 0.40, '分蘖肥': 0.35, '穗肥': 0.25},
                '阶段拆分': {'N': {'基施': 89.4, '分蘖肥': 78.2, '穗肥': 55.9}},
            },
            'fertilizer_strategy': {},
            'environment': {},
        },
    }

    ctx = build_pdf_context(plan, strict=False)
    sec5 = next(s for s in ctx['sections'] if s.get('title') == '五、肥料运筹')
    rows = {r[0]: r[1] for r in sec5['rows']}
    n_lines = str(rows['分期用量-N (kg/ha, kg/亩)'])

    assert '分蘖肥: 78.225 kg/ha (5.215 kg/亩)' in n_lines
    assert '穗肥: 55.875 kg/ha (3.725 kg/亩)' in n_lines


