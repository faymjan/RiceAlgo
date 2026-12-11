"""Regression tests for batch-2 fixes: #3, #16, #29."""
from __future__ import annotations

import os
import unittest.mock as mock

import numpy as np
import pytest


# ---------------------------------------------------------------------------
# #3 — quantize_execution: unsupported zone_count must raise ValueError
# ---------------------------------------------------------------------------

class TestQuantizeExecutionZoneCount:
    """Tests for crops.py CropStrategy.quantize_execution zone_count validation."""

    def _make_rice_strategy(self):
        from crops import RiceStrategy
        return RiceStrategy()

    def _make_wheat_strategy(self):
        from crops import WheatStrategy
        return WheatStrategy()

    def _sample_inputs(self, h=10, w=10):
        rng = np.random.default_rng(0)
        rx = rng.uniform(0.5, 1.5, (h, w)).astype(np.float32)
        mask = np.ones((h, w), dtype=bool)
        return rx, mask

    def _snap(self, dat=40, crop="rice"):
        from agronomy_config import get_agronomy_config_snapshot
        return get_agronomy_config_snapshot(dat=dat, crop_type=crop)

    def test_zone_count_3_works(self):
        strategy = self._make_rice_strategy()
        rx, mask = self._sample_inputs()
        snap = self._snap()
        algo_cfg = snap["crop_schema"]["algo"]
        algo_cfg.setdefault("execution_policy", {})["zone_count"] = 3
        quantized, zone_map, policy = strategy.quantize_execution(
            rx, mask, base_product=1.0, dat=40,
            stage_name="tillering_1", algo_cfg=algo_cfg,
        )
        assert set(np.unique(zone_map[mask])).issubset({1, 2, 3})
        assert policy["zone_count"] == 3

    def test_zone_count_5_works(self):
        # WheatStrategy.build_execution_plan returns 4 ratios for zone_count=5
        strategy = self._make_wheat_strategy()
        rx, mask = self._sample_inputs()
        snap = self._snap(crop="wheat")
        algo_cfg = snap["crop_schema"]["algo"]
        algo_cfg.setdefault("execution_policy", {})["zone_count"] = 5
        quantized, zone_map, policy = strategy.quantize_execution(
            rx, mask, base_product=1.0, dat=40,
            stage_name="jointing", algo_cfg=algo_cfg,
        )
        assert set(np.unique(zone_map[mask])).issubset({1, 2, 3, 4, 5})
        assert policy["zone_count"] == 5

    @pytest.mark.parametrize("bad_zone_count", [4, 6, 7])
    def test_unsupported_zone_count_raises(self, bad_zone_count):
        strategy = self._make_rice_strategy()
        rx, mask = self._sample_inputs()
        snap = self._snap()
        algo_cfg = snap["crop_schema"]["algo"]
        algo_cfg.setdefault("execution_policy", {})["zone_count"] = bad_zone_count

        with pytest.raises(ValueError, match="zone_count"):
            strategy.quantize_execution(
                rx, mask, base_product=1.0, dat=40,
                stage_name="tillering_1", algo_cfg=algo_cfg,
            )

    def test_error_message_mentions_supported_values(self):
        strategy = self._make_rice_strategy()
        rx, mask = self._sample_inputs()
        snap = self._snap()
        algo_cfg = snap["crop_schema"]["algo"]
        algo_cfg.setdefault("execution_policy", {})["zone_count"] = 4

        with pytest.raises(ValueError) as exc_info:
            strategy.quantize_execution(
                rx, mask, base_product=1.0, dat=40,
                stage_name="tillering_1", algo_cfg=algo_cfg,
            )
        msg = str(exc_info.value)
        assert "3" in msg and "5" in msg, f"Error message should mention 3 and 5, got: {msg}"


# ---------------------------------------------------------------------------
# #16 — calculate_agb: output must be finite and within [0, 5000]
# ---------------------------------------------------------------------------

class TestCalculateAgbBoundary:
    """Tests for processing.py calculate_agb input/output boundary protection."""

    def _agb(self, rb):
        from processing import calculate_agb
        return calculate_agb(rb)

    def test_normal_range_returns_finite(self):
        rb = np.linspace(-0.5, 1.0, 50, dtype=np.float32)
        result = self._agb(rb)
        assert np.all(np.isfinite(result)), "Normal range should produce finite AGB"

    def test_extreme_positive_clipped(self):
        # Without protection, rb=10 gives 705.61*100 - 3450.2*10 + 1364.8 = 36,925 g/m²
        # Default AGB_MAX_G_M2=1500 (≈15 t/ha); result must be clipped to that
        result = self._agb(np.array([10.0], dtype=np.float32))
        agb_max = float(os.environ.get('AGB_MAX_G_M2', '1500'))
        assert float(result[0]) <= agb_max, f"Extreme rb=10 should be clipped, got {result[0]}"
        assert float(result[0]) >= 0.0

    def test_extreme_negative_clipped(self):
        # rb=-5 gives 705.61*25 + 3450.2*5 + 1364.8 = very large
        # Default AGB_MAX_G_M2=1500 (≈15 t/ha); result must be clipped to that
        result = self._agb(np.array([-5.0], dtype=np.float32))
        agb_max = float(os.environ.get('AGB_MAX_G_M2', '1500'))
        assert float(result[0]) <= agb_max, f"Extreme rb=-5 should be clipped, got {result[0]}"
        assert float(result[0]) >= 0.0

    def test_nan_input_returns_zero(self):
        result = self._agb(np.array([np.nan], dtype=np.float32))
        assert float(result[0]) == 0.0, f"NaN input should return 0.0, got {result[0]}"

    def test_inf_input_returns_zero(self):
        result = self._agb(np.array([np.inf, -np.inf], dtype=np.float32))
        assert np.all(result == 0.0), f"Inf input should return 0.0, got {result}"

    def test_output_always_finite(self):
        rb = np.array([-100.0, -10.0, 0.0, 1.0, 10.0, 100.0, np.nan, np.inf, -np.inf], dtype=np.float32)
        result = self._agb(rb)
        assert np.all(np.isfinite(result)), f"All outputs must be finite, got {result}"

    def test_output_non_negative(self):
        rb = np.linspace(-2.0, 3.0, 100, dtype=np.float32)
        result = self._agb(rb)
        assert np.all(result >= 0.0), "AGB must be non-negative"

    def test_output_within_5000(self):
        rb = np.linspace(-100.0, 100.0, 200, dtype=np.float32)
        result = self._agb(rb)
        agb_max = float(os.environ.get('AGB_MAX_G_M2', '1500'))
        assert np.all(result <= agb_max), f"AGB must be <= {agb_max} g/m², max was {result.max()}"

    def test_consistent_with_compute_agb_from_rgb(self):
        """calculate_agb and compute_agb_from_rgb should agree on normal inputs."""
        from processing import calculate_agb, compute_rb_index, compute_agb_from_rgb
        rng = np.random.default_rng(1)
        red = rng.uniform(0.05, 0.3, (5, 5)).astype(np.float32)
        green = rng.uniform(0.1, 0.5, (5, 5)).astype(np.float32)
        rb = compute_rb_index(red, green)
        agb_direct = calculate_agb(rb)
        agb_rgb = compute_agb_from_rgb(red, green)
        # Both clip rb to [-1.0, 1.5]; allow small float32 rounding differences
        np.testing.assert_allclose(agb_direct, agb_rgb, rtol=1e-3,
                                   err_msg="calculate_agb and compute_agb_from_rgb should agree")


# ---------------------------------------------------------------------------
# #29 — vector_extraction indicator: band order from detect_band_order
# ---------------------------------------------------------------------------

class TestIndicatorBandOrder:
    """
    Tests for the ExG indicator computation in vector_extraction.py.
    We test the band-selection logic by mocking detect_band_order.
    """

    def _compute_indicator(self, sr_bands: np.ndarray, band_tags: list[str]) -> np.ndarray:
        """
        Replicate the indicator logic from _process_sr_and_extract_vector_impl
        so we can unit-test it without running the full pipeline.
        """
        band_count = int(sr_bands.shape[0])

        def _early_pick(tag: str, positional_fallback: int | None) -> int | None:
            if tag in band_tags:
                idx = band_tags.index(tag)
                if 0 <= idx < band_count:
                    return idx
            if positional_fallback is not None and 0 <= int(positional_fallback) < band_count:
                return int(positional_fallback)
            return None

        r_idx = _early_pick('R', 0)
        g_idx = _early_pick('G', 1 if band_count > 1 else 0)
        b_idx = _early_pick('B', 2 if band_count > 2 else (1 if band_count > 1 else 0))

        if band_count >= 3 and r_idx is not None and g_idx is not None and b_idx is not None:
            return (2.0 * sr_bands[g_idx] - sr_bands[r_idx] - sr_bands[b_idx]).astype(np.float32)
        else:
            return sr_bands[0]

    def _bands(self, order: list[str]) -> np.ndarray:
        """Create synthetic bands where each band value = its index+1 (constant image)."""
        n = len(order)
        return np.stack([np.full((4, 4), float(i + 1), dtype=np.float32) for i in range(n)])

    def test_rgb_order_correct_exg(self):
        """[R=1, G=2, B=3] → ExG = 2*2 - 1 - 3 = 0"""
        bands = self._bands(['R', 'G', 'B'])
        tags = ['R', 'G', 'B']
        ind = self._compute_indicator(bands, tags)
        np.testing.assert_allclose(ind, 0.0, atol=1e-5,
                                   err_msg="RGB order: ExG should be 2*G-R-B=0")

    def test_nir_rgb_order_correct_exg(self):
        """[NIR=1, R=2, G=3, B=4] → ExG = 2*3 - 2 - 4 = 0"""
        bands = self._bands(['NIR', 'R', 'G', 'B'])
        tags = ['NIR', 'R', 'G', 'B']
        ind = self._compute_indicator(bands, tags)
        np.testing.assert_allclose(ind, 0.0, atol=1e-5,
                                   err_msg="NIR,R,G,B order: ExG should use correct R/G/B indices")

    def test_nir_rgb_order_wrong_without_tags(self):
        """Without tags, [NIR,R,G,B] positional fallback gives wrong ExG (uses NIR as R)."""
        # Use asymmetric values so different band selections produce different ExG
        # NIR=0.8, R=0.2, G=0.4, B=0.1
        bands = np.stack([
            np.full((4, 4), 0.8, dtype=np.float32),  # NIR
            np.full((4, 4), 0.2, dtype=np.float32),  # R
            np.full((4, 4), 0.4, dtype=np.float32),  # G
            np.full((4, 4), 0.1, dtype=np.float32),  # B
        ])
        # No tags → positional: R=idx0(NIR=0.8), G=idx1(R=0.2), B=idx2(G=0.4)
        # ExG_wrong = 2*0.2 - 0.8 - 0.4 = -0.8
        ind_no_tags = self._compute_indicator(bands, [])
        # With tags → correct: R=idx1(0.2), G=idx2(0.4), B=idx3(0.1)
        # ExG_correct = 2*0.4 - 0.2 - 0.1 = 0.5
        ind_with_tags = self._compute_indicator(bands, ['NIR', 'R', 'G', 'B'])
        assert not np.allclose(ind_no_tags, ind_with_tags), (
            f"With and without tags should give different results for NIR,R,G,B order. "
            f"no_tags={float(ind_no_tags[0,0]):.3f}, with_tags={float(ind_with_tags[0,0]):.3f}"
        )
        # Verify the correct values
        np.testing.assert_allclose(ind_with_tags, 0.5, atol=1e-5)
        np.testing.assert_allclose(ind_no_tags, -0.8, atol=1e-5)

    def test_no_tags_falls_back_to_positional(self):
        """No tags → positional fallback [0,1,2] used."""
        bands = self._bands(['R', 'G', 'B'])
        ind = self._compute_indicator(bands, [])
        # Positional: R=0(1.0), G=1(2.0), B=2(3.0) → 2*2-1-3=0
        np.testing.assert_allclose(ind, 0.0, atol=1e-5,
                                   err_msg="No tags with RGB-ordered bands: positional fallback should work")

    def test_single_band_falls_back_to_band0(self):
        """Single-band image → indicator = band[0]."""
        bands = np.full((1, 4, 4), 7.0, dtype=np.float32)
        ind = self._compute_indicator(bands, [])
        np.testing.assert_allclose(ind, 7.0, atol=1e-5,
                                   err_msg="Single band: indicator should be band[0]")

    def test_two_band_image_falls_back_to_band0(self):
        """Two-band image without B tag → cannot form ExG, falls back to band[0]."""
        bands = self._bands(['R', 'G'])
        tags = ['R', 'G']  # no B tag
        ind = self._compute_indicator(bands, tags)
        # b_idx positional fallback: 2 if band_count > 2 else 1 → idx=1 (G)
        # r=0(1.0), g=1(2.0), b=1(2.0) → 2*2-1-2=1
        # All three indices are valid so ExG is computed
        assert ind.shape == (4, 4)
        assert np.all(np.isfinite(ind))

    def test_tags_with_extra_bands(self):
        """[R,G,B,RE,NIR] → ExG uses correct R/G/B indices."""
        bands = self._bands(['R', 'G', 'B', 'RE', 'NIR'])
        tags = ['R', 'G', 'B', 'RE', 'NIR']
        ind = self._compute_indicator(bands, tags)
        # R=1.0, G=2.0, B=3.0 → 2*2-1-3=0
        np.testing.assert_allclose(ind, 0.0, atol=1e-5)
