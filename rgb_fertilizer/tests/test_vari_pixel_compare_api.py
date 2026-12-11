import numpy as np
import pytest
from fastapi.testclient import TestClient

from tests._slow_markers import raster_io

import web_app
from processing import compute_rgb_chain


def test_compute_rgb_chain_vari_mode_changes_pnc_feature():
    red = np.array([[10.0, 25.0]], dtype=np.float32)
    green = np.array([[30.0, 15.0]], dtype=np.float32)
    blue = np.array([[5.0, 8.0]], dtype=np.float32)

    _agb_exg, pnc_exg, _nc_exg, _nni_exg = compute_rgb_chain(red, green, blue, veg_index_mode='exg', pnc_scale=1000.0)
    _agb_vari, pnc_vari, _nc_vari, _nni_vari = compute_rgb_chain(red, green, blue, veg_index_mode='vari', pnc_scale=1000.0)

    assert pnc_exg.shape == pnc_vari.shape
    assert not np.allclose(pnc_exg, pnc_vari)


@raster_io
def test_pixel_value_api_returns_summary(monkeypatch):
    monkeypatch.setattr(web_app, '_assert_safe_tif', lambda p: p)
    monkeypatch.setattr(web_app, '_is_path_allowed', lambda p: True)
    monkeypatch.setattr(web_app, 'sample_pixel_values', lambda **kwargs: {
        'coordinate': {'lon': kwargs['lon'], 'lat': kwargs['lat'], 'row': 1, 'col': 2},
        'raw_rgb': {'red': 10.0, 'green': 20.0, 'blue': 5.0},
        'derived': {'agb': 123.4, 'nni': 0.95, 'vari': 0.2},
        'task_outputs': {},
        'summary': {'AGB': 123.4, 'NNI': 0.95, 'suggested_fertilizer_amount': 18.0, 'veg_index_mode': 'vari'},
    })

    with TestClient(web_app.app) as client:
        resp = client.post('/api/pixel-value', json={'path': 'resources/input/dummy.tif', 'lon': 120.1, 'lat': 30.2, 'veg_index_mode': 'vari'})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload['code'] == 200
    assert payload['data']['summary']['AGB'] == 123.4
    assert payload['data']['summary']['NNI'] == 0.95
    assert payload['data']['summary']['suggested_fertilizer_amount'] == 18.0
    assert payload['data']['summary']['veg_index_mode'] == 'vari'


@raster_io
def test_pixel_value_api_supports_task_output_only(monkeypatch):
    monkeypatch.setattr(web_app, '_assert_safe_abs_dir', lambda p: p)
    monkeypatch.setattr(web_app, 'sample_pixel_values', lambda **kwargs: {
        'coordinate': {'lon': kwargs['lon'], 'lat': kwargs['lat'], 'row': 3, 'col': 4},
        'raw_rgb': None,
        'derived': {'agb': 98.1, 'nni': 1.02},
        'task_outputs': {'fertilizer_raster': {'value': 16.5}},
        'summary': {'AGB': 98.1, 'NNI': 1.02, 'suggested_fertilizer_amount': 16.5, 'veg_index_mode': 'exg'},
    })

    with TestClient(web_app.app) as client:
        resp = client.post('/api/pixel-value', json={'task_output_dir': 'resources/output/demo_task', 'lon': 120.11, 'lat': 30.22})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload['code'] == 200
    assert payload['data']['raw_rgb'] is None
    assert payload['data']['summary']['suggested_fertilizer_amount'] == 16.5


@raster_io
def test_growth_compare_api_returns_delta(monkeypatch):
    monkeypatch.setattr(web_app, '_assert_safe_tif', lambda p: p)
    monkeypatch.setattr(web_app, '_is_path_allowed', lambda p: True)
    monkeypatch.setattr(web_app, 'compare_growth_periods', lambda **kwargs: {
        'previous': {'path': kwargs['previous_tif_path']},
        'current': {'path': kwargs['current_tif_path']},
        'delta': {'nni_mean_change': -0.12, 'recommended_n_change_mean': 6.5},
        'bounds': [[30.0, 120.0], [30.1, 120.1]],
        'veg_index_mode': kwargs['veg_index_mode'],
    })

    with TestClient(web_app.app) as client:
        resp = client.post('/api/growth-compare', json={
            'previous_path': 'resources/input/prev.tif',
            'current_path': 'resources/input/curr.tif',
            'veg_index_mode': 'vari',
        })
    assert resp.status_code == 200
    payload = resp.json()
    assert payload['code'] == 200
    assert payload['data']['delta']['nni_mean_change'] == pytest.approx(-0.12)
    assert payload['data']['delta']['recommended_n_change_mean'] == pytest.approx(6.5)
    assert payload['data']['veg_index_mode'] == 'vari'
