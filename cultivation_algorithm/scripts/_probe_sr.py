from __future__ import annotations

import json
from pathlib import Path


def main() -> int:
    base = Path(__file__).resolve().parents[1]
    raw = json.loads((base / 'data' / 'request_demo.json').read_text(encoding='utf-8'))

    print('[1] import modules')
    from generate_full_plan import build_full_plan
    from plan_normalization import normalize_for_pdf, normalize_for_pdf_strict
    from report_pdf import build_pdf_context

    print('[2] build_full_plan')
    plan = build_full_plan(raw)

    print('[3] tables.播种信息 after build:', plan.get('tables', {}).get('播种信息'))

    print('[4] normalize_for_pdf')
    normalize_for_pdf(plan)
    print('[5] tables.播种信息 after normalize_for_pdf:', plan.get('tables', {}).get('播种信息'))

    print('[6] normalize_for_pdf_strict')
    normalize_for_pdf_strict(plan, payload=raw)

    print('[7] build_pdf_context(strict=True)')
    ctx = build_pdf_context(plan, strict=True)

    sow = plan.get('tables', {}).get('播种信息') or {}
    print('[OK] sections:', len(ctx.get('sections', [])))
    print('[OK] SR keys:', list(sow.keys()))
    print('[OK] SR value 播田播种量_公斤每亩:', sow.get('播田播种量_公斤每亩'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
