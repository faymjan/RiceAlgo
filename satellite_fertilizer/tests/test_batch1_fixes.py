"""Minimal regression tests for batch-1 fixes: #7, #19, #9, #24."""
import logging
import unittest.mock as mock

import numpy as np
import pytest

from prescription_algo_helpers import classify_prescription, derive_level_rates
from agronomy_config import AGRONOMY_THRESHOLDS, get_agronomy_config_snapshot


# ---------------------------------------------------------------------------
# #7 — quantile / equal: max-value pixel must not exceed levels-1
# ---------------------------------------------------------------------------

class TestQuantileOffByOne:
    def _make_img(self, n=100):
        rng = np.random.default_rng(0)
        img = rng.uniform(0.0, 10.0, (n,)).reshape(10, 10).astype(np.float32)
        return img

    @pytest.mark.parametrize("levels", [3, 5])
    def test_quantile_max_label_within_bounds(self, levels):
        img = self._make_img()
        level_map, thresholds = classify_prescription(img, levels, mode='quantile')
        valid = level_map[~np.isnan(img)]
        assert int(valid.max()) <= levels - 1, (
            f"quantile mode: max label {valid.max()} exceeds levels-1={levels - 1}"
        )

    @pytest.mark.parametrize("levels", [3, 5])
    def test_equal_max_label_within_bounds(self, levels):
        img = self._make_img()
        level_map, thresholds = classify_prescription(img, levels, mode='equal')
        valid = level_map[~np.isnan(img)]
        assert int(valid.max()) <= levels - 1, (
            f"equal mode: max label {valid.max()} exceeds levels-1={levels - 1}"
        )

    def test_quantile_all_levels_populated(self):
        """Every level should have at least one pixel for a uniform distribution."""
        rng = np.random.default_rng(42)
        img = rng.uniform(0.0, 1.0, (50, 50)).astype(np.float32)
        levels = 3
        level_map, _ = classify_prescription(img, levels, mode='quantile')
        for lvl in range(levels):
            assert np.any(level_map == lvl), f"level {lvl} has no pixels"

    def test_quantile_with_nan_pixels(self):
        # Use a gradient so the "too-flat" early-exit is not triggered
        img = np.tile(np.linspace(1.0, 5.0, 10, dtype=np.float32), (10, 1))
        img[0, :] = np.nan
        level_map, _ = classify_prescription(img, 3, mode='quantile')
        # NaN pixels must stay -1
        assert np.all(level_map[0, :] == -1)
        # Valid pixels must be in [0, 2]
        valid = level_map[1:, :]
        assert int(valid.min()) >= 0
        assert int(valid.max()) <= 2


# ---------------------------------------------------------------------------
# #19 — execution_zone_multipliers keys must be low_max / normal_max
# ---------------------------------------------------------------------------

class TestZoneMultipliersKeys:
    def test_keys_are_low_max_and_normal_max(self):
        mult = AGRONOMY_THRESHOLDS["execution_zone_multipliers"]
        assert "low_max" in mult, "key 'low_max' missing from execution_zone_multipliers"
        assert "normal_max" in mult, "key 'normal_max' missing from execution_zone_multipliers"
        # Old dead keys must be gone
        assert "low" not in mult, "dead key 'low' still present"
        assert "normal" not in mult, "dead key 'normal' still present"
        assert "high" not in mult, "dead key 'high' still present"

    def test_values_are_sensible(self):
        mult = AGRONOMY_THRESHOLDS["execution_zone_multipliers"]
        low_max = float(mult["low_max"])
        normal_max = float(mult["normal_max"])
        assert 0.5 < low_max < 1.0, f"low_max={low_max} out of expected range (0.5, 1.0)"
        assert 1.0 < normal_max < 1.5, f"normal_max={normal_max} out of expected range (1.0, 1.5)"

    def test_snapshot_zone_multipliers_readable(self):
        snap = get_agronomy_config_snapshot(dat=40, crop_type="rice")
        mult = snap["thresholds"]["execution_zone_multipliers"]
        # resolve_zone_boundaries reads these keys; they must be present
        assert float(mult.get("low_max", 0)) > 0
        assert float(mult.get("normal_max", 0)) > 0


# ---------------------------------------------------------------------------
# #9 — derive_level_rates: nitrogen_fraction=0 must raise ValueError
# ---------------------------------------------------------------------------

class TestDeriveRatesNitrogenFraction:
    def _dummy_img(self):
        return np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32)

    def test_zero_fraction_raises(self):
        with pytest.raises(ValueError, match="nitrogen_fraction"):
            derive_level_rates(3, self._dummy_img(), nitrogen_fraction=0)

    def test_negative_fraction_raises(self):
        with pytest.raises(ValueError, match="nitrogen_fraction"):
            derive_level_rates(3, self._dummy_img(), nitrogen_fraction=-0.1)

    def test_valid_fraction_returns_list(self):
        result = derive_level_rates(3, self._dummy_img(), nitrogen_fraction=0.46)
        assert len(result) == 3
        assert all(isinstance(v, float) for v in result)

    def test_user_rates_bypass_fraction_check(self):
        # user_rates path should not touch nitrogen_fraction at all
        result = derive_level_rates(3, self._dummy_img(), nitrogen_fraction=0, user_rates=[10.0, 20.0, 30.0])
        assert result == [10.0, 20.0, 30.0]


# ---------------------------------------------------------------------------
# #24 — STAC loop: failed scene must log scene_id and exc type, not silently skip
# ---------------------------------------------------------------------------

class TestStacExceptionLogging:
    def test_warning_format_contains_scene_id_and_exc_type(self, caplog):
        """
        Verify the warning message template includes scene_id and exc_type placeholders.
        We do this by inspecting the source directly rather than running the full STAC stack,
        which requires live network access and heavy optional deps.
        """
        import inspect
        try:
            import rx_service as _rx
        except Exception:
            pytest.skip("rx_service not importable in this environment")

        src = inspect.getsource(_rx.fetch_and_clip_sentinel2_stac)
        assert "scene_id" in src, "scene_id not referenced in exception handler"
        assert "exc_type" in src or "type(exc).__name__" in src, (
            "exception type not logged in handler"
        )
        assert "exc" in src, "exception value not logged in handler"
        # The old bare 'except Exception: continue' must be gone
        assert "except Exception:\n            continue" not in src, (
            "bare 'except Exception: continue' still present — fix not applied"
        )
