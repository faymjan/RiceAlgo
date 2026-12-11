import os
import sys
import tempfile

import numpy as np
import rasterio
from rasterio.transform import from_origin

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from rx_service import PrescriptionEngine, _normalize_aoi_geojson


def _build_test_raster(path: str) -> None:
    h, w = 100, 100
    rededge = np.full((h, w), 0.25, dtype=np.float32)
    nir = np.full((h, w), 0.45, dtype=np.float32)

    transform = from_origin(120.0, 31.01, 0.0001, 0.0001)
    profile = {
        'driver': 'GTiff',
        'height': h,
        'width': w,
        'count': 2,
        'dtype': 'float32',
        'crs': 'EPSG:4326',
        'transform': transform,
        'nodata': 0.0,
    }
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(rededge, 1)
        dst.write(nir, 2)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix='fc_smoke_') as td:
        src_path = os.path.join(td, 'src_fc.tif')
        _build_test_raster(src_path)

        feature_collection = {
            'type': 'FeatureCollection',
            'features': [
                {
                    'type': 'Feature',
                    'properties': {},
                    'geometry': {
                        'type': 'Polygon',
                        'coordinates': [[
                            [120.001, 31.009],
                            [120.007, 31.009],
                            [120.007, 31.003],
                            [120.001, 31.003],
                            [120.001, 31.009],
                        ]],
                    },
                }
            ],
        }

        geom = _normalize_aoi_geojson(feature_collection)
        assert geom.get('type') == 'Polygon', 'FeatureCollection normalization failed'

        engine = PrescriptionEngine(temp_dir=td)
        result = engine.process_and_generate_prescription(
            raw_tif_path=src_path,
            output_prefix='fc_test',
            crop_geojson=feature_collection,
            band_mapping={'rededge': 1, 'nir': 2},
        )

        out_path = result.get('prescription_tif_path')
        stats = result.get('statistics') or {}

        assert out_path and os.path.isfile(out_path), 'Prescription outputs file missing'
        assert float(stats.get('total_area_mu', 0.0)) > 0.0, 'Unexpected zero area stats'

        print('smoke_test_featurecollection passed')
        print({'outputs': out_path, 'stats': stats})


if __name__ == '__main__':
    main()

