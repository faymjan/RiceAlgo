import json
from pathlib import Path

from generate_full_plan import build_full_plan
from plan_normalization import normalize_for_pdf_strict
from tests.fixtures import require_demo_payload


def test_pdf_strict_accepts_n_applied_final_aliases():
    """防回归：strict PDF 归一化不应只依赖旧字段 recommended_N_final_kg_ha。

    当前权威变量是 generate_full_plan.build_full_plan() 写入的：
    - recommendations.fertilizer_strategy.N_applied_final_kg_ha
    - summary.总氮施用量_kg每公顷

    strict 需要能用这些别名推导 applied N，否则会导致 /full-plan/pdf 422。
    """

    payload = require_demo_payload()
    plan = build_full_plan(payload)

    # 不应抛异常
    normalize_for_pdf_strict(plan, payload=payload)

    fs = ((plan.get("recommendations") or {}).get("fertilizer_strategy") or {})
    assert "N_applied_final_kg_ha" in fs
    assert fs["N_applied_final_kg_ha"] is not None

