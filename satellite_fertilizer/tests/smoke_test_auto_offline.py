import os
import sys
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from prescription_service import generate_prescription_service


def create_two_band_red_nir_tif(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)

    transform = from_origin(500000, 4000000, 10, 10)
    profile = {
        'driver': 'GTiff',
        'height': 80,
        'width': 80,
        'count': 2,
        'dtype': 'uint16',
        'crs': 'EPSG:32650',
        'transform': transform,
    }

    red = np.full((80, 80), 1000, dtype=np.uint16)
    nir = np.full((80, 80), 1000, dtype=np.uint16)

    # weak-growth area -> 15 kg/mu
    nir[0:40, 0:40] = 2000
    # strong-growth area -> 5 kg/mu
    nir[40:80, 40:80] = 4000

    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(red, 1)
        dst.write(nir, 2)


def main() -> None:
    src = str(ROOT / 'resources' / 'tmp' / 'mock_auto_red_nir.tif')
    dst = str(ROOT / 'resources' / 'tmp' / 'mock_auto_rx.tif')

    print('[1/3] Creating compact 2-band (red,nir) test raster...')
    create_two_band_red_nir_tif(src)

    print('[2/3] Running generate_prescription_service on 2-band input...')
    result = generate_prescription_service(src, dst)

    print('[3/3] Done. Statistics:')
    print(result['statistics'])


if __name__ == '__main__':
    main()

