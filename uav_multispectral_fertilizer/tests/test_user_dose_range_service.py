import json
import os
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.warp import transform_bounds

from prescription_service import generate_prescription
from tests.real_data import REAL_MULTISPECTRAL_TIF, has_real_multispectral_tif


USER_MIN_JIN_MU = 16.2
USER_MAX_JIN_MU = 19.5
USER_MIN_KG_HA = 121.5
USER_MAX_KG_HA = 146.25
USER_MIN_KG_MU = 8.1
USER_MAX_KG_MU = 9.75
NODATA = -9999.0


def _load_metadata(result):
    with Path(result['metadata']).open('r', encoding='utf-8') as stream:
        return json.load(stream)


@pytest.fixture(scope='module')
def user_range_service_ab(tmp_path_factory):
    if not has_real_multispectral_tif():
        pytest.skip('SKIP_REASON=canonical real multispectral asset missing')

    output_root = tmp_path_factory.mktemp('user_dose_range_service')
    common = {
        'multi_band_path': str(REAL_MULTISPECTRAL_TIF),
        'fertilizer_type': 'urea',
        'Ns': 70.0,
        'DAT': 55,
        'levels': 3,
        'band_order': 'R,G,RE,NIR',
    }

    # This is an execution-level regression, so an ambient FAST_MODE must not
    # silently replace the real multispectral pipeline with its placeholder.
    previous_fast_mode = os.environ.pop('FAST_MODE', None)
    try:
        auto_result = generate_prescription(
            output_root=str(output_root / 'auto'),
            **common,
        )
        user_result = generate_prescription(
            output_root=str(output_root / 'user'),
            dose_control_mode='USER_RANGE',
            dose_min_jin_mu=USER_MIN_JIN_MU,
            dose_max_jin_mu=USER_MAX_JIN_MU,
            **common,
        )
    finally:
        if previous_fast_mode is not None:
            os.environ['FAST_MODE'] = previous_fast_mode

    return {
        'auto_result': auto_result,
        'user_result': user_result,
        'auto_metadata': _load_metadata(auto_result),
        'user_metadata': _load_metadata(user_result),
    }


def test_auto_stage_default_metadata_and_user_range_keep_same_zone_map(
    user_range_service_ab,
):
    auto_control = user_range_service_ab['auto_metadata']['dose_control']
    user_control = user_range_service_ab['user_metadata']['dose_control']

    assert auto_control['mode'] == 'AUTO'
    assert auto_control['requested'] is None
    assert auto_control['mapping']['method'] == 'AUTO_STAGE_IDENTITY'

    assert user_control['mode'] == 'USER_RANGE'
    assert user_control['mapping']['method'] == 'MONOTONIC_AUTO_RANGE_TO_USER_RANGE'
    assert user_control['zone_map_signature_sha256'] == auto_control[
        'zone_map_signature_sha256'
    ]
    assert len(user_control['zone_map_signature_sha256']) == 64


def test_user_range_units_bounds_and_quantized_mean_conservation(
    user_range_service_ab,
):
    metadata = user_range_service_ab['user_metadata']
    control = metadata['dose_control']
    requested = control['requested']
    continuous = control['controlled_continuous']['kg_ha']
    actual = control['actual_execution']
    conservation = control['mean_conservation']

    assert metadata['auto_stage_execution_lower_kg_ha'] == pytest.approx(
        metadata['baseline_product_kg_ha'] * 0.85
    )
    assert metadata['auto_stage_execution_upper_kg_ha'] == pytest.approx(
        metadata['baseline_product_kg_ha'] * 1.15
    )
    assert metadata['execution_lower_kg_ha'] == pytest.approx(USER_MIN_KG_HA)
    assert metadata['execution_upper_kg_ha'] == pytest.approx(USER_MAX_KG_HA)
    continuous_layer_conservation = metadata['continuous_prescription'][
        'conservation'
    ]
    assert continuous_layer_conservation['policy'] == (
        'USER_RANGE_MONOTONIC_MAPPING'
    )
    assert continuous_layer_conservation['baseline_restore_applied'] is False

    assert requested['min_jin_mu'] == pytest.approx(USER_MIN_JIN_MU)
    assert requested['max_jin_mu'] == pytest.approx(USER_MAX_JIN_MU)
    assert requested['min_kg_mu'] == pytest.approx(USER_MIN_JIN_MU * 0.5)
    assert requested['max_kg_mu'] == pytest.approx(USER_MAX_JIN_MU * 0.5)
    assert requested['min_kg_ha'] == pytest.approx(USER_MIN_KG_HA)
    assert requested['max_kg_ha'] == pytest.approx(USER_MAX_KG_HA)

    assert continuous['min'] >= USER_MIN_KG_HA - 1e-5
    assert continuous['max'] <= USER_MAX_KG_HA + 1e-5
    assert actual['min_kg_ha'] >= USER_MIN_KG_HA - 1e-5
    assert actual['max_kg_ha'] <= USER_MAX_KG_HA + 1e-5
    assert len(actual['level_rates_kg_ha']) == 3
    assert all(
        USER_MIN_KG_HA - 1e-5 <= rate <= USER_MAX_KG_HA + 1e-5
        for rate in actual['level_rates_kg_ha']
    )

    assert conservation['continuous_mean_kg_ha'] == pytest.approx(
        continuous['mean']
    )
    assert conservation['quantized_mean_kg_ha'] == pytest.approx(
        continuous['mean'], abs=1e-4
    )
    assert abs(conservation['absolute_error_kg_ha']) <= 1e-4
    assert control['guard_applied'] is False

    # USER_RANGE owns the mean. Its maximum is below the AUTO urea baseline,
    # therefore no later baseline restoration is allowed.
    assert continuous['mean'] < metadata['baseline_product_kg_ha']
    assert actual['mean_kg_ha'] < metadata['baseline_product_kg_ha']


def test_user_range_machine_tiff_has_only_bounded_execution_doses_and_nodata(
    user_range_service_ab,
):
    result = user_range_service_ab['user_result']
    metadata = user_range_service_ab['user_metadata']

    with rasterio.open(result['fertilizer_f_tif']) as internal:
        internal_values = internal.read(1)
        assert internal.nodata == pytest.approx(NODATA)
        assert internal.tags().get('raster_role') == 'INTERNAL_ANALYSIS_RASTER'
        assert internal.tags().get('unit') == 'kg product/ha'
        assert internal.tags().get('resampling') == 'nearest'
        internal_valid = np.isfinite(internal_values) & (
            internal_values != internal.nodata
        )
        valid_values = internal_values[internal_valid]

    assert valid_values.size > 0
    assert float(np.min(valid_values)) >= USER_MIN_KG_HA - 1e-5
    assert float(np.max(valid_values)) <= USER_MAX_KG_HA + 1e-5
    unique_valid = np.unique(valid_values)
    assert 1 <= unique_valid.size <= 3
    assert not np.any(np.isclose(valid_values, 0.350525, atol=1e-5))
    assert not np.any((valid_values > 0.0) & (valid_values < USER_MIN_KG_HA - 1e-5))

    with rasterio.open(result['dji_machine_tif']) as dji:
        dji_values = dji.read(1)
        dji_tags = dji.tags()
        dji_valid = np.isfinite(dji_values) & (dji_values != dji.nodata)
        assert dji.nodata == pytest.approx(NODATA)
        assert dji_tags.get('raster_role') == 'MACHINE_EXECUTION_RASTER'
        assert dji_tags.get('resampling') == 'nearest'
        assert dji_tags.get('dose_unit') == 'kg_product_per_mu'
        assert dji_tags.get('unit') == 'kg/mu'
        assert dji_tags.get('fertilizer_quantity_type') == 'product'
        assert dji_tags.get('source_internal_unit') == 'kg_product_per_ha'
        assert dji_tags.get('unit_conversion') == 'kg_ha_div_15_to_kg_mu'

    dji_valid_values = dji_values[dji_valid]
    assert float(np.min(dji_valid_values)) >= USER_MIN_KG_MU - 1e-5
    assert float(np.max(dji_valid_values)) <= USER_MAX_KG_MU + 1e-5
    dji_unique = np.unique(dji_valid_values)
    assert dji_unique.size == unique_valid.size
    assert np.allclose(dji_unique, np.unique(unique_valid / 15.0), rtol=1e-6, atol=1e-5)

    machine = metadata['prescription_layers']['final_machine_tiff']
    assert machine['nodata'] == pytest.approx(NODATA)
    assert machine['resampling'] == 'nearest'
    assert machine['within_execution_bounds'] is True
    assert machine['dose_values_match_quantized_rates'] is True
    assert machine['below_lower_bound_count'] == 0
    assert machine['above_upper_bound_count'] == 0
    assert machine['unique_valid_count'] == dji_unique.size
    assert machine['unit'] == 'kg/mu'
    assert machine['pixelwise_divide_by_15_verified'] is True
    assert metadata['execution_units'] == {
        'internal': 'kg_product_per_ha',
        'ui': 'kg_product_per_mu',
        'legacy_ui_input': 'jin_product_per_mu',
        'dji_machine': 'kg_product_per_mu',
    }


def test_auto_and_user_machine_rasters_have_identical_georeference(
    user_range_service_ab,
):
    auto_path = user_range_service_ab['auto_result']['fertilizer_f_tif']
    user_path = user_range_service_ab['user_result']['fertilizer_f_tif']

    with rasterio.open(auto_path) as auto, rasterio.open(user_path) as user:
        assert user.shape == auto.shape
        assert user.crs == auto.crs
        assert user.transform == auto.transform
        assert tuple(user.bounds) == pytest.approx(tuple(auto.bounds), abs=1e-12)

    for result_key in ('auto_result', 'user_result'):
        result = user_range_service_ab[result_key]
        with rasterio.open(result['fertilizer_f_tif']) as internal, rasterio.open(
            result['dji_machine_tif']
        ) as dji:
            assert dji.crs == rasterio.crs.CRS.from_epsg(4326)
            expected_bounds = transform_bounds(
                internal.crs,
                dji.crs,
                *internal.bounds,
                densify_pts=21,
            )
            tolerance = max(abs(dji.transform.a), abs(dji.transform.e)) * 2.1
            assert tuple(dji.bounds) == pytest.approx(expected_bounds, abs=tolerance)

    with rasterio.open(user_range_service_ab['auto_result']['dji_machine_tif']) as auto_dji, rasterio.open(
        user_range_service_ab['user_result']['dji_machine_tif']
    ) as user_dji:
        assert user_dji.shape == auto_dji.shape
        assert user_dji.crs == auto_dji.crs
        assert user_dji.transform == auto_dji.transform
        assert tuple(user_dji.bounds) == pytest.approx(tuple(auto_dji.bounds), abs=1e-12)
