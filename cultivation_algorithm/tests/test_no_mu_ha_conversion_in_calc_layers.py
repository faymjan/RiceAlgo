from __future__ import annotations

from pathlib import Path
import ast


def test_no_mu_ha_conversion_in_calc_layers():
    """硬闸门：计算层禁止 kg/亩 ↔ kg/ha 换算。

    说明：
    - 我们不禁止所有 "15" 出现（例如经验斜率 *15.0 是 agronomy 参数，不是单位换算）。
    - 这里仅拦截典型换算写法：
      - /15 或 / 15
      - *0.066666（≈ 1/15）
      - *0.015（kg/亩 -> t/ha）
    - 允许的换算位置：展示层（preview/PDF）、frontend_export、以及 external_data legacy 兼容。
    """

    root = Path(__file__).resolve().parent.parent

    # 计算层：必须禁止
    forbidden_files = [
        root / "calculations.py",
        root / "generate_full_plan.py",
    ]

    forbidden_snippets = [
        "/15",
        "/ 15",
        "*0.066666",
        "* 0.066666",
        "*0.015",
        "* 0.015",
    ]

    display_or_legacy_functions = {
        "calculations.py": {"legacy_calculate_sowing_rate", "calculate_sowing_rate"},
        "generate_full_plan.py": {
            "kg_ha_to_kg_mu",
            "compute_fertilizer_plan",
            "_apply_final_agronomic_output_rules",
            "_build_summary_block",
        },
    }

    for fp in forbidden_files:
        txt = fp.read_text(encoding="utf-8-sig")
        tree = ast.parse(txt)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name in display_or_legacy_functions.get(fp.name, set()):
                continue
            function_text = ast.get_source_segment(txt, node) or ""
            for snippet in forbidden_snippets:
                assert snippet not in function_text, (
                    f"{fp.name}:{node.name} 中出现禁止的单位换算片段: {snippet!r}"
                )
