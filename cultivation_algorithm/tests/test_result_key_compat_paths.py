import json
from pathlib import Path

from generate_full_plan import execute_prescription_task
from tests.fixtures import require_demo_payload


def test_result_uses_current_compatible_key_paths_for_yield_and_stress():
    meta = execute_prescription_task(require_demo_payload())
    result = json.loads(Path(meta['result_file']).read_text(encoding='utf-8'))

    summary = result.get('summary') or {}
    yd = summary.get('yield_derivation_detail') or {}
    diag = (result.get('diagnostics') or {}).get('stress_breakdown') or {}
    v2y = (((result.get('computed') or {}).get('frontend_report_v2') or {}).get('yield') or {})

    assert '组成法预测产量_kg每亩' in yd
    assert '环境应激因子' in yd
    assert 'stress_loss_percent' in diag
    assert 'stress_loss_percent' in v2y

    # Guard against stale direct-index assumptions that can surface as KeyError in ad-hoc scripts.
    assert '应激损失_百分比' not in yd
    assert '预测产量_组成法_kg每亩' not in summary
