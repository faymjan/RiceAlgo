import numpy as np

from processing import compute_nr_from_nni


def test_compute_nr_from_nni_uses_982_dat_and_clamps():
    # 给一个容易手算的场景
    Ns = 100.0
    DAT = 30
    factor = 9.82 * DAT - 82.39

    nni = np.array([0.0, 1.0, 2.0], dtype=np.float32)
    out = compute_nr_from_nni(nni, Ns=Ns, DAT=DAT)

    expected = np.array(
        [Ns + factor * (1.0 - 0.0), Ns + factor * (1.0 - 1.0), Ns + factor * (1.0 - 2.0)],
        dtype=np.float32,
    )
    expected = np.clip(expected, 0.0, None)

    np.testing.assert_allclose(out, expected, rtol=1e-6, atol=1e-6)

    # 测 clamp：<0 -> 0；>2 -> 2
    nni2 = np.array([-1.0, 3.0], dtype=np.float32)
    out2 = compute_nr_from_nni(nni2, Ns=Ns, DAT=DAT)
    expected2 = np.array([Ns + factor * (1.0 - 0.0), Ns + factor * (1.0 - 2.0)], dtype=np.float32)
    expected2 = np.clip(expected2, 0.0, None)
    np.testing.assert_allclose(out2, expected2, rtol=1e-6, atol=1e-6)


def test_compute_nr_from_nni_nan_passthrough():
    nni = np.array([np.nan, 1.0], dtype=np.float32)
    out = compute_nr_from_nni(nni, Ns=100.0, DAT=30)
    assert np.isnan(out[0])
    assert np.isfinite(out[1])

