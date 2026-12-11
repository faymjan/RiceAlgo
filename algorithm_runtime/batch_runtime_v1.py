"""Generic V1 batch orchestration for services that already own child tasks.

The runtime owns only batch coordination.  A tool supplies the existing
single-task submit/status/result/cancel callbacks and a persistent mapping;
therefore this module does not create a second child task or cancel system.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import threading
import time
import uuid
from typing import Any, Callable, Mapping

from .tool_contract_v1 import batch_request_fingerprint, normalize_batch_request, normalize_status


TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


class BatchRuntimeV1:
    """Bounded, fail-before-start batch executor with pluggable persistence."""

    def __init__(
        self,
        *,
        get_record: Callable[[str], dict[str, Any] | None],
        set_record: Callable[[str, dict[str, Any]], None],
        get_fingerprint: Callable[[str], str | None],
        set_fingerprint: Callable[[str, str], None],
        submit_child: Callable[[dict[str, Any]], str],
        get_child: Callable[[str], Mapping[str, Any] | None],
        get_child_result: Callable[[str], Mapping[str, Any] | None],
        cancel_child: Callable[[str], Any],
        default_artifacts: Callable[[str, Mapping[str, Any]], list[dict[str, Any]]],
        algorithm_commit: Callable[[], str],
        poll_seconds: float = 0.05,
    ) -> None:
        self._get_record = get_record
        self._set_record = set_record
        self._get_fingerprint = get_fingerprint
        self._set_fingerprint = set_fingerprint
        self._submit_child = submit_child
        self._get_child = get_child
        self._get_child_result = get_child_result
        self._cancel_child = cancel_child
        self._default_artifacts = default_artifacts
        self._algorithm_commit = algorithm_commit
        self._poll_seconds = max(0.01, float(poll_seconds))
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    def submit(self, request: Mapping[str, Any]) -> dict[str, Any]:
        normalized = normalize_batch_request(request)
        fingerprint = batch_request_fingerprint(normalized)
        existing_id = self._get_fingerprint(fingerprint)
        if existing_id:
            existing = self._get_record(existing_id)
            if existing is not None:
                return {"batch_id": existing_id, "status": existing.get("status", "QUEUED"), "accepted": True, "idempotent": True}

        batch_id = str(uuid.uuid4())
        generated_at = _now()
        items = []
        for item in normalized["items"]:
            binding = item["inputs"]["sampling_binding"]
            inputs = item["inputs"]
            parameters = item["parameters"]
            items.append({
                "item_id": item["item_id"],
                "field_id": item["field_context"]["field_id"],
                "status": "QUEUED",
                "task_id": None,
                "result_id": None,
                "summary": {},
                "metrics": {},
                "artifacts": [],
                "warnings": [],
                "error": None,
                "provenance": {
                    "field_id": item["field_context"]["field_id"],
                    "season_id": item["field_context"].get("season_id"),
                    "external_sampling_dataset_id": binding["external_dataset_id"],
                    "dataset_checksum": binding["dataset_checksum"],
                    "sampling_date": binding["sampling_date"],
                    "sampling_point_ids": [point["point_id"] for point in binding["points"]],
                    "input_checksum": _hash(inputs),
                    "parameter_snapshot": deepcopy(parameters),
                    "parameter_hash": _hash(parameters),
                    "algorithm_commit": self._algorithm_commit(),
                    "tool_contract_version": "1",
                    "generated_at": generated_at,
                },
                "_item": item,
            })
        record = {
            "batch_id": batch_id,
            "batch_request_id": normalized["batch_request_id"],
            "tool_id": normalized["tool_id"],
            "status": "QUEUED",
            "batch_status": "QUEUED",
            "accepted": True,
            "fingerprint": fingerprint,
            "execution": normalized["execution"],
            "context": normalized["context"],
            "client_metadata": normalized["client_metadata"],
            "items": items,
            "created_at": generated_at,
            "updated_at": generated_at,
            "cancel_requested": False,
        }
        self._set_record(batch_id, record)
        self._set_fingerprint(fingerprint, batch_id)
        thread = threading.Thread(target=self._run, args=(batch_id,), daemon=True)
        with self._lock:
            self._threads[batch_id] = thread
        thread.start()
        return {"batch_id": batch_id, "status": "QUEUED", "accepted": True, "idempotent": False}

    def get(self, batch_id: str) -> dict[str, Any] | None:
        record = self._get_record(batch_id)
        return self._public(record) if record else None

    def get_result(self, batch_id: str) -> dict[str, Any] | None:
        record = self._get_record(batch_id)
        if record is None:
            return None
        public = self._public(record)
        return {
            "tool_contract_version": "1",
            "batch_result_id": f"batch-result-{batch_id}",
            "batch_id": batch_id,
            "task_id": batch_id,
            "status": public["status"],
            "domain_result": {
                "batch_status": public["batch_status"],
                "field_results": public["items"],
                "summary": self._summary(public["items"]),
            },
            "created_at": public["created_at"],
            "updated_at": public["updated_at"],
        }

    def cancel(self, batch_id: str) -> dict[str, Any] | None:
        record = self._get_record(batch_id)
        if record is None:
            return None
        if record.get("status") in TERMINAL:
            return {"batch_id": batch_id, "status": record["status"], "cancel_requested": False, "idempotent": True, "terminal": True}
        record["cancel_requested"] = True
        record["updated_at"] = _now()
        for item in record["items"]:
            task_id = item.get("task_id")
            if task_id and item.get("status") in {"QUEUED", "RUNNING"}:
                self._cancel_child(str(task_id))
        self._set_record(batch_id, record)
        return {"batch_id": batch_id, "status": record.get("status", "RUNNING"), "cancel_requested": True, "idempotent": False, "terminal": False}

    def _run(self, batch_id: str) -> None:
        record = self._get_record(batch_id)
        if record is None:
            return
        record["status"] = "RUNNING"
        record["batch_status"] = "RUNNING"
        record["updated_at"] = _now()
        self._set_record(batch_id, record)
        workers = int(record["execution"]["batch_item_concurrency"])
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tool-batch") as pool:
            futures = [pool.submit(self._run_item, batch_id, item["item_id"]) for item in record["items"]]
            for future in as_completed(futures):
                try:
                    future.result()
                except Exception:
                    # _run_item persists an honest per-item error.  A guard here
                    # prevents an executor exception from faking batch success.
                    pass
        record = self._get_record(batch_id)
        if record is None:
            return
        statuses = [item.get("status") for item in record["items"]]
        if record.get("cancel_requested") and not any(status == "RUNNING" for status in statuses):
            batch_status = "CANCELLED" if not any(status == "SUCCEEDED" for status in statuses) else "PARTIAL_FAILED"
        elif all(status == "SUCCEEDED" for status in statuses):
            batch_status = "SUCCEEDED"
        elif any(status == "SUCCEEDED" for status in statuses):
            batch_status = "PARTIAL_FAILED"
        elif all(status == "CANCELLED" for status in statuses):
            batch_status = "CANCELLED"
        else:
            batch_status = "FAILED"
        record["batch_status"] = batch_status
        record["status"] = "SUCCEEDED" if batch_status in {"SUCCEEDED", "PARTIAL_FAILED"} else batch_status
        record["updated_at"] = _now()
        self._set_record(batch_id, record)

    def _run_item(self, batch_id: str, item_id: str) -> None:
        record = self._get_record(batch_id)
        if record is None:
            return
        item = next((candidate for candidate in record["items"] if candidate["item_id"] == item_id), None)
        if item is None:
            return
        if record.get("cancel_requested"):
            item["status"] = "CANCELLED"
            item["error"] = {"code": "BATCH_CANCELLED", "message": "batch 在 child 启动前已取消"}
            record["updated_at"] = _now()
            self._set_record(batch_id, record)
            return
        try:
            item["status"] = "RUNNING"
            record["updated_at"] = _now()
            self._set_record(batch_id, record)
            task_id = self._submit_child(deepcopy(item["_item"]))
            item["task_id"] = task_id
            while True:
                current = self._get_record(batch_id)
                if current and current.get("cancel_requested"):
                    self._cancel_child(task_id)
                child = self._get_child(task_id) or {}
                status = normalize_status(child.get("status") or "RUNNING")
                if status in TERMINAL:
                    break
                time.sleep(self._poll_seconds)
            item["status"] = status
            if status == "SUCCEEDED":
                result = dict(self._get_child_result(task_id) or {})
                item["result_id"] = result.get("result_id") or result.get("report_id") or task_id
                item["summary"] = result.get("summary") or {"report_id": result.get("report_id")}
                item["metrics"] = result.get("metrics") or {}
                item["artifacts"] = result.get("artifacts") or self._default_artifacts(task_id, result)
                item["warnings"] = result.get("warnings") or []
            else:
                item["error"] = {"code": child.get("error_code") or ("BATCH_CANCELLED" if status == "CANCELLED" else "CHILD_TASK_FAILED"), "message": child.get("error") or child.get("message") or "child task failed"}
        except Exception as exc:
            item["status"] = "FAILED"
            item["error"] = {"code": "CHILD_TASK_FAILED", "message": str(exc)}
        finally:
            record = self._get_record(batch_id) or record
            existing = next((candidate for candidate in record["items"] if candidate["item_id"] == item_id), None)
            if existing is not None:
                existing.update(item)
            record["updated_at"] = _now()
            self._set_record(batch_id, record)

    @staticmethod
    def _summary(items: list[dict[str, Any]]) -> dict[str, int]:
        return {"succeeded_field_count": sum(item.get("status") == "SUCCEEDED" for item in items), "failed_field_count": sum(item.get("status") == "FAILED" for item in items), "cancelled_field_count": sum(item.get("status") == "CANCELLED" for item in items), "artifact_count": sum(len(item.get("artifacts") or []) for item in items)}

    @staticmethod
    def _public(record: dict[str, Any]) -> dict[str, Any]:
        public = deepcopy(record)
        for item in public.get("items", []):
            item.pop("_item", None)
        return public
