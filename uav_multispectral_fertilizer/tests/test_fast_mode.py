import os
import sys
from pathlib import Path

import numpy as np
import pytest
import rasterio

from prescription_service import generate_prescription

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_fast_mode_generates_minimal_outputs(tmp_path):
    os.environ['FAST_MODE'] = '1'
    try:
        r = generate_prescription('data/input/real_multi_band.tif', output_root=str(tmp_path))
    finally:
        # 清理，避免影响其他测试
        os.environ.pop('FAST_MODE', None)

    assert isinstance(r, dict)
    assert 'stats' in r
    assert r['stats'].get('fast_mode') is True
    assert 'bounds' not in r['stats']

    names = {item.get('name') for item in (r.get('outputs') or []) if isinstance(item, dict)}
    assert 'rice_n_requirement_tif' in names
    assert 'rice_fertilizer_prescription_tif' in names
    assert 'fertilizer_overlay_png' in names
    assert 'metadata_json' in names
    assert 'rice_n_requirement_tif_tfw' in names
    assert 'rice_n_requirement_tif_prj' in names
    assert 'rice_fertilizer_prescription_tif_tfw' in names
    assert 'rice_fertilizer_prescription_tif_prj' in names
    assert 'dji_machine_execution_tif' in names
    assert 'dji_machine_execution_tif_tfw' in names
    assert 'dji_machine_execution_tif_prj' in names
    assert r['stats']['dose_control']['mode'] == 'AUTO'
    assert r['stats']['dose_control']['requested'] is None


def test_fast_mode_user_range_still_honors_public_execution_contract(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv('FAST_MODE', '1')
    result = generate_prescription(
        'unused.tif',
        output_root=str(tmp_path),
        dose_control_mode='USER_RANGE',
        dose_min_jin_mu=16.2,
        dose_max_jin_mu=19.5,
    )

    control = result['stats']['dose_control']
    assert control['mode'] == 'USER_RANGE'
    assert control['mapping']['fallback'] == 'CONSTANT_AUTO_PRESCRIPTION'
    assert control['requested']['min_kg_ha'] == pytest.approx(121.5)
    assert control['requested']['max_kg_ha'] == pytest.approx(146.25)

    with rasterio.open(result['fertilizer_f_tif']) as internal, rasterio.open(
        result['dji_machine_tif']
    ) as dji:
        internal_values = internal.read(1)
        dji_values = dji.read(1)
        internal_valid = np.isfinite(internal_values) & (internal_values != internal.nodata)
        dji_valid = np.isfinite(dji_values) & (dji_values != dji.nodata)

        assert internal.nodata == pytest.approx(-9999.0)
        assert internal.tags().get('raster_role') == 'INTERNAL_ANALYSIS_RASTER'
        assert internal.tags().get('dose_unit') == 'kg_product_per_ha'
        assert float(np.min(internal_values[internal_valid])) >= 121.5 - 1e-5
        assert float(np.max(internal_values[internal_valid])) <= 146.25 + 1e-5

        assert dji.nodata == pytest.approx(-9999.0)
        assert dji.tags().get('resampling') == 'nearest'
        assert dji.tags().get('raster_role') == 'MACHINE_EXECUTION_RASTER'
        assert dji.tags().get('dose_unit') == 'kg_product_per_mu'
        assert dji.tags().get('unit') == 'kg/mu'
        assert np.array_equal(internal_valid, dji_valid)
        assert np.allclose(
            dji_values[dji_valid],
            internal_values[internal_valid] / 15.0,
            rtol=1e-6,
            atol=1e-6,
        )
        assert float(np.min(dji_values[dji_valid])) >= 8.1 - 1e-5
        assert float(np.max(dji_values[dji_valid])) <= 9.75 + 1e-5
