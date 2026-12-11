# -*- coding: utf-8 -*-
r"""稳定打印 strict 契约字段（避免 PowerShell + python -c 的中文转义/编码坑）。

运行：
    python -u scripts\\_dbg_dump_contract.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def deep_get(obj: Any, path: list[str], default: Any = None) -> Any:
    cur = obj
    for k in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    return default if cur is None else cur


def main() -> int:
    payload_path = ROOT / "data" / "request_demo.json"
    payload = json.loads(payload_path.read_text(encoding="utf-8")) if payload_path.exists() else {}

    from generate_full_plan import build_full_plan

    plan = build_full_plan(payload)

    print("=== contract dump ===")
    print("plan type:", type(plan))

    print("播种量(kg/亩):", deep_get(plan, ["tables", "播种信息", "播田播种量_公斤每亩"]))
    print("播种期:", deep_get(plan, ["tables", "播种信息", "播种期"]))
    print("品种名称:", deep_get(plan, ["tables", "播种信息", "品种名称"]))

    print("rain_total_mm:", deep_get(plan, ["tables", "气象数据", "digest", "rain_total_mm"]))

    print("totals_kg_mu:", deep_get(plan, ["tables", "肥料施用", "totals_kg_mu"]))
    print("phase_split_kg_mu:", deep_get(plan, ["tables", "肥料施用", "phase_split_kg_mu"]))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
