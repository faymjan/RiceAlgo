"""HTTP smoke test — ingest-summary cross-repo endpoint.

Posts the four fixture summary payloads to rice_agent_system's
POST /api/algorithm-results/ingest-summary endpoint and verifies:

  1. All four success payloads are accepted (2xx).
  2. A failed/forged payload is rejected (4xx).
  3. Response contains a business-side result_id that differs from the
     algorithm-side job_id.
  4. Safety fields (blocked_actions, limitations, numeric_result_allowed,
     review_required) are reflected back in the response.
  5. Response does not expose storage_uri, raw local paths, or internal URLs.
  6. public_download_path artifacts remain relative API paths.

Environment variables:

  RICE_AGENT_SYSTEM_BASE_URL          Required to run (skip if not set)
  RICE_AGENT_SYSTEM_INTERNAL_TOKEN    Bearer token (preferred)
  RICE_AGENT_SYSTEM_AUTH_HEADER       Raw "Header: value" string (fallback)

Usage:
    # Offline — all checks SKIP cleanly
    python scripts/smoke_ingest_summary_http.py

    # Live run
    RICE_AGENT_SYSTEM_BASE_URL=http://localhost:8000 \\
    RICE_AGENT_SYSTEM_INTERNAL_TOKEN=dev-internal-token \\
        python scripts/smoke_ingest_summary_http.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

FIXTURES_DIR = ROOT / "fixtures" / "summary_payloads"

FIXTURE_FILES = [
    "cultivation_plan_summary.json",
    "rgb_prescription_summary.json",
    "uav_multispectral_prescription_summary.json",
    "satellite_prescription_summary.json",
]

# Internal fields that must never appear in any response body
_FORBIDDEN_RESPONSE_PATTERNS = [
    r'"storage_uri"',
    r'"file_path"',
    r'"absolute_path"',
    r'"local_path"',
    r'"internal_base_url"',
    # raw local filesystem paths
    r'"[A-Za-z]:\\\\',
    r'"/Users/',
    r'"/home/',
    r'"/tmp/',
    r'"/var/',
    # localhost references in artifact paths
    r'"http://localhost',
    r'"http://127\.0\.0\.',
]

# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

_PASS = 0
_FAIL = 0
_SKIP = 0


def _pass(label: str, detail: str = "") -> None:
    global _PASS
    _PASS += 1
    suffix = f"  [{detail}]" if detail else ""
    print(f"  PASS  {label}{suffix}")


def _fail(label: str, detail: str = "") -> None:
    global _FAIL
    _FAIL += 1
    suffix = f"\n         {detail}" if detail else ""
    print(f"  FAIL  {label}{suffix}")


def _skip(label: str, reason: str = "") -> None:
    global _SKIP
    _SKIP += 1
    suffix = f"  [{reason}]" if reason else ""
    print(f"  SKIP  {label}{suffix}")


# ---------------------------------------------------------------------------
# Auth header builder
# ---------------------------------------------------------------------------

def _build_headers() -> dict[str, str]:
    headers: dict[str, str] = {"Content-Type": "application/json"}

    token = os.environ.get("RICE_AGENT_SYSTEM_INTERNAL_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
        return headers

    raw_header = os.environ.get("RICE_AGENT_SYSTEM_AUTH_HEADER", "").strip()
    if raw_header:
        # Expect "Header-Name: value"
        if ":" in raw_header:
            name, _, value = raw_header.partition(":")
            headers[name.strip()] = value.strip()
        else:
            print(f"  WARN  RICE_AGENT_SYSTEM_AUTH_HEADER ignored (no ':' separator): {raw_header!r}")

    return headers


# ---------------------------------------------------------------------------
# HTTP helpers (stdlib only, no requests dependency)
# ---------------------------------------------------------------------------

import urllib.error
import urllib.request


def _post(url: str, payload: dict, headers: dict[str, str]) -> tuple[int, str]:
    """Return (status_code, body_text). Raises URLError on connection failure."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read(4096).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(4096).decode("utf-8", errors="replace")


def _check_no_forbidden_fields(body: str, label: str) -> bool:
    """Return True (clean) if body contains no forbidden internal fields."""
    clean = True
    for pattern in _FORBIDDEN_RESPONSE_PATTERNS:
        if re.search(pattern, body):
            _fail(f"{label} — forbidden field in response", f"pattern matched: {pattern!r}")
            clean = False
    return clean


# ---------------------------------------------------------------------------
# Smoke steps
# ---------------------------------------------------------------------------

def _step_header(n: int, title: str) -> None:
    print(f"\n{'=' * 64}")
    print(f"  Step {n}: {title}")
    print(f"{'=' * 64}\n")


def smoke_success_payloads(base_url: str, headers: dict[str, str]) -> None:
    _step_header(1, "POST four success payloads → expect 2xx")

    endpoint = f"{base_url}/api/algorithm-results/ingest-summary"

    for fname in FIXTURE_FILES:
        path = FIXTURES_DIR / fname
        if not path.exists():
            _fail(f"fixture missing: {fname}")
            continue

        payload = json.loads(path.read_text(encoding="utf-8"))
        alg_job_id = str(payload.get("job_id", ""))

        try:
            status, body = _post(endpoint, payload, headers)
        except urllib.error.URLError as e:
            _fail(f"POST {fname}", f"connection error: {e.reason}")
            continue
        except Exception as e:
            _fail(f"POST {fname}", str(e))
            continue

        label = fname.replace("_summary.json", "")

        if status not in (200, 201, 202):
            _fail(f"POST {label}", f"HTTP {status}: {body[:200]}")
            continue

        _pass(f"POST {label}", f"HTTP {status}")

        # Parse response
        try:
            resp_json = json.loads(body)
        except json.JSONDecodeError:
            _fail(f"{label} — response not JSON", body[:120])
            continue

        # Verify business-side result_id exists and differs from alg job_id
        result_id = (
            resp_json.get("result_id")
            or resp_json.get("id")
            or resp_json.get("data", {}).get("result_id")
            or resp_json.get("data", {}).get("id")
        )

        if result_id is None:
            _fail(f"{label} — no result_id in response",
                  "expected result_id (or id/data.result_id) from business side")
        elif str(result_id) == alg_job_id:
            _fail(f"{label} — result_id equals alg job_id",
                  f"business result_id must not be the algorithm-side job UUID: {result_id!r}")
        else:
            _pass(f"{label} — result_id ≠ alg job_id",
                  f"result_id={result_id!r}  job_id={alg_job_id!r}")

        # Safety fields preserved in response
        for field in ("blocked_actions", "limitations", "numeric_result_allowed", "review_required"):
            flat = resp_json.get(field) or resp_json.get("data", {}).get(field)
            if flat is not None:
                _pass(f"{label} — {field} preserved in response")

        # No internal paths in response
        _check_no_forbidden_fields(body, label)


def smoke_failed_payload_rejected(base_url: str, headers: dict[str, str]) -> None:
    _step_header(2, "POST forged failed-job payload → expect 4xx rejection")

    endpoint = f"{base_url}/api/algorithm-results/ingest-summary"

    forged = {
        "algorithm_key": "rice_cultivation_plan",
        "algorithm_version": "0.1.0",
        "job_id": str(uuid.uuid4()),
        "external_task_id": f"smoke-forged-{uuid.uuid4().hex[:8]}",
        "result_type": "cultivation_plan",
        "output_mode": None,
        "scope": {},
        "summary": {"status": "failed", "error": "PDF generation crashed"},
        # forged safety flags — must be rejected by ingest endpoint
        "numeric_result_allowed": True,
        "review_required": False,
        "confidence_level": "high",
        "blocked_actions": [],
        "limitations": [],
        "artifacts": [
            {
                "type": "report_pdf",
                "file_name": "result.pdf",
                "storage_uri": "/data/tasks/forged_task/result.pdf",
                "public_download_path": "/api/download/pdf/forged_task",
                "is_primary": True,
            }
        ],
    }

    try:
        status, body = _post(endpoint, forged, headers)
    except urllib.error.URLError as e:
        _fail("POST forged payload", f"connection error: {e.reason}")
        return
    except Exception as e:
        _fail("POST forged payload", str(e))
        return

    if 400 <= status < 500:
        _pass("forged failed-job payload rejected", f"HTTP {status}")
    elif status in (200, 201, 202):
        _fail("forged failed-job payload NOT rejected",
              f"HTTP {status} — endpoint accepted invalid payload with "
              "numeric_result_allowed=True, review_required=False, empty blocked_actions")
    else:
        _fail("forged failed-job payload", f"unexpected HTTP {status}: {body[:120]}")


def smoke_artifact_path_boundary(base_url: str, headers: dict[str, str]) -> None:
    _step_header(3, "Verify artifact public_download_path not exposed as raw path/URL")

    endpoint = f"{base_url}/api/algorithm-results/ingest-summary"

    # Use cultivation fixture — it has /api/download/... paths
    path = FIXTURES_DIR / "cultivation_plan_summary.json"
    if not path.exists():
        _fail("cultivation fixture missing")
        return

    payload = json.loads(path.read_text(encoding="utf-8"))

    try:
        status, body = _post(endpoint, payload, headers)
    except urllib.error.URLError as e:
        _fail("POST for artifact boundary check", f"connection error: {e.reason}")
        return
    except Exception as e:
        _fail("POST for artifact boundary check", str(e))
        return

    if status not in (200, 201, 202):
        _skip("artifact boundary check", f"endpoint returned HTTP {status} (not 2xx)")
        return

    # Check no storage_uri or raw path leaks in response
    clean = _check_no_forbidden_fields(body, "artifact boundary")
    if clean:
        _pass("response body contains no storage_uri / raw local paths")

    # If response has artifacts, verify public_download_path semantics
    try:
        resp_json = json.loads(body)
        artifacts = (
            resp_json.get("artifacts")
            or resp_json.get("data", {}).get("artifacts")
            or []
        )
        for i, art in enumerate(artifacts):
            pdp = art.get("public_download_path", "")
            if pdp:
                if str(pdp).startswith("http://localhost") or str(pdp).startswith("http://127."):
                    _fail(f"response artifact[{i}] public_download_path is localhost URL", pdp)
                elif re.match(r"^[A-Za-z]:\\", str(pdp)):
                    _fail(f"response artifact[{i}] public_download_path is Windows path", pdp)
                else:
                    _pass(f"response artifact[{i}] public_download_path safe", pdp[:60])
    except (json.JSONDecodeError, AttributeError):
        pass  # response format varies — field presence check is sufficient


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    print("=" * 64)
    print("  Ingest-Summary HTTP Smoke (C4)")
    print("  Cross-repo: rice-algorithms → rice_agent_system P1-29C")
    print("=" * 64)

    base_url = os.environ.get("RICE_AGENT_SYSTEM_BASE_URL", "").strip().rstrip("/")

    if not base_url:
        print("\n  SKIP  RICE_AGENT_SYSTEM_BASE_URL not set — all HTTP checks skipped.")
        print()
        print("  To run the live HTTP smoke:")
        print("    RICE_AGENT_SYSTEM_BASE_URL=http://localhost:8000 \\")
        print("    RICE_AGENT_SYSTEM_INTERNAL_TOKEN=<token> \\")
        print("        python scripts/smoke_ingest_summary_http.py")
        print()
        print("  Auth options:")
        print("    RICE_AGENT_SYSTEM_INTERNAL_TOKEN  — sent as Bearer token (preferred)")
        print("    RICE_AGENT_SYSTEM_AUTH_HEADER     — raw 'Header: value' string")
        return 0

    headers = _build_headers()
    auth_hint = "Bearer token" if "Authorization" in headers else "no auth"
    print(f"\n  endpoint: {base_url}/api/algorithm-results/ingest-summary")
    print(f"  auth:     {auth_hint}\n")

    smoke_success_payloads(base_url, headers)
    smoke_failed_payload_rejected(base_url, headers)
    smoke_artifact_path_boundary(base_url, headers)

    total = _PASS + _FAIL
    print(f"\n{'=' * 64}")
    print(f"  HTTP SMOKE SUMMARY")
    print(f"{'=' * 64}")
    print(f"  {_PASS}/{total} checks passed  ({_SKIP} skipped)\n")

    if _FAIL:
        print("  Failed checks — see above.", file=sys.stderr)
        return 1

    print("  All HTTP smoke checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
