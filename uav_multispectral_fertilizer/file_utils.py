from __future__ import annotations
import contextlib
import os
import sys
import json
import re
from datetime import datetime
import uuid
import rasterio
from rasterio.mask import mask
from rasterio.features import rasterize
from rasterio.transform import from_bounds
from pathlib import Path
import geopandas as gpd
from shapely.geometry import Point
import pandas as pd
import numpy as np
from rasterio.warp import calculate_default_transform, reproject, Resampling
from rasterio.transform import Affine
from skimage.transform import resize
import logging
import zipfile
from config import OUTPUT_BASE, OUTPUT_URL_PREFIX

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from algorithm_runtime.bounded_raster import (
    MemoryExecutionContract,
    copy_bands_windowed,
    plan_for_dataset,
)

OUTPUT_BASE = Path(OUTPUT_BASE).resolve()
OUTPUT_URL_PREFIX = OUTPUT_URL_PREFIX.rstrip('/') + '/'
SAFE_NAME_PATTERN = re.compile(r'^[A-Za-z0-9._-]+$')


def _validate_relative_dir(name: str) -> str:
    if not name:
        raise ValueError('目录名不能为空')
    if name.startswith(('/', '\\')):
        raise ValueError('不允许使用绝对路径')
    if ':' in name:
        raise ValueError('不允许包含盘符')
    normalized = Path(name)
    if normalized.is_absolute():
        raise ValueError('必须提供相对子目录名')
    if '..' in normalized.parts:
        raise ValueError('不允许路径穿越 ..')
    for part in normalized.parts:
        if not SAFE_NAME_PATTERN.match(part):
            raise ValueError('目录名仅允许字母、数字、点、下划线和短横线')
    return str(normalized).replace('\\', '/')


def make_output_dir(out_dir: str | None = None, base: Path | None = None) -> tuple[str, str, str]:
    base_dir = (base or OUTPUT_BASE).resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    if out_dir:
        sub_name = _validate_relative_dir(out_dir)
    else:
        sub_name = datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex[:8]
    target = (base_dir / sub_name).resolve()
    if not str(target).startswith(str(base_dir)):
        raise ValueError('目标目录不在 OUTPUT_BASE 下，拒绝创建')
    target.mkdir(parents=True, exist_ok=True)
    try:
        rel = target.relative_to(OUTPUT_BASE).as_posix()
    except Exception:
        rel = sub_name
    url_prefix = f"{OUTPUT_URL_PREFIX}{rel}/"
    return str(target), sub_name, url_prefix


def _tfw_from_affine(transform: Affine) -> tuple[float, float, float, float, float, float]:
    """Convert rasterio Affine (pixel-is-area) to world file (pixel-center) parameters."""
    a, b, c, d, e, f = transform[:6]
    c = c + a * 0.5 + b * 0.5
    f = f + d * 0.5 + e * 0.5
    return float(a), float(b), float(d), float(e), float(c), float(f)


def save_tfw(transform, path):
    # World file expects center-of-pixel coordinates
    a, b, d, e, c, f = _tfw_from_affine(Affine(*transform[:6]))
    tfw_path = path.rsplit('.', 1)[0] + '.tfw'
    with open(tfw_path, 'w', encoding='utf-8') as f_tfw:
        f_tfw.write(f"{a}\n{b}\n{d}\n{e}\n{c}\n{f}\n")


def reproject_to_wgs84(input_tif, output_tif, is_discrete: bool = False):
    """Reproject to EPSG:4326 and write a valid GeoTIFF (and matching TFW).

    Notes:
      - Continuous multispectral/float rasters should use bilinear/cubic resampling.
      - Discrete rasters (class labels) must keep nearest resampling.
    """
    from rasterio.crs import CRS
    with rasterio.open(input_tif) as src:
        if src.crs is None:
            raise ValueError(f"输入影像缺少 CRS，无法重投影: {input_tif}")
        dst_crs = CRS.from_epsg(4326)
        if src.crs == dst_crs:
            # direct copy
            profile = src.profile.copy()
            with rasterio.open(output_tif, 'w', **profile) as dst:
                for b in range(1, src.count + 1):
                    dst.write(src.read(b), b)
            save_tfw(src.transform, output_tif)
            try:
                save_prj(output_tif, WGS84_WKT)
            except Exception:
                pass
            return output_tif

        dst_transform, dst_width, dst_height = calculate_default_transform(
            src.crs, dst_crs, src.width, src.height, *src.bounds
        )

        profile = src.profile.copy()
        profile.update(
            crs=dst_crs,
            transform=dst_transform,
            width=dst_width,
            height=dst_height,
        )

        # Continuous rasters: bilinear (good trade-off between speed and spectral fidelity)
        # Discrete rasters (labels/masks): nearest
        resampling_method = Resampling.nearest if is_discrete else Resampling.bilinear

        with rasterio.open(output_tif, 'w', **profile) as dst:
            for b in range(1, src.count + 1):
                reproject(
                    source=rasterio.band(src, b),
                    destination=rasterio.band(dst, b),
                    src_transform=src.transform,
                    src_crs=src.crs,
                    dst_transform=dst_transform,
                    dst_crs=dst_crs,
                    resampling=resampling_method,
                )

    save_tfw(dst_transform, output_tif)
    try:
        save_prj(output_tif, WGS84_WKT)
    except Exception:
        pass
    return output_tif


def save_prj(path_without_ext, wkt_text):
    prj_path = path_without_ext.rsplit('.', 1)[0] + '.prj'
    with open(prj_path, 'w', encoding='utf-8') as f:
        f.write(wkt_text)
    return prj_path


def _sync_geotiff_sidecars(path):
    """Regenerate TFW/PRJ from the GeoTIFF that was actually written."""
    with rasterio.open(path) as dataset:
        actual_transform = dataset.transform
        actual_crs = dataset.crs

    save_tfw(actual_transform, path)
    if actual_crs is not None:
        save_prj(path, actual_crs.to_wkt())
    return actual_transform, actual_crs


WGS84_WKT = (
    'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563,'
    'AUTHORITY["EPSG","7030"]],AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0,'
    'AUTHORITY["EPSG","8901"]],UNIT["degree",0.0174532925199433,'
    'AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","4326"]]'
)


def merge_single_bands_to_multiband(band_paths_dict: dict, output_path: str, band_order: list | None = None):
    """
    将多个单波段 TIFF 合并为一个多波段 TIFF。
    band_paths_dict: 例如 {'R': '/path/red.tif', 'G': '/path/green.tif', 'RE': '...', 'NIR': '...'}
    返回: (合并后的文件路径, 实际写入的波段顺序列表)
    """
    if not band_order:
        band_order = ['R', 'G', 'B', 'RE', 'NIR']

    valid_bands = [
        b for b in band_order
        if b in band_paths_dict and band_paths_dict[b] and os.path.exists(band_paths_dict[b])
    ]

    required = {'R', 'G', 'RE', 'NIR'}
    if not required.issubset(set(valid_bands)):
        raise ValueError(f"提供的单波段文件不足，至少需要 R, G, RE, NIR，当前有效波段为: {valid_bands}")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    with rasterio.open(band_paths_dict[valid_bands[0]]) as src0:
        profile = src0.profile.copy()

    profile.update(count=len(valid_bands))

    sources = [rasterio.open(band_paths_dict[band_tag]) for band_tag in valid_bands]
    try:
        with rasterio.open(output_path, 'w', **profile) as dst:
            contract = MemoryExecutionContract.from_environment(
                live_input_bands=1,
                input_itemsize=max(np.dtype(src.dtypes[0]).itemsize for src in sources),
                live_compute_arrays=0,
                live_output_arrays=1,
                output_itemsize=np.dtype(profile['dtype']).itemsize,
            )
            plan = plan_for_dataset(sources[0], contract=contract)
            copy_bands_windowed(sources, dst, plan=plan)
            for i, band_tag in enumerate(valid_bands, start=1):
                dst.set_band_description(i, band_tag)
    finally:
        for src in sources:
            src.close()

    return output_path, valid_bands


def report_stats(name, arr):
    logger = logging.getLogger('nyygfx')
    arr = np.asarray(arr)
    if arr.size == 0:
        vmin = float('nan')
        vmax = float('nan')
    else:
        finite = np.isfinite(arr)
        if not finite.any():
            vmin = float('nan')
            vmax = float('nan')
        else:
            vmin = float(np.nanmin(arr[finite]))
            vmax = float(np.nanmax(arr[finite]))
    logger.info(f'[栅格统计] {name} min={vmin:.6f} max={vmax:.6f} dtype={arr.dtype} shape={arr.shape}')
    return vmin, vmax


def safe_normalize_float(arr, clip_percentiles=(2,98)):
    arr = np.asarray(arr, dtype=np.float32)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    if arr.size == 0:
        return np.zeros((1,1), dtype=np.float32)
    vmin = np.min(arr); vmax = np.max(arr)
    if vmax - vmin < 1e-9:
        # 构造一个轻微梯度避免全黑
        return np.linspace(0,1,arr.size, dtype=np.float32).reshape(arr.shape)
    lo = np.percentile(arr, clip_percentiles[0])
    hi = np.percentile(arr, clip_percentiles[1])
    if hi - lo < 1e-9:
        lo, hi = vmin, vmax
    arr = np.clip(arr, lo, hi)
    return (arr - lo) / (hi - lo + 1e-12)


def scale_to_uint8(arr):
    # 使用改进的安全归一化
    norm = safe_normalize_float(arr)
    return norm  # 仍返回0-1 float


# ---- 专为大疆施肥处方图设计的GeoTIFF保存（单波段uint8，WGS84，无nodata，自动降采样和压缩） ----
def save_uint8_geotiff_for_dji(data, profile, path, target_max_pixels=1000000, compress=None):
    """
    专为大疆平台施肥处方图输出的单波段GeoTIFF
    - 自动归一化至float32
    - 自动降采样（尽量保证文件不大于 10MB）
    - 自动设置crs=WGS84，无nodata，LZW压缩
    """
    # 归一化到0-255并转为 uint8
    arr_norm01 = scale_to_uint8(data).astype(np.float32)
    vmin, vmax = report_stats('save_uint8_geotiff_for_dji_input', data)
    arr_uint8 = (arr_norm01 * 255.0).clip(0, 255).astype(np.uint8)
    h, w = arr_uint8.shape
    # 原始 transform 作为参考
    original_transform = profile['transform']
    if h * w > target_max_pixels:
        # 计算降采样比例，确保文件不大于10MB
        scale = (target_max_pixels / (h * w)) ** 0.5
        new_h, new_w = int(h * scale), int(w * scale)

        new_h = max(1, new_h)
        new_w = max(1, new_w)

        from rasterio.transform import Affine
        scale_x = w / new_w
        scale_y = h / new_h
        # 右乘：仅缩放像元大小，不缩放平移项（避免地理参考偏移）
        new_transform = original_transform * Affine.scale(scale_x, scale_y)

        # 使用 reproject 进行降采样，避免 skimage 依赖
        dst = np.empty((new_h, new_w), dtype=np.float32)
        reproject(
            source=arr_uint8.astype(np.float32),
            destination=dst,
            src_transform=original_transform,
            src_crs=profile.get('crs') or 'EPSG:4326',
            dst_transform=new_transform,
            dst_crs=profile.get('crs') or 'EPSG:4326',
            resampling=Resampling.bilinear,
        )
        arr_uint8 = np.clip(dst, 0, 255).astype(np.uint8)
    else:
        new_transform = original_transform

    # 写入带有 WGS84 CRS 与 transform 的 GeoTIFF，并生成匹配的 TFW
    out_profile = profile.copy()
    out_profile.update({
        'driver': 'GTiff',
        'width': arr_uint8.shape[1],
        'height': arr_uint8.shape[0],
        'count': 1,
        'dtype': rasterio.uint8,
        'crs': 'EPSG:4326',
        'transform': new_transform
    })
    if compress:
        out_profile['compress'] = compress
    if 'nodata' in out_profile:
        out_profile.pop('nodata')

    with rasterio.open(path, 'w', **out_profile) as dst:
        dst.write(arr_uint8, 1)
    report_stats('save_uint8_geotiff_for_dji_uint8', arr_uint8)

    save_tfw(new_transform, path)
    # 写 WGS84 .prj 以提升平台识别率
    try:
        save_prj(path, WGS84_WKT)
    except Exception:
        pass


def _estimate_meter_per_pixel(transform, sample_lat=0.0):
    a, b, c, d, e, f = transform[:6]
    # 估算中心纬度
    lat_center = f
    if sample_lat != 0.0:
        lat_center = sample_lat
    # 经纬度转米的近似比例
    meters_per_deg_lat = 110574.0
    meters_per_deg_lon = 111320.0 * np.cos(np.deg2rad(lat_center))
    px_size_lon_m = abs(a) * meters_per_deg_lon
    px_size_lat_m = abs(e) * meters_per_deg_lat
    if px_size_lon_m == 0 and px_size_lat_m == 0:
        return 0.0
    # 使用平均像素米尺寸
    return (px_size_lon_m + px_size_lat_m) / 2.0


def save_float32_geotiff_for_dji(
        data_float32,
        transform,
        crs,
        path,
        desired_gsd_m=2.0,
        max_pixels=1_000_000,
        compress=None,
        *,
        machine_execution_raster=False,
        execution_tags: dict | None = None):
    """
    输出 DJI 友好的 float32 单波段处方图：
    - 保留实际施肥量数值（不归一化）
    - 将分辨率下采样到约 desired_gsd_m（米），并保证像素数不超过 max_pixels
    - 写入调用方提供的 CRS 与 transform，同时生成匹配的 .tfw 和 .prj
    """
    arr = data_float32.astype(np.float32, copy=False)
    machine_nodata = np.float32(-9999.0)
    if machine_execution_raster:
        # Machine control values are categorical/quantized doses. Normalize all
        # background pixels to one explicit nodata sentinel before resampling.
        arr = np.where(np.isfinite(arr), arr, machine_nodata).astype(np.float32, copy=False)
    h, w = arr.shape

    # 估算当前像素米分辨率
    curr_gsd_m = _estimate_meter_per_pixel(transform)
    scale_by_gsd = 1.0
    if curr_gsd_m > 0 and curr_gsd_m < desired_gsd_m:
        scale_by_gsd = desired_gsd_m / curr_gsd_m

    # 先按GSD目标缩放
    new_h = int(h / scale_by_gsd)
    new_w = int(w / scale_by_gsd)
    # 再按像素上限限制
    if new_h * new_w > max_pixels:
        scale_pixels = (max_pixels / (new_h * new_w)) ** 0.5
        new_h = int(new_h * scale_pixels)
        new_w = int(new_w * scale_pixels)

    if new_h <= 0 or new_w <= 0:
        new_h, new_w = 1, 1

    if new_h != h or new_w != w:
        scale_x = w / new_w
        scale_y = h / new_h
        # 右乘：仅缩放像元大小，不缩放平移项（避免地理参考偏移）
        new_transform = transform * Affine.scale(scale_x, scale_y)

        # --- 🚀 核心优化：使用 GDAL 原生重采样，完美处理 NaN 且极低内存消耗 ---
        if machine_execution_raster:
            resized = np.full((new_h, new_w), machine_nodata, dtype=np.float32)
        else:
            resized = np.empty((new_h, new_w), dtype=np.float32)
        reproject(
            source=arr,
            destination=resized,
            src_transform=transform,
            src_crs=crs,
            dst_transform=new_transform,
            dst_crs=crs,
            src_nodata=(float(machine_nodata) if machine_execution_raster else np.nan),
            dst_nodata=(float(machine_nodata) if machine_execution_raster else np.nan),
            resampling=(Resampling.nearest if machine_execution_raster else Resampling.bilinear),
        )
    else:
        resized = arr
        new_transform = transform

    profile = {
        'driver': 'GTiff',
        'width': resized.shape[1],
        'height': resized.shape[0],
        'count': 1,
        'dtype': rasterio.float32,
        'crs': crs,
        'transform': new_transform,
    }
    if compress:
        profile['compress'] = compress
    if machine_execution_raster:
        profile['nodata'] = float(machine_nodata)
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(resized, 1)
        if machine_execution_raster:
            dst.set_band_description(1, 'Fertilizer product execution rate')
            root_tags = {
                'raster_role': 'MACHINE_EXECUTION_RASTER',
                'resampling': 'nearest',
                'unit': 'kg product/ha',
            }
            if execution_tags:
                root_tags.update({
                    str(key): str(value)
                    for key, value in execution_tags.items()
                    if value is not None
                })
            dst.update_tags(**root_tags)
            band_tags = {
                'unit': 'kg product/ha',
                'nodata': '-9999.0',
            }
            if execution_tags and execution_tags.get('unit') is not None:
                band_tags['unit'] = str(execution_tags['unit'])
            if execution_tags and execution_tags.get('dose_unit') is not None:
                band_tags['dose_unit'] = str(execution_tags['dose_unit'])
            dst.update_tags(1, **band_tags)

    report_stats('save_float32_geotiff_for_dji_input', arr)
    report_stats('save_float32_geotiff_for_dji_resized', resized)

    # The persisted GeoTIFF is the authoritative georeference.  Reading it
    # back prevents stale input transforms from leaking into DJI sidecars
    # after resampling changes the output pixel size.
    _sync_geotiff_sidecars(path)
    return path


def read_machine_execution_raster_stats(
        path: str,
        *,
        lower_bound: float | None = None,
        upper_bound: float | None = None,
        tolerance: float = 1e-5,
        max_unique_values: int = 256,
) -> dict:
    """Read the persisted machine raster using its declared nodata semantics."""
    with rasterio.open(path) as dataset:
        array = dataset.read(1)
        nodata = dataset.nodata
        valid = np.isfinite(array)
        if nodata is not None:
            valid &= array != np.float32(nodata)
        values = array[valid].astype(np.float64, copy=False)
        if values.size == 0:
            raise ValueError(f'machine execution raster 没有有效像元: {path}')

        p05, p25, p50, p75, p95 = np.percentile(values, [5, 25, 50, 75, 95])
        unique_values = np.unique(values)
        root_tags = dataset.tags()
        band_tags = dataset.tags(1)
        transform = dataset.transform
        bounds = dataset.bounds
        unique_limit = max(1, int(max_unique_values))
        summary = {
            'path': os.path.realpath(path),
            'unit': band_tags.get('unit') or root_tags.get('unit') or 'kg product/ha',
            'raster_role': root_tags.get('raster_role'),
            'resampling': root_tags.get('resampling'),
            'dose_unit': root_tags.get('dose_unit') or band_tags.get('dose_unit'),
            'fertilizer_quantity_type': root_tags.get('fertilizer_quantity_type'),
            'source_internal_unit': root_tags.get('source_internal_unit'),
            'unit_conversion': root_tags.get('unit_conversion'),
            'dtype': str(array.dtype),
            'shape': [int(array.shape[0]), int(array.shape[1])],
            'crs': str(dataset.crs) if dataset.crs else None,
            'transform': [float(v) for v in transform[:6]],
            'bounds': [float(bounds.left), float(bounds.bottom), float(bounds.right), float(bounds.top)],
            'nodata': float(nodata) if nodata is not None else None,
            'nodata_count': int(array.size - values.size),
            'declared_nodata_count': int(
                np.count_nonzero(array == np.float32(nodata))
                if nodata is not None
                else 0
            ),
            'nonfinite_pixel_count': int(np.count_nonzero(~np.isfinite(array))),
            'valid_count': int(values.size),
            'min': float(np.min(values)),
            'p05': float(p05),
            'p25': float(p25),
            'mean': float(np.mean(values)),
            'p50': float(p50),
            'p75': float(p75),
            'p95': float(p95),
            'max': float(np.max(values)),
            'unique_valid_count': int(unique_values.size),
            'unique_valid_values': [
                float(v) for v in unique_values[:unique_limit].tolist()
            ],
            'unique_values_truncated': bool(unique_values.size > unique_limit),
        }
        if lower_bound is not None:
            summary['below_lower_bound_count'] = int(
                np.count_nonzero(values < float(lower_bound) - float(tolerance))
            )
        if upper_bound is not None:
            summary['above_upper_bound_count'] = int(
                np.count_nonzero(values > float(upper_bound) + float(tolerance))
            )
        if lower_bound is not None and upper_bound is not None:
            summary['within_execution_bounds'] = bool(
                summary['below_lower_bound_count'] == 0
                and summary['above_upper_bound_count'] == 0
            )
        return summary


from rasterio.transform import Affine


def save_resized_and_compressed_tif(
         input_data, transform, crs, output_path, max_pixels=1_000_000):

     # 原始尺寸
     h, w = input_data.shape
     resized = input_data.astype('float32')
     new_transform = transform
     new_h, new_w = h, w
     if h * w > max_pixels:
         scale = (max_pixels / (h * w)) ** 0.5
         new_h, new_w = int(h * scale), int(w * scale)
         new_h = max(1, new_h)
         new_w = max(1, new_w)

         # 更新 transform
         scale_x = w / new_w
         scale_y = h / new_h
         # 右乘：仅缩放像元大小，不缩放平移项
         new_transform = transform * Affine.scale(scale_x, scale_y)

         dst = np.empty((new_h, new_w), dtype=np.float32)
         reproject(
             source=input_data.astype(np.float32),
             destination=dst,
             src_transform=transform,
             src_crs=crs or 'EPSG:4326',
             dst_transform=new_transform,
             dst_crs=crs or 'EPSG:4326',
             resampling=Resampling.bilinear,
         )
         resized = dst

     # 🔍 关键：加入明确调试输出
     # print("\n--- [调试信息] ---")
     # print("原始尺寸：(h,w)", (h, w))
     # print("新尺寸：(new_h,new_w)", (new_h, new_w))
     # print("原始 transform：", transform)
     # print("更新后 transform：", new_transform)
     # print("----------------\n")
     import logging
     logger = logging.getLogger("nyygfx")
     logger.debug(f"裁剪后transform: {transform}")

     # 保存 GeoTIFF
     profile = {
         "driver": "GTiff",
         "width":  new_w,
         "height": new_h,
         "count":  1,
         "dtype":  "float32",
         "crs":    crs,
         "transform": new_transform,
         "compress": "lzw"
     }

     with rasterio.open(output_path, "w", **profile) as dst:
         dst.write(resized, 1)
     report_stats('save_resized_and_compressed_tif_resized', resized)


def ensure_output_dir(config):
    target, _, _ = make_output_dir(os.path.basename(str(config.output_dir)))
    output_root = Path(target)
    cropped_dir = output_root / "cropped"
    cropped_dir.mkdir(exist_ok=True)
    print(f"📁 输出目录已准备就绪: {output_root}")
    print(f"📷 裁剪图像将保存至: {cropped_dir}")
    return str(output_root)


def load_band(path):
    with rasterio.open(path) as src:
        data = src.read(1).astype('float32')
        profile = src.profile
        transform = src.transform
        crs = src.crs
        return data, profile, transform, crs


def crop_by_field_boundary(raster_path, boundary_path, output_path=None):
    boundary_gdf = gpd.read_file(boundary_path)

    with rasterio.open(raster_path) as src:
        if boundary_gdf.crs != src.crs:
            boundary_gdf = boundary_gdf.to_crs(src.crs)

        shapes = [geom for geom in boundary_gdf.geometry]
        out_image, out_transform = mask(src, shapes, crop=True)

        # # 🔍 明确打印此处 transform
        # print("\n--- [裁剪调试信息] ---")
        # print("裁剪后transform:", out_transform)
        # print("---------------------\n")

        out_meta = src.meta.copy()
        out_meta.update({
            "height": out_image.shape[1],
            "width": out_image.shape[2],
            "transform": out_transform
        })

        if output_path:
            with rasterio.open(output_path, "w", **out_meta) as dest:
                dest.write(out_image)

        return out_image[0], out_transform, out_meta['crs']


def save_geotiff(data, profile, path, downsample_factor=1, compress='lzw'):
    """
    支持降采样和压缩保存GeoTIFF。downsample_factor>1时会降分辨率
    """
    from skimage.transform import resize
    out_data = data
    if downsample_factor > 1:
        h, w = data.shape
        new_h, new_w = h // downsample_factor, w // downsample_factor
        out_data = resize(data, (new_h, new_w), order=1, preserve_range=True, anti_aliasing=True).astype(np.float32)
        scale_x = w / new_w
        scale_y = h / new_h
        from rasterio.transform import Affine
        trans = profile['transform']
        # 右乘：仅缩放像元大小，不缩放平移项
        new_transform = trans * Affine.scale(scale_x, scale_y)
        profile.update({
            "height": new_h,
            "width": new_w,
            "transform": new_transform
        })
    profile.update(compress=compress)
    profile.update(dtype='float32')  # 确保保存为 float32 类型
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(out_data, 1)

        try:
            save_tfw(profile["transform"], path)
        except Exception:
            pass

        try:
            if profile.get("crs") is not None:
                save_prj(path, profile["crs"].to_wkt())
        except Exception:
            pass
    report_stats('save_geotiff_out', out_data)

def save_shapefile(nr, cluster_map, transform, crs, path, step=10, fert_f=None, level_map=None, suppress_field_warnings=True):
    """保存施肥处方点位 Shapefile。
    字段短名避免ESRI截断:
      lon, lat, fn_kg, clst, ft_kg(可选), lvl(可选)
    """
    xs, ys, fert_n, clusters, fert_total, levels = [], [], [], [], [], []
    for row in range(0, nr.shape[0], step):
        for col in range(0, nr.shape[1], step):
            x, y = transform * (col, row)
            xs.append(x); ys.append(y)
            fert_n.append(float(nr[row, col]))
            clusters.append(int(cluster_map[row, col]))
            if fert_f is not None:
                fert_total.append(float(fert_f[row, col]))
            if level_map is not None:
                levels.append(int(level_map[row, col]))
    data = {
        'lon': xs,
        'lat': ys,
        'fn_kg': fert_n,
        'clst': clusters
    }
    if fert_f is not None:
        data['ft_kg'] = fert_total
    if level_map is not None:
        data['lvl'] = levels
    df = pd.DataFrame(data)
    geometry = [Point(xy) for xy in zip(df['lon'], df['lat'])]
    gdf = gpd.GeoDataFrame(df, geometry=geometry, crs=crs)
    if gdf.crs != "EPSG:4326":
        gdf = gdf.to_crs("EPSG:4326")
    if suppress_field_warnings:
        import warnings
        warnings.filterwarnings("ignore", category=UserWarning)
    gdf.to_file(path, driver='ESRI Shapefile')


def rasterize_to_tiff(gdf, output_path, width=1000, height=None):
    bounds = gdf.total_bounds
    minx, miny, maxx, maxy = bounds
    if height is None:
        height = int((maxy - miny) / (maxx - minx) * width) if (maxx - minx) != 0 else width
    transform = from_bounds(minx, miny, maxx, maxy, width, height)
    raster = np.zeros((height, width), dtype=np.float32)
    # 自动检测施肥量字段
    value_field = None
    for cand in ['ft_kg', 'fert_kgha', 'fn_kg']:
        if cand in gdf.columns:
            value_field = cand
            break
    if value_field is None:
        raise KeyError("未找到施肥量字段（ft_kg / fert_kgha / fn_kg）用于栅格化。当前列: " + ','.join(gdf.columns))
    shapes = ((geom, val) for geom, val in zip(gdf.geometry, gdf[value_field]))
    burned = rasterize(shapes=shapes, out=raster, transform=transform, all_touched=True)
    report_stats('rasterize_to_tiff_burned', burned)
    profile = {
        'driver': 'GTiff',
        'height': height,
        'width': width,
        'count': 1,
        'dtype': rasterio.float32,
        'crs': 'EPSG:4326',
        'transform': transform,
        'nodata': 0
    }
    with rasterio.open(output_path, 'w', **profile) as dst:
        dst.write(burned, 1)
    save_tfw(profile['transform'], output_path)


def check_and_normalize_for_uint8(arr):
    """将任意数组安全归一化到0-255并返回uint8, 使用safe_normalize_float并附带统计日志"""
    vmin, vmax = report_stats('check_and_normalize_for_uint8_input', arr)
    norm01 = safe_normalize_float(arr)
    out = (norm01 * 255).clip(0,255).astype(np.uint8)
    report_stats('check_and_normalize_for_uint8_uint8', out)
    return out


def apply_colormap(data, cmap_name='viridis', min_val=None, max_val=None):
    """根据数据生成伪彩色RGB图像
    - 若提供 min_val/max_val 则使用该范围归一化
    - 否则按内部安全归一化

    约定：若输入在整个数组上都没有任何有限值（全 NaN/Inf），返回全黑 RGB，避免 nanmin/nanmax 警告/异常。
    """
    arr = np.asarray(data)
    finite = np.isfinite(arr)
    if not finite.any():
        # 全无效值：直接返回全黑图，避免 All-NaN slice 警告
        h, w = arr.shape[:2] if arr.ndim >= 2 else (1, 1)
        return np.zeros((h, w, 3), dtype=np.uint8)

    # 仅在存在有效像元时再统计/推导 vmin/vmax
    vmin, vmax = report_stats('apply_colormap_input', arr)
    if min_val is None:
        min_val = vmin
    if max_val is None:
        max_val = vmax

    # nan_to_num 需要 min/max 都是有限值；此处再做一次兜底
    if not np.isfinite(min_val):
        min_val = float(np.nanmin(arr[finite]))
    if not np.isfinite(max_val):
        max_val = float(np.nanmax(arr[finite]))

    data = np.nan_to_num(arr, nan=min_val, posinf=max_val, neginf=min_val)
    if max_val - min_val < 1e-9:
        # 构造梯度避免全黑
        data = np.linspace(0, 1, data.size, dtype=np.float32).reshape(data.shape)
        min_val, max_val = 0.0, 1.0
    norm = (data - min_val) / (max_val - min_val + 1e-12)
    norm = np.clip(norm, 0, 1)
    import matplotlib.pyplot as plt
    cmap = plt.get_cmap(cmap_name)
    rgba = (cmap(norm)[:, :, :3] * 255).astype(np.uint8)
    report_stats('apply_colormap_uint8_R', rgba[..., 0])
    return rgba


def save_colored_tiff(data, profile, output_path):
    profile.update(count=3, dtype=rasterio.uint8)
    if 'nodata' in profile:
        profile.pop('nodata')
    with rasterio.open(output_path, 'w', **profile) as dst:
        dst.write(data[:, :, 0], 1)
        dst.write(data[:, :, 1], 2)
        dst.write(data[:, :, 2], 3)
    report_stats('save_colored_tiff_channels_R', data[:,:,0])


def save_analysis_metadata(config, output_dir, analysis_results=None):
    logger = logging.getLogger('nyygfx')
    if analysis_results is None:
        analysis_results = {}

    # 确保输出目录存在（避免后续写 metadata.json 时因目录缺失报错）
    try:
        os.makedirs(output_dir, exist_ok=True)
    except Exception as e:
        logger.warning(f'无法创建输出目录: {output_dir} ({e})')

    def _sanitize_for_json(obj):
        """Recursively replace NaN/Inf with None so JSONResponse/json.dump won't crash."""
        if obj is None:
            return None
        if isinstance(obj, (str, int, bool)):
            return obj
        if isinstance(obj, float):
            if np.isnan(obj) or np.isinf(obj):
                return None
            return obj
        if isinstance(obj, (np.floating,)):
            v = float(obj)
            return None if (np.isnan(v) or np.isinf(v)) else v
        if isinstance(obj, (np.integer,)):
            return int(obj)
        if isinstance(obj, (list, tuple)):
            return [_sanitize_for_json(x) for x in obj]
        if isinstance(obj, dict):
            return {str(k): _sanitize_for_json(v) for k, v in obj.items()}
        try:
            # numpy arrays
            if isinstance(obj, np.ndarray):
                return _sanitize_for_json(obj.tolist())
        except Exception:
            pass
        # fallback: stringify unknown objects
        return str(obj)

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    duration_seconds = analysis_results.get('duration_seconds', "N/A")
    multi_band_path = getattr(config, 'multi_band_path', None)
    if not multi_band_path:
        raise ValueError('metadata 记录失败: multi_band_path 为空，无法说明使用了哪幅影像')
    base_metadata = {
        "analysis_id": os.path.basename(output_dir),
        "timestamp": timestamp,
        "duration_seconds": duration_seconds,
        "inputs": {
            "multi_band": multi_band_path,
            "field_boundary": config.field_boundary_path
        },
        "parameters": {
            "standard_nitrogen_kgha": getattr(config, "Ns", None),
            "days_after_transplanting": getattr(config, "DAT", None),
            "shapefile_sampling_step": getattr(config, "shapefile_step", None),
            "raster_width": getattr(config, "raster_width", None)
        },
        "output_directory": output_dir,
        "description": "多波段+规则诊断施肥处方图分析元数据"
    }

    full_metadata = {**base_metadata, **analysis_results}
    full_metadata = _sanitize_for_json(full_metadata)

    metadata_path = os.path.join(output_dir, "metadata.json")
    with open(metadata_path, 'w', encoding='utf-8') as f:
        json.dump(full_metadata, f, ensure_ascii=False, indent=2)

    logger.info('分析元信息已保存: %s', metadata_path)


def mask_raster_outside_vector_to_zero(input_tif, output_tif, vector_path=None, compress='lzw', max_pixels=1_000_000):
    """
    读取 GeoTIFF，使用矢量边界（shp/geojson）生成掩膜，并将掩膜之外的像元置为0，保存为新的 GeoTIFF。
    若未提供矢量边界，则直接复制并保持原值（无掩膜）。
    """
    with rasterio.open(input_tif) as src:
        data = src.read(1)
        profile = src.profile.copy()
        transform = src.transform
        crs = src.crs
        height, width = src.height, src.width

    if vector_path and os.path.exists(vector_path):
        gdf = gpd.read_file(vector_path)
        if gdf.crs != crs:
            gdf = gdf.to_crs(crs)
        shapes = [(geom, 1) for geom in gdf.geometry]
        mask_arr = rasterize(
            shapes=shapes,
            out_shape=(height, width),
            transform=transform,
            fill=0,
            all_touched=True,
            dtype='uint8'
        )
    else:
        mask_arr = np.ones((height, width), dtype='uint8')

    masked = data.copy()
    if np.issubdtype(masked.dtype, np.floating):
        masked[mask_arr == 0] = 0.0
    else:
        masked[mask_arr == 0] = 0

    # 下采样以控制体积（依据像素上限），并同步更新 transform
    h, w = masked.shape
    if h * w > max_pixels:
        from skimage.transform import resize
        from rasterio.transform import Affine
        scale = (max_pixels / (h * w)) ** 0.5
        new_h, new_w = int(h * scale), int(w * scale)
        masked = resize(masked, (new_h, new_w), order=1, preserve_range=True, anti_aliasing=True).astype(masked.dtype)
        scale_x = w / new_w
        scale_y = h / new_h
        # 右乘：仅缩放像元大小，不缩放平移项
        transform = transform * Affine.scale(scale_x, scale_y)

    profile.update({
        'compress': compress,
        'count': 1,
        'transform': transform,
        'width': masked.shape[1],
        'height': masked.shape[0]
    })
    # nodata 设为0以便平台识别背景
    profile['nodata'] = 0

    with rasterio.open(output_tif, 'w', **profile) as dst:
        dst.write(masked, 1)

    save_tfw(transform, output_tif)
    return output_tif


def load_multi_band(path, expected_count=None):
    """加载多波段 GeoTIFF 并返回 {"red":..., "green":..., "rededge":..., "nir":...} 字典。
    约定波段顺序: [red, green, blue, rededge, nir] 或者 [red, green, rededge, nir].
    expected_count 可用于断言波段数。
    如果包含 blue 但当前流程未使用，会忽略。
    """
    if not os.path.exists(path):
        raise FileNotFoundError(f"多波段文件不存在: {path}")
    with rasterio.open(path) as src:
        count = src.count
        if expected_count and count != expected_count:
            print(f"⚠️ 波段数 {count} 与期望 {expected_count} 不符，继续按实际处理。")
        bands = src.read()  # shape (C,H,W)
        mapping = {}
        if count >= 5:
            mapping['red'] = bands[0]
            mapping['green'] = bands[1]
            # bands[2] 为 blue，暂不使用
            mapping['rededge'] = bands[3]
            mapping['nir'] = bands[4]
        elif count == 4:
            mapping['red'] = bands[0]
            mapping['green'] = bands[1]
            mapping['rededge'] = bands[2]
            mapping['nir'] = bands[3]
        else:
            raise ValueError(f"不支持的多波段数量: {count} (需要>=4)")
        profile = src.profile
        transform = src.transform
        crs = src.crs
        # 新增：将 nodata 像元统一转成 NaN，避免后续指数计算把 nodata 当作 0
        nodata = src.nodata
        if nodata is not None:
            for key in list(mapping.keys()):
                arr = mapping[key].astype('float32')
                mapping[key] = np.where(arr == nodata, np.nan, arr)
        return mapping, profile, transform, crs


def crop_multi_band_by_field_boundary(multi_band_path_or_src, boundary_path_or_gdf, band_order=None):
    """对多波段影像按矢量边界裁剪，返回裁剪后的波段字典与参考地理信息。
    band_order: 列表，如 ["R","G","B","RE","NIR"] 或 ["R","G","RE","NIR"]
    """
    logger = logging.getLogger('nyygfx')
    if band_order is None:
        band_order = ["R","G","B","RE","NIR"]
    boundary_gdf = gpd.read_file(boundary_path_or_gdf) if isinstance(boundary_path_or_gdf, (str, os.PathLike)) else boundary_path_or_gdf

    # 【核心修改】：如果是路径字符串就打开，如果是已打开的 Dataset/VRT 对象就直接借用上下文
    ctx = rasterio.open(multi_band_path_or_src) if isinstance(multi_band_path_or_src, (str, os.PathLike)) else contextlib.nullcontext(multi_band_path_or_src)

    with ctx as src:
        # 1. 记录输入信息
        logger.info('[裁剪调试] multi_band_src=%s boundary=%s', getattr(src, 'name', str(multi_band_path_or_src)), getattr(boundary_gdf, 'crs', None))
        logger.info('[裁剪调试] src.count=%d', src.count)
        try:
            desc = src.descriptions
            ci = [c.name for c in src.colorinterp]
            logger.info('[裁剪调试] descriptions=%s', desc)
            logger.info('[裁剪调试] colorinterp=%s', ci)
            logger.info('[裁剪调试] nodata=%s', src.nodata)
        except Exception as e:
            logger.warning('[裁剪调试] 读取描述/颜色信息失败: %s', e)
        if boundary_gdf.crs != src.crs:
            boundary_gdf = boundary_gdf.to_crs(src.crs)
        shapes = [geom for geom in boundary_gdf.geometry]
        # 使用 filled=False 以便保留 mask，之后将掩膜区域显式填为 NaN
        out_image, out_transform = mask(src, shapes, crop=True, filled=False)
        # 注意：rasterio 返回的 masked array 可能是整型（如 uint16），直接 filled(np.nan)
        # 会触发 "Cannot convert fill_value nan to dtype uint16"。这里统一转为 float32
        # 并使用 mask 显式写入 NaN，避免 dtype 冲突。
        if np.ma.isMaskedArray(out_image):
            # 先转换数据部分到 float32
            data_float = out_image.data.astype('float32')
            if out_image.mask is np.ma.nomask:
                cropped = data_float
            else:
                cropped = np.where(out_image.mask, np.nan, data_float)
        else:
            cropped = out_image.astype('float32')
        nodata_value = src.nodata
        if nodata_value is not None:
            cropped = np.where(cropped == nodata_value, np.nan, cropped)
        count = cropped.shape[0]
        # 2. 裁剪后逐 band 统计
        for i in range(count):
            band_arr = cropped[i]
            _f = np.isfinite(band_arr)
            if not _f.any():
                vmin = float('nan')
                vmax = float('nan')
                vmean = float('nan')
            else:
                vmin = float(np.nanmin(band_arr[_f]))
                vmax = float(np.nanmax(band_arr[_f]))
                vmean = float(np.nanmean(band_arr[_f]))
            logger.info('[多波段裁剪后] band%02d min=%.6f max=%.6f mean=%.6f', i+1, vmin, vmax, vmean)
        if count < len(band_order):
            raise ValueError(f"裁剪后波段数量 {count} 少于声明的顺序长度 {len(band_order)}")
        mapping = {}
        logger.info('[裁剪调试] band_order=%s cropped_shape=%s', band_order, cropped.shape)
        for idx, tag in enumerate(band_order):
            tag_upper = tag.upper()
            if tag_upper == 'R':
                mapping['red'] = cropped[idx]
            elif tag_upper == 'G':
                mapping['green'] = cropped[idx]
            elif tag_upper == 'RE':
                mapping['rededge'] = cropped[idx]
            elif tag_upper == 'NIR':
                mapping['nir'] = cropped[idx]
            elif tag_upper == 'B':
                # 蓝波段暂时忽略
                pass
        required = {'red','green','rededge','nir'}
        if not required.issubset(mapping.keys()):
            missing = required - set(mapping.keys())
            raise ValueError(f"多波段影像缺失必要波段: {missing}")
        # 3. 裁剪后映射到 red/green/rededge/nir 的 min/max
        for key in ['red','green','rededge','nir']:
            arr = mapping[key]
            _f = np.isfinite(arr)
            if not _f.any():
                vmin = float('nan')
                vmax = float('nan')
                vmean = float('nan')
            else:
                vmin = float(np.nanmin(arr[_f]))
                vmax = float(np.nanmax(arr[_f]))
                vmean = float(np.nanmean(arr[_f]))
            logger.info('[裁剪映射后] %s min=%.6f max=%.6f mean=%.6f', key, vmin, vmax, vmean)
        # 新增：裁剪阶段也做一次 nodata -> NaN 保护
        nodata = src.nodata
        if nodata is not None:
            for key in list(mapping.keys()):
                arr = mapping[key].astype('float32')
                mapping[key] = np.where(arr == nodata, np.nan, arr)
        ref_crs = src.crs
        return mapping, out_transform, ref_crs


def detect_band_order(multi_band_path):
    """根据多波段影像的 descriptions / colorinterp 推断 band 顺序。
    返回类似 ['R','G','B','RE','NIR'] 或 ['R','G','RE','NIR'] 的列表。
    """
    if not os.path.exists(multi_band_path):
        raise FileNotFoundError(f'多波段文件不存在: {multi_band_path}')
    with rasterio.open(multi_band_path) as src:
        count = src.count
        desc = src.descriptions or tuple([None]*count)
        ci = list(src.colorinterp) if src.colorinterp is not None else []
        tags = [''] * count
        for i in range(count):
            name = (desc[i] or '').lower()
            c = ci[i].name.lower() if i < len(ci) else ''
            if 'rededge' in name or 're' == name:
                tags[i] = 'RE'
            elif 'nir' in name or 'ir' == name:
                tags[i] = 'NIR'
            elif 'green' in name:
                tags[i] = 'G'
            elif 'blue' in name:
                tags[i] = 'B'
            elif 'red' in name or c == 'red':
                tags[i] = 'R'
            elif c == 'green':
                tags[i] = 'G'
            elif c == 'blue':
                tags[i] = 'B'
        # 若仍有空标签，按常见顺序补全
        if all(t == '' for t in tags):
            if count >= 5:
                tags = ['R','G','B','RE','NIR'][:count]
            elif count == 4:
                tags = ['R','G','RE','NIR']
        return tags


def save_float32_geotiff_full_res(data_float32, transform, crs, path, compress=None):
    """保存不降采样的 float32 单波段 GeoTIFF，用于高清版输出。

    - 完全保留输入数组的高宽和 transform，不做重采样/缩放；
    - 仅设置基本 profile，可选 compress（如 'LZW'、'DEFLATE' 等）。
    """
    arr = np.asarray(data_float32, dtype=np.float32)
    h, w = arr.shape
    profile = {
        'driver': 'GTiff',
        'width': w,
        'height': h,
        'count': 1,
        'dtype': rasterio.float32,
        'crs': crs,
        'transform': transform,
    }
    if compress:
        profile['compress'] = compress
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(arr, 1)
    report_stats('save_float32_geotiff_full_res', arr)
    save_tfw(transform, path)
    try:
        save_prj(path, WGS84_WKT)
    except Exception:
        pass
    return path


def build_zip_from_files(
        base_dir: str,
        rel_paths: list[str],
        zip_path: str,
        *,
        arcname_overrides: dict[str, str] | None = None,
    ) -> str:
    """根据给定的相对路径列表，在 base_dir 下查找文件并打成 ZIP。
    额外能力：如果 rel_paths 里包含 tif/tiff，会自动把同目录同 stem 的 sidecar 一起打包：
      .tfw .prj .ovr .aux.xml .xml .json
    """
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)

    # 你希望强制一起的“同名不同后缀”
    side_exts = [".tfw", ".prj", ".ovr", ".xml", ".json"]
    # 特殊后缀：xxx.tif.aux.xml（不是同 stem 的简单后缀）
    aux_suffix = ".aux.xml"

    arcname_overrides = {
        str(key).replace('\\', '/'): str(value).replace('\\', '/')
        for key, value in (arcname_overrides or {}).items()
    }
    abs_files: dict[str, str] = {}  # abs_path -> arcname

    def _arcname(rel_path: str) -> str:
        normalized = str(rel_path).replace('\\', '/')
        return arcname_overrides.get(normalized, normalized)

    def _add_file(abs_p: str, arcname: str):
        if abs_p and os.path.isfile(abs_p):
            abs_files[os.path.realpath(abs_p)] = arcname.replace("\\", "/")

    for rel in rel_paths:
        if not rel:
            continue
        abs_p = os.path.join(base_dir, rel)
        if not os.path.isfile(abs_p):
            continue

        arcname = _arcname(rel)
        _add_file(abs_p, arcname)

        # ---- 自动补 sidecars（同目录同 stem）----
        p = Path(abs_p)
        ext_lower = p.suffix.lower()
        stem = p.stem
        parent = p.parent

        # 只要是 tif/tiff，就带上常见 sidecars
        if ext_lower in (".tif", ".tiff"):
            # 1) foo.tfw / foo.prj / foo.ovr / foo.xml / foo.json
            for ext in side_exts:
                cand = parent / f"{stem}{ext}"
                if cand.is_file():
                    rel_cand = os.path.relpath(str(cand), base_dir).replace("\\", "/")
                    _add_file(str(cand), _arcname(rel_cand))

            # 2) foo.tif.aux.xml / foo.tiff.aux.xml
            cand_aux = parent / f"{p.name}{aux_suffix}"  # 注意这里是 “foo.tif.aux.xml”
            if cand_aux.is_file():
                rel_cand = os.path.relpath(str(cand_aux), base_dir).replace("\\", "/")
                _add_file(str(cand_aux), _arcname(rel_cand))

    if not abs_files:
        raise ValueError("没有可打包的文件，已跳过 ZIP 生成")

    # 生成 zip
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for abs_p, arcname in abs_files.items():
            zf.write(abs_p, arcname)

    return zip_path

from pathlib import Path
import shutil

SIDE_EXTS = {".tfw", ".prj", ".ovr", ".aux.xml", ".xml", ".json"}

def force_group_sidecars(output_dir: str):
    root = Path(output_dir)

    # 记录每个 tif 的“归属目录”
    tif_home = {}
    for tif in root.rglob("*.tif"):
        tif_home[tif.stem] = tif.parent
    for tif in root.rglob("*.tiff"):
        tif_home[tif.stem] = tif.parent

    # 把同 stem 的 sidecar 全部搬到 tif 同目录
    for p in root.rglob("*"):
        if not p.is_file():
            continue

        name_lower = p.name.lower()
        if name_lower.endswith(".aux.xml"):
            base = p.name[:-len(".aux.xml")]  # 变成 xxx.tif 或 xxx.tiff
            stem = Path(base).stem  # 进一步变成 xxx
            ext = ".aux.xml"
        else:
            stem = p.stem
            ext = p.suffix.lower()

        if stem in tif_home and ext in SIDE_EXTS:
            target = tif_home[stem] / p.name
            if p.parent != tif_home[stem]:
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    target.unlink()
                shutil.move(str(p), str(target))


def save_float32_geotiff_size_capped(
    data_float32,
    transform,
    crs,
    path: str,
    *,
    desired_gsd_m: float = 2.0,
    max_pixels: int = 1_000_000,
    max_bytes: int = 10 * 1024 * 1024,
    compress: str | None = 'DEFLATE',
    max_iters: int = 8,
) -> str:
    """保存一个 float32 单波段 GeoTIFF，并尽量把文件大小控制在 max_bytes 以内。

    思路（务实、稳定优先）：
    1) 先按 desired_gsd_m/max_pixels 生成候选 GeoTIFF（复用 save_float32_geotiff_for_dji 的缩放逻辑）；
    2) 若文件大小 > max_bytes，则逐步减小 max_pixels（例如按 0.6 的倍率衰减），重复写入直到达到大小要求；
    3) 每次写入都保持 .tfw/.prj sidecar 一起生成，便于打包/第三方识别。

    说明：
    - 文件大小受数据分布、压缩方式、块大小等影响，严格 10MB 需要 "写出来再看"。
    - 这里使用最多 max_iters 次迭代，避免在极端输入下无限循环。
    """
    logger = logging.getLogger('nyygfx')

    # 确保输出目录存在
    os.makedirs(os.path.dirname(path), exist_ok=True)

    # 迭代写入到最终 path（每次覆盖），用文件大小判断是否满足
    current_max_pixels = int(max(1, max_pixels))
    for i in range(max_iters):
        save_float32_geotiff_for_dji(
            np.asarray(data_float32, dtype=np.float32),
            transform,
            crs,
            path,
            desired_gsd_m=desired_gsd_m,
            max_pixels=current_max_pixels,
            compress=compress,
        )

        try:
            size = os.path.getsize(path)
        except OSError:
            size = None

        if size is not None:
            logger.info(
                '[size-cap] wrote %s size=%.2fMB (limit=%.2fMB) max_pixels=%d iter=%d/%d',
                os.path.basename(path),
                size / (1024 * 1024),
                max_bytes / (1024 * 1024),
                current_max_pixels,
                i + 1,
                max_iters,
            )

        if size is not None and size <= max_bytes:
            return path

        # 再降一档：优先减少像素数（对大小最敏感）
        next_max_pixels = int(current_max_pixels * 0.6)
        if next_max_pixels >= current_max_pixels:
            next_max_pixels = current_max_pixels - 1
        if next_max_pixels <= 1:
            break
        current_max_pixels = next_max_pixels

    # 达不到也返回最后一次的结果（至少有一个可用文件）；调用方可在 metadata/日志看到大小
    return path
