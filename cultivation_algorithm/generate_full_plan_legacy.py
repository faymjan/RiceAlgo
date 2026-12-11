"""兼容层：保留历史 save_plan()/main() 行为。

说明：
- 近期对 generate_full_plan.py 做了生成层字段契约增强（播种量/肥料kg亩/雨量digest）。
- tests 有的会直接 `from generate_full_plan import save_plan`。
- 为降低改动风险，这里把落盘/PDF 生成的 CLI 行为集中在一个文件里，然后在 generate_full_plan.py 里薄封装导出。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def _copy_task_outputs_to_legacy_dir(task_meta: dict[str, Any], out_dir: str | Path) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    run_dir = out_dir / ts
    run_dir.mkdir(parents=True, exist_ok=True)

    result_src = Path(task_meta['result_file'])
    pdf_src = Path(task_meta['pdf_file'])
    input_src = Path(task_meta['input_file'])

    out_json = run_dir / 'result.json'
    out_json.write_text(result_src.read_text(encoding='utf-8'), encoding='utf-8')
    (run_dir / 'rice_plan_result.json').write_text(result_src.read_text(encoding='utf-8'), encoding='utf-8')

    if input_src.exists():
        (run_dir / 'input.json').write_text(input_src.read_text(encoding='utf-8'), encoding='utf-8')
    if pdf_src.exists():
        (run_dir / '报告.pdf').write_bytes(pdf_src.read_bytes())

    sidecar = out_dir / 'last_generated_path.txt'
    sidecar.write_text(str(out_json.resolve()), encoding='utf-8')
    return out_json


def _execute_and_copy_legacy_outputs(payload: dict[str, Any], out_dir: str | Path) -> Path:
    from generate_full_plan import execute_prescription_task

    task_meta = execute_prescription_task(payload)
    return _copy_task_outputs_to_legacy_dir(task_meta, out_dir)


def save_plan(plan: dict, out_dir: str | Path) -> Path:
    """兼容旧接口：内部统一复用 execute_prescription_task，再映射回历史输出结构。"""
    original_input = plan.get('original_input') if isinstance(plan, dict) and isinstance(plan.get('original_input'), dict) else None
    if not isinstance(original_input, dict):
        raise ValueError('save_plan 需要 plan.original_input 才能复用 execute_prescription_task')

    return _execute_and_copy_legacy_outputs(original_input, out_dir)


def _default_demo_payload() -> dict[str, Any]:
    return {
        "location": "上海市",
        "latitude": 31.2304,
        "longitude": 121.4737,
        "avgYield3Years": 700,
        "localMaxYield": 900,
        "growthDays": 160,
        "plantingSystem": "单季稻",
        "plantingMethod": "机插",
        "plantingVariety": "南粳46",
        "targetYield": 900,
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "varietyParams": {
            "SP": 98.0,
            "GR": 90.0,
            "ER": 85.0,
            "GW": 25.0,
            "OPD": 12.5,
        },
        "options": {
            "enable_diagnostics": True,
            "strict_weather": True,
            "fertilizer_ratios": {
                "strict": False,
                "npk_ratio": {"N": 1, "P2O5": 0.45, "K2O": 0.8},
                "phase_ratio": {"基施": 0.4, "分蘖肥": 0.35, "穗肥": 0.25},
            },
        },
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    base_dir = Path(__file__).resolve().parent
    default_input_candidates = [
        base_dir / 'resources' / 'data' / 'request_demo.json',
        base_dir / 'data' / 'request_demo.json',
    ]

    p = argparse.ArgumentParser()
    p.add_argument('--output', default=str(base_dir / 'output'))
    p.add_argument('--input', default=str(default_input_candidates[0]))
    args = p.parse_args(argv)

    in_path = Path(args.input)
    raw_input: dict[str, Any]
    if in_path.exists():
        raw_input = json.loads(in_path.read_text(encoding='utf-8'))
    else:
        fallback_path = next((p for p in default_input_candidates if p.exists()), None)
        if fallback_path is not None:
            raw_input = json.loads(fallback_path.read_text(encoding='utf-8'))
        else:
            raw_input = _default_demo_payload()

    try:
        out_json = _execute_and_copy_legacy_outputs(raw_input, args.output)
    except Exception as e:
        print(f"生成失败: {e}")
        return 2
    print(f"已生成方案: {out_json.resolve()}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
