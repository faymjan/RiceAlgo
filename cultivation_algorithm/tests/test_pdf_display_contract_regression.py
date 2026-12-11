from pdf_display_contract import PDF_DISPLAY_MAPPING_CONFIG, inject_pdf_display_metadata
from report_pdf import build_pdf_context


_PLACEHOLDERS = {None, '', '—', '-', '_', '__', '___'}


def _minimal_pdf_ready_plan() -> dict:
    return {
        'summary': {
            '目标产量_kg每亩': 900,
            '栽培品种': '南粳46',
            '播种期': '2026-03-01',
            'recommended_N_final_kg_ha': 150,
            '预测产量_kg每亩': 820,
        },
        'tables': {
            '基准信息': {'经度': 121.4, '纬度': 31.2},
            '播种信息': {'品种名称': '南粳46', '播种期': '2026-03-01', '播田播种量_公斤每亩': 3.2},
            '生育进程': {'transplant': {'date': '2026-03-20'}},
            '群体特征': {'基本苗数_株每平方米': 25, '目标有效穗数_穗每平方米': 280, '估算LAI最大值': 5.2, '阶段LAI列表': {'返青': 1.2}},
            '肥料施用': {
                'totals_kg_mu': {'N': 10, 'P2O5': 5, 'K2O': 5},
                'phase_split_kg_mu': {
                    'N': {'基施': 4, '分蘖肥': 3.5, '穗肥': 2.5},
                    'P2O5': {'基施': 2, '分蘖肥': 1.75, '穗肥': 1.25},
                    'K2O': {'基施': 2, '分蘖肥': 1.75, '穗肥': 1.25},
                },
                'N_利用率': 0.9,
                'P_利用率': 0.8,
                'K_利用率': 0.7,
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
        'soil_test': {},
    }


def test_shared_pdf_display_contract_keeps_frontend_values_out_of_placeholders():
    plan = _minimal_pdf_ready_plan()
    payload = {
        'decisionField': '一号田',
        'location': '上海崇明',
        'weatherStartYear': '常年',
        'prevCrop': '小麦',
        'prevHarvestPeriod': '05/28',
        'soilOrganicMatter': 28.5,
        'soilTotalN': 1.8,
        'soilAlkaliN': 145,
        'soilAvailableP': 32,
        'soilAvailableK': 118,
        'plantingMethod': '机插',
        'breedingMethod': '机插穴盘育秧',
        'transplantLeafAge': 3.5,
        'sowingDepth': 2.2,
        'strawReturn': '2/3还田',
        'organicFertilizerType': '商品有机肥',
    }

    inject_pdf_display_metadata(plan, payload)

    base = plan['tables']['基准信息']
    sow = plan['tables']['播种信息']
    assert base['地块/田块名称'] == '一号田'
    assert base['前茬收获期(月/日)'] == '05/28'
    assert sow['种植方式'] == '机插'
    assert sow['播种深度(cm)'] == 2.2

    ctx = build_pdf_context(plan, strict=True)
    basic_rows = {r[0]: r[1] for r in next(s for s in ctx['sections'] if s.get('title') == '一、基础信息')['rows']}
    sow_rows = {r[0]: r[1] for r in next(s for s in ctx['sections'] if s.get('title') == '二、播栽方案')['rows']}

    checks = {
        '地块/田块名称': basic_rows['地块/田块名称'],
        '地点(区县/乡镇)': basic_rows['地点(区县/乡镇)'],
        '前茬收获期 (月/日)': basic_rows['前茬收获期 (月/日)'],
        '前茬作物': basic_rows['前茬作物'],
        '有机质含量 (g/kg)': basic_rows['有机质含量 (g/kg)'],
        '全氮含量 (g/kg)': basic_rows['全氮含量 (g/kg)'],
        '碱解氮含量 (mg/kg)': basic_rows['碱解氮含量 (mg/kg)'],
        '有效磷含量 (mg/kg)': basic_rows['有效磷含量 (mg/kg)'],
        '有效钾含量 (mg/kg)': basic_rows['有效钾含量 (mg/kg)'],
        '种植方式': sow_rows['种植方式'],
        '育秧方式': sow_rows['育秧方式'],
        '移栽叶龄': sow_rows['移栽叶龄'],
        '播种深度 (cm)': sow_rows['播种深度 (cm)'],
    }

    for label, value in checks.items():
        assert value not in _PLACEHOLDERS, f'{label} should not be a placeholder'

    assert basic_rows['前茬收获期 (月/日)'] == '05/28'
    assert sow_rows['种植方式'] == '机插'


def test_shared_pdf_display_contract_mapping_targets_have_reader_aliases_for_rendered_fields():
    rendered_contract_targets = {
        ('基准信息', '地块/田块名称'),
        ('基准信息', '地点(区县/乡镇)'),
        ('基准信息', '年型'),
        ('基准信息', '前茬作物'),
        ('基准信息', '前茬收获期(月/日)'),
        ('基准信息', '有机质含量(g/kg)'),
        ('基准信息', '全氮含量(g/kg)'),
        ('基准信息', '碱解氮含量(mg/kg)'),
        ('基准信息', '有效磷含量(mg/kg)'),
        ('基准信息', '有效钾含量(mg/kg)'),
        ('播种信息', '种植方式'),
        ('播种信息', '育秧方式'),
        ('播种信息', '移栽叶龄'),
        ('播种信息', '播种深度(cm)'),
    }

    mapping_targets = set(PDF_DISPLAY_MAPPING_CONFIG.values())
    missing = rendered_contract_targets - mapping_targets
    assert not missing, f'Missing canonical mappings for rendered PDF fields: {sorted(missing)}'


def test_shared_pdf_display_debug_records_value_and_source():
    plan = _minimal_pdf_ready_plan()
    payload = {
        'decisionField': '一号田',
        'prevHarvestPeriod': '05/28',
        'plantingMethod': '机插',
        'soilAvailableP': 32,
    }

    inject_pdf_display_metadata(plan, payload)
    from pdf_display_contract import build_pdf_display_debug

    debug = build_pdf_display_debug(plan)
    from pdf_display_contract import build_pdf_display_debug_summary
    summary = build_pdf_display_debug_summary(debug)

    assert debug['基准信息.地块/田块名称']['value'] == '一号田'
    assert debug['基准信息.地块/田块名称']['source'] == 'frontend_canonical'
    assert debug['基准信息.前茬收获期(月/日)']['value'] == '05/28'
    assert debug['基准信息.前茬收获期(月/日)']['source'] == 'frontend_canonical'
    assert debug['播种信息.种植方式']['value'] == '机插'
    assert debug['播种信息.种植方式']['source'] == 'frontend_canonical'
    assert debug['基准信息.有效磷含量(mg/kg)']['value'] == 32
    assert debug['基准信息.有效磷含量(mg/kg)']['source'] == 'frontend_canonical'
    assert '基准信息.地块/田块名称' in summary['frontend_canonical_fields']
    assert summary['counts']['frontend_canonical'] >= 3


def test_prepare_pdf_plan_writes_pdf_display_debug_into_plan():
    import main as api_main

    plan = _minimal_pdf_ready_plan()
    payload = {
        'decisionField': '一号田',
        'prevHarvestPeriod': '05/28',
        'plantingMethod': '机插',
        'soilAvailableP': 32,
    }

    api_main._prepare_pdf_plan(plan, payload)

    debug = plan['pdf_display_debug']
    summary = plan['pdf_display_debug_summary']
    assert debug['基准信息.地块/田块名称']['value'] == '一号田'
    assert debug['基准信息.地块/田块名称']['source'] == 'frontend_canonical'
    assert debug['基准信息.前茬收获期(月/日)']['value'] == '05/28'
    assert debug['播种信息.种植方式']['value'] == '机插'
    assert debug['基准信息.有效磷含量(mg/kg)']['value'] == 32
    assert '基准信息.地块/田块名称' in summary['frontend_canonical_fields']


def test_async_pdf_save_task_writes_pdf_display_debug_into_saved_meta(monkeypatch):
    from pathlib import Path
    import main as api_main

    task_state = {}
    task_id = 'async_task_pdf_debug_case'
    report_uuid = 'd09b6g'
    report_prefix = '20260317_111500'
    report_id = f'{report_prefix}_{report_uuid}'
    project_base = Path(api_main.__file__).resolve().parent
    report_dir = project_base / 'resources' / 'output' / report_id
    pdf_path = report_dir / 'result_plan.pdf'
    meta_path = report_dir / 'result.json'

    monkeypatch.setattr(api_main, 'redis_client', object())
    monkeypatch.setattr(api_main, '_new_task_id', lambda: task_id)

    def fake_task_set(tid, patch):
        cur = task_state.get(tid, {}).copy()
        cur.update(patch)
        task_state[tid] = cur

    monkeypatch.setattr(api_main, '_task_set', fake_task_set)
    monkeypatch.setattr(api_main, '_task_get', lambda tid: task_state.get(tid))

    class _ImmediateThread:
        def __init__(self, *args, target=None, daemon=None, **kwargs):
            self._target = target if callable(target) else None
        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(api_main.threading, 'Thread', _ImmediateThread)

    class _FrozenNow:
        @staticmethod
        def now():
            class _Stamp:
                @staticmethod
                def strftime(fmt: str):
                    return report_prefix
                @staticmethod
                def isoformat(timespec: str = 'seconds'):
                    return f'{report_prefix[:4]}-{report_prefix[4:6]}-{report_prefix[6:8]}T11:15:00'
            return _Stamp()

    monkeypatch.setattr(api_main, 'datetime', _FrozenNow)
    monkeypatch.setattr(api_main.uuid, 'uuid4', lambda: type('_U', (), {'hex': report_uuid})())
    monkeypatch.setattr(api_main, 'generate_pdf_report', lambda plan, path, strict=False: Path(path).write_bytes(b'%PDF-1.4\n%fake\n'))

    payload = {
        'plan_json': _minimal_pdf_ready_plan(),
        'payload': {
            'decisionField': '一号田',
            'prevHarvestPeriod': '05/28',
            'plantingMethod': '机插',
            'latitude': '31.2',
            'longitude': '121.4',
            'targetYield': 900,
            'plantingVariety': '南粳46',
            'actualSowingDate': '2026-03-01',
        },
    }

    try:
        response = api_main.start_pdf_save_task(payload)
        assert response.status_code == 200

        meta = api_main.json.loads(meta_path.read_text(encoding='utf-8'))
        assert 'pdf_display_debug' in meta['plan']
        debug = meta['plan']['pdf_display_debug']
        summary = meta['plan']['pdf_display_debug_summary']
        assert debug['基准信息.地块/田块名称']['value'] == '一号田'
        assert debug['基准信息.前茬收获期(月/日)']['value'] == '05/28'
        assert debug['播种信息.种植方式']['value'] == '机插'
        assert '基准信息.地块/田块名称' in summary['frontend_canonical_fields']
        assert 'missing_fields' in summary
    finally:
        try:
            if pdf_path.exists():
                pdf_path.unlink()
            if meta_path.exists():
                meta_path.unlink()
            if report_dir.exists():
                report_dir.rmdir()
        except Exception:
            pass


def test_pdf_display_debug_covers_environment_and_fertilizer_detail_fields():
    from pdf_display_contract import build_pdf_display_debug, build_pdf_display_debug_summary

    plan = _minimal_pdf_ready_plan()
    plan['summary']['cumulative_gdd_all'] = 1688.4
    plan['tables']['水分管理'] = {'growth_stage_water': {'total_irrigation_mm': 42.5}}
    plan['tables']['肥料施用']['阶段拆分'] = {'N': {'基施': 60.0, '分蘖肥': 45.0, '穗肥': 30.0}}
    plan['recommendations']['fertilizer_strategy'] = {
        'soil_n_supply_estimate_kg_ha': 48.0,
        'N_base_kg_ha': 150.0,
        'message': '检测到应激风险，建议减氮。',
    }

    debug = build_pdf_display_debug(plan)
    summary = build_pdf_display_debug_summary(debug)

    assert debug['水分管理.全季灌溉需水合计(mm)']['value'] == 42.5
    assert debug['水分管理.全季灌溉需水合计(mm)']['source_path'] == 'tables.水分管理/growth_stage_water/total_irrigation_mm'
    assert debug['水分管理.总灌溉需水(mm)']['value'] == 42.5
    assert debug['气象摘要.估算积温GDD']['value'] == 1688.4
    assert debug['气象摘要.估算积温GDD']['source_path'] == 'summary.cumulative_gdd_all'
    assert debug['施肥策略.土壤供氮估算(kg/ha)']['value'] == 48.0
    assert debug['施肥策略.原始推荐N(kg/ha)']['value'] == 150.0
    assert debug['施肥策略.施肥调整建议']['value'] == '检测到应激风险，建议减氮。'
    assert debug['施肥策略.分期施氮计划']['value'] == {'基施': 60.0, '分蘖肥': 45.0, '穗肥': 30.0}
    assert any(item['field'] == '施肥策略.原始推荐N(kg/ha)' for item in summary['fallback_fields'])
    assert any(item['field'] == '气象摘要.估算积温GDD' for item in summary['fallback_fields'])
