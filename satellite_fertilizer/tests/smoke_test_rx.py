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


def create_synthetic_tif(filepath: str) -> None:
    """Create a 100x100 synthetic 4-band image for NDVI-based prescription smoke testing."""
    os.makedirs(os.path.dirname(filepath), exist_ok=True)

    transform = from_origin(500000, 4000000, 10, 10)
    profile = {
        'driver': 'GTiff',
        'height': 100,
        'width': 100,
        'count': 4,
        'dtype': 'uint16',
        'crs': 'EPSG:32650',
        'transform': transform,
    }

    red = np.full((100, 100), 1000, dtype=np.uint16)
    nir = np.full((100, 100), 1000, dtype=np.uint16)

    # Weak growth block: NDVI ~= 0.33 -> 15 kg/mu
    nir[0:50, 0:50] = 2000
    # Strong growth block: NDVI ~= 0.60 -> 5 kg/mu
    nir[50:100, 50:100] = 4000

    with rasterio.open(filepath, 'w', **profile) as dst:
        dst.write(np.zeros((100, 100), dtype=np.uint16), 1)
        dst.write(np.zeros((100, 100), dtype=np.uint16), 2)
        dst.write(red, 3)
        dst.write(nir, 4)
        dst.set_band_description(1, 'red')
        dst.set_band_description(2, 'green')
        dst.set_band_description(3, 'rededge')
        dst.set_band_description(4, 'nir')


def validate_output(rx_path: str) -> None:
    with rasterio.open(rx_path) as src:
        arr = src.read(1)
    nodata = -9999.0
    finite = np.isfinite(arr) & (arr != nodata)
    if int(np.count_nonzero(finite)) <= 0:
        raise AssertionError('Prescription raster has no valid pixels.')

    vals = arr[finite].astype(np.float32)
    baseline = (100.0 / 0.46) / 15.0
    lo = baseline * 0.8
    hi = baseline * 1.25
    if float(np.min(vals)) < (lo - 1e-3) or float(np.max(vals)) > (hi + 1e-3):
        raise AssertionError(f'Prescription out of expected stage bounds: min={float(np.min(vals))}, max={float(np.max(vals))}')

    mean_v = float(np.mean(vals))
    if abs(mean_v - baseline) / baseline >= 0.02:
        raise AssertionError(f'Prescription mean not conserved: mean={mean_v}, baseline={baseline}')


if __name__ == '__main__':
    test_input = str(ROOT / 'resources' / 'tmp' / 'mock_sat.tif')
    test_output = str(ROOT / 'resources' / 'tmp' / 'mock_rx.tif')

    print('[1/4] Creating synthetic test data...')
    create_synthetic_tif(test_input)

    print('[2/4] Running prescription service...')
    result = generate_prescription_service(test_input, test_output)

    print('[3/4] Validating outputs classes...')
    validate_output(test_output)

    print('[4/4] Done. Statistics:')
    print(result['statistics'])

