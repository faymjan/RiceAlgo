"""file_utils: RGB-only 项目所需的最小文件工具集。

说明
- 这个仓库是 RGB-only 版本；此前清理多光谱/模型流程时，`file_utils.py` 应保留。
- 当前实现覆盖项目中被调用的函数：
  - 重投影到 WGS84
  - 输出目录创建
  - RGB 裁剪（按田块边界）
  - GeoTIFF/TFW/PRJ 保存
  - 颜色映射与简单统计
  - 基于相对路径打包 ZIP

注意
- 为单测与服务端流程稳定性，写入默认开启 LZW 压缩。
"""

from __future__ import annotations

import logging
import os
import sys
import zipfile
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.warp import calculate_default_transform, reproject
from rasterio.mask import mask
import geopandas as gpd
from rasterio.transform import Affine
from rasterio.crs import CRS

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from algorithm_runtime.bounded_raster import (
    MemoryExecutionContract,
    copy_bands_windowed,
    plan_for_dataset,
    write_array_windowed,
)
from algorithm_runtime.result_manifest import atomic_write_json
from result_manifest import (
    RGB_METADATA_ARTIFACT_FIELDS,
    logical_input_reference,
)

logger = logging.getLogger("nyygfx")

WGS84_WKT = (
    'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563,'
    'AUTHORITY["EPSG","7030"]],AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0,'
    'AUTHORITY["EPSG","8901"]],UNIT["degree",0.0174532925199433,'
    'AUTHORITY["EPSG","9122"]],AUTHORITY["EPSG","4326"]]'
)


def ensure_output_dir(cfg) -> str:
    """确保输出目录存在并返回路径。"""
    os.makedirs(cfg.output_dir, exist_ok=True)
    return cfg.output_dir


def reproject_to_wgs84(input_tif: str, output_tif: str) -> str:
    """将影像重投影到 EPSG:4326（落盘中间结果，可能较大）。"""
    with rasterio.open(input_tif) as src:
        dst_crs = CRS.from_epsg(code=4326)  # type: ignore[arg-type]
        transform, width, height = calculate_default_transform(
            src.crs, dst_crs, src.width, src.height, *src.bounds
        )
        profile = src.profile.copy()
        profile.update(
            crs="EPSG:4326",
            transform=transform,
            width=width,
            height=height,
        )
        # 避免巨幅影像写出超过 4GB：交给 GDAL 自行选择 BigTIFF
        profile.setdefault("BIGTIFF", "IF_SAFER")
        with rasterio.open(output_tif, "w", **profile) as dst:
            for b in range(1, src.count + 1):
                reproject(
                    source=rasterio.band(src, b),
                    destination=rasterio.band(dst, b),
                    src_transform=src.transform,
                    src_crs=src.crs,
                    dst_transform=transform,
                    dst_crs="EPSG:4326",
                    resampling=Resampling.nearest,
                )
    return output_tif


def warp_rgb_to_wgs84_preview(
    tif_path: str,
    *,
    target_max_pixels: int = 1_000_000,
    resampling: Resampling = Resampling.bilinear,
) -> tuple[dict[str, np.ndarray], Affine, rasterio.crs.CRS]:
    """将输入 RGB 真实重投影到 EPSG:4326，并控制输出像素数量（不落盘大中间文件）。

    适用场景：测试/大图加速时也要“真实 4326”，但不想生成巨大的 *_wgs84.tif。

    返回: ({'red','green','blue'}, dst_transform, dst_crs)
    """
    dst_crs = CRS.from_epsg(code=4326)  # type: ignore[arg-type]
    with rasterio.open(tif_path) as src:
        if src.crs is None:
            raise ValueError(f"输入影像缺少 CRS，无法重投影到 EPSG:4326: {tif_path}")
        if src.count < 3:
            raise ValueError(f"RGB-only 输入要求至少 3 个波段，但 count={src.count}: {tif_path}")

        # 计算输出到 EPSG:4326 的默认 transform/shape
        dst_transform, dst_width, dst_height = calculate_default_transform(
            src.crs,
            dst_crs,
            src.width,
            src.height,
            *src.bounds,
        )

        # sanity check: EPSG:4326 bounds must look like lon/lat degrees
        from rasterio.transform import array_bounds as _array_bounds

        def _bounds_ok(b) -> bool:
            # rasterio.transform.array_bounds returns: (west, south, east, north)
            w, s, e, n = b
            return (
                -180.0 <= w <= 180.0
                and -180.0 <= e <= 180.0
                and -90.0 <= s <= 90.0
                and -90.0 <= n <= 90.0
            )

        b0 = _array_bounds(dst_height, dst_width, dst_transform)
        if not _bounds_ok(b0):
            raise ValueError(
                f"重投影计算得到的 EPSG:4326 bounds 异常（疑似 CRS/transform 错误）: {b0}. "
                f"src.crs={src.crs} src.bounds={src.bounds} src.transform={src.transform}"
            )

        # 控制输出像素数量：必要时提高像素大小（降低分辨率）
        px = int(dst_width) * int(dst_height)
        if px > target_max_pixels and dst_width > 0 and dst_height > 0:
            scale = (px / float(target_max_pixels)) ** 0.5
            new_width = max(1, int(dst_width / scale))
            new_height = max(1, int(dst_height / scale))

            # 重新计算一个与原 dst_transform 对齐、分辨率更粗的 transform。
            # 等价于：new_transform = old_transform * scale(sx, sy)
            # 这里不用右乘（rasterio 未来版本会限制），手动放大像素尺寸即可。
            sx = dst_width / new_width
            sy = dst_height / new_height
            dst_transform = Affine(
                dst_transform.a * sx,
                dst_transform.b * sx,
                dst_transform.c,
                dst_transform.d * sy,
                dst_transform.e * sy,
                dst_transform.f,
            )
            dst_width, dst_height = new_width, new_height

            b1 = _array_bounds(dst_height, dst_width, dst_transform)
            if not _bounds_ok(b1):
                raise ValueError(
                    f"重投影降采样后 EPSG:4326 bounds 异常: {b1}. "
                    f"(sx={sx}, sy={sy}) src.crs={src.crs}"
                )

        # IMPORTANT (DJI compatibility + stability):
        # - Some datasets have no explicit nodata.
        # - Using dst_nodata=np.nan can result in a fully-NaN destination
        #   depending on GDAL/rasterio build and nodata/mask interactions.
        # We therefore use 0 as nodata for warp output (RGB is 0..255 anyway).
        out = {
            'red': np.zeros((dst_height, dst_width), dtype=np.float32),
            'green': np.zeros((dst_height, dst_width), dtype=np.float32),
            'blue': np.zeros((dst_height, dst_width), dtype=np.float32),
        }

        for idx, key in enumerate(('red', 'green', 'blue'), start=1):
            reproject(
                source=rasterio.band(src, idx),
                destination=out[key],
                src_transform=src.transform,
                src_crs=src.crs,
                dst_transform=dst_transform,
                dst_crs=dst_crs,
                resampling=resampling,
                dst_nodata=0.0,
            )

    return out, dst_transform, dst_crs


def crop_multi_band_by_field_boundary_rgb(
    tif_path: str,
    boundary_path: str,
) -> tuple[dict[str, np.ndarray], rasterio.Affine, object]:
    """按田块边界裁剪 RGB（三波段）。

    关键约定
    - 若边界 shp 的 CRS 与影像 CRS 不一致，会自动将边界重投影到影像 CRS 再裁剪。
    - 若裁剪结果为空或无有效像元，将抛出更明确的异常，便于定位 faycn.shp/影像是否相交。

    返回:
      (bands_dict, transform, crs)
      bands_dict: {'red':2d,'green':2d,'blue':2d}
    """
    gdf = gpd.read_file(boundary_path)
    if gdf.empty:
        raise ValueError(f"边界文件无要素: {boundary_path}")

    with rasterio.open(tif_path) as src:
        if src.crs is None:
            raise ValueError(f"影像缺少 CRS，无法与边界对齐裁剪: {tif_path}")

        # CRS 对齐：将边界重投影到影像 CRS（mask 要求 geom 与 raster 在同一 CRS）
        try:
            if gdf.crs is not None and src.crs is not None and gdf.crs != src.crs:
                gdf_use = gdf.to_crs(src.crs)
            else:
                gdf_use = gdf
        except Exception as e:
            raise ValueError(f"边界 CRS 重投影失败: gdf.crs={gdf.crs} -> src.crs={src.crs}: {e}")

        geoms = [geom.__geo_interface__ for geom in gdf_use.geometry if geom is not None]
        if not geoms:
            raise ValueError(f"边界文件几何为空: {boundary_path}")

        # 只读取 1/2/3 波段（RGB-only 约束）
        out_image, out_transform = mask(src, geoms, crop=True, indexes=(1, 2, 3))
        if out_image is None or out_image.size == 0:
            raise ValueError("裁剪结果为空（边界与影像可能无交集）")

        red = out_image[0].astype(np.float32, copy=False)
        green = out_image[1].astype(np.float32, copy=False)
        blue = out_image[2].astype(np.float32, copy=False)

        # 若全 0 且原图有值，通常意味着 mask 失败/无交集
        if (red.size > 0) and (np.nanmax(red) == 0.0) and (np.nanmax(green) == 0.0) and (np.nanmax(blue) == 0.0):
            # 这里不直接判死刑（影像也可能真的全黑），但给更清晰提示
            logger.warning('裁剪结果 RGB 全为 0，可能边界无交集或 CRS 不匹配：tif=%s shp=%s src.crs=%s shp.crs=%s', tif_path, boundary_path, src.crs, gdf.crs)

        return {"red": red, "green": green, "blue": blue}, out_transform, src.crs


def report_stats(name: str, arr: np.ndarray) -> tuple[float, float]:
    arr = np.asarray(arr)
    if arr.size == 0:
        return float("nan"), float("nan")
    vmin = float(np.nanmin(arr))
    vmax = float(np.nanmax(arr))
    logger.info("[栅格统计] %s min=%s max=%s dtype=%s shape=%s", name, vmin, vmax, arr.dtype, arr.shape)
    return vmin, vmax


def apply_colormap(
    arr: np.ndarray,    cmap_name: str | object = "viridis",
    min_val: float | None = None,
    max_val: float | None = None,
) -> np.ndarray:
    """把 2D 数组映射为 RGB(uint8) 预览图。"""
    import matplotlib

    a = np.asarray(arr, dtype=np.float32)
    mask = np.isfinite(a)
    if not mask.any():
        return np.zeros((a.shape[0], a.shape[1], 3), dtype=np.uint8)

    vmin = float(np.nanmin(a[mask])) if min_val is None else float(min_val)
    vmax = float(np.nanmax(a[mask])) if max_val is None else float(max_val)
    report_stats("apply_colormap_input", a)

    if vmax - vmin < 1e-12:
        norm = np.zeros_like(a, dtype=np.float32)
    else:
        norm = (a - vmin) / (vmax - vmin)
    norm = np.clip(norm, 0.0, 1.0)
    norm[~mask] = 0.0

    # matplotlib 3.7+: prefer matplotlib.colormaps.get_cmap
    if hasattr(cmap_name, '__call__'):
        cmap = cmap_name
    else:
        try:
            cmap = matplotlib.colormaps.get_cmap(cmap_name)
        except Exception:
            import matplotlib.cm as cm

            cmap = cm.get_cmap(cmap_name)

    rgba = cmap(norm)  # float [0,1]
    rgb = (rgba[..., :3] * 255.0).astype(np.uint8)
    report_stats("apply_colormap_uint8_R", rgb[..., 0])
    return rgb


def _crs_to_wkt(crs) -> str | None:
    """Best-effort CRS->WKT conversion for writing .prj."""
    if crs is None:
        return None
    try:
        # rasterio CRS
        if hasattr(crs, 'to_wkt'):
            return crs.to_wkt()
    except Exception:
        pass
    # common string cases: 'EPSG:4326'
    try:
        s = str(crs)
        if s.upper() in ('EPSG:4326', '4326'):
            return WGS84_WKT
    except Exception:
        pass
    return None


def ensure_sidecar_world_files(tif_path: str, transform, crs) -> tuple[str | None, str | None]:
    """Create .tfw and (if possible) .prj next to a GeoTIFF."""
    tfw_path = None
    prj_path = None
    try:
        tfw_path = save_tfw(transform, tif_path)
    except Exception:
        logger.exception('写入 TFW 失败: %s', tif_path)
    try:
        wkt = _crs_to_wkt(crs)
        if wkt:
            prj_path = save_prj(tif_path, wkt)
    except Exception:
        logger.exception('写入 PRJ 失败: %s', tif_path)
    return tfw_path, prj_path


def _write_geotiff_float32(
    data: np.ndarray,
    transform,
    crs,
    path: str,
    compress: str | None = "LZW",
) -> str:
    data = np.asarray(data, dtype=np.float32)
    profile = {
        "driver": "GTiff",
        "height": data.shape[0],
        "width": data.shape[1],
        "count": 1,
        "dtype": "float32",
        "crs": crs,
        "transform": transform,
    }
    if compress:
        profile["compress"] = compress
    with rasterio.open(path, "w", **profile) as dst:
        contract = MemoryExecutionContract.from_environment(
            live_input_bands=1,
            input_itemsize=np.dtype(data.dtype).itemsize,
            live_compute_arrays=0,
            live_output_arrays=1,
            output_itemsize=4,
        )
        plan = plan_for_dataset(dst, contract=contract)
        write_array_windowed(dst, data, band_index=1, plan=plan)

    # Always write world files next to the tif so consumers can find them.
    ensure_sidecar_world_files(path, transform, crs)
    return path


def save_float32_geotiff_for_dji(
    data: np.ndarray,
    transform,
    crs,
    path: str,
    target_max_pixels: int = 1_000_000,
    compress: str | None = None,
) -> str:
    """保存 float32 GeoTIFF（必要时降采样，防止文件过大）。

    DJI 兼容约定
    - data/ 样例为非压缩 GeoTIFF；部分 DJI/飞控链路对 LZW 压缩兼容较差。
    - 因此这里默认 compress=None（不压缩）。
    """
    arr = np.asarray(data, dtype=np.float32)
    report_stats("save_float32_geotiff_for_dji_input", arr)

    h, w = arr.shape
    if h * w > target_max_pixels:
        scale = (target_max_pixels / float(h * w)) ** 0.5
        new_h = max(1, int(h * scale))
        new_w = max(1, int(w * scale))

        # 使用 rasterio 的 out_shape 进行降采样（更轻依赖）
        with rasterio.io.MemoryFile() as mem:
            profile = {
                "driver": "GTiff",
                "height": h,
                "width": w,
                "count": 1,
                "dtype": "float32",
                "crs": crs,
                "transform": transform,
            }
            with mem.open(**profile) as ds:
                ds.write(arr, 1)
                resized = ds.read(
                    1,
                    out_shape=(new_h, new_w),
                    resampling=Resampling.bilinear,
                ).astype(np.float32)
                # 更新 transform
                scale_x = w / new_w
                scale_y = h / new_h
                # Keep top-left corner fixed: new_transform = old_transform * scale
                new_transform = transform * Affine.scale(scale_x, scale_y)

        report_stats("save_float32_geotiff_for_dji_resized", resized)
        return _write_geotiff_float32(resized, new_transform, crs, path, compress=compress)

    report_stats("save_float32_geotiff_for_dji_resized", arr)
    return _write_geotiff_float32(arr, transform, crs, path, compress=compress)


def save_float32_geotiff_full_res(
    data: np.ndarray,
    transform,
    crs,
    path: str,
    compress: str | None = None,
) -> str:
    """保存 float32 GeoTIFF（全分辨率）。"""
    return _write_geotiff_float32(data, transform, crs, path, compress=compress)


def save_tfw(transform, tif_path: str) -> str:
    """写入 TFW（与 tif 同名）。

    兼容约定
    - 标准 TFW 为 6 行（a,b,d,e,c,f）。
    - 本项目历史输出在 6 行之后额外追加 2 行：width 与 height（像素列数/行数）。
      data/prescription_033009.tfw 即为该 8 行格式。
    """
    tfw_path = os.path.splitext(tif_path)[0] + ".tfw"
    # transform: Affine(a,b,c,d,e,f)
    with open(tfw_path, "w", encoding="utf-8") as f:
        f.write(f"{transform.a}\n")
        f.write(f"{transform.b}\n")
        f.write(f"{transform.d}\n")
        f.write(f"{transform.e}\n")
        f.write(f"{transform.c}\n")
        f.write(f"{transform.f}\n")

        # 追加宽高（非标准，但为兼容历史产物）
        try:
            import rasterio

            with rasterio.open(tif_path) as src:
                f.write(f"{src.width}\n")
                f.write(f"{src.height}\n")
        except Exception:
            # 如果写 width/height 失败，不影响 6 行标准 worldfile 的使用
            pass

    return tfw_path


def save_prj(path_without_ext: str, wkt_text: str) -> str:
    prj_path = os.path.splitext(path_without_ext)[0] + ".prj"
    with open(prj_path, "w", encoding="utf-8") as f:
        f.write(wkt_text)
    return prj_path


def save_analysis_metadata(cfg, out_dir: str, stats: dict) -> str:
    """保存 metadata.json。"""
    p = os.path.join(out_dir, "metadata.json")
    portable_stats = dict(stats)
    result_root = Path(out_dir).expanduser().resolve()
    for field, expected_name in RGB_METADATA_ARTIFACT_FIELDS.items():
        candidate = result_root / expected_name
        portable_stats[field] = (
            expected_name if candidate.is_file() and not candidate.is_symlink() else None
        )
    payload = {
        "field_boundary_path": logical_input_reference(getattr(cfg, "field_boundary_path", None)),
        "multi_band_path": logical_input_reference(getattr(cfg, "multi_band_path", None)),
        "Ns": getattr(cfg, "Ns", None),
        "DAT": getattr(cfg, "DAT", None),
        "x_mode": getattr(cfg, "x_mode", None),
        "pnc_scale": getattr(cfg, "pnc_scale", None),
        "stats": portable_stats,
    }
    atomic_write_json(p, payload)
    return p


def build_zip_from_files(out_dir: str, rel_files: list[str], zip_path: str) -> str:
    """将 out_dir 下的若干相对路径文件打包为 zip。"""
    out_dir_p = Path(out_dir)
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for rel in rel_files:
            if not rel:
                continue
            src = out_dir_p / rel
            if not src.exists():
                continue
            z.write(str(src), arcname=rel)
    return zip_path


def load_multi_band(tif_path: str) -> dict[str, np.ndarray]:
    """RGB-only 读取函数（历史兼容名）。

    约定：输入必须为 3 波段 GeoTIFF（或至少前 3 个波段为 RGB）。
    返回：{'red','green','blue'} 的 2D float32。
    """
    with rasterio.open(tif_path) as src:
        if src.count < 3:
            raise ValueError(f"RGB-only 输入要求至少 3 个波段，但当前 count={src.count}: {tif_path}")
        if src.count != 3:
            # 强约束：彻底禁止多光谱/多余波段进入流程
            raise ValueError(f"仅支持 RGB 三波段影像（count=3），但当前 count={src.count}: {tif_path}")
        arr = src.read((1, 2, 3)).astype(np.float32, copy=False)
    return {'red': arr[0], 'green': arr[1], 'blue': arr[2]}


def crop_multi_band_by_field_boundary(
    tif_path: str,
    boundary_path: str,
):
    """RGB-only 裁剪函数（历史兼容名）。

    仅支持/输出 RGB 三波段，与 crop_multi_band_by_field_boundary_rgb 等价。
    """
    return crop_multi_band_by_field_boundary_rgb(tif_path, boundary_path)


def auto_crop_rgb_by_valid_mask(
    tif_path: str,
    *,
    max_pixels: int = 1_000_000,
    nodata_threshold: int = 3,
    min_component_area_px: int = 2_000,
) -> tuple[dict[str, np.ndarray], rasterio.Affine, object]:
    """Auto-crop RGB by extracting the largest valid-data component.

    Contract
    - Input: RGB GeoTIFF with a correct CRS/transform.
    - Output: (bands_dict, transform, crs) where bands are float32 arrays.

    Heuristics
    - A pixel is 'valid' if (R+G+B) > nodata_threshold.
    - Downsample is applied to keep compute cheap; transform is adjusted accordingly.
    - Keep the largest connected component and crop to its bounding box.

    Notes
    - This is a lightweight ROI finder, not a semantic field boundary detector.
    - It works well for mosaics with large no-data borders/transparent regions.
    """

    with rasterio.open(tif_path) as src:
        if src.crs is None:
            raise ValueError(f"输入影像缺少 CRS，无法自动裁剪: {tif_path}")
        if src.count < 3:
            raise ValueError(f"RGB-only 输入需要至少 3 个波段: {tif_path}")

        h, w = src.height, src.width
        px = int(h) * int(w)

        # Determine downsampled shape
        if px > max_pixels:
            scale = (max_pixels / float(px)) ** 0.5
            out_h = max(1, int(h * scale))
            out_w = max(1, int(w * scale))
        else:
            out_h, out_w = h, w

        rgb = src.read((1, 2, 3), out_shape=(3, out_h, out_w), resampling=Resampling.bilinear)
        rgb = np.asarray(rgb, dtype=np.float32)

        # Adjust transform for downsampling
        scale_x = w / out_w
        scale_y = h / out_h
        ds_transform = src.transform * Affine.scale(scale_x, scale_y)

        valid = (rgb[0] + rgb[1] + rgb[2]) > float(nodata_threshold)

        # Morphological cleanup (optional)
        try:
            from scipy.ndimage import binary_opening, binary_closing

            valid = binary_closing(binary_opening(valid, iterations=1), iterations=2)
        except Exception:
            # If scipy isn't available, proceed without morphology
            pass

        if not bool(np.any(valid)):
            # fallback: no valid mask detected; return full image at downsampled res
            return {
                'red': rgb[0].astype(np.float32, copy=False),
                'green': rgb[1].astype(np.float32, copy=False),
                'blue': rgb[2].astype(np.float32, copy=False),
            }, ds_transform, src.crs

        # Connected components: keep largest
        try:
            from scipy.ndimage import label

            labeled, n = label(valid)
            if n <= 1:
                keep = valid
            else:
                # count areas
                counts = np.bincount(labeled.ravel())
                counts[0] = 0
                largest = int(np.argmax(counts))
                keep = labeled == largest
                if counts[largest] < int(min_component_area_px):
                    keep = valid
        except Exception:
            keep = valid

        ys, xs = np.where(keep)
        if ys.size == 0 or xs.size == 0:
            return {
                'red': rgb[0].astype(np.float32, copy=False),
                'green': rgb[1].astype(np.float32, copy=False),
                'blue': rgb[2].astype(np.float32, copy=False),
            }, ds_transform, src.crs

        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1

        cropped = rgb[:, y0:y1, x0:x1]

        from rasterio.windows import Window
        from rasterio.windows import transform as window_transform

        win = Window(col_off=x0, row_off=y0, width=(x1 - x0), height=(y1 - y0))
        out_transform = window_transform(win, ds_transform)

        return {
            'red': cropped[0].astype(np.float32, copy=False),
            'green': cropped[1].astype(np.float32, copy=False),
            'blue': cropped[2].astype(np.float32, copy=False),
        }, out_transform, src.crs


def stack_rgb_bands(red_path: str, green_path: str, blue_path: str, output_path: str) -> str:
    """
    将独立的 R、G、B 单波段影像合并为标准的三波段 RGB 影像
    """
    logger.info(f"正在合并单波段文件至: {output_path}")
    with rasterio.open(red_path) as src_r, \
            rasterio.open(green_path) as src_g, \
            rasterio.open(blue_path) as src_b:
        # 以红波段的元数据为基准，修改为 3 波段
        profile = src_r.profile
        profile.update(count=3, dtype='float32', compress='lzw')

        with rasterio.open(output_path, 'w', **profile) as dst:
            contract = MemoryExecutionContract.from_environment(
                live_input_bands=1,
                input_itemsize=max(
                    np.dtype(src_r.dtypes[0]).itemsize,
                    np.dtype(src_g.dtypes[0]).itemsize,
                    np.dtype(src_b.dtypes[0]).itemsize,
                ),
                live_compute_arrays=0,
                live_output_arrays=1,
                output_itemsize=4,
            )
            plan = plan_for_dataset(src_r, contract=contract)
            copy_bands_windowed(
                (src_r, src_g, src_b),
                dst,
                plan=plan,
                cast_dtype=np.float32,
            )

    return output_path

