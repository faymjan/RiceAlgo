import os
import zipfile

import pytest

from dji_prescription_contract import validate_dji_rx_package, validate_machine_geotiff
from prescription_service import generate_prescription


def test_fast_mode_emits_valid_kg_mu_dji_package(tmp_path, monkeypatch):
    monkeypatch.setenv('FAST_MODE', '1')
    result = generate_prescription('unused.tif', output_root=str(tmp_path))

    assert result['stats'].get('fast_mode') is True
    tif_stats = validate_machine_geotiff(result['dji_machine_tif'])
    package_stats = validate_dji_rx_package(result['dji_machine_zip'])
    assert tif_stats['unit'] == 'kg/mu'
    assert tif_stats['rate_semantics'] == 'fertilizer_product'
    assert tif_stats['mean_rate_kg_per_mu'] == pytest.approx(1.23 / 15.0)
    assert package_stats['tif_member'] == 'DJI/RX/rice_prescription_rgb.tif'
    with zipfile.ZipFile(result['dji_machine_zip']) as archive:
        assert set(archive.namelist()) == {
            'DJI/RX/rice_prescription_rgb.tif',
            'DJI/RX/rice_prescription_rgb.tfw',
            'DJI/RX/rice_prescription_rgb.prj',
        }
    task_name = os.path.basename(result['output_dir'])
    assert result['zip_bundles']['prescription_machine'].endswith('/' + task_name)


def test_fast_mode_user_range_changes_only_final_machine_dose(tmp_path, monkeypatch):
    monkeypatch.setenv('FAST_MODE', '1')
    result = generate_prescription(
        'unused.tif',
        output_root=str(tmp_path),
        dose_control_mode='USER_RANGE',
        min_rate_kg_per_mu=8.0,
        max_rate_kg_per_mu=12.0,
    )

    stats = result['stats']
    tif_stats = validate_machine_geotiff(result['dji_machine_tif'])
    assert stats['dose_control_mode'] == 'USER_RANGE'
    assert stats['requested_min_rate_kg_per_mu'] == pytest.approx(8.0)
    assert stats['requested_max_rate_kg_per_mu'] == pytest.approx(12.0)
    # FAST_MODE is spatially constant, so the specified degenerate policy uses
    # the midpoint without inventing spatial zones.
    assert tif_stats['mean_rate_kg_per_mu'] == pytest.approx(10.0)
    assert stats['zone_map_preserved'] is True
    assert stats['spatial_order_preserved'] is True
    assert stats['prescription_unit'] == 'kg/mu'

