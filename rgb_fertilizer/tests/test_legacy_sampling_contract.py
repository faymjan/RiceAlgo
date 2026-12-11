from __future__ import annotations

import numpy as np
from sklearn.cluster import KMeans

import prescription_service


def _legacy_classification(values: np.ndarray, levels: int):
    flat = values.reshape(-1, 1)
    valid = ~np.isnan(flat[:, 0])
    vals = flat[valid]
    vals_1d = vals.flatten()
    fit_vals = np.random.choice(vals_1d, 20000, replace=False)
    km = KMeans(
        n_clusters=min(levels, np.unique(vals).size),
        random_state=0,
        n_init="auto",
    ).fit(fit_vals.reshape(-1, 1))
    centers = np.asarray(km.cluster_centers_, dtype=np.float32).flatten()
    centers = centers[np.argsort(centers)]
    boundaries = (centers[:-1] + centers[1:]) / 2.0
    ranked = np.digitize(vals_1d, boundaries).astype(np.int32)
    labels = np.full(flat.shape[0], -1, dtype=np.int32)
    labels[valid] = ranked
    return labels.reshape(values.shape), centers


def _state_equal(left, right) -> bool:
    return (
        left[0] == right[0]
        and np.array_equal(left[1], right[1])
        and left[2:] == right[2:]
    )


def test_rgb_over_20000_legacy_sample_and_cluster_result_are_exact(monkeypatch, tmp_path):
    # Row-major finite-value traversal is deliberate and includes duplicate
    # feature values, NaNs, and more than the historical sampling threshold.
    values = np.linspace(0.0, 7.0, 151 * 149, dtype=np.float32).reshape(151, 149)
    values[::13, ::11] = np.nan
    values[1::17, 2::19] = 2.5
    assert np.count_nonzero(np.isfinite(values)) > 20000

    monkeypatch.setenv("SMART_RASTER_TEMP_MIB", "64")
    monkeypatch.setenv("SMART_RASTER_TEMP_RESERVE_MIB", "0")
    original_state = np.random.get_state()
    try:
        np.random.seed(20260826)
        expected_map, expected_centers = _legacy_classification(values, levels=5)
        expected_state = np.random.get_state()

        np.random.seed(20260826)
        actual_map, actual_centers = prescription_service._classify_prescription(
            values,
            levels=5,
            mode="kmeans",
        )
        actual_state = np.random.get_state()
    finally:
        np.random.set_state(original_state)

    assert np.array_equal(actual_map, expected_map)
    assert np.array_equal(np.asarray(actual_centers), expected_centers)
    assert _state_equal(actual_state, expected_state)
    assert list(tmp_path.iterdir()) == []
