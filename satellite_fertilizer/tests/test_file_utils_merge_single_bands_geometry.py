import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from file_utils import merge_single_bands_to_multiband


def _write_one_band_tif(path, *, width=8, height=8, crs='EPSG:4326', transform=None):
    tfm = transform or from_origin(120.0, 31.0, 0.0001, 0.0001)
    profile = {
        'driver': 'GTiff',
        'height': int(height),
        'width': int(width),
        'count': 1,
        'dtype': 'float32',
        'crs': crs,
        'transform': tfm,
    }
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(np.ones((height, width), dtype=np.float32), 1)


def test_merge_single_bands_rejects_shape_mismatch(tmp_path):
    r = tmp_path / 'r.tif'
    g = tmp_path / 'g.tif'
    re = tmp_path / 're.tif'
    nir = tmp_path / 'nir.tif'
    out = tmp_path / 'merged.tif'

    _write_one_band_tif(r, width=8, height=8)
    _write_one_band_tif(g, width=9, height=8)
    _write_one_band_tif(re, width=8, height=8)
    _write_one_band_tif(nir, width=8, height=8)

    with pytest.raises(ValueError, match='尺寸不一致'):
        merge_single_bands_to_multiband({'R': str(r), 'G': str(g), 'RE': str(re), 'NIR': str(nir)}, str(out))


def test_merge_single_bands_rejects_crs_mismatch(tmp_path):
    r = tmp_path / 'r.tif'
    g = tmp_path / 'g.tif'
    re = tmp_path / 're.tif'
    nir = tmp_path / 'nir.tif'
    out = tmp_path / 'merged.tif'

    _write_one_band_tif(r, crs='EPSG:4326')
    _write_one_band_tif(g, crs='EPSG:3857')
    _write_one_band_tif(re, crs='EPSG:4326')
    _write_one_band_tif(nir, crs='EPSG:4326')

    with pytest.raises(ValueError, match='CRS 不一致'):
        merge_single_bands_to_multiband({'R': str(r), 'G': str(g), 'RE': str(re), 'NIR': str(nir)}, str(out))


def test_merge_single_bands_rejects_transform_mismatch(tmp_path):
    r = tmp_path / 'r.tif'
    g = tmp_path / 'g.tif'
    re = tmp_path / 're.tif'
    nir = tmp_path / 'nir.tif'
    out = tmp_path / 'merged.tif'

    _write_one_band_tif(r, transform=from_origin(120.0, 31.0, 0.0001, 0.0001))
    _write_one_band_tif(g, transform=from_origin(120.0, 31.0, 0.0002, 0.0001))
    _write_one_band_tif(re, transform=from_origin(120.0, 31.0, 0.0001, 0.0001))
    _write_one_band_tif(nir, transform=from_origin(120.0, 31.0, 0.0001, 0.0001))

    with pytest.raises(ValueError, match='transform 不一致'):
        merge_single_bands_to_multiband({'R': str(r), 'G': str(g), 'RE': str(re), 'NIR': str(nir)}, str(out))

