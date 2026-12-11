import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from file_utils import (
    read_machine_execution_raster_stats,
    save_float32_geotiff_for_dji,
)


def _read_tfw(path):
    return [float(value.strip()) for value in path.read_text(encoding='utf-8').splitlines()]


def test_machine_execution_raster_uses_nearest_and_explicit_nodata(tmp_path):
    low = np.float32(129.347826)
    normal = np.float32(152.173913)
    high = np.float32(175.0)
    nodata = np.float32(-9999.0)
    row = np.array(
        [nodata] * 4 + [low] * 4 + [normal] * 4 + [high] * 4,
        dtype=np.float32,
    )
    source = np.tile(row, (16, 1))
    output = tmp_path / 'rice_prescription_ms.tif'

    save_float32_geotiff_for_dji(
        source,
        from_origin(120.0, 34.0, 0.000005, 0.000005),
        'EPSG:4326',
        str(output),
        desired_gsd_m=2.0,
        machine_execution_raster=True,
    )

    with rasterio.open(output) as dataset:
        result = dataset.read(1)
        valid = result != dataset.nodata
        masked = dataset.read(1, masked=True)
        unique_valid = set(np.unique(result[valid]).tolist())
        assert dataset.nodata == pytest.approx(-9999.0)
        assert int(np.count_nonzero(result == dataset.nodata)) > 0
        assert bool(np.any(masked.mask))
        assert np.all(np.isfinite(masked.compressed()))
        assert dataset.tags().get('raster_role') == 'MACHINE_EXECUTION_RASTER'
        assert dataset.tags().get('resampling') == 'nearest'
        assert dataset.tags(1).get('unit') == 'kg product/ha'
        assert unique_valid.issubset({float(low), float(normal), float(high)})
        assert not np.any((result[valid] > 0.0) & (result[valid] < float(low)))
        assert not np.any(np.isclose(result[valid], 0.350525, atol=1e-5))
        assert not np.any(np.isclose(result[valid], 71.0, atol=1e-5))
        assert not np.any(np.isclose(result[valid], 142.0, atol=1e-5))

        # Georeference sidecars still describe the persisted TIFF transform.
        tfw = _read_tfw(output.with_suffix('.tfw'))
        transform = dataset.transform
        assert tfw[0] == pytest.approx(transform.a)
        assert tfw[3] == pytest.approx(transform.e)
        assert tfw[4] == pytest.approx(transform.c + transform.a / 2.0)
        assert tfw[5] == pytest.approx(transform.f + transform.e / 2.0)
        assert output.with_suffix('.prj').is_file()

    stats = read_machine_execution_raster_stats(
        str(output),
        lower_bound=float(low),
        upper_bound=float(high),
    )
    assert stats['nodata'] == pytest.approx(-9999.0)
    assert stats['nodata_count'] > 0
    assert stats['valid_count'] > 0
    assert stats['unique_valid_count'] == 3
    assert stats['unique_valid_values'] == pytest.approx(
        [float(low), float(normal), float(high)]
    )
    assert stats['within_execution_bounds'] is True
    assert stats['below_lower_bound_count'] == 0
    assert stats['above_upper_bound_count'] == 0


def test_visualization_raster_keeps_default_non_machine_contract(tmp_path):
    source = np.array(
        [[np.nan, 1.0, 2.0, 3.0], [np.nan, 1.0, 2.0, 3.0]],
        dtype=np.float32,
    )
    output = tmp_path / 'visualization.tif'

    save_float32_geotiff_for_dji(
        source,
        from_origin(120.0, 34.0, 0.000005, 0.000005),
        'EPSG:4326',
        str(output),
        desired_gsd_m=2.0,
        machine_execution_raster=False,
    )

    with rasterio.open(output) as dataset:
        assert dataset.nodata is None
        assert dataset.tags().get('raster_role') is None
        assert dataset.tags().get('resampling') is None
