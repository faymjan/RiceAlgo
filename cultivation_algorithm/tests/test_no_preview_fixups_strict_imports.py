from __future__ import annotations

from pathlib import Path


def test_no_preview_fixups_strict_imports() -> None:
    """防分叉护栏：业务代码禁止依赖 preview_fixups_strict/preview_fixups。

    说明：preview_fixups_strict 与 preview_fixups 均为历史兼容薄转发（已迁移到 plan_normalization）。
    新代码/核心链路必须统一从 plan_normalization 导入 normalize_for_pdf(_strict)。

    允许：plan_normalization.py 注释中包含历史模块名。
    """

    root = Path(__file__).resolve().parent.parent

    bad = []
    for fp in root.rglob("*.py"):
        if fp.name == "plan_normalization.py":
            continue
        if fp.name == Path(__file__).name:
            continue
        txt = fp.read_text(encoding="utf-8")
        if "preview_fixups" in txt:
            bad.append(str(fp))

    assert not bad, "发现对 preview_fixups/preview_fixups_strict 的依赖，请统一改为 plan_normalization: \n" + "\n".join(bad)
