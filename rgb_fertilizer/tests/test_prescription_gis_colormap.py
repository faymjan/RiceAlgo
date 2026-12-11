import numpy as np
from rasterio.transform import Affine

import prescription_service


def test_prescription_preview_and_thematic_use_gis_red_green_colormap(monkeypatch, tmp_path):
    used_apply_colormaps = []
    used_thematic_colormaps = []

    monkeypatch.setenv('SMART_TEST_MODE', '0')
    monkeypatch.delenv('FAST_MODE', raising=False)

    def fake_ensure_output_dir(cfg):
        out_dir = tmp_path / 'task'
        out_dir.mkdir(parents=True, exist_ok=True)
        return str(out_dir)

    def fake_setup_logger(*args, **kwargs):
        class DummyLogger:
            def info(self, *a, **k):
                pass
            def warning(self, *a, **k):
                pass
            def error(self, *a, **k):
                pass
        return DummyLogger()

    def fake_compute_rgb_chain(red, green, blue, **kwargs):
        h, w = red.shape
        base = np.linspace(1.0, 2.0, h * w, dtype=np.float32).reshape(h, w)
        return base, base * 0.1, base * 3.0, base * 0.5

    def fake_apply_colormap(arr, cmap_name='viridis', min_val=None, max_val=None):
        used_apply_colormaps.append(cmap_name)
        h, w = arr.shape
        return np.zeros((h, w, 3), dtype=np.uint8)

    def fake_render_thematic_figure(*, cmap, output_path, **kwargs):
        used_thematic_colormaps.append(cmap)
        with open(output_path, 'wb') as f:
            f.write(b'PNG')

    def fake_save_float32_geotiff_for_dji(arr, transform, crs, path):
        with open(path, 'wb') as f:
            f.write(b'TIF')

    def fake_save_analysis_metadata(cfg, out_dir, stats):
        path = tmp_path / 'task' / 'metadata.json'
        path.write_text('{}', encoding='utf-8')
        return str(path)

    class DummyDataset:
        height = 8
        width = 8
        count = 3
        crs = type('C', (), {'to_string': lambda self: 'EPSG:4326'})()
        transform = Affine.translation(120.0, 30.0) * Affine.scale(0.0001, -0.0001)
        bounds = (120.0, 29.9, 120.1, 30.0)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self, indexes, out_shape=None, resampling=None):
            if indexes == (1, 2, 3):
                h = out_shape[1] if out_shape else self.height
                w = out_shape[2] if out_shape else self.width
                return np.stack([
                    np.full((h, w), 0.2, dtype=np.float32),
                    np.full((h, w), 0.6, dtype=np.float32),
                    np.full((h, w), 0.1, dtype=np.float32),
                ], axis=0)
            return np.linspace(1.0, 2.0, self.height * self.width, dtype=np.float32).reshape(self.height, self.width)

    monkeypatch.setattr(prescription_service, 'ensure_output_dir', fake_ensure_output_dir)
    monkeypatch.setattr(prescription_service, 'setup_logger', fake_setup_logger)
    monkeypatch.setattr(prescription_service, 'compute_rgb_chain', fake_compute_rgb_chain)
    monkeypatch.setattr(prescription_service, 'apply_colormap', fake_apply_colormap)
    monkeypatch.setattr(prescription_service, 'render_thematic_figure', fake_render_thematic_figure)
    monkeypatch.setattr(prescription_service, 'save_float32_geotiff_for_dji', fake_save_float32_geotiff_for_dji)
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
    monkeypatch.setattr(prescription_service, 'save_analysis_metadata', fake_save_analysis_metadata)
    monkeypatch.setattr(prescription_service, 'crop_multi_band_by_field_boundary_rgb', lambda *a, **k: ({'red': np.full((8, 8), 0.2, dtype=np.float32), 'green': np.full((8, 8), 0.6, dtype=np.float32), 'blue': np.full((8, 8), 0.1, dtype=np.float32)}, DummyDataset.transform, 'EPSG:4326'))
    monkeypatch.setattr(prescription_service, 'auto_crop_rgb_by_valid_mask', lambda *a, **k: ({'red': np.full((8, 8), 0.2, dtype=np.float32), 'green': np.full((8, 8), 0.6, dtype=np.float32), 'blue': np.full((8, 8), 0.1, dtype=np.float32)}, DummyDataset.transform, 'EPSG:4326'))
    monkeypatch.setattr(prescription_service, 'compute_nr_from_nni', lambda nni, Ns, DAT: np.linspace(10.0, 20.0, nni.size, dtype=np.float32).reshape(nni.shape))
    monkeypatch.setattr(prescription_service, 'is_valid_nni_for_nr', lambda nni: (True, None))
    monkeypatch.setattr(prescription_service.os.path, 'exists', lambda p: True)
    monkeypatch.setattr(prescription_service.rasterio, 'open', lambda *a, **k: DummyDataset())
    monkeypatch.setattr(prescription_service.plt, 'imsave', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service.matplotlib.colormaps, 'get_cmap', lambda name: type('DummyCmap', (), {'copy': lambda self: self, 'set_bad': lambda self, **kwargs: None})())

    prescription_service.generate_prescription(
        multi_band_path=str(tmp_path / 'dummy.tif'),
        output_root=str(tmp_path),
        fertilizer_type='compound',
        levels=3,
        Ns=100.0,
        DAT=30,
    )

    result = prescription_service.generate_prescription(
        multi_band_path=str(tmp_path / 'dummy.tif'),
        output_root=str(tmp_path),
        fertilizer_type='compound',
        levels=3,
        Ns=100.0,
        DAT=30,
    )

    assert used_apply_colormaps
    assert any(cmap is prescription_service.PRESCRIPTION_GIS_CMAP for cmap in used_apply_colormaps)
    assert any(getattr(cmap, 'name', '') == 'agri_vibrant' for cmap in used_apply_colormaps if hasattr(cmap, 'name'))
    legend = result.get('stats', {}).get('legend', {})
    assert legend.get('cmap_name') == prescription_service.PRESCRIPTION_GIS_CMAP_NAME
    assert 'linear-gradient' in (legend.get('gradient_css') or '')
    assert len(legend.get('tick_labels') or []) >= 1
