from __future__ import annotations

import numpy as np

import processing


def _source_index_tie_rank(values: np.ndarray) -> np.ndarray:
    flat = np.asarray(values, dtype=np.float32).reshape(-1)
    source_index = np.arange(flat.size, dtype=np.int64)
    order = np.lexsort((source_index, flat))
    ranks = np.empty(flat.size, dtype=np.float32)
    ranks[order] = np.arange(flat.size, dtype=np.float32)
    return ranks


def test_legacy_default_argsort_ties_can_change_rank_guard_business_branch():
    # This fixture deliberately places many equal values around a saturating
    # conservation correction.  It proves that replacing NumPy's historical
    # default quicksort tie order with source-index tie breaking is not merely
    # an internal deterministic formalization: it changes the 0.98 guard.
    before = (np.arange(16, dtype=np.float32) % 9).reshape(1, -1)
    valid = np.ones_like(before, dtype=bool)
    restored, _ = processing._water_filling_mean_restore(
        before,
        valid,
        lower=0.0,
        upper=8.0,
        target_mean=float(np.mean(before) + 2.0),
        max_iter=8,
        tol=1e-6,
    )

    legacy_corr = processing._safe_rank_corrcoef(before[valid], restored[valid])
    stable_corr = float(
        np.corrcoef(
            _source_index_tie_rank(before[valid]),
            _source_index_tie_rank(restored[valid]),
        )[0, 1]
    )

    assert legacy_corr == np.float64(0.9794117647058824)
    assert stable_corr == np.float64(0.9911764705882352)
    assert legacy_corr < 0.98 <= stable_corr
    # The production branch therefore chooses different prescription arrays:
    # legacy reverts to ``before`` while the proposed stable order keeps the
    # water-filled result.
    legacy_selected = before if legacy_corr < 0.98 else restored
    stable_selected = before if stable_corr < 0.98 else restored
    assert not np.array_equal(legacy_selected, stable_selected)


def test_legacy_rank_is_exactly_double_default_argsort_with_nodata_excluded():
    x = np.asarray([3.0, 1.0, 1.0, 2.0, 3.0, 2.0], dtype=np.float32)
    y = np.asarray([2.0, 1.0, 1.0, 3.0, 3.0, 2.0], dtype=np.float32)
    expected = float(
        np.corrcoef(
            np.argsort(np.argsort(x)).astype(np.float32),
            np.argsort(np.argsort(y)).astype(np.float32),
        )[0, 1]
    )
    assert processing._safe_rank_corrcoef(x, y) == expected
