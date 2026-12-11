"""Unified Tool Contract V1 for all rice algorithm services.

This module is an additive adapter layer.  It deliberately does not import or
change any algorithm implementation.  Existing public routes and scientific
parameter names remain supported; callers can migrate to this canonical model
without forcing the five algorithms to share domain-specific parameters.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
import uuid
from typing import Any, Mapping


TOOL_CONTRACT_VERSION = "1"

CANONICAL_STATUSES = (
    "PENDING",
    "QUEUED",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
)

CANONICAL_STAGES = (
    "VALIDATING_INPUT",
    "PREPROCESSING",
    "COMPUTING",
    "GENERATING_ARTIFACTS",
    "VALIDATING_OUTPUT",
    "FINALIZING",
)

UNIT_ENUM = (
    "KG_N_PER_HA",
    "KG_PRODUCT_PER_HA",
    "KG_PRODUCT_PER_MU",
    "PERCENT",
    "DIMENSIONLESS",
    "DAY",
    "DEGREE_C_DAY",
)

ERROR_CATEGORIES = (
    "INVALID_INPUT",
    "UNSUPPORTED_INPUT",
    "MISSING_REQUIRED_PARAMETER",
    "SCIENTIFIC_PRECONDITION_FAILED",
    "RESOURCE_LIMIT",
    "TEMP_STORAGE_INSUFFICIENT",
    "MEMORY_LIMIT",
    "WORKER_UNAVAILABLE",
    "TIMEOUT",
    "CANCELLED",
    "INTERNAL_ERROR",
)

ARTIFACT_TYPES = (
    "PRESCRIPTION_GEOTIFF",
    "DJI_PRESCRIPTION",
    "VECTOR_GEOJSON",
    "REPORT_JSON",
    "REPORT_PDF",
    "PREVIEW_IMAGE",
    "TABLE",
    "TRACE",
)

ARTIFACT_ROLES = (
    "PRIMARY_RESULT",
    "MACHINE_EXECUTION",
    "PREVIEW",
    "EVIDENCE",
    "DIAGNOSTIC",
    "REPORT",
)

ASSET_TYPES = (
    "UAV_RGB_ORTHOMOSAIC",
    "UAV_MULTISPECTRAL_ORTHOMOSAIC",
    "SATELLITE_SCENE",
    "FIELD_BOUNDARY",
    "STRUCTURED_AGRONOMIC_INPUT",
)


class ToolContractError(ValueError):
    """A stable, user-actionable V1 contract validation error."""

    def __init__(self, category: str, message: str, *, detail: Mapping[str, Any] | None = None):
        if category not in ERROR_CATEGORIES:
            category = "INTERNAL_ERROR"
        super().__init__(message)
        self.category = category
        self.detail = dict(detail or {})

    def as_error(self, *, request_id: str | None = None, retryable: bool = False) -> dict[str, Any]:
        return build_error(
            category=self.category,
            message=str(self),
            detail=self.detail,
            request_id=request_id,
            retryable=retryable,
        )


_SHARED_CONTEXT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "farm_id": {"type": ["string", "null"]},
        "field_id": {"type": ["string", "null"]},
        "season_id": {"type": ["string", "null"]},
        "observation_date": {"type": ["string", "null"], "format": "date"},
        "growth_stage": {"type": ["string", "null"]},
        "location": {"type": ["object", "null"]},
    },
}


def _execution(
    *,
    modes: list[str],
    submit: str,
    status: str | None,
    result: str | None,
    cancel: str | None = None,
    timeout_class: str,
) -> dict[str, Any]:
    return {
        "modes": modes,
        "legacy_routes": {
            "submit": submit,
            "status": status,
            "result": result,
            "cancel": cancel,
        },
        "canonical_statuses": list(CANONICAL_STATUSES),
        "canonical_stages": list(CANONICAL_STAGES),
        "timeout_class": timeout_class,
        "cancel_supported": cancel is not None,
    }


def _resource(resource_class: str, *, default_concurrency: int, timeout_class: str) -> dict[str, Any]:
    heavy = resource_class == "HEAVY_RASTER"
    return {
        "resource_class": resource_class,
        "recommended_memory": {
            "configuration": "SMART_RASTER_MEMORY_MIB" if heavy else None,
            "unit": "MiB",
        },
        "temp_storage_estimator": "peak_live_set_v1" if heavy else "not_required",
        "temp_storage_configuration": "SMART_RASTER_TEMP_MIB" if heavy else None,
        "host_reserve_configuration": "SMART_RASTER_TEMP_RESERVE_MIB" if heavy else None,
        "default_concurrency": default_concurrency,
        "concurrency_configuration": "SMART_HEAVY_CONCURRENCY" if heavy else None,
        "timeout_class": timeout_class,
        "swap_required": False,
    }


def _spatial_parameter_schema(description: str) -> dict[str, Any]:
    return {
        "type": "object",
        "description": description,
        "properties": {
            "soil_n_supply_kg_n_ha": {
                "type": "number",
                "exclusiveMinimum": 0,
                "unit": "KG_N_PER_HA",
                "scientific_symbol": "Ns",
            },
            "days_after_transplanting": {
                "type": "number",
                "minimum": 0,
                "unit": "DAY",
                "scientific_symbol": "DAT",
            },
            "fertilizer_control": {
                "type": "object",
                "properties": {
                    "control_mode": {"enum": ["AUTO", "ABSOLUTE_RANGE", "RELATIVE_PERCENT"]},
                    "baseline_product_rate": {"type": "number", "exclusiveMinimum": 0},
                    "display_unit": {"enum": ["KG_PER_MU", "KG_PER_HA"]},
                    "min_rate": {"type": "number", "minimum": 0},
                    "max_rate": {"type": "number", "exclusiveMinimum": 0},
                    "lower_adjustment_percent": {"type": "number", "minimum": 0, "exclusiveMaximum": 100},
                    "upper_adjustment_percent": {"type": "number", "minimum": 0},
                },
                "additionalProperties": False,
            },
        },
        "additionalProperties": True,
    }


_TOOLS: dict[str, dict[str, Any]] = {
    "cultivation": {
        "tool_id": "cultivation",
        "tool_name": "水稻栽培方案",
        "tool_version": "1.0.0",
        "algorithm_version": "0.1.0",
        "tool_type": "AGRONOMIC_RECOMMENDATION",
        "capabilities": ["FULL_PLAN", "FERTILIZER_PLAN", "PDF_REPORT", "single_task", "cancel", "batch"],
        "input_types": ["STRUCTURED_AGRONOMIC_INPUT"],
        "output_types": ["REPORT_JSON", "REPORT_PDF"],
        "parameter_schema": {
            "type": "object",
            "description": "栽培专业参数保持原有 base_info/fertilizer/weather 等分组。",
            "additionalProperties": True,
        },
        "output_artifacts": [
            {"artifact_type": "REPORT_JSON", "role": "PRIMARY_RESULT"},
            {"artifact_type": "REPORT_PDF", "role": "REPORT"},
        ],
        "execution": _execution(
            modes=["ASYNC"],
            submit="POST /api/full-plan/pdf/save",
            status="GET /api/progress/{task_id}",
            result="GET /api/download/json/{report_id}",
            cancel="POST /api/tasks/{task_id}/cancel",
            timeout_class="STANDARD",
        ),
        "batch": {
            "supported": True,
            "max_items": 100,
            "default_concurrency": 1,
            "max_concurrency": 1,
            "per_item_result": True,
            "per_item_cancel_semantics": True,
            "canonical_routes": {
                "submit": "POST /api/v1/tools/cultivation/batches",
                "status": "GET /api/v1/batches/{batch_id}",
                "result": "GET /api/v1/batches/{batch_id}/result",
                "cancel": "POST /api/v1/batches/{batch_id}/cancel",
            },
        },
        "resource": _resource("LIGHT", default_concurrency=4, timeout_class="STANDARD"),
        "scientific_governance": {
            "implementation_status": "IMPLEMENTED",
            "scientific_provenance_status": "EMPIRICAL_RULE_SYSTEM",
            "model_governance": "HUMAN_REVIEW_REQUIRED",
            "thesis_role": "EMPIRICAL_RULE_SYSTEM",
            "known_limitations": ["规则建议需结合田间情况和专家审核"],
        },
        "owner_source": "rice-algorithms/cultivation_algorithm",
    },
    "phenology": {
        "tool_id": "phenology",
        "tool_name": "水稻生育期预测",
        "tool_version": "1.0.0",
        "algorithm_version": "0.1.0",
        "tool_type": "PHENOLOGY_PREDICTION",
        "capabilities": ["PHENOLOGY_PREDICTION", "DIRECT_SEEDED", "TRANSPLANTED"],
        "input_types": ["STRUCTURED_AGRONOMIC_INPUT"],
        "output_types": ["REPORT_JSON"],
        "parameter_schema": {
            "type": "object",
            "required": ["weather", "dates", "variety_params"],
            "properties": {
                "weather": {"type": "object"},
                "dates": {"type": "object"},
                "variety_params": {"type": "object"},
                "metadata": {"type": "object"},
            },
            "additionalProperties": False,
        },
        "output_artifacts": [{"artifact_type": "REPORT_JSON", "role": "PRIMARY_RESULT"}],
        "execution": {
            **_execution(
                modes=["ASYNC", "SYNC"],
                submit="POST /api/predict",
                status=None,
                result=None,
                cancel=None,
                timeout_class="STANDARD",
            ),
            "canonical_routes": {
                "submit": "POST /api/tasks",
                "status": "GET /api/tasks/{task_id}",
                "result": "GET /api/tasks/{task_id}/result",
                "cancel": "POST /api/tasks/{task_id}/cancel",
            },
            "cancel_supported": True,
        },
        "resource": _resource("LIGHT_EXTERNAL_PROCESS", default_concurrency=1, timeout_class="STANDARD"),
        "scientific_governance": {
            "implementation_status": "EXTERNAL_BLACK_BOX_TOOL",
            "scientific_provenance_status": "EXTERNAL_BLACK_BOX_TOOL",
            "model_governance": "PARAMETER_CONFIRMATION_AND_HUMAN_REVIEW_REQUIRED",
            "thesis_role": "EXTERNAL_BLACK_BOX_TOOL",
            "known_limitations": [
                "仅完成江苏宜兴单站点直播稻验证",
                "不得伪造 confidence；当前模型不提供统计置信度",
            ],
        },
        "owner_source": "teacher-provided RiceDeve.java (2020)",
    },
    "rgb_fertilization": {
        "tool_id": "rgb_fertilization",
        "tool_name": "RGB 影像施肥处方",
        "tool_version": "1.0.0",
        "algorithm_version": "0.1.0",
        "tool_type": "SPATIAL_FERTILIZER_PRESCRIPTION",
        "capabilities": ["PRESCRIPTION_MAP", "THEMATIC_FIGURE", "DJI_EXPORT"],
        "input_types": ["UAV_RGB_ORTHOMOSAIC", "FIELD_BOUNDARY"],
        "output_types": ["PRESCRIPTION_GEOTIFF", "DJI_PRESCRIPTION", "REPORT_JSON", "PREVIEW_IMAGE"],
        "parameter_schema": _spatial_parameter_schema("RGB 专属指数、分区和植被参数继续由 RGB 服务定义。"),
        "output_artifacts": [
            {"artifact_type": "PRESCRIPTION_GEOTIFF", "role": "PRIMARY_RESULT"},
            {"artifact_type": "DJI_PRESCRIPTION", "role": "MACHINE_EXECUTION"},
            {"artifact_type": "REPORT_JSON", "role": "REPORT"},
            {"artifact_type": "PREVIEW_IMAGE", "role": "PREVIEW"},
        ],
        "execution": _execution(
            modes=["ASYNC"],
            submit="POST /api/start-prescription",
            status="GET /api/progress/{task_id}",
            result="GET /api/progress/{task_id}?include_extensions=1",
            cancel="POST /api/tasks/{task_id}/cancel",
            timeout_class="HEAVY_RASTER",
        ),
        "resource": _resource("HEAVY_RASTER", default_concurrency=1, timeout_class="HEAVY_RASTER"),
        "scientific_governance": {
            "implementation_status": "IMPLEMENTED_BOUNDED_MEMORY",
            "scientific_provenance_status": "LIMITED_EMPIRICAL_METHOD",
            "model_governance": "HUMAN_REVIEW_REQUIRED",
            "thesis_role": "LIMITED_EMPIRICAL_METHOD",
            "known_limitations": ["局部标定与跨区域验证仍建议补充"],
        },
        "owner_source": "rice-algorithms/rgb_fertilizer",
    },
    "multispectral_fertilization": {
        "tool_id": "multispectral_fertilization",
        "tool_name": "无人机多光谱施肥处方",
        "tool_version": "1.0.0",
        "algorithm_version": "0.1.0",
        "tool_type": "SPATIAL_FERTILIZER_PRESCRIPTION",
        "capabilities": ["PRESCRIPTION_MAP", "MULTISPECTRAL_DIAGNOSIS", "DJI_EXPORT"],
        "input_types": ["UAV_MULTISPECTRAL_ORTHOMOSAIC", "FIELD_BOUNDARY"],
        "output_types": ["PRESCRIPTION_GEOTIFF", "DJI_PRESCRIPTION", "REPORT_JSON", "PREVIEW_IMAGE"],
        "parameter_schema": _spatial_parameter_schema("多光谱波段、指数和诊断参数继续由 M3M 服务定义。"),
        "output_artifacts": [
            {"artifact_type": "PRESCRIPTION_GEOTIFF", "role": "PRIMARY_RESULT"},
            {"artifact_type": "DJI_PRESCRIPTION", "role": "MACHINE_EXECUTION"},
            {"artifact_type": "REPORT_JSON", "role": "REPORT"},
            {"artifact_type": "PREVIEW_IMAGE", "role": "PREVIEW"},
        ],
        "execution": _execution(
            modes=["ASYNC"],
            submit="POST /api/start-prescription",
            status="GET /api/progress/{task_id}",
            result="GET /api/report/{task_id}",
            cancel="POST /api/tasks/{task_id}/cancel",
            timeout_class="HEAVY_RASTER",
        ),
        "resource": _resource("HEAVY_RASTER", default_concurrency=1, timeout_class="HEAVY_RASTER"),
        "scientific_governance": {
            "implementation_status": "IMPLEMENTED_BOUNDED_MEMORY",
            "scientific_provenance_status": "LIMITED_EMPIRICAL_METHOD",
            "model_governance": "UNVERIFIED_DIAGNOSTICS_ISOLATED_AND_HUMAN_REVIEW_REQUIRED",
            "thesis_role": "LIMITED_EMPIRICAL_METHOD",
            "known_limitations": ["PNC/Nc/NNI 诊断链保持 UNVERIFIED、仅诊断且 fail-closed"],
        },
        "owner_source": "rice-algorithms/uav_multispectral_fertilizer",
    },
    "satellite_fertilization": {
        "tool_id": "satellite_fertilization",
        "tool_name": "卫星遥感施肥处方",
        "tool_version": "1.0.0",
        "algorithm_version": "0.1.0",
        "tool_type": "SPATIAL_FERTILIZER_PRESCRIPTION",
        "capabilities": ["PRESCRIPTION_MAP", "STAC_AUTO", "LOCAL_UPLOAD", "DJI_EXPORT"],
        "input_types": ["SATELLITE_SCENE", "FIELD_BOUNDARY"],
        "output_types": ["PRESCRIPTION_GEOTIFF", "DJI_PRESCRIPTION", "REPORT_JSON", "PREVIEW_IMAGE"],
        "parameter_schema": _spatial_parameter_schema("STAC、AOI、云量、作物和场景参数继续由 Satellite 服务定义。"),
        "output_artifacts": [
            {"artifact_type": "PRESCRIPTION_GEOTIFF", "role": "PRIMARY_RESULT"},
            {"artifact_type": "DJI_PRESCRIPTION", "role": "MACHINE_EXECUTION"},
            {"artifact_type": "REPORT_JSON", "role": "REPORT"},
            {"artifact_type": "PREVIEW_IMAGE", "role": "PREVIEW"},
        ],
        "execution": _execution(
            modes=["SYNC", "ASYNC"],
            submit="POST /api/gen-rx-from-upload",
            status="GET /api/progress/{task_id}",
            result="GET /api/report/{task_id}",
            cancel="POST /api/tasks/{task_id}/cancel",
            timeout_class="HEAVY_RASTER_LONG_REQUEST",
        ),
        "resource": _resource("HEAVY_RASTER", default_concurrency=1, timeout_class="HEAVY_RASTER_LONG_REQUEST"),
        "scientific_governance": {
            "implementation_status": "IMPLEMENTED_BOUNDED_MEMORY",
            "scientific_provenance_status": "ENGINEERING_TOOL_CASE",
            "model_governance": "LEGACY_GUARDED_AND_HUMAN_REVIEW_REQUIRED",
            "thesis_role": "ENGINEERING_TOOL_CASE",
            "known_limitations": ["受云量、影像质量和场景适用性影响"],
        },
        "owner_source": "rice-algorithms/satellite_fertilizer",
    },
}


_TOOL_ALIASES = {
    "cultivation": "cultivation",
    "cultivation_algorithm": "cultivation",
    "rice_cultivation_plan": "cultivation",
    "phenology": "phenology",
    "rice-phenology": "phenology",
    "rice_phenology": "phenology",
    "rice_phenology_prediction": "phenology",
    "rgb": "rgb_fertilization",
    "rgb_fertilizer": "rgb_fertilization",
    "rgb_fertilization": "rgb_fertilization",
    "rgb_fertilizer_prescription": "rgb_fertilization",
    "m3m": "multispectral_fertilization",
    "uav": "multispectral_fertilization",
    "uav_multispectral_fertilizer": "multispectral_fertilization",
    "uav_multispectral_fertilizer_prescription": "multispectral_fertilization",
    "multispectral_fertilization": "multispectral_fertilization",
    "satellite": "satellite_fertilization",
    "satellite_fertilizer": "satellite_fertilization",
    "satellite_fertilization": "satellite_fertilization",
    "satellite_fertilizer_prescription": "satellite_fertilization",
}


_STATUS_ALIASES = {
    "pending": "PENDING",
    "created": "PENDING",
    "wait": "PENDING",
    "queued": "QUEUED",
    "queue": "QUEUED",
    "running": "RUNNING",
    "processing": "RUNNING",
    "process": "RUNNING",
    "working": "RUNNING",
    "success": "SUCCEEDED",
    "succeeded": "SUCCEEDED",
    "finished": "SUCCEEDED",
    "finish": "SUCCEEDED",
    "completed": "SUCCEEDED",
    "done": "SUCCEEDED",
    "failed": "FAILED",
    "failure": "FAILED",
    "error": "FAILED",
    "cancelled": "CANCELLED",
    "canceled": "CANCELLED",
}


_ERROR_ALIASES = {
    "VALIDATION_ERROR": "INVALID_INPUT",
    "INVALID_PARAMS": "INVALID_INPUT",
    "NOT_FOUND": "INVALID_INPUT",
    "UNSUPPORTED_MEDIA_TYPE": "UNSUPPORTED_INPUT",
    "INSUFFICIENT_TEMP_STORAGE": "TEMP_STORAGE_INSUFFICIENT",
    "TEMP_TASK_BUDGET_TOO_LOW": "TEMP_STORAGE_INSUFFICIENT",
    "HOST_TEMP_STORAGE_INSUFFICIENT": "TEMP_STORAGE_INSUFFICIENT",
    "INSUFFICIENT_MEMORY": "MEMORY_LIMIT",
    "OOM": "MEMORY_LIMIT",
    "QUEUE_UNAVAILABLE": "WORKER_UNAVAILABLE",
    "REDIS_UNAVAILABLE": "WORKER_UNAVAILABLE",
    "TIMEOUT_ERROR": "TIMEOUT",
    "TASK_CANCELLED": "CANCELLED",
}


_ARTIFACT_TYPE_ALIASES = {
    "prescription_tif": "PRESCRIPTION_GEOTIFF",
    "prescription_geotiff": "PRESCRIPTION_GEOTIFF",
    "machine_execution_tif": "DJI_PRESCRIPTION",
    "dji_machine_execution_tif": "DJI_PRESCRIPTION",
    "dji_prescription": "DJI_PRESCRIPTION",
    "geojson": "VECTOR_GEOJSON",
    "vector_geojson": "VECTOR_GEOJSON",
    "result_json": "REPORT_JSON",
    "report_json": "REPORT_JSON",
    "report_pdf": "REPORT_PDF",
    "preview": "PREVIEW_IMAGE",
    "preview_image": "PREVIEW_IMAGE",
    "table": "TABLE",
    "trace": "TRACE",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def canonical_tool_id(value: Any) -> str:
    key = str(value or "").strip().lower()
    try:
        return _TOOL_ALIASES[key]
    except KeyError as exc:
        raise ToolContractError(
            "UNSUPPORTED_INPUT",
            f"未知 tool_id：{value!r}",
            detail={"supported_tool_ids": list(_TOOLS)},
        ) from exc


def get_manifest(tool_id: Any, *, algorithm_commit: str | None = None) -> dict[str, Any]:
    canonical = canonical_tool_id(tool_id)
    manifest = deepcopy(_TOOLS[canonical])
    manifest.update(
        {
            "tool_contract_version": TOOL_CONTRACT_VERSION,
            "name": manifest["tool_name"],
            "version": manifest["tool_version"],
            "algorithm_commit": algorithm_commit or "RUNTIME_RESOLVED",
            "resource_class": manifest["resource"]["resource_class"],
            "execution_mode": manifest["execution"]["modes"],
            "scientific_status": manifest["scientific_governance"]["scientific_provenance_status"],
            "input_assets": [
                {"asset_type": asset_type, "required": i == 0}
                for i, asset_type in enumerate(manifest["input_types"])
            ],
            "owner": str(manifest["owner_source"]).split("/", 1)[0],
            "source": manifest["owner_source"],
        }
    )
    if canonical == "phenology":
        manifest.update({
            "origin_type": "EXTERNAL_BLACKBOX",
            "external_service_version": "RiceDeve.java-2020",
            "wrapper_commit": algorithm_commit or "RUNTIME_RESOLVED",
            "known_limitations": deepcopy(manifest["scientific_governance"]["known_limitations"]),
        })
    else:
        manifest["origin_type"] = "CANONICAL_INTERNAL"
    return manifest


def list_tools(*, algorithm_commit: str | None = None) -> list[dict[str, Any]]:
    return [get_manifest(tool_id, algorithm_commit=algorithm_commit) for tool_id in _TOOLS]


def normalize_status(value: Any) -> str:
    raw = str(value or "").strip()
    if raw.upper() in CANONICAL_STATUSES:
        return raw.upper()
    try:
        return _STATUS_ALIASES[raw.lower()]
    except KeyError as exc:
        raise ToolContractError(
            "INTERNAL_ERROR",
            f"无法映射任务状态：{value!r}",
            detail={"canonical_statuses": list(CANONICAL_STATUSES)},
        ) from exc


def normalize_progress(payload: Mapping[str, Any], *, task_id: str | None = None) -> dict[str, Any]:
    raw = dict(payload or {})
    status = normalize_status(raw.get("status") or raw.get("normalized_status") or "PENDING")
    percent = raw.get("progress_percent", raw.get("progress", 0))
    try:
        percent_int = max(0, min(100, int(round(float(percent or 0)))))
    except (TypeError, ValueError):
        percent_int = 0
    stage = raw.get("current_stage") or raw.get("stage")
    algorithm_stage = raw.get("algorithm_stage")
    if stage and str(stage).upper() not in CANONICAL_STAGES:
        algorithm_stage = algorithm_stage or str(stage)
        stage = "COMPUTING" if status == "RUNNING" else None
    return {
        "task_id": task_id or raw.get("task_id"),
        "status": status,
        "progress_percent": percent_int,
        "current_stage": str(stage).upper() if stage else None,
        "algorithm_stage": algorithm_stage,
        "message": raw.get("message") or raw.get("msg") or "",
        "started_at": raw.get("started_at") or raw.get("start_time"),
        "updated_at": raw.get("updated_at"),
        "finished_at": raw.get("finished_at") or raw.get("completed_at"),
    }


def _normalize_context(context: Mapping[str, Any] | None) -> dict[str, Any]:
    raw = dict(context or {})
    aliases = {
        "plot_id": "field_id",
        "parcel_id": "field_id",
        "parcel": "field_id",
        "aoi_id": "field_id",
        "date": "observation_date",
        "stage": "growth_stage",
    }
    out: dict[str, Any] = {}
    for key, value in raw.items():
        canonical = aliases.get(str(key), str(key))
        if canonical in _SHARED_CONTEXT_SCHEMA["properties"] and value is not None:
            out[canonical] = value
    return out


def _normalize_asset(asset: Mapping[str, Any]) -> dict[str, Any]:
    raw = dict(asset or {})
    asset_type = str(raw.get("asset_type") or raw.get("type") or "").strip().upper()
    if asset_type not in ASSET_TYPES:
        raise ToolContractError(
            "UNSUPPORTED_INPUT",
            f"不支持的 asset_type：{asset_type or '<empty>'}",
            detail={"supported_asset_types": list(ASSET_TYPES)},
        )
    reference = raw.get("reference", raw.get("uri", raw.get("object_ref", raw.get("path"))))
    if not reference and asset_type != "STRUCTURED_AGRONOMIC_INPUT":
        raise ToolContractError("MISSING_REQUIRED_PARAMETER", "空间输入缺少 reference/uri")
    normalized = {
        "asset_type": asset_type,
        "reference": reference,
        "crs": raw.get("crs"),
        "bounds": raw.get("bounds"),
        "resolution": raw.get("resolution"),
        "bands": raw.get("bands"),
        "nodata": raw.get("nodata"),
        "acquired_at": raw.get("acquired_at"),
        "source": raw.get("source"),
        "checksum": raw.get("checksum") or raw.get("sha256"),
        "sha256": raw.get("sha256") or raw.get("checksum"),
        "size_bytes": raw.get("size_bytes"),
        "content_type": raw.get("content_type") or raw.get("mime_type"),
        "provenance": deepcopy(raw.get("provenance") or {}),
    }
    if raw.get("asset_id"):
        asset_id = str(raw["asset_id"])
    else:
        stable_asset = json.dumps(
            normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        )
        asset_id = f"asset-{hashlib.sha256(stable_asset.encode('utf-8')).hexdigest()[:24]}"
    return {"asset_id": asset_id, **normalized}


def normalize_request(request: Mapping[str, Any], *, tool_id: Any | None = None) -> dict[str, Any]:
    """Normalize a canonical or legacy-shaped request without executing it."""

    raw = dict(request or {})
    canonical = canonical_tool_id(tool_id or raw.get("tool_id") or raw.get("algorithm_key"))
    canonical_shape = any(key in raw for key in ("inputs", "parameters", "execution", "client_metadata"))
    request_id = str(raw.get("request_id") or uuid.uuid4())
    if canonical_shape:
        inputs_raw = raw.get("inputs") or []
        if isinstance(inputs_raw, Mapping):
            inputs_raw = [inputs_raw]
        parameters = deepcopy(dict(raw.get("parameters") or {}))
        context = _normalize_context(raw.get("context"))
        execution = deepcopy(dict(raw.get("execution") or {}))
        client_metadata = deepcopy(dict(raw.get("client_metadata") or {}))
    else:
        inputs_raw = []
        parameters = deepcopy(raw)
        for key in ("request_id", "tool_id", "algorithm_key"):
            parameters.pop(key, None)
        context = _normalize_context({key: raw.get(key) for key in (
            "farm_id", "field_id", "plot_id", "parcel_id", "season_id",
            "observation_date", "growth_stage", "location"
        )})
        for key in list(context):
            parameters.pop(key, None)
        execution = {}
        client_metadata = {"legacy_request": True}

    inputs = [_normalize_asset(item) for item in inputs_raw]
    mode = str(execution.get("mode") or _TOOLS[canonical]["execution"]["modes"][0]).upper()
    if mode not in _TOOLS[canonical]["execution"]["modes"]:
        raise ToolContractError(
            "UNSUPPORTED_INPUT",
            f"{canonical} 不支持 execution.mode={mode}",
            detail={"supported_modes": _TOOLS[canonical]["execution"]["modes"]},
        )
    normalized = {
        "tool_contract_version": TOOL_CONTRACT_VERSION,
        "request_id": request_id,
        "tool_id": canonical,
        "context": context,
        "inputs": inputs,
        "parameters": parameters,
        "execution": {
            "mode": mode,
            "priority": str(execution.get("priority") or "NORMAL").upper(),
            "resource_profile": execution.get("resource_profile") or "DEFAULT",
            "idempotency_key": execution.get("idempotency_key"),
        },
        "client_metadata": client_metadata,
    }
    if not normalized["execution"]["idempotency_key"]:
        normalized["execution"]["idempotency_key"] = request_fingerprint(normalized)
    return normalized


def request_fingerprint(request: Mapping[str, Any]) -> str:
    """Hash only computation identity, not request IDs, priority, or caller metadata."""

    raw = deepcopy(dict(request or {}))
    tool_id = canonical_tool_id(raw.get("tool_id") or raw.get("algorithm_key"))
    parameters = raw.get("parameters") if isinstance(raw.get("parameters"), Mapping) else {}
    parameter_json = json.dumps(
        parameters, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )
    stable_inputs: list[dict[str, Any]] = []
    for item in raw.get("inputs") or []:
        if not isinstance(item, Mapping):
            continue
        stable_inputs.append({
            key: item.get(key)
            for key in (
                "asset_type", "checksum", "reference", "crs", "bounds", "resolution",
                "bands", "nodata", "acquired_at", "source",
            )
        })
    identity = {
        "tool_id": tool_id,
        "tool_version": get_manifest(tool_id)["tool_version"],
        "context": raw.get("context") or {},
        "inputs": stable_inputs,
        "parameter_hash": hashlib.sha256(parameter_json.encode("utf-8")).hexdigest(),
    }
    payload = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


_CULTIVATION_SAMPLE_VALUE_KEYS = (
    "organic_matter_g_per_kg",
    "total_n_g_per_kg",
    "alkali_hydrolyzable_n_mg_per_kg",
    "available_p_mg_per_kg",
    "available_k_mg_per_kg",
)


def _finite_number(value: Any) -> bool:
    try:
        return float(value) == float(value) and abs(float(value)) != float("inf")
    except (TypeError, ValueError):
        return False


def _batch_issue(item_id: Any, code: str, message: str, **detail: Any) -> dict[str, Any]:
    return {"item_id": str(item_id or "<unknown>"), "code": code, "message": message, **detail}


def normalize_batch_request(request: Mapping[str, Any], *, tool_id: Any | None = None) -> dict[str, Any]:
    """Validate a generic, frozen-input batch without starting child work.

    This common-layer validator deliberately knows no business database.  For
    Cultivation it verifies that each item carries a complete field identity,
    its own explicit sampling payload and the already-resolved algorithm input;
    it never resolves dataset IDs, chooses a point, averages points, or performs
    an interpolation.
    """

    raw = deepcopy(dict(request or {}))
    canonical = canonical_tool_id(tool_id or raw.get("tool_id"))
    batch = get_manifest(canonical).get("batch") or {}
    if not batch.get("supported"):
        raise ToolContractError("UNSUPPORTED_INPUT", f"{canonical} 不支持 canonical batch")
    items_raw = raw.get("items")
    if not isinstance(items_raw, list) or not items_raw:
        raise ToolContractError("INVALID_INPUT", "batch items 不能为空", detail={"code": "BATCH_EMPTY"})
    max_items = int(batch["max_items"])
    if len(items_raw) > max_items:
        raise ToolContractError(
            "RESOURCE_LIMIT", f"batch items 超过上限 {max_items}",
            detail={"code": "BATCH_TOO_LARGE", "max_items": max_items, "received": len(items_raw)},
        )

    execution_raw = raw.get("execution") if isinstance(raw.get("execution"), Mapping) else {}
    requested_concurrency = execution_raw.get("batch_item_concurrency", batch["default_concurrency"])
    try:
        concurrency = int(requested_concurrency)
    except (TypeError, ValueError):
        concurrency = 0
    if not 1 <= concurrency <= int(batch["max_concurrency"]):
        raise ToolContractError(
            "RESOURCE_LIMIT", "batch_item_concurrency 超出资源策略",
            detail={
                "code": "BATCH_RESOURCE_LIMIT",
                "default_concurrency": batch["default_concurrency"],
                "max_concurrency": batch["max_concurrency"],
            },
        )

    normalized_items: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    seen_items: set[str] = set()
    point_owners: dict[str, str] = {}
    for index, raw_item in enumerate(items_raw):
        item = dict(raw_item) if isinstance(raw_item, Mapping) else {}
        item_id = str(item.get("item_id") or "").strip()
        if not item_id:
            issues.append(_batch_issue(f"index-{index}", "BATCH_ITEM_INVALID", "缺少 item_id"))
            item_id = f"index-{index}"
        elif item_id in seen_items:
            issues.append(_batch_issue(item_id, "BATCH_ITEM_INVALID", "存在重复 item_id"))
        seen_items.add(item_id)

        field_context = _normalize_context(item.get("field_context") if isinstance(item.get("field_context"), Mapping) else {})
        field_id = str(field_context.get("field_id") or "").strip()
        if not field_id:
            issues.append(_batch_issue(item_id, "BATCH_ITEM_INVALID", "缺少 field_context.field_id"))

        inputs = deepcopy(dict(item.get("inputs") or {})) if isinstance(item.get("inputs"), Mapping) else {}
        parameters = deepcopy(dict(item.get("parameters") or {})) if isinstance(item.get("parameters"), Mapping) else {}
        binding = inputs.get("sampling_binding") if isinstance(inputs.get("sampling_binding"), Mapping) else {}
        dataset_id = str(binding.get("external_dataset_id") or "").strip()
        checksum = str(binding.get("dataset_checksum") or "").strip()
        sampling_date = binding.get("sampling_date")
        points = binding.get("points")
        if not dataset_id or not checksum or not sampling_date or not isinstance(points, list) or not points:
            issues.append(_batch_issue(item_id, "BATCH_ITEM_INVALID", "采样绑定不完整", required=["external_dataset_id", "dataset_checksum", "sampling_date", "points[]"]))
            points = []
        algorithm_input = inputs.get("algorithm_input")
        if not isinstance(algorithm_input, Mapping) or not algorithm_input:
            issues.append(_batch_issue(item_id, "BATCH_ITEM_INVALID", "缺少已冻结的 inputs.algorithm_input"))
        elif canonical == "cultivation":
            explicit_soil = algorithm_input.get("externalSoil") if isinstance(algorithm_input.get("externalSoil"), Mapping) else {}
            explicit_soil_test = algorithm_input.get("soilTest") if isinstance(algorithm_input.get("soilTest"), Mapping) else {}
            missing_algorithm_values = [
                key for key in ("organic_matter_g_per_kg", "total_n_g_per_kg")
                if not _finite_number(explicit_soil.get(key))
            ] + [
                key for key in ("alkali_hydrolyzable_n_mg_per_kg", "available_p_mg_per_kg", "available_k_mg_per_kg")
                if not _finite_number(explicit_soil_test.get(key))
            ]
            if missing_algorithm_values:
                issues.append(_batch_issue(
                    item_id,
                    "BATCH_ITEM_INVALID",
                    "禁止默认土壤值；algorithm_input 必须携带显式冻结 soil 值",
                    missing_values=missing_algorithm_values,
                ))

        normalized_points: list[dict[str, Any]] = []
        for point_index, point_raw in enumerate(points):
            point = dict(point_raw) if isinstance(point_raw, Mapping) else {}
            point_id = str(point.get("point_id") or point.get("sampling_point_id") or "").strip()
            if not point_id:
                issues.append(_batch_issue(item_id, "BATCH_ITEM_INVALID", "采样点缺少 point_id", point_index=point_index))
                continue
            explicit_owner = str(point.get("field_id") or field_id or "").strip()
            existing_owner = point_owners.get(point_id)
            if existing_owner is not None and existing_owner != explicit_owner:
                issues.append(_batch_issue(item_id, "BATCH_ITEM_INVALID", "跨 item 采样点所有权冲突", point_id=point_id, owners=[existing_owner, explicit_owner]))
            elif existing_owner is not None:
                issues.append(_batch_issue(item_id, "BATCH_ITEM_INVALID", "同一采样点不得复用于多个 batch item", point_id=point_id))
            point_owners[point_id] = explicit_owner
            if point.get("field_id") is not None and str(point.get("field_id")) != field_id:
                issues.append(_batch_issue(item_id, "BATCH_ITEM_INVALID", "采样点 field_id 与 item field_id 不一致", point_id=point_id))
            values = point.get("values") if isinstance(point.get("values"), Mapping) else point
            missing = [key for key in _CULTIVATION_SAMPLE_VALUE_KEYS if not _finite_number(values.get(key))]
            if missing:
                issues.append(_batch_issue(item_id, "BATCH_ITEM_INVALID", "采样点缺少或包含无效必需土壤值", point_id=point_id, missing_values=missing))
            normalized_points.append({"point_id": point_id, "field_id": field_id, "values": deepcopy(dict(values or {}))})

        normalized_items.append({
            "item_id": item_id,
            "field_context": field_context,
            "inputs": {**inputs, "sampling_binding": {**binding, "points": normalized_points}},
            "parameters": parameters,
        })

    if issues:
        raise ToolContractError(
            "INVALID_INPUT",
            "batch preflight 失败；未启动任何 child task",
            detail={"code": "BATCH_PREFLIGHT_FAILED", "invalid_items": issues, "child_task_started_count": 0},
        )

    normalized = {
        "tool_contract_version": TOOL_CONTRACT_VERSION,
        "batch_request_id": str(raw.get("batch_request_id") or uuid.uuid4()),
        "tool_id": canonical,
        "context": _normalize_context(raw.get("context") if isinstance(raw.get("context"), Mapping) else {}),
        "items": normalized_items,
        "execution": {
            "batch_item_concurrency": concurrency,
            "priority": str(execution_raw.get("priority") or "NORMAL").upper(),
            "resource_profile": execution_raw.get("resource_profile") or "DEFAULT",
            "idempotency_key": execution_raw.get("idempotency_key"),
        },
        "client_metadata": deepcopy(dict(raw.get("client_metadata") or {})) if isinstance(raw.get("client_metadata"), Mapping) else {},
    }
    normalized["execution"]["idempotency_key"] = normalized["execution"]["idempotency_key"] or batch_request_fingerprint(normalized)
    return normalized


def batch_request_fingerprint(request: Mapping[str, Any]) -> str:
    """Hash canonical batch identity, including field/input/parameter identity."""
    raw = deepcopy(dict(request or {}))
    canonical = canonical_tool_id(raw.get("tool_id"))
    item_identity = []
    for item in raw.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        inputs = item.get("inputs") if isinstance(item.get("inputs"), Mapping) else {}
        binding = inputs.get("sampling_binding") if isinstance(inputs.get("sampling_binding"), Mapping) else {}
        item_identity.append({
            "item_id": item.get("item_id"),
            "field_context": item.get("field_context") or {},
            "input_checksum": hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest(),
            "parameter_hash": hashlib.sha256(json.dumps(item.get("parameters") or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest(),
            "dataset_checksum": binding.get("dataset_checksum"),
        })
    payload = {
        "tool_id": canonical,
        "tool_version": get_manifest(canonical)["tool_version"],
        "context": raw.get("context") or {},
        "items": item_identity,
        "execution": {"batch_item_concurrency": (raw.get("execution") or {}).get("batch_item_concurrency")},
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def normalize_artifact(artifact: Mapping[str, Any], *, task_id: str | None = None) -> dict[str, Any]:
    raw = dict(artifact or {})
    raw_type = str(raw.get("artifact_type") or raw.get("type") or "").strip()
    canonical_type = raw_type.upper() if raw_type.upper() in ARTIFACT_TYPES else _ARTIFACT_TYPE_ALIASES.get(raw_type.lower())
    if not canonical_type:
        canonical_type = "TRACE"
    role = str(raw.get("role") or ("PRIMARY_RESULT" if raw.get("is_primary") else "EVIDENCE")).upper()
    if role not in ARTIFACT_ROLES:
        role = "EVIDENCE"
    reference = raw.get("reference") or raw.get("uri") or raw.get("public_download_path") or raw.get("download_url")
    if reference and (re.match(r"^[A-Za-z]:[\\/]", str(reference)) or str(reference).startswith("/data/")):
        raise ToolContractError("INTERNAL_ERROR", "artifact reference 不得暴露服务器本地路径")
    validity = str(raw.get("validity") or "VALID").upper()
    if validity not in {"VALID", "INVALIDATED", "PARTIAL", "QUARANTINED"}:
        raise ToolContractError("INTERNAL_ERROR", f"无法映射 artifact validity：{validity}")
    return {
        "artifact_id": str(raw.get("artifact_id") or uuid.uuid4()),
        "artifact_type": canonical_type,
        "name": raw.get("name") or raw.get("display_name") or raw.get("file_name") or canonical_type,
        "mime_type": raw.get("mime_type") or "application/octet-stream",
        "reference": reference,
        "checksum": raw.get("checksum") or raw.get("checksum_sha256"),
        "size_bytes": raw.get("size_bytes"),
        "crs": raw.get("crs"),
        "bounds": raw.get("bounds"),
        "unit": raw.get("unit"),
        "role": role,
        "created_at": raw.get("created_at") or utc_now(),
        "validity": validity,
        "task_id": task_id,
    }


def normalize_warning(warning: Mapping[str, Any] | str) -> dict[str, Any]:
    if isinstance(warning, str):
        return {
            "warning_code": "GENERAL_WARNING",
            "severity": "WARNING",
            "message": warning,
            "affected_output": None,
            "user_action": None,
        }
    raw = dict(warning or {})
    return {
        "warning_code": str(raw.get("warning_code") or raw.get("code") or "GENERAL_WARNING").upper(),
        "severity": str(raw.get("severity") or "WARNING").upper(),
        "message": str(raw.get("message") or ""),
        "affected_output": raw.get("affected_output"),
        "user_action": raw.get("user_action"),
    }


def build_error(
    *,
    category: Any,
    message: str,
    detail: Mapping[str, Any] | None = None,
    request_id: str | None = None,
    retryable: bool | None = None,
) -> dict[str, Any]:
    raw_category = str(category or "INTERNAL_ERROR").strip().upper()
    canonical = raw_category if raw_category in ERROR_CATEGORIES else _ERROR_ALIASES.get(raw_category, "INTERNAL_ERROR")
    if retryable is None:
        retryable = canonical in {"WORKER_UNAVAILABLE", "TIMEOUT"}
    return {
        "tool_contract_version": TOOL_CONTRACT_VERSION,
        "error": {
            "category": canonical,
            "code": raw_category,
            "message": str(message),
            "detail": dict(detail or {}),
            "retryable": bool(retryable),
            "retry_after_resource_change": canonical in {
                "RESOURCE_LIMIT", "TEMP_STORAGE_INSUFFICIENT", "MEMORY_LIMIT"
            },
        },
        "request_id": request_id,
        "created_at": utc_now(),
    }


def build_result_envelope(
    *,
    tool_id: Any,
    task_id: str,
    domain_result: Mapping[str, Any] | None,
    status: Any = "SUCCEEDED",
    summary: Mapping[str, Any] | None = None,
    metrics: Mapping[str, Any] | None = None,
    artifacts: list[Mapping[str, Any]] | None = None,
    provenance: Mapping[str, Any] | None = None,
    warnings: list[Mapping[str, Any] | str] | None = None,
    scientific_context: Mapping[str, Any] | None = None,
    result_id: str | None = None,
) -> dict[str, Any]:
    canonical = canonical_tool_id(tool_id)
    normalized_status = normalize_status(status)
    if normalized_status != "SUCCEEDED":
        raise ToolContractError("INTERNAL_ERROR", "只有 SUCCEEDED 任务可以生成 valid result envelope")
    manifest = get_manifest(canonical)
    from .runtime_identity import SOURCE_REPOSITORY, stable_manifest_sha256

    prov = dict(provenance or {})
    prov.setdefault("tool_version", manifest["tool_version"])
    prov.setdefault("algorithm_commit", manifest["algorithm_commit"])
    prov.setdefault("algorithm_key", canonical)
    prov.setdefault("tool_id", canonical)
    prov.setdefault("service_id", canonical)
    prov.setdefault("git_repository", SOURCE_REPOSITORY)
    prov.setdefault("git_commit", manifest["algorithm_commit"])
    prov.setdefault("algorithm_version", manifest["algorithm_version"])
    prov.setdefault("algorithm_manifest_fingerprint", stable_manifest_sha256(manifest))
    prov.setdefault("tool_contract_version", TOOL_CONTRACT_VERSION)
    prov.setdefault("platform_release", None)
    prov.setdefault("runtime_image_digest", None)
    prov.setdefault("input_provenance", [])
    prov.setdefault("parameter_snapshot", {})
    prov.setdefault(
        "parameter_hash",
        hashlib.sha256(json.dumps(prov["parameter_snapshot"], ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest(),
    )
    prov.setdefault("input_checksum", None)
    prov.setdefault("source_evidence_ids", [])
    prov.setdefault("output_provenance", [])
    prov.setdefault("generated_at", utc_now())
    return {
        "tool_contract_version": TOOL_CONTRACT_VERSION,
        "result_id": result_id or str(uuid.uuid4()),
        "task_id": str(task_id),
        "tool_id": canonical,
        "status": normalized_status,
        "summary": {
            "title": (summary or {}).get("title") or manifest["tool_name"],
            "short_summary": (summary or {}).get("short_summary") or "",
            "key_metrics": (summary or {}).get("key_metrics") or {},
            "recommended_action": (summary or {}).get("recommended_action"),
            "limitations": (summary or {}).get("limitations") or manifest["scientific_governance"]["known_limitations"],
        },
        "metrics": dict(metrics or {}),
        "artifacts": [normalize_artifact(item, task_id=str(task_id)) for item in (artifacts or [])],
        "provenance": prov,
        "warnings": [normalize_warning(item) for item in (warnings or [])],
        "scientific_context": dict(scientific_context or {}),
        "created_at": utc_now(),
        "domain_result": dict(domain_result or {}),
    }


def canonical_health(
    tool_id: Any,
    *,
    ready: bool,
    algorithm_commit: str,
    resource_ready: bool | None = None,
    dependencies: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "status": "READY" if ready else "NOT_READY",
        "tool_id": canonical_tool_id(tool_id),
        "tool_contract_version": TOOL_CONTRACT_VERSION,
        "version": get_manifest(tool_id)["tool_version"],
        "algorithm_commit": algorithm_commit,
        "resource_ready": bool(ready if resource_ready is None else resource_ready),
        "dependencies": dict(dependencies or {}),
    }


def canonical_version(tool_id: Any, *, algorithm_commit: str) -> dict[str, Any]:
    manifest = get_manifest(tool_id, algorithm_commit=algorithm_commit)
    return {
        "tool_id": manifest["tool_id"],
        "tool_contract_version": TOOL_CONTRACT_VERSION,
        "tool_version": manifest["tool_version"],
        "algorithm_version": manifest["algorithm_version"],
        "algorithm_commit": algorithm_commit,
    }


def with_tool_manifest(
    legacy_manifest: Mapping[str, Any], tool_id: Any, entrypoint: str
) -> dict[str, Any]:
    """Add V1 fields to an existing service manifest without removing legacy keys."""

    from .runtime_identity import runtime_source_identity, stable_manifest_sha256

    identity = runtime_source_identity(entrypoint)
    v1 = get_manifest(tool_id, algorithm_commit=str(identity["source_commit"]))
    merged = deepcopy(dict(legacy_manifest or {}))
    merged.update(v1)
    merged["legacy_contract"] = deepcopy(dict(legacy_manifest or {}))
    merged["manifest_contract_sha256"] = stable_manifest_sha256(v1)
    merged.update(identity)
    return merged


def with_tool_version(
    legacy_version: Mapping[str, Any], tool_id: Any, entrypoint: str
) -> dict[str, Any]:
    """Add canonical version identity while retaining legacy version fields."""

    from .runtime_identity import runtime_source_identity

    identity = runtime_source_identity(entrypoint)
    merged = deepcopy(dict(legacy_version or {}))
    merged.update(canonical_version(tool_id, algorithm_commit=str(identity["source_commit"])))
    merged.update(identity)
    return merged


def with_tool_health(
    legacy_health: Mapping[str, Any],
    tool_id: Any,
    entrypoint: str,
    *,
    ready: bool,
    resource_ready: bool | None = None,
    dependencies: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Add canonical health fields while retaining legacy health fields."""

    from .runtime_identity import runtime_source_identity

    identity = runtime_source_identity(entrypoint)
    merged = deepcopy(dict(legacy_health or {}))
    merged.update(
        canonical_health(
            tool_id,
            ready=ready,
            resource_ready=resource_ready,
            dependencies=dependencies,
            algorithm_commit=str(identity["source_commit"]),
        )
    )
    return merged


__all__ = [
    "ARTIFACT_ROLES",
    "ARTIFACT_TYPES",
    "ASSET_TYPES",
    "CANONICAL_STAGES",
    "CANONICAL_STATUSES",
    "ERROR_CATEGORIES",
    "TOOL_CONTRACT_VERSION",
    "UNIT_ENUM",
    "ToolContractError",
    "build_error",
    "build_result_envelope",
    "canonical_health",
    "canonical_tool_id",
    "canonical_version",
    "get_manifest",
    "list_tools",
    "normalize_artifact",
    "normalize_progress",
    "normalize_request",
    "normalize_status",
    "normalize_warning",
    "request_fingerprint",
    "with_tool_health",
    "with_tool_manifest",
    "with_tool_version",
]
