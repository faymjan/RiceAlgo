from fastapi.testclient import TestClient
import time

import main


client = TestClient(main.app)


def test_batch_preflight_returns_all_invalid_fields_and_starts_no_child(monkeypatch):
    started = []
    monkeypatch.setattr(main, "_submit_batch_child", lambda item: started.append(item) or "unexpected")
    response = client.post(
        "/api/v1/tools/cultivation/batches",
        json={
            "tool_id": "cultivation",
            "items": [
                {"item_id": "missing-field", "field_context": {}, "inputs": {}, "parameters": {}},
                {"item_id": "missing-sample", "field_context": {"field_id": "field-2"}, "inputs": {"algorithm_input": {}}, "parameters": {}},
            ],
        },
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "BATCH_PREFLIGHT_FAILED"
    assert len(body["detail"]) >= 2
    assert started == []


def test_batch_routes_are_visible_without_removing_legacy_single_task_routes():
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/v1/tools/cultivation/batches" in paths
    assert "/api/v1/batches/{batch_id}/cancel" in paths
    assert "/api/full-plan/pdf/save" in paths
    manifest = client.get("/api/manifest").json()["data"]
    assert manifest["batch"]["supported"] is True
    assert manifest["batch"]["max_items"] == 100


def test_service_batch_reuses_child_task_store_and_returns_per_item_results(monkeypatch):
    monkeypatch.setattr(main, "redis_client", None)
    monkeypatch.setattr(main, "_local_task_store", {})
    monkeypatch.setattr(main, "_local_batch_store", {})
    monkeypatch.setattr(main, "_local_batch_fingerprints", {})
    started = []

    def submit_child(item):
        task_id = f"child-{item['item_id']}"
        started.append(item["item_id"])
        main._local_task_store[task_id] = {
            "status": "SUCCESS",
            "result": {"report_id": task_id, "json_result_url": f"/api/download/json/{task_id}", "pdf_download_url": f"/api/download/pdf/{task_id}"},
        }
        return task_id

    monkeypatch.setattr(main.cultivation_batch_runtime, "_submit_child", submit_child)
    values = {"organic_matter_g_per_kg": 28.5, "total_n_g_per_kg": 1.8, "alkali_hydrolyzable_n_mg_per_kg": 121, "available_p_mg_per_kg": 24, "available_k_mg_per_kg": 110}
    def item(name):
        return {"item_id": name, "field_context": {"field_id": name, "season_id": "2026-rice"}, "inputs": {"sampling_binding": {"external_dataset_id": f"ds-{name}", "dataset_checksum": f"sha256:{name}", "sampling_date": "2026-05-01", "points": [{"point_id": f"point-{name}", "field_id": name, "values": values}]}, "algorithm_input": {"externalSoil": {"organic_matter_g_per_kg": 28.5, "total_n_g_per_kg": 1.8}, "soilTest": {"alkali_hydrolyzable_n_mg_per_kg": 121, "available_p_mg_per_kg": 24, "available_k_mg_per_kg": 110}}}, "parameters": {"legacy_payload": {"targetYield": 900}}}

    submitted = client.post("/api/v1/tools/cultivation/batches", json={"tool_id": "cultivation", "items": [item("field-a"), item("field-b")]})
    assert submitted.status_code == 200
    batch_id = submitted.json()["data"]["batch_id"]
    for _ in range(100):
        result = client.get(f"/api/v1/batches/{batch_id}/result").json()["data"]
        if result["status"] == "SUCCEEDED":
            break
        time.sleep(0.01)
    assert started == ["field-a", "field-b"]
    fields = result["domain_result"]["field_results"]
    assert result["domain_result"]["batch_status"] == "SUCCEEDED"
    assert [field["field_id"] for field in fields] == ["field-a", "field-b"]
    assert all(len(field["artifacts"]) == 2 for field in fields)
    assert all(field["provenance"]["dataset_checksum"].startswith("sha256:") for field in fields)
