import json
from pathlib import Path

from generate_full_plan import execute_prescription_task
from report_pdf import build_pdf_context
from tests.fixtures import require_demo_payload


PLACEHOLDERS = {'—', '-', '_', '__', '___', None}
EXPECTED_SECTION_TITLES = {
    '施肥比例说明（置顶）',
    '一、基础信息',
    '二、播栽方案',
    '三、生育进程（物候期）',
    '四、群体指标（苗数与LAI）',
    '五、肥料运筹',
    '施肥分期用量表（kg/ha + kg/亩）',
    '六、水分管理与环境指标',
    '七、气象摘要',
    '八、产量与构成',
    '九、施肥策略明细',
    '十、水分管理明细',
    '十一、环境指标',
}
ALLOWED_SYNTHETIC_ROWS = {
    ('十、水分管理明细', '逐日水分计算(前8天)'): {
        '(系统摘要) 逐日水分明细未提供，已使用阶段汇总计算。',
        '本报告使用阶段汇总模式，如需逐日明细请开启 strict_weather 并提供 externalWeather.daily（覆盖全生育期）。',
    },
}


def _assert_not_placeholder(value, *, section_title: str, row_label: str):
    if value in PLACEHOLDERS:
        raise AssertionError(f'Placeholder leaked into {section_title}.{row_label}: {value!r}')


def test_execute_task_result_pdf_all_sections_contract_is_placeholder_free():
    meta = execute_prescription_task(require_demo_payload())
    result = json.loads(Path(meta['result_file']).read_text(encoding='utf-8'))

    ctx = build_pdf_context(result, strict=True)
    sections = ctx['sections']
    titles = {sec.get('title') for sec in sections}
    assert EXPECTED_SECTION_TITLES.issubset(titles)

    for sec in sections:
        title = sec.get('title') or ''
        rows = sec.get('rows')
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, list) or len(row) < 2:
                    continue
                label, value = row[0], row[1]
                allowed = ALLOWED_SYNTHETIC_ROWS.get((title, label))
                if allowed is not None:
                    if isinstance(allowed, set) and value in allowed:
                        continue
                    if value == allowed:
                        continue
                _assert_not_placeholder(value, section_title=title, row_label=str(label))

        table_rows = sec.get('table_rows')
        if isinstance(table_rows, list):
            for ridx, row in enumerate(table_rows):
                if not isinstance(row, list):
                    continue
                for cidx, cell in enumerate(row):
                    _assert_not_placeholder(cell, section_title=title, row_label=f'table[{ridx}][{cidx}]')
