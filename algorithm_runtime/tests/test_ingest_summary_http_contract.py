"""HTTP contract tests for rice_agent_system ingest-summary endpoint.

All tests in this module are SKIPPED unless RICE_AGENT_SYSTEM_BASE_URL is set.
They never touch the rice_agent_system database directly.

Environment variables:
    RICE_AGENT_SYSTEM_BASE_URL          Base URL of rice_agent_system (required to run)
    RICE_AGENT_SYSTEM_INTERNAL_TOKEN    Bearer token (preferred)
    RICE_AGENT_SYSTEM_AUTH_HEADER       Raw "Header: value" string (fallback)

Usage:
    # Offline — all tests skip
    pytest algorithm_runtime/tests/test_ingest_summary_http_contract.py -v

    # Live
    RICE_AGENT_SYSTEM_BASE_URL=http://localhost:8000 \\
    RICE_AGENT_SYSTEM_INTERNAL_TOKEN=dev-token \\
        pytest algorithm_runtime/tests/test_ingest_summary_http_contract.py -v
"""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES_DIR = ROOT / "fixtures" / "summary_payloads"

FIXTURE_FILES = [
    "cultivation_plan_summary.json",
    "rgb_prescription_summary.json",
    "uav_multispectral_prescription_summary.json",
    "satellite_prescription_summary.json",
]

# Fields that must never appear in any response body from the business side
_FORBIDDEN_RESPONSE_PATTERNS = [
    r'"storage_uri"',
    r'"file_path"',
    r'"absolute_path"',
    r'"local_path"',
    r'"internal_base_url"',
    r'"[A-Za-z]:\\\\',
    r'"/Users/',
    r'"/home/',
    r'"/tmp/',
    r'"/var/',
    r'"http://localhost',
    r'"http://127\.0\.0\.',
]

# ---------------------------------------------------------------------------
# Skip decorator — skip all tests unless BASE_URL is configured
# ---------------------------------------------------------------------------

_BASE_URL = os.environ.get("RICE_AGENT_SYSTEM_BASE_URL", "").strip().rstrip("/")
_SKIP_REASON = (
    "RICE_AGENT_SYSTEM_BASE_URL not set — "
    "set it to run live HTTP contract tests against rice_agent_system"
)
requires_base_url = unittest.skipUnless(_BASE_URL, _SKIP_REASON)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _build_headers() -> dict[str, str]:
    headers: dict[str, str] = {"Content-Type": "application/json"}
    token = os.environ.get("RICE_AGENT_SYSTEM_INTERNAL_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
        return headers
    raw = os.environ.get("RICE_AGENT_SYSTEM_AUTH_HEADER", "").strip()
    if raw and ":" in raw:
        name, _, value = raw.partition(":")
        headers[name.strip()] = value.strip()
    return headers


def _post(url: str, payload: dict) -> tuple[int, str]:
    headers = _build_headers()
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read(8192).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(8192).decode("utf-8", errors="replace")


def _endpoint() -> str:
    return f"{_BASE_URL}/api/algorithm-results/ingest-summary"


def _load_fixture(filename: str) -> dict:
    path = FIXTURES_DIR / filename
    assert path.exists(), f"Fixture file missing: {path}"
    return json.loads(path.read_text(encoding="utf-8"))


def _assert_no_forbidden_fields(body: str, context: str) -> None:
    for pattern in _FORBIDDEN_RESPONSE_PATTERNS:
        assert not re.search(pattern, body), (
            f"{context}: response body contains forbidden internal field "
            f"matching {pattern!r} — internal storage paths must not be exposed to business layer"
        )


def _extract_result_id(resp_json: dict) -> str | None:
    """Try common response shapes to find the business-side result_id."""
    return (
        resp_json.get("result_id")
        or resp_json.get("id")
        or (resp_json.get("data") or {}).get("result_id")
        or (resp_json.get("data") or {}).get("id")
    )


# ---------------------------------------------------------------------------
# Test: success payloads accepted
# ---------------------------------------------------------------------------

@requires_base_url
class TestSuccessPayloadsAccepted(unittest.TestCase):
    """All four success fixture payloads must be accepted with 2xx."""

    def _post_fixture(self, filename: str) -> tuple[int, dict, str]:
        payload = _load_fixture(filename)
        status, body = _post(_endpoint(), payload)
        try:
            resp_json = json.loads(body)
        except json.JSONDecodeError:
            resp_json = {}
        return status, resp_json, body

    def _assert_accepted(self, filename: str) -> tuple[dict, str, str]:
        payload = _load_fixture(filename)
        alg_job_id = str(payload.get("job_id", ""))
        status, resp_json, body = self._post_fixture(filename)
        self.assertIn(
            status, (200, 201, 202),
            f"{filename}: expected 2xx, got HTTP {status}. body={body[:300]}"
        )
        return resp_json, body, alg_job_id

    def test_cultivation_plan_accepted(self):
        self._assert_accepted("cultivation_plan_summary.json")

    def test_rgb_prescription_accepted(self):
        self._assert_accepted("rgb_prescription_summary.json")

    def test_uav_multispectral_accepted(self):
        self._assert_accepted("uav_multispectral_prescription_summary.json")

    def test_satellite_prescription_accepted(self):
        self._assert_accepted("satellite_prescription_summary.json")


# ---------------------------------------------------------------------------
# Test: business result_id ≠ algorithm job_id
# ---------------------------------------------------------------------------

@requires_base_url
class TestResultIdBoundary(unittest.TestCase):
    """Response result_id must be a business-side ID generated by rice_agent_system,
    not the algorithm-side job_id UUID."""

    def _check_result_id(self, filename: str) -> None:
        payload = _load_fixture(filename)
        alg_job_id = str(payload.get("job_id", ""))

        status, body = _post(_endpoint(), payload)
        self.assertIn(status, (200, 201, 202),
                      f"{filename}: HTTP {status} — {body[:200]}")

        resp_json = json.loads(body)
        result_id = _extract_result_id(resp_json)

        self.assertIsNotNone(
            result_id,
            f"{filename}: response must contain a business-side result_id "
            f"(checked keys: result_id, id, data.result_id, data.id). "
            f"body={body[:300]}"
        )
        self.assertNotEqual(
            str(result_id), alg_job_id,
            f"{filename}: result_id must not equal algorithm-side job_id — "
            f"the business side must assign its own ID. "
            f"result_id={result_id!r}, job_id={alg_job_id!r}"
        )

    def test_cultivation_result_id_not_job_id(self):
        self._check_result_id("cultivation_plan_summary.json")

    def test_rgb_result_id_not_job_id(self):
        self._check_result_id("rgb_prescription_summary.json")

    def test_uav_result_id_not_job_id(self):
        self._check_result_id("uav_multispectral_prescription_summary.json")

    def test_satellite_result_id_not_job_id(self):
        self._check_result_id("satellite_prescription_summary.json")


# ---------------------------------------------------------------------------
# Test: safety fields preserved
# ---------------------------------------------------------------------------

@requires_base_url
class TestSafetyFieldsPreserved(unittest.TestCase):
    """If the response echoes back safety fields, they must retain correct values."""

    def _check_safety(self, filename: str) -> None:
        payload = _load_fixture(filename)
        status, body = _post(_endpoint(), payload)
        self.assertIn(status, (200, 201, 202),
                      f"{filename}: HTTP {status} — {body[:200]}")

        resp_json = json.loads(body)
        data = resp_json.get("data", resp_json)

        # Only check if the field is echoed back — don't fail if it's absent
        if "numeric_result_allowed" in data:
            self.assertFalse(
                data["numeric_result_allowed"],
                f"{filename}: numeric_result_allowed must remain false in response"
            )
        if "review_required" in data:
            self.assertTrue(
                data["review_required"],
                f"{filename}: review_required must remain true in response"
            )
        if "blocked_actions" in data:
            self.assertGreater(
                len(data["blocked_actions"]), 0,
                f"{filename}: blocked_actions must be non-empty in response"
            )
        if "limitations" in data:
            self.assertGreater(
                len(data["limitations"]), 0,
                f"{filename}: limitations must be non-empty in response"
            )

    def test_cultivation_safety_preserved(self):
        self._check_safety("cultivation_plan_summary.json")

    def test_rgb_safety_preserved(self):
        self._check_safety("rgb_prescription_summary.json")

    def test_uav_safety_preserved(self):
        self._check_safety("uav_multispectral_prescription_summary.json")

    def test_satellite_safety_preserved(self):
        self._check_safety("satellite_prescription_summary.json")


# ---------------------------------------------------------------------------
# Test: failed / forged payload rejected
# ---------------------------------------------------------------------------

@requires_base_url
class TestFailedPayloadRejected(unittest.TestCase):
    """Forged success payload from a failed job must be rejected with 4xx."""

    def _forged_payload(self) -> dict:
        return {
            "algorithm_key": "rice_cultivation_plan",
            "algorithm_version": "0.1.0",
            "job_id": str(uuid.uuid4()),
            "external_task_id": f"smoke-forged-{uuid.uuid4().hex[:8]}",
            "result_type": "cultivation_plan",
            "output_mode": None,
            "scope": {},
            "summary": {"status": "failed", "error": "PDF generation crashed"},
            "numeric_result_allowed": True,   # forged
            "review_required": False,          # forged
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

    def test_forged_failed_payload_rejected(self):
        payload = self._forged_payload()
        status, body = _post(_endpoint(), payload)
        self.assertGreaterEqual(status, 400,
                                f"Forged failed-job payload must be rejected (4xx), "
                                f"got HTTP {status}. body={body[:300]}")
        self.assertLess(status, 500,
                        f"Expected 4xx rejection, got 5xx server error. body={body[:200]}")

    def test_forged_payload_with_numeric_result_allowed_true_rejected(self):
        payload = self._forged_payload()
        payload["numeric_result_allowed"] = True
        payload["review_required"] = True
        payload["blocked_actions"] = ["apply_fertilizer_directly"]
        payload["limitations"] = ["needs review"]
        status, body = _post(_endpoint(), payload)
        self.assertGreaterEqual(status, 400,
                                f"Payload with numeric_result_allowed=True must be rejected, "
                                f"got HTTP {status}")


# ---------------------------------------------------------------------------
# Test: no internal paths in response
# ---------------------------------------------------------------------------

@requires_base_url
class TestNoInternalPathsInResponse(unittest.TestCase):
    """Business-side response must not expose storage_uri or raw filesystem paths."""

    def _check_no_internal_paths(self, filename: str) -> None:
        payload = _load_fixture(filename)
        status, body = _post(_endpoint(), payload)
        if status not in (200, 201, 202):
            self.skipTest(f"Endpoint returned HTTP {status} — skipping path boundary check")
        _assert_no_forbidden_fields(body, filename)

    def test_cultivation_no_internal_paths(self):
        self._check_no_internal_paths("cultivation_plan_summary.json")

    def test_rgb_no_internal_paths(self):
        self._check_no_internal_paths("rgb_prescription_summary.json")

    def test_uav_no_internal_paths(self):
        self._check_no_internal_paths("uav_multispectral_prescription_summary.json")

    def test_satellite_no_internal_paths(self):
        self._check_no_internal_paths("satellite_prescription_summary.json")


# ---------------------------------------------------------------------------
# Test: artifact public_download_path boundary in response
# ---------------------------------------------------------------------------

@requires_base_url
class TestArtifactPublicPathBoundary(unittest.TestCase):
    """If the response echoes back artifact paths, they must be relative API paths,
    not raw local paths or localhost URLs."""

    def test_response_artifacts_not_raw_paths(self):
        payload = _load_fixture("cultivation_plan_summary.json")
        status, body = _post(_endpoint(), payload)
        if status not in (200, 201, 202):
            self.skipTest(f"Endpoint returned HTTP {status}")

        try:
            resp_json = json.loads(body)
        except json.JSONDecodeError:
            return  # no JSON body — nothing to check

        artifacts = (
            resp_json.get("artifacts")
            or (resp_json.get("data") or {}).get("artifacts")
            or []
        )

        for i, art in enumerate(artifacts):
            pdp = str(art.get("public_download_path", ""))
            if not pdp:
                continue
            self.assertFalse(
                pdp.startswith("http://localhost") or pdp.startswith("http://127."),
                f"artifact[{i}] public_download_path is a localhost URL: {pdp!r}"
            )
            self.assertFalse(
                re.match(r"^[A-Za-z]:\\", pdp),
                f"artifact[{i}] public_download_path is a Windows path: {pdp!r}"
            )
            self.assertFalse(
                any(pdp.startswith(p) for p in ("/Users/", "/home/", "/tmp/", "/var/")),
                f"artifact[{i}] public_download_path is a raw Unix path: {pdp!r}"
            )


if __name__ == "__main__":
    unittest.main()
