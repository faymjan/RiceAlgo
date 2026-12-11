import numpy as np

import processing


def test_fast_local_texture_constant_image_zero_var():
    band = np.full((8, 9), 5.0, dtype=np.float32)
    mean, var = processing.fast_local_texture(band, size=3)
    assert mean.shape == band.shape
    assert var.shape == band.shape
    assert mean.dtype == np.float32
    assert var.dtype == np.float32
    assert np.allclose(mean, 5.0)
    assert np.allclose(var, 0.0)


def test_compute_fusion_features_shape_and_finite():
    H, W = 10, 12
    bands = {
        "red": np.random.default_rng(0).random((H, W), dtype=np.float32),
        "nir": np.random.default_rng(1).random((H, W), dtype=np.float32),
        "rededge": np.random.default_rng(2).random((H, W), dtype=np.float32),
        "green": np.random.default_rng(3).random((H, W), dtype=np.float32),
    }
    feats = processing.compute_fusion_features_per_pixel(bands)
    assert feats.shape == (H, W, 12)
    assert feats.dtype == np.float32
    # should not explode with inf; allow NaN only if input caused it, but random in (0,1) should stay finite
    assert np.isfinite(feats).all()


def test_compute_agb_from_rgb_clips_and_finite():
    red = np.array([[0.0, 1e6], [5.0, np.nan]], dtype=np.float32)
    green = np.array([[0.0, 1e6], [7.0, 2.0]], dtype=np.float32)
    agb = processing.compute_agb_from_rgb(red, green)
    assert agb.shape == red.shape
    assert np.isfinite(agb).all()
    assert (agb >= 0.0).all()
