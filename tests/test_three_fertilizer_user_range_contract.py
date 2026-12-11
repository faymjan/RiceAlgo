import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest


ROOT = Path(__file__).resolve().parents[1]


def _load(name, relative):
    module_dir = str((ROOT / relative).parent)
    sys.path.insert(0, module_dir)
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    try:
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(module_dir)


@pytest.mark.parametrize(
    'name,path,apply_name',
    [
        ('rgb_dose_control', 'rgb_fertilizer/dose_control.py', 'apply_final_rate_mapping'),
        ('ms_dose_control', 'uav_multispectral_fertilizer/execution_policy.py', 'apply_dose_control'),
        ('sat_dose_control', 'satellite_fertilizer/dose_control.py', 'apply_final_rate_mapping'),
    ],
)
def test_shared_8_to_12_kg_mu_contract(name, path, apply_name):
    module = _load(name, path)
    source = np.array([[6.0, 8.0, 10.0]], dtype=np.float32)
    valid = np.ones_like(source, dtype=bool)
    request = module.resolve_dose_control_request(
        'USER_RANGE', min_rate_kg_per_mu=8, max_rate_kg_per_mu=12
    )
    if apply_name == 'apply_dose_control':
        # Multispectral keeps kg/ha internally and converts the canonical
        # kg/mu request exactly once at the execution boundary.
        source = source * np.float32(15.0)
        actual, trace = getattr(module, apply_name)(
            source,
            valid,
            mode='USER_RANGE',
            min_rate_kg_per_mu=8,
            max_rate_kg_per_mu=12,
        )
        actual = actual / np.float32(15.0)
    else:
        actual, trace = getattr(module, apply_name)(source, valid, request)
    assert request['mode'] == 'USER_RANGE'
    assert request['unit'] == 'kg/mu'
    assert request['requested']['min_rate_kg_per_mu'] == 8
    assert request['requested']['max_rate_kg_per_mu'] == 12
    assert float(np.min(actual[valid])) >= 8
    assert float(np.max(actual[valid])) <= 12
    assert trace['zone_map_preserved'] is True
    assert trace['spatial_order_preserved'] is True
