import json
from pathlib import Path
import sys

# Ensure project root is on sys.path when running from scripts/
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from generate_full_plan import build_full_plan
from plan_normalization import normalize_for_pdf, normalize_for_pdf_strict


def main() -> int:
    base = ROOT
    raw = json.loads((base / 'data' / 'request_demo.json').read_text(encoding='utf-8'))

    plan = build_full_plan(raw)
    normalize_for_pdf(plan)

    computed_core = plan.get('computed_core') or {}
    tables = plan.get('tables') or {}

    print('original_input.varietyParams =', (plan.get('original_input') or {}).get('varietyParams'))
    print('computed_core.SR_kg_per_ha =', computed_core.get('SR_kg_per_ha'))
    print("tables['播种信息'] =", tables.get('播种信息'))

    try:
        normalize_for_pdf_strict(plan, payload=raw)
        print('strict ok')
        return 0
    except Exception as e:
        print('strict failed:', e)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
