import os
import pytest
from rasterio.transform import from_origin
from prescription_service import preview_prescription, _leaflet_bounds_wgs84
from tests.real_data import REAL_MULTISPECTRAL_TIF, has_real_multispectral_tif

TEST_TIF = str(REAL_MULTISPECTRAL_TIF)


def _has_real_test_tif(path: str) -> bool:
    return os.path.exists(path) and os.path.getsize(path) > 0


def test_leaflet_bounds_wgs84_keeps_epsg4326_coordinates():
    transform = from_origin(115.0, 30.0, 0.0001, 0.0001)
    bounds = _leaflet_bounds_wgs84(100, 200, transform, 'EPSG:4326')
    assert len(bounds) == 2
    assert bounds[0][0] < bounds[1][0]
    assert bounds[0][1] < bounds[1][1]
    assert bounds[0][1] == pytest.approx(115.0)
    assert bounds[1][0] == pytest.approx(30.0)


def test_leaflet_bounds_wgs84_transforms_web_mercator_to_lonlat():
    transform = from_origin(12801741.44, 3503549.84, 10.0, 10.0)
    bounds = _leaflet_bounds_wgs84(100, 100, transform, 'EPSG:3857')
    assert len(bounds) == 2
    south, west = bounds[0]
    north, east = bounds[1]
    assert south < north
    assert west < east
    assert 114.9 < west < 115.1
    assert 29.9 < south < 30.1


@pytest.mark.skipif(not has_real_multispectral_tif(), reason='SKIP_REASON=canonical real multispectral asset missing')
def test_preview_prescription_has_required_keys():
    info = preview_prescription(TEST_TIF, fertilizer_type='urea', Ns=100, DAT=30)
    required_keys = [
        'preview',
        'min_n',
        'max_n',
        'fertilizer_min',
        'fertilizer_max',
        'nitrogen_fraction',
        'recommended',
        'message',
    ]
    for k in required_keys:
        assert k in info
    assert info['preview'] is True


@pytest.mark.skipif(not has_real_multispectral_tif(), reason='SKIP_REASON=canonical real multispectral asset missing')
def test_preview_prescription_range_ordering():
    info = preview_prescription(TEST_TIF, fertilizer_type='urea', Ns=100, DAT=30)
    assert info['min_n'] <= info['max_n']
    assert info['fertilizer_min'] <= info['fertilizer_max']
