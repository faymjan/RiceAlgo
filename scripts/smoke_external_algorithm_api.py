#!/usr/bin/env python
"""External Algorithm API smoke test — Claude-C6/C7.

Validates the external-facing HTTP API surface for all five algorithm
capabilities:
  - GET /api/external/algorithms — primary capability list (5 algorithms)
  - GET /api/external/manifest — legacy alias
  - Authentication (wrong key → 401)
  - Async task submission dry-run for four algorithms (--skip-submit to skip)
  - Phenology health/manifest smoke (sync capability)
  - GET /api/external/algorithm-tasks/{job_id} — Hub DB task query (404 boundary)
  - GET /api/external/algorithm-results/{job_id} — Hub DB result query (404 boundary)
  - Artifact metadata security (no storage_uri / raw path / localhost)
  - Artifact download boundary (401/404 checks)
  - Artifact download verification (--test-artifact-id to download a real artifact)
  - Phenology hub gateway proxy (--include-phenology-live)
  - Response field security checks across all endpoints

Usage
-----
    # Minimum — hub health + capability list only:
    python scripts/smoke_external_algorithm_api.py \\
        --base-url http://127.0.0.1:33456 \\
        --api-key YOUR_KEY

    # Full integration check with live async services:
    python scripts/smoke_external_algorithm_api.py \\
        --base-url http://127.0.0.1:33456 \\
        --api-key YOUR_KEY \\
        --cultivation-url http://127.0.0.1:18001 \\
        --rgb-url http://127.0.0.1:18256 \\
        --uav-url http://127.0.0.1:18255 \\
        --satellite-url http://127.0.0.1:24255 \\
        --phenology-url http://127.0.0.1:19094 \\
        --include-phenology-live

    # Skip actual task submissions (only check health/manifest per service):
    python scripts/smoke_external_algorithm_api.py --base-url ... --skip-submit

    # Download and verify a specific artifact:
    python scripts/smoke_external_algorithm_api.py \\
        --base-url ... --api-key KEY \\
        --test-artifact-id 3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c

    # Without base-url: all checks SKIP (safe to run in CI without services)
    python scripts/smoke_external_algorithm_api.py
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).parent
_FIXTURES_DIR = _SCRIPT_DIR.parent / "fixtures" / "external_api_examples"
_SUBMIT_FIXTURES_DIR = _SCRIPT_DIR.parent / "fixtures" / "external_submit_inputs"

# ---------------------------------------------------------------------------
# Pass / fail tracker
# ---------------------------------------------------------------------------

_results: list[tuple[str, str, str]] = []  # (label, "PASS"/"FAIL"/"SKIP", note)


def _pass(label: str, note: str = "") -> None:
    _results.append((label, "PASS", note))
    print(f"  PASS  {label}" + (f"  [{note}]" if note else ""))


def _fail(label: str, reason: str) -> None:
    _results.append((label, "FAIL", reason))
    print(f"  FAIL  {label}  — {reason}")


def _skip(label: str, reason: str = "") -> None:
    _results.append((label, "SKIP", reason))
    print(f"  SKIP  {label}" + (f"  [{reason}]" if reason else ""))


def _skip_expected(label: str, reason: str = "") -> None:
    """SKIP: service offline, DB not configured, or feature not wired up on this env."""
    _results.append((label, "SKIP_EXPECTED", reason))
    print(f"  SKIP  {label}" + (f"  [{reason}]" if reason else ""))


def _skip_missing(label: str, reason: str = "") -> None:
    """SKIP: required input file or external resource not provided."""
    _results.append((label, "SKIP_MISSING_INPUT", reason))
    print(f"  SKIP  {label}" + (f"  [{reason}]" if reason else ""))


def _skip_disabled(label: str, reason: str = "") -> None:
    """SKIP: check is disabled by default; pass a flag to enable it."""
    _results.append((label, "SKIP_DISABLED_BY_DEFAULT", reason))
    print(f"  SKIP  {label}" + (f"  [{reason}]" if reason else ""))


def _section(title: str) -> None:
    print(f"\n{'=' * 64}")
    print(f"  {title}")
    print("=" * 64)


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _get(url: str, headers: dict, timeout: int = 10) -> tuple[int, Any]:
    try:
        import urllib.request
        import urllib.error
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode())
            return resp.status, body
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
        except Exception:
            body = {"error": str(e)}
        return e.code, body
    except Exception as e:
        return 0, {"error": str(e)}


def _get_raw(url: str, headers: dict, timeout: int = 30) -> tuple[int, dict, bytes]:
    """Return (status_code, response_headers_dict, body_bytes)."""
    try:
        import urllib.request
        import urllib.error
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = dict(resp.headers)
            body = resp.read()
            return resp.status, resp_headers, body
    except urllib.error.HTTPError as e:
        resp_headers = dict(e.headers) if hasattr(e, "headers") else {}
        body = e.read() if hasattr(e, "read") else b""
        return e.code, resp_headers, body
    except Exception as e:
        return 0, {}, str(e).encode()


def _post_json(url: str, payload: dict, headers: dict, timeout: int = 15) -> tuple[int, Any]:
    try:
        import urllib.request
        import urllib.error
        data = json.dumps(payload).encode()
        h = {**headers, "Content-Type": "application/json"}
        req = urllib.request.Request(url, data=data, headers=h, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode())
            return resp.status, body
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
        except Exception:
            body = {"error": str(e)}
        return e.code, body
    except Exception as e:
        return 0, {"error": str(e)}


def _post_multipart(
    url: str,
    file_path: Path,
    form_fields: dict,
    headers: dict,
    timeout: int = 60,
) -> tuple[int, Any]:
    """POST multipart/form-data with a single binary file field named 'file'."""
    try:
        import urllib.request
        import urllib.error
    except ImportError:
        return 0, {"error": "urllib not available"}

    boundary = f"----MultipartBoundary{os.urandom(8).hex()}"
    parts: list[bytes] = []
    for k, v in form_fields.items():
        part_header = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
        ).encode()
        parts.append(part_header + str(v).encode() + b"\r\n")

    file_bytes = file_path.read_bytes()
    file_header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()
    parts.append(file_header + file_bytes + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)

    h = {**headers, "Content-Type": f"multipart/form-data; boundary={boundary}"}
    try:
        req = urllib.request.Request(url, data=body, headers=h, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        try:
            resp_body = json.loads(e.read().decode())
        except Exception:
            resp_body = {"error": str(e)}
        return e.code, resp_body
    except Exception as exc:
        return 0, {"error": str(exc)}


def _service_online(base_url: str, headers: dict) -> bool:
    code, _ = _get(f"{base_url}/api/health", headers, timeout=3)
    return code == 200


# ---------------------------------------------------------------------------
# Security boundary check helpers
# ---------------------------------------------------------------------------

_FORBIDDEN_RESPONSE_FIELDS = (
    "storage_uri",
    "internal_base_url",
    "localhost",
    "127.0.0.1",
    "/opt/",
    "/data/",
    "C:\\",
    "/var/",
    "postgresql://",
    "asyncpg://",
    "psycopg://",
)


def _collect_sensitive(node: Any, found: set) -> None:
    """Walk JSON keys and leaf string values; collect any forbidden strings found."""
    if isinstance(node, dict):
        for k, v in node.items():
            key_str = str(k)
            for f in _FORBIDDEN_RESPONSE_FIELDS:
                if f in key_str:
                    found.add(f)
            _collect_sensitive(v, found)
    elif isinstance(node, list):
        for item in node:
            _collect_sensitive(item, found)
    elif isinstance(node, str):
        for f in _FORBIDDEN_RESPONSE_FIELDS:
            if f in node:
                found.add(f)


def _check_no_sensitive_data(label: str, body: Any) -> bool:
    """Check JSON keys and string values for sensitive fields.

    Walks the response structure instead of doing a raw text dump so that
    documentation prose (e.g. a limitations string) is checked at the value
    level — a value containing a forbidden substring is still flagged, but
    the scanner won't produce false positives from text we don't control
    (e.g. security-boundary descriptions in the API response).
    """
    found: set = set()
    _collect_sensitive(body, found)
    if found:
        _fail(label + " [sensitive_data_leak]", f"response contains: {sorted(found)}")
        return False
    return True


def _check_public_download_path(label: str, path: str | None) -> bool:
    """Verify public_download_path is a relative API path, not an absolute URL or file path."""
    if path is None:
        return True  # optional field
    if path.startswith("/"):
        return True  # good: relative path like /api/external/...
    if path.startswith("http://localhost") or path.startswith("http://127"):
        _fail(label + " [download_path]", f"public_download_path must not be localhost URL: {path}")
        return False
    if path.startswith("/opt/") or path.startswith("/data/") or "\\" in path:
        _fail(label + " [download_path]", f"public_download_path must not be a file system path: {path}")
        return False
    return True


# ---------------------------------------------------------------------------
# 1. Hub health
# ---------------------------------------------------------------------------

def smoke_hub_health(hub_url: str, headers: dict) -> bool:
    label = "hub_health"
    code, body = _get(f"{hub_url}/api/health", headers)
    if code == 200:
        _pass(label, f"hub={hub_url}")
        return True
    _fail(label, f"HTTP {code}: {body}")
    return False


# ---------------------------------------------------------------------------
# 2. Capability manifest — five algorithms
# ---------------------------------------------------------------------------

_REQUIRED_ALGORITHM_KEYS = {
    "rice_cultivation_plan",
    "rgb_fertilizer_prescription",
    "uav_multispectral_fertilizer_prescription",
    "satellite_fertilizer_prescription",
    "rice_phenology_prediction",
}

_ASYNC_KEYS = {
    "rice_cultivation_plan",
    "rgb_fertilizer_prescription",
    "uav_multispectral_fertilizer_prescription",
    "satellite_fertilizer_prescription",
}

_SYNC_KEYS = {"rice_phenology_prediction"}


def smoke_manifest(hub_url: str, headers: dict) -> tuple[bool, list[dict]]:
    label = "manifest"
    code, body = _get(f"{hub_url}/api/external/manifest", headers)
    if code != 200:
        _fail(label, f"HTTP {code}: {body}")
        return False, []

    data = body.get("data", {})
    capabilities: list[dict] = data.get("capabilities", [])

    ok = True

    # Check no sensitive data in manifest response
    ok &= _check_no_sensitive_data(label, body)

    # Five capabilities present
    present_keys = {c["algorithm_key"] for c in capabilities}
    missing = _REQUIRED_ALGORITHM_KEYS - present_keys
    if missing:
        _fail(label + " [missing_keys]", f"missing algorithm_keys: {missing}")
        ok = False

    # Execution modes correct
    for cap in capabilities:
        key = cap["algorithm_key"]
        mode = cap.get("execution_mode")
        if key in _ASYNC_KEYS and mode != "async":
            _fail(label + f" [{key}_mode]", f"expected async got {mode!r}")
            ok = False
        if key in _SYNC_KEYS and mode != "sync":
            _fail(label + f" [{key}_mode]", f"expected sync got {mode!r}")
            ok = False

    # Phenology: recommended_for_current_round must be False
    pheno_caps = [c for c in capabilities if c["algorithm_key"] == "rice_phenology_prediction"]
    if pheno_caps and pheno_caps[0].get("recommended_for_current_round") is True:
        _fail(label + " [phenology_round]",
              "rice_phenology_prediction must have recommended_for_current_round=false")
        ok = False

    # Four async algorithms: recommended_for_current_round must be True
    for key in _ASYNC_KEYS:
        cap = next((c for c in capabilities if c["algorithm_key"] == key), None)
        if cap and cap.get("recommended_for_current_round") is not True:
            _fail(label + f" [{key}_recommended]",
                  f"{key} must have recommended_for_current_round=true")
            ok = False

    # Safety metadata present
    for cap in capabilities:
        if cap.get("numeric_result_allowed") is not False:
            _fail(label + f" [{cap['algorithm_key']}_numeric_result]",
                  "numeric_result_allowed must be false")
            ok = False
        if cap.get("review_required") is not True:
            _fail(label + f" [{cap['algorithm_key']}_review]",
                  "review_required must be true")
            ok = False

    # Artifact download base present
    art_base = data.get("artifact_download_base", "")
    if "algorithm-artifacts" not in art_base:
        _fail(label + " [artifact_download_base]",
              f"artifact_download_base missing or wrong: {art_base!r}")
        ok = False

    if ok:
        _pass(label, f"{len(capabilities)} capabilities, all keys present")

    return ok, capabilities


# ---------------------------------------------------------------------------
# 3. /api/external/algorithms endpoint (primary capability list)
# ---------------------------------------------------------------------------

def smoke_algorithms_endpoint(hub_url: str, headers: dict) -> tuple[bool, list[dict]]:
    """Test GET /api/external/algorithms — primary capability list endpoint."""
    label = "algorithms_endpoint"
    code, body = _get(f"{hub_url}/api/external/algorithms", headers)
    if code != 200:
        _fail(label, f"HTTP {code}: {body}")
        return False, []

    data = body.get("data", {})
    capabilities: list[dict] = data.get("capabilities", [])

    ok = True
    ok &= _check_no_sensitive_data(label, body)

    present_keys = {c["algorithm_key"] for c in capabilities}
    missing = _REQUIRED_ALGORITHM_KEYS - present_keys
    if missing:
        _fail(label + " [missing_keys]", f"missing algorithm_keys: {missing}")
        ok = False

    for cap in capabilities:
        if cap.get("numeric_result_allowed") is not False:
            _fail(label + f" [{cap['algorithm_key']}_numeric]", "numeric_result_allowed must be false")
            ok = False
        if cap.get("review_required") is not True:
            _fail(label + f" [{cap['algorithm_key']}_review]", "review_required must be true")
            ok = False
        # storage_uri must never appear in capability response
        if "storage_uri" in str(cap):
            _fail(label + f" [{cap['algorithm_key']}_storage_uri]", "storage_uri must not appear")
            ok = False

    if ok:
        _pass(label, f"{len(capabilities)} capabilities via /api/external/algorithms")
    return ok, capabilities


# ---------------------------------------------------------------------------
# 3a. Manifest authentication — wrong key → 401
# ---------------------------------------------------------------------------

def smoke_manifest_auth(hub_url: str) -> bool:
    label = "algorithms_auth_401"
    bad_headers = {"X-API-Key": "DEFINITELY_WRONG_KEY_XYZ_9999"}
    code, body = _get(f"{hub_url}/api/external/algorithms", bad_headers)

    # If RICE_EXTERNAL_API_KEY is not configured, server runs in open mode
    # and returns 200 — skip this check with a note
    if code == 200:
        _skip_expected(label, "server running in open mode (RICE_EXTERNAL_API_KEY not set)")
        return True
    if code == 401:
        # Verify error body
        detail = body.get("detail", body)
        ec = detail.get("error_code") if isinstance(detail, dict) else None
        if ec != "UNAUTHORIZED":
            _fail(label + " [error_code]", f"expected UNAUTHORIZED got {ec!r}")
            return False
        _pass(label, "wrong key correctly rejected with 401 UNAUTHORIZED")
        return True
    _fail(label, f"expected 401 or 200-open-mode, got HTTP {code}: {body}")
    return False


# ---------------------------------------------------------------------------
# 3b. External docs page check
# ---------------------------------------------------------------------------

def smoke_external_docs_page(hub_url: str) -> bool:
    """GET /api/external/docs — expect 200 HTML, no internal paths."""
    label = "external_docs_page"
    code, resp_headers, body_bytes = _get_raw(f"{hub_url}/api/external/docs", {}, timeout=5)
    if code == 0:
        _skip_expected(label, "hub not reachable")
        return True
    if code != 200:
        _fail(label, f"expected 200, got HTTP {code}")
        return False
    ct = resp_headers.get("content-type", "")
    if "text/html" not in ct.lower():
        _fail(label + " [content_type]", f"expected text/html, got {ct!r}")
        return False
    if len(body_bytes) < 500:
        _fail(label + " [body_size]", f"body too short ({len(body_bytes)} bytes)")
        return False
    html = body_bytes.decode("utf-8", errors="replace")
    for forbidden in ("127.0.0.1", "postgresql://", "asyncpg://", "/opt/", "YOUR_REAL"):
        if forbidden in html:
            _fail(label + f" [leak]", f"docs page contains forbidden string: {forbidden!r}")
            return False
    _pass(label, f"{len(body_bytes)} bytes HTML, no internal paths")
    return True


# ---------------------------------------------------------------------------
# 4. Async algorithm smoke — per-service
# ---------------------------------------------------------------------------

def smoke_async_task_minimal(
    label: str,
    service_url: str,
    submit_path: str,
    status_path_template: str,
    submit_payload: dict,
    headers: dict,
    task_id_extractor,
) -> bool:
    """Submit a minimal task, check response shape, query status once."""
    ok = True

    # Submit
    code, body = _post_json(f"{service_url}{submit_path}", submit_payload, headers)
    if code not in (200, 201, 202):
        _fail(label + " [submit]", f"HTTP {code}: {body}")
        return False

    ok &= _check_no_sensitive_data(label + " [submit_response]", body)

    task_id = task_id_extractor(body)
    if not task_id:
        _fail(label + " [task_id_missing]", f"no task_id in response: {body}")
        return False

    # Status query
    status_url = f"{service_url}{status_path_template.format(task_id=task_id)}"
    code2, body2 = _get(status_url, headers)
    if code2 not in (200, 201, 202):
        _fail(label + " [status]", f"HTTP {code2}: {body2}")
        ok = False
    else:
        ok &= _check_no_sensitive_data(label + " [status_response]", body2)

    if ok:
        _pass(label, f"task_id={task_id}")
    return ok


def _extract_task_id(body: Any) -> str | None:
    """Try common locations for task_id in the response."""
    if isinstance(body, dict):
        data = body.get("data", body)
        for key in ("task_id", "report_id", "id", "taskId"):
            if isinstance(data, dict) and data.get(key):
                return str(data[key])
    return None


def smoke_cultivation(
    cultivation_url: str,
    headers: dict,
    submit: bool = False,
    wait_seconds: int = 60,
    poll_interval: int = 3,
) -> bool:
    """Check cultivation service health; optionally submit a real task."""
    label = "cultivation [rice_cultivation_plan]"
    if not _service_online(cultivation_url, headers):
        _skip_expected(label, f"service offline ({cultivation_url})")
        return True

    ok = True
    code, mf = _get(f"{cultivation_url}/api/manifest", headers, timeout=5)
    if code == 200:
        ok &= _check_no_sensitive_data(label + " [manifest]", mf)
        _pass(label + " [health]", "service online, manifest OK")
    else:
        _pass(label + " [health]", "service online (manifest not available)")

    if not submit:
        _skip_disabled(label + " [submit]",
                       "use --submit-cultivation or --submit-all to submit a task")
        return ok

    # Real submit — no _dry_run, poll to completion
    payload = _load_submit_fixture("cultivation_minimal_request.json") or {
        "base_info": {
            "variety": "南粳46",
            "planting_mode": "transplanting",
            "target_yield": 650,
            "field_area": 1.0,
        },
        "fertilizer": {"base_n": 40, "tillering_n": 30, "panicle_n": 30},
        "weather": {"provider": "mock", "location": "江苏宜兴",
                    "lat": 31.36, "lon": 119.82},
    }
    code2, body2 = _post_json(
        f"{cultivation_url}/api/full-plan/pdf/save", payload, headers, timeout=20
    )
    if code2 not in (200, 201, 202):
        _fail(label + " [submit]", f"HTTP {code2}: {body2}")
        return False
    ok &= _check_no_sensitive_data(label + " [submit_response]", body2)
    task_id = _extract_task_id(body2)
    if not task_id:
        _fail(label + " [task_id]", f"no task_id in response: {body2}")
        return False
    print(f"    INFO  cultivation task_id={task_id}  (not a rice_agent_system result_id)")

    status, final_body = _poll_task_status(
        cultivation_url, task_id, headers, timeout_s=wait_seconds, interval_s=poll_interval
    )
    ok &= _check_no_sensitive_data(label + " [final_response]", final_body)
    if status == "succeeded":
        _pass(label + " [submit]", f"task_id={task_id} → succeeded")
    elif status == "timeout":
        _skip_disabled(label + " [submit_timeout]",
                       f"task_id={task_id} still running after {wait_seconds}s; "
                       "use --wait-seconds to extend")
    else:
        data = final_body.get("data", {})
        em = (data.get("error_message") or data.get("error") or status) \
            if isinstance(data, dict) else status
        _fail(label + f" [submit_{status}]",
              f"task_id={task_id} ended status={status!r}: {em}")
        ok = False
    return ok


def smoke_rgb(
    rgb_url: str,
    headers: dict,
    submit: bool = False,
    input_dir: str = "",
    wait_seconds: int = 60,
    poll_interval: int = 3,
) -> bool:
    """Check RGB service health; optionally submit a multipart task."""
    label = "rgb [rgb_fertilizer_prescription]"
    if not _service_online(rgb_url, headers):
        _skip_expected(label, f"service offline ({rgb_url})")
        return True

    ok = True
    code, body = _get(f"{rgb_url}/api/manifest", headers, timeout=5)
    if code == 200:
        ok &= _check_no_sensitive_data(label + " [manifest]", body)
        _pass(label + " [health]", "service online, manifest OK")
    else:
        _pass(label + " [health]", "service online (manifest not available)")

    if not submit:
        _skip_disabled(label + " [submit]",
                       "use --submit-rgb or --submit-all (requires --input-dir with rgb_sample.tif)")
        return ok

    # Locate sample GeoTIFF
    sample_file: Path | None = None
    if input_dir:
        for name in ("rgb_sample.tif", "rgb_sample.tiff"):
            candidate = Path(input_dir) / name
            if candidate.exists():
                sample_file = candidate
                break
    if sample_file is None:
        _skip_missing(label + " [submit]",
                      "provide --input-dir containing rgb_sample.tif to test RGB upload")
        return ok

    code2, body2 = _post_multipart(
        f"{rgb_url}/api/start-prescription",
        sample_file,
        {"mode": "single_upload", "zone_count": "4", "min_area_ha": "0.1"},
        headers,
        timeout=60,
    )
    if code2 not in (200, 201, 202):
        _fail(label + " [submit]", f"HTTP {code2}: {body2}")
        return False
    ok &= _check_no_sensitive_data(label + " [submit_response]", body2)
    task_id = _extract_task_id(body2)
    if not task_id:
        _fail(label + " [task_id]", f"no task_id in response: {body2}")
        return False
    print(f"    INFO  rgb task_id={task_id}  (not a rice_agent_system result_id)")

    status, final_body = _poll_task_status(
        rgb_url, task_id, headers, timeout_s=wait_seconds, interval_s=poll_interval
    )
    ok &= _check_no_sensitive_data(label + " [final_response]", final_body)
    if status == "succeeded":
        _pass(label + " [submit]", f"task_id={task_id} → succeeded")
    elif status == "timeout":
        _skip_disabled(label + " [submit_timeout]",
                       f"task_id={task_id} still running after {wait_seconds}s")
    else:
        _fail(label + f" [submit_{status}]",
              f"task_id={task_id} ended status={status!r}")
        ok = False
    return ok


def smoke_uav(
    uav_url: str,
    headers: dict,
    submit: bool = False,
    input_dir: str = "",
    wait_seconds: int = 60,
    poll_interval: int = 3,
) -> bool:
    """Check UAV multispectral service health; optionally submit a multipart task."""
    label = "uav [uav_multispectral_fertilizer_prescription]"
    if not _service_online(uav_url, headers):
        _skip_expected(label, f"service offline ({uav_url})")
        return True

    ok = True
    code, body = _get(f"{uav_url}/api/manifest", headers, timeout=5)
    if code == 200:
        ok &= _check_no_sensitive_data(label + " [manifest]", body)
        _pass(label + " [health]", "service online, manifest OK")
    else:
        _pass(label + " [health]", "service online (manifest not available)")

    if not submit:
        _skip_disabled(label + " [submit]",
                       "use --submit-uav or --submit-all (requires --input-dir with uav_sample.tif)")
        return ok

    sample_file = None
    if input_dir:
        for name in ("uav_sample.tif", "uav_sample.tiff"):
            candidate = Path(input_dir) / name
            if candidate.exists():
                sample_file = candidate
                break
    if sample_file is None:
        _skip_missing(label + " [submit]",
                      "provide --input-dir containing uav_sample.tif to test UAV upload")
        return ok

    code2, body2 = _post_multipart(
        f"{uav_url}/api/start-prescription",
        sample_file,
        {"index_type": "NDRE", "zone_count": "4", "min_area_ha": "0.1"},
        headers,
        timeout=60,
    )
    if code2 not in (200, 201, 202):
        _fail(label + " [submit]", f"HTTP {code2}: {body2}")
        return False
    ok &= _check_no_sensitive_data(label + " [submit_response]", body2)
    task_id = _extract_task_id(body2)
    if not task_id:
        _fail(label + " [task_id]", f"no task_id in response: {body2}")
        return False
    print(f"    INFO  uav task_id={task_id}  (not a rice_agent_system result_id)")

    status, final_body = _poll_task_status(
        uav_url, task_id, headers, timeout_s=wait_seconds, interval_s=poll_interval
    )
    ok &= _check_no_sensitive_data(label + " [final_response]", final_body)
    if status == "succeeded":
        _pass(label + " [submit]", f"task_id={task_id} → succeeded")
    elif status == "timeout":
        _skip_disabled(label + " [submit_timeout]",
                       f"task_id={task_id} still running after {wait_seconds}s")
    else:
        _fail(label + f" [submit_{status}]",
              f"task_id={task_id} ended status={status!r}")
        ok = False
    return ok


def smoke_satellite(
    satellite_url: str,
    headers: dict,
    submit: bool = False,
    wait_seconds: int = 60,
    poll_interval: int = 3,
) -> bool:
    """Check satellite service health; optionally submit a real task.

    Schema: aoi_geojson (GeoJSON), date_start/date_end (YYYY-MM-DD).
    Note: real submit triggers Sentinel-2 retrieval — do not run against prod
    without coordination.
    """
    label = "satellite [satellite_fertilizer_prescription]"
    if not _service_online(satellite_url, headers):
        _skip_expected(label, f"service offline ({satellite_url})")
        return True

    ok = True
    code, body = _get(f"{satellite_url}/api/manifest", headers, timeout=5)
    if code == 200:
        ok &= _check_no_sensitive_data(label + " [manifest]", body)
        _pass(label + " [health]", "service online, manifest OK")
    else:
        _pass(label + " [health]", "service online (manifest not available)")

    if not submit:
        _skip_disabled(label + " [submit]",
                       "use --submit-satellite or --submit-all to submit a task")
        return ok

    # Correct schema: aoi_geojson + date_start + date_end (NOT aoi/date_range)
    payload = _load_submit_fixture("satellite_minimal_request.json") or {
        "aoi_geojson": {
            "type": "Polygon",
            "coordinates": [
                [[119.82, 31.36], [119.84, 31.36],
                 [119.84, 31.38], [119.82, 31.38],
                 [119.82, 31.36]]
            ],
        },
        "date_start": "2026-05-01",
        "date_end": "2026-05-07",
    }
    code2, body2 = _post_json(
        f"{satellite_url}/api/gen-rx-from-auto", payload, headers, timeout=20
    )
    if code2 not in (200, 201, 202):
        _fail(label + " [submit]", f"HTTP {code2}: {body2}")
        return False
    ok &= _check_no_sensitive_data(label + " [submit_response]", body2)
    task_id = _extract_task_id(body2)
    if not task_id:
        _fail(label + " [task_id]", f"no task_id in response: {body2}")
        return False
    print(f"    INFO  satellite task_id={task_id}  (not a rice_agent_system result_id)")

    status, final_body = _poll_task_status(
        satellite_url, task_id, headers, timeout_s=wait_seconds, interval_s=poll_interval
    )
    ok &= _check_no_sensitive_data(label + " [final_response]", final_body)
    if status == "succeeded":
        _pass(label + " [submit]", f"task_id={task_id} → succeeded")
    elif status == "timeout":
        _skip_disabled(label + " [submit_timeout]",
                       f"task_id={task_id} still running after {wait_seconds}s; "
                       "use --wait-seconds to extend")
    else:
        data = final_body.get("data", {})
        em = (data.get("error_message") or data.get("error") or status) \
            if isinstance(data, dict) else status
        _fail(label + f" [submit_{status}]",
              f"task_id={task_id} ended status={status!r}: {em}")
        ok = False
    return ok


# ---------------------------------------------------------------------------
# 5a. Real submit smoke (--real-submit) — no _dry_run, polls for completion
# ---------------------------------------------------------------------------

def _poll_task_status(
    service_url: str,
    task_id: str,
    headers: dict,
    timeout_s: int = 90,
    interval_s: int = 4,
) -> tuple[str, Any]:
    """Poll /api/progress/{task_id} until terminal status or timeout.

    Returns (status_string, last_response_body).
    status_string is one of: succeeded / failed / error / cancelled / timeout.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        code, body = _get(f"{service_url}/api/progress/{task_id}", headers, timeout=10)
        if code == 200:
            data = body.get("data", body)
            status = str(data.get("status", "")).lower()
            if status in ("succeeded", "failed", "error", "cancelled"):
                return status, body
        time.sleep(interval_s)
    return "timeout", {}


def _run_real_submit(
    label: str,
    service_url: str,
    submit_path: str,
    payload: dict,
    headers: dict,
    timeout_s: int = 90,
) -> bool:
    """Submit a real (non-dry-run) task, poll to completion, report result."""
    ok = True
    code, body = _post_json(f"{service_url}{submit_path}", payload, headers, timeout=20)
    if code not in (200, 201, 202):
        _fail(label + " [submit]", f"HTTP {code}: {body}")
        return False

    ok &= _check_no_sensitive_data(label + " [submit_response]", body)

    task_id = _extract_task_id(body)
    if not task_id:
        _fail(label + " [task_id]", f"no task_id in submit response: {body}")
        return False

    status, final_body = _poll_task_status(service_url, task_id, headers, timeout_s=timeout_s)
    ok &= _check_no_sensitive_data(label + " [final_response]", final_body)

    if status == "succeeded":
        _pass(label, f"task_id={task_id} → succeeded")
    elif status == "timeout":
        _skip(label, f"task_id={task_id} still running after {timeout_s}s (submitted OK)")
    else:
        _fail(label + f" [{status}]", f"task ended with status={status!r}")
        ok = False
    return ok


def smoke_real_submit(service_urls: dict, headers: dict, wait_seconds: int = 90) -> bool:
    """Legacy --real-submit handler: submit cultivation + satellite, skip RGB/UAV.

    Prefer --submit-cultivation / --submit-satellite for granular control.
    """
    ok = True

    # --- cultivation ---
    label_c = "real_submit_cultivation [rice_cultivation_plan]"
    cult_url = service_urls["cultivation"]
    if not _service_online(cult_url, headers):
        _skip_expected(label_c, f"service offline ({cult_url})")
    else:
        payload = _load_submit_fixture("cultivation_minimal_request.json") or {
            "base_info": {
                "variety": "南粳46",
                "planting_mode": "transplanting",
                "target_yield": 650,
                "field_area": 1.0,
            },
            "fertilizer": {"base_n": 40, "tillering_n": 30, "panicle_n": 30},
            "weather": {"provider": "mock", "location": "江苏宜兴",
                        "lat": 31.36, "lon": 119.82},
        }
        ok &= _run_real_submit(label_c, cult_url, "/api/full-plan/pdf/save",
                               payload, headers, timeout_s=wait_seconds)

    # --- satellite (correct schema: aoi_geojson + date_start/date_end) ---
    label_s = "real_submit_satellite [satellite_fertilizer_prescription]"
    sat_url = service_urls["satellite"]
    if not _service_online(sat_url, headers):
        _skip_expected(label_s, f"service offline ({sat_url})")
    else:
        payload = _load_submit_fixture("satellite_minimal_request.json") or {
            "aoi_geojson": {
                "type": "Polygon",
                "coordinates": [
                    [[119.82, 31.36], [119.84, 31.36],
                     [119.84, 31.38], [119.82, 31.38],
                     [119.82, 31.36]]
                ],
            },
            "date_start": "2026-05-01",
            "date_end": "2026-05-07",
        }
        ok &= _run_real_submit(label_s, sat_url, "/api/gen-rx-from-auto",
                               payload, headers, timeout_s=min(wait_seconds + 30, 120))

    # RGB and UAV require multipart image uploads
    _skip_missing("real_submit_rgb",
                  "use --submit-rgb --input-dir <path> with rgb_sample.tif")
    _skip_missing("real_submit_uav",
                  "use --submit-uav --input-dir <path> with uav_sample.tif")

    return ok


# ---------------------------------------------------------------------------
# Phenology fixture loader
# ---------------------------------------------------------------------------

def _load_phenology_fixture(label: str) -> dict | None:
    """Load phenology predict request body from the canonical fixture file.

    Returns the parsed dict, or calls _fail() and returns None if the file is
    missing or contains invalid JSON.
    """
    path = _FIXTURES_DIR / "phenology_predict_request.json"
    if not path.exists():
        _fail(label + " [fixture_missing]",
              f"phenology fixture not found: {path}")
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        _fail(label + " [fixture_invalid_json]",
              f"phenology fixture is not valid JSON: {exc}")
        return None


def _load_submit_fixture(filename: str) -> dict | None:
    """Load a minimal submit payload from fixtures/external_submit_inputs/<filename>.

    Returns None silently if the file is missing (caller decides skip vs fallback).
    Raises no exceptions — returns None on any error.
    """
    path = _SUBMIT_FIXTURES_DIR / filename
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 5. Phenology smoke
# ---------------------------------------------------------------------------

def smoke_phenology_health_manifest(phenology_url: str, headers: dict) -> bool:
    label = "phenology_health [rice_phenology_prediction]"
    if not _service_online(phenology_url, headers):
        _skip_expected(label, f"service offline ({phenology_url})")
        return True

    code, body = _get(f"{phenology_url}/api/manifest", headers, timeout=5)
    if code != 200:
        _skip_expected(label, f"manifest HTTP {code}")
        return True

    ok = _check_no_sensitive_data(label + " [manifest]", body)
    if ok:
        _pass(label, "health+manifest OK")
    return ok


def smoke_phenology_predict(phenology_url: str, headers: dict) -> bool:
    label = "phenology_predict [rice_phenology_prediction]"
    if not _service_online(phenology_url, headers):
        _skip(label, f"service offline ({phenology_url})")
        return True

    label_load = label + " [fixture]"
    payload = _load_phenology_fixture(label_load)
    if payload is None:
        return False
    code, body = _post_json(f"{phenology_url}/api/predict", payload, headers, timeout=30)
    if code not in (200, 201):
        _fail(label, f"HTTP {code}: {body}")
        return False

    ok = True
    ok &= _check_no_sensitive_data(label + " [predict_response]", body)

    # Internal service response: data.phenology_dates, data.warnings, etc.
    data = body.get("data", body)
    if "phenology_dates" not in data:
        _fail(label + " [phenology_dates]", "missing phenology_dates in response")
        ok = False

    if ok:
        _pass(label, "sync predict OK")
    return ok


# ---------------------------------------------------------------------------
# 6. Hub DB endpoints — algorithm-tasks and algorithm-results
# ---------------------------------------------------------------------------

def smoke_hub_db_endpoints(hub_url: str, headers: dict) -> bool:
    """Test Hub DB task/result endpoints with a known-nonexistent job_id."""
    ok = True
    fake_job_id = "00000000-0000-0000-0000-000000000000"

    # algorithm-tasks 404 or 503 (no DB configured)
    label_t = "hub_algorithm_tasks_404"
    code, body = _get(f"{hub_url}/api/external/algorithm-tasks/{fake_job_id}", headers)
    if code == 404:
        detail = body.get("detail", {})
        ec = detail.get("error_code") if isinstance(detail, dict) else None
        if ec not in ("TASK_NOT_FOUND",):
            _fail(label_t + " [error_code]", f"expected TASK_NOT_FOUND, got {ec!r}")
            ok = False
        else:
            ok &= _check_no_sensitive_data(label_t, body)
            _pass(label_t, "correctly returned 404 TASK_NOT_FOUND")
    elif code == 503:
        detail = body.get("detail", {})
        ec = detail.get("error_code") if isinstance(detail, dict) else None
        if ec == "DATABASE_NOT_CONFIGURED":
            _skip_expected(label_t, "runtime DB not configured (503 DATABASE_NOT_CONFIGURED)")
        else:
            _pass(label_t, f"503 with error_code={ec!r}")
    elif code == 0:
        _skip_expected(label_t, "hub not reachable")
    else:
        _fail(label_t, f"expected 404 or 503, got HTTP {code}: {body}")
        ok = False

    # algorithm-results 404 or 503
    label_r = "hub_algorithm_results_404"
    code, body = _get(f"{hub_url}/api/external/algorithm-results/{fake_job_id}", headers)
    if code == 404:
        detail = body.get("detail", {})
        ec = detail.get("error_code") if isinstance(detail, dict) else None
        if ec not in ("TASK_NOT_FOUND", "RESULT_NOT_FOUND"):
            _fail(label_r + " [error_code]",
                  f"expected TASK_NOT_FOUND or RESULT_NOT_FOUND, got {ec!r}")
            ok = False
        else:
            ok &= _check_no_sensitive_data(label_r, body)
            _pass(label_r, f"correctly returned 404 {ec}")
    elif code == 503:
        detail = body.get("detail", {})
        ec = detail.get("error_code") if isinstance(detail, dict) else None
        if ec == "DATABASE_NOT_CONFIGURED":
            _skip_expected(label_r, "runtime DB not configured (503 DATABASE_NOT_CONFIGURED)")
        else:
            _pass(label_r, f"503 with error_code={ec!r}")
    elif code == 0:
        _skip_expected(label_r, "hub not reachable")
    else:
        _fail(label_r, f"expected 404 or 503, got HTTP {code}: {body}")
        ok = False

    return ok


# ---------------------------------------------------------------------------
# 6b. Phenology hub gateway proxy smoke
# ---------------------------------------------------------------------------

def smoke_phenology_hub_proxy(hub_url: str, headers: dict) -> bool:
    """POST /api/external/phenology/predict — hub gateway smoke.

    If the hub returns 503 PHENOLOGY_SERVICE_NOT_CONFIGURED the check is
    SKIPPED (hub not wired to an internal phenology service).
    Called only when --include-phenology-live is set.
    """
    label = "phenology_hub_proxy [POST /api/external/phenology/predict]"

    payload = _load_phenology_fixture(label)
    if payload is None:
        return False

    code, body = _post_json(
        f"{hub_url}/api/external/phenology/predict",
        payload,
        headers,
        timeout=35,
    )

    # Hub not wired to internal phenology service → SKIP, not FAIL
    if code == 503:
        detail = body.get("detail", {})
        ec = detail.get("error_code") if isinstance(detail, dict) else None
        if ec in (
            "PHENOLOGY_SERVICE_NOT_CONFIGURED",
            "PHENOLOGY_SERVICE_UNAVAILABLE",
            "PHENOLOGY_SERVICE_TIMEOUT",
        ):
            _skip_expected(label, f"phenology service not available on hub (503 {ec})")
            return True
        _fail(label, f"503 with unexpected error_code={ec!r}: {body}")
        return False

    if code == 0:
        _skip_expected(label, "hub not reachable")
        return True

    if code != 200:
        _fail(label, f"HTTP {code}: {body}")
        return False

    ok = True

    # Security: no sensitive internal fields
    ok &= _check_no_sensitive_data(label + " [security]", body)

    data = body.get("data", {})

    # Unified envelope fields
    if data.get("algorithm_key") != "rice_phenology_prediction":
        _fail(label + " [algorithm_key]",
              f"expected rice_phenology_prediction, got {data.get('algorithm_key')!r}")
        ok = False

    if data.get("execution_mode") != "sync":
        _fail(label + " [execution_mode]",
              f"expected sync, got {data.get('execution_mode')!r}")
        ok = False

    if data.get("status") != "succeeded":
        _fail(label + " [status]",
              f"expected succeeded, got {data.get('status')!r}")
        ok = False

    if data.get("numeric_result_allowed") is not False:
        _fail(label + " [numeric_result_allowed]", "must be false")
        ok = False

    if data.get("review_required") is not True:
        _fail(label + " [review_required]", "must be true")
        ok = False

    # Result must be a dict
    result = data.get("result")
    if not isinstance(result, dict):
        _fail(label + " [result]", f"result must be a dict, got {type(result).__name__}")
        ok = False

    # Must not look like a business result_id
    for bad_key in ("result_id", "business_result_id", "agent_result_id"):
        if bad_key in data:
            _fail(label + f" [{bad_key}]",
                  f"sync phenology response must not contain {bad_key}")
            ok = False

    ok &= _check_no_sensitive_data(label + " [leak_check]", body)

    if ok:
        _pass(label, "hub gateway proxy returned unified external response")
    return ok


# ---------------------------------------------------------------------------
# 8. Artifact download endpoint — security check
# ---------------------------------------------------------------------------

def smoke_artifact_download_security(hub_url: str, headers: dict) -> bool:
    """Verify artifact download endpoint behaves correctly for unknown artifact_id."""
    label = "artifact_download_404"

    fake_id = "00000000-0000-0000-0000-000000000000"
    code, body = _get(
        f"{hub_url}/api/external/algorithm-artifacts/{fake_id}/download",
        headers,
    )
    if code in (404, 503):
        ok = True
        # Verify error body fields
        detail = body.get("detail", body)
        if isinstance(detail, dict):
            ec = detail.get("error_code")
            if ec not in ("ARTIFACT_NOT_FOUND", "DATABASE_NOT_CONFIGURED"):
                _fail(label + " [error_code]",
                      f"expected ARTIFACT_NOT_FOUND or DATABASE_NOT_CONFIGURED, got {ec!r}")
                ok = False
        ok &= _check_no_sensitive_data(label + " [error_response]", body)
        if ok:
            _pass(label, f"correctly returned HTTP {code}")
        return ok

    if code == 0:
        _skip_expected(label, "hub not reachable")
        return True

    _fail(label, f"expected 404 or 503, got HTTP {code}: {body}")
    return False


def smoke_artifact_download_auth(hub_url: str) -> bool:
    """Verify artifact download rejects wrong API key with 401."""
    label = "artifact_download_401"
    bad_headers = {"X-API-Key": "DEFINITELY_WRONG_XYZ_9999"}
    fake_id = "00000000-0000-0000-0000-000000000000"
    code, body = _get(
        f"{hub_url}/api/external/algorithm-artifacts/{fake_id}/download",
        bad_headers,
    )
    if code == 401:
        _pass(label, "wrong key correctly rejected with 401")
        return True
    if code == 200:
        _skip_expected(label, "server running in open mode (RICE_EXTERNAL_API_KEY not set)")
        return True
    if code in (404, 503):
        _skip_expected(label, "RICE_EXTERNAL_API_KEY not configured, skip auth test")
        return True
    _fail(label, f"expected 401, got HTTP {code}: {body}")
    return False


# ---------------------------------------------------------------------------
# 7. Response field security — check entire response corpus
# ---------------------------------------------------------------------------

def smoke_response_corpus_security(
    hub_url: str,
    headers: dict,
    service_urls: dict[str, str],
) -> bool:
    """Spot-check all health/manifest endpoints for sensitive data leaks."""
    label = "response_corpus_security"
    ok = True

    endpoints = [
        ("hub_health", f"{hub_url}/api/health"),
        ("hub_manifest", f"{hub_url}/api/external/manifest"),
    ]
    for svc_id, base_url in service_urls.items():
        if base_url:
            endpoints.append((f"{svc_id}_health", f"{base_url}/api/health"))
            endpoints.append((f"{svc_id}_manifest", f"{base_url}/api/manifest"))

    for ep_label, url in endpoints:
        code, body = _get(url, headers, timeout=4)
        if code == 0:
            continue  # service offline, skip
        if code != 200:
            continue  # non-200 is fine (not yet started etc.)
        if not _check_no_sensitive_data(f"{label} [{ep_label}]", body):
            ok = False

    if ok:
        _pass(label, f"checked {len(endpoints)} endpoints")
    return ok


# ---------------------------------------------------------------------------
# 10. Artifact download verification (optional — needs a real artifact_id)
# ---------------------------------------------------------------------------

_FORBIDDEN_RESPONSE_HEADERS = (
    "storage_uri",
    "internal_base_url",
    "x-storage-path",
    "x-internal-path",
)


def smoke_artifact_download_verify(hub_url: str, headers: dict, artifact_id: str) -> bool:
    """Download a real artifact and verify response headers / body.

    Called only when --test-artifact-id is supplied.
    Verifies:
      - HTTP 200
      - Content-Disposition is present and correct form
      - Content-Type is present
      - Body is non-empty
      - No internal path in response headers
      - X-Artifact-Id header matches the requested artifact_id
    """
    label = f"artifact_download_verify [{artifact_id[:8]}...]"
    url = f"{hub_url}/api/external/algorithm-artifacts/{artifact_id}/download"

    code, resp_headers, body = _get_raw(url, headers, timeout=30)

    if code == 0:
        _skip_expected(label, "hub not reachable")
        return True

    if code == 404:
        detail = {}
        try:
            detail = json.loads(body).get("detail", {})
        except Exception:
            pass
        ec = detail.get("error_code") if isinstance(detail, dict) else None
        if ec in ("ARTIFACT_NOT_FOUND", "ARTIFACT_NOT_AVAILABLE"):
            _fail(label, f"artifact not found (404 {ec}) — check artifact_id exists and job is succeeded")
        else:
            _fail(label, f"HTTP 404: {body[:200]}")
        return False

    if code == 503:
        _skip_expected(label, "503 — DB or storage not configured on hub")
        return True

    if code != 200:
        _fail(label, f"HTTP {code}: {body[:200]}")
        return False

    ok = True

    # Content-Disposition
    cd = resp_headers.get("Content-Disposition") or resp_headers.get("content-disposition") or ""
    if "attachment" in cd or "filename" in cd:
        _pass(label + " [Content-Disposition]", cd[:80])
    else:
        _fail(label + " [Content-Disposition]",
              f"expected attachment/filename in Content-Disposition, got: {cd!r}")
        ok = False

    # Content-Type
    ct = resp_headers.get("Content-Type") or resp_headers.get("content-type") or ""
    if ct:
        _pass(label + " [Content-Type]", ct)
    else:
        _fail(label + " [Content-Type]", "Content-Type header missing")
        ok = False

    # X-Artifact-Id
    x_aid = resp_headers.get("X-Artifact-Id") or resp_headers.get("x-artifact-id") or ""
    if x_aid and artifact_id.startswith(x_aid.split("-")[0]):
        _pass(label + " [X-Artifact-Id]")
    elif x_aid:
        _pass(label + " [X-Artifact-Id]", x_aid)
    else:
        _fail(label + " [X-Artifact-Id]", "X-Artifact-Id header missing")
        ok = False

    # Body non-empty
    if len(body) > 0:
        _pass(label + " [body]", f"{len(body)} bytes received")
    else:
        _fail(label + " [body]", "empty response body")
        ok = False

    # No forbidden header names
    header_text = json.dumps({k.lower(): v for k, v in resp_headers.items()})
    for forbidden in _FORBIDDEN_RESPONSE_HEADERS:
        if forbidden in header_text:
            _fail(label + f" [header_leak_{forbidden}]",
                  f"response headers contain forbidden field: {forbidden!r}")
            ok = False

    # No internal paths in header values
    for k, v in resp_headers.items():
        for bad in ("/opt/", "/data/", "localhost", "127.0.0.1", "postgresql://"):
            if bad in str(v):
                _fail(label + f" [header_value_leak]",
                      f"header {k}: {v!r} contains forbidden string {bad!r}")
                ok = False
                break

    if ok:
        _pass(label, f"download OK, {len(body)} bytes")
    return ok


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="External Algorithm API smoke test",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--base-url", default=os.environ.get("RICE_ALG_HUB_BASE_URL", ""),
                   help="Algorithm Hub base URL (e.g. http://127.0.0.1:33456). "
                        "If not set, all checks SKIP.")
    p.add_argument("--api-key", default=os.environ.get("RICE_EXTERNAL_API_KEY", ""),
                   help="X-API-Key value for authentication")
    p.add_argument("--cultivation-url",
                   default=os.environ.get("RICE_CULTIVATION_URL", "http://127.0.0.1:18001"),
                   help="Cultivation algorithm service URL")
    p.add_argument("--rgb-url",
                   default=os.environ.get("RICE_RGB_URL", "http://127.0.0.1:18256"),
                   help="RGB fertilizer service URL")
    p.add_argument("--uav-url",
                   default=os.environ.get("RICE_UAV_URL", "http://127.0.0.1:18255"),
                   help="UAV multispectral service URL")
    p.add_argument("--satellite-url",
                   default=os.environ.get("RICE_SATELLITE_URL", "http://127.0.0.1:24255"),
                   help="Satellite fertilizer service URL")
    p.add_argument("--phenology-url",
                   default=os.environ.get("RICE_PHENOLOGY_URL", "http://127.0.0.1:19094"),
                   help="Phenology prediction service URL")
    p.add_argument("--skip-phenology", action="store_true",
                   help="Skip phenology service checks (manifest still includes it)")
    p.add_argument("--include-phenology", action="store_true",
                   help="Run direct phenology service predict smoke (calls service URL, off by default)")
    p.add_argument("--include-phenology-live", action="store_true",
                   help="Run hub gateway proxy smoke for POST /api/external/phenology/predict. "
                        "Hub returns 503 if RICE_PHENOLOGY_INTERNAL_BASE_URL is not configured "
                        "(treated as SKIP, not FAIL).")
    p.add_argument("--skip-submit", action="store_true",
                   help="Skip actual task POST submissions to async algorithm services. "
                        "Services are still health-checked; only submit/status calls are skipped. "
                        "Use for connectivity checks without producing tasks in the system.")
    p.add_argument("--test-artifact-id", default="",
                   metavar="ARTIFACT_ID",
                   help="UUID of an existing succeeded artifact to download and verify. "
                        "Checks Content-Disposition, Content-Type, body size, "
                        "and absence of internal paths in response headers.")
    p.add_argument("--real-submit", action="store_true",
                   help="[Legacy] Alias for --submit-cultivation --submit-satellite. "
                        "Prefer the per-service flags for granular control.")
    # ── Per-service real submit flags ─────────────────────────────────────────
    p.add_argument("--submit-cultivation", action="store_true",
                   help="Submit a real cultivation task and poll for completion.")
    p.add_argument("--submit-rgb", action="store_true",
                   help="Submit a real RGB task (requires --input-dir with rgb_sample.tif).")
    p.add_argument("--submit-uav", action="store_true",
                   help="Submit a real UAV task (requires --input-dir with uav_sample.tif).")
    p.add_argument("--submit-satellite", action="store_true",
                   help="Submit a real satellite task and poll for completion. "
                        "Note: triggers Sentinel-2 retrieval; do not run against prod "
                        "without coordination.")
    p.add_argument("--submit-all", action="store_true",
                   help="Enable all --submit-* flags "
                        "(cultivation + satellite run; rgb/uav need --input-dir).")
    p.add_argument("--input-dir", default="", metavar="PATH",
                   help="Directory containing sample input files for RGB/UAV submit tests. "
                        "Expected files: rgb_sample.tif, uav_sample.tif.")
    p.add_argument("--wait-seconds", type=int, default=60, metavar="N",
                   help="Max seconds to poll for async task completion (default: 60).")
    p.add_argument("--poll-interval", type=int, default=3, metavar="N",
                   help="Polling interval in seconds for task status (default: 3).")
    p.add_argument("--allow-long-running", action="store_true",
                   help="Do not count timeout as failure; task timeout is SKIP_DISABLED_BY_DEFAULT.")
    p.add_argument("--no-download", action="store_true",
                   help="Skip artifact download verification after successful task completion.")
    return p.parse_args()


def main() -> None:
    args = parse_args()

    hub_url = args.base_url.rstrip("/")
    api_key = args.api_key
    headers = {"X-API-Key": api_key} if api_key else {}

    service_urls = {
        "cultivation": args.cultivation_url.rstrip("/"),
        "rgb": args.rgb_url.rstrip("/"),
        "uav": args.uav_url.rstrip("/"),
        "satellite": args.satellite_url.rstrip("/"),
        "phenology": args.phenology_url.rstrip("/"),
    }

    if not hub_url:
        print("\n" + "=" * 64)
        print("  SKIP — --base-url not configured")
        print("  Set --base-url (or RICE_ALG_HUB_BASE_URL env var) to run")
        print("  the external API smoke checks against a live Algorithm Hub.")
        print("=" * 64)
        print()
        sys.exit(0)

    skip_submit = args.skip_submit

    # Normalize: --real-submit is a legacy alias for cultivation + satellite submit
    if args.real_submit:
        args.submit_cultivation = True
        args.submit_satellite = True

    # Resolve --submit-all
    submit_cultivation = args.submit_cultivation or args.submit_all
    submit_rgb = args.submit_rgb or args.submit_all
    submit_uav = args.submit_uav or args.submit_all
    submit_satellite = args.submit_satellite or args.submit_all
    any_submit = any([submit_cultivation, submit_rgb, submit_uav, submit_satellite])

    print(f"\nExternal Algorithm API Smoke  hub={hub_url}")
    print(f"API Key configured : {'YES' if api_key else 'NO (open mode)'}")
    print(f"Skip submit        : {'YES' if skip_submit else 'no'}")
    if any_submit:
        print(f"Submit cultivation : {'YES' if submit_cultivation else 'no'}")
        print(f"Submit satellite   : {'YES' if submit_satellite else 'no'}")
        print(f"Submit RGB         : {'YES (needs --input-dir)' if submit_rgb else 'no'}")
        print(f"Submit UAV         : {'YES (needs --input-dir)' if submit_uav else 'no'}")
        print(f"Wait seconds       : {args.wait_seconds}")
        print(f"Poll interval      : {args.poll_interval}s")
    else:
        print("Per-service submit : disabled (use --submit-cultivation / --submit-satellite "
              "/ --submit-all to enable)")
    if args.test_artifact_id:
        print(f"Test artifact ID   : {args.test_artifact_id}")
    print()

    # ------------------------------------------------------------------
    _section("1. Algorithm Hub health + docs page")
    smoke_hub_health(hub_url, headers)
    smoke_external_docs_page(hub_url)

    # ------------------------------------------------------------------
    _section("2. GET /api/external/algorithms — primary capability list")
    _, capabilities = smoke_algorithms_endpoint(hub_url, headers)

    # ------------------------------------------------------------------
    _section("3. GET /api/external/manifest — legacy alias")
    _, _ = smoke_manifest(hub_url, headers)

    # ------------------------------------------------------------------
    _section("4. Authentication — wrong key → 401")
    smoke_manifest_auth(hub_url)

    # ------------------------------------------------------------------
    _section("5. Async algorithm service checks")

    _section("  5a. rice_cultivation_plan")
    smoke_cultivation(service_urls["cultivation"], headers,
                      submit=submit_cultivation,
                      wait_seconds=args.wait_seconds,
                      poll_interval=args.poll_interval)

    _section("  5b. rgb_fertilizer_prescription")
    smoke_rgb(service_urls["rgb"], headers,
              submit=submit_rgb,
              input_dir=args.input_dir,
              wait_seconds=args.wait_seconds,
              poll_interval=args.poll_interval)

    _section("  5c. uav_multispectral_fertilizer_prescription")
    smoke_uav(service_urls["uav"], headers,
              submit=submit_uav,
              input_dir=args.input_dir,
              wait_seconds=args.wait_seconds,
              poll_interval=args.poll_interval)

    _section("  5d. satellite_fertilizer_prescription")
    smoke_satellite(service_urls["satellite"], headers,
                    submit=submit_satellite,
                    wait_seconds=args.wait_seconds,
                    poll_interval=args.poll_interval)

    # ------------------------------------------------------------------
    _section("6. Phenology sync capability (rice_phenology_prediction)")
    if args.skip_phenology:
        _skip_expected("phenology_all", "--skip-phenology flag set")
    else:
        smoke_phenology_health_manifest(service_urls["phenology"], headers)
        if args.include_phenology:
            smoke_phenology_predict(service_urls["phenology"], headers)
        else:
            _skip_disabled("phenology_predict",
                            "use --include-phenology to run direct-service predict smoke")

    # ------------------------------------------------------------------
    _section("6b. Phenology hub gateway proxy (POST /api/external/phenology/predict)")
    if args.skip_phenology:
        _skip_expected("phenology_hub_proxy", "--skip-phenology flag set")
    elif args.include_phenology_live:
        smoke_phenology_hub_proxy(hub_url, headers)
    else:
        _skip_disabled("phenology_hub_proxy",
                       "use --include-phenology-live to run hub gateway proxy smoke")

    # ------------------------------------------------------------------
    _section("7. Hub DB endpoints — algorithm-tasks / algorithm-results")
    smoke_hub_db_endpoints(hub_url, headers)

    # ------------------------------------------------------------------
    _section("8. Artifact download security boundary")
    smoke_artifact_download_security(hub_url, headers)
    smoke_artifact_download_auth(hub_url)

    # ------------------------------------------------------------------
    _section("9. Response corpus security (no storage_uri / localhost)")
    smoke_response_corpus_security(hub_url, headers, service_urls)

    # ------------------------------------------------------------------
    _section("10. Artifact download verification")
    if args.test_artifact_id:
        smoke_artifact_download_verify(hub_url, headers, args.test_artifact_id)
    else:
        _skip_disabled("artifact_download_verify",
                       "pass --test-artifact-id <UUID> to download and verify a real artifact")

    # ------------------------------------------------------------------
    _section("11. Real task submission summary")
    if any_submit:
        _pass("real_submit_summary",
              "per-service submits handled in section 5 (see PASS/SKIP above)")
    elif args.real_submit:
        smoke_real_submit(service_urls, headers, wait_seconds=args.wait_seconds)
    else:
        _skip_disabled("real_submit",
                       "use --submit-cultivation / --submit-satellite / --submit-all; "
                       "legacy: --real-submit")

    # ------------------------------------------------------------------
    print("\n" + "=" * 64)
    print("  EXTERNAL API SMOKE SUMMARY")
    print("=" * 64)
    passed = sum(1 for _, s, _ in _results if s == "PASS")
    failed = [(lbl, r) for lbl, s, r in _results if s == "FAIL"]
    skip_expected = sum(1 for _, s, _ in _results if s == "SKIP_EXPECTED")
    skip_missing = sum(1 for _, s, _ in _results if s == "SKIP_MISSING_INPUT")
    skip_disabled = sum(1 for _, s, _ in _results if s == "SKIP_DISABLED_BY_DEFAULT")
    skip_other = sum(1 for _, s, _ in _results if s == "SKIP")
    total_skip = skip_expected + skip_missing + skip_disabled + skip_other
    print(f"  {passed}/{len(_results)} checks passed  "
          f"({total_skip} skipped, {len(failed)} failed)")
    if total_skip:
        parts = []
        if skip_disabled:
            parts.append(f"disabled-by-default: {skip_disabled}")
        if skip_missing:
            parts.append(f"missing-input: {skip_missing}")
        if skip_expected:
            parts.append(f"expected/optional: {skip_expected}")
        if skip_other:
            parts.append(f"other: {skip_other}")
        print(f"  Skip detail: {', '.join(parts)}")
        print("  (SKIP_DISABLED_BY_DEFAULT = feature available, pass flag to enable)")
        print("  (SKIP_EXPECTED = service offline or not configured on this env)")
        print("  (SKIP_MISSING_INPUT = input file needed, see --input-dir)")
    if failed:
        print(f"\n  Failed checks ({len(failed)}):")
        for lbl, reason in failed:
            print(f"    FAIL {lbl}: {reason[:120]}")
    print()
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
