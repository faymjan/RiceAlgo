import numpy as np
import pytest

import processing
from config import PrescriptionError


def test_ne_eval_numpy_fallback_uses_allowlist(monkeypatch):
    monkeypatch.setattr(processing, 'ne', None)
    out = processing._ne_eval('nir + re', nir=np.array([1.0], dtype=np.float32), re=np.array([2.0], dtype=np.float32))
    assert np.allclose(out, np.array([3.0], dtype=np.float32))


def test_ne_eval_blocks_unknown_expression(monkeypatch):
    monkeypatch.setattr(processing, 'ne', None)
    with pytest.raises(PrescriptionError) as ei:
        processing._ne_eval('__import__("os").system("echo hacked")', x=np.array([1.0], dtype=np.float32))
    assert ei.value.code == 'UNSAFE_EXPRESSION_BLOCKED'

