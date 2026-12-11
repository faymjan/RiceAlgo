import io
import json
import os
import sys
from pathlib import Path

import numpy as np
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web_app import app


def create_local_upload_tif(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    transform = from_origin(120.0000, 31.0100, 0.0001, 0.0001)
    profile = {
        'driver': 'GTiff',
        'height': 120,
        'width': 120,
        'count': 4,
        'dtype': 'uint16',
        'crs': 'EPSG:4326',
        'transform': transform,
    }

    red = np.full((120, 120), 1000, dtype=np.uint16)
    nir = np.full((120, 120), 2200, dtype=np.uint16)

    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(np.zeros((120, 120), dtype=np.uint16), 1)
        dst.write(np.zeros((120, 120), dtype=np.uint16), 2)
        dst.write(red, 3)
        dst.write(nir, 4)


def create_ambiguous_three_band_tif(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    transform = from_origin(120.0000, 31.0100, 0.0001, 0.0001)
    profile = {
        'driver': 'GTiff',
        'height': 120,
        'width': 120,
        'count': 3,
        'dtype': 'float32',
        'crs': 'EPSG:4326',
        'transform': transform,
    }

    # Intentionally avoid descriptions so detect_band_order cannot infer RE/NIR.
    b1 = np.full((120, 120), 0.12, dtype=np.float32)
    b2 = np.full((120, 120), 0.25, dtype=np.float32)
    b3 = np.full((120, 120), 0.45, dtype=np.float32)
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(b1, 1)
        dst.write(b2, 2)
        dst.write(b3, 3)


def main() -> None:
    src_path = str(ROOT / 'resources' / 'tmp' / 'smoke_dual_upload.tif')
    amb_path = str(ROOT / 'resources' / 'tmp' / 'smoke_dual_ambiguous_3band.tif')
    create_local_upload_tif(src_path)
    create_ambiguous_three_band_tif(amb_path)

    aoi = {
        'type': 'Polygon',
        'coordinates': [[[120.001, 31.009], [120.006, 31.009], [120.006, 31.004], [120.001, 31.004], [120.001, 31.009]]],
    }

    with open(src_path, 'rb') as f:
        file_bytes = f.read()
    with open(amb_path, 'rb') as f:
        amb_bytes = f.read()

    client = TestClient(app)
    resp = client.post(
        '/api/gen-rx-from-upload',
        files={'file': ('smoke_dual_upload.tif', io.BytesIO(file_bytes), 'image/tiff')},
        data={'clip_aoi_geojson': json.dumps(aoi)},
    )

    if resp.status_code != 200:
        raise RuntimeError(f'API failed: {resp.status_code} {resp.text}')

    data = resp.json()
    stats = data.get('statistics') or {}
    n_stats = data.get('nitrogen_statistics') or {}
    rec = data.get('recommendation_summary') or {}
    rec_units = data.get('recommendation_units') or {}
    legend = data.get('legend_config') or {}
    for key in ('total_area_mu', 'total_fertilizer_kg', 'avg_fertilizer_per_mu'):
        if key not in stats:
            raise RuntimeError(f'Missing statistics key: {key}; payload={stats}')

    if float(stats.get('total_area_mu', 0)) <= 0:
        raise RuntimeError(f'Unexpected non-positive area: {stats}')
    if float(stats.get('total_fertilizer_kg', 0)) <= 0:
        raise RuntimeError(f'Unexpected non-positive fertilizer total: {stats}')

    if not isinstance(legend, dict) or not legend.get('zones'):
        raise RuntimeError(f'Missing legend_config in response: {legend}')
    if not isinstance(n_stats, dict) or not n_stats:
        raise RuntimeError(f'Missing nitrogen_statistics in response: {n_stats}')
    if not isinstance(rec, dict) or not rec:
        raise RuntimeError(f'Missing recommendation_summary in response: {rec}')
    for key in ('recommended_n_kg_ha', 'recommended_product_kg_mu'):
        if key not in rec:
            raise RuntimeError(f'Missing recommendation_summary key: {key}; payload={rec}')
    if not isinstance(rec_units, dict) or rec_units.get('recommended_n_kg_ha') != 'kg N/ha':
        raise RuntimeError(f'Missing/invalid recommendation_units in response: {rec_units}')

    tif_name = str(data.get('prescription_tif_name') or '')
    if not tif_name.lower().endswith('.tif'):
        raise RuntimeError(f'Unexpected tif name: {tif_name}')

    dl = str(data.get('prescription_download_url') or '')
    if not dl.startswith('/api/rx-download/'):
        raise RuntimeError(f'Unexpected download url: {dl}')

    dl_resp = client.get(dl)
    if dl_resp.status_code != 200:
        raise RuntimeError(f'Download endpoint failed: {dl_resp.status_code}')

    # Custom fertilizer nitrogen should be accepted and echoed back correctly.
    resp_custom = client.post(
        '/api/gen-rx-from-upload',
        files={'file': ('smoke_dual_upload.tif', io.BytesIO(file_bytes), 'image/tiff')},
        data={
            'clip_aoi_geojson': json.dumps(aoi),
            'fertilizer_type': 'custom',
            'nitrogen_percent': '23',
        },
    )
    if resp_custom.status_code != 200:
        raise RuntimeError(f'API custom failed: {resp_custom.status_code} {resp_custom.text}')

    data_custom = resp_custom.json()
    stats_custom = data_custom.get('statistics') or {}
    base_avg = float(stats.get('avg_fertilizer_per_mu', 0.0))
    custom_avg = float(stats_custom.get('avg_fertilizer_per_mu', 0.0))
    if abs(custom_avg - base_avg) > 1e-6:
        raise RuntimeError(
            f'Average product baseline should stay conserved; base={base_avg}, custom={custom_avg}'
        )
    if float(data_custom.get('nitrogen_percent') or 0.0) != 23.0:
        raise RuntimeError(f'Unexpected nitrogen_percent echo: {data_custom.get("nitrogen_percent")}')

    # RE/NIR auto-detection failure should be explicit for ambiguous multiband uploads.
    resp_amb_fail = client.post(
        '/api/gen-rx-from-upload',
        files={'file': ('smoke_dual_ambiguous_3band.tif', io.BytesIO(amb_bytes), 'image/tiff')},
        data={'clip_aoi_geojson': json.dumps(aoi)},
    )
    if resp_amb_fail.status_code != 400:
        raise RuntimeError(f'Expected 400 for ambiguous bands, got: {resp_amb_fail.status_code} {resp_amb_fail.text}')
    fail_payload = resp_amb_fail.json()
    if str(fail_payload.get('code')) != 'BAND_IDENTIFY_FAILED':
        raise RuntimeError(f'Unexpected business code for ambiguous bands: {fail_payload}')

    # Manual mapping should rescue ambiguous uploads when user provides RE/NIR indices.
    resp_amb_manual = client.post(
        '/api/gen-rx-from-upload',
        files={'file': ('smoke_dual_ambiguous_3band.tif', io.BytesIO(amb_bytes), 'image/tiff')},
        data={
            'clip_aoi_geojson': json.dumps(aoi),
            'band_mapping_json': json.dumps({'rededge': 2, 'nir': 3}),
        },
    )
    if resp_amb_manual.status_code != 200:
        raise RuntimeError(f'Manual mapping should succeed: {resp_amb_manual.status_code} {resp_amb_manual.text}')
    manual_payload = resp_amb_manual.json()
    if not manual_payload.get('prescription_tif_name'):
        raise RuntimeError(f'Missing tif output after manual mapping: {manual_payload}')

    print('smoke_test_dual_channel_api passed')
    print(data)


if __name__ == '__main__':
    main()

