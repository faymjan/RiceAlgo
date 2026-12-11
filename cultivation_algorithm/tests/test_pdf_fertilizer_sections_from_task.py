import json
from pathlib import Path

from generate_full_plan import execute_prescription_task
from report_pdf import build_pdf_context
from tests.fixtures import require_demo_payload


PLACEHOLDERS = {'—', '-', '_', '__', '___', None}


def test_execute_task_result_exposes_pdf_fertilizer_sections_without_placeholders():
    meta = execute_prescription_task(require_demo_payload())
    result = json.loads(Path(meta['result_file']).read_text(encoding='utf-8'))

    ctx = build_pdf_context(result, strict=True)
    sec5 = next(s for s in ctx['sections'] if s.get('title') == '五、肥料运筹')
    sec5_table = next(s for s in ctx['sections'] if s.get('title') == '施肥分期用量表（kg/ha + kg/亩）')

    rows5 = {r[0]: r[1] for r in sec5['rows']}
    for key in ['施肥比例说明', '养分利用率 (N/P/K)', '施用总量（kg/ha 与 kg/亩）', '分期用量-N (kg/ha, kg/亩)', '分期用量-P2O5 (kg/ha, kg/亩)', '分期用量-K2O (kg/ha, kg/亩)']:
        assert rows5[key] not in PLACEHOLDERS

    table_rows = sec5_table['table_rows']
    assert len(table_rows) >= 4
    for row in table_rows[1:4]:
        for cell in row:
            assert cell not in PLACEHOLDERS
