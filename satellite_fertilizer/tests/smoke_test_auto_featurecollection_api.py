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


def _make_three_band_test_tif(path: str) -> None:
    h, w = 128, 128
    red = np.full((h, w), 0.15, dtype=np.float32)
    rededge = np.full((h, w), 0.25, dtype=np.float32)
    nir = np.full((h, w), 0.45, dtype=np.float32)

    transform = from_origin(120.0, 31.02, 0.0001, 0.0001)
    profile = {
        'driver': 'GTiff',
        'height': h,
        'width': w,
        'count': 3,
        'dtype': 'float32',
        'crs': 'EPSG:4326',
        'transform': transform,
        'nodata': 0.0,
    }

    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(red, 1)
        dst.write(rededge, 2)
        dst.write(nir, 3)


def main() -> None:
    app = web_app.app
    client = TestClient(app)

    with tempfile.TemporaryDirectory(prefix='auto_fc_api_') as td:
        fake_stac_tif = os.path.join(td, 'fake_stac_red_rededge_nir.tif')
        _make_three_band_test_tif(fake_stac_tif)

        def _fake_fetch_and_clip_sentinel2_stac(geojson_aoi, date_start, date_end, output_tif_path, max_cloud_cover=15, *args, **kwargs):
            return {
                'local_tif_path': fake_stac_tif,
                'scene_info': {
                    'id': 'mock_scene_fc',
                    'shoot_date': '2026-03-20 10:00:00',
                    'cloud_cover': 5.0,
                    'stac_url': 'mock://stac/mock_scene_fc',
                    'scene_policy_segment': {'dat_min': 35, 'dat_max': 70},
                    'scene_policy_notes': 'wheat_jointing_scene',
                },
            }

        original = web_app.fetch_and_clip_sentinel2_stac
        web_app.fetch_and_clip_sentinel2_stac = _fake_fetch_and_clip_sentinel2_stac
        try:
            payload = {
                'aoi_geojson': {
                    'type': 'FeatureCollection',
                    'features': [
                        {
                            'type': 'Feature',
                            'properties': {},
                            'geometry': {
                                'type': 'Polygon',
                                'coordinates': [[
                                    [120.001, 31.019],
                                    [120.008, 31.019],
                                    [120.008, 31.012],
                                    [120.001, 31.012],
                                    [120.001, 31.019],
                                ]],
                            },
                        }
                    ],
                },
                'date_start': '2026-03-01',
                'date_end': '2026-03-24',
                'max_cloud_cover': 20,
            }

            resp = client.post('/api/gen-rx-from-auto', json=payload)
            assert resp.status_code == 200, resp.text
            data = resp.json()

            assert data.get('prescription_tif_name'), 'missing tif outputs name'
            assert data.get('prescription_download_url'), 'missing tif download url'
            assert isinstance(data.get('statistics'), dict), 'missing statistics'
            assert isinstance(data.get('nitrogen_statistics'), dict) and data.get('nitrogen_statistics'), 'missing nitrogen_statistics'
            assert isinstance(data.get('recommendation_summary'), dict) and data.get('recommendation_summary'), 'missing recommendation_summary'
            assert 'recommended_n_kg_ha' in data.get('recommendation_summary', {}), 'missing recommended_n_kg_ha'
            assert 'recommended_product_kg_mu' in data.get('recommendation_summary', {}), 'missing recommended_product_kg_mu'
            assert data.get('recommendation_units', {}).get('recommended_n_kg_ha') == 'kg N/ha', 'invalid recommendation_units'
            assert float(data.get('nitrogen_percent', 0)) > 0, 'missing nitrogen_percent'
            assert (data.get('scene_metadata') or {}).get('scene_policy_segment') == {'dat_min': 35, 'dat_max': 70}, 'missing scene_metadata.scene_policy_segment'
            assert (data.get('scene_info') or {}).get('scene_policy_segment') == {'dat_min': 35, 'dat_max': 70}, 'missing scene_info.scene_policy_segment'

            dl = client.get(data['prescription_download_url'])
            assert dl.status_code == 200, dl.text

            print('smoke_test_auto_featurecollection_api passed')
            print({
                'scene_info': data.get('scene_info'),
                'scene_metadata': data.get('scene_metadata'),
                'statistics': data.get('statistics'),
                'download_url': data.get('prescription_download_url'),
            })
        finally:
            web_app.fetch_and_clip_sentinel2_stac = original


if __name__ == '__main__':
    main()

