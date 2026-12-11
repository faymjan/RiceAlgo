from fastapi.testclient import TestClient

from artifact_paths import find_latest_task_artifact
from generate_full_plan import execute_prescription_task
from web_app import app


client = TestClient(app)


def test_download_route_resolves_numbered_and_compat_artifacts(tmp_path, monkeypatch):
    task_id = "prescription_test_artifacts"
    task_dir = tmp_path / task_id
    task_dir.mkdir(parents=True)

    (task_dir / "3_report.pdf").write_bytes(b"%PDF-1.4\n% numbered pdf\n")
    (task_dir / "rice_plan_result.json").write_text('{"ok": true}', encoding="utf-8")

    monkeypatch.setattr("web_app.OUTPUT_DIR", tmp_path)

    pdf_resp = client.get(f"/api/prescription/download/{task_id}/pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"].startswith("application/pdf")

    json_resp = client.get(f"/api/prescription/download/{task_id}/json")
    assert json_resp.status_code == 200
    assert json_resp.headers["content-type"].startswith("application/json")
    assert json_resp.json() == {"ok": True}


def test_last_plan_json_falls_back_to_latest_supported_json_name(tmp_path, monkeypatch):
    older_task = tmp_path / "prescription_old"
    older_task.mkdir(parents=True)
    (older_task / "rice_plan_result.json").write_text('{"task": "old"}', encoding="utf-8")

    newer_task = tmp_path / "prescription_new"
    newer_task.mkdir(parents=True)
    newer_json = newer_task / "2_result.json"
    newer_json.write_text('{"task": "new"}', encoding="utf-8")
    (tmp_path / "last_generated_path.txt").write_text(str(tmp_path / "missing.json"), encoding="utf-8")

    monkeypatch.setattr("web_app.OUTPUT_DIR", tmp_path)

    resolved = find_latest_task_artifact(tmp_path, "json")
    assert resolved == newer_json


def test_execute_prescription_task_returns_standardized_artifact_metadata(offline_weather_http):
    payload = {
        "location": "上海市",
        "latitude": 31.2304,
        "longitude": 121.4737,
        "plantingVariety": "南粳46",
        "targetYield": 900,
        "avgYield3Years": 700,
        "localMaxYield": 900,
        "growthDays": 160,
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "plantingSystem": "单季稻",
        "plantingMethod": "机插",
        "chlorineUtilization": 0.9,
        "phosphorusUtilization": 0.8,
        "potassiumUtilization": 0.7,
        "varietyParams": {"SP": 98.0, "GR": 90.0, "ER": 85.0, "GW": 25.0, "OPD": 12.5},
        "options": {"enable_diagnostics": True, "strict_weather": False},
        "nutrient_utilization_rates": {"N": 0.9, "P": 0.8, "K": 0.7},
    }

    meta = execute_prescription_task(payload)

    assert meta["status"] == "success"
    assert meta["input_file"] == meta["artifacts"]["input"]["path"]
    assert meta["result_file"] == meta["artifacts"]["json"]["path"]
    assert meta["pdf_file"] == meta["artifacts"]["pdf"]["path"]
    assert meta["artifacts"]["input"]["name"] == "1_input.json"
    assert meta["artifacts"]["json"]["name"] == "2_result.json"
    assert meta["artifacts"]["pdf"]["name"] == "3_report.pdf"
    assert any(str(p).endswith("rice_plan_result.json") for p in meta["artifacts"]["json"]["aliases"])
    assert any(str(p).endswith("报告.pdf") for p in meta["artifacts"]["pdf"]["aliases"])


def test_generate_endpoint_returns_http_500_with_json_body_on_internal_error(monkeypatch):
    def boom(_payload):
        raise RuntimeError("engine exploded")

    monkeypatch.setattr("web_app.execute_prescription_task", boom)

    resp = client.post("/api/prescription/generate", json={"targetYield": 900})

    assert resp.status_code == 500
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {
        "code": 500,
        "message": "系统内部推演错误: engine exploded",
        "data": None,
    }


def test_generate_report_endpoint_returns_http_500_with_json_body_on_internal_error(monkeypatch):
    def boom(_payload):
        raise RuntimeError("pdf chain exploded")

    monkeypatch.setattr("web_app.execute_prescription_task", boom)

    resp = client.post("/api/prescription/generate-report", json={"targetYield": 900})

    assert resp.status_code == 500
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {
        "code": 500,
        "message": "报告生成链路异常: pdf chain exploded",
        "data": None,
    }


def test_web_app_serves_double_api_direct_download_paths(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import web_app
    import main as api_main

    report_id = "web_app_direct_download_case"
    resources_dir = tmp_path / "resources" / "output"
    report_dir = resources_dir / report_id
    report_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = report_dir / "result_plan.pdf"
    json_path = report_dir / "result.json"
    pdf_path.write_bytes(b"%PDF-1.4\n%webapp\n")
    json_path.write_text('{"report_id":"web_app_direct_download_case"}', encoding="utf-8")

    original_main_file = api_main.__file__
    original_web_app_base = web_app.BASE_DIR
    try:
        fake_main_file = tmp_path / "main.py"
        fake_main_file.write_text("# test shim", encoding="utf-8")
        monkeypatch.setattr(api_main, "__file__", str(fake_main_file))
        monkeypatch.setattr(web_app, "BASE_DIR", tmp_path)

        client = TestClient(web_app.app)

        pdf_resp = client.get(f"/api/api/download/pdf/{report_id}")
        assert pdf_resp.status_code == 200, pdf_resp.text
        assert pdf_resp.headers["content-type"].startswith("application/pdf")
        assert pdf_resp.content.startswith(b"%PDF-1.4")

        json_resp = client.get(f"/api/api/download/json/{report_id}")
        assert json_resp.status_code == 200, json_resp.text
        assert json_resp.headers["content-type"].startswith("application/json")
        assert json_resp.json()["report_id"] == report_id
    finally:
        api_main.__file__ = original_main_file
        web_app.BASE_DIR = original_web_app_base
