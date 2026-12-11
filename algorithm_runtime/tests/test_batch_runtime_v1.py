from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import time

import jsonschema
import pytest

from algorithm_runtime.batch_runtime_v1 import BatchRuntimeV1
from algorithm_runtime.tool_contract_v1 import ToolContractError, get_manifest, normalize_batch_request


def _item(index: int, *, point_id: str | None = None) -> dict:
    field_id = f"field-{index}"
    values = {
        "organic_matter_g_per_kg": 28.5,
        "total_n_g_per_kg": 1.8,
        "alkali_hydrolyzable_n_mg_per_kg": 121.0,
        "available_p_mg_per_kg": 24.0,
        "available_k_mg_per_kg": 110.0,
    }
    return {
        "item_id": f"item-{index}",
        "field_context": {"field_id": field_id, "season_id": "2026-rice"},
        "inputs": {
            "sampling_binding": {
                "external_dataset_id": f"dataset-{index}",
                "dataset_checksum": f"sha256:dataset-{index}",
                "sampling_date": "2026-05-01",
                "points": [{"point_id": point_id or f"point-{index}", "field_id": field_id, "values": values}],
            },
            "algorithm_input": {
                "externalSoil": {"organic_matter_g_per_kg": 28.5, "total_n_g_per_kg": 1.8},
                "soilTest": {
                    "alkali_hydrolyzable_n_mg_per_kg": 121.0,
                    "available_p_mg_per_kg": 24.0,
                    "available_k_mg_per_kg": 110.0,
                },
            },
        },
        "parameters": {"legacy_payload": {"targetYield": 900}},
    }


def _request(count: int = 2) -> dict:
    return {"batch_request_id": "batch-request", "tool_id": "cultivation", "context": {"farm_id": "farm-1", "season_id": "2026-rice"}, "items": [_item(i) for i in range(count)], "execution": {"batch_item_concurrency": 1}, "client_metadata": {"caller": "contract-test"}}


class _MemoryRuntime:
    def __init__(self, *, failing_fields: set[str] | None = None, running: bool = False):
        self.records = {}
        self.fingerprints = {}
        self.children = {}
        self.started = []
        self.failing_fields = failing_fields or set()
        self.running = running
        self.runtime = BatchRuntimeV1(
            get_record=lambda key: deepcopy(self.records.get(key)),
            set_record=lambda key, value: self.records.__setitem__(key, deepcopy(value)),
            get_fingerprint=lambda key: self.fingerprints.get(key),
            set_fingerprint=lambda key, value: self.fingerprints.__setitem__(key, value),
            submit_child=self.submit,
            get_child=self.get_child,
            get_child_result=self.get_result,
            cancel_child=self.cancel_child,
            default_artifacts=lambda task_id, result: [{"artifact_id": f"{task_id}:json", "reference": result.get("json_result_url")}],
            algorithm_commit=lambda: "test-commit",
            poll_seconds=0.01,
        )

    def submit(self, item):
        task_id = f"task-{item['item_id']}"
        self.started.append(item["item_id"])
        status = "RUNNING" if self.running else ("FAILED" if item["field_context"]["field_id"] in self.failing_fields else "SUCCEEDED")
        self.children[task_id] = {"status": status, "error_code": "TASK_CRASHED", "error": "forced failure"}
        return task_id

    def get_child(self, task_id):
        return self.children[task_id]

    def get_result(self, task_id):
        return {"report_id": task_id, "json_result_url": f"/json/{task_id}", "pdf_download_url": f"/pdf/{task_id}"}

    def cancel_child(self, task_id):
        self.children[task_id]["status"] = "CANCELLED"
        return {"cancel_requested": True}


def _wait(runtime: _MemoryRuntime, batch_id: str) -> dict:
    for _ in range(200):
        batch = runtime.runtime.get(batch_id)
        if batch and batch["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return batch
        time.sleep(0.01)
    raise AssertionError("batch did not finish")


def test_manifest_declares_cultivation_batch_limits_and_routes():
    manifest = get_manifest("cultivation")
    assert {"single_task", "cancel", "batch"} <= set(manifest["capabilities"])
    assert manifest["batch"]["max_items"] == 100
    assert manifest["batch"]["default_concurrency"] == 1
    assert manifest["batch"]["max_concurrency"] == 1


def test_batch_request_schema_is_valid_and_accepts_normalized_contract():
    schema_path = Path(__file__).resolve().parents[2] / "docs" / "UNIFIED_TOOL_BATCH_REQUEST_SCHEMA_V1.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(normalize_batch_request(_request(2)), schema)


@pytest.mark.parametrize("count", [1, 2, 10, 100])
def test_batch_normalizer_accepts_supported_sizes(count):
    normalized = normalize_batch_request(_request(count))
    assert len(normalized["items"]) == count


def test_batch_normalizer_rejects_more_than_hard_limit():
    with pytest.raises(ToolContractError) as exc_info:
        normalize_batch_request(_request(101))
    assert exc_info.value.detail["code"] == "BATCH_TOO_LARGE"


def test_invalid_item_returns_all_reasons_and_starts_zero_children():
    request = _request(2)
    request["items"][0]["inputs"]["sampling_binding"]["points"] = []
    request["items"][1]["field_context"] = {}
    runtime = _MemoryRuntime()
    with pytest.raises(ToolContractError) as exc_info:
        runtime.runtime.submit(request)
    detail = exc_info.value.detail
    assert detail["child_task_started_count"] == 0
    assert len(detail["invalid_items"]) >= 2
    assert runtime.started == []


def test_cross_item_point_reuse_is_rejected_without_merging_or_leakage():
    request = _request(2)
    request["items"][1]["inputs"]["sampling_binding"]["points"][0]["point_id"] = "point-0"
    with pytest.raises(ToolContractError, match="preflight"):
        normalize_batch_request(request)


def test_missing_explicit_algorithm_soil_is_preflight_failure_not_default_fallback():
    request = _request(1)
    request["items"][0]["inputs"]["algorithm_input"] = {"externalSoil": {}, "soilTest": {}}
    runtime = _MemoryRuntime()
    with pytest.raises(ToolContractError) as exc_info:
        runtime.runtime.submit(request)
    assert any("禁止默认土壤值" in issue["message"] for issue in exc_info.value.detail["invalid_items"])
    assert runtime.started == []


def test_per_item_execution_result_artifacts_and_provenance_are_independent():
    runtime = _MemoryRuntime()
    submitted = runtime.runtime.submit(_request(2))
    batch = _wait(runtime, submitted["batch_id"])
    assert batch["batch_status"] == "SUCCEEDED"
    assert [item["status"] for item in batch["items"]] == ["SUCCEEDED", "SUCCEEDED"]
    assert {item["provenance"]["field_id"] for item in batch["items"]} == {"field-0", "field-1"}
    assert all(len(item["artifacts"]) == 1 for item in batch["items"])
    assert all(item["provenance"]["sampling_point_ids"] == [f"point-{index}"] for index, item in enumerate(batch["items"]))


def test_partial_failure_is_domain_status_not_new_top_level_lifecycle():
    runtime = _MemoryRuntime(failing_fields={"field-1"})
    submitted = runtime.runtime.submit(_request(2))
    batch = _wait(runtime, submitted["batch_id"])
    assert batch["status"] == "SUCCEEDED"
    assert batch["batch_status"] == "PARTIAL_FAILED"
    assert [item["status"] for item in batch["items"]] == ["SUCCEEDED", "FAILED"]


def test_cancel_is_idempotent_and_prevents_not_started_children():
    runtime = _MemoryRuntime(running=True)
    submitted = runtime.runtime.submit(_request(2))
    for _ in range(100):
        if runtime.started:
            break
        time.sleep(0.01)
    first = runtime.runtime.cancel(submitted["batch_id"])
    second = runtime.runtime.cancel(submitted["batch_id"])
    batch = _wait(runtime, submitted["batch_id"])
    assert first["cancel_requested"] is True
    assert second["cancel_requested"] is True
    assert batch["batch_status"] in {"CANCELLED", "PARTIAL_FAILED"}
    assert all(item["status"] == "CANCELLED" for item in batch["items"])
    runtime.running = False
    next_request = _request(1)
    next_request["items"][0]["inputs"]["sampling_binding"]["dataset_checksum"] = "sha256:new-dataset"
    next_request["items"][0]["inputs"]["sampling_binding"]["points"][0]["point_id"] = "point-new"
    next_batch = _wait(runtime, runtime.runtime.submit(next_request)["batch_id"])
    assert next_batch["batch_status"] == "SUCCEEDED"
