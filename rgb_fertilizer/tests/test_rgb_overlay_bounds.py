import os

import numpy as np
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds

import prescription_service
import web_app


def _make_test_rgb_tif(tmp_path, *, crs='EPSG:4326', transform=None, name='rgb_overlay_test.tif'):
    tif_path = tmp_path / name
    if transform is None:
        transform = from_origin(120.0, 30.0, 0.0001, 0.0001)
    profile = {
        'driver': 'GTiff',
        'height': 32,
        'width': 32,
        'count': 3,
        'dtype': 'float32',
        'crs': crs,
        'transform': transform,
    }
    red = np.full((32, 32), 0.2, dtype=np.float32)
    green = np.full((32, 32), 0.6, dtype=np.float32)
    blue = np.full((32, 32), 0.1, dtype=np.float32)
    with rasterio.open(tif_path, 'w', **profile) as dst:
        dst.write(red, 1)
        dst.write(green, 2)
        dst.write(blue, 3)
    return str(tif_path)


def _make_temp_output_root(tmp_path):
    resources_root = tmp_path / 'resources'
    output_root = resources_root / 'output'
    output_root.mkdir(parents=True, exist_ok=True)
    return str(resources_root), str(output_root)


def _assert_bounds_shape(bounds):
    assert isinstance(bounds, list)
    assert len(bounds) == 2
    assert len(bounds[0]) == 2 and len(bounds[1]) == 2
    south, west = bounds[0]
    north, east = bounds[1]
    assert south < north
    assert west < east


def _assert_bounds_wgs84(bounds):
    _assert_bounds_shape(bounds)
    south, west = bounds[0]
    north, east = bounds[1]
    assert -90.0 <= south <= 90.0
    assert -90.0 <= north <= 90.0
    assert -180.0 <= west <= 180.0
    assert -180.0 <= east <= 180.0


def test_generate_prescription_outputs_overlay_png_bounds_and_stats(tmp_path, monkeypatch):
    monkeypatch.setenv('SMART_TEST_MODE', '1')
    monkeypatch.delenv('FAST_MODE', raising=False)
    rgb_test_tif = _make_test_rgb_tif(tmp_path)
    _resources_root, tmp_output_root = _make_temp_output_root(tmp_path)

    res = prescription_service.generate_prescription(
        rgb_test_tif,
        output_root=tmp_output_root,
        fertilizer_type='compound',
        levels=3,
        Ns=100.0,
        DAT=30,
        x_mode='r-b',
        pnc_scale=10.0,
    )

    stats = res.get('stats') or {}
    bounds = stats.get('bounds')
    _assert_bounds_shape(bounds)
    assert stats.get('prescription_min') is not None
    assert stats.get('prescription_max') is not None

    overlay_png = os.path.join(res['output_dir'], 'fertilizer_overlay.png')
    assert os.path.exists(overlay_png)
    assert res.get('fertilizer_overlay_png_url', '').endswith('/fertilizer_overlay.png')


def test_fertilizer_overlay_png_is_served_from_resources_route(tmp_path, monkeypatch):
    monkeypatch.setenv('SMART_TEST_MODE', '1')
    monkeypatch.delenv('FAST_MODE', raising=False)
    rgb_test_tif = _make_test_rgb_tif(tmp_path)
    resources_root, tmp_output_root = _make_temp_output_root(tmp_path)

    res = prescription_service.generate_prescription(
        rgb_test_tif,
        output_root=tmp_output_root,
        fertilizer_type='compound',
        levels=3,
        Ns=100.0,
        DAT=30,
        x_mode='r-b',
        pnc_scale=10.0,
    )

    task_dir = os.path.basename(res['output_dir'])
    monkeypatch.setattr(web_app, 'RESOURCES_DIR', resources_root)

    client = TestClient(web_app.app)
    resp = client.get(f'/resources/output/{task_dir}/fertilizer_overlay.png')
    assert resp.status_code == 200
    assert 'image/png' in (resp.headers.get('content-type') or '').lower() or 'application/octet-stream' in (resp.headers.get('content-type') or '').lower()


def test_generate_prescription_transforms_projected_bounds_to_wgs84(tmp_path, monkeypatch):
    monkeypatch.setenv('SMART_TEST_MODE', '1')
    monkeypatch.delenv('FAST_MODE', raising=False)

    projected_transform = from_origin(500000.0, 3320000.0, 1.0, 1.0)
    rgb_test_tif = _make_test_rgb_tif(
        tmp_path,
        crs='EPSG:32651',
        transform=projected_transform,
        name='rgb_overlay_test_utm.tif',
    )
    _resources_root, tmp_output_root = _make_temp_output_root(tmp_path)

    res = prescription_service.generate_prescription(
        rgb_test_tif,
        output_root=tmp_output_root,
        fertilizer_type='compound',
        levels=3,
        Ns=100.0,
        DAT=30,
        x_mode='r-b',
        pnc_scale=10.0,
    )

    bounds = (res.get('stats') or {}).get('bounds')
    _assert_bounds_wgs84(bounds)

    with rasterio.open(rgb_test_tif) as src:
        expected_left, expected_bottom, expected_right, expected_top = transform_bounds(
            src.crs,
            'EPSG:4326',
            *src.bounds,
            densify_pts=21,
        )

    south, west = bounds[0]
    north, east = bounds[1]
    assert abs(west - expected_left) < 1e-5
    assert abs(south - expected_bottom) < 1e-5
    assert abs(east - expected_right) < 1e-5
    assert abs(north - expected_top) < 1e-5

