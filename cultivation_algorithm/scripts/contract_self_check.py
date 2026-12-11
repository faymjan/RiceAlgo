from __future__ import annotations

r"""字段契约自检

用途：在跑 strict / pytest 之前，先把关键稳定字段打印出来，并在缺失时直接 exit(2)。

严格字段：
- tables.播种信息.播田播种量_公斤每亩
- tables.肥料施用.totals_kg_mu / phase_split_kg_mu
- tables.气象数据.digest.rain_total_mm

运行方式（PowerShell）：
    python scripts\contract_self_check.py
"""

import json
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]

# 确保从 scripts/ 子目录运行时也能导入仓库根模块（如 generate_full_plan.py）
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _is_empty(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str) and v.strip() in {"", "—", "-", "N/A", "NA", "null", "none", "None"}:
        return True
    if isinstance(v, dict) and not v:
        return True
    if isinstance(v, list) and not v:
        return True
    return False


def deep_get(obj: Any, path: list[str], default: Any = None) -> Any:
    cur = obj
    for k in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    return default if _is_empty(cur) else cur


def _fmt(v: Any) -> str:
    try:
        return json.dumps(v, ensure_ascii=False)
    except Exception:
        return repr(v)


def main() -> int:
    candidates = [
        ROOT / "resources" / "data" / "request_demo.json",
        ROOT / "data" / "request_demo.json",
    ]
    data_path = next((path for path in candidates if path.exists()), None)
    if data_path is None:
        raise FileNotFoundError("request_demo.json not found in cultivation resources")
    payload = json.loads(data_path.read_text(encoding="utf-8"))

    from generate_full_plan import build_full_plan

    plan = build_full_plan(payload)

    # 1) 播种量（strict 契约 key）
    sr_mu = deep_get(plan, ["tables", "播种信息", "播田播种量_公斤每亩"], default=None)

    # 2) 雨量
    rain = deep_get(plan, ["tables", "气象数据", "digest", "rain_total_mm"], default=None)

    # 3) 肥料 kg/亩
    totals_mu = deep_get(plan, ["tables", "肥料施用", "totals_kg_mu"], default=None)
    split_mu = deep_get(plan, ["tables", "肥料施用", "phase_split_kg_mu"], default=None)

    print("=== 字段契约自检（strict 前）===")
    print(f"tables.播种信息.播田播种量_公斤每亩 = {_fmt(sr_mu)}")
    print(f"tables.气象数据.digest.rain_total_mm = {_fmt(rain)}")
    print(f"tables.肥料施用.totals_kg_mu = {_fmt(totals_mu)}")
    print(f"tables.肥料施用.phase_split_kg_mu = {_fmt(split_mu)}")

    missing: list[str] = []
    if _is_empty(sr_mu):
        missing.append("tables.播种信息.播田播种量_公斤每亩")
    if _is_empty(rain):
        missing.append("tables.气象数据.digest.rain_total_mm")

    # totals 必须 dict 且包含 N/P2O5/K2O
    if not isinstance(totals_mu, dict):
        missing.append("tables.肥料施用.totals_kg_mu")
    else:
        for k in ["N", "P2O5", "K2O"]:
            if _is_empty(totals_mu.get(k)):
                missing.append(f"tables.肥料施用.totals_kg_mu.{k}")

    # split 必须 dict 且包含 N/P2O5/K2O 且每个包含 基施/分蘖肥/穗肥
    if not isinstance(split_mu, dict):
        missing.append("tables.肥料施用.phase_split_kg_mu")
    else:
        for nutr in ["N", "P2O5", "K2O"]:
            by_stage = split_mu.get(nutr)
            if not isinstance(by_stage, dict):
                missing.append(f"tables.肥料施用.phase_split_kg_mu.{nutr}")
                continue
            for st in ["基施", "分蘖肥", "穗肥"]:
                if _is_empty(by_stage.get(st)):
                    missing.append(f"tables.肥料施用.phase_split_kg_mu.{nutr}.{st}")

    if missing:
        print("\n!!! 契约字段缺失（先修它们，再跑 pytest）:")
        for m in missing:
            print(" -", m)
        return 2

    print("\nOK：关键 strict 契约字段均已产出。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
