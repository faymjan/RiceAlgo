import os
import pytest
from tests.real_data import REAL_MULTISPECTRAL_TIF, has_real_multispectral_tif

TEST_TIF = str(REAL_MULTISPECTRAL_TIF)


def _has_real_test_tif(path: str) -> bool:
    return os.path.exists(path) and os.path.getsize(path) > 0


@pytest.mark.skipif(not has_real_multispectral_tif(), reason='SKIP_REASON=canonical real multispectral asset missing')
def test_multispectral_diagnosis_api_returns_standard_shape(client):
    payload = {
        'multi_band_path': TEST_TIF,
        'fertilizer_type': 'urea',
        'nitrogen_percent': None,
        'Ns': 100.0,
        'DAT': 30,
        'band_order': 'AUTO',
    }
    resp = client.post('/api/multispectral-diagnosis', json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert 'code' in body
    assert 'message' in body
    assert 'data' in body
    assert 'modality' not in body
    assert body['code'] == 200

    data = body['data']
    assert 'health_status' in data
    assert 'recommended_amount' in data
    assert 'raw_features' in data
