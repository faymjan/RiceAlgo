from __future__ import annotations

import json
from pathlib import Path

import pytest

from generate_full_plan import build_full_plan
from plan_normalization import normalize_for_pdf_strict
from tests.fixtures import require_demo_payload


PLACEHOLDER_STRINGS = {"—", "_", "-", "__", "___"}


def _is_placeholder(v):
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip() in PLACEHOLDER_STRINGS
    return False


def _scan(obj, path=""):
    issues = []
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


def _resolve_demo_payload_path() -> Path:
    root = Path(__file__).resolve().parent.parent
    candidates = [
        root / "resources" / "data" / "request_demo.json",
        root / "resources" / "input" / "request_demo.json",
        root / "data" / "request_demo.json",
    ]
    demo = next((p for p in candidates if p.exists()), None)
    if demo is None:
        raise FileNotFoundError("request_demo.json not found in expected demo locations")
    return demo


@pytest.mark.parametrize("payload_file", [None])
def test_no_placeholders_in_normalized_plan(payload_file: str | None):
    payload_path = Path(payload_file) if payload_file else None
    payload = json.loads(payload_path.read_text(encoding="utf-8")) if payload_path else require_demo_payload()
    payload.setdefault("latitude", 31.2304)
    payload.setdefault("longitude", 121.4737)

    plan = build_full_plan(payload)
    normalize_for_pdf_strict(plan, payload=payload)

    # This is what preview + PDF consume.
    summary = plan.get("summary", {})
    tables = plan.get("tables", {})
    v2 = (plan.get("computed", {}) or {}).get("frontend_report_v2", {})

    issues = []
    issues.extend(_scan(summary, "summary"))
    issues.extend(_scan(tables, "tables"))
    issues.extend(_scan(v2, "computed.frontend_report_v2"))

    # If this fails, print first N issues to help quickly patch normalize_for_pdf().
    if issues:
        msg = "\n".join([f"{p}={v!r}" for p, v in issues[:50]])
        raise AssertionError(f"Found placeholders in normalized plan: {len(issues)}\n{msg}")
