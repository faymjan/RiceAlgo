import os
import pytest

from prescription_service import generate_prescription
from tests.real_data import REAL_MULTISPECTRAL_TIF, has_real_multispectral_tif

TEST_TIF = str(REAL_MULTISPECTRAL_TIF)


def _has_real_test_tif(path: str) -> bool:
    return os.path.exists(path) and os.path.getsize(path) > 0


@pytest.mark.skipif(not has_real_multispectral_tif(), reason='SKIP_REASON=canonical real multispectral asset missing')
def test_skip_classification_uses_continuous_fert_img(tmp_path):
    os.environ.pop('FAST_MODE', None)
    res = generate_prescription(
        multi_band_path=TEST_TIF,
        output_root=str(tmp_path),
        levels=3,
        skip_classification=True,
    )
    stats = res['stats']
    assert stats.get('skip_classification') is True
    # 处方图唯一值数量应明显多于等级数，说明未被离散化
    presc_vals = stats['prescription_unique_values']
    assert len(presc_vals) > 3

