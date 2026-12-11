"""Build and validate the public Canonical Algorithm Platform OpenAPI document."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any, Iterable, Mapping


TOOL_IDS = [
    "cultivation",
    "phenology",
    "rgb_fertilization",
    "multispectral_fertilization",
    "satellite_fertilization",
]

PUBLIC_PATHS = {
    "/health",
    "/ready",
    "/version",
    "/algorithms",
    "/algorithms/{algorithm_key}",
    "/algorithms/satellite_fertilization/provider-health",
    "/algorithms/{algorithm_key}/jobs",
    "/jobs/{job_id}",
    "/jobs/{job_id}/result",
    "/jobs/{job_id}/cancel",
    "/algorithms/{algorithm_key}/batches",
    "/batches/{batch_id}",
    "/batches/{batch_id}/result",
    "/batches/{batch_id}/cancel",
    "/artifacts/{artifact_id}",
    "/metrics",
}

PUBLIC_UNAUTHENTICATED = {"/health", "/ready", "/version"}


def _schemas() -> dict[str, Any]:
    asset = {
        "type": "object",
        "additionalProperties": False,
        "required": ["asset_id", "asset_type"],
        "properties": {
            "asset_id": {"type": "string", "minLength": 1},
            "asset_type": {
                "type": "string",
                "enum": [
                    "UAV_RGB_ORTHOMOSAIC",
                    "UAV_MULTISPECTRAL_ORTHOMOSAIC",
                    "SATELLITE_SCENE",
                    "FIELD_BOUNDARY",
                    "STRUCTURED_AGRONOMIC_INPUT",
                ],
            },
            "reference": {
                "type": ["string", "null"],
                "description": "asset://, s3:// or https:// reference; client-local paths are rejected",
            },
            "uri": {"type": ["string", "null"]},
            "object_ref": {"type": ["string", "null"]},
            "sha256": {"type": ["string", "null"], "pattern": "^[0-9a-fA-F]{64}$"},
            "checksum": {"type": ["string", "null"], "pattern": "^[0-9a-fA-F]{64}$"},
            "size_bytes": {"type": ["integer", "null"], "minimum": 1},
            "content_type": {"type": ["string", "null"]},
            "crs": {"type": ["string", "null"]},
            "bounds": {"type": ["array", "object", "null"]},
            "resolution": {"type": ["number", "array", "null"]},
            "bands": {"type": ["array", "object", "null"]},
            "nodata": {"type": ["number", "string", "null"]},
            "acquired_at": {"type": ["string", "null"], "format": "date-time"},
            "source": {"type": ["string", "object", "null"]},
            "provenance": {"type": ["object", "null"]},
        },
    }
    provenance = {
        "type": "object",
        "required": [
            "algorithm_key",
            "tool_id",
            "service_id",
            "git_repository",
            "git_commit",
            "algorithm_manifest_fingerprint",
            "tool_contract_version",
            "platform_release",
            "input_provenance",
            "parameter_snapshot",
            "parameter_hash",
            "output_provenance",
        ],
        "properties": {
            "algorithm_key": {"type": "string", "enum": TOOL_IDS},
            "tool_id": {"type": "string", "enum": TOOL_IDS},
            "service_id": {"type": "string"},
            "origin_type": {"enum": ["CANONICAL_INTERNAL", "EXTERNAL_BLACKBOX"]},
            "git_repository": {"type": "string"},
            "git_commit": {"type": "string", "minLength": 7},
            "algorithm_version": {"type": "string"},
            "algorithm_manifest_fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "tool_contract_version": {"const": "1"},
            "platform_release": {"type": "string"},
            "gateway_image_digest": {"type": ["string", "null"]},
            "runtime_image_digest": {"type": ["string", "null"]},
            "input_provenance": {"type": "array", "items": {"type": "object"}},
            "parameter_snapshot": {"type": "object"},
            "parameter_hash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "output_provenance": {"type": "array", "items": {"type": "object"}},
            "completed_at": {"type": ["string", "null"], "format": "date-time"},
        },
        "additionalProperties": True,
    }
    artifact = {
        "type": "object",
        "required": [
            "artifact_id", "artifact_type", "role", "validity", "size_bytes",
            "checksum", "content_type", "object_ref", "reference", "created_at",
            "expires_at", "retention_class", "provenance",
        ],
        "properties": {
            "artifact_id": {"type": "string"},
            "artifact_type": {"type": "string"},
            "role": {"type": "string"},
            "validity": {"const": "VALID"},
            "name": {"type": "string"},
            "size_bytes": {"type": "integer", "minimum": 0},
            "checksum": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "content_type": {"type": "string"},
            "object_ref": {"type": "string", "pattern": "^artifact:"},
            "reference": {"type": "string", "pattern": "^/artifacts/"},
            "created_at": {"type": "string", "format": "date-time"},
            "expires_at": {"type": "string", "format": "date-time"},
            "retention_class": {"enum": ["TEMP", "CACHE", "RESULT", "EVIDENCE"]},
            "provenance": {"type": "object"},
        },
        "additionalProperties": True,
    }
    error = {
        "type": "object",
        "required": ["category", "message", "retryable"],
        "properties": {
            "category": {
                "enum": [
                    "INVALID_INPUT", "UNSUPPORTED_INPUT", "MISSING_REQUIRED_PARAMETER",
                    "SCIENTIFIC_PRECONDITION_FAILED", "RESOURCE_LIMIT",
                    "TEMP_STORAGE_INSUFFICIENT", "MEMORY_LIMIT", "WORKER_UNAVAILABLE",
                    "TIMEOUT", "CANCELLED", "INTERNAL_ERROR",
                ]
            },
            "code": {"type": ["string", "null"]},
            "message": {"type": "string"},
            "detail": {"type": "object"},
            "retryable": {"type": "boolean"},
            "request_id": {"type": ["string", "null"]},
        },
        "additionalProperties": True,
    }
    platform_record = {
        "type": "object",
        "required": [
            "algorithm_key", "status", "stage", "created_at", "progress",
            "error", "result_ref", "provenance", "consumer_id", "request_id", "trace_id",
        ],
        "oneOf": [{"required": ["job_id"]}, {"required": ["batch_id"]}],
        "properties": {
            "job_id": {"type": "string"},
            "batch_id": {"type": "string"},
            "algorithm_key": {"type": "string", "enum": TOOL_IDS},
            "status": {"enum": ["PENDING", "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]},
            "stage": {"type": ["string", "null"]},
            "created_at": {"type": "string", "format": "date-time"},
            "started_at": {"type": ["string", "null"], "format": "date-time"},
            "finished_at": {"type": ["string", "null"], "format": "date-time"},
            "progress": {"type": "number", "minimum": 0, "maximum": 100},
            "error": {"oneOf": [{"$ref": "#/components/schemas/Error"}, {"type": "null"}]},
            "result_ref": {"type": ["string", "null"]},
            "provenance": {"$ref": "#/components/schemas/Provenance"},
            "consumer_id": {"enum": ["SMART_RICE", "RICE_AGENT"]},
            "request_id": {"type": "string"},
            "trace_id": {"type": "string"},
        },
        "additionalProperties": False,
    }
    schemas = {
        "Asset": asset,
        "ToolRequestV1": {
            "type": "object",
            "properties": {
                "tool_contract_version": {"const": "1"},
                "request_id": {"type": "string"},
                "tool_id": {"type": "string", "enum": TOOL_IDS},
                "context": {"type": "object"},
                "inputs": {"type": "array", "items": {"$ref": "#/components/schemas/Asset"}},
                "parameters": {"type": "object"},
                "execution": {
                    "type": "object",
                    "properties": {
                        "mode": {"enum": ["SYNC", "ASYNC"]},
                        "priority": {"enum": ["LOW", "NORMAL", "HIGH"]},
                        "resource_profile": {"type": "string"},
                        "idempotency_key": {"type": "string", "minLength": 1},
                    },
                    "additionalProperties": False,
                },
                "client_metadata": {"type": "object"},
            },
            "additionalProperties": False,
        },
        "BatchRequestV1": {
            "type": "object",
            "required": ["items"],
            "properties": {
                "tool_contract_version": {"const": "1"},
                "batch_request_id": {"type": "string"},
                "tool_id": {"const": "cultivation"},
                "context": {"type": "object"},
                "items": {"type": "array", "minItems": 1, "maxItems": 100, "items": {"type": "object"}},
                "execution": {
                    "type": "object",
                    "required": ["idempotency_key"],
                    "properties": {
                        "batch_item_concurrency": {"type": "integer", "minimum": 1, "maximum": 1},
                        "idempotency_key": {"type": "string", "minLength": 1},
                    },
                },
                "client_metadata": {"type": "object"},
            },
            "additionalProperties": False,
        },
        "Provenance": provenance,
        "Artifact": artifact,
        "Error": error,
        "ErrorResponse": {
            "type": "object",
            "required": ["detail"],
            "properties": {"detail": {"oneOf": [{"$ref": "#/components/schemas/Error"}, {"type": "object"}]}},
        },
        "PlatformRecord": platform_record,
        "PlatformResult": {
            "type": "object",
            "required": ["tool_contract_version", "task_id", "tool_id", "status", "artifacts", "provenance"],
            "properties": {
                "tool_contract_version": {"const": "1"},
                "result_id": {"type": "string"},
                "task_id": {"type": "string"},
                "algorithm_key": {"type": "string", "enum": TOOL_IDS},
                "tool_id": {"type": "string", "enum": TOOL_IDS},
                "status": {"const": "SUCCEEDED"},
                "summary": {"type": "object"},
                "metrics": {"type": "object"},
                "artifacts": {"type": "array", "items": {"$ref": "#/components/schemas/Artifact"}},
                "provenance": {"$ref": "#/components/schemas/Provenance"},
                "warnings": {"type": "array", "items": {"type": "object"}},
                "scientific_context": {"type": "object"},
                "created_at": {"type": "string", "format": "date-time"},
                "domain_result": {"type": "object"},
            },
            "additionalProperties": True,
        },
        "ResultResponse": {
            "type": "object",
            "required": ["status", "result"],
            "oneOf": [{"required": ["job_id"]}, {"required": ["batch_id"]}],
            "properties": {
                "job_id": {"type": "string"},
                "batch_id": {"type": "string"},
                "status": {"enum": ["PENDING", "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]},
                "result": {
                    "oneOf": [
                        {"$ref": "#/components/schemas/PlatformResult"},
                        {"$ref": "#/components/schemas/Error"},
                        {"type": "null"},
                    ]
                },
            },
        },
        "CancelResponse": {
            "type": "object",
            "required": ["accepted"],
            "properties": {
                "accepted": {"type": "boolean"},
                "job": {"$ref": "#/components/schemas/PlatformRecord"},
                "batch": {"$ref": "#/components/schemas/PlatformRecord"},
            },
        },
        "Health": {
            "type": "object",
            "required": ["status", "service"],
            "properties": {"status": {"const": "UP"}, "service": {"type": "string"}},
        },
        "Readiness": {
            "type": "object",
            "required": ["status", "checks"],
            "properties": {"status": {"enum": ["READY", "NOT_READY"]}, "checks": {"type": "object"}},
        },
        "Version": {
            "type": "object",
            "required": [
                "platform_release", "git_repository", "git_commit", "gateway_image_digest",
                "service_image_digests", "tool_contract_version", "services",
            ],
            "properties": {
                "platform_release": {"type": "string"},
                "git_repository": {"type": "string"},
                "git_commit": {"type": "string"},
                "gateway_image_digest": {"type": ["string", "null"]},
                "service_image_digests": {
                    "type": "object",
                    "additionalProperties": {"type": ["string", "null"]},
                },
                "tool_contract_version": {"const": "1"},
                "services": {"type": "array", "items": {"type": "object"}},
            },
        },
        "AlgorithmManifest": {"type": "object", "required": ["tool_id", "algorithm_version", "tool_contract_version"]},
        "AlgorithmCatalog": {
            "type": "object",
            "required": ["tool_contract_version", "algorithms", "total"],
            "properties": {
                "tool_contract_version": {"const": "1"},
                "algorithms": {"type": "array", "items": {"$ref": "#/components/schemas/AlgorithmManifest"}},
                "total": {"type": "integer", "minimum": 0},
            },
        },
        "ProviderHealth": {"type": "object", "required": ["provider_status", "cached_computation_ready", "required_for_cached_computation"]},
    }
    return schemas


def _json_response(schema_name: str, description: str = "Successful response") -> dict[str, Any]:
    return {
        "description": description,
        "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{schema_name}"}}},
    }


def _body(schema_name: str) -> dict[str, Any]:
    return {
        "required": True,
        "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{schema_name}"}}},
    }


def _operation(document: dict[str, Any], path: str, method: str) -> dict[str, Any]:
    return document["paths"][path][method]


def build_platform_openapi(app: Any) -> dict[str, Any]:
    document = deepcopy(app.openapi())
    document["info"] = {
        "title": "Rice Canonical Algorithm Platform API",
        "version": "1.0.0",
        "description": "Stable service-to-service API shared by Smart Rice and Rice Agent. Scientific semantics reuse Unified Tool Contract V1.",
    }
    document["paths"] = {path: document["paths"][path] for path in sorted(PUBLIC_PATHS)}
    components = document.setdefault("components", {})
    components["schemas"] = _schemas()
    components["securitySchemes"] = {
        "ConsumerIdentity": {"type": "apiKey", "in": "header", "name": "X-Consumer-ID"},
        "ServiceApiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"},
    }
    components["parameters"] = {
        "RequestId": {"name": "X-Request-ID", "in": "header", "required": False, "schema": {"type": "string"}},
        "TraceId": {"name": "X-Trace-ID", "in": "header", "required": False, "schema": {"type": "string"}},
    }

    for path, path_item in document["paths"].items():
        for method, operation in path_item.items():
            if method not in {"get", "post"}:
                continue
            operation.pop("security", None)
            if path in PUBLIC_UNAUTHENTICATED:
                operation["security"] = []
            else:
                operation["security"] = [{"ConsumerIdentity": [], "ServiceApiKey": []}]
                existing = [
                    parameter
                    for parameter in operation.get("parameters", [])
                    if not (
                        isinstance(parameter, Mapping)
                        and parameter.get("in") == "header"
                        and str(parameter.get("name") or "").lower()
                        in {"x-consumer-id", "x-api-key", "x-request-id", "x-trace-id"}
                    )
                ]
                existing.extend([
                    {"$ref": "#/components/parameters/RequestId"},
                    {"$ref": "#/components/parameters/TraceId"},
                ])
                operation["parameters"] = existing
            operation["responses"] = {}
            if path not in PUBLIC_UNAUTHENTICATED:
                operation["responses"].update({
                    "401": _json_response("ErrorResponse", "Invalid service identity"),
                    "422": _json_response("ErrorResponse", "Request does not satisfy Unified Tool Contract V1"),
                    "503": _json_response("ErrorResponse", "Required platform dependency is unavailable"),
                })

    _operation(document, "/health", "get")["responses"] = {"200": _json_response("Health")}
    _operation(document, "/ready", "get")["responses"] = {
        "200": _json_response("Readiness"), "503": _json_response("Readiness", "Platform is not ready")
    }
    _operation(document, "/version", "get")["responses"] = {"200": _json_response("Version")}
    _operation(document, "/algorithms", "get")["responses"].update({"200": _json_response("AlgorithmCatalog")})
    _operation(document, "/algorithms/{algorithm_key}", "get")["responses"].update({
        "200": _json_response("AlgorithmManifest"), "404": _json_response("ErrorResponse", "Unknown algorithm")
    })
    provider = _operation(document, "/algorithms/satellite_fertilization/provider-health", "get")
    provider["responses"].update({
        "200": _json_response("ProviderHealth"),
        "503": _json_response("ProviderHealth", "Provider is unavailable; cached computation remains independent"),
    })

    submit_job = _operation(document, "/algorithms/{algorithm_key}/jobs", "post")
    submit_job["requestBody"] = _body("ToolRequestV1")
    submit_job["responses"].update({
        "200": _json_response("PlatformRecord", "Idempotent replay"),
        "202": _json_response("PlatformRecord", "Job accepted"),
        "409": _json_response("ErrorResponse", "Idempotency conflict"),
    })
    _operation(document, "/jobs/{job_id}", "get")["responses"].update({
        "200": _json_response("PlatformRecord"), "404": _json_response("ErrorResponse", "Job not found")
    })
    _operation(document, "/jobs/{job_id}/result", "get")["responses"].update({
        "200": _json_response("ResultResponse"),
        "202": _json_response("ResultResponse", "Job is not terminal"),
        "404": _json_response("ErrorResponse", "Job not found"),
    })
    _operation(document, "/jobs/{job_id}/cancel", "post")["responses"].update({
        "200": _json_response("CancelResponse", "Job was already terminal"),
        "202": _json_response("CancelResponse", "Cancellation accepted"),
        "404": _json_response("ErrorResponse", "Job not found"),
    })

    submit_batch = _operation(document, "/algorithms/{algorithm_key}/batches", "post")
    submit_batch["requestBody"] = _body("BatchRequestV1")
    submit_batch["responses"].update({
        "200": _json_response("PlatformRecord", "Idempotent replay"),
        "202": _json_response("PlatformRecord", "Batch accepted"),
        "409": _json_response("ErrorResponse", "Idempotency conflict"),
    })
    _operation(document, "/batches/{batch_id}", "get")["responses"].update({
        "200": _json_response("PlatformRecord"), "404": _json_response("ErrorResponse", "Batch not found")
    })
    _operation(document, "/batches/{batch_id}/result", "get")["responses"].update({
        "200": _json_response("ResultResponse"),
        "202": _json_response("ResultResponse", "Batch is not terminal"),
        "404": _json_response("ErrorResponse", "Batch not found"),
    })
    _operation(document, "/batches/{batch_id}/cancel", "post")["responses"].update({
        "200": _json_response("CancelResponse", "Batch was already terminal"),
        "202": _json_response("CancelResponse", "Cancellation accepted"),
        "404": _json_response("ErrorResponse", "Batch not found"),
    })

    artifact = _operation(document, "/artifacts/{artifact_id}", "get")
    artifact["responses"].update({
        "200": {
            "description": "Artifact bytes streamed without exposing internal storage URI",
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        },
        "404": _json_response("ErrorResponse", "Artifact not found"),
    })
    metrics = _operation(document, "/metrics", "get")
    metrics["responses"].update({
        "200": {
            "description": "Prometheus text exposition",
            "content": {"text/plain": {"schema": {"type": "string"}}},
        }
    })
    document["tags"] = [
        {"name": "platform", "description": "Discovery, health and observability"},
        {"name": "platform-jobs", "description": "Durable canonical jobs"},
        {"name": "platform-batches", "description": "Durable canonical batches"},
        {"name": "platform-artifacts", "description": "Governed artifact downloads"},
    ]
    return document


def _iter_refs(value: Any) -> Iterable[str]:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key == "$ref" and isinstance(child, str):
                yield child
            else:
                yield from _iter_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_refs(child)


def validate_platform_openapi(document: Mapping[str, Any]) -> None:
    if not str(document.get("openapi", "")).startswith("3.1."):
        raise ValueError("OpenAPI 3.1 is required")
    paths = set((document.get("paths") or {}).keys())
    if paths != PUBLIC_PATHS:
        raise ValueError(f"public path drift: expected {sorted(PUBLIC_PATHS)}, got {sorted(paths)}")
    components = document.get("components") or {}
    schemas = components.get("schemas") or {}
    required = {
        "Asset", "ToolRequestV1", "BatchRequestV1", "PlatformRecord", "PlatformResult",
        "Artifact", "Error", "Provenance", "Health", "Readiness", "Version",
    }
    if missing := required - set(schemas):
        raise ValueError(f"missing component schemas: {sorted(missing)}")
    for path, path_item in document["paths"].items():
        for method, operation in path_item.items():
            if method not in {"get", "post"}:
                continue
            security = operation.get("security")
            if path in PUBLIC_UNAUTHENTICATED and security != []:
                raise ValueError(f"public probe unexpectedly protected: {path}")
            if path not in PUBLIC_UNAUTHENTICATED and security != [{"ConsumerIdentity": [], "ServiceApiKey": []}]:
                raise ValueError(f"protected operation missing service auth: {method.upper()} {path}")
    for reference in _iter_refs(document):
        if not reference.startswith("#/components/"):
            raise ValueError(f"external or unresolved OpenAPI reference: {reference}")
        current: Any = document
        for part in reference.removeprefix("#/").split("/"):
            if not isinstance(current, Mapping) or part not in current:
                raise ValueError(f"unresolved OpenAPI reference: {reference}")
            current = current[part]
    try:
        from openapi_spec_validator import validate
    except ImportError:
        return
    validate(dict(document))


def canonical_json(document: Mapping[str, Any]) -> str:
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def check_committed_openapi(app: Any, path: Path) -> None:
    generated = build_platform_openapi(app)
    validate_platform_openapi(generated)
    if path.read_text(encoding="utf-8") != canonical_json(generated):
        raise ValueError(f"{path} is stale; run scripts/generate_platform_openapi.py")


__all__ = [
    "PUBLIC_PATHS",
    "build_platform_openapi",
    "canonical_json",
    "check_committed_openapi",
    "validate_platform_openapi",
]
