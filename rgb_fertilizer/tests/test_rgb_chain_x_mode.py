import warnings

import numpy as np
import pytest

from processing import compute_rgb_chain


def test_compute_rgb_chain_x_mode_rb_uses_r_minus_b():
    # 构造一个 2x2 的小矩阵，手算可验证
    # 设 eps->默认，normalize 用 (r+g+b)
    red = np.array([[3.0, 1.0], [2.0, 4.0]], dtype=np.float32)
    green = np.array([[1.0, 2.0], [2.0, 1.0]], dtype=np.float32)
    blue = np.array([[1.0, 1.0], [1.0, 1.0]], dtype=np.float32)

    # 计算 r_norm-b_norm
    total = red + green + blue
    r_norm = red / total
    b_norm = blue / total
    x = r_norm - b_norm

    agb_expected = 705.61 * (x ** 2) - 3450.2 * x + 1364.8
    agb_expected = np.clip(agb_expected.astype(np.float32), 0.0, None)

    agb, pnc, nc, nni = compute_rgb_chain(red, green, blue, x_mode="rb", pnc_scale=1000.0)

    assert np.allclose(agb, agb_expected, atol=1e-4)
    assert agb.shape == red.shape
    assert pnc.shape == red.shape
    assert nc.shape == red.shape
    assert nni.shape == red.shape


def test_compute_rgb_chain_invalid_x_mode_raises():
    red = np.ones((2, 2), dtype=np.float32)
    green = np.ones((2, 2), dtype=np.float32)
    blue = np.ones((2, 2), dtype=np.float32)

    with pytest.raises(ValueError):
        compute_rgb_chain(red, green, blue, x_mode="bad-mode")


def test_compute_rgb_chain_pnc_scale_sanity_fallback_to_default():
    # 现行接口与文档默认值为 10.0；非法值应回退到该值且不产生 NaN/inf。
    red = np.array([[10.0, 20.0]], dtype=np.float32)
    green = np.array([[10.0, 20.0]], dtype=np.float32)
    blue = np.array([[10.0, 20.0]], dtype=np.float32)

    _, _, _, nni_bad = compute_rgb_chain(red, green, blue, pnc_scale=-1)
    _, _, _, nni_ok = compute_rgb_chain(red, green, blue, pnc_scale=10.0)

    assert np.all(np.isfinite(nni_bad))
    assert np.allclose(nni_bad, nni_ok)


def test_compute_rgb_chain_low_agb_outputs_nan_nc_without_warning():
    red = np.ones((2, 2), dtype=np.float32)
    green = np.zeros((2, 2), dtype=np.float32)
    blue = np.zeros((2, 2), dtype=np.float32)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        agb, pnc, nc, nni = compute_rgb_chain(red, green, blue, pnc_scale=1000.0)

    assert len(caught) == 0
    assert np.allclose(agb, 0.0, atol=1e-4)
    assert np.all(np.isnan(nc))
    assert np.all(np.isnan(nni))
