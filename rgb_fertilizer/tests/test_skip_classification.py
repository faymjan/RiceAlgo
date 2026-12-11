import os

from tests._slow_markers import slow, raster_io

from prescription_service import generate_prescription

TEST_TIF = 'resources/input/0724RGB_transparent_mosaic_group1.tif'


@slow
@raster_io
def test_skip_classification_uses_continuous_fert_img(tmp_path, rgb_test_tif):
    os.environ.pop('FAST_MODE', None)
    res = generate_prescription(
        multi_band_path=str(rgb_test_tif),
        output_root=str(tmp_path),
        levels=3,
        skip_classification=True,
    )
    stats = res['stats']
    assert stats.get('skip_classification') is True
    # 处方图唯一值数量应明显多于等级数，说明未被离散化
    presc_vals = stats['prescription_unique_values']
    assert len(presc_vals) > 3
