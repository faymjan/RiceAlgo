from __future__ import annotations

from typing import Any

PDF_DISPLAY_MAPPING_CONFIG: dict[str, tuple[str, str]] = {
    # --- 基础场地与前茬 ---
    'decisionField': ('基准信息', '地块/田块名称'),
    'location': ('基准信息', '地点(区县/乡镇)'),
    'weatherStartYear': ('基准信息', '年型'),
    'prevCrop': ('基准信息', '前茬作物'),
    'prevHarvestPeriod': ('基准信息', '前茬收获期(月/日)'),

    # --- 土壤养分数据 ---
    'soilOrganicMatter': ('基准信息', '有机质含量(g/kg)'),
    'soilTotalN': ('基准信息', '全氮含量(g/kg)'),
    'soilAlkaliN': ('基准信息', '碱解氮含量(mg/kg)'),
    'soilAvailableP': ('基准信息', '有效磷含量(mg/kg)'),
    'soilAvailableK': ('基准信息', '有效钾含量(mg/kg)'),

    # --- 播栽与农事补充 ---
    'plantingMethod': ('播种信息', '种植方式'),
    'breedingMethod': ('播种信息', '育秧方式'),
    'transplantLeafAge': ('播种信息', '移栽叶龄'),
    'sowingDepth': ('播种信息', '播种深度(cm)'),
    'strawReturn': ('基准信息', '秸秆还田比例'),
    'organicFertilizerType': ('基准信息', '有机肥方案'),
}

PDF_DISPLAY_READ_ALIASES: dict[tuple[str, str], list[str]] = {
    ('基准信息', '决策地点'): ['决策地点', 'location', '地点(区县/乡镇)'],
    ('基准信息', '地块/田块名称'): ['地块/田块名称', '决策田块'],
    ('基准信息', '地点(区县/乡镇)'): ['地点(区县/乡镇)', '地点'],
    ('基准信息', '前茬收获期(月/日)'): ['前茬收获期(月/日)', '前茬收获期'],
    ('基准信息', '前茬作物'): ['前茬作物'],
    ('基准信息', '有机质含量(g/kg)'): ['有机质含量(g/kg)', 'organic_matter_g_per_kg', '有机质_g_per_kg'],
    ('基准信息', '全氮含量(g/kg)'): ['全氮含量(g/kg)', 'total_n_g_per_kg', '全氮含量_g_per_kg'],
    ('基准信息', '碱解氮含量(mg/kg)'): ['碱解氮含量(mg/kg)'],
    ('基准信息', '有效磷含量(mg/kg)'): ['有效磷含量(mg/kg)'],
    ('基准信息', '有效钾含量(mg/kg)'): ['有效钾含量(mg/kg)'],
    ('播种信息', '种植方式'): ['种植方式', 'plantingMethod'],
    ('播种信息', '育秧方式'): ['育秧方式', 'breedingMethod'],
    ('播种信息', '移栽叶龄'): ['移栽叶龄', 'transplantLeafAge'],
    ('播种信息', '播种深度(cm)'): ['播种深度(cm)', 'sowingDepth'],
}

PDF_DISPLAY_DEBUG_FIELDS: dict[str, dict[str, Any]] = {
    '基准信息.地块/田块名称': {'table': '基准信息', 'canonical_key': '地块/田块名称', 'source_type': 'table'},
    '基准信息.地点(区县/乡镇)': {'table': '基准信息', 'canonical_key': '地点(区县/乡镇)', 'source_type': 'table'},
    '基准信息.年型': {'table': '基准信息', 'canonical_key': '年型', 'source_type': 'table', 'fallbacks': [('summary', ['年型'])]},
    '基准信息.前茬收获期(月/日)': {'table': '基准信息', 'canonical_key': '前茬收获期(月/日)', 'source_type': 'table'},
    '基准信息.前茬作物': {'table': '基准信息', 'canonical_key': '前茬作物', 'source_type': 'table'},
    '基准信息.有机质含量(g/kg)': {'table': '基准信息', 'canonical_key': '有机质含量(g/kg)', 'source_type': 'table'},
    '基准信息.全氮含量(g/kg)': {'table': '基准信息', 'canonical_key': '全氮含量(g/kg)', 'source_type': 'table'},
    '基准信息.碱解氮含量(mg/kg)': {'table': '基准信息', 'canonical_key': '碱解氮含量(mg/kg)', 'source_type': 'table', 'fallbacks': [('soil_test', ['alkali_hydrolyzable_n_mg_per_kg'])]},
    '基准信息.有效磷含量(mg/kg)': {'table': '基准信息', 'canonical_key': '有效磷含量(mg/kg)', 'source_type': 'table', 'fallbacks': [('soil_test', ['available_p_mg_per_kg'])]},
    '基准信息.有效钾含量(mg/kg)': {'table': '基准信息', 'canonical_key': '有效钾含量(mg/kg)', 'source_type': 'table', 'fallbacks': [('soil_test', ['available_k_mg_per_kg'])]},
    '播种信息.种植方式': {'table': '播种信息', 'canonical_key': '种植方式', 'source_type': 'table'},
    '播种信息.育秧方式': {'table': '播种信息', 'canonical_key': '育秧方式', 'source_type': 'table'},
    '播种信息.移栽叶龄': {'table': '播种信息', 'canonical_key': '移栽叶龄', 'source_type': 'table'},
    '播种信息.播种深度(cm)': {'table': '播种信息', 'canonical_key': '播种深度(cm)', 'source_type': 'table'},
    '播种信息.播期': {'table': '播种信息', 'canonical_key': '播种期', 'source_type': 'direct', 'aliases': ['播种期'], 'fallbacks': [('summary', ['播种期'])]},
    '水分管理.全季灌溉需水合计(mm)': {
        'source_type': 'multi_path',
        'paths': [
            ('tables', ['水分管理', 'growth_stage_water', 'total_irrigation_mm']),
            ('summary', ['灌溉需水_mm']),
        ],
    },
    '气象摘要.估算积温GDD': {
        'source_type': 'multi_path',
        'paths': [
            ('tables', ['气象数据', '估算积温_GDD']),
            ('tables', ['气象数据', 'GDD']),
            ('summary', ['cumulative_gdd_all']),
            ('summary', ['GDD']),
        ],
    },
    '施肥策略.土壤供氮估算(kg/ha)': {
        'source_type': 'multi_path',
        'paths': [
            ('recommendations', ['fertilizer_strategy', 'soil_n_supply_estimate']),
            ('recommendations', ['fertilizer_strategy', 'soil_n_supply_estimate_kg_ha']),
            ('summary', ['soil_N_supply_kg_ha']),
            ('summary', ['soil_n_supply_estimate_kg_ha']),
        ],
    },
    '施肥策略.原始推荐N(kg/ha)': {
        'source_type': 'multi_path',
        'paths': [
            ('recommendations', ['fertilizer_strategy', 'original_recommended_N']),
            ('recommendations', ['fertilizer_strategy', 'N_base_kg_ha']),
        ],
    },
    '施肥策略.施肥调整建议': {
        'source_type': 'multi_path',
        'paths': [
            ('recommendations', ['fertilizer_strategy', 'fertilizer_adjustment_recommendation']),
            ('recommendations', ['fertilizer_strategy', 'message']),
        ],
    },
    '施肥策略.分期施氮计划': {
        'source_type': 'multi_path',
        'paths': [
            ('recommendations', ['fertilizer_strategy', 'stage_n_schedule']),
            ('tables', ['肥料施用', '阶段拆分', 'N']),
        ],
    },
    '水分管理.总灌溉需水(mm)': {
        'source_type': 'multi_path',
        'paths': [
            ('tables', ['水分管理', 'growth_stage_water', 'total_irrigation_mm']),
            ('summary', ['灌溉需水_mm']),
            ('computed_core', ['water_management', 'growth_stage_water', 'total_irrigation_mm']),
        ],
    },
}


def inject_pdf_display_metadata(plan: dict, payload: dict) -> None:
    if not isinstance(plan, dict) or not isinstance(payload, dict):
        return

    tables = plan.setdefault('tables', {})
    if not isinstance(tables, dict):
        tables = {}
        plan['tables'] = tables

    for json_key, (table_name, cn_key) in PDF_DISPLAY_MAPPING_CONFIG.items():
        val = payload.get(json_key)
        if val is not None and val != '':
            target_table = tables.setdefault(table_name, {})
            if isinstance(target_table, dict):
                target_table[cn_key] = val


def get_pdf_display_value(table: dict[str, Any], table_name: str, canonical_key: str) -> Any:
    if not isinstance(table, dict):
        return None
    aliases = PDF_DISPLAY_READ_ALIASES.get((table_name, canonical_key), [canonical_key])
    for key in aliases:
        val = table.get(key)
        if val is not None and val != '':
            return val
    return None


def _deep_get_dict_value(obj: dict[str, Any], path: list[str]) -> Any:
    cur: Any = obj
    for key in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def build_pdf_display_debug(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if not isinstance(plan, dict):
        return {}

    tables = plan.get('tables') if isinstance(plan.get('tables'), dict) else {}
    summary = plan.get('summary') if isinstance(plan.get('summary'), dict) else {}
    soil_test = plan.get('soil_test') if isinstance(plan.get('soil_test'), dict) else {}
    recommendations = plan.get('recommendations') if isinstance(plan.get('recommendations'), dict) else {}
    computed_core = plan.get('computed_core') if isinstance(plan.get('computed_core'), dict) else {}

    containers = {
        'tables': tables,
        'summary': summary,
        'soil_test': soil_test,
        'recommendations': recommendations,
        'computed_core': computed_core,
    }

    debug: dict[str, dict[str, Any]] = {}
    for label, spec in PDF_DISPLAY_DEBUG_FIELDS.items():
        table_name = spec.get('table')
        canonical_key = spec.get('canonical_key')
        source_type = spec.get('source_type', 'table')
        value = None
        source = 'missing'
        source_path = None

        if source_type == 'table' and isinstance(table_name, str) and isinstance(canonical_key, str):
            table = tables.get(table_name) if isinstance(tables, dict) else None
            aliases = PDF_DISPLAY_READ_ALIASES.get((table_name, canonical_key), [canonical_key])
            if isinstance(table, dict):
                for key in aliases:
                    if table.get(key) is not None and table.get(key) != '':
                        value = table.get(key)
                        source = 'frontend_canonical' if key == canonical_key else 'legacy_fallback'
                        source_path = f'tables.{table_name}.{key}'
                        break
        elif source_type == 'direct' and isinstance(table_name, str):
            table = tables.get(table_name) if isinstance(tables, dict) else None
            aliases = spec.get('aliases') or []
            if isinstance(table, dict):
                for key in aliases:
                    if table.get(key) is not None and table.get(key) != '':
                        value = table.get(key)
                        source = 'table_direct'
                        source_path = f'tables.{table_name}.{key}'
                        break
        elif source_type == 'multi_path':
            for container_name, path in spec.get('paths', []):
                container = containers.get(container_name)
                if not isinstance(container, dict):
                    continue
                found = _deep_get_dict_value(container, path)
                if found is not None and found != '':
                    value = found
                    source = container_name
                    source_path = f"{container_name}.{'/'.join(path)}"
                    break

        if value is None:
            for fallback_source, path in spec.get('fallbacks', []):
                container = summary if fallback_source == 'summary' else soil_test if fallback_source == 'soil_test' else None
                if not isinstance(container, dict):
                    continue
                fallback_value = _deep_get_dict_value(container, path)
                if fallback_value is not None and fallback_value != '':
                    value = fallback_value
                    source = fallback_source
                    source_path = f"{fallback_source}.{'/'.join(path)}"
                    break

        debug[label] = {
            'value': value,
            'source': source,
            'source_path': source_path,
        }
    return debug


def build_pdf_display_debug_summary(debug: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(debug, dict):
        return {
            'counts': {'frontend_canonical': 0, 'fallback_used': 0, 'missing': 0},
            'frontend_canonical_fields': [],
            'fallback_fields': [],
            'missing_fields': [],
        }

    frontend_canonical_fields: list[str] = []
    fallback_fields: list[dict[str, Any]] = []
    missing_fields: list[str] = []

    for label, item in debug.items():
        if not isinstance(item, dict):
            missing_fields.append(label)
            continue
        source = item.get('source')
        source_path = item.get('source_path')
        if source == 'frontend_canonical':
            frontend_canonical_fields.append(label)
        elif source in {'legacy_fallback', 'summary', 'soil_test', 'table_direct', 'tables', 'recommendations', 'computed_core'}:
            fallback_fields.append({'field': label, 'source': source, 'source_path': source_path})
        else:
            missing_fields.append(label)

    return {
        'counts': {
            'frontend_canonical': len(frontend_canonical_fields),
            'fallback_used': len(fallback_fields),
            'missing': len(missing_fields),
        },
        'frontend_canonical_fields': frontend_canonical_fields,
        'fallback_fields': fallback_fields,
        'missing_fields': missing_fields,
    }
