import json
import os

import pytest

from prescription_service import generate_prescription
from tests.real_data import REAL_MULTISPECTRAL_TIF, has_real_multispectral_tif


def test_metadata_contains_diagnosis_for_skip_classification(tmp_path):
    # 使用项目内自带的示例影像（测试集里也依赖它）；若仓库未携带该大文件则跳过。
    multi_band = str(REAL_MULTISPECTRAL_TIF)
    if not has_real_multispectral_tif():
        pytest.skip('SKIP_REASON=canonical real multispectral asset missing')

    res = generate_prescription(
        multi_band,
        output_root=str(tmp_path),
        levels=3,
        skip_classification=True,
    )

    meta_path = os.path.join(res['output_dir'], 'metadata.json')
    assert os.path.exists(meta_path)

    with open(meta_path, 'r', encoding='utf-8') as f:
        meta = json.load(f)

    assert 'diagnosis' in meta
    assert 'pred' in meta['diagnosis']
    assert 'fert_img' in meta['diagnosis']
    # 标准字段必须是 JSON-friendly（None/number），且存在 range
    assert 'range' in meta['diagnosis']['fert_img']

    layers = meta['prescription_layers']
    assert set(layers) == {
        'continuous_prescription',
        'quantized_execution_prescription',
        'internal_analysis_tiff',
        'dji_machine_tiff',
        'final_machine_tiff',
    }
    quantized = layers['quantized_execution_prescription']['summary']
    internal = layers['internal_analysis_tiff']
    dji_machine = layers['dji_machine_tiff']
    machine = layers['final_machine_tiff']
    assert meta['prescription_unit'] == 'kg/mu'
    assert meta['prescription_min'] == pytest.approx(machine['min'])
    assert meta['prescription_mean'] == pytest.approx(machine['mean'])
    assert meta['prescription_max'] == pytest.approx(machine['max'])
    assert machine['nodata'] == pytest.approx(-9999.0)
    assert machine['resampling'] == 'nearest'
    assert machine['raster_role'] == 'MACHINE_EXECUTION_RASTER'
    assert machine['dose_unit'] == 'kg_product_per_mu'
    assert machine['unit'] == 'kg/mu'
    assert machine['source_internal_unit'] == 'kg_product_per_ha'
    assert machine['unit_conversion'] == 'kg_ha_div_15_to_kg_mu'
    assert machine['within_execution_bounds'] is True
    assert dji_machine == machine
    assert internal['raster_role'] == 'INTERNAL_ANALYSIS_RASTER'
    assert internal['dose_unit'] == 'kg_product_per_ha'
    assert internal['unit'] == 'kg product/ha'
    # The analysis TIFF is a nearest-resampled export of the internal matrix;
    # its sampled extrema remain inside the pre-export quantized range.  The
    # canonical top-level statistics describe the final kg/mu machine raster.
    assert internal['min'] >= quantized['min'] - 1e-5
    assert internal['max'] <= quantized['max'] + 1e-5

    assert meta['execution_units'] == {
        'internal': 'kg_product_per_ha',
        'ui': 'kg_product_per_mu',
        'legacy_ui_input': 'jin_product_per_mu',
        'dji_machine': 'kg_product_per_mu',
    }
    export = meta['dji_machine_export']
    assert export['unit'] == 'kg_product_per_mu'
    assert export['display_unit'] == 'kg/mu'
    assert export['conversion_from_internal'] == 'divide_by_15'
    assert export['pixelwise_divide_by_15_verified'] is True
    assert export['valid_mask_matches_internal'] is True
    assert export['georeference_matches_internal'] is True
    unit_contract = meta['prescription_trace']['unit_contract']
    assert unit_contract['internal_analysis_tiff'] == 'kg product/ha'
    assert unit_contract['dji_machine_tiff'] == 'kg product/mu'
    assert 'machine_tiff' not in unit_contract
