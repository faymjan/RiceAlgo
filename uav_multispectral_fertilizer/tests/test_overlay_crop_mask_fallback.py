import numpy as np
from rasterio.crs import CRS
from rasterio.transform import from_origin, xy


def test_prescription_stats_fall_back_to_zero_without_pixel_area_and_keep_tif_output(tmp_path, monkeypatch):
    import prescription_service as svc

    monkeypatch.setattr(svc, '_pixel_area_m2', lambda _transform: (_ for _ in ()).throw(RuntimeError('no pixel area')))
    monkeypatch.setattr(svc, '_field_total_area_ha_from_boundary', lambda _path: None)
    monkeypatch.setattr(svc, '_generate_boundary_shp_from_raster', lambda _raster_path, out_dir, out_name='field_boundary_auto.shp': 'dummy_boundary.shp')

    class _DummyBoundary:
        crs = type('CRS', (), {'to_string': lambda self: 'EPSG:4326'})()

    monkeypatch.setattr(svc.gpd, 'read_file', lambda _path: _DummyBoundary())

    bands = {
        'red': np.full((4, 4), 0.2, dtype=np.float32),
        'green': np.full((4, 4), 0.25, dtype=np.float32),
        'blue': np.full((4, 4), 0.15, dtype=np.float32),
        'rededge': np.array([
            [0.10, 0.10, 0.10, 0.10],
            [0.10, 0.10, 0.10, 0.10],
            [0.10, 0.10, 0.10, 0.10],
            [0.10, 0.10, 0.10, 0.10],
        ], dtype=np.float32),
        'nir': np.array([
            [0.70, 0.70, 0.70, 0.70],
            [0.70, 0.70, 0.70, 0.70],
            [0.55, 0.55, 0.55, 0.55],
            [0.55, 0.55, 0.55, 0.55],
        ], dtype=np.float32),
    }
    monkeypatch.setattr(svc, 'crop_multi_band_by_field_boundary', lambda *args, **kwargs: (bands, from_origin(115.0, 30.0, 0.0001, 0.0001), 'EPSG:4326'))
    monkeypatch.setattr(svc, 'detect_band_order', lambda _path: 'AUTO')
    monkeypatch.setattr(svc, 'reproject_to_wgs84', lambda *args, **kwargs: None)
    monkeypatch.setattr(svc, 'save_tfw', lambda *args, **kwargs: None)
    monkeypatch.setattr(svc, 'save_prj', lambda *args, **kwargs: None)
    monkeypatch.setattr(svc, 'save_analysis_metadata', lambda cfg, out_dir, stats: None)
    monkeypatch.setattr(svc, 'generate_analysis_report_from_stats', lambda *args, **kwargs: {})

    saved_rasters = {}

    def _fake_save_float32_geotiff_for_dji(
        arr,
        transform,
        crs,
        output_path,
        **_kwargs,
    ):
        saved_rasters[str(output_path)] = np.asarray(arr, dtype=np.float32).copy()
        tmp_path.joinpath(output_path.split('\\')[-1].split('/')[-1]).write_bytes(b'tif')

    monkeypatch.setattr(svc, 'save_float32_geotiff_for_dji', _fake_save_float32_geotiff_for_dji)

    def _fake_write_machine_geotiff(
        output_path,
        arr,
        transform,
        crs,
        **_kwargs,
    ):
        saved_rasters[str(output_path)] = np.asarray(arr, dtype=np.float32).copy()
        tmp_path.joinpath(output_path.split('\\')[-1].split('/')[-1]).write_bytes(b'tif')
        return str(output_path)

    monkeypatch.setattr(svc, 'write_machine_geotiff', _fake_write_machine_geotiff)
    monkeypatch.setattr(svc, 'validate_machine_geotiff', lambda *_args, **_kwargs: {})
    monkeypatch.setattr(svc, 'build_dji_rx_package', lambda *_args, **_kwargs: {})

    def _fake_execution_stats(path, **kwargs):
        values = saved_rasters[str(path)]
        valid = np.isfinite(values) & (values != np.float32(-9999.0))
        valid_values = values[valid]
        is_dji = str(path).endswith('_dji.tif')
        lower = float(kwargs.get('lower_bound', -np.inf))
        upper = float(kwargs.get('upper_bound', np.inf))
        return {
            'path': str(path),
            'raster_role': (
                'MACHINE_EXECUTION_RASTER'
                if is_dji
                else 'INTERNAL_ANALYSIS_RASTER'
            ),
            'resampling': 'nearest',
            'nodata': -9999.0,
            'dtype': 'float32',
            'nonfinite_pixel_count': 0,
            'dose_unit': (
                'kg_product_per_mu' if is_dji else 'kg_product_per_ha'
            ),
            'unit': 'kg/mu' if is_dji else 'kg product/ha',
            'fertilizer_quantity_type': 'product',
            'source_internal_unit': 'kg_product_per_ha',
            'unit_conversion': (
                'kg_ha_div_15_to_kg_mu' if is_dji else 'identity'
            ),
            'within_execution_bounds': bool(
                float(np.min(valid_values)) >= lower - 1e-5
                and float(np.max(valid_values)) <= upper + 1e-5
            ),
            'min': float(np.min(valid_values)),
            'mean': float(np.mean(valid_values)),
            'max': float(np.max(valid_values)),
            'valid_count': int(valid_values.size),
            'nodata_count': int(values.size - valid_values.size),
            'unique_valid_values': [
                float(value) for value in np.unique(valid_values)
            ],
            'unique_values_truncated': False,
        }

    monkeypatch.setattr(
        svc,
        'read_machine_execution_raster_stats',
        _fake_execution_stats,
    )

    class _DummyDataset:
        crs = CRS.from_epsg(4326)
        transform = from_origin(115.0, 30.0, 0.0001, 0.0001)
        bounds = (115.0, 29.9996, 115.0004, 30.0)

        def __init__(self, path):
            self._values = saved_rasters.get(
                str(path), np.ones((4, 4), dtype=np.float32)
            )
            self.shape = self._values.shape

        def read(self, index):
            assert index == 1
            return self._values.copy()

        def xy(self, rows, cols, offset='center'):
            return xy(self.transform, rows, cols, offset=offset)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(
        svc.rasterio,
        'open',
        lambda path, *args, **kwargs: _DummyDataset(path),
    )
    monkeypatch.setattr(svc.os.path, 'exists', lambda path: True)
    monkeypatch.setattr(svc.os.path, 'getsize', lambda path: 1)

    result = svc.generate_prescription('dummy_input.tif', output_root=str(tmp_path), skip_classification=True)

    output_names = {item['name'] for item in result['outputs']}
    assert 'rice_fertilizer_prescription_tif' in output_names
    assert 'fertilizer_overlay_png' in output_names
    assert 'fertilizer_thematic_png' not in output_names
    assert result['stats']['preview_png_rel'] == ''
    assert result['stats']['total_area_ha'] == 0.0
    assert result['stats']['prescription_min'] is not None
    assert result['stats']['prescription_max'] is not None
    assert result['stats']['bounds'] == [[29.9996, 115.0], [30.0, 115.0004]]
    assert result['stats']['scientific_validation_status'] == 'UNVERIFIED'
    assert result['stats']['scientific_unit_status'] == 'UNVERIFIED'
    assert result['stats']['diagnostic_trust_level'] == 'UNVERIFIED'
    assert result['stats']['unverified_diagnostics'] == svc.UNVERIFIED_N_DIAGNOSTIC_STATUS
    assert result['stats']['unverified_diagnostics']['values_available'] is False
    assert result['stats']['unverified_diagnostics']['artifacts_available'] is False
    assert not output_names.intersection({
        'agb_tif', 'pnc_tif', 'nni_tif', 'cluster_labels_tif',
        'agb_visualization_png', 'pnc_visualization_png',
        'nni_visualization_png', 'cluster_visualization_png',
    })
