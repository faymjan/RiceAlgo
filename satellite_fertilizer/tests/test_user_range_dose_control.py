import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from dose_control import (
    DOSE_CONTROL_AUTO,
    DoseControlValidationError,
    apply_final_rate_mapping,
    resolve_dose_control_request,
)


def test_auto_is_identity_and_user_range_is_monotonic():
    source = np.array([[7.0, 9.0, 11.0, np.nan]], dtype=np.float32)
    valid = np.isfinite(source)
    auto, auto_trace = apply_final_rate_mapping(
        source, valid, resolve_dose_control_request('AUTO')
    )
    np.testing.assert_array_equal(auto, source)
    assert auto_trace['mode'] == DOSE_CONTROL_AUTO

    user, trace = apply_final_rate_mapping(
        source,
        valid,
        resolve_dose_control_request(
            'USER_RANGE', min_rate_kg_per_mu=8, max_rate_kg_per_mu=12
        ),
    )
    assert user[0, :3].tolist() == pytest.approx([8.0, 10.0, 12.0])
    assert np.isnan(user[0, 3])
    assert trace['zone_map_preserved'] is True
    assert trace['spatial_order_preserved'] is True


def test_min_equals_max_and_degenerate_source_are_supported():
    source = np.array([[7.0, 9.0, 11.0]], dtype=np.float32)
    valid = np.ones_like(source, dtype=bool)
    fixed, trace = apply_final_rate_mapping(
        source,
        valid,
        resolve_dose_control_request(
            'USER_RANGE', min_rate_kg_per_mu=9, max_rate_kg_per_mu=9
        ),
    )
    assert fixed[valid] == pytest.approx([9, 9, 9])
    assert trace['mapping']['requested_constant'] is True

    degenerate, trace = apply_final_rate_mapping(
        np.full_like(source, 10),
        valid,
        resolve_dose_control_request(
            'USER_RANGE', min_rate_kg_per_mu=8, max_rate_kg_per_mu=12
        ),
    )
    assert degenerate[valid] == pytest.approx([10, 10, 10])
    assert trace['mapping']['mapping_degenerate'] is True


def test_legacy_jin_is_converted_once_and_conflict_rejected():
    request = resolve_dose_control_request(
        'USER_RANGE', min_rate_jin_per_mu=16, max_rate_jin_per_mu=24
    )
    assert request['requested']['min_rate_kg_per_mu'] == pytest.approx(8)
    assert request['requested']['max_rate_kg_per_mu'] == pytest.approx(12)
    with pytest.raises(DoseControlValidationError, match='输入冲突'):
        resolve_dose_control_request(
            'USER_RANGE',
            min_rate_kg_per_mu=8,
            max_rate_kg_per_mu=12,
            min_rate_jin_per_mu=20,
            max_rate_jin_per_mu=24,
        )


@pytest.mark.parametrize('minimum,maximum', [(None, 12), (8, None), (-1, 2), (3, 2), (np.nan, 2), (1, np.inf), ('x', 2)])
def test_invalid_range_fails_closed(minimum, maximum):
    with pytest.raises(DoseControlValidationError):
        resolve_dose_control_request(
            'USER_RANGE', min_rate_kg_per_mu=minimum, max_rate_kg_per_mu=maximum
        )


def _write_small_satellite_fixture(path):
    profile = {
        'driver': 'GTiff', 'height': 6, 'width': 6, 'count': 3,
        'dtype': 'float32', 'crs': 'EPSG:4326',
        'transform': from_origin(120.0, 31.0, 0.0001, 0.0001),
    }
    with rasterio.open(path, 'w', **profile) as dst:
        for band, value, name in ((1, 0.15, 'red'), (2, 0.20, 'rededge'), (3, 0.50, 'nir')):
            dst.write(np.full((6, 6), value, dtype=np.float32), band)
            dst.set_band_description(band, name)


def _full_fixture_aoi():
    return {
        'type': 'Polygon',
        'coordinates': [[
            [120.0, 30.9994], [120.0006, 30.9994], [120.0006, 31.0],
            [120.0, 31.0], [120.0, 30.9994],
        ]],
    }


def test_engine_user_range_runs_after_science_and_recalculates_total(monkeypatch, tmp_path):
    import rx_service

    tif_path = tmp_path / 'small_satellite.tif'
    _write_small_satellite_fixture(tif_path)
    zone_map = np.tile(np.array([1, 1, 2, 2, 3, 3], dtype=np.uint8), (6, 1))
    auto_rates = np.choose(zone_map - 1, [7.0, 9.0, 11.0]).astype(np.float32)
    valid = np.ones((6, 6), dtype=bool)

    def _fake_core(**_kwargs):
        return {
            'rx_continuous_mu': auto_rates.copy(),
            'rx_execution_quantized_mu': auto_rates.copy(),
            'rx_ha': auto_rates * 15.0,
            'n_ha': auto_rates * 15.0 * 0.46,
            'n_target_kg_ha': 62.1,
            'base_product_kg_mu': 9.0,
            'zone_map': zone_map.copy(),
            'valid_mask': valid.copy(),
            'allow_quant': True,
            'conservation_error': 0.0,
            'conservation_final_mean_kg_mu': 9.0,
            'stage_enhance_details': {},
            'diagnostics': {
                'execution_policy': {
                    'zone_count': 3,
                    'zone_ratio_thresholds': [0.9, 1.1],
                    'zone_mean_rates': {'1': 7.0, '2': 9.0, '3': 11.0},
                }
            },
            'crop_strategy': 'rice',
            'primary_index': 'ndre',
            'primary_index_policy': {},
        }

    monkeypatch.setattr(rx_service.PrescriptionEngine, '_compute_rx_core', staticmethod(_fake_core))
    engine = rx_service.PrescriptionEngine(temp_dir=str(tmp_path))
    result = engine.process_and_generate_prescription(
        raw_tif_path=str(tif_path), output_prefix='user_range_small',
        crop_geojson=_full_fixture_aoi(), product_dose_kg_mu=9.0,
        dose_control_mode='USER_RANGE', min_rate_kg_per_mu=8.0,
        max_rate_kg_per_mu=12.0,
    )

    stats = result['statistics']
    assert stats['actual_min_rate_kg_per_mu'] == pytest.approx(8.0)
    assert stats['actual_mean_rate_kg_per_mu'] == pytest.approx(10.0)
    assert stats['actual_max_rate_kg_per_mu'] == pytest.approx(12.0)
    # Public totals and areas are each rounded to 0.01; compare within the
    # maximum display-rounding envelope while the engine computes from pixels.
    assert stats['total_fertilizer_kg'] == pytest.approx(
        stats['total_area_mu'] * stats['actual_mean_rate_kg_per_mu'], abs=0.03
    )
    assert result['execution_layer']['zone_pixel_counts'] == {'1': 12, '2': 12, '3': 12}
    assert list(result['execution_layer']['zone_rates'].values()) == pytest.approx([8, 10, 12])
    assert result['dose_control']['zone_map_preserved'] is True
    assert result['dose_control']['spatial_order_preserved'] is True
