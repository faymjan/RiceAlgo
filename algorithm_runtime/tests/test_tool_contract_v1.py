from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import jsonschema
import pytest

from algorithm_runtime.fertilizer_control import from_kg_per_mu, to_kg_per_mu
from algorithm_runtime.tool_contract_v1 import (
    ToolContractError,
    build_error,
    build_result_envelope,
    canonical_tool_id,
    get_manifest,
    list_tools,
    normalize_artifact,
    normalize_progress,
    normalize_request,
    normalize_status,
    request_fingerprint,
    with_tool_health,
    with_tool_manifest,
    with_tool_version,
)
from algorithm_runtime.tool_sdk_v1 import UnifiedToolClient, build_legacy_invocation


ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
FIXTURES = json.loads(
    (ROOT / "fixtures" / "tool_contract_v1" / "tool_fixtures.json").read_text(encoding="utf-8")
)


def _schema(name: str) -> dict:
    return json.loads((DOCS / name).read_text(encoding="utf-8"))


EXPECTED_TOOLS = {
    "cultivation",
    "phenology",
    "rgb_fertilization",
    "multispectral_fertilization",
    "satellite_fertilization",
}


def test_manifest_contract_covers_exactly_five_tools():
    manifests = list_tools(algorithm_commit="abc123")
    assert {item["tool_id"] for item in manifests} == EXPECTED_TOOLS
    required = {
        "tool_contract_version",
        "tool_id",
        "tool_name",
        "tool_version",
        "algorithm_version",
        "algorithm_commit",
        "tool_type",
        "capabilities",
        "input_assets",
        "parameter_schema",
        "output_artifacts",
        "execution",
        "resource",
        "scientific_governance",
        "owner_source",
    }
    for manifest in manifests:
        assert required <= set(manifest)
        assert manifest["tool_contract_version"] == "1"
        assert manifest["algorithm_commit"] == "abc123"


@pytest.mark.parametrize(
    ("alias", "canonical"),
    [
        ("rice_cultivation_plan", "cultivation"),
        ("rice-phenology", "phenology"),
        ("rgb_fertilizer_prescription", "rgb_fertilization"),
        ("m3m", "multispectral_fertilization"),
        ("satellite_fertilizer_prescription", "satellite_fertilization"),
    ],
)
def test_legacy_tool_ids_map_without_breaking(alias: str, canonical: str):
    assert canonical_tool_id(alias) == canonical
    assert get_manifest(alias)["tool_id"] == canonical


def test_scientific_governance_roles_are_preserved():
    assert get_manifest("cultivation")["scientific_governance"]["thesis_role"] == "EMPIRICAL_RULE_SYSTEM"
    assert get_manifest("phenology")["scientific_governance"]["thesis_role"] == "EXTERNAL_BLACK_BOX_TOOL"
    assert get_manifest("rgb")["scientific_governance"]["thesis_role"] == "LIMITED_EMPIRICAL_METHOD"
    assert get_manifest("m3m")["scientific_governance"]["thesis_role"] == "LIMITED_EMPIRICAL_METHOD"
    assert get_manifest("satellite")["scientific_governance"]["thesis_role"] == "ENGINEERING_TOOL_CASE"


def test_resource_contract_reuses_canonical_heavy_configuration():
    for tool_id in ("rgb_fertilization", "multispectral_fertilization", "satellite_fertilization"):
        resource = get_manifest(tool_id)["resource"]
        assert resource["resource_class"] == "HEAVY_RASTER"
        assert resource["recommended_memory"]["configuration"] == "SMART_RASTER_MEMORY_MIB"
        assert resource["temp_storage_configuration"] == "SMART_RASTER_TEMP_MIB"
        assert resource["concurrency_configuration"] == "SMART_HEAVY_CONCURRENCY"
        assert resource["swap_required"] is False


@pytest.mark.parametrize("tool_id", sorted(EXPECTED_TOOLS))
def test_minimal_and_representative_requests_normalize_and_validate(tool_id: str):
    for key in ("minimal_valid_request", "representative_request"):
        normalized = normalize_request(FIXTURES[tool_id][key])
        assert normalized["tool_id"] == tool_id
        assert normalized["execution"]["idempotency_key"]
        jsonschema.validate(normalized, _schema("UNIFIED_TOOL_REQUEST_SCHEMA_V1.json"))


@pytest.mark.parametrize("tool_id", sorted(EXPECTED_TOOLS))
def test_invalid_requests_fail_closed(tool_id: str):
    with pytest.raises(ToolContractError):
        normalize_request(FIXTURES[tool_id]["invalid_request"])


def test_request_fingerprint_is_deterministic_and_request_id_independent():
    a = normalize_request(FIXTURES["rgb_fertilization"]["representative_request"])
    b = dict(a)
    b["request_id"] = "different-request-id"
    assert request_fingerprint(a) == request_fingerprint(b)
    b["parameters"] = {**a["parameters"], "levels": 4}
    assert request_fingerprint(a) != request_fingerprint(b)


def test_missing_asset_id_still_produces_deterministic_identity():
    request = FIXTURES["rgb_fertilization"]["representative_request"]
    first = normalize_request(request)
    second = normalize_request(request)
    assert first["inputs"][0]["asset_id"] == second["inputs"][0]["asset_id"]
    assert first["execution"]["idempotency_key"] == second["execution"]["idempotency_key"]


def test_fingerprint_ignores_priority_but_uses_computation_identity():
    request = normalize_request(FIXTURES["rgb_fertilization"]["representative_request"])
    changed_priority = deepcopy(request)
    changed_priority["execution"]["priority"] = "HIGH"
    assert request_fingerprint(request) == request_fingerprint(changed_priority)


@pytest.mark.parametrize(
    ("legacy", "canonical"),
    [
        ("wait", "PENDING"),
        ("queued", "QUEUED"),
        ("process", "RUNNING"),
        ("finished", "SUCCEEDED"),
        ("success", "SUCCEEDED"),
        ("error", "FAILED"),
        ("cancelled", "CANCELLED"),
    ],
)
def test_task_lifecycle_status_mapping(legacy: str, canonical: str):
    assert normalize_status(legacy) == canonical


def test_progress_preserves_algorithm_stage_but_uses_public_stage():
    progress = normalize_progress({"status": "running", "progress": 42, "stage": "NDRE 计算"}, task_id="t1")
    assert progress["status"] == "RUNNING"
    assert progress["progress_percent"] == 42
    assert progress["current_stage"] == "COMPUTING"
    assert progress["algorithm_stage"] == "NDRE 计算"


@pytest.mark.parametrize("tool_id", sorted(EXPECTED_TOOLS))
def test_result_fixtures_build_canonical_envelopes(tool_id: str):
    fixture = FIXTURES[tool_id]["result_fixture"]
    result = build_result_envelope(
        tool_id=tool_id,
        task_id=f"task-{tool_id}",
        domain_result=fixture["domain_result"],
        summary=fixture["summary"],
        provenance={"algorithm_commit": "abc123", "parameter_snapshot": {}},
    )
    assert result["status"] == "SUCCEEDED"
    assert result["tool_id"] == tool_id
    assert set(("tool_version", "algorithm_commit", "parameter_snapshot", "input_checksum", "source_evidence_ids", "generated_at")) <= set(result["provenance"])
    jsonschema.validate(result, _schema("UNIFIED_TOOL_RESULT_SCHEMA_V1.json"))


def test_result_rejects_non_succeeded_state():
    with pytest.raises(ToolContractError):
        build_result_envelope(tool_id="rgb", task_id="t", status="FAILED", domain_result={})


def test_artifact_schema_and_local_path_boundary():
    artifact = normalize_artifact(
        {
            "type": "prescription_tif",
            "file_name": "rx.tif",
            "mime_type": "image/tiff",
            "public_download_path": "/api/artifacts/a1",
            "is_primary": True,
            "size_bytes": 100,
        },
        task_id="t1",
    )
    assert artifact["artifact_type"] == "PRESCRIPTION_GEOTIFF"
    assert artifact["role"] == "PRIMARY_RESULT"
    jsonschema.validate(artifact, _schema("UNIFIED_TOOL_ARTIFACT_SCHEMA_V1.json"))
    with pytest.raises(ToolContractError):
        normalize_artifact({"type": "report_pdf", "uri": r"C:\private\report.pdf"})


@pytest.mark.parametrize("tool_id", sorted(EXPECTED_TOOLS))
def test_error_fixtures_match_error_schema(tool_id: str):
    fixture = FIXTURES[tool_id]["error_fixture"]
    error = build_error(category=fixture["category"], message=fixture["message"])
    jsonschema.validate(error, _schema("UNIFIED_TOOL_ERROR_SCHEMA_V1.json"))


def test_resource_errors_require_change_instead_of_blind_retry():
    error = build_error(category="INSUFFICIENT_TEMP_STORAGE", message="insufficient")
    assert error["error"]["category"] == "TEMP_STORAGE_INSUFFICIENT"
    assert error["error"]["retryable"] is False
    assert error["error"]["retry_after_resource_change"] is True


def test_shared_unit_conversion_is_the_single_spatial_adapter():
    assert to_kg_per_mu(180, "KG_PER_HA") == pytest.approx(12)
    assert from_kg_per_mu(12, "KG_PER_HA") == pytest.approx(180)


@pytest.mark.parametrize(
    ("tool_id", "expected_path"),
    [
        ("cultivation", "/api/full-plan/pdf/save"),
        ("phenology", "/api/predict"),
        ("rgb_fertilization", "/api/start-prescription"),
        ("multispectral_fertilization", "/api/start-prescription"),
        ("satellite_fertilization", "/api/gen-rx-from-upload"),
    ],
)
def test_sdk_centralizes_legacy_submit_routes(tool_id: str, expected_path: str):
    invocation = build_legacy_invocation(FIXTURES[tool_id]["minimal_valid_request"])
    assert invocation.path == expected_path


def test_sdk_calls_the_manifest_declared_cancel_route():
    class CancelTransport:
        def __init__(self):
            self.calls = []

        def request(self, method, url, **_kwargs):
            self.calls.append((method, url))
            return _StubResponse({"code": 200, "data": {"task_id": "task-1", "cancel_requested": True}})

    transport = CancelTransport()
    client = UnifiedToolClient({"rgb": "http://canonical.invalid"}, transport=transport)
    response = client.cancel_task("rgb", "task-1")
    assert response["cancel_requested"] is True
    assert transport.calls == [("POST", "http://canonical.invalid/api/tasks/task-1/cancel")]


def test_sdk_calls_manifest_declared_generic_batch_routes():
    class BatchTransport:
        def __init__(self):
            self.calls = []

        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs.get("json")))
            if method == "POST" and url.endswith("/batches"):
                return _StubResponse({"code": 200, "data": {"batch_id": "batch-1", "accepted": True}})
            if url.endswith("/result"):
                return _StubResponse({"code": 200, "data": {"batch_id": "batch-1", "domain_result": {}}})
            if method == "POST":
                return _StubResponse({"code": 200, "data": {"batch_id": "batch-1", "cancel_requested": True}})
            return _StubResponse({"code": 200, "data": {"batch_id": "batch-1", "status": "RUNNING"}})

    transport = BatchTransport()
    client = UnifiedToolClient({"cultivation": "http://canonical.invalid"}, transport=transport)
    item_values = {
        "organic_matter_g_per_kg": 28.5, "total_n_g_per_kg": 1.8,
        "alkali_hydrolyzable_n_mg_per_kg": 121, "available_p_mg_per_kg": 24, "available_k_mg_per_kg": 110,
    }
    request = {
        "tool_id": "cultivation", "items": [{
            "item_id": "field-a", "field_context": {"field_id": "field-a"},
            "inputs": {"sampling_binding": {"external_dataset_id": "ds-a", "dataset_checksum": "sha256:a", "sampling_date": "2026-05-01", "points": [{"point_id": "point-a", "field_id": "field-a", "values": item_values}]}, "algorithm_input": {"externalSoil": {"organic_matter_g_per_kg": 28.5, "total_n_g_per_kg": 1.8}, "soilTest": {"alkali_hydrolyzable_n_mg_per_kg": 121, "available_p_mg_per_kg": 24, "available_k_mg_per_kg": 110}}},
            "parameters": {},
        }],
    }
    assert client.submit_batch(request)["batch_id"] == "batch-1"
    assert client.get_batch("cultivation", "batch-1")["status"] == "RUNNING"
    assert client.get_batch_result("cultivation", "batch-1")["batch_id"] == "batch-1"
    assert client.cancel_batch("cultivation", "batch-1")["cancel_requested"] is True
    assert [call[1] for call in transport.calls] == [
        "http://canonical.invalid/api/v1/tools/cultivation/batches",
        "http://canonical.invalid/api/v1/batches/batch-1",
        "http://canonical.invalid/api/v1/batches/batch-1/result",
        "http://canonical.invalid/api/v1/batches/batch-1/cancel",
    ]


class _StubResponse:
    is_success = True
    status_code = 200

    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class _StubTransport:
    def __init__(self, body):
        self.body = body

    def request(self, *_args, **_kwargs):
        return _StubResponse(self.body)


def test_sdk_fails_closed_when_async_submit_omits_task_id():
    client = UnifiedToolClient(
        {"cultivation": "http://canonical.invalid"},
        transport=_StubTransport({"code": 200, "data": {"status": "accepted"}}),
    )
    with pytest.raises(ToolContractError, match="缺少 task_id"):
        client.submit_task(FIXTURES["cultivation"]["minimal_valid_request"])


def test_sdk_wraps_real_sync_response_without_fake_confidence():
    client = UnifiedToolClient(
        {"phenology": "http://canonical.invalid"},
        transport=_StubTransport({"code": 200, "data": {"phenology_dates": {"heading": "2026-08-20"}}}),
    )
    submitted = client.submit_task(FIXTURES["phenology"]["minimal_valid_request"])
    result = client.get_result("phenology", submitted["task_id"])
    assert submitted["status"] == "SUCCEEDED"
    assert result["domain_result"]["phenology_dates"]["heading"] == "2026-08-20"
    assert "confidence" not in result["domain_result"]


def test_additive_manifest_version_health_helpers_preserve_legacy_fields():
    entrypoint = str(ROOT / "rgb_fertilizer" / "web_app.py")
    manifest = with_tool_manifest({"id": "legacy", "start_endpoint": "POST /old"}, "rgb", entrypoint)
    version = with_tool_version({"version": "legacy-version"}, "rgb", entrypoint)
    health = with_tool_health({"ok": True}, "rgb", entrypoint, ready=True, resource_ready=True)
    assert manifest["legacy_contract"]["id"] == "legacy"
    assert manifest["tool_id"] == "rgb_fertilization"
    assert version["tool_contract_version"] == "1"
    assert health["ok"] is True
    assert health["status"] == "READY"


def test_schema_documents_are_valid_json_schemas():
    for name in (
        "UNIFIED_TOOL_REQUEST_SCHEMA_V1.json",
        "UNIFIED_TOOL_RESULT_SCHEMA_V1.json",
        "UNIFIED_TOOL_ARTIFACT_SCHEMA_V1.json",
        "UNIFIED_TOOL_ERROR_SCHEMA_V1.json",
    ):
        jsonschema.Draft202012Validator.check_schema(_schema(name))
