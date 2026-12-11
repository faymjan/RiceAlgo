import numpy as np
import pytest
import rasterio
from affine import Affine
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin
from shapely.geometry import box

import geopandas as gpd

import prescription_service


def _write_rgba(path):
    profile = {
        'driver': 'GTiff',
        'height': 10,
        'width': 10,
        'count': 4,
        'dtype': 'uint8',
        'crs': 'EPSG:32650',
        'transform': from_origin(500000, 3700010, 1, 1),
    }
    rgb = np.full((10, 10), 100, dtype=np.uint8)
    alpha = np.zeros((10, 10), dtype=np.uint8)
    alpha[:, :5] = 255
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(rgb, 1)
        dst.write(rgb, 2)
        dst.write(rgb, 3)
        dst.write(alpha, 4)
        dst.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha)


def test_projected_grid_area_uses_crs_units():
    transform = Affine(0.5, 0, 500000, 0, -0.5, 3700000)
    assert prescription_service._grid_footprint_area_m2(10, 20, transform, 'EPSG:32650') == pytest.approx(50.0)


def test_geographic_grid_area_uses_geodesic_measurement():
    transform = Affine(0.00001, 0, 119.88, 0, -0.00001, 33.09)
    area_m2 = prescription_service._grid_footprint_area_m2(100, 100, transform, 'EPSG:4326')
    assert 9000.0 < area_m2 < 11000.0


def test_source_area_without_aoi_uses_alpha_validity(tmp_path):
    tif_path = tmp_path / 'rgba.tif'
    _write_rgba(tif_path)

    context = prescription_service._source_area_context(str(tif_path))

    assert context['raster_footprint_area_ha'] == pytest.approx(0.01)
    assert context['raster_valid_pixel_area_ha'] == pytest.approx(0.005)
    assert context['source_valid_mask_basis'] == 'ALPHA_NONZERO'
    assert context['submitted_aoi'] is False
    assert context['requested_aoi_area_ha'] is None
    assert context['aoi_raster_intersection_area_ha'] is None
    assert context['aoi_measurement_status'] == 'NOT_SUBMITTED'


def test_source_area_with_aoi_measures_aoi_and_intersection(tmp_path):
    tif_path = tmp_path / 'rgba.tif'
    aoi_path = tmp_path / 'aoi.geojson'
    _write_rgba(tif_path)
    gpd.GeoDataFrame({'id': [1]}, geometry=[box(500000, 3700000, 500005, 3700010)], crs='EPSG:32650').to_file(aoi_path, driver='GeoJSON')

    context = prescription_service._source_area_context(str(tif_path), str(aoi_path))

    assert context['submitted_aoi'] is True
    assert context['requested_aoi_area_ha'] == pytest.approx(0.005)
    assert context['aoi_raster_intersection_area_ha'] == pytest.approx(0.005)
    assert context['aoi_measurement_status'] == 'MEASURED'


def test_source_area_uses_nodata_mask_when_alpha_is_absent(tmp_path):
    tif_path = tmp_path / 'nodata.tif'
    profile = {
        'driver': 'GTiff',
        'height': 5,
        'width': 5,
        'count': 1,
        'dtype': 'uint8',
        'nodata': 0,
        'crs': 'EPSG:32650',
        'transform': from_origin(500000, 3700005, 1, 1),
    }
    data = np.zeros((5, 5), dtype=np.uint8)
    data[:3, :3] = 1
    with rasterio.open(tif_path, 'w', **profile) as dst:
        dst.write(data, 1)

    context = prescription_service._source_area_context(str(tif_path))

    assert context['raster_footprint_area_ha'] == pytest.approx(0.0025)
    assert context['raster_valid_pixel_area_ha'] == pytest.approx(0.0009)
    assert context['source_valid_mask_basis'] == 'DATASET_MASK_OR_NODATA'


def test_fertilizer_plan_exposes_product_rate_and_read_only_mu_conversion():
    plan = prescription_service._build_plan([674.989], [(0, 10)], 'urea', {'0': 100.0})
    zone = plan['zone_1']

    assert zone['amount'] == pytest.approx(674.989 / 15.0)
    assert zone['rate_basis'] == 'fertilizer_product_mass_per_area'
    assert zone['nutrient_or_product'] == 'PRODUCT'
    assert zone['unit'] == 'kg/mu'
    assert zone['amount_kg_per_mu'] == pytest.approx(674.989 / 15.0)
    assert zone['amount_kg_per_ha'] == pytest.approx(674.989)
    assert zone['amount_kg_per_ha_deprecated'] is True
    assert zone['conversion_source'] == 'kg_per_mu = kg_per_ha / 15.0'
