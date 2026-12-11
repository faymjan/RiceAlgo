import os
import pytest

from tests._slow_markers import slow, raster_io

from prescription_service import generate_prescription

TEST_TIF = 'resources/input/0724RGB_transparent_mosaic_group1.tif'

def run_prescription(*args, **kwargs):
    # 确保关闭 FAST_MODE
    os.environ.pop('FAST_MODE', None)
    return generate_prescription(*args, **kwargs)

@slow
@raster_io
def test_auto_classification_basic(rgb_test_tif, tmp_output_root):
    res = run_prescription(rgb_test_tif, output_root=tmp_output_root, levels=3)
    stats = res['stats']
    # 基本字段存在
    for key in ['fert_img_min','fert_img_max','fert_img_unique_count','prescription_unique_values','index_stats']:
        assert key in stats, f'missing {key}'
    assert stats['level_ranges_input'] is None
    assert stats.get('manual_ranges_fallback') is None

@slow
@raster_io
def test_manual_single_range_fallback(rgb_test_tif, tmp_output_root):
    base = run_prescription(rgb_test_tif, output_root=tmp_output_root, levels=3)['stats']
    a = base['fert_img_min']
    b = a + (base['fert_img_max'] - a)/2.0
    # 若范围常数 (min==max) 则任何单段都会被裁剪为无效，应抛异常
    if base['fert_img_min'] == base['fert_img_max']:
        with pytest.raises(ValueError):
            run_prescription(rgb_test_tif, output_root=tmp_output_root, levels=3, level_ranges=[(a,b)])
    else:
        res_single = run_prescription(rgb_test_tif, output_root=tmp_output_root, levels=3, level_ranges=[(a,b)])
        st = res_single['stats']
        assert st.get('manual_ranges_fallback') in ('auto_due_to_less_than_2_effective_ranges','auto_due_to_no_effective_ranges')
        assert 'level_ranges_final_attempt' in st
        assert st['level_ranges_input'] == [(a,b)]

@slow
@raster_io
def test_manual_invalid_range_error(rgb_test_tif, tmp_output_root):
    # 起止相同 -> 清洗后无有效区间 -> 抛 ValueError
    with pytest.raises(ValueError):
        run_prescription(rgb_test_tif, output_root=tmp_output_root, levels=3, level_ranges=[(1.0,1.0)])
