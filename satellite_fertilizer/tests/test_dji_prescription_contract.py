import os
import zipfile

import numpy as np
import pytest
import rasterio
from rasterio.transform import Affine, array_bounds, from_origin, xy
from rasterio.warp import transform as warp_points, transform_bounds

from dji_prescription_contract import (
    DJI_PACKAGE_ROOT,
    MACHINE_TIFF_NODATA,
    PrescriptionContractError,
    build_dji_rx_package,
    jin_per_mu_to_kg_per_mu,
    kg_per_ha_to_kg_per_mu,
    kg_per_mu_to_kg_per_ha,
    normalize_prescription_rate,
    validate_dji_rx_package,
    validate_machine_geotiff,
    write_machine_geotiff,
)
from prescription_service import generate_prescription_service


def _valid_centroid(dataset, array):
    rows, cols = np.where(array != np.float32(MACHINE_TIFF_NODATA))
    xs, ys = xy(dataset.transform, rows, cols, offset='center')
    return float(np.mean(xs)), float(np.mean(ys))


def test_unit_contract_and_historical_sanity_values():
    assert kg_per_ha_to_kg_per_mu(15.0) == pytest.approx(1.0)
    assert kg_per_mu_to_kg_per_ha(1.0) == pytest.approx(15.0)
    assert jin_per_mu_to_kg_per_mu(2.0) == pytest.approx(1.0)
    assert kg_per_ha_to_kg_per_mu(674.9890) == pytest.approx(44.9992666667)
    assert [kg_per_ha_to_kg_per_mu(value) for value in (130.610167, 201.762369, 272.914571)] == pytest.approx(
        [8.7073444667, 13.4508246, 18.1943047333]
    )


def test_satellite_already_kg_per_mu_is_unchanged_and_not_double_converted():
    source = np.array([[10.0, MACHINE_TIFF_NODATA]], dtype=np.float32)
    normalized = normalize_prescription_rate(
        source,
        source_unit='kg/mu',
        source_nodata=MACHINE_TIFF_NODATA,
    )
    assert normalized[0, 0] == pytest.approx(10.0)
    assert normalized[0, 1] == pytest.approx(MACHINE_TIFF_NODATA)


def test_same_crs_resize_preserves_bounds_centroid_mask_and_machine_values(tmp_path):
    transform = from_origin(500000.0, 3500000.0, 1.0, 1.0)
    source = np.full((100, 100), np.float32(MACHINE_TIFF_NODATA), dtype=np.float32)
    source[20:80, 30:70] = np.float32(12.5)
    output = tmp_path / 'machine_same_crs.tif'

    write_machine_geotiff(
        str(output),
        source,
        transform,
        'EPSG:32650',
        target_crs='EPSG:32650',
        max_pixels=2500,
    )

    stats = validate_machine_geotiff(str(output))
    assert stats['dtype'] == 'float32'
    assert stats['bands'] == 1
    assert stats['nodata'] == pytest.approx(MACHINE_TIFF_NODATA)
    assert stats['min_rate_kg_per_mu'] == pytest.approx(12.5)
    with rasterio.open(output) as dataset:
        array = dataset.read(1)
        assert dataset.shape == (50, 50)
        assert tuple(dataset.bounds) == pytest.approx(array_bounds(100, 100, transform), abs=1e-9)
        assert np.all(np.isfinite(array))
        assert set(np.unique(array)).issubset({np.float32(MACHINE_TIFF_NODATA), np.float32(12.5)})
        actual_center = _valid_centroid(dataset, array)
        expected_center = (500050.0, 3499950.0)
        assert actual_center == pytest.approx(expected_center, abs=2.1)


def test_default_machine_export_preserves_full_resolution_above_historical_pixel_cap(tmp_path):
    source = np.full((1001, 1000), np.float32(12.5), dtype=np.float32)
    transform = from_origin(500000.0, 3500000.0, 0.1, 0.1)
    output = tmp_path / 'machine_full_resolution.tif'

    write_machine_geotiff(str(output), source, transform, 'EPSG:32650')

    with rasterio.open(output) as dataset:
        assert dataset.shape == source.shape
        assert dataset.transform == transform
        assert tuple(dataset.bounds) == pytest.approx(array_bounds(*source.shape, transform), abs=1e-9)


def test_true_reprojection_is_not_crs_metadata_relabel_and_has_no_systematic_offset(tmp_path):
    transform = from_origin(500000.0, 3500000.0, 2.0, 2.0)
    source = np.full((100, 100), np.float32(MACHINE_TIFF_NODATA), dtype=np.float32)
    source[25:75, 25:75] = np.float32(9.25)
    output = tmp_path / 'machine_reprojected.tif'

    write_machine_geotiff(
        str(output),
        source,
        transform,
        'EPSG:32650',
        target_crs='EPSG:4326',
        max_pixels=None,
    )

    expected_bounds = transform_bounds(
        'EPSG:32650',
        'EPSG:4326',
        *array_bounds(100, 100, transform),
        densify_pts=21,
    )
    source_center_x, source_center_y = 500100.0, 3499900.0
    expected_x, expected_y = warp_points(
        'EPSG:32650', 'EPSG:4326', [source_center_x], [source_center_y]
    )
    with rasterio.open(output) as dataset:
        array = dataset.read(1)
        assert dataset.crs == rasterio.crs.CRS.from_epsg(4326)
        assert dataset.transform.c != pytest.approx(transform.c)
        x_tol = abs(dataset.transform.a) * 2.1
        y_tol = abs(dataset.transform.e) * 2.1
        assert dataset.bounds.left == pytest.approx(expected_bounds[0], abs=x_tol)
        assert dataset.bounds.bottom == pytest.approx(expected_bounds[1], abs=y_tol)
        assert dataset.bounds.right == pytest.approx(expected_bounds[2], abs=x_tol)
        assert dataset.bounds.top == pytest.approx(expected_bounds[3], abs=y_tol)
        actual_x, actual_y = _valid_centroid(dataset, array)
        assert actual_x == pytest.approx(expected_x[0], abs=x_tol)
        assert actual_y == pytest.approx(expected_y[0], abs=y_tol)


def test_dji_rx_package_layout_and_fail_closed_validation(tmp_path):
    transform = from_origin(500000.0, 3500000.0, 2.0, 2.0)
    source = np.full((20, 20), np.float32(MACHINE_TIFF_NODATA), dtype=np.float32)
    source[2:18, 2:18] = np.float32(11.0)
    tif_path = tmp_path / 'safe_machine.tif'
    zip_path = tmp_path / 'machine.zip'
    write_machine_geotiff(str(tif_path), source, transform, 'EPSG:32650')
    build_dji_rx_package(str(tif_path), str(zip_path), package_basename='field_rx')

    package_stats = validate_dji_rx_package(str(zip_path))
    assert package_stats['unit'] == 'kg/mu'
    with zipfile.ZipFile(zip_path) as archive:
        assert set(archive.namelist()) == {
            f'{DJI_PACKAGE_ROOT}/field_rx.tif',
            f'{DJI_PACKAGE_ROOT}/field_rx.tfw',
            f'{DJI_PACKAGE_ROOT}/field_rx.prj',
        }

    malicious = tmp_path / 'malicious.zip'
    with zipfile.ZipFile(malicious, 'w') as archive:
        archive.writestr('../escape.tif', b'not-a-tiff')
    with pytest.raises(PrescriptionContractError, match='unsafe ZIP member'):
        validate_dji_rx_package(str(malicious))

    with rasterio.open(tif_path, 'r+') as dataset:
        dataset.update_tags(UNIT='kg/ha')
    with pytest.raises(PrescriptionContractError, match='UNIT'):
        validate_machine_geotiff(str(tif_path))


def test_machine_export_rejects_negative_product_rate(tmp_path):
    output = tmp_path / 'negative.tif'
    with pytest.raises(PrescriptionContractError, match='negative'):
        write_machine_geotiff(
            str(output),
            np.array([[1.0, -0.1]], dtype=np.float32),
            from_origin(500000.0, 3500000.0, 1.0, 1.0),
            'EPSG:32650',
        )
    assert not os.path.exists(output)


@pytest.mark.parametrize(('crs', 'transform', 'expected'), [
    (None, from_origin(500000.0, 3500000.0, 1.0, 1.0), 'crs'),
    ('EPSG:32650', Affine.identity(), 'transform'),
])
def test_machine_validation_rejects_missing_georeference(tmp_path, crs, transform, expected):
    output = tmp_path / f'missing_{expected}.tif'
    with rasterio.open(
        output,
        'w',
        driver='GTiff',
        width=2,
        height=2,
        count=1,
        dtype='float32',
        nodata=MACHINE_TIFF_NODATA,
        crs=crs,
        transform=transform,
    ) as dataset:
        dataset.write(np.full((2, 2), 10.0, dtype=np.float32), 1)
        dataset.update_tags(UNIT='kg/mu', RATE_SEMANTICS='fertilizer_product', NORMALIZED='false')
    with pytest.raises(PrescriptionContractError, match=expected):
        validate_machine_geotiff(str(output), require_sidecars=False)


def test_satellite_service_preserves_native_kg_mu_and_builds_dji_rx_package(tmp_path):
    input_path = tmp_path / 'satellite_contract_input.tif'
    output_path = tmp_path / 'satellite_contract_rx.tif'
    rows, cols = np.indices((32, 32))
    red = (900 + rows * 3).astype(np.uint16)
    rededge = (1100 + cols * 5).astype(np.uint16)
    nir = (2100 + rows * 4 + cols * 2).astype(np.uint16)
    with rasterio.open(
        input_path,
        'w',
        driver='GTiff',
        width=32,
        height=32,
        count=3,
        dtype='uint16',
        crs='EPSG:32650',
        transform=from_origin(500000.0, 3500000.0, 10.0, 10.0),
    ) as dataset:
        dataset.write(red, 1)
        dataset.write(rededge, 2)
        dataset.write(nir, 3)

    result = generate_prescription_service(
        str(input_path),
        str(output_path),
        dat=55,
        crop_type='rice',
        product_dose_kg_mu=10.0,
        output_mode='quantitative',
        band_mapping={'red': 1, 'rededge': 2, 'nir': 3},
    )

    assert result['mode'] == 'quantitative'
    assert result['prescription_semantics']['unit_conversion'] == 'identity'
    tif_stats = validate_machine_geotiff(str(output_path))
    package_stats = validate_dji_rx_package(result['prescription_zip_path'])
    assert tif_stats['unit'] == 'kg/mu'
    assert tif_stats['mean_rate_kg_per_mu'] == pytest.approx(10.0, rel=0.02)
    assert tif_stats['mean_rate_kg_per_mu'] != pytest.approx(10.0 / 15.0, rel=0.02)
    assert package_stats['tif_member'].startswith('DJI/RX/')
