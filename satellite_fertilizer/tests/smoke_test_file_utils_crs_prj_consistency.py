import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from file_utils import save_float32_geotiff_for_dji, save_uint8_geotiff_for_dji


def _read_text(path: str) -> str:
    with open(path, 'r', encoding='utf-8') as f:
        return f.read()


def _assert_prj_matches_tif_crs(tif_path: str) -> None:
    prj_path = tif_path.rsplit('.', 1)[0] + '.prj'
    if not os.path.isfile(prj_path):
        raise RuntimeError(f'missing prj file: {prj_path}')

    with rasterio.open(tif_path) as src:
        tif_wkt = src.crs.to_wkt() if src.crs else ''

    prj_wkt = _read_text(prj_path).strip()
    if not tif_wkt or not prj_wkt:
        raise RuntimeError('empty tif/prj wkt')

    # Robust check for this smoke test: both should indicate the same EPSG code family.
    if '32650' not in tif_wkt or '32650' not in prj_wkt:
        raise RuntimeError('tif/prj CRS mismatch for EPSG:32650 case')


def main() -> None:
    arr = np.linspace(1, 100, 10000, dtype=np.float32).reshape(100, 100)
    transform = from_origin(500000, 4000000, 10, 10)

    with tempfile.TemporaryDirectory(prefix='smoke_crs_prj_') as td:
        uint8_tif = os.path.join(td, 'rx_uint8.tif')
        float_tif = os.path.join(td, 'rx_float.tif')

        profile = {
            'driver': 'GTiff',
            'height': arr.shape[0],
            'width': arr.shape[1],
            'count': 1,
            'dtype': 'float32',
            'crs': 'EPSG:32650',
            'transform': transform,
        }

        save_uint8_geotiff_for_dji(arr, profile, uint8_tif)
        save_float32_geotiff_for_dji(arr, transform, 'EPSG:32650', float_tif)

        _assert_prj_matches_tif_crs(uint8_tif)
        _assert_prj_matches_tif_crs(float_tif)

    print('smoke_test_file_utils_crs_prj_consistency passed')


if __name__ == '__main__':
    main()

