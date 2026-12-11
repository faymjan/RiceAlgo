"""No-op tests for alg_bypass helpers.

Verifies that all bypass_* functions are completely silent and return correct
sentinel values when the AlgStore is disabled (no DB configured).

These tests must pass without any database, Redis, or external service.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from unittest import TestCase

ROOT = Path(__file__).parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class TestBypassNoopWhenDisabled(TestCase):
    """All bypass helpers must be no-ops when RICE_ALGORITHMS_DATABASE_URL is unset."""

    def setUp(self):
        # Ensure AlgStore singleton is disabled for these tests
        import algorithm_runtime.runtime_store as _rs
        _rs._alg_store_instance = None  # reset singleton
        import os
        self._orig = os.environ.pop("RICE_ALGORITHMS_DATABASE_URL", None)

    def tearDown(self):
        import os
        import algorithm_runtime.runtime_store as _rs
        _rs._alg_store_instance = None
        if self._orig is not None:
            os.environ["RICE_ALGORITHMS_DATABASE_URL"] = self._orig

    def test_bypass_create_job_returns_none(self):
        from algorithm_runtime.alg_bypass import bypass_create_job
        result = bypass_create_job(
            algorithm_key="rice_cultivation_plan",
            caller_task_id="task-001",
            input_summary={"payload_keys": ["field_id", "season"]},
        )
        self.assertIsNone(result)

    def test_bypass_start_job_noop_on_none(self):
        from algorithm_runtime.alg_bypass import bypass_start_job
        bypass_start_job(None, external_task_id="ext-001")  # must not raise

    def test_bypass_start_job_noop_on_real_id(self):
        from algorithm_runtime.alg_bypass import bypass_start_job
        bypass_start_job(uuid.uuid4(), external_task_id="ext-001")  # must not raise

    def test_bypass_progress_noop(self):
        from algorithm_runtime.alg_bypass import bypass_progress
        bypass_progress(None, progress_percent=50, message="half done")
        bypass_progress(uuid.uuid4(), progress_percent=75)

    def test_bypass_complete_job_noop(self):
        from algorithm_runtime.alg_bypass import bypass_complete_job
        bypass_complete_job(
            None,
            algorithm_key="rgb_fertilizer_prescription",
            task_id="task-002",
            artifacts=[
                {"type": "prescription_map", "file_name": "map.tif",
                 "storage_uri": "/data/map.tif", "mime_type": "image/tiff",
                 "is_primary": True},
            ],
            result_summary={"zones": 3},
        )

    def test_bypass_complete_job_noop_with_real_id(self):
        from algorithm_runtime.alg_bypass import bypass_complete_job
        bypass_complete_job(
            uuid.uuid4(),
            algorithm_key="uav_multispectral_fertilizer_prescription",
            task_id="task-003",
            artifacts=[],
            result_summary={},
        )

    def test_bypass_fail_job_noop(self):
        from algorithm_runtime.alg_bypass import bypass_fail_job
        bypass_fail_job(None, error_message="test error", error_code="TEST_ERR")
        bypass_fail_job(uuid.uuid4(), error_message="boom", error_code="CRASH")

    def test_bypass_fail_job_no_args(self):
        from algorithm_runtime.alg_bypass import bypass_fail_job
        bypass_fail_job(None)


class TestBypassLogPhenologyNoopWhenDisabled(TestCase):
    """bypass_log_phenology_prediction must be a no-op when DB is not configured."""

    def setUp(self):
        import algorithm_runtime.runtime_store as _rs
        _rs._alg_store_instance = None
        import os
        self._orig = os.environ.pop("RICE_ALGORITHMS_DATABASE_URL", None)

    def tearDown(self):
        import os
        import algorithm_runtime.runtime_store as _rs
        _rs._alg_store_instance = None
        if self._orig is not None:
            os.environ["RICE_ALGORITHMS_DATABASE_URL"] = self._orig

    def test_noop_returns_none(self):
        from algorithm_runtime.alg_bypass import bypass_log_phenology_prediction
        result = bypass_log_phenology_prediction(
            caller_task_id="test-task",
            sowing_date="2024-06-15",
            region="江苏宜兴",
            rice_type="direct_seeded",
            parameter_status="needs_parameter_confirmation",
            phenology_dates={"sowing": "2024-06-15", "maturity": "2024-10-05"},
            elapsed_ms=42,
            warnings=["品种参数来源未经专家确认"],
        )
        self.assertIsNone(result)

    def test_noop_no_raise_with_empty_args(self):
        from algorithm_runtime.alg_bypass import bypass_log_phenology_prediction
        bypass_log_phenology_prediction()  # must not raise

    def test_noop_no_raise_with_none_dates(self):
        from algorithm_runtime.alg_bypass import bypass_log_phenology_prediction
        bypass_log_phenology_prediction(
            sowing_date=None,
            phenology_dates=None,
            warnings=None,
        )


class TestMakeSummaryJson(TestCase):
    """make_summary_json must always return a valid safety-annotated dict."""

    def test_cultivation_plan_policy(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        s = make_summary_json(
            algorithm_key="rice_cultivation_plan",
            alg_job_id=uuid.uuid4(),
            external_task_id="task-x",
            result_type="cultivation_plan",
            summary={"report_id": "20240101_abc123"},
            artifacts=[
                {"type": "report_pdf", "file_name": "plan.pdf",
                 "public_download_path": "/api/download/pdf/abc123",
                 "mime_type": "application/pdf", "is_primary": True},
            ],
        )
        self.assertEqual(s["algorithm_key"], "rice_cultivation_plan")
        self.assertEqual(s["result_type"], "cultivation_plan")
        self.assertFalse(s["numeric_result_allowed"])
        self.assertTrue(s["review_required"])
        self.assertIn("apply_fertilizer_directly", s["blocked_actions"])
        self.assertEqual(len(s["artifacts"]), 1)
        self.assertEqual(s["artifacts"][0]["type"], "report_pdf")

    def test_rgb_prescription_policy(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        s = make_summary_json(
            algorithm_key="rgb_fertilizer_prescription",
            alg_job_id=None,
            external_task_id="task-y",
        )
        self.assertFalse(s["numeric_result_allowed"])
        self.assertTrue(s["review_required"])
        self.assertIn("create_fertilizer_record_directly", s["blocked_actions"])

    def test_satellite_prescription_low_confidence(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        s = make_summary_json(
            algorithm_key="satellite_fertilizer_prescription",
            alg_job_id=None,
            external_task_id="task-z",
            output_mode="quantitative",
        )
        self.assertEqual(s["confidence_level"], "low")
        self.assertFalse(s["numeric_result_allowed"])
        self.assertEqual(s["output_mode"], "quantitative")

    def test_unknown_key_fallback(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        s = make_summary_json(
            algorithm_key="unknown_algo",
            alg_job_id=None,
            external_task_id="task-w",
        )
        self.assertFalse(s["numeric_result_allowed"])
        self.assertTrue(s["review_required"])
        self.assertEqual(s["blocked_actions"], [])

    def test_job_id_serialized_as_string(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        jid = uuid.uuid4()
        s = make_summary_json(
            algorithm_key="rice_cultivation_plan",
            alg_job_id=jid,
            external_task_id="task-v",
        )
        self.assertEqual(s["job_id"], str(jid))

    def test_none_job_id(self):
        from algorithm_runtime.alg_bypass import make_summary_json
        s = make_summary_json(
            algorithm_key="rice_cultivation_plan",
            alg_job_id=None,
            external_task_id="task-u",
        )
        self.assertIsNone(s["job_id"])


class TestSafetyPolicies(TestCase):
    """SAFETY_POLICIES must cover all four async algorithm keys with correct constraints.

    Phenology (sync) is covered by TestBypassLogPhenologyNoopWhenDisabled.
    """

    EXPECTED_KEYS = {
        "rice_cultivation_plan",
        "rgb_fertilizer_prescription",
        "uav_multispectral_fertilizer_prescription",
        "satellite_fertilizer_prescription",
    }

    def test_all_keys_present(self):
        from algorithm_runtime.alg_bypass import SAFETY_POLICIES
        missing = self.EXPECTED_KEYS - set(SAFETY_POLICIES.keys())
        self.assertEqual(missing, set(), f"Missing SAFETY_POLICIES keys: {missing}")

    def test_numeric_result_always_false(self):
        from algorithm_runtime.alg_bypass import SAFETY_POLICIES
        for key, policy in SAFETY_POLICIES.items():
            self.assertFalse(
                policy["numeric_result_allowed"],
                f"{key}: numeric_result_allowed must be False",
            )

    def test_review_required_always_true(self):
        from algorithm_runtime.alg_bypass import SAFETY_POLICIES
        for key, policy in SAFETY_POLICIES.items():
            self.assertTrue(
                policy["review_required"],
                f"{key}: review_required must be True",
            )

    def test_blocked_actions_nonempty(self):
        from algorithm_runtime.alg_bypass import SAFETY_POLICIES
        for key, policy in SAFETY_POLICIES.items():
            self.assertGreater(
                len(policy.get("blocked_actions", [])), 0,
                f"{key}: blocked_actions must not be empty",
            )
