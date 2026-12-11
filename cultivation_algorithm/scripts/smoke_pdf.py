from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

# Ensure repo root is importable when running as `python scripts/smoke_pdf.py`
import sys

_BASE = Path(__file__).resolve().parent.parent
if str(_BASE) not in sys.path:
    sys.path.insert(0, str(_BASE))

from generate_full_plan import build_full_plan
from plan_normalization import normalize_for_pdf_strict
from report_pdf import generate_pdf_report


def main() -> int:
    base = _BASE

    payload_path = base / "data" / "request_demo.json"
    payload = json.loads(payload_path.read_text(encoding="utf-8"))

    # PDF 严格模式：必须有经纬度
    payload.setdefault("latitude", 31.2304)
    payload.setdefault("longitude", 121.4737)

    plan = build_full_plan(payload)
    normalize_for_pdf_strict(plan, payload=payload)

    out_dir = base / "output"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Save both PDF and the exact plan JSON used to create it (for debugging & preview)
    ts_dir = out_dir / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    ts_dir.mkdir(parents=True, exist_ok=True)

    plan_json_path = ts_dir / "result.json"
    plan_json_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    # Keep a pointer to the latest generated plan JSON
    (out_dir / "last_generated_path.txt").write_text(str(plan_json_path), encoding="utf-8")

    pdf_path = out_dir / "_offline_smoke_latest.pdf"
    generate_pdf_report(plan, pdf_path)

    status = {
        "ok": pdf_path.exists(),
        "path": str(pdf_path),
        "size": pdf_path.stat().st_size if pdf_path.exists() else None,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }

    status_path = out_dir / "_smoke_status.json"
    status_path.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")

    # 尽量保证在“输出被吞”的环境下也能靠文件确认；仍然尝试打印
    print(json.dumps(status, ensure_ascii=False))
    return 0 if status.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
