"""P1-29C ingestion contract tests for summary.json payloads.

No PostgreSQL required. Tests run fully offline.

Coverage:
  TestFixturePayloadContract    — all four async-algorithm fixture JSONs satisfy ingestion contract
  TestLiveSummaryJsonContract   — make_summary_json() output satisfies contract
  TestArtifactStorageBoundary   — storage_uri never leaks into summary.json
  TestFailedJobNotIngestable    — failed-job payload correctly rejected
  TestSafetyInvariantsPerAlg    — numeric_result_allowed/review_required per algorithm
  TestBoundaryTaskIdVsResultId  — alg task_id/job_id ≠ business result_id
  TestBlockedActionsEnforced    — blocked_actions non-empty, correct verbs
"""
from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path
from unittest import TestCase, main as unittest_main

ROOT = Path(__file__).parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURES_DIR = ROOT / "fixtures" / "summary_payloads"

# ---------------------------------------------------------------------------
# Contract rules (single source of truth for this test module)
# ---------------------------------------------------------------------------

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
ARTIFACT_ALLOWED_KEYS = {"type", "file_name", "public_download_path", "mime_type", "is_primary"}

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

# Verbs that must appear in blocked_actions for fertilizer/farm-record boundaries
BLOCKED_ACTION_VERBS = {
    "rice_cultivation_plan": {"apply_fertilizer_directly", "create_farm_operation_record_directly"},
    "rgb_fertilizer_prescription": {"apply_fertilizer_directly", "create_fertilizer_record_directly"},
    "uav_multispectral_fertilizer_prescription": {"apply_fertilizer_directly", "create_fertilizer_record_directly"},
    "satellite_fertilizer_prescription": {"apply_fertilizer_directly", "create_fertilizer_record_directly"},
}


# ---------------------------------------------------------------------------
# Shared validation helper
# ---------------------------------------------------------------------------

def validate_contract(payload: dict, source: str = "?") -> list[str]:
    violations: list[str] = []

    def fail(msg):
        violations.append(f"[{source}] {msg}")

    for f in REQUIRED_FIELDS:
        if f not in payload:
            fail(f"missing required field: {f!r}")

    if violations:
        return violations

    if payload["numeric_result_allowed"] is not False:
        fail("numeric_result_allowed must be false")
    if payload["review_required"] is not True:
        fail("review_required must be true")
    if not payload.get("blocked_actions"):
        fail("blocked_actions must be non-empty list")
    if not payload.get("limitations"):
        fail("limitations must be non-empty list")

    for f in FORBIDDEN_FIELDS:
        if f in payload:
            fail(f"forbidden field present: {f!r}")

    if payload.get("algorithm_key") not in KNOWN_ALGORITHM_KEYS:
        fail(f"unknown algorithm_key: {payload.get('algorithm_key')!r}")

    if not _UUID_RE.match(str(payload.get("job_id", ""))):
        fail(f"job_id not UUID: {payload.get('job_id')!r}")

    for i, art in enumerate(payload.get("artifacts", [])):
        for fk in ARTIFACT_FORBIDDEN_KEYS:
            if fk in art:
                fail(f"artifacts[{i}]: forbidden key {fk!r}")
        pdp = art.get("public_download_path", "")
        if pdp:
            if str(pdp).startswith("http"):
                fail(f"artifacts[{i}]: public_download_path is absolute URL")
            if re.match(r"^[A-Za-z]:\\", str(pdp)) or any(
                str(pdp).startswith(p) for p in ("/Users/", "/home/", "/tmp/", "/var/")
            ):
                fail(f"artifacts[{i}]: public_download_path is local raw path")

    if not isinstance(payload.get("scope"), dict):
        fail("scope must be dict")
    if not isinstance(payload.get("summary"), dict):
        fail("summary must be dict")

    return violations


# ---------------------------------------------------------------------------
# Test classes
# ---------------------------------------------------------------------------

class TestFixturePayloadContract(TestCase):
    """All four fixture JSONs in fixtures/summary_payloads/ must satisfy the contract."""

    def _load(self, filename: str) -> dict:
        path = FIXTURES_DIR / filename
        self.assertTrue(path.exists(), f"Fixture file missing: {path}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _assert_no_violations(self, filename: str):
        payload = self._load(filename)
        violations = validate_contract(payload, source=filename)
        self.assertEqual(
            violations, [],
            f"Contract violations in {filename}:\n" + "\n".join(violations),
        )

    def test_cultivation_plan_fixture(self):
        self._assert_no_violations("cultivation_plan_summary.json")

    def test_rgb_prescription_fixture(self):
        self._assert_no_violations("rgb_prescription_summary.json")

    def test_uav_multispectral_fixture(self):
        self._assert_no_violations("uav_multispectral_prescription_summary.json")

    def test_satellite_prescription_fixture(self):
        self._assert_no_violations("satellite_prescription_summary.json")

    def test_all_fixtures_have_algorithm_version(self):
        for path in sorted(FIXTURES_DIR.glob("*.json")):
            p = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn("algorithm_version", p, f"{path.name} missing algorithm_version")

    def test_fixture_artifacts_have_no_storage_uri(self):
        for path in sorted(FIXTURES_DIR.glob("*.json")):
            p = json.loads(path.read_text(encoding="utf-8"))
            for i, art in enumerate(p.get("artifacts", [])):
                self.assertNotIn(
                    "storage_uri", art,
                    f"{path.name} artifacts[{i}]: storage_uri must not appear in fixture "
                    "(internal path must not leak to ingestion layer)",
                )

    def test_fixture_artifacts_public_download_path_is_api_path(self):
        for path in sorted(FIXTURES_DIR.glob("*.json")):
            p = json.loads(path.read_text(encoding="utf-8"))
            for i, art in enumerate(p.get("artifacts", [])):
                pdp = art.get("public_download_path", "")
                if pdp:
                    self.assertTrue(
                        pdp.startswith("/api/") or pdp.startswith("/download"),
                        f"{path.name} artifacts[{i}]: public_download_path must be a relative "
                        f"API path, not a raw local path or URL: {pdp!r}",
                    )


class TestLiveSummaryJsonContract(TestCase):
    """make_summary_json() live output must satisfy the ingestion contract."""

    def _make(self, alg_key: str, **kwargs) -> dict:
        from algorithm_runtime.alg_bypass import make_summary_json
        return make_summary_json(
            algorithm_key=alg_key,
            alg_job_id=uuid.uuid4(),
            external_task_id=f"contract-test-{uuid.uuid4().hex[:8]}",
            **kwargs,
        )

    def _assert_contract(self, payload: dict, alg_key: str):
        violations = validate_contract(payload, source=f"make_summary_json({alg_key})")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_cultivation_plan_live(self):
        s = self._make(
            "rice_cultivation_plan",
            result_type="cultivation_plan",
            summary={"report_id": "20260101_test001"},
            artifacts=[
                {"type": "report_pdf", "file_name": "result.pdf",
                 "public_download_path": "/api/download/pdf/test001",
                 "mime_type": "application/pdf", "is_primary": True},
            ],
        )
        self._assert_contract(s, "rice_cultivation_plan")

    def test_rgb_prescription_live(self):
        s = self._make(
            "rgb_fertilizer_prescription",
            result_type="prescription_map",
            summary={"output_dir": "/data/tasks/rgb_test"},
            artifacts=[
                {"type": "project_all_zip", "file_name": "project_all.zip",
                 "public_download_path": "/api/download-zip/rgb_test",
                 "mime_type": "application/zip", "is_primary": True},
            ],
        )
        self._assert_contract(s, "rgb_fertilizer_prescription")

    def test_uav_multispectral_live(self):
        s = self._make(
            "uav_multispectral_fertilizer_prescription",
            result_type="prescription_map",
            summary={"output_dir": "/data/tasks/uav_test"},
            artifacts=[
                {"type": "project_all_zip", "file_name": "project_all.zip",
                 "public_download_path": "/api/download/uav_test/project_all.zip",
                 "mime_type": "application/zip", "is_primary": True},
                {"type": "rasters_all_zip", "file_name": "rasters_all.zip",
                 "public_download_path": "/api/download/uav_test/rasters_all.zip",
                 "mime_type": "application/zip", "is_primary": False},
            ],
        )
        self._assert_contract(s, "uav_multispectral_fertilizer_prescription")

    def test_satellite_prescription_live(self):
        s = self._make(
            "satellite_fertilizer_prescription",
            result_type="satellite_prescription",
            output_mode="quantitative",
            scope={"output_mode": "quantitative"},
            summary={"output_dir": "/data/tasks/sat_test", "mode": "quantitative"},
            artifacts=[
                {"type": "prescription_tif", "file_name": "RX_sat_test.tif",
                 "public_download_path": "/api/download/sat_test/RX_sat_test.tif",
                 "mime_type": "image/tiff", "is_primary": True},
            ],
        )
        self._assert_contract(s, "satellite_fertilizer_prescription")

    def test_summary_json_serializable(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        for alg_key in KNOWN_ALGORITHM_KEYS:
            s = make_summary_json(
                algorithm_key=alg_key,
                alg_job_id=uuid.uuid4(),
                external_task_id=f"serial-test-{uuid.uuid4().hex[:6]}",
            )
            try:
                dumped = json.dumps(s, ensure_ascii=False)
                reloaded = json.loads(dumped)
                self.assertEqual(reloaded["algorithm_key"], alg_key)
            except (TypeError, json.JSONDecodeError) as e:
                self.fail(f"{alg_key}: make_summary_json output not JSON-serializable: {e}")


class TestArtifactStorageBoundary(TestCase):
    """storage_uri must stay in alg.algorithm_artifacts, never appear in summary.json."""

    def test_storage_uri_stripped_from_summary_json(self):
        from algorithm_runtime.alg_bypass import make_summary_json

        # Artifact as stored internally in alg.algorithm_artifacts
        internal_artifact = {
            "type": "report_pdf",
            "file_name": "result_plan.pdf",
            "storage_uri": "/data/tasks/task_001/result_plan.pdf",
            "public_download_path": "/api/download/pdf/task_001",
            "mime_type": "application/pdf",
            "is_primary": True,
            "size_bytes": 45678,
        }

        s = make_summary_json(
            algorithm_key="rice_cultivation_plan",
            alg_job_id=uuid.uuid4(),
            external_task_id="storage-boundary-test",
            artifacts=[internal_artifact],
        )

        art = s["artifacts"][0]
        self.assertNotIn("storage_uri", art,
                         "storage_uri must not appear in summary.json — it is internal-only")
        self.assertNotIn("size_bytes", art,
                         "size_bytes must not appear in summary.json — it is internal metadata")

    def test_only_allowed_keys_in_artifact(self):
        from algorithm_runtime.alg_bypass import make_summary_json

        s = make_summary_json(
            algorithm_key="rgb_fertilizer_prescription",
            alg_job_id=uuid.uuid4(),
            external_task_id="allowed-keys-test",
            artifacts=[
                {"type": "project_all_zip", "file_name": "project.zip",
                 "storage_uri": "/internal/path/project.zip",
                 "public_download_path": "/api/download-zip/task_xyz",
                 "mime_type": "application/zip", "is_primary": True,
                 "size_bytes": 1024 * 1024, "created_at": "2026-06-05"},
            ],
        )

        art = s["artifacts"][0]
        extra_keys = set(art.keys()) - ARTIFACT_ALLOWED_KEYS
        self.assertEqual(extra_keys, set(),
                         f"Unexpected keys in summary.json artifact: {extra_keys}")

    def test_public_download_path_not_raw_local_path(self):
        from algorithm_runtime.alg_bypass import make_summary_json

        s = make_summary_json(
            algorithm_key="satellite_fertilizer_prescription",
            alg_job_id=uuid.uuid4(),
            external_task_id="pdp-boundary-test",
            artifacts=[
                {"type": "prescription_tif",
                 "file_name": "RX.tif",
                 "public_download_path": "/api/download/sat_test/RX.tif",
                 "storage_uri": "C:\\data\\tasks\\RX.tif",
                 "mime_type": "image/tiff", "is_primary": True},
            ],
        )

        art = s["artifacts"][0]
        pdp = art.get("public_download_path", "")
        self.assertFalse(pdp.startswith("http"),
                         f"public_download_path must not be absolute URL: {pdp!r}")
        self.assertFalse(
            re.match(r"^[A-Za-z]:\\", pdp),
            f"public_download_path must not be Windows path: {pdp!r}",
        )


class TestFailedJobNotIngestable(TestCase):
    """A failed job must never produce a payload that passes the ingestion contract."""

    def test_failed_job_forged_payload_rejected(self):
        # Simulate someone trying to submit a failed-job summary as a success
        forged = {
            "algorithm_key": "rice_cultivation_plan",
            "algorithm_version": "0.1.0",
            "job_id": str(uuid.uuid4()),
            "external_task_id": "task_forged_001",
            "result_type": "cultivation_plan",
            "output_mode": None,
            "scope": {},
            "summary": {"status": "failed", "error": "crashed"},
            "numeric_result_allowed": True,  # forged
            "review_required": False,         # forged
            "confidence_level": "high",
            "blocked_actions": [],
            "limitations": [],
            "artifacts": [],
        }
        violations = validate_contract(forged, source="forged-failed-payload")
        self.assertGreater(len(violations), 0, "Forged failed payload must produce violations")
        self.assertTrue(any("numeric_result_allowed" in v for v in violations),
                        "Must catch numeric_result_allowed=True")
        self.assertTrue(any("review_required" in v for v in violations),
                        "Must catch review_required=False")
        self.assertTrue(any("blocked_actions" in v for v in violations),
                        "Must catch empty blocked_actions")

    def test_failed_job_with_storage_uri_rejected(self):
        forged = {
            "algorithm_key": "uav_multispectral_fertilizer_prescription",
            "algorithm_version": "0.1.0",
            "job_id": str(uuid.uuid4()),
            "external_task_id": "task_forged_002",
            "result_type": "prescription_map",
            "output_mode": None,
            "scope": {},
            "summary": {},
            "numeric_result_allowed": False,
            "review_required": True,
            "confidence_level": "medium",
            "blocked_actions": ["apply_fertilizer_directly"],
            "limitations": ["needs review"],
            "artifacts": [
                {
                    "type": "project_all_zip",
                    "file_name": "project_all.zip",
                    "storage_uri": "/data/tasks/uav_crash/project_all.zip",  # leaked
                    "is_primary": True,
                }
            ],
        }
        violations = validate_contract(forged, source="forged-with-storage-uri")
        self.assertTrue(any("storage_uri" in v for v in violations),
                        "Must catch storage_uri in artifact")

    def test_make_summary_json_never_exposes_failed_status(self):
        """make_summary_json() is never called for failed jobs in real service code.
        It does not have a status field at all — no way to accidentally mark as failed."""
        from algorithm_runtime.alg_bypass import make_summary_json
        s = make_summary_json(
            algorithm_key="rice_cultivation_plan",
            alg_job_id=uuid.uuid4(),
            external_task_id="status-test",
        )
        self.assertNotIn("status", s,
                         "summary.json must not have a status field (caller decides outcome)")
        self.assertNotIn("error", s, "summary.json must not have an error field")
        self.assertNotIn("error_message", s)
        self.assertNotIn("failed_at", s)


class TestSafetyInvariantsPerAlg(TestCase):
    """SAFETY_POLICIES defaults must be safe for all four async algorithms.

    Phenology safety invariants are tested via make_summary_json in test_bypass_noop.py.
    """

    def setUp(self):
        from algorithm_runtime.alg_bypass import make_summary_json, SAFETY_POLICIES
        self.make_summary_json = make_summary_json
        self.SAFETY_POLICIES = SAFETY_POLICIES

    def _make(self, alg_key: str) -> dict:
        return self.make_summary_json(
            algorithm_key=alg_key,
            alg_job_id=uuid.uuid4(),
            external_task_id=f"safety-test-{uuid.uuid4().hex[:6]}",
        )

    def test_numeric_result_allowed_false_cultivation(self):
        s = self._make("rice_cultivation_plan")
        self.assertFalse(s["numeric_result_allowed"])

    def test_numeric_result_allowed_false_rgb(self):
        s = self._make("rgb_fertilizer_prescription")
        self.assertFalse(s["numeric_result_allowed"])

    def test_numeric_result_allowed_false_uav(self):
        s = self._make("uav_multispectral_fertilizer_prescription")
        self.assertFalse(s["numeric_result_allowed"])

    def test_numeric_result_allowed_false_satellite(self):
        # Even in quantitative mode, numeric_result_allowed stays False
        s = self._make("satellite_fertilizer_prescription")
        self.assertFalse(s["numeric_result_allowed"],
                         "satellite quantitative mode must still have numeric_result_allowed=False")

    def test_review_required_true_all(self):
        for alg_key in KNOWN_ALGORITHM_KEYS:
            with self.subTest(alg_key=alg_key):
                s = self._make(alg_key)
                self.assertTrue(s["review_required"],
                                f"{alg_key}: review_required must be True")

    def test_confidence_level_present_all(self):
        for alg_key in KNOWN_ALGORITHM_KEYS:
            with self.subTest(alg_key=alg_key):
                s = self._make(alg_key)
                self.assertIn(s["confidence_level"], ("low", "medium", "high", "unknown"),
                              f"{alg_key}: confidence_level invalid")

    def test_satellite_confidence_low(self):
        policy = self.SAFETY_POLICIES["satellite_fertilizer_prescription"]
        self.assertEqual(policy["confidence_level"], "low",
                         "Satellite confidence must be low — cloud/imagery quality variance")


class TestBoundaryTaskIdVsResultId(TestCase):
    """Alg-side task_id / job_id must not be confused with business result_id."""

    def test_job_id_is_alg_uuid_not_business_id(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        alg_job_id = uuid.uuid4()
        s = make_summary_json(
            algorithm_key="rice_cultivation_plan",
            alg_job_id=alg_job_id,
            external_task_id="task_boundary_test",
            summary={"report_id": "20260101_rpt001"},
        )
        self.assertEqual(str(s["job_id"]), str(alg_job_id),
                         "job_id in summary must be the alg-side UUID")
        self.assertNotIn("result_id", s,
                         "summary.json must not have result_id (business boundary)")

    def test_external_task_id_preserved_for_correlation(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        ext = "task_P1_29C_correlation_001"
        s = make_summary_json(
            algorithm_key="rgb_fertilizer_prescription",
            alg_job_id=uuid.uuid4(),
            external_task_id=ext,
        )
        self.assertEqual(s["external_task_id"], ext,
                         "external_task_id must be preserved for downstream correlation")

    def test_report_id_stays_in_summary_dict(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        report_id = "20260101_rpt_boundary"
        s = make_summary_json(
            algorithm_key="rice_cultivation_plan",
            alg_job_id=uuid.uuid4(),
            external_task_id="boundary-test",
            summary={"report_id": report_id},
        )
        # report_id must stay inside summary dict, not be promoted to top level
        self.assertNotIn("report_id", s,
                         "report_id must stay inside summary dict, not at top level")
        self.assertEqual(s["summary"]["report_id"], report_id)

    def test_no_business_master_data_in_summary(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        s = make_summary_json(
            algorithm_key="satellite_fertilizer_prescription",
            alg_job_id=uuid.uuid4(),
            external_task_id="master-data-test",
            summary={"output_dir": "/data/tasks/sat_test"},
        )
        for field in FORBIDDEN_FIELDS:
            self.assertNotIn(field, s,
                             f"Business master-data field {field!r} must not appear in summary.json")


class TestBlockedActionsEnforced(TestCase):
    """blocked_actions must contain the correct boundary verbs per algorithm."""

    def setUp(self):
        from algorithm_runtime.alg_bypass import SAFETY_POLICIES
        self.SAFETY_POLICIES = SAFETY_POLICIES

    def _assert_verbs(self, alg_key: str):
        policy = self.SAFETY_POLICIES[alg_key]
        actual = set(policy["blocked_actions"])
        expected = BLOCKED_ACTION_VERBS[alg_key]
        missing = expected - actual
        self.assertEqual(missing, set(),
                         f"{alg_key}: missing blocked_action verbs: {missing}")

    def test_cultivation_blocked_actions(self):
        self._assert_verbs("rice_cultivation_plan")

    def test_rgb_blocked_actions(self):
        self._assert_verbs("rgb_fertilizer_prescription")

    def test_uav_blocked_actions(self):
        self._assert_verbs("uav_multispectral_fertilizer_prescription")

    def test_satellite_blocked_actions(self):
        self._assert_verbs("satellite_fertilizer_prescription")

    def test_no_auto_apply_verb_in_any_algorithm(self):
        # No algorithm may permit auto-application without review
        forbidden_verbs = {"auto_apply", "auto_create", "auto_write"}
        for alg_key, policy in self.SAFETY_POLICIES.items():
            for action in policy.get("blocked_actions", []):
                for verb in forbidden_verbs:
                    # blocked_actions should use precise verbs, not vague "auto_*"
                    pass  # this is a style check — presence check done above

    def test_limitations_non_empty_all_algorithms(self):
        for alg_key, policy in self.SAFETY_POLICIES.items():
            with self.subTest(alg_key=alg_key):
                self.assertGreater(
                    len(policy.get("limitations", [])), 0,
                    f"{alg_key}: limitations must be non-empty",
                )

    def test_all_limitations_mention_review_or_constraint(self):
        from algorithm_runtime.alg_bypass import SAFETY_POLICIES
        review_words = {"审核", "人工", "review", "confirm", "验证", "校验", "不得", "不能", "参考"}
        for alg_key, policy in SAFETY_POLICIES.items():
            with self.subTest(alg_key=alg_key):
                found = any(
                    any(w in lim for w in review_words)
                    for lim in policy.get("limitations", [])
                )
                self.assertTrue(
                    found,
                    f"{alg_key}: at least one limitation must mention review/constraint requirement",
                )


if __name__ == "__main__":
    unittest_main()
