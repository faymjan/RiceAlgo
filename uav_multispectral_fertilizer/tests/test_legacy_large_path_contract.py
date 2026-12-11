from __future__ import annotations

import numpy as np

import prescription_service


def test_large_resize_gaussian_resize_schedule_matches_legacy_exactly():
    height, width = 1001, 1003
    rows, cols = np.indices((height, width), dtype=np.float32)
    data = ((rows * 0.017 + cols * 0.031) % 11.0).astype(np.float32)
    mask = np.ones((height, width), dtype=bool)
    mask[::37, ::29] = False
    sigma = 1.5
    factor = 4

    resize = prescription_service.resize
    ndi = prescription_service.ndi
    small_shape = (height // factor, width // factor)
    data_small = resize(data, small_shape, order=0, anti_aliasing=False, preserve_range=True)
    mask_small = resize(
        mask.astype(np.float32),
        small_shape,
        order=0,
        anti_aliasing=False,
        preserve_range=True,
    ) > 0.5
    small_sigma = max(0.5, sigma / factor)
    filtered_data = ndi.gaussian_filter(
        np.where(mask_small, data_small, 0.0).astype(np.float32),
        sigma=small_sigma,
    )
    filtered_weights = ndi.gaussian_filter(mask_small.astype(np.float32), sigma=small_sigma)
    expected_small = filtered_data / np.where(filtered_weights > 1e-6, filtered_weights, 1.0)
    expected = resize(
        expected_small,
        (height, width),
        order=1,
        anti_aliasing=False,
        preserve_range=True,
    )
    expected = np.where(mask, expected, np.nan).astype(np.float32)

    actual = prescription_service.fast_safe_gaussian_filter(data, mask, sigma=sigma, downscale_factor=factor)

    assert actual.dtype == np.float32
    assert np.array_equal(actual, expected, equal_nan=True)


def test_large_minibatch_sample_sequence_and_parameters_match_legacy(monkeypatch):
    height, width = 451, 449
    values = np.linspace(0.0, 9.0, height * width, dtype=np.float32).reshape(height, width)
    values[::101, ::103] = np.nan
    valid_values = values[np.isfinite(values)].astype(np.float32)
    assert valid_values.size > prescription_service.KMEANS_MAX_FIT_SAMPLES
    expected_indices = np.random.default_rng(0).choice(
        valid_values.size,
        size=prescription_service.KMEANS_MAX_FIT_SAMPLES,
        replace=False,
    )
    expected_fit = valid_values.reshape(-1, 1)[expected_indices]
    observed = {}

    class CapturingMiniBatchKMeans:
        def __init__(self, **kwargs):
            observed["kwargs"] = kwargs

        def fit(self, fit_values):
            observed["fit_values"] = np.asarray(fit_values).copy()
            self.cluster_centers_ = np.asarray([[1.0], [4.0], [8.0]], dtype=np.float32)
            return self

    monkeypatch.setattr(prescription_service, "MiniBatchKMeans", CapturingMiniBatchKMeans)
    level_map, centers = prescription_service._classify_prescription(values, levels=3, mode="kmeans")

    assert np.array_equal(observed["fit_values"], expected_fit)
    assert observed["kwargs"] == {
        "n_clusters": 3,
        "random_state": 42,
        "batch_size": 10000,
        "n_init": "auto",
        "max_iter": 100,
    }
    assert np.array_equal(np.asarray(centers), np.asarray([1.0, 4.0, 8.0], dtype=np.float32))
    expected_levels = np.full(values.shape, -1, dtype=np.int16)
    expected_levels[np.isfinite(values)] = np.digitize(
        valid_values,
        np.asarray([2.5, 6.0], dtype=np.float32),
    ).astype(np.int16)
    assert np.array_equal(level_map, expected_levels)
