"""Result bundle ingestion contract smoke test.

Verifies that the four async algorithm services produce summary.json payloads
that satisfy the P1-29C ingestion contract — without hitting any business
database.  (Phenology is sync with no summary.json; it is covered in
smoke_four_algorithm_services.py section 5.)

Steps:
  1. Load four async-algorithm fixture payloads from fixtures/summary_payloads/
  2. Validate each against the ingestion contract schema
  3. For each: generate a live summary.json via make_summary_json() and
     validate that too (proving the generator stays in sync with fixtures)
  4. Verify artifact storage_uri semantics (not in summary.json output)
  5. Verify a failed job produces no ingest-able payload
  6. Optional: POST to rice_agent_system ingest-summary endpoint if
     RICE_AGENT_SYSTEM_BASE_URL is set

Usage:
    python scripts/smoke_result_bundle_contract.py

    # With live rice_agent_system endpoint (optional):
    RICE_AGENT_SYSTEM_BASE_URL=http://localhost:8000 \
        python scripts/smoke_result_bundle_contract.py
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

FIXTURES_DIR = ROOT / "fixtures" / "summary_payloads"

# ---------------------------------------------------------------------------
# Inline contract validator (same rules as validate_summary_payloads.py)
# ---------------------------------------------------------------------------

import re

KNOWN_ALGORITHM_KEYS = {
    "rice_cultivation_plan",
    "rgb_fertilizer_prescription",
    "uav_multispectral_fertilizer_prescription",
    "satellite_fertilizer_prescription",
}

REQUIRED_FIELDS = [
    "algorithm_key", "algorithm_version", "job_id", "external_task_id",
    "result_type", "output_mode", "scope", "summary",
    "numeric_result_allowed", "review_required", "confidence_level",
    "blocked_actions", "limitations", "artifacts",
]

FORBIDDEN_FIELDS = ["user_id", "org_id", "farm_id", "result_id", "farm_operation_id"]
ARTIFACT_FORBIDDEN_KEYS = {"storage_uri", "file_path", "absolute_path", "local_path"}
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


def _validate(payload: dict, source: str) -> list[str]:
    v: list[str] = []

    def fail(msg):
        v.append(f"[{source}] {msg}")

    for f in REQUIRED_FIELDS:
        if f not in payload:
            fail(f"missing field: {f!r}")

    if v:
        return v

    if payload["numeric_result_allowed"] is not False:
        fail("numeric_result_allowed must be false")
    if payload["review_required"] is not True:
        fail("review_required must be true")
    if not payload.get("blocked_actions"):
        fail("blocked_actions must be non-empty")
    if not payload.get("limitations"):
        fail("limitations must be non-empty")
    for f in FORBIDDEN_FIELDS:
        if f in payload:
            fail(f"forbidden field: {f!r}")
    if payload.get("algorithm_key") not in KNOWN_ALGORITHM_KEYS:
        fail(f"unknown algorithm_key: {payload.get('algorithm_key')!r}")
    if not _UUID_RE.match(str(payload.get("job_id", ""))):
        fail(f"job_id not UUID format: {payload.get('job_id')!r}")

    for i, art in enumerate(payload.get("artifacts", [])):
        for fk in ARTIFACT_FORBIDDEN_KEYS:
            if fk in art:
                fail(f"artifacts[{i}]: forbidden key {fk!r} (internal storage path must not appear in ingestion payload)")
        pdp = art.get("public_download_path", "")
        if pdp:
            if str(pdp).startswith("http"):
                fail(f"artifacts[{i}]: public_download_path must not be absolute URL: {pdp!r}")
            if re.match(r"^[A-Za-z]:\\", str(pdp)) or any(
                str(pdp).startswith(pfx) for pfx in ("/Users/", "/home/", "/tmp/", "/var/")
            ):
                fail(f"artifacts[{i}]: public_download_path must not be local raw path: {pdp!r}")

    return v


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_PASS = 0
_FAIL = 0


def _pass(label: str, detail: str = ""):
    global _PASS
    _PASS += 1
    suffix = f"  [{detail}]" if detail else ""
    print(f"  PASS  {label}{suffix}")


def _fail(label: str, detail: str = ""):
    global _FAIL
    _FAIL += 1
    suffix = f"\n         {detail}" if detail else ""
    print(f"  FAIL  {label}{suffix}")


# ---------------------------------------------------------------------------
# Smoke steps
# ---------------------------------------------------------------------------

def smoke_fixture_contract():
    """Step 1: validate each fixture against the ingestion contract."""
    print("\n================================================================")
    print("  Step 1: fixture payloads — P1-29C ingestion contract")
    print("================================================================\n")

    fixtures = sorted(FIXTURES_DIR.glob("*.json"))
    if not fixtures:
        _fail("fixture files", f"no JSON files found in {FIXTURES_DIR}")
        return

    for path in fixtures:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            _fail(f"fixture {path.name}", f"JSON parse error: {e}")
            continue

        violations = _validate(payload, source=path.name)
        if violations:
            _fail(f"fixture contract: {path.name}", "\n         ".join(violations))
        else:
            _pass(
                f"fixture contract: {path.name}",
                f"{payload['algorithm_key']}, {len(payload.get('artifacts', []))} artifact(s)",
            )


def smoke_live_summary_json():
    """Step 2: generate live summary.json via make_summary_json() and validate."""
    print("\n================================================================")
    print("  Step 2: live make_summary_json() output — contract validation")
    print("================================================================\n")

    from algorithm_runtime.alg_bypass import make_summary_json

    cases = [
        {
            "algorithm_key": "rice_cultivation_plan",
            "result_type": "cultivation_plan",
            "output_mode": None,
            "summary": {"report_id": "20260101_live001"},
            "artifacts": [
                {"type": "report_pdf", "file_name": "result.pdf",
                 "public_download_path": "/api/download/pdf/20260101_live001",
                 "mime_type": "application/pdf", "is_primary": True},
            ],
        },
        {
            "algorithm_key": "rgb_fertilizer_prescription",
            "result_type": "prescription_map",
            "output_mode": None,
            "summary": {"output_dir": "/data/tasks/rgb_live001"},
            "artifacts": [
                {"type": "project_all_zip", "file_name": "project_all.zip",
                 "public_download_path": "/api/download-zip/rgb_live001",
                 "mime_type": "application/zip", "is_primary": True},
            ],
        },
        {
            "algorithm_key": "uav_multispectral_fertilizer_prescription",
            "result_type": "prescription_map",
            "output_mode": None,
            "summary": {"output_dir": "/data/tasks/uav_live001"},
            "artifacts": [
                {"type": "project_all_zip", "file_name": "project_all.zip",
                 "public_download_path": "/api/download/uav_live001/project_all.zip",
                 "mime_type": "application/zip", "is_primary": True},
            ],
        },
        {
            "algorithm_key": "satellite_fertilizer_prescription",
            "result_type": "satellite_prescription",
            "output_mode": "quantitative",
            "summary": {"output_dir": "/data/tasks/sat_live001", "mode": "quantitative"},
            "artifacts": [
                {"type": "prescription_tif", "file_name": "RX_sat_live001.tif",
                 "public_download_path": "/api/download/sat_live001/RX_sat_live001.tif",
                 "mime_type": "image/tiff", "is_primary": True},
            ],
        },
    ]

    for case in cases:
        alg_key = case["algorithm_key"]
        s = make_summary_json(
            algorithm_key=alg_key,
            alg_job_id=uuid.uuid4(),
            external_task_id=f"live-smoke-{uuid.uuid4().hex[:8]}",
            result_type=case["result_type"],
            output_mode=case.get("output_mode"),
            summary=case["summary"],
            artifacts=case["artifacts"],
        )

        violations = _validate(s, source=f"make_summary_json({alg_key})")
        if violations:
            _fail(f"live summary: {alg_key}", "\n         ".join(violations))
        else:
            _pass(f"live summary: {alg_key}", f"{len(s.get('artifacts', []))} artifact(s)")

        # Confirm storage_uri is NOT in any artifact of the live output
        for art in s.get("artifacts", []):
            if "storage_uri" in art:
                _fail(
                    f"live summary: {alg_key} — storage_uri leak",
                    "storage_uri must not appear in make_summary_json() output",
                )
                break


def smoke_artifact_storage_uri_semantics():
    """Step 3: verify artifact storage_uri stays inside alg DB, not in summary.json."""
    print("\n================================================================")
    print("  Step 3: artifact storage_uri boundary")
    print("================================================================\n")

    from algorithm_runtime.alg_bypass import make_summary_json

    # Simulate an artifact dict as stored in alg.algorithm_artifacts
    # (storage_uri = internal path, size_bytes = internal metadata)
    internal_artifact = {
        "type": "report_pdf",
        "file_name": "result_plan.pdf",
        "storage_uri": "/data/tasks/task_20260101_abc123/result_plan.pdf",  # internal only
        "public_download_path": "/api/download/pdf/20260101_abc123",
        "mime_type": "application/pdf",
        "is_primary": True,
        "size_bytes": 45678,  # internal metadata
    }

    # make_summary_json strips down to only the 5 allowed keys
    s = make_summary_json(
        algorithm_key="rice_cultivation_plan",
        alg_job_id=uuid.uuid4(),
        external_task_id="storage-uri-test",
        artifacts=[internal_artifact],
    )

    art = s["artifacts"][0]
    if "storage_uri" in art:
        _fail("storage_uri not leaked into summary.json", "storage_uri appeared in output artifact")
    else:
        _pass("storage_uri stripped from summary.json artifact", "not present in output")

    if "size_bytes" in art:
        _fail("size_bytes not leaked into summary.json", "size_bytes appeared in output artifact")
    else:
        _pass("size_bytes stripped from summary.json artifact", "not present in output")

    expected_keys = {"type", "file_name", "public_download_path", "mime_type", "is_primary"}
    actual_keys = set(art.keys())
    extra = actual_keys - expected_keys
    if extra:
        _fail(f"unexpected keys in summary.json artifact: {extra}")
    else:
        _pass("summary.json artifact keys exactly match allowed set", str(expected_keys))

    # public_download_path must not start with http or be a local path
    pdp = art.get("public_download_path", "")
    if pdp.startswith("/api/"):
        _pass("public_download_path is a relative API path (not raw local path)", pdp)
    else:
        _fail("public_download_path must be a relative /api/ path", f"got: {pdp!r}")


def smoke_failed_job_not_ingestable():
    """Step 4: a failed job must never produce an ingest-able success payload."""
    print("\n================================================================")
    print("  Step 4: failed job — must not produce ingest-able success payload")
    print("================================================================\n")

    # Case A: make_summary_json is only called on success in real service code.
    # We simulate a bypass_fail_job scenario: the service errors out and never
    # calls make_summary_json(). Verify that a "failed" wrapper is rejected.
    failed_attempt = {
        # Someone tries to craft a success payload from a failed job
        "algorithm_key": "rice_cultivation_plan",
        "algorithm_version": "0.1.0",
        "job_id": str(uuid.uuid4()),
        "external_task_id": "task_failed_001",
        "result_type": "cultivation_plan",
        "output_mode": None,
        "scope": {},
        "summary": {"error": "PDF generation crashed", "status": "failed"},
        "numeric_result_allowed": True,   # forged — should be rejected
        "review_required": False,          # forged — should be rejected
        "confidence_level": "high",
        "blocked_actions": [],
        "limitations": [],
        "artifacts": [
            {
                "type": "report_pdf",
                "file_name": "result.pdf",
                "storage_uri": "/data/tasks/task_001/result.pdf",  # leaked internal path
                "public_download_path": "/api/download/pdf/task_001",
                "is_primary": True,
            }
        ],
    }

    violations = _validate(failed_attempt, source="failed-as-success")
    required_violations = {
        "numeric_result_allowed": any("numeric_result_allowed" in v for v in violations),
        "review_required": any("review_required" in v for v in violations),
        "blocked_actions": any("blocked_actions" in v for v in violations),
        "storage_uri": any("storage_uri" in v for v in violations),
    }

    all_caught = all(required_violations.values())
    if all_caught:
        _pass(
            "failed-job-as-success rejected by contract",
            f"{len(violations)} violation(s) detected",
        )
        for k, caught in required_violations.items():
            _pass(f"  violation caught: {k}")
    else:
        not_caught = [k for k, v in required_violations.items() if not v]
        _fail("failed-job-as-success NOT fully rejected", f"missed violations: {not_caught}")

    # Case B: make_summary_json() with policy defaults should always produce safe output
    from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES

    for alg_key in KNOWN_ALGORITHM_KEYS:
        s = make_summary_json(
            algorithm_key=alg_key,
            alg_job_id=uuid.uuid4(),
            external_task_id="policy-check",
        )
        if s["numeric_result_allowed"] is not False:
            _fail(f"SAFETY_POLICIES: {alg_key} numeric_result_allowed not False")
        elif s["review_required"] is not True:
            _fail(f"SAFETY_POLICIES: {alg_key} review_required not True")
        else:
            _pass(f"SAFETY_POLICIES: {alg_key} defaults safe")


def smoke_boundary_task_id_vs_result_id():
    """Step 5: confirm task_id/report_id boundary — no business result_id in payload."""
    print("\n================================================================")
    print("  Step 5: task_id / report_id ≠ business result_id boundary")
    print("================================================================\n")

    from algorithm_runtime.alg_bypass import make_summary_json

    # job_id in summary.json is a UUID from alg.algorithm_jobs, not a business result_id
    alg_job_id = uuid.uuid4()
    external_task_id = "task_20260101_abc123"
    report_id = "20260101_abc123"  # cultivation-specific ID in summary dict

    s = make_summary_json(
        algorithm_key="rice_cultivation_plan",
        alg_job_id=alg_job_id,
        external_task_id=external_task_id,
        summary={"report_id": report_id},
    )

    # Confirm job_id is the alg-side UUID
    if str(s["job_id"]) == str(alg_job_id):
        _pass("job_id in summary.json is alg-side UUID", str(alg_job_id))
    else:
        _fail("job_id mismatch", f"expected {alg_job_id}, got {s['job_id']}")

    # Confirm no top-level result_id field
    if "result_id" not in s:
        _pass("summary.json has no result_id field (business boundary maintained)")
    else:
        _fail("summary.json must not have result_id", f"found: {s['result_id']!r}")

    # Confirm no business master-data fields
    business_fields = ["user_id", "org_id", "farm_id", "farm_operation_id"]
    leaked = [f for f in business_fields if f in s]
    if not leaked:
        _pass("no business master-data fields in summary.json", "user_id/org_id/farm_id absent")
    else:
        _fail("business master-data leaked into summary.json", str(leaked))

    # report_id stays inside summary dict (algorithm-specific, not promoted to top-level)
    if s.get("summary", {}).get("report_id") == report_id:
        _pass("report_id contained in summary dict (not promoted to top level)")
    else:
        _fail("report_id not found in summary dict")


def smoke_optional_live_endpoint():
    """Step 6 (optional): POST to rice_agent_system ingest-summary if URL is set."""
    print("\n================================================================")
    print("  Step 6: optional live endpoint POST (rice_agent_system)")
    print("================================================================\n")

    base_url = os.environ.get("RICE_AGENT_SYSTEM_BASE_URL", "").strip().rstrip("/")
    if not base_url:
        print("  SKIP  RICE_AGENT_SYSTEM_BASE_URL not set — skipping live endpoint check")
        print("        To enable: RICE_AGENT_SYSTEM_BASE_URL=http://localhost:8000 \\")
        print("            python scripts/smoke_result_bundle_contract.py")
        return

    try:
        import urllib.request
        import urllib.error

        endpoint = f"{base_url}/api/algorithm-results/ingest-summary"

        # Use the cultivation fixture as the test payload
        fixture_path = FIXTURES_DIR / "cultivation_plan_summary.json"
        payload = json.loads(fixture_path.read_text(encoding="utf-8"))

        req_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=req_body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                status = resp.status
                body = resp.read(2000).decode("utf-8", errors="replace")
                if status in (200, 201, 202):
                    _pass(f"POST {endpoint}", f"HTTP {status}: {body[:120]}")
                else:
                    _fail(f"POST {endpoint}", f"HTTP {status}: {body[:120]}")
        except urllib.error.HTTPError as e:
            body = e.read(2000).decode("utf-8", errors="replace")
            if e.code == 422:
                # 422 = validation error from the ingestion endpoint — that's useful feedback
                _fail(f"POST {endpoint}", f"HTTP 422 (schema mismatch): {body[:200]}")
            elif e.code in (200, 201, 202):
                _pass(f"POST {endpoint}", f"HTTP {e.code}")
            else:
                _fail(f"POST {endpoint}", f"HTTP {e.code}: {body[:120]}")
        except urllib.error.URLError as e:
            _fail(f"POST {endpoint}", f"connection failed: {e.reason}")

    except Exception as e:
        _fail("live endpoint smoke", str(e))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    print("=" * 64)
    print("  Result Bundle Ingestion Contract Smoke")
    print("  (P1-29C delivery chain validation)")
    print("=" * 64)

    smoke_fixture_contract()
    smoke_live_summary_json()
    smoke_artifact_storage_uri_semantics()
    smoke_failed_job_not_ingestable()
    smoke_boundary_task_id_vs_result_id()
    smoke_optional_live_endpoint()

    total = _PASS + _FAIL
    print(f"\n{'=' * 64}")
    print(f"  CONTRACT SMOKE SUMMARY")
    print(f"{'=' * 64}")
    print(f"  {_PASS}/{total} checks passed\n")
    if _FAIL:
        print("  Failed checks — see above.", file=sys.stderr)
        return 1
    print("  All contract checks satisfied.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
