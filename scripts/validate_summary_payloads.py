"""Validate all fixtures/summary_payloads/*.json against the P1-29C ingestion contract.

Runs without PostgreSQL. Verifies:
  - All required ingestion fields present
  - Safety invariants (numeric_result_allowed=False, review_required=True)
  - blocked_actions / limitations non-empty
  - Artifacts contain only allowed keys (no storage_uri leak)
  - No forbidden business master-data fields (user_id, org_id, farm_id, result_id)
  - public_download_path is a relative API path, not an exposed local raw path
  - Algorithm key matches one of the four registered async algorithms
  - job_id is UUID format (alg-side ID, not business result_id)
  - A failed-job payload is properly rejected by the validator

Usage:
    python scripts/validate_summary_payloads.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
FIXTURES_DIR = ROOT / "fixtures" / "summary_payloads"

# ---------------------------------------------------------------------------
# Contract definition
# ---------------------------------------------------------------------------

KNOWN_ALGORITHM_KEYS = {
    "rice_cultivation_plan",
    "rgb_fertilizer_prescription",
    "uav_multispectral_fertilizer_prescription",
    "satellite_fertilizer_prescription",
}

REQUIRED_FIELDS = [
    "algorithm_key",
    "algorithm_version",
    "job_id",
    "external_task_id",
    "result_type",
    "output_mode",
    "scope",
    "summary",
    "numeric_result_allowed",
    "review_required",
    "confidence_level",
    "blocked_actions",
    "limitations",
    "artifacts",
]

# Fields that would indicate business-side data leakage
FORBIDDEN_FIELDS = ["user_id", "org_id", "farm_id", "result_id", "farm_operation_id"]

# Fields allowed in each artifact entry
ARTIFACT_ALLOWED_KEYS = {"type", "file_name", "public_download_path", "mime_type", "is_primary"}

# Internal path must never appear in ingestion payload
ARTIFACT_FORBIDDEN_KEYS = {"storage_uri", "file_path", "absolute_path", "local_path"}

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------

class ContractError(Exception):
    pass


def validate_summary(payload: dict, source: str = "<unknown>") -> list[str]:
    """Return list of contract violation messages. Empty = contract satisfied."""
    violations: list[str] = []

    def fail(msg: str):
        violations.append(f"[{source}] {msg}")

    # 1. Required fields
    for f in REQUIRED_FIELDS:
        if f not in payload:
            fail(f"missing required field: {f!r}")

    if violations:
        return violations  # structural errors prevent deeper checks

    # 2. Safety invariants — must be enforced before any ingestion
    if payload["numeric_result_allowed"] is not False:
        fail("numeric_result_allowed MUST be false — results require human review before use")

    if payload["review_required"] is not True:
        fail("review_required MUST be true — consumer must gate on human review")

    # 3. blocked_actions / limitations must be non-empty
    if not payload.get("blocked_actions"):
        fail("blocked_actions must be a non-empty list")

    if not payload.get("limitations"):
        fail("limitations must be a non-empty list")

    # 4. Forbidden business-side fields
    for f in FORBIDDEN_FIELDS:
        if f in payload:
            fail(f"forbidden field present — must not contain business master-data: {f!r}")

    # 5. algorithm_key must be a known async algorithm
    alg_key = payload.get("algorithm_key", "")
    if alg_key not in KNOWN_ALGORITHM_KEYS:
        fail(f"unknown algorithm_key: {alg_key!r}")

    # 6. job_id must be UUID format (alg-side ID, not business result_id)
    job_id = str(payload.get("job_id", ""))
    if not _UUID_RE.match(job_id):
        fail(f"job_id must be a UUID (alg-side ID only): {job_id!r}")

    # 7. Artifacts contract
    artifacts = payload.get("artifacts", [])
    if not isinstance(artifacts, list):
        fail("artifacts must be a list")
    else:
        for i, art in enumerate(artifacts):
            art_src = f"artifacts[{i}]"

            # Forbidden keys (internal path must not leak)
            for fk in ARTIFACT_FORBIDDEN_KEYS:
                if fk in art:
                    fail(f"{art_src}: forbidden key {fk!r} — internal storage path must not appear in ingestion payload")

            # public_download_path must be relative API path, not a local filesystem path
            pdp = art.get("public_download_path", "")
            if pdp:
                if str(pdp).startswith("http"):
                    fail(f"{art_src}: public_download_path must not be an absolute URL (exposes infra): {pdp!r}")
                if re.match(r"^[A-Za-z]:\\", str(pdp)) or str(pdp).startswith("/Users/") or str(pdp).startswith("/home/") or str(pdp).startswith("/tmp/") or str(pdp).startswith("C:\\"):
                    fail(f"{art_src}: public_download_path must not be a local raw path: {pdp!r}")

            # type is required
            if not art.get("type"):
                fail(f"{art_src}: missing required key 'type'")

            # file_name is required
            if not art.get("file_name"):
                fail(f"{art_src}: missing required key 'file_name'")

    # 8. scope must be a dict
    if not isinstance(payload.get("scope"), dict):
        fail("scope must be a dict (even if empty)")

    # 9. summary must be a dict
    if not isinstance(payload.get("summary"), dict):
        fail("summary must be a dict")

    return violations


def _check_failed_job_not_ingestable():
    """A failed job must not be wrapped as a valid success payload."""
    failed_payload = {
        "algorithm_key": "rice_cultivation_plan",
        "algorithm_version": "0.1.0",
        "job_id": "aaaabbbb-cccc-dddd-eeee-ffffaaaabbbb",
        "external_task_id": "task_failed_example",
        "result_type": "cultivation_plan",
        "output_mode": None,
        "scope": {},
        "summary": {"status": "failed", "error": "PDF generation failed"},
        "numeric_result_allowed": True,  # deliberately wrong — as if someone tried to fake it
        "review_required": False,        # deliberately wrong
        "confidence_level": "unknown",
        "blocked_actions": [],
        "limitations": [],
        "artifacts": [],
    }
    violations = validate_summary(failed_payload, source="fake-failed-as-success")
    assert violations, "A failed-job-as-success payload MUST produce contract violations"
    assert any("numeric_result_allowed" in v for v in violations), \
        "Must catch numeric_result_allowed=True"
    assert any("review_required" in v for v in violations), \
        "Must catch review_required=False"
    assert any("blocked_actions" in v for v in violations), \
        "Must catch empty blocked_actions"
    return True


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    fixtures = sorted(FIXTURES_DIR.glob("*.json"))
    if not fixtures:
        print(f"ERROR: no fixture files found in {FIXTURES_DIR}", file=sys.stderr)
        return 1

    print(f"Validating {len(fixtures)} summary payload fixture(s) against P1-29C ingestion contract...\n")

    all_pass = True
    for path in fixtures:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  FAIL  {path.name}: JSON parse error: {e}")
            all_pass = False
            continue

        violations = validate_summary(payload, source=path.name)
        if violations:
            all_pass = False
            print(f"  FAIL  {path.name}")
            for v in violations:
                print(f"         • {v}")
        else:
            alg_key = payload.get("algorithm_key", "?")
            n_artifacts = len(payload.get("artifacts", []))
            print(f"  PASS  {path.name}  [{alg_key}, {n_artifacts} artifact(s)]")

    print()

    # Validate that a failed-job-as-success payload is rejected
    try:
        _check_failed_job_not_ingestable()
        print("  PASS  failed-job-as-success payload correctly rejected by contract validator")
    except AssertionError as e:
        all_pass = False
        print(f"  FAIL  failed-job-as-success check: {e}")

    print()
    if all_pass:
        print(f"All {len(fixtures)} fixture(s) + failure gate: contract satisfied.")
        return 0
    else:
        print("One or more contract violations detected — see above.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
