import json
from pathlib import Path

from generate_full_plan import execute_prescription_task
from report_pdf import build_pdf_context
from tests.fixtures import require_demo_payload


def test_execute_task_result_exposes_pdf_agronomic_keys_without_placeholders():
    meta = execute_prescription_task(require_demo_payload())
    result = json.loads(Path(meta['result_file']).read_text(encoding='utf-8'))

    ctx = build_pdf_context(result, strict=True)
    sec4 = next(s for s in ctx['sections'] if s.get('title') == '四、群体指标（苗数与LAI）')
    sec8 = next(s for s in ctx['sections'] if s.get('title') == '八、产量与构成')

    rows4 = {r[0]: r[1] for r in sec4['rows']}
    rows8 = {r[0]: r[1] for r in sec8['rows']}

    for key in ['基本苗数(株/㎡)', '目标有效穗数(穗/㎡)', 'LAI最大值', '各阶段LAI']:
        assert rows4[key] not in {'—', '-', '_', '__', '___'}

    for key in ['预测产量 (kg/亩)', '应激调整后产量 (kg/亩)', '有效穗数 (穗/㎡)', '每穗粒数 (粒/穗)', '结实率', '千粒重 (g)', '组成法预测产量 (kg/亩)']:
        assert rows8[key] not in {'—', '-', '_', '__', '___'}
