import numpy as np
import rasterio
from rasterio.crs import CRS

from rasterio.transform import Affine

import file_utils
import prescription_service


def _read_tfw(path):
    values = tuple(float(line) for line in path.read_text(encoding='utf-8').splitlines())
    assert len(values) == 6
    return values


def _affine_from_tfw(values):
    a, d, b, e, c, f = values
    return Affine(a, b, c - (a + b) * 0.5, d, e, f - (d + e) * 0.5)


def test_downsample_right_multiply_keeps_upper_left_corner():
    """纯数学验证：下采样(右乘缩放)不会导致地理参考偏移。

    关键点：
    - GeoTIFF 的左上角原点通常对应 transform.c / transform.f。
    - 下采样只应改变像元大小（transform.a / transform.e），不应改变原点位置。
    """
    # 构造一个“带平移 + 像元大小”的常见 transform
    t = Affine.translation(123.45, 67.89) * Affine.scale(0.1, -0.1)

    scale_x = 4.0
    scale_y = 4.0

    # 我们项目里的约定：降采样后 transform = transform * Affine.scale(scale_x, scale_y)
    t_ds = t * Affine.scale(scale_x, scale_y)

    # 1) 原点不变（左上角地理坐标不变）
    assert np.isclose(t_ds.c, t.c)
    assert np.isclose(t_ds.f, t.f)

    # 2) 像元大小按比例变化（pixel size 变大 -> 分辨率变粗）
    assert np.isclose(t_ds.a, t.a * scale_x)
    assert np.isclose(t_ds.e, t.e * scale_y)

    # 3) 右边界和下边界也保持不变（输出尺寸按相同比例缩小）
    old_width, old_height = 400, 800
    new_width, new_height = 100, 200
    assert np.allclose(t * (old_width, old_height), t_ds * (new_width, new_height))


def test_dji_resample_sidecars_follow_persisted_tif(tmp_path):
    data = np.arange(800 * 400, dtype=np.float32).reshape(800, 400)
    input_transform = Affine.translation(120.3039, 33.9130) * Affine.scale(5e-7, -5e-7)
    output = tmp_path / 'rice_prescription_ms.tif'

    file_utils.save_float32_geotiff_for_dji(
        data,
        input_transform,
        'EPSG:4326',
        str(output),
        desired_gsd_m=2.0,
        max_pixels=10_000,
    )

    with rasterio.open(output) as dataset:
        actual_transform = dataset.transform
        actual_crs = dataset.crs
        output_corner = actual_transform * (dataset.width, dataset.height)

    assert actual_transform != input_transform
    assert np.allclose(output_corner, input_transform * (data.shape[1], data.shape[0]))

    actual_tfw = _read_tfw(output.with_suffix('.tfw'))
    expected_tfw = file_utils._tfw_from_affine(actual_transform)
    assert np.allclose(actual_tfw, expected_tfw, rtol=0.0, atol=1e-12)
    assert not np.allclose(
        actual_tfw,
        file_utils._tfw_from_affine(input_transform),
        rtol=0.0,
        atol=1e-12,
    )
    assert np.allclose(tuple(_affine_from_tfw(actual_tfw))[:6], tuple(actual_transform)[:6])

    prj_crs = CRS.from_wkt(output.with_suffix('.prj').read_text(encoding='utf-8'))
    assert prj_crs == actual_crs


def test_core_output_does_not_overwrite_final_georeference(tmp_path, monkeypatch):
    """Regression: the old _save_core_tif overwrote resized TFW/PRJ with stale inputs."""
    monkeypatch.setenv('FAST_MODE', '1')

    def fake_final_writer(data, transform, crs, path, **kwargs):
        final_transform = transform * Affine.scale(4.0, 4.0)
        final_crs = CRS.from_epsg(3857)
        machine = bool(kwargs.get('machine_execution_raster'))
        with rasterio.open(
            path,
            'w',
            driver='GTiff',
            width=2,
            height=2,
            count=1,
            dtype='float32',
            crs=final_crs,
            transform=final_transform,
            nodata=-9999.0 if machine else None,
        ) as dataset:
            dataset.write(np.asarray(data, dtype=np.float32)[:2, :2], 1)
            if machine:
                tags = {
                    'raster_role': 'MACHINE_EXECUTION_RASTER',
                    'resampling': 'nearest',
                    **dict(kwargs.get('execution_tags') or {}),
                }
                dataset.update_tags(**tags)
                dataset.update_tags(
                    1,
                    unit=str(tags.get('unit') or 'kg product/ha'),
                    dose_unit=str(tags.get('dose_unit') or ''),
                    nodata='-9999.0',
                )
        file_utils._sync_geotiff_sidecars(path)
        return path

    monkeypatch.setattr(prescription_service, 'save_float32_geotiff_for_dji', fake_final_writer)
    result = prescription_service.generate_prescription('unused.tif', output_root=str(tmp_path))
    output = next(
        item['path'] for item in result['outputs']
        if item.get('name') == 'rice_fertilizer_prescription_tif'
    )

    with rasterio.open(output) as dataset:
        actual_transform = dataset.transform
        actual_crs = dataset.crs
    tfw = _read_tfw(tmp_path.joinpath(result['stats']['output_dir_name'], 'rice_prescription_ms.tfw'))
    prj = tmp_path.joinpath(result['stats']['output_dir_name'], 'rice_prescription_ms.prj')

    assert np.allclose(tfw, file_utils._tfw_from_affine(actual_transform), rtol=0.0, atol=1e-12)
    assert CRS.from_wkt(prj.read_text(encoding='utf-8')) == actual_crs
