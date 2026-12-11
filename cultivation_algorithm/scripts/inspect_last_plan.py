"""Inspect last generated plan JSON and print common computed metrics.

This helper is used to validate what the backend actually outputs so the preview page
can surface the most important computed values as summary cards.

Run (PowerShell):
  python scripts/inspect_last_plan.py
"""

from __future__ import annotations

import json
from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _load_last_plan() -> dict:
    root = _repo_root()
    last = root / "output" / "last_generated_path.txt"
    if not last.exists():
        raise SystemExit("output/last_generated_path.txt not found: generate a plan first")
    p = Path(last.read_text(encoding="utf-8").strip())
    if not p.is_absolute():
        p = (root / p).resolve()
    if not p.exists():
        raise SystemExit(f"plan json not found: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def _get_by_path(obj, path: str):
    cur = obj
    for part in path.split("."):
        if cur is None:
            return None
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def _first_present(obj, paths: list[str]):
    for path in paths:
        v = _get_by_path(obj, path)
        if v is not None:
            return path, v
    return None, None


def main() -> None:
    plan = _load_last_plan()

    candidates = [
        ["summary.灌溉需水_mm", "summary.irrigation_need_mm", "tables.水分.灌溉需水_mm", "computed_core.irrigation_need_mm"],
        ["summary.气候_平均气温_C"],
        ["summary.weather_digest"],
        ["summary.预测产量_kg每亩", "computed.frontend_report_v2.yield.predicted_kg_mu"],
        ["summary.预测产量_组成法_kg每亩", "summary.产量推导详情.组成法预测产量_kg每亩", "summary.yield_derivation_detail.组成法预测产量_kg每亩"],
        ["summary.应激调整后预测产量_kg每亩", "summary.predicted_yield_adjusted_kg_per_mu", "computed.frontend_report_v2.yield.adjusted_kg_mu"],
        ["computed_core.stress_loss_percent", "diagnostics.stress_breakdown.stress_loss_percent", "computed.frontend_report_v2.yield.stress_loss_percent"],
        ["summary.yield_derivation_detail.环境应激因子", "summary.产量推导详情.环境应激因子"],
        ["recommendations.fertilizer_plan.总量"],
        ["recommendations.fertilizer_plan.比例"],
        ["recommendations.fertilizer_plan.N_P_K_比"],
    ]

    print("=== last plan common fields ===")
    for path_group in candidates:
        path, v = _first_present(plan, path_group)
        if path is not None:
            print(f"{path}: {v}")

    print("\n=== top-level keys ===")
    for k in sorted(plan.keys()):
        print(k)

    print("\n=== key hints ===")
    summary = plan.get("summary") or {}
    tables = plan.get("tables") or {}
    print("summary.yield_derivation_detail keys:", list((summary.get("yield_derivation_detail") or {}).keys()))
    print("tables keys:", list(tables.keys()))
    print("tables.群体指标 keys:", list((tables.get("群体指标") or {}).keys()))


if __name__ == "__main__":
    main()

