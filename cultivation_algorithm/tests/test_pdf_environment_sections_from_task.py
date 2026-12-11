import json
from pathlib import Path

from generate_full_plan import execute_prescription_task
from report_pdf import build_pdf_context
from tests.fixtures import require_demo_payload


PLACEHOLDERS = {'—', '-', '_', '__', '___', None}


def test_execute_task_result_exposes_pdf_environment_sections_without_placeholders():
    meta = execute_prescription_task(require_demo_payload())
    result = json.loads(Path(meta['result_file']).read_text(encoding='utf-8'))

    ctx = build_pdf_context(result, strict=True)
    sec6 = next(s for s in ctx['sections'] if s.get('title') == '六、水分管理与环境指标')
    sec9 = next(s for s in ctx['sections'] if s.get('title') == '九、施肥策略明细')
    sec10 = next(s for s in ctx['sections'] if s.get('title') == '十、水分管理明细')
    sec11 = next(s for s in ctx['sections'] if s.get('title') == '十一、环境指标')

    rows6 = {r[0]: r[1] for r in sec6['rows']}
    rows9 = {r[0]: r[1] for r in sec9['rows']}
    rows10 = {r[0]: r[1] for r in sec10['rows']}
    rows11 = {r[0]: r[1] for r in sec11['rows']}

    for key in ['总水量 (降雨+灌溉, mm)', '用水效率 WUE (kg粮/mm·ha)']:
        assert rows6[key] not in PLACEHOLDERS

    for key in ['土壤供氮估算 (kg/ha)', '原始推荐N (kg/ha)', '最终用于施肥计划的总N (kg/ha)', '施肥调整建议', '分期施氮计划']:
        assert rows9[key] not in PLACEHOLDERS

    for key in ['总降雨 (mm)', '总水量 (mm)', 'WUE (kg粮/mm·ha)', '逐日水分计算(前8天)']:
        assert rows10[key] not in PLACEHOLDERS

    for key in ['N2O-N 排放 (kg/ha)', 'N2O 排放 (kg/ha)']:
        assert rows11[key] not in PLACEHOLDERS
