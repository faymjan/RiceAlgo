import numpy as np
import pytest
from affine import Affine

import prescription_service
import web_app


def _mock_machine_contract(monkeypatch):
    monkeypatch.setattr(prescription_service, 'write_machine_geotiff', lambda path, *a, **k: path)
    monkeypatch.setattr(prescription_service, 'build_dji_rx_package', lambda tif, path, **k: path)
    monkeypatch.setattr(
        prescription_service,
        'validate_machine_geotiff',
        lambda _path: {
            'min_rate_kg_per_mu': 0.4,
            'mean_rate_kg_per_mu': 0.45,
            'max_rate_kg_per_mu': 0.5,
        },
    )


def test_parse_prescription_payload_accepts_actual_area_mu():
    payload = {
        'fertilizer_type': 'compound',
        'levels': '3',
        'Ns': '100',
        'DAT': '30',
        'actual_area_mu': '2.5',
    }

    parsed = web_app._parse_prescription_payload(payload)
    assert parsed['actual_area_mu'] == 2.5


def test_parse_prescription_payload_rejects_non_positive_actual_area_mu():
    with pytest.raises(Exception):
        web_app._parse_prescription_payload({'actual_area_mu': '0'})


def test_start_prescription_multifiles_passes_actual_area_mu(tmp_path, monkeypatch):
    input_root = tmp_path / 'input'
    input_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, 'INPUT_ROOT', str(input_root))

    captured = {}

    class DummyProgress:
        def create_task(self):
            return 'task-actual-area'

        def fail(self, task_id, message):
            captured['fail'] = (task_id, message)

    monkeypatch.setattr(web_app, 'progress_manager', DummyProgress())
    monkeypatch.setattr(web_app, '_submit_background_task', lambda target, **kwargs: captured.setdefault('thread_kwargs', kwargs))

    from fastapi.testclient import TestClient
    from tests.test_start_prescription_multifiles import _make_single_band_tif_bytes

    client = TestClient(web_app.app)
    resp = client.post(
        '/api/start-prescription-multifiles',
        data={'actual_area_mu': '2.5'},
        files=[
            ('files', ('m3m_Red.tif', _make_single_band_tif_bytes(11), 'image/tiff')),
            ('files', ('m3m_Green.tif', _make_single_band_tif_bytes(22), 'image/tiff')),
            ('files', ('m3m_Blue.tif', _make_single_band_tif_bytes(33), 'image/tiff')),
        ],
    )

    assert resp.status_code == 200
    assert captured['thread_kwargs']['params']['actual_area_mu'] == 2.5


def test_actual_area_mu_calibrates_total_area_and_plan(monkeypatch, tmp_path):
    monkeypatch.setenv('SMART_TEST_MODE', '1')
    monkeypatch.delenv('FAST_MODE', raising=False)
    _mock_machine_contract(monkeypatch)

    tif_path = tmp_path / 'rgb.tif'
    tif_path.write_bytes(b'dummy')

    monkeypatch.setattr(prescription_service.os.path, 'exists', lambda p: True)
    monkeypatch.setattr(prescription_service, 'ensure_output_dir', lambda cfg: str(tmp_path / 'out'))
    monkeypatch.setattr(prescription_service, 'setup_logger', lambda out_dir=None: type('L', (), {'info': lambda *a, **k: None, 'warning': lambda *a, **k: None, 'error': lambda *a, **k: None})())
    monkeypatch.setattr(prescription_service, 'crop_multi_band_by_field_boundary_rgb', lambda *a, **k: ({'red': np.ones((4, 4), dtype=np.float32), 'green': np.ones((4, 4), dtype=np.float32) * 2, 'blue': np.ones((4, 4), dtype=np.float32)}, Affine(200, 0, 120, 0, -200, 30), 'EPSG:4326'))
    monkeypatch.setattr(prescription_service, 'auto_crop_rgb_by_valid_mask', lambda *a, **k: ({'red': np.ones((4, 4), dtype=np.float32), 'green': np.ones((4, 4), dtype=np.float32) * 2, 'blue': np.ones((4, 4), dtype=np.float32)}, Affine(200, 0, 120, 0, -200, 30), 'EPSG:4326'))
    monkeypatch.setattr(prescription_service, 'compute_rgb_chain', lambda *a, **k: (np.ones((4, 4), dtype=np.float32), np.ones((4, 4), dtype=np.float32), np.ones((4, 4), dtype=np.float32), np.ones((4, 4), dtype=np.float32)))
    monkeypatch.setattr(prescription_service, 'is_valid_nni_for_nr', lambda nni: (True, None))
    monkeypatch.setattr(prescription_service, 'compute_nr_from_nni', lambda *a, **k: np.ones((4, 4), dtype=np.float32) * 3.0)
    monkeypatch.setattr(prescription_service, '_classify_prescription', lambda fert_img, levels, mode='kmeans': (np.array([[0, 0, 1, 1], [0, 0, 1, 1], [2, 2, 2, 2], [2, 2, 2, 2]], dtype=np.int32), [1.0, 2.0, 3.0]))
    monkeypatch.setattr(prescription_service, 'save_float32_geotiff_for_dji', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service, 'save_float32_geotiff_full_res', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service, 'apply_colormap', lambda arr, **k: np.zeros(arr.shape + (4,), dtype=np.uint8))
    monkeypatch.setattr(prescription_service.plt, 'imsave', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service, 'save_analysis_metadata', lambda cfg, out_dir, stats: str(tmp_path / 'out' / 'metadata.json'))

    class DummyRaster:
        bounds = (120.0, 29.0, 121.0, 30.0)
        height = 4
        width = 4
        crs = type('CRS', (), {'to_string': lambda self: 'EPSG:4326'})()
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc, tb):
            return False
        def read(self, idx):
            return np.ones((4, 4), dtype=np.float32)

    monkeypatch.setattr(prescription_service.rasterio, 'open', lambda *a, **k: DummyRaster())

    res = prescription_service.generate_prescription(str(tif_path), output_root=str(tmp_path), actual_area_mu=2.5)
    stats = res['stats']

    assert stats['actual_area_mu'] == 2.5
    assert stats['area_calibration_mode'] == 'user_actual_area_mu'
    assert stats['total_area_ha'] == pytest.approx(2.5 / 15.0)
    assert stats['total_area_m2'] == pytest.approx((2.5 / 15.0) * 10000.0)
    assert stats['total_fertilizer_mass_area_weighted_kg'] == pytest.approx(stats['total_area_ha'] * stats['mean_f'])
    assert sum(zone['area_ha'] for zone in stats['fertilizer_plan'].values()) == pytest.approx(stats['total_area_ha'])


def test_auto_area_does_not_apply_guessed_5cm_scale(monkeypatch, tmp_path):
    monkeypatch.setenv('SMART_TEST_MODE', '1')
    monkeypatch.delenv('FAST_MODE', raising=False)
    _mock_machine_contract(monkeypatch)

    tif_path = tmp_path / 'rgb.tif'
    tif_path.write_bytes(b'dummy')

    monkeypatch.setattr(prescription_service.os.path, 'exists', lambda p: True)
    monkeypatch.setattr(prescription_service, 'ensure_output_dir', lambda cfg: str(tmp_path / 'out2'))
    monkeypatch.setattr(prescription_service, 'setup_logger', lambda out_dir=None: type('L', (), {'info': lambda *a, **k: None, 'warning': lambda *a, **k: None, 'error': lambda *a, **k: None})())
    monkeypatch.setattr(prescription_service, 'crop_multi_band_by_field_boundary_rgb', lambda *a, **k: ({'red': np.ones((4, 4), dtype=np.float32), 'green': np.ones((4, 4), dtype=np.float32) * 2, 'blue': np.ones((4, 4), dtype=np.float32)}, Affine(2000, 0, 120, 0, -2000, 30), 'EPSG:4326'))
    monkeypatch.setattr(prescription_service, 'auto_crop_rgb_by_valid_mask', lambda *a, **k: ({'red': np.ones((4, 4), dtype=np.float32), 'green': np.ones((4, 4), dtype=np.float32) * 2, 'blue': np.ones((4, 4), dtype=np.float32)}, Affine(2000, 0, 120, 0, -2000, 30), 'EPSG:4326'))
    monkeypatch.setattr(prescription_service, 'compute_rgb_chain', lambda *a, **k: (np.ones((4, 4), dtype=np.float32), np.ones((4, 4), dtype=np.float32), np.ones((4, 4), dtype=np.float32), np.ones((4, 4), dtype=np.float32)))
    monkeypatch.setattr(prescription_service, 'is_valid_nni_for_nr', lambda nni: (True, None))
    monkeypatch.setattr(prescription_service, 'compute_nr_from_nni', lambda *a, **k: np.ones((4, 4), dtype=np.float32) * 3.0)
    monkeypatch.setattr(prescription_service, '_classify_prescription', lambda fert_img, levels, mode='kmeans': (np.zeros((4, 4), dtype=np.int32), [1.0]))
    monkeypatch.setattr(prescription_service, 'save_float32_geotiff_for_dji', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service, 'save_float32_geotiff_full_res', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service, 'apply_colormap', lambda arr, **k: np.zeros(arr.shape + (4,), dtype=np.uint8))
    monkeypatch.setattr(prescription_service.plt, 'imsave', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service, 'save_analysis_metadata', lambda cfg, out_dir, stats: str(tmp_path / 'out2' / 'metadata.json'))

    class DummyRaster:
        bounds = (120.0, 29.0, 121.0, 30.0)
        height = 4
        width = 4
        crs = type('CRS', (), {'to_string': lambda self: 'EPSG:4326'})()
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc, tb):
            return False
        def read(self, idx):
            return np.ones((4, 4), dtype=np.float32)

    monkeypatch.setattr(prescription_service.rasterio, 'open', lambda *a, **k: DummyRaster())

    res = prescription_service.generate_prescription(str(tif_path), output_root=str(tmp_path), actual_area_mu=None)
    stats = res['stats']

    assert stats['area_calibration_mode'] == 'legacy_geographic_approximation_review_required'
    assert stats['area_scale_factor'] == pytest.approx(1.0)
    assert stats['area_consistency_status'] == 'REVIEW_REQUIRED'
    assert stats['total_area_ha'] == pytest.approx(stats['prescription_area_ha'])
