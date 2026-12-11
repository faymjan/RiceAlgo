import os
import sys
import tempfile

import numpy as np
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import web_app


def _make_four_band_test_tif(path: str) -> None:
    h, w = 64, 64
    b1 = np.full((h, w), 0.2, dtype=np.float32)
    b2 = np.full((h, w), 0.25, dtype=np.float32)
    b3 = np.full((h, w), 0.3, dtype=np.float32)
    b4 = np.full((h, w), 0.5, dtype=np.float32)

    profile = {
        'driver': 'GTiff',
        'height': h,
        'width': w,
        'count': 4,
        'dtype': 'float32',
        'crs': 'EPSG:4326',
        'transform': from_origin(120.0, 31.01, 0.0001, 0.0001),
        'nodata': 0.0,
    }
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(b1, 1)
        dst.write(b2, 2)
        dst.write(b3, 3)
        dst.write(b4, 4)


def _assert_error(resp, expect_code: str, expect_msg_contains: str) -> None:
    assert resp.status_code == 400, resp.text
    body = resp.json()
    assert body.get('code') == expect_code, body
    assert expect_msg_contains in str(body.get('message', '')), body


def main() -> None:
    client = TestClient(web_app.app)

    fc_empty = {'type': 'FeatureCollection', 'features': []}
    linestring_geom = {
        'type': 'Feature',
        'geometry': {
            'type': 'LineString',
            'coordinates': [[120.0, 31.0], [120.01, 31.01]],
        },
        'properties': {},
    }

    # Auto endpoint negative cases
    base_auto = {
        'date_start': '2026-03-01',
        'date_end': '2026-03-24',
        'max_cloud_cover': 20,
    }

    r1 = client.post('/api/gen-rx-from-auto', json={**base_auto, 'aoi_geojson': fc_empty})
    _assert_error(r1, 'AOI_FEATURE_COLLECTION_EMPTY', 'FeatureCollection 为空')

    r2 = client.post('/api/gen-rx-from-auto', json={**base_auto, 'aoi_geojson': linestring_geom})
    _assert_error(r2, 'AOI_GEOMETRY_UNSUPPORTED', '仅支持 Polygon/MultiPolygon')

    with tempfile.TemporaryDirectory(prefix='neg_aoi_') as td:
        tif_path = os.path.join(td, 'upload_4band.tif')
        _make_four_band_test_tif(tif_path)

        with open(tif_path, 'rb') as f:
            files = {'file': ('upload_4band.tif', f, 'image/tiff')}
            r3 = client.post(
                '/api/gen-rx-from-upload',
                files=files,
                data={'clip_aoi_geojson': '{"type":"FeatureCollection","features":[]}'},
            )
        _assert_error(r3, 'AOI_FEATURE_COLLECTION_EMPTY', 'FeatureCollection 为空')

        with open(tif_path, 'rb') as f:
            files = {'file': ('upload_4band.tif', f, 'image/tiff')}
            r4 = client.post(
                '/api/gen-rx-from-upload',
                files=files,
                data={'clip_aoi_geojson': '{"type":"Feature","geometry":{"type":"LineString","coordinates":[[120,31],[120.01,31.01]]},"properties":{}}'},
            )
        _assert_error(r4, 'AOI_GEOMETRY_UNSUPPORTED', '仅支持 Polygon/MultiPolygon')

    print('smoke_test_aoi_negative_api passed')
    print({'auto_fc_empty': r1.json(), 'auto_linestring': r2.json()})


if __name__ == '__main__':
    main()

