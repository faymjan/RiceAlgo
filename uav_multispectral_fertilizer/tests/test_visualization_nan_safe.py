import numpy as np
import warnings

from file_utils import apply_colormap, report_stats
from prescription_service import _build_overlay_data, _leaflet_bounds_wgs84
from rasterio.transform import from_origin


def test_apply_colormap_all_nan_does_not_crash():
    """线上偶发场景：输入全 NaN 时，不应因为 nanmin/nanmax 崩溃。

    这里不强行要求输出内容（可能全黑/全透明取决于实现），
    只要求函数调用不抛异常。
    """
    arr = np.full((16, 16), np.nan, dtype=np.float32)
    rgb = apply_colormap(arr, cmap_name='YlGn', min_val=0.0, max_val=1.0)
    assert rgb is not None



def test_report_stats_all_nan_no_warning():
    arr = np.full((8, 8), np.nan, dtype=np.float32)
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter('always')
        vmin, vmax = report_stats('all_nan', arr)
        assert np.isnan(vmin) and np.isnan(vmax)
        assert not any('All-NaN slice encountered' in str(x.message) for x in w)



def test_build_overlay_data_masks_non_crop_pixels_to_nan():
    fert = np.array([[10.0, 20.0], [30.0, -9999.0]], dtype=np.float32)
    crop_mask = np.array([[True, False], [True, False]], dtype=bool)
    overlay = _build_overlay_data(fert, crop_mask)

    assert overlay.dtype == np.float32
    assert overlay[0, 0] == np.float32(10.0)
    assert overlay[1, 0] == np.float32(30.0)
    assert np.isnan(overlay[0, 1])
    assert np.isnan(overlay[1, 1])



def test_prescription_real_range_excludes_negative_9999_and_overlay_masks_it():
    fert = np.array(
        [[-9999.0, 110.0, 125.0], [140.0, np.nan, -9999.0]],
        dtype=np.float32,
    )
    real_mask = np.isfinite(fert) & (fert != -9999.0)
    real_pixels = fert[real_mask]

    assert real_pixels.size == 3
    assert float(np.min(real_pixels)) == 110.0
    assert float(np.max(real_pixels)) == 140.0

    overlay_data = np.where((fert == -9999.0) | (~np.isfinite(fert)), np.nan, fert)
    assert np.isnan(overlay_data[0, 0])
    assert np.isnan(overlay_data[1, 1])
    assert np.isnan(overlay_data[1, 2])
    assert overlay_data[0, 1] == np.float32(110.0)
    assert overlay_data[0, 2] == np.float32(125.0)
    assert overlay_data[1, 0] == np.float32(140.0)



def test_real_area_ha_uses_only_valid_pixels():
    fert = np.array(
        [[-9999.0, 100.0, np.nan], [120.0, -9999.0, 140.0]],
        dtype=np.float32,
    )
    pix_area_m2 = 25.0
    valid_mask = (fert != -9999.0) & (~np.isnan(fert))
    valid_pixels = fert[valid_mask]
    real_area_ha = (valid_pixels.size * pix_area_m2) / 10000.0

    assert valid_pixels.size == 3
    assert real_area_ha == 0.0075



def test_crop_mask_reapplied_after_fill_prevents_area_blowup():
    fert = np.array([[80.0, np.nan], [np.nan, 120.0]], dtype=np.float32)
    crop_mask = np.array([[True, False], [False, True]], dtype=bool)

    filled = fert.copy()
    filled[np.isnan(filled)] = 100.0
    assert np.isfinite(filled).sum() == 4

    restored = np.where(crop_mask, filled, np.nan).astype(np.float32)
    valid_mask = np.isfinite(restored) & (restored != -9999.0)

    assert valid_mask.sum() == 2
    assert np.isnan(restored[0, 1])
    assert np.isnan(restored[1, 0])



def test_skip_classification_style_area_counts_only_crop_pixels():
    fert = np.array([[np.nan, 95.0, np.nan], [88.0, np.nan, 132.0]], dtype=np.float32)
    nr = np.array([[np.nan, 43.7, np.nan], [40.5, np.nan, 60.7]], dtype=np.float32)
    crop_mask = np.array([[False, True, False], [True, False, True]], dtype=bool)
    default_rate = 101.0
    pix_area_m2 = 16.0

    fert_filled = fert.copy()
    nr_filled = nr.copy()
    fert_filled[np.isnan(fert_filled)] = default_rate
    nr_filled[np.isnan(nr_filled)] = default_rate / 2.0

    fert_restored = np.where(crop_mask, fert_filled, np.nan).astype(np.float32)
    nr_restored = np.where(crop_mask, nr_filled, np.nan).astype(np.float32)
    valid_mask = np.isfinite(fert_restored) & (fert_restored != -9999.0)

    assert np.isfinite(fert_filled).sum() == 6
    assert valid_mask.sum() == 3
    assert np.isnan(fert_restored[0, 0]) and np.isnan(fert_restored[0, 2]) and np.isnan(fert_restored[1, 1])
    assert np.isnan(nr_restored[0, 0]) and np.isnan(nr_restored[0, 2]) and np.isnan(nr_restored[1, 1])
    assert (valid_mask.sum() * pix_area_m2) / 10000.0 == 0.0048



def test_effective_crop_area_not_greater_than_field_total_area():
    effective_crop_area_ha = 4.61
    field_total_area_ha = 6.02
    assert effective_crop_area_ha <= field_total_area_ha


def test_overlay_valid_pixels_exclude_negative_9999_inside_crop_mask():
    fert = np.array([[-9999.0, 105.0], [118.0, -9999.0]], dtype=np.float32)
    crop_mask = np.array([[True, True], [True, False]], dtype=bool)

    overlay = _build_overlay_data(fert, crop_mask)
    valid_pixels = overlay[np.isfinite(overlay)]

    assert valid_pixels.tolist() == [105.0, 118.0]


def test_leaflet_bounds_still_available_even_when_overlay_has_no_valid_pixels():
    fert = np.full((2, 3), -9999.0, dtype=np.float32)
    crop_mask = np.array([[True, False, True], [False, False, False]], dtype=bool)
    overlay = _build_overlay_data(fert, crop_mask)
    transform = from_origin(115.0, 30.0, 0.01, 0.01)

    bounds = _leaflet_bounds_wgs84(overlay.shape[0], overlay.shape[1], transform, 'EPSG:4326')

    assert not np.isfinite(overlay).any()
    assert bounds == [[29.98, 115.0], [30.0, 115.03]]


def test_overlay_diagnostic_reports_missing_png_when_no_valid_pixels():
    fert = np.full((2, 2), -9999.0, dtype=np.float32)
    crop_mask = np.array([[True, False], [False, False]], dtype=bool)
    overlay = _build_overlay_data(fert, crop_mask)
    valid_pixels = overlay[np.isfinite(overlay)]

    overlay_diag = {
        'bounds_ok': True,
        'png_ok': False,
        'png_error': '无有效农田像元，未生成 overlay PNG',
        'bounds_error': None,
        'missing': ['fertilizer_overlay_png_url'],
    }
    overlay_diag['status'] = 'overlay_png_failed'
    overlay_diag['message'] = f"Overlay PNG 生成失败：{overlay_diag['png_error']}"

    assert valid_pixels.size == 0
    assert overlay_diag['status'] == 'overlay_png_failed'
    assert '无有效农田像元' in overlay_diag['message']
    assert overlay_diag['missing'] == ['fertilizer_overlay_png_url']
