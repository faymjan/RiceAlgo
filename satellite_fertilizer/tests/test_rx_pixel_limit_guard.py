import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from rx_service import PrescriptionEngine
from config import PrescriptionError


def _create_three_band_input(path: str, size: int = 64) -> None:
    profile = {
        'driver': 'GTiff',
        'height': size,
        'width': size,
        'count': 3,
        'dtype': 'float32',
        'crs': 'EPSG:4326',
        'transform': from_origin(120.0, 31.0, 0.0001, 0.0001),
    }
    red = np.full((size, size), 0.15, dtype=np.float32)
    rededge = np.full((size, size), 0.2, dtype=np.float32)
    nir = np.full((size, size), 0.5, dtype=np.float32)
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(red, 1)
        dst.write(rededge, 2)
        dst.write(nir, 3)
        dst.set_band_description(1, 'red')
        dst.set_band_description(2, 'rededge')
        dst.set_band_description(3, 'nir')


def _aoi_polygon() -> dict:
    return {
        'type': 'Polygon',
        'coordinates': [[
            [120.0, 30.9936],
            [120.0064, 30.9936],
            [120.0064, 31.0],
            [120.0, 31.0],
            [120.0, 30.9936],
        ]],
    }


def test_pixel_limit_default_warn_allows_processing(tmp_path, monkeypatch):
    monkeypatch.setenv('RX_MAX_PIXELS', '1000')
    monkeypatch.setenv('RX_PIXEL_LIMIT_STRATEGY', 'warn')

    in_tif = tmp_path / 'in_warn.tif'
    _create_three_band_input(str(in_tif), size=64)

    engine = PrescriptionEngine(temp_dir=str(tmp_path))
    result = engine.process_and_generate_prescription(
        raw_tif_path=str(in_tif),
        output_prefix='rx_warn',
        crop_geojson=_aoi_polygon(),
        dat=30,
        product_dose_kg_mu=15.0,
    )
    guard = ((result.get('diagnosis_layer') or {}).get('pixel_limit_guard') or {}).get('summary') or {}
    export_guard = (result.get('diagnosis_layer') or {}).get('export_guard') or {}
    assert guard.get('triggered') is True
    assert guard.get('strategy') == 'warn'
    assert export_guard.get('kind') == 'scalar'
    assert result.get('prescription_tif_path')


def test_pixel_limit_error_raises_tagged_value_error(tmp_path, monkeypatch):
    monkeypatch.setenv('RX_MAX_PIXELS', '1000')
    monkeypatch.setenv('RX_PIXEL_LIMIT_STRATEGY', 'error')

    in_tif = tmp_path / 'in_error.tif'
    _create_three_band_input(str(in_tif), size=64)

    engine = PrescriptionEngine(temp_dir=str(tmp_path))
    with pytest.raises(PrescriptionError, match='PIXEL_LIMIT_EXCEEDED'):
        engine.process_and_generate_prescription(
            raw_tif_path=str(in_tif),
            output_prefix='rx_error',
            crop_geojson=_aoi_polygon(),
            dat=30,
            product_dose_kg_mu=15.0,
        )


def test_pixel_limit_under_threshold_no_guard_trigger(tmp_path, monkeypatch):
    monkeypatch.setenv('RX_MAX_PIXELS', '20000000')
    monkeypatch.setenv('RX_PIXEL_LIMIT_STRATEGY', 'warn')

    in_tif = tmp_path / 'in_ok.tif'
    _create_three_band_input(str(in_tif), size=32)

    engine = PrescriptionEngine(temp_dir=str(tmp_path))
    result = engine.process_and_generate_prescription(
        raw_tif_path=str(in_tif),
        output_prefix='rx_ok',
        crop_geojson=_aoi_polygon(),
        dat=30,
        product_dose_kg_mu=15.0,
    )
    guard = ((result.get('diagnosis_layer') or {}).get('pixel_limit_guard') or {}).get('summary') or {}
    assert guard.get('triggered') is False
    assert int(guard.get('source_pixels') or 0) > 0
    execution_layer = result.get('execution_layer') or {}
    assert int(execution_layer.get('zone_count') or 0) >= 3
    assert isinstance(execution_layer.get('zone_pixel_counts') or {}, dict)
    assert isinstance(execution_layer.get('zone_rates') or {}, dict)
    assert isinstance(result.get('crop_calibration') or {}, dict)

