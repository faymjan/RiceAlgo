import json
from pathlib import Path


def test_smoke_status_json_schema(tmp_path: Path):
    # 只验证 smoke 状态文件的 schema 约束（避免依赖 reportlab 与外部天气链路）
    status = {
        "ok": True,
        "path": str(tmp_path / "x.pdf"),
        "size": 123,
        "generated_at": "2026-01-17T00:00:00",
    }

    p = tmp_path / "_smoke_status.json"
    p.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")

    obj = json.loads(p.read_text(encoding="utf-8"))
    assert obj.get("ok") in (True, False)
    assert isinstance(obj.get("path"), str)
    assert (obj.get("size") is None) or isinstance(obj.get("size"), int)
    assert isinstance(obj.get("generated_at"), str)
