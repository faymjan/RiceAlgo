"""回归测试：覆盖 5 个已修复的 bug。

1. AGB 单位换算：agb * 0.01（g/m² → t/ha）
2. pnc_scale 默认值统一为 10.0
3. skip_classification=True 时 fertilizer_plan 不产生全 0 pixel_count 假等级
4. _classify_by_ranges / quantile / equal 模式 NaN 像元保持 -1
5. finite_mask 变量遮蔽（通过 fert_finite_mask / idx_finite_mask 重命名验证）
"""

import numpy as np
import pytest

import processing
import prescription_service


# ---------------------------------------------------------------------------
# 1. AGB 单位换算
# ---------------------------------------------------------------------------

def test_agb_t_ha_unit_conversion():
    """来源回归输出 g/m²；进入临界氮稀释曲线前必须乘 0.01 得到 t/ha。"""
    # r:g:b=0.2:0.5:0.3，故 r-b=-0.1，回归 AGB=1716.8761 g/m²。
    r = np.full((4, 4), 20.0, dtype=np.float32)
    g = np.full((4, 4), 50.0, dtype=np.float32)
    b = np.full((4, 4), 30.0, dtype=np.float32)
    agb, pnc, nc, nni = processing.compute_rgb_chain(r, g, b)
    expected_agb_g_m2 = 705.61 * (-0.1) ** 2 - 3450.2 * (-0.1) + 1364.8
    expected_w_t_ha = expected_agb_g_m2 * 0.01
    expected_nc = 3.57 * expected_w_t_ha ** -0.31
    assert float(agb[0, 0]) == pytest.approx(expected_agb_g_m2, rel=2e-6)
    assert float(nc[0, 0]) == pytest.approx(expected_nc, rel=2e-6)


# ---------------------------------------------------------------------------
# 2. pnc_scale 默认值统一
# ---------------------------------------------------------------------------

def test_pnc_scale_default_consistent():
    """compute_rgb_chain 和 compute_rgb_full_chain 默认 pnc_scale 应一致。"""
    import inspect
    sig_chain = inspect.signature(processing.compute_rgb_chain)
    sig_full = inspect.signature(processing.compute_rgb_full_chain)
    default_chain = sig_chain.parameters['pnc_scale'].default
    default_full = sig_full.parameters['pnc_scale'].default
    assert default_chain == default_full, (
        f"pnc_scale 默认值不一致: compute_rgb_chain={default_chain}, "
        f"compute_rgb_full_chain={default_full}"
    )


def test_pnc_scale_invalid_fallback_matches_default():
    """pnc_scale 非法值兜底应与默认值一致（不再回退到 1000.0）。"""
    r = np.full((4, 4), 80.0, dtype=np.float32)
    g = np.full((4, 4), 120.0, dtype=np.float32)
    b = np.full((4, 4), 60.0, dtype=np.float32)
    # 用默认 pnc_scale
    _, _, _, nni_default = processing.compute_rgb_chain(r, g, b)
    # 用非法 pnc_scale（应触发兜底，结果应与默认一致）
    _, _, _, nni_invalid = processing.compute_rgb_chain(r, g, b, pnc_scale=-1.0)
    np.testing.assert_array_equal(nni_default, nni_invalid)


def test_compute_rgb_chain_and_full_chain_default_output_consistent():
    """默认参数下 compute_rgb_chain 和 compute_rgb_full_chain 的 nni 应一致。"""
    r = np.full((4, 4), 80.0, dtype=np.float32)
    g = np.full((4, 4), 120.0, dtype=np.float32)
    b = np.full((4, 4), 60.0, dtype=np.float32)
    _, _, _, nni_chain = processing.compute_rgb_chain(r, g, b)
    result_full = processing.compute_rgb_full_chain(r, g, b, Ns=100.0, DAT=30)
    nni_full = result_full['nni']
    np.testing.assert_array_almost_equal(nni_chain, nni_full, decimal=5)


# ---------------------------------------------------------------------------
# 3. skip_classification=True 时 fertilizer_plan 不产生全 0 pixel_count 假等级
# ---------------------------------------------------------------------------

def test_skip_classification_fertilizer_plan_empty(monkeypatch, tmp_path):
    """skip_classification=True 时 fertilizer_plan 应为空 dict，不含全 0 pixel_count 等级。"""
    from affine import Affine

    monkeypatch.setenv('SMART_TEST_MODE', '1')
    monkeypatch.delenv('FAST_MODE', raising=False)

    tif_path = tmp_path / 'rgb.tif'
    tif_path.write_bytes(b'dummy')

    _logger = type('L', (), {
        'info': lambda *a, **k: None,
        'warning': lambda *a, **k: None,
        'error': lambda *a, **k: None,
        'debug': lambda *a, **k: None,
    })()

    monkeypatch.setattr(prescription_service.os.path, 'exists', lambda p: True)
    monkeypatch.setattr(prescription_service, 'ensure_output_dir', lambda cfg: str(tmp_path / 'out'))
    monkeypatch.setattr(prescription_service, 'setup_logger', lambda out_dir=None: _logger)
    monkeypatch.setattr(prescription_service, 'auto_crop_rgb_by_valid_mask',
        lambda *a, **k: (
            {'red': np.ones((4, 4), dtype=np.float32),
             'green': np.ones((4, 4), dtype=np.float32) * 2,
             'blue': np.ones((4, 4), dtype=np.float32)},
            Affine(0.0001, 0, 120, 0, -0.0001, 30),
            'EPSG:4326',
        ))
    monkeypatch.setattr(prescription_service, 'crop_multi_band_by_field_boundary_rgb',
        lambda *a, **k: (
            {'red': np.ones((4, 4), dtype=np.float32),
             'green': np.ones((4, 4), dtype=np.float32) * 2,
             'blue': np.ones((4, 4), dtype=np.float32)},
            Affine(0.0001, 0, 120, 0, -0.0001, 30),
            'EPSG:4326',
        ))
    monkeypatch.setattr(prescription_service, 'compute_rgb_chain',
        lambda *a, **k: (
            np.ones((4, 4), dtype=np.float32) * 500,
            np.ones((4, 4), dtype=np.float32) * 0.3,
            np.ones((4, 4), dtype=np.float32) * 3.0,
            np.linspace(0.8, 1.2, 16, dtype=np.float32).reshape(4, 4),
        ))
    monkeypatch.setattr(prescription_service, 'is_valid_nni_for_nr', lambda nni: (True, None))
    monkeypatch.setattr(prescription_service, 'compute_nr_from_nni',
        lambda *a, **k: np.ones((4, 4), dtype=np.float32) * 50.0)
    monkeypatch.setattr(prescription_service, 'save_float32_geotiff_for_dji', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service, 'save_float32_geotiff_full_res', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service, 'write_machine_geotiff', lambda path, *a, **k: path)
    monkeypatch.setattr(prescription_service, 'build_dji_rx_package', lambda tif, path, **k: path)
    monkeypatch.setattr(
        prescription_service,
        'validate_machine_geotiff',
        lambda _path: {
            'min_rate_kg_per_mu': 0.4,
            'mean_rate_kg_per_mu': 0.45,
            'max_rate_kg_per_mu': 0.5,
        },
    )
    monkeypatch.setattr(prescription_service, 'apply_colormap',
        lambda arr, **k: np.zeros(arr.shape + (4,), dtype=np.uint8))
    monkeypatch.setattr(prescription_service.plt, 'imsave', lambda *a, **k: None)
    monkeypatch.setattr(prescription_service, 'save_analysis_metadata',
        lambda cfg, out_dir, stats: str(tmp_path / 'out' / 'metadata.json'))

    class _DummyRaster:
        bounds = (120.0, 29.0, 120.01, 29.01)
        height = 4; width = 4
        crs = type('CRS', (), {'to_string': lambda self: 'EPSG:4326'})()
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, idx): return np.ones((4, 4), dtype=np.float32)

    monkeypatch.setattr(prescription_service.rasterio, 'open', lambda *a, **k: _DummyRaster())

    res = prescription_service.generate_prescription(
        str(tif_path),
        output_root=str(tmp_path),
        skip_classification=True,
    )
    plan = res['stats']['fertilizer_plan']
    assert plan == {}, f"skip_classification=True 时 fertilizer_plan 应为空，实际: {plan}"

    # 也不应有 pixel_count=0 的假等级
    for zone, info in plan.items():
        assert info.get('pixel_count', 0) > 0, f"{zone} pixel_count 为 0"


# ---------------------------------------------------------------------------
# 4. NaN 像元在各分级模式下保持 -1
# ---------------------------------------------------------------------------

def _make_fert_with_nan():
    """构造一个含 NaN 的 4x4 施肥量图。"""
    arr = np.array([
        [10.0, 20.0, 30.0, 40.0],
        [np.nan, 15.0, 25.0, 35.0],
        [12.0, np.nan, 28.0, 38.0],
        [11.0, 21.0, np.nan, 39.0],
    ], dtype=np.float32)
    return arr


def test_classify_prescription_kmeans_nan_stays_minus1():
    fert = _make_fert_with_nan()
    level_map, _ = prescription_service._classify_prescription(fert, levels=3, mode='kmeans')
    nan_positions = np.isnan(fert)
    assert np.all(level_map[nan_positions] == -1), \
        f"kmeans: NaN 像元应为 -1，实际: {level_map[nan_positions]}"


def test_classify_prescription_quantile_nan_stays_minus1():
    fert = _make_fert_with_nan()
    level_map, _ = prescription_service._classify_prescription(fert, levels=3, mode='quantile')
    nan_positions = np.isnan(fert)
    assert np.all(level_map[nan_positions] == -1), \
        f"quantile: NaN 像元应为 -1，实际: {level_map[nan_positions]}"


def test_classify_prescription_equal_nan_stays_minus1():
    fert = _make_fert_with_nan()
    level_map, _ = prescription_service._classify_prescription(fert, levels=3, mode='equal')
    nan_positions = np.isnan(fert)
    assert np.all(level_map[nan_positions] == -1), \
        f"equal: NaN 像元应为 -1，实际: {level_map[nan_positions]}"


def test_classify_by_ranges_nan_stays_minus1():
    fert = _make_fert_with_nan()
    level_map, cleaned, _ = prescription_service._classify_by_ranges(
        fert, [(10.0, 25.0), (25.0, 40.0)]
    )
    assert level_map is not None
    nan_positions = np.isnan(fert)
    assert np.all(level_map[nan_positions] == -1), \
        f"ranges: NaN 像元应为 -1，实际: {level_map[nan_positions]}"
    # 确认没有 255（uint8 溢出）
    assert level_map.dtype in (np.int32, np.int64, np.int16), \
        f"level_map dtype 应为有符号整型，实际: {level_map.dtype}"
    assert 255 not in level_map, "level_map 不应出现 255（uint8 溢出）"
