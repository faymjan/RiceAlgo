from __future__ import annotations

import json
from pathlib import Path

PLACEHOLDERS = {"—", "_", "-", "__", "___"}


def _find_latest_plan_json() -> Path | None:
    base = Path(__file__).resolve().parent.parent
    out_dir = base / "output"
    last = out_dir / "last_generated_path.txt"

    if last.exists():
        try:
            p = Path(last.read_text(encoding="utf-8").strip())
            if not p.is_absolute():
                p = (base / p).resolve()
            if p.exists():
                return p
        except Exception:
            pass

    # Prefer newest result.json (used by scripts/smoke_pdf.py)
    cands = sorted(out_dir.glob("**/result.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if cands:
        return cands[0]

    # Fallback to legacy name
    cands = sorted(out_dir.glob("**/rice_plan_result.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0] if cands else None


def _is_placeholder(v: object) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip() in PLACEHOLDERS
    return False


def _scan(obj: object, path: str = "") -> list[tuple[str, object]]:
    issues: list[tuple[str, object]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p2 = f"{path}.{k}" if path else str(k)
            issues.extend(_scan(v, p2))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            issues.extend(_scan(v, f"{path}[{i}]"))
    else:
        if _is_placeholder(obj):
            issues.append((path, obj))
    return issues


def main() -> int:
    p = _find_latest_plan_json()
    print(f"plan_json={p}")
    if not p:
        print("No plan JSON found under output/**/rice_plan_result.json")
        return 2

    plan = json.loads(p.read_text(encoding="utf-8"))

    sections = {
        "summary": plan.get("summary", {}),
        "tables": plan.get("tables", {}),
        "frontend_report_v2": (plan.get("computed", {}) or {}).get("frontend_report_v2", {}),
    }

    focus_tokens = [
        # dates
        "date",
        "日期",
        "播种",
        "出苗",
        "移栽",
        # fertilizer / water / weather / yield
        "fert",
        "肥",
        "N",
        "P2O5",
        "K2O",
        "water",
        "灌溉",
        "weather",
        "气象",
        "cover",
        "产量",
        "yield",
        "stress",
    ]

    def focused(path: str) -> bool:
        return any(t.lower() in path.lower() for t in focus_tokens)

    for name, sec in sections.items():
        issues = _scan(sec, name)
        issues_f = [x for x in issues if focused(x[0])]
        print(f"{name}: placeholders_total={len(issues)} focused={len(issues_f)}")
        for path, val in issues_f[:200]:
            print(f"  {path}={val!r}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
