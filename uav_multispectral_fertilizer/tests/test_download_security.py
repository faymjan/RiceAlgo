import os
from pathlib import Path

from fastapi.testclient import TestClient

import web_app


def test_download_rejects_traversal(tmp_path, monkeypatch):
    # Point OUTPUT_BASE to a temp folder and create a file inside it
    base = tmp_path / "output"
    base.mkdir(parents=True, exist_ok=True)
    (base / "ok.txt").write_text("ok", encoding="utf-8")

    monkeypatch.setattr(web_app, "OUTPUT_BASE_STR", str(base))

    client = TestClient(web_app.app)

    # Allowed
    r = client.get("/download/ok.txt")
    assert r.status_code == 200
    assert r.text == "ok"

    # Some servers/framework layers normalize /../ away before it reaches the app
    # (returning a 404 at routing level). We accept either 403 or 404 here.
    r = client.get("/download/../ok.txt")
    assert r.status_code in (403, 404)

    # Encoded traversal is still a '..' segment after routing decode in starlette
    r = client.get("/download/%2e%2e/ok.txt")
    assert r.status_code in (403, 404)


def test_prescription_result_output_dir_is_relative(monkeypatch):
    # Ensure contract functions itself doesn't leak absolute output_dir
    result = {"output_dir": os.path.join(web_app.OUTPUT_BASE_STR, "task_1")}
    extra, groups, _ = web_app._collect_download_payload(result)

    assert extra["output_dir_abs"]
    assert extra["output_dir"] == extra["output_dir_rel"]
    # output_dir must be relative to OUTPUT_BASE (no drive letter, no leading slash)
    assert not Path(extra["output_dir"]).is_absolute()
    assert not extra["output_dir"].startswith("..")

    # download_groups.prescription_main 只包含稳定字段（上线要求）
    assert "tif_gq_rel" in groups["prescription_main"]
    assert "tif_gq_url" in groups["prescription_main"]
    assert "tif_10mb_rel" in groups["prescription_main"]
    assert "tif_10mb_url" in groups["prescription_main"]
    assert "n_tif_10mb_rel" in groups["prescription_main"]
    assert "n_tif_10mb_url" in groups["prescription_main"]
