"""Thin Python SDK for Unified Tool Contract V1.

The SDK centralizes legacy route/status/result adaptation.  It intentionally
does not duplicate task persistence or artifact storage; those remain owned by
the existing algorithm services and algorithm_runtime database.
"""

from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .tool_contract_v1 import (
    ToolContractError,
    build_error,
    build_result_envelope,
    normalize_batch_request,
    canonical_tool_id,
    get_manifest,
    list_tools as contract_list_tools,
    normalize_progress,
    normalize_request,
)


@dataclass(frozen=True)
class LegacyInvocation:
    method: str
    path: str
    json: dict[str, Any] | None = None
    data: dict[str, Any] | None = None
    file_assets: tuple[tuple[str, str], ...] = ()


_INPUT_FIELD = {
    "rgb_fertilization": {
        "UAV_RGB_ORTHOMOSAIC": "image",
        "FIELD_BOUNDARY": "boundary_file",
    },
    "multispectral_fertilization": {
        "UAV_MULTISPECTRAL_ORTHOMOSAIC": "image",
        "FIELD_BOUNDARY": "boundary_file",
    },
    "satellite_fertilization": {
        "SATELLITE_SCENE": "file",
        "FIELD_BOUNDARY": "boundary_file",
    },
}


def _unwrap(body: Any) -> Any:
    if isinstance(body, dict) and "data" in body and ("code" in body or "msg" in body):
        return body.get("data")
    return body


def _legacy_parameters(request: Mapping[str, Any]) -> dict[str, Any]:
    parameters = deepcopy(dict(request.get("parameters") or {}))
    explicit = parameters.pop("legacy_payload", None)
    if isinstance(explicit, dict):
        return deepcopy(explicit)
    return parameters


def build_legacy_invocation(request: Mapping[str, Any], *, tool_id: Any | None = None) -> LegacyInvocation:
    canonical = normalize_request(request, tool_id=tool_id)
    tid = canonical["tool_id"]
    route = get_manifest(tid)["execution"]["legacy_routes"]["submit"]
    method, path = route.split(" ", 1)
    payload = _legacy_parameters(canonical)

    if tid in {"cultivation", "phenology"}:
        return LegacyInvocation(method=method, path=path, json=payload)

    file_assets: list[tuple[str, str]] = []
    fields = _INPUT_FIELD.get(tid, {})
    for asset in canonical.get("inputs", []):
        field = fields.get(str(asset.get("asset_type")))
        reference = asset.get("reference")
        if field and reference:
            file_assets.append((field, str(reference)))
    acquisition = payload.get("acquisition") if isinstance(payload.get("acquisition"), Mapping) else {}
    source_mode = str(payload.get("source_mode") or acquisition.get("mode") or "").upper()
    if tid == "satellite_fertilization" and not file_assets and source_mode in {"STAC", "AUTO", "PROVIDER"}:
        # Acquisition is a distinct provider step. A request without a
        # pre-acquired SATELLITE_SCENE uses the existing STAC acquisition route;
        # a request with a governed scene always uses the offline upload route.
        return LegacyInvocation(method="POST", path="/api/gen-rx-from-auto", json=payload)
    return LegacyInvocation(method=method, path=path, data=payload, file_assets=tuple(file_assets))


class UnifiedToolClient:
    """One client surface for the five tools, backed by legacy service routes."""

    def __init__(
        self,
        base_urls: Mapping[str, str],
        *,
        api_key: str | None = None,
        timeout_seconds: float = 3600.0,
        transport: Any | None = None,
    ) -> None:
        self.base_urls = {canonical_tool_id(key): str(value).rstrip("/") for key, value in base_urls.items()}
        self.api_key = api_key
        self.timeout_seconds = float(timeout_seconds)
        self._transport = transport
        self._sync_results: dict[str, dict[str, Any]] = {}

    def list_tools(self) -> list[dict[str, Any]]:
        return contract_list_tools()

    def get_manifest(self, tool_id: Any) -> dict[str, Any]:
        return get_manifest(tool_id)

    def _base(self, tool_id: Any) -> str:
        canonical = canonical_tool_id(tool_id)
        try:
            return self.base_urls[canonical]
        except KeyError as exc:
            raise ToolContractError(
                "MISSING_REQUIRED_PARAMETER",
                f"未配置 {canonical} 的 base_url",
            ) from exc

    def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}) or {})
        if self.api_key:
            headers.setdefault("X-API-Key", self.api_key)
        if self._transport is not None:
            return self._transport.request(method, url, headers=headers, **kwargs)
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - production dependency guard
            raise RuntimeError("UnifiedToolClient requires httpx") from exc
        return httpx.request(method, url, headers=headers, timeout=self.timeout_seconds, **kwargs)

    @staticmethod
    def _json_response(response: Any) -> Any:
        if getattr(response, "is_success", None) is False or int(getattr(response, "status_code", 200)) >= 400:
            try:
                body = response.json()
            except Exception:
                body = {}
            detail = body.get("detail", body) if isinstance(body, dict) else {}
            code = detail.get("error_code") if isinstance(detail, dict) else None
            message = detail.get("error_message") if isinstance(detail, dict) else None
            raise ToolContractError(code or "INTERNAL_ERROR", message or f"HTTP {response.status_code}")
        return response.json()

    def submit_task(self, request: Mapping[str, Any], *, tool_id: Any | None = None) -> dict[str, Any]:
        canonical = normalize_request(request, tool_id=tool_id)
        tid = canonical["tool_id"]
        invocation = build_legacy_invocation(canonical)
        canonical_submit = get_manifest(tid)["execution"].get("canonical_routes", {}).get("submit")
        if canonical_submit and canonical["execution"]["mode"] == "ASYNC":
            method, path = canonical_submit.split(" ", 1)
            invocation = LegacyInvocation(
                method=method,
                path=path,
                json=invocation.json,
                data=invocation.data,
                file_assets=invocation.file_assets,
            )
        kwargs: dict[str, Any] = {}
        with ExitStack() as stack:
            if invocation.json is not None:
                kwargs["json"] = invocation.json
            if invocation.data is not None:
                kwargs["data"] = invocation.data
            if invocation.file_assets:
                files = []
                for field, raw_path in invocation.file_assets:
                    path = Path(raw_path).expanduser().resolve()
                    if not path.is_file():
                        raise ToolContractError("INVALID_INPUT", f"输入文件不存在：{path.name}")
                    stream = stack.enter_context(path.open("rb"))
                    files.append((field, (path.name, stream, "application/octet-stream")))
                kwargs["files"] = files
            response = self._request(invocation.method, self._base(tid) + invocation.path, **kwargs)
            data = _unwrap(self._json_response(response))

        task_id = data.get("task_id") if isinstance(data, dict) else None
        if not task_id:
            if canonical["execution"]["mode"] == "ASYNC":
                raise ToolContractError(
                    "INTERNAL_ERROR",
                    f"{tid} 异步提交响应缺少 task_id；不会把不完整响应伪装成成功结果",
                )
            task_id = f"sync-{canonical['execution']['idempotency_key'][:24]}"
            result = build_result_envelope(
                tool_id=tid,
                task_id=task_id,
                status="SUCCEEDED",
                domain_result=data if isinstance(data, dict) else {"value": data},
                provenance={"parameter_snapshot": canonical["parameters"]},
            )
            self._sync_results[task_id] = result
            status = "SUCCEEDED"
        else:
            status = "QUEUED"
        return {
            "tool_contract_version": "1",
            "request_id": canonical["request_id"],
            "tool_id": tid,
            "task_id": str(task_id),
            "status": status,
            "idempotency_key": canonical["execution"]["idempotency_key"],
        }

    def submit_batch(self, request: Mapping[str, Any], *, tool_id: Any | None = None) -> dict[str, Any]:
        """Submit a generic canonical batch to a tool that declares batch support."""
        batch = normalize_batch_request(request, tool_id=tool_id)
        tool = batch["tool_id"]
        route = (get_manifest(tool).get("batch") or {}).get("canonical_routes", {}).get("submit")
        if not route:
            raise ToolContractError("UNSUPPORTED_INPUT", f"{tool} 未声明 canonical batch route")
        method, path = route.split(" ", 1)
        data = _unwrap(self._json_response(self._request(method, self._base(tool) + path, json=batch)))
        if not isinstance(data, dict) or not data.get("batch_id"):
            raise ToolContractError("INTERNAL_ERROR", "batch submit 响应缺少 batch_id")
        return data

    def get_batch(self, tool_id: Any, batch_id: str) -> dict[str, Any]:
        tool = canonical_tool_id(tool_id)
        route = (get_manifest(tool).get("batch") or {}).get("canonical_routes", {}).get("status")
        if not route:
            raise ToolContractError("UNSUPPORTED_INPUT", f"{tool} 不支持 canonical batch")
        method, path = route.split(" ", 1)
        return _unwrap(self._json_response(self._request(method, self._base(tool) + path.format(batch_id=batch_id))))

    def get_batch_result(self, tool_id: Any, batch_id: str) -> dict[str, Any]:
        tool = canonical_tool_id(tool_id)
        route = (get_manifest(tool).get("batch") or {}).get("canonical_routes", {}).get("result")
        if not route:
            raise ToolContractError("UNSUPPORTED_INPUT", f"{tool} 不支持 canonical batch")
        method, path = route.split(" ", 1)
        return _unwrap(self._json_response(self._request(method, self._base(tool) + path.format(batch_id=batch_id))))

    def cancel_batch(self, tool_id: Any, batch_id: str) -> dict[str, Any]:
        tool = canonical_tool_id(tool_id)
        route = (get_manifest(tool).get("batch") or {}).get("canonical_routes", {}).get("cancel")
        if not route:
            raise ToolContractError("UNSUPPORTED_INPUT", f"{tool} 不支持 canonical batch")
        method, path = route.split(" ", 1)
        return _unwrap(self._json_response(self._request(method, self._base(tool) + path.format(batch_id=batch_id))))

    def get_task(self, tool_id: Any, task_id: str) -> dict[str, Any]:
        canonical = canonical_tool_id(tool_id)
        if task_id in self._sync_results:
            return normalize_progress({"status": "SUCCEEDED", "progress_percent": 100}, task_id=task_id)
        execution = get_manifest(canonical)["execution"]
        route = execution.get("canonical_routes", {}).get("status") or execution["legacy_routes"]["status"]
        if not route:
            raise ToolContractError("UNSUPPORTED_INPUT", f"{canonical} 为同步工具，不提供 poll")
        method, path = route.split(" ", 1)
        response = self._request(method, self._base(canonical) + path.format(task_id=task_id))
        data = _unwrap(self._json_response(response))
        return normalize_progress(data if isinstance(data, dict) else {}, task_id=task_id)

    def cancel_task(self, tool_id: Any, task_id: str) -> dict[str, Any]:
        canonical = canonical_tool_id(tool_id)
        execution = get_manifest(canonical)["execution"]
        route = execution.get("canonical_routes", {}).get("cancel") or execution["legacy_routes"]["cancel"]
        if not route:
            return build_error(
                category="UNSUPPORTED_INPUT",
                message=f"{canonical} 当前 legacy 服务不支持安全取消；不得伪造 CANCELLED 状态",
                detail={"tool_id": canonical, "task_id": task_id},
                retryable=False,
            )
        method, path = route.split(" ", 1)
        response = self._request(method, self._base(canonical) + path.format(task_id=task_id))
        return _unwrap(self._json_response(response))

    def get_result(self, tool_id: Any, task_id: str) -> dict[str, Any]:
        canonical = canonical_tool_id(tool_id)
        if task_id in self._sync_results:
            return deepcopy(self._sync_results[task_id])
        task = self.get_task(canonical, task_id)
        if task["status"] != "SUCCEEDED":
            raise ToolContractError("SCIENTIFIC_PRECONDITION_FAILED", "任务尚未成功，不能读取 valid result")
        execution = get_manifest(canonical)["execution"]
        route = execution.get("canonical_routes", {}).get("result") or execution["legacy_routes"]["result"]
        if not route:
            raise ToolContractError("UNSUPPORTED_INPUT", f"{canonical} 未声明结果接口")
        method, path = route.split(" ", 1)
        response = self._request(method, self._base(canonical) + path.format(task_id=task_id, report_id=task_id))
        data = _unwrap(self._json_response(response))
        if (
            isinstance(data, dict)
            and data.get("tool_contract_version") == "1"
            and data.get("status") == "SUCCEEDED"
            and data.get("result_id")
        ):
            return deepcopy(data)
        return build_result_envelope(
            tool_id=canonical,
            task_id=task_id,
            domain_result=data if isinstance(data, dict) else {"value": data},
        )

    def list_artifacts(self, tool_id: Any, task_id: str) -> list[dict[str, Any]]:
        return list(self.get_result(tool_id, task_id).get("artifacts") or [])


__all__ = [
    "LegacyInvocation",
    "UnifiedToolClient",
    "build_legacy_invocation",
]
