import json
from pathlib import Path

from generate_full_plan import execute_prescription_task
from report_pdf import build_pdf_context
from tests.fixtures import require_demo_payload


PLACEHOLDERS = {'—', '-', '_', '__', '___', None}


def test_execute_task_result_exposes_pdf_core_sections_without_placeholders():
    meta = execute_prescription_task(require_demo_payload())
    result = json.loads(Path(meta['result_file']).read_text(encoding='utf-8'))

    ctx = build_pdf_context(result, strict=True)
    sec2 = next(s for s in ctx['sections'] if s.get('title') == '二、播栽方案')
    sec3 = next(s for s in ctx['sections'] if s.get('title') == '三、生育进程（物候期）')
    sec4 = next(s for s in ctx['sections'] if s.get('title') == '四、群体指标（苗数与LAI）')
    sec8 = next(s for s in ctx['sections'] if s.get('title') == '八、产量与构成')

    rows2 = {r[0]: r[1] for r in sec2['rows']}
    rows3 = {r[0]: r[1] for r in sec3['rows']}
    rows4 = {r[0]: r[1] for r in sec4['rows']}
    rows8 = {r[0]: r[1] for r in sec8['rows']}

    for key in ['品种名称', '播期 (月/日)', '栽插期 (月/日)', '播田播种量 (公斤/亩)']:
        assert rows2[key] not in PLACEHOLDERS

    for key in ['播种日期', '出苗日期', '移栽日期', '孕穗日期', '抽穗日期', '成熟日期']:
        assert rows3[key] not in PLACEHOLDERS

    for key in ['基本苗数(株/㎡)', '目标有效穗数(穗/㎡)', 'LAI最大值', '各阶段LAI']:
        assert rows4[key] not in PLACEHOLDERS

    for key in ['预测产量 (kg/亩)', '应激调整后产量 (kg/亩)', '有效穗数 (穗/㎡)', '每穗粒数 (粒/穗)', '结实率', '千粒重 (g)', '组成法预测产量 (kg/亩)']:
        assert rows8[key] not in PLACEHOLDERS
