"""Regression tests for crop-scoped M3M sufficiency statistics."""

from __future__ import annotations

import numpy as np
import pytest

from prescription_service import _m3m_crop_si_mean


def _adjustment(si: np.ndarray, mean: float) -> np.ndarray:
    diff = np.float32(mean) - np.asarray(si, dtype=np.float32)
    sensitivity = np.where(diff < 0, np.float32(1.5), np.float32(2.0))
    return np.clip(sensitivity * diff, -0.4, 0.4).astype(np.float32)


def test_crop_mask_scope_restores_reference_adjustment_direction() -> None:
    si = np.array([[0.8, 1.2, 0.0, 0.0]], dtype=np.float32)
    crop = np.array([[True, True, False, False]])

    mean = _m3m_crop_si_mean(si, crop)

    assert mean == pytest.approx(1.0)
    assert _adjustment(si[crop], mean).tolist() == pytest.approx([0.4, -0.3])


@pytest.mark.parametrize("background", [[-1000000.0, 1000000.0], [np.nan, np.inf]])
def test_background_values_do_not_change_crop_mean_or_direction(background) -> None:
    si = np.array([[0.8, 1.2, *background]], dtype=np.float32)
    crop = np.array([[True, True, False, False]])

    mean = _m3m_crop_si_mean(si, crop)

    assert mean == pytest.approx(1.0)
    assert _adjustment(si[crop], mean).tolist() == pytest.approx([0.4, -0.3])


def test_empty_crop_mask_fails_closed() -> None:
    with pytest.raises(ValueError, match="作物区 SI 无有效像元"):
        _m3m_crop_si_mean(np.array([[0.8, 1.2]], dtype=np.float32), np.array([[False, False]]))


def test_all_nodata_inside_crop_fails_closed() -> None:
    with pytest.raises(ValueError, match="作物区 SI 无有效像元"):
        _m3m_crop_si_mean(np.array([[np.nan, np.inf]], dtype=np.float32), np.array([[True, True]]))


def test_single_valid_crop_pixel_is_the_mean() -> None:
    si = np.array([[0.75, np.nan, 1000.0]], dtype=np.float32)
    crop = np.array([[True, True, False]])

    assert _m3m_crop_si_mean(si, crop) == pytest.approx(0.75)
