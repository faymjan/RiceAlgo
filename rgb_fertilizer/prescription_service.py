"""处方图生成服务函数（供网页后端调用）"""
import os
from contextvars import ContextVar
from functools import wraps
import time as _time
import shutil
import tempfile
import logging
from pathlib import Path
import numpy as np
import rasterio
import geopandas as gpd
from rasterio.warp import transform as transform_coords, reproject, Resampling
from shapely.geometry import box, Polygon
from shapely.ops import unary_union
from scipy.ndimage import median_filter
from rasterio.crs import CRS
from pyproj import CRS as PyprojCRS

try:
    import cv2  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    cv2 = None

from config import Config
from file_utils import (
    ensure_output_dir,
    save_float32_geotiff_for_dji,
    save_float32_geotiff_full_res,
    apply_colormap,
    crop_multi_band_by_field_boundary_rgb, save_analysis_metadata,
    save_tfw, save_prj, WGS84_WKT,
    warp_rgb_to_wgs84_preview,
    reproject_to_wgs84 as _reproject_to_wgs84,
    auto_crop_rgb_by_valid_mask,
)
from dji_prescription_contract import (
    CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
    DJI_IMPORT_MODE,
    MACHINE_TIFF_NODATA,
    PRESCRIPTION_MACHINE_RATE_SEMANTICS,
    build_dji_rx_package,
    kg_per_ha_to_kg_per_mu,
    normalize_prescription_rate,
    validate_machine_geotiff,
    write_machine_geotiff,
)
from dose_control import (
    DOSE_CONTROL_AUTO,
    DOSE_CONTROL_USER_RANGE,
    apply_final_rate_mapping,
    resolve_dose_control_request,
)
from processing import compute_rgb_chain, compute_nr_from_nni, is_valid_nni_for_nr
from processing import compute_rgb_full_chain, compute_vegetation_indices

import json
from typing import Any, List, Tuple
from log_utils import setup_logger
from exceptions import AppError, ErrorCode
from algorithm_runtime.bounded_raster import (
    TempStorageContract,
    TemporaryRasterWorkspace,
    exact_quantiles_disk_backed,
    estimate_temp_storage_bytes,
    legacy_randomstate_choice_indices,
    median_filter_array_disk_backed,
    crop_raster_to_disk_backed_arrays,
)

# (removed unused: textwrap, reportlab imports, Normalize/Rectangle)

# 新增用于保存预览 PNG 的依赖
import matplotlib
import matplotlib.pyplot as plt  # 轻量使用，仅保存 PNG
import matplotlib.colors as mcolors

# 全局配置中文字体，优先使用常见 Windows 中文字体，避免中文标题和说明显示为方块
try:
    matplotlib.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'DejaVu Sans']
    matplotlib.rcParams['axes.unicode_minus'] = False
except Exception:
    # 如果字体配置失败，不影响主体计算逻辑
    pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
logger = logging.getLogger("nyygfx")
PRESCRIPTION_GIS_CMAP_NAME = 'agri_vibrant'
PRESCRIPTION_GIS_CMAP = mcolors.LinearSegmentedColormap.from_list(
    PRESCRIPTION_GIS_CMAP_NAME,
    ['#38A800', '#8BD100', '#FFFF00', '#FF8000', '#FF0000']
)
PRESCRIPTION_LEGEND_GRADIENT = 'linear-gradient(to top, #38A800, #8BD100, #FFFF00, #FF8000, #FF0000)'
RGB_NNI_UNAVAILABLE_POLICY = 'UNIFORM_BASELINE'
_RGB_BOUNDED_WORKSPACE: ContextVar[str | None] = ContextVar(
    "rgb_bounded_workspace",
    default=None,
)


def _rgb_temp_root() -> Path:
    """Return the approved RGB service temp root, never an implicit OS root."""

    configured = os.environ.get("SMART_RASTER_TEMP_ROOT")
    default_root = os.path.join(BASE_DIR, "resources", "tmp")
    return Path(configured or default_root).expanduser().resolve()


# 将专题图与报告生成拆分为独立模块（高内聚低耦合）。
# Backward-compatible re-export: tests and older callers monkeypatch/use this.
from thematic import render_thematic_figure as render_thematic_figure  # noqa: F401


# Backward-compatible re-export: tests and older callers monkeypatch/use this.
# Keep the signature stable: (input_tif, output_tif) -> output_tif.

def _pdf_worker(res_dict, stat_dict, out_path):
    """在子进程内生成 PDF，避免主线程/主进程死锁。"""
    from reporting import generate_analysis_report
    generate_analysis_report(result=res_dict, stats=stat_dict, output_dir=out_path)

def reproject_to_wgs84(input_tif: str, output_tif: str) -> str:
    return _reproject_to_wgs84(input_tif, output_tif)


def _normalize_pred_to_01(pred: np.ndarray) -> tuple[np.ndarray, dict]:
    """将模型输出 pred 归一化到 [0,1]，返回 (pred_norm, stats)。"""
    pred = np.asarray(pred, dtype=np.float32)
    mask = np.isfinite(pred)
    if not mask.any():
        raise ValueError('模型预测 pred 在田块内全为非有限值，无法归一化。')
    raw_min = float(np.nanmin(pred[mask]))
    raw_max = float(np.nanmax(pred[mask]))
    raw_mean = float(np.nanmean(pred[mask]))
    if raw_max - raw_min > 1e-6:
        pred_norm = (pred - raw_min) / (raw_max - raw_min)
        pred_norm = np.clip(pred_norm, 0.0, 1.0).astype(np.float32)
        used_fallback = False
    else:
        pred_norm = np.full_like(pred, 0.5, dtype=np.float32)
        used_fallback = True
        logger.debug('pred 范围极小，使用 0.5 作为归一化近似值')
    nmask = np.isfinite(pred_norm)
    norm_min = float(np.nanmin(pred_norm[nmask]))
    norm_max = float(np.nanmax(pred_norm[nmask]))
    norm_mean = float(np.nanmean(pred_norm[nmask]))
    stats = {
        'raw_min': raw_min,
        'raw_max': raw_max,
        'raw_mean': raw_mean,
        'norm_min': norm_min,
        'norm_max': norm_max,
        'norm_mean': norm_mean,
        'used_fallback': used_fallback,
    }
    logger.info("[归一化] pred raw min/max/mean=%.4f/%.4f/%.4f", raw_min, raw_max, raw_mean)
    logger.info("[归一化] pred_norm min/max/mean=%.4f/%.4f/%.4f, fallback=%s", norm_min, norm_max, norm_mean, used_fallback)
    return pred_norm, stats


def _median_smooth_float32(arr: np.ndarray, ksize: int = 7) -> np.ndarray:
    """对 float32 栅格做中值滤波，优先 OpenCV，失败时回退 SciPy。"""
    arr32 = np.asarray(arr, dtype=np.float32)
    kernel = int(ksize)
    if kernel % 2 == 0:
        kernel += 1
    if cv2 is not None:
        try:
            cv2_mod = cv2
            return cv2_mod.medianBlur(arr32, kernel)  # type: ignore[union-attr]
        except Exception:
            logger.debug('OpenCV medianBlur 失败，回退到 SciPy median_filter', exc_info=True)
    return median_filter(arr32, size=kernel)

# 新增: 通用唯一值打印帮忙函数
def _debug_unique(logger, title, arr, max_show=15):
     try:
         flat = np.asarray(arr).reshape(-1)
         flat = flat[np.isfinite(flat)]
         uniq = np.unique(flat)
         cnt = uniq.size
         sample = uniq[:max_show]
         more = '…' if cnt > max_show else ''
         logger.info(f"DEBUG | {title} unique_count={cnt} sample={sample}{more}")
     except Exception as e:
         logger.info(f"DEBUG | {title} unique 检查失败: {e}")

def _summarize_nni(nni: np.ndarray) -> dict[str, Any]:
    """对 NNI 做轻量统计，写入 stats/metadata。

    - 仅统计有限值；
    - 若没有任何有限值，返回 None。
    """
    if isinstance(nni, np.memmap):
        stats = _rgb_array_stats(nni)
        return {
            'nni_min': stats['min'],
            'nni_max': stats['max'],
            'nni_mean': stats['mean'],
            'nni_unique_count': stats['unique_count'],
        }
    arr = np.asarray(nni, dtype=np.float32)
    mask = np.isfinite(arr)
    if not mask.any():
        return {
            'nni_min': None,
            'nni_max': None,
            'nni_mean': None,
            'nni_unique_count': 0,
        }
    vals = arr[mask]
    uniq = np.unique(vals)
    return {
        'nni_min': float(np.nanmin(vals)),
        'nni_max': float(np.nanmax(vals)),
        'nni_mean': float(np.nanmean(vals)),
        'nni_unique_count': int(uniq.size),
    }


def _generate_boundary_shp(tif_path):
    with rasterio.open(tif_path) as src:
        bounds = src.bounds; crs = src.crs
    geom = box(bounds.left, bounds.bottom, bounds.right, bounds.top)
    gdf = gpd.GeoDataFrame({'geometry':[geom]}, crs=crs)
    shp_path = tif_path.rsplit('.',1)[0] + '_boundary.shp'
    gdf.to_file(shp_path)
    return shp_path

def _classify_prescription(fert_img, levels, mode="kmeans"):
    bounded_workspace = _RGB_BOUNDED_WORKSPACE.get()
    if bounded_workspace is not None:
        return _classify_prescription_disk_backed(
            fert_img,
            levels,
            mode=mode,
            workspace=bounded_workspace,
        )
    flat = fert_img.reshape(-1,1)
    valid = ~np.isnan(flat[:,0])
    vals = flat[valid]
    # 新增: 输入数据多样性调试
    if vals.size == 0:
        logger.debug("_classify_prescription 输入全部 NaN, 返回全 -1")
    else:
        vmin = float(np.nanmin(vals)); vmax = float(np.nanmax(vals))
        uniq = np.unique(vals)
        logger.debug("_classify_prescription 输入统计: min=%.6f max=%.6f unique_count=%d", vmin, vmax, uniq.size)
        if uniq.size <= 1:
            logger.debug("_classify_prescription 只有一个唯一值, 聚类可能退化")
    if levels<=0:
        raise ValueError("levels 必须>=1")

    if mode=='kmeans':
        from sklearn.cluster import KMeans
        # 新增: 先检查有效值的唯一数量，避免 distinct clusters < n_clusters 的 ConvergenceWarning
        if vals.size == 0:
            level_map = np.full(fert_img.shape, -1, dtype=np.int32)
            thresholds = []
            logger.debug("_classify_prescription 无有效像元, 返回全 -1")
            return level_map, thresholds
        uniq_vals = np.unique(vals)
        uniq_count = uniq_vals.size
        if uniq_count <= 1:
            # 所有像元数值几乎相同，无法做有效聚类，统一归为 0 级
            logger.debug("_classify_prescription 唯一值数量<=1, 直接输出单一等级0, 跳过 KMeans")
            level_map = np.zeros(fert_img.shape, dtype=np.int32)
            thresholds = [float(uniq_vals[0])] if uniq_count == 1 else []
            return level_map, thresholds

        k = min(levels, uniq_count)
        try:
            import os
            os.environ['OMP_NUM_THREADS'] = '1'
            # 🚀 核心修复：把 (M, 1) 的二维矩阵彻底拍扁成一维 (M,)
            # 只有纯一维数组才能安全进入 np.random.choice 和 np.digitize
            vals_1d = vals.flatten()

            fit_vals = vals_1d
            if vals_1d.size > 20000:
                # Preserve the historical global ``np.random.choice`` result
                # and state transition without its O(valid_pixels) RAM
                # permutation.  The permutation is disk-backed and the fitted
                # feature vector remains capped at the legacy 20,000 samples.
                permutation_bytes = int(vals_1d.size) * np.dtype(np.int64).itemsize
                with TemporaryRasterWorkspace(
                    root=_rgb_temp_root(),
                    prefix="rgb_legacy_sample_",
                    required_bytes=permutation_bytes,
                    temp_contract=TempStorageContract.from_environment(),
                ) as sample_workspace:
                    selected_indices = legacy_randomstate_choice_indices(
                        vals_1d.size,
                        20000,
                        workspace=sample_workspace.path,
                        rng=np.random,
                    )
                    fit_vals = vals_1d[selected_indices]

            # sklearn 的 KMeans 要求输入必须是二维矩阵，所以我们用 reshape(-1, 1) 包装回去
            km = KMeans(n_clusters=k, random_state=0, n_init='auto').fit(fit_vals.reshape(-1, 1))
            centers = np.asarray(getattr(km, 'cluster_centers_', []), dtype=np.float32).flatten()

            # 对中心点排序
            order = np.argsort(centers)
            sorted_centers = centers[order]

            # 极速分级：直接用中点一刀切
            if k > 1:
                midpoints = (sorted_centers[:-1] + sorted_centers[1:]) / 2.0
                ranked = np.digitize(vals_1d, midpoints).astype(np.int32)
            else:
                ranked = np.zeros(vals_1d.shape, dtype=np.int32)

            labels = np.full(flat.shape[0], -1, dtype=np.int32)
            labels[valid] = ranked
            level_map = labels.reshape(fert_img.shape)
            thresholds = sorted_centers

        except Exception as e:
            print(f"KMeans 聚类过程发生异常: {e}")
            raise
    elif mode=='quantile':
        # 按分位数进行分级，让各档面积尽量均衡
        import numpy as _np
        if vals.size == 0:
            level_map = np.full(fert_img.shape, -1, dtype=np.int32)
            thresholds = []
        else:
            qs = _np.linspace(0, 1, levels + 1)
            quantiles = _np.quantile(vals, qs)
            thresholds = quantiles[1:-1]  # 去掉两端，保留 levels-1 个边界
            # 只对 valid 像元做 digitize，NaN 像元保持 -1
            labels = _np.full(flat.shape[0], -1, dtype=_np.int32)
            labels[valid] = _np.digitize(flat[valid, 0], thresholds, right=True)
            level_map = labels.reshape(fert_img.shape)
        logger.debug("quantile 分级完成: thresholds=%s", thresholds)
    elif mode=='equal':
        vmin=float(np.nanmin(vals)); vmax=float(np.nanmax(vals))
        thresholds = np.linspace(vmin, vmax, levels+1)[1:-1]
        # 只对 valid 像元做 digitize，NaN 像元保持 -1
        labels = np.full(flat.shape[0], -1, dtype=np.int32)
        labels[valid] = np.digitize(flat[valid, 0], thresholds, right=True)
        level_map = labels.reshape(fert_img.shape)
        logger.debug("equal 分级完成: thresholds=%s", thresholds)
    else:
        raise ValueError(f"未知分级模式: {mode}")
    return level_map, thresholds


def _classify_prescription_disk_backed(
    fert_img: np.ndarray,
    levels: int,
    *,
    mode: str,
    workspace: str | os.PathLike[str],
    chunk_items: int = 1_000_000,
):
    """Bounded-RAM equivalent of the legacy RGB classifier.

    Finite values are compacted in row-major order on disk, preserving the
    exact legacy sampling population.  KMeans sees the same selected values;
    quantile mode uses an exact external merge sort; labels are written
    directly to an int32 memmap.
    """

    if int(levels) <= 0:
        raise ValueError("levels 必须>=1")
    root = os.fspath(workspace)
    os.makedirs(root, exist_ok=True)
    flat = np.asarray(fert_img).reshape(-1)
    chunk = max(1, int(chunk_items))

    value_handle, value_path = tempfile.mkstemp(prefix="rgb_valid_", suffix=".f32", dir=root)
    os.close(value_handle)
    values = np.memmap(value_path, mode="w+", dtype=np.float32, shape=(flat.size,))
    valid_count = 0
    minimum = float("inf")
    maximum = float("-inf")
    distinct: set[float] = set()
    for start in range(0, flat.size, chunk):
        stop = min(flat.size, start + chunk)
        block = np.asarray(flat[start:stop], dtype=np.float32)
        selected = block[np.isfinite(block)]
        if selected.size:
            values[valid_count : valid_count + selected.size] = selected
            valid_count += int(selected.size)
            minimum = min(minimum, float(np.min(selected)))
            maximum = max(maximum, float(np.max(selected)))
            if len(distinct) <= int(levels):
                for value in selected:
                    distinct.add(float(value))
                    if len(distinct) > int(levels):
                        break
    values.flush()

    label_handle, label_path = tempfile.mkstemp(prefix="rgb_labels_", suffix=".i32", dir=root)
    os.close(label_handle)
    labels = np.memmap(label_path, mode="w+", dtype=np.int32, shape=np.asarray(fert_img).shape)
    labels_flat = labels.reshape(-1)
    for start in range(0, labels_flat.size, chunk):
        labels_flat[start : min(labels_flat.size, start + chunk)] = -1

    if valid_count == 0:
        labels.flush()
        return labels, []
    if len(distinct) == 1:
        thresholds = [minimum]
        boundaries = np.asarray([], dtype=np.float32)
    elif mode == "kmeans":
        from sklearn.cluster import KMeans

        k = min(int(levels), len(distinct))
        fit_values = values[:valid_count]
        if valid_count > 20_000:
            selected_indices = legacy_randomstate_choice_indices(
                valid_count,
                20_000,
                workspace=root,
                rng=np.random,
            )
            fit_values = np.asarray(values[selected_indices], dtype=np.float32)
        km = KMeans(n_clusters=k, random_state=0, n_init="auto").fit(
            np.asarray(fit_values, dtype=np.float32).reshape(-1, 1)
        )
        centers = np.asarray(km.cluster_centers_, dtype=np.float32).reshape(-1)
        thresholds = centers[np.argsort(centers)]
        boundaries = (
            (thresholds[:-1] + thresholds[1:]) / np.float32(2.0)
            if k > 1
            else np.asarray([], dtype=np.float32)
        )
    elif mode == "quantile":
        qs = np.linspace(0.0, 1.0, int(levels) + 1)
        quantile_root = os.path.join(root, f"rgb_quantile_{os.getpid()}_{id(labels)}")
        os.makedirs(quantile_root, exist_ok=False)
        quantile_values = exact_quantiles_disk_backed(
            values[:valid_count],
            qs,
            workspace=quantile_root,
            chunk_items=chunk,
        )
        thresholds = quantile_values[1:-1]
        boundaries = np.asarray(thresholds)
    elif mode == "equal":
        thresholds = np.linspace(minimum, maximum, int(levels) + 1)[1:-1]
        boundaries = np.asarray(thresholds)
    else:
        raise ValueError(f"未知分级模式: {mode}")

    for start in range(0, flat.size, chunk):
        stop = min(flat.size, start + chunk)
        block = np.asarray(flat[start:stop], dtype=np.float32)
        finite = np.isfinite(block)
        if len(distinct) == 1:
            ranked = np.zeros(int(np.count_nonzero(finite)), dtype=np.int32)
        else:
            ranked = np.digitize(block[finite], boundaries, right=(mode != "kmeans")).astype(np.int32)
        label_block = labels_flat[start:stop]
        label_block[finite] = ranked
    labels.flush()
    return labels, thresholds


def _rgb_memmap(
    workspace: str | os.PathLike[str],
    name: str,
    shape: tuple[int, int],
    dtype=np.float32,
) -> np.memmap:
    path = os.path.join(os.fspath(workspace), f"{name}_{os.getpid()}_{time_ns()}.{np.dtype(dtype).name}")
    return np.memmap(path, mode="w+", dtype=dtype, shape=shape)


def time_ns() -> int:
    """Small indirection kept local so temp names remain collision-free."""

    return int(_time.time_ns())


def _rgb_tiles(shape: tuple[int, int], tile_shape: tuple[int, int] = (512, 512)):
    height, width = shape
    tile_height, tile_width = tile_shape
    for row0 in range(0, height, tile_height):
        row1 = min(height, row0 + tile_height)
        for col0 in range(0, width, tile_width):
            col1 = min(width, col0 + tile_width)
            yield slice(row0, row1), slice(col0, col1)


def _rgb_persist_bands(
    bands: dict[str, np.ndarray], workspace: str | os.PathLike[str]
) -> dict[str, np.memmap]:
    shape = np.asarray(bands["red"]).shape
    persisted: dict[str, np.memmap] = {}
    for name in ("red", "green", "blue"):
        target = _rgb_memmap(workspace, f"rgb_source_{name}", shape)
        source = np.asarray(bands[name])
        for rows, cols in _rgb_tiles(shape):
            target[rows, cols] = np.asarray(source[rows, cols], dtype=np.float32)
        target.flush()
        persisted[name] = target
    return persisted


def _rgb_bbox_bands_disk_backed(
    raster_path: str, workspace: str | os.PathLike[str]
) -> tuple[dict[str, np.memmap], object, object]:
    with rasterio.open(raster_path) as source:
        arrays = [
            _rgb_memmap(workspace, f"rgb_source_{name}", (source.height, source.width))
            for name in ("red", "green", "blue")
        ]
        for rows, cols in _rgb_tiles((source.height, source.width)):
            window = rasterio.windows.Window(
                cols.start, rows.start, cols.stop - cols.start, rows.stop - rows.start
            )
            block = source.read((1, 2, 3), window=window, out_dtype=np.float32)
            for band_index, target in enumerate(arrays):
                target[rows, cols] = block[band_index]
        for target in arrays:
            target.flush()
        return dict(zip(("red", "green", "blue"), arrays)), source.transform, source.crs


def _rgb_array_stats(array: np.ndarray) -> dict[str, float | int | None]:
    count = 0
    total = 0.0
    minimum = float("inf")
    maximum = float("-inf")
    distinct: set[float] = set()
    exact_distinct = True
    for rows, cols in _rgb_tiles(array.shape):
        block = np.asarray(array[rows, cols], dtype=np.float32)
        values = block[np.isfinite(block)]
        if not values.size:
            continue
        count += int(values.size)
        total += float(np.sum(values, dtype=np.float64))
        minimum = min(minimum, float(np.min(values)))
        maximum = max(maximum, float(np.max(values)))
        if exact_distinct:
            distinct.update(float(value) for value in np.unique(values))
            if len(distinct) > 100_000:
                distinct.clear()
                exact_distinct = False
    return {
        "count": count,
        "min": minimum if count else None,
        "max": maximum if count else None,
        "mean": total / count if count else None,
        "unique_count": len(distinct) if exact_distinct else -1,
    }


def _rgb_value_counts(array: np.ndarray, valid_mask: np.ndarray | None = None) -> dict[float, int]:
    counts: dict[float, int] = {}
    for rows, cols in _rgb_tiles(array.shape):
        block = np.asarray(array[rows, cols], dtype=np.float32)
        valid = np.isfinite(block)
        if valid_mask is not None:
            valid &= np.asarray(valid_mask[rows, cols], dtype=bool)
        values, frequencies = np.unique(block[valid], return_counts=True)
        for value, frequency in zip(values, frequencies):
            key = float(value)
            counts[key] = counts.get(key, 0) + int(frequency)
    return counts


def _rgb_level_means(values: np.ndarray, labels: np.ndarray, level_count: int) -> list[float]:
    totals = np.zeros(int(level_count), dtype=np.float64)
    counts = np.zeros(int(level_count), dtype=np.int64)
    for rows, cols in _rgb_tiles(values.shape):
        value_block = np.asarray(values[rows, cols], dtype=np.float32)
        label_block = np.asarray(labels[rows, cols], dtype=np.int32)
        for level in range(int(level_count)):
            selected = value_block[label_block == level]
            if selected.size:
                totals[level] += np.sum(selected, dtype=np.float64)
                counts[level] += selected.size
    return [float(totals[level] / counts[level]) for level in range(int(level_count)) if counts[level]]


def _rgb_count_true(mask: np.ndarray) -> int:
    return sum(
        int(np.count_nonzero(np.asarray(mask[rows, cols], dtype=bool)))
        for rows, cols in _rgb_tiles(mask.shape)
    )


def _rgb_raster_max_abs_difference(path: str, reference: np.ndarray) -> float:
    maximum = 0.0
    with rasterio.open(path) as dataset:
        for rows, cols in _rgb_tiles(reference.shape):
            window = rasterio.windows.Window(
                cols.start, rows.start, cols.stop - cols.start, rows.stop - rows.start
            )
            actual = dataset.read(1, window=window)
            expected = np.asarray(reference[rows, cols], dtype=np.float32)
            difference = np.abs(actual - expected)
            finite = difference[np.isfinite(difference)]
            if finite.size:
                maximum = max(maximum, float(np.max(finite)))
    return maximum


def _rgb_preview_sample(array: np.ndarray, max_dimension: int = 1500) -> np.ndarray:
    height, width = array.shape
    step = max(1, int(np.ceil(max(height, width) / float(max_dimension))))
    return np.asarray(array[::step, ::step], dtype=np.float32)


def _rgb_float32_disk_copy(
    array: np.ndarray,
    workspace: str | os.PathLike[str],
    name: str,
    *,
    negative_to_nan: bool = False,
) -> np.memmap:
    output = _rgb_memmap(workspace, name, array.shape)
    for rows, cols in _rgb_tiles(array.shape):
        block = np.asarray(array[rows, cols], dtype=np.float32)
        if negative_to_nan:
            block = np.where(block < 0, np.nan, block).astype(np.float32, copy=False)
        output[rows, cols] = block
    output.flush()
    return output


def _rgb_build_prescription_disk_backed(
    fert_img: np.ndarray,
    crop_mask: np.ndarray,
    level_map: np.ndarray | None,
    level_rates: list[float],
    *,
    workspace: str | os.PathLike[str],
    skip_classification: bool,
    global_min: float | None,
    global_max: float | None,
    default_rate: float | None,
    dose_control_request: dict[str, Any],
) -> tuple[np.memmap, np.memmap, np.memmap, dict[str, Any], dict[float, int], int]:
    """Map labels and final dose control without materializing raster-sized RAM arrays."""

    shape = fert_img.shape
    prescription = _rgb_memmap(workspace, "rgb_prescription", shape)
    if skip_classification:
        for rows, cols in _rgb_tiles(shape):
            prescription[rows, cols] = np.asarray(fert_img[rows, cols], dtype=np.float32)
    else:
        rates = np.asarray(level_rates, dtype=np.float32)
        for rows, cols in _rgb_tiles(shape):
            labels = np.asarray(level_map[rows, cols], dtype=np.int32)
            block = np.zeros(labels.shape, dtype=np.float32)
            valid_labels = (labels >= 0) & (labels < rates.size)
            block[valid_labels] = rates[labels[valid_labels]]
            prescription[rows, cols] = block

    if global_min is not None or global_max is not None:
        clip_min = float(global_min) if global_min is not None else float("-inf")
        clip_max = float(global_max) if global_max is not None else float("inf")
        if clip_min > clip_max:
            raise ValueError(f"global_min({clip_min}) 大于 global_max({clip_max})")
        for rows, cols in _rgb_tiles(shape):
            fert_img[rows, cols] = np.clip(fert_img[rows, cols], clip_min, clip_max)
            prescription[rows, cols] = np.clip(prescription[rows, cols], clip_min, clip_max)

    counts = _rgb_value_counts(prescription)
    default_rate_pixels = 0
    if default_rate is not None:
        if len(counts) <= 1:
            for rows, cols in _rgb_tiles(shape):
                prescription[rows, cols] = np.float32(default_rate)
            default_rate_pixels = int(prescription.size)
        else:
            for rows, cols in _rgb_tiles(shape):
                block = prescription[rows, cols]
                missing = ~np.isfinite(block)
                if np.any(missing):
                    block[missing] = np.float32(default_rate)
                    default_rate_pixels += int(np.count_nonzero(missing))
        counts = _rgb_value_counts(prescription)

    machine_mask = _rgb_memmap(workspace, "rgb_machine_mask", shape, np.bool_)
    auto_rates = _rgb_memmap(workspace, "rgb_auto_rates", shape)
    auto_count = 0
    auto_total = 0.0
    auto_minimum = float("inf")
    auto_maximum = float("-inf")
    for rows, cols in _rgb_tiles(shape):
        values = np.asarray(prescription[rows, cols], dtype=np.float32)
        valid = np.asarray(crop_mask[rows, cols], dtype=bool) & np.isfinite(values)
        if np.any(values[valid] < 0.0):
            raise ValueError("machine prescription contains negative rates")
        converted = np.full(values.shape, np.float32(MACHINE_TIFF_NODATA), dtype=np.float32)
        converted[valid] = values[valid] / np.float32(15.0)
        auto_rates[rows, cols] = converted
        machine_mask[rows, cols] = valid
        selected = converted[valid]
        if selected.size:
            auto_count += int(selected.size)
            auto_total += float(np.sum(selected, dtype=np.float64))
            auto_minimum = min(auto_minimum, float(np.min(selected)))
            auto_maximum = max(auto_maximum, float(np.max(selected)))
    if not auto_count:
        raise ValueError("machine prescription has no valid pixels")
    auto_summary = {
        "min_rate_kg_per_mu": auto_minimum,
        "mean_rate_kg_per_mu": auto_total / auto_count,
        "max_rate_kg_per_mu": auto_maximum,
    }

    machine_rates = _rgb_memmap(workspace, "rgb_machine_rates", shape)
    if dose_control_request["mode"] == DOSE_CONTROL_AUTO:
        for rows, cols in _rgb_tiles(shape):
            block = np.asarray(auto_rates[rows, cols], dtype=np.float32)
            machine_rates[rows, cols] = np.where(
                block != np.float32(MACHINE_TIFF_NODATA), block, np.nan
            )
        mapping = {"method": "AUTO_IDENTITY", "mapping_degenerate": False}
    else:
        requested = dose_control_request["requested"]
        target_min = float(requested["min_rate_kg_per_mu"])
        target_max = float(requested["max_rate_kg_per_mu"])
        source_span = auto_maximum - auto_minimum
        mapping_degenerate = source_span <= 1e-9
        for rows, cols in _rgb_tiles(shape):
            source = np.asarray(auto_rates[rows, cols], dtype=np.float32)
            valid = np.asarray(machine_mask[rows, cols], dtype=bool)
            output = np.full(source.shape, np.nan, dtype=np.float32)
            if mapping_degenerate:
                output[valid] = np.float32((target_min + target_max) / 2.0)
            elif target_min == target_max:
                output[valid] = np.float32(target_min)
            else:
                output[valid] = (
                    target_min
                    + ((source[valid].astype(np.float64) - auto_minimum) / source_span)
                    * (target_max - target_min)
                ).astype(np.float32)
            machine_rates[rows, cols] = output
            prescription_block = prescription[rows, cols]
            prescription_block[:] = np.where(valid, output * np.float32(15.0), np.nan)
        mapping = {
            "method": "MONOTONIC_FINAL_RATE_MAPPING",
            "source_min_rate_kg_per_mu": auto_minimum,
            "source_max_rate_kg_per_mu": auto_maximum,
            "mapping_degenerate": mapping_degenerate,
            "requested_constant": target_min == target_max,
        }

    actual_stats = _rgb_array_stats(machine_rates)
    actual_summary = {
        "min_rate_kg_per_mu": actual_stats["min"],
        "mean_rate_kg_per_mu": actual_stats["mean"],
        "max_rate_kg_per_mu": actual_stats["max"],
    }
    trace = {
        **dose_control_request,
        "policy": "MONOTONIC_FINAL_RATE_MAPPING",
        "mapping": mapping,
        "auto": auto_summary,
        "actual": actual_summary,
        "zone_map_preserved": True,
        "spatial_order_preserved": True,
    }
    for array in (prescription, machine_mask, auto_rates, machine_rates):
        array.flush()
    return prescription, machine_mask, machine_rates, trace, _rgb_value_counts(prescription, machine_mask), default_rate_pixels


def _rgb_compute_chain_disk_backed(
    bands: dict[str, np.ndarray],
    *,
    workspace: str | os.PathLike[str],
    cfg,
    skip_classification: bool,
) -> dict[str, np.ndarray | bool | str | None]:
    """Run the legacy RGB formula chain with tile-only RAM intermediates."""

    shape = np.asarray(bands["red"]).shape
    agb = _rgb_memmap(workspace, "rgb_agb", shape)
    pnc = _rgb_memmap(workspace, "rgb_pnc", shape)
    nni = _rgb_memmap(workspace, "rgb_nni", shape)
    exg_index = _rgb_memmap(workspace, "rgb_exg_index", shape)
    vari = _rgb_memmap(workspace, "rgb_vari", shape)
    crop_mask = _rgb_memmap(workspace, "rgb_crop_mask", shape, np.bool_)

    for rows, cols in _rgb_tiles(shape):
        red = np.asarray(bands["red"][rows, cols], dtype=np.float32)
        green = np.asarray(bands["green"][rows, cols], dtype=np.float32)
        blue = np.asarray(bands["blue"][rows, cols], dtype=np.float32)
        block_agb, block_pnc, _block_nc, block_nni = compute_rgb_chain(
            red,
            green,
            blue,
            x_mode=cfg.x_mode,
            pnc_scale=cfg.pnc_scale,
            veg_index_mode=getattr(cfg, "veg_index_mode", "exg"),
        )
        block_indices = compute_vegetation_indices(red, green, blue)
        block_crop = ((np.float32(2.0) * green - red - blue) > np.float32(0.05)) & np.isfinite(block_nni)
        agb[rows, cols] = block_agb
        pnc[rows, cols] = block_pnc
        nni[rows, cols] = block_nni
        exg_index[rows, cols] = block_indices["exg"]
        vari[rows, cols] = block_indices["vari"]
        crop_mask[rows, cols] = block_crop

    nni_stats = _rgb_array_stats(nni)
    nni_usable = bool(
        nni_stats["count"]
        and float(nni_stats["max"]) - float(nni_stats["min"]) >= 1e-5
    )
    if nni_usable:
        nni_invalid_reason = None
    elif not nni_stats["count"]:
        nni_invalid_reason = "NNI 全为无效值"
    else:
        nni_invalid_reason = f"NNI 变幅过小 ({float(nni_stats['max']) - float(nni_stats['min']):.6f})"

    if not nni_usable:
        # NNI=1 is the existing neutral point in the Nr equation, so Nr=Ns.
        # Keep the executable baseline prescription without inventing spatial
        # variation from pixel coordinates, noise, or a visualization gradient.
        for rows, cols in _rgb_tiles(shape):
            nni[rows, cols] = np.float32(1.0)

    nr_filled = _rgb_memmap(workspace, "rgb_nr_filled", shape)
    fert_filled = _rgb_memmap(workspace, "rgb_fert_filled", shape)
    nr_sum = 0.0
    fert_sum = 0.0
    valid_count = 0
    nitrogen_fraction = np.float32(cfg.nitrogen_fraction)
    for rows, cols in _rgb_tiles(shape):
        nni_block = np.asarray(nni[rows, cols], dtype=np.float32)
        try:
            nr_block = compute_nr_from_nni(
                nni_block,
                cfg.Ns,
                cfg.DAT,
                crop_variety=getattr(cfg, "crop_variety", "general"),
            )
        except TypeError:
            try:
                nr_block = compute_nr_from_nni(
                    nni_block, cfg.Ns, cfg.DAT, getattr(cfg, "crop_variety", "general")
                )
            except TypeError:
                nr_block = compute_nr_from_nni(nni_block, cfg.Ns, cfg.DAT)
        valid = np.asarray(crop_mask[rows, cols], dtype=bool)
        fert_block = nr_block / nitrogen_fraction
        selected_nr = nr_block[valid]
        selected_fert = fert_block[valid]
        nr_sum += float(np.sum(selected_nr, dtype=np.float64))
        fert_sum += float(np.sum(selected_fert, dtype=np.float64))
        valid_count += int(selected_nr.size)
        nr_filled[rows, cols] = np.where(valid, nr_block, np.nan)
        fert_filled[rows, cols] = np.where(valid, fert_block, np.nan)
    if valid_count < 10:
        raise AppError(ErrorCode.CROP_MASK_FAILED, "作物提取失败，请检查影像是否为全水面或全黑。", 422)

    nr_mean = np.float32(nr_sum / valid_count)
    fert_mean = np.float32(fert_sum / valid_count)
    for rows, cols in _rgb_tiles(shape):
        valid = np.asarray(crop_mask[rows, cols], dtype=bool)
        nr_filled[rows, cols] = np.where(valid, nr_filled[rows, cols], nr_mean)
        fert_filled[rows, cols] = np.where(valid, fert_filled[rows, cols], fert_mean)

    nr = _rgb_memmap(workspace, "rgb_nr", shape)
    fert = _rgb_memmap(workspace, "rgb_fert", shape)
    median_filter_array_disk_backed(nr_filled, nr, size=7)
    median_filter_array_disk_backed(fert_filled, fert, size=7)
    for rows, cols in _rgb_tiles(shape):
        valid = np.asarray(crop_mask[rows, cols], dtype=bool)
        nr_block = nr[rows, cols]
        fert_block = fert[rows, cols]
        nr_block[~valid] = np.nan
        fert_block[~valid] = np.nan
    for array in (agb, pnc, nni, exg_index, vari, crop_mask, nr, fert):
        array.flush()
    return {
        "agb": agb,
        "pnc": pnc,
        "nni": nni,
        "exg": exg_index,
        "vari": vari,
        "crop_mask": crop_mask,
        "nr": nr,
        "fert": fert,
        "nni_usable": nni_usable,
        "nni_invalid_reason": nni_invalid_reason,
    }


def _derive_level_rates(levels, nr_n_kg_img, nitrogen_fraction, user_rates=None):
    if user_rates:
        return user_rates
    n_min=float(np.nanmin(nr_n_kg_img)); n_max=float(np.nanmax(nr_n_kg_img))
    fert_min=n_min/nitrogen_fraction; fert_max=n_max/nitrogen_fraction
    return list(np.linspace(fert_min, fert_max, levels))


def _estimate_meter_per_pixel(transform, sample_lat=0.0):
    a, b, c, d, e, f = transform[:6]
    lat_center = f if sample_lat == 0.0 else sample_lat
    meters_per_deg_lat = 110574.0
    meters_per_deg_lon = 111320.0 * np.cos(np.deg2rad(lat_center))
    px_size_lon_m = abs(a) * meters_per_deg_lon
    px_size_lat_m = abs(e) * meters_per_deg_lat
    if px_size_lon_m == 0 and px_size_lat_m == 0:
        return 0.0
    return (px_size_lon_m + px_size_lat_m) / 2.0


def _pixel_area_m2(transform):
    """粗略估算单个像素的面积(平方米)，基于经纬度近似."""
    a = abs(transform.a)
    e = abs(transform.e)
    lat = transform.f  # 近似取原点纬度
    meters_per_deg_lat = 110574.0
    meters_per_deg_lon = 111320.0 * np.cos(np.deg2rad(lat))
    return (a * meters_per_deg_lon) * (e * meters_per_deg_lat)


def _grid_footprint_area_m2(height: int, width: int, transform, crs) -> float:
    """Return the physical area of a raster grid footprint in square metres.

    Projected grids use the affine determinant and CRS unit conversion. Geographic
    grids use an ellipsoidal geodesic polygon. This avoids applying a guessed GSD
    to a grid whose CRS already provides a traceable physical area.
    """
    if not crs or height <= 0 or width <= 0:
        return float('nan')
    try:
        parsed_crs = PyprojCRS.from_user_input(crs)
        if parsed_crs.is_projected:
            axes = parsed_crs.axis_info
            x_factor = float(axes[0].unit_conversion_factor) if axes else 1.0
            y_factor = float(axes[1].unit_conversion_factor) if len(axes) > 1 else x_factor
            pixel_native_area = abs((transform.a * transform.e) - (transform.b * transform.d))
            return float(pixel_native_area * width * height * x_factor * y_factor)

        corners = [
            transform * (0, 0),
            transform * (width, 0),
            transform * (width, height),
            transform * (0, height),
        ]
        polygon = Polygon(corners)
        geod = parsed_crs.get_geod()
        area_m2, _ = geod.geometry_area_perimeter(polygon)
        return float(abs(area_m2))
    except Exception:
        logger.warning('无法从栅格网格与 CRS 计算物理面积', exc_info=True)
        return float('nan')


def _geometry_area_m2(geometry, crs) -> float:
    if geometry is None or geometry.is_empty or not crs:
        return float('nan')
    try:
        parsed_crs = PyprojCRS.from_user_input(crs)
        if parsed_crs.is_projected:
            axes = parsed_crs.axis_info
            x_factor = float(axes[0].unit_conversion_factor) if axes else 1.0
            y_factor = float(axes[1].unit_conversion_factor) if len(axes) > 1 else x_factor
            return float(abs(geometry.area) * x_factor * y_factor)
        geod = parsed_crs.get_geod()
        area_m2, _ = geod.geometry_area_perimeter(geometry)
        return float(abs(area_m2))
    except Exception:
        return float('nan')


def _source_area_context(raster_path: str, submitted_boundary_path: str | None = None) -> dict[str, Any]:
    """Measure source footprint, valid pixels, and an optional submitted AOI.

    An alpha band is treated as validity, not as a multispectral channel. If no
    alpha exists, Rasterio's dataset mask is used when it carries validity data;
    otherwise all source pixels are counted as valid.
    """
    context: dict[str, Any] = {
        'raster_footprint_area_ha': None,
        'raster_valid_pixel_area_ha': None,
        'valid_pixel_area_ha': None,
        'submitted_aoi_area_ha': None,
        'requested_aoi_area_ha': None,
        'aoi_raster_intersection_area_ha': None,
        'source_valid_mask_basis': 'UNRESOLVED',
        'submitted_aoi': bool(submitted_boundary_path),
    }
    try:
        with rasterio.open(raster_path) as src:
            footprint_m2 = _grid_footprint_area_m2(src.height, src.width, src.transform, src.crs)
            pixel_area_m2 = footprint_m2 / float(src.height * src.width) if np.isfinite(footprint_m2) else float('nan')
            context['raster_footprint_area_ha'] = footprint_m2 / 10000.0 if np.isfinite(footprint_m2) else None

            alpha_index = None
            try:
                for idx, color in enumerate(src.colorinterp, start=1):
                    if str(getattr(color, 'name', color)).lower() == 'alpha':
                        alpha_index = idx
                        break
            except Exception:
                alpha_index = None

            valid_pixels = 0
            if alpha_index is not None:
                for _, window in src.block_windows(alpha_index):
                    valid_pixels += int(np.count_nonzero(src.read(alpha_index, window=window)))
                context['source_valid_mask_basis'] = 'ALPHA_NONZERO'
            elif src.nodata is not None:
                for _, window in src.block_windows(1):
                    valid_pixels += int(np.count_nonzero(src.dataset_mask(window=window)))
                context['source_valid_mask_basis'] = 'DATASET_MASK_OR_NODATA'
            else:
                valid_pixels = int(src.height * src.width)
                context['source_valid_mask_basis'] = 'ALL_PIXELS_NO_ALPHA_OR_NODATA'

            valid_area_m2 = valid_pixels * pixel_area_m2
            valid_area_ha = valid_area_m2 / 10000.0 if np.isfinite(valid_area_m2) else None
            context['raster_valid_pixel_area_ha'] = valid_area_ha
            context['valid_pixel_area_ha'] = valid_area_ha
            context['raster_valid_pixel_count'] = valid_pixels

            if submitted_boundary_path:
                gdf = gpd.read_file(submitted_boundary_path)
                if gdf.crs is None:
                    context['aoi_measurement_status'] = 'UNRESOLVED_MISSING_CRS'
                else:
                    if src.crs and gdf.crs != src.crs:
                        gdf = gdf.to_crs(src.crs)
                    aoi_geometry = unary_union([geom for geom in gdf.geometry if geom is not None and not geom.is_empty])
                    raster_geometry = box(*src.bounds)
                    aoi_area_m2 = _geometry_area_m2(aoi_geometry, src.crs)
                    intersection_area_m2 = _geometry_area_m2(aoi_geometry.intersection(raster_geometry), src.crs)
                    context['submitted_aoi_area_ha'] = aoi_area_m2 / 10000.0 if np.isfinite(aoi_area_m2) else None
                    context['requested_aoi_area_ha'] = context['submitted_aoi_area_ha']
                    context['aoi_raster_intersection_area_ha'] = intersection_area_m2 / 10000.0 if np.isfinite(intersection_area_m2) else None
                    context['aoi_measurement_status'] = 'MEASURED'
            else:
                context['aoi_measurement_status'] = 'NOT_SUBMITTED'
    except Exception as exc:
        context['source_area_measurement_status'] = 'REVIEW_REQUIRED'
        context['source_area_measurement_error'] = type(exc).__name__
        logger.warning('源栅格面积与有效像元核查失败；结果将保持可解释性限制', exc_info=True)
    else:
        context['source_area_measurement_status'] = 'MEASURED'
    return context


def _classify_by_ranges(fert_img: np.ndarray, level_ranges: List[Tuple[float,float]]):
    """按用户提供的施肥量区间进行分级。
    level_ranges: [(min,max), ...] 按升序无重叠；最大值可==整体最大值。
    返回: level_map(int32, -1 表示 NaN/无效像元), ranges_clean(裁剪后列表), warnings(list)
    """
    bounded_workspace = _RGB_BOUNDED_WORKSPACE.get()
    if bounded_workspace is not None:
        stats = _rgb_array_stats(fert_img)
        vmin = float(stats['min'])
        vmax = float(stats['max'])
        warnings_list = []
        cleaned = []
        for idx, (a, b) in enumerate(level_ranges):
            orig_a, orig_b = a, b
            if a < vmin or b > vmax:
                warnings_list.append(f"范围第{idx+1}段超出边界, 已裁剪到 {max(vmin,a):.4f}-{min(vmax,b):.4f}")
                a = max(vmin, a)
                b = min(vmax, b)
            if a >= b:
                warnings_list.append(f"范围第{idx+1}段无效(起止相同或倒置): {orig_a}-{orig_b}, 已跳过")
                continue
            cleaned.append((a, b))
        if not cleaned:
            return None, [], warnings_list
        level_map = _rgb_memmap(bounded_workspace, 'rgb_manual_labels', fert_img.shape, np.int32)
        last_idx = len(cleaned) - 1
        for rows, cols in _rgb_tiles(fert_img.shape):
            values = np.asarray(fert_img[rows, cols], dtype=np.float32)
            labels = np.full(values.shape, -1, dtype=np.int32)
            for level, (a, b) in enumerate(cleaned):
                selected = (values >= a) & (values < b if level < last_idx else values <= b)
                labels[selected] = level
            labels[(labels == -1) & np.isfinite(values)] = last_idx
            level_map[rows, cols] = labels
        level_map.flush()
        return level_map, cleaned, warnings_list

    warnings_list=[]
    flat=fert_img.reshape(-1)
    vmin=float(np.nanmin(flat)); vmax=float(np.nanmax(flat))
    logger.debug("_classify_by_ranges 输入 fert_img 范围: min=%.6f max=%.6f", vmin, vmax)
    cleaned=[]
    for idx,(a,b) in enumerate(level_ranges):
        orig_a,orig_b=a,b
        if a < vmin or b > vmax:
            warnings_list.append(f"范围第{idx+1}段超出边界, 已裁剪到 {max(vmin,a):.4f}-{min(vmax,b):.4f}")
            a=max(vmin,a); b=min(vmax,b)
        if a>=b:
            warnings_list.append(f"范围第{idx+1}段无效(起止相同或倒置): {orig_a}-{orig_b}, 已跳过")
            continue
        cleaned.append((a,b))
    # 注意：这里不再抛出 ValueError，而是交由上层逻辑根据 cleaned 是否为空决定是报错还是自动回退，
    # 以支持 test_manual_single_range_fallback 中的单区间回退逻辑。
    if not cleaned:
        return None, [], warnings_list
    # 保持 int32，-1 表示 NaN/无效像元，不转 uint8（避免 -1 → 255 溢出）
    level_map = np.full(fert_img.shape, -1, dtype=np.int32)
    for lvl,(a,b) in enumerate(cleaned):
        mask=(fert_img>=a) & (fert_img<b if lvl < len(cleaned)-1 else fert_img<=b)
        level_map[mask]=lvl
    if (level_map==-1).any():  # noqa: numpy any usage
        last_idx=len(cleaned)-1
        level_map[(level_map==-1) & ~np.isnan(fert_img)] = last_idx
    unique_levels, counts = np.unique(level_map, return_counts=True)
    logger.debug("_classify_by_ranges level_map 等级分布: %s", ', '.join([f'level={int(l)} count={int(c)}' for l,c in zip(unique_levels, counts)]))
    return level_map, cleaned, warnings_list


def _build_plan(level_rates, level_counts, fertilizer_type, level_percent):
    """将等级施肥量与像元统计映射为 zone_x -> 信息 的 dict."""
    plan = {}
    if not level_rates:
        return plan
    # level_counts 形如 [(level_idx, count), ...]
    counts_map = {idx: cnt for idx, cnt in (level_counts or [])}
    percent_map = level_percent or {}
    for idx, rate in enumerate(level_rates):
        zone_key = f'zone_{idx+1}'
        rate_kg_per_mu = kg_per_ha_to_kg_per_mu(rate)
        plan[zone_key] = {
            'label': f'等级{idx+1}',
            'fertilizer_type': fertilizer_type,
            'amount': rate_kg_per_mu,
            'rate_basis': 'fertilizer_product_mass_per_area',
            'nutrient_or_product': 'PRODUCT',
            'unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
            'amount_kg_per_mu': rate_kg_per_mu,
            'amount_kg_per_ha': float(rate),
            'amount_kg_per_ha_deprecated': True,
            'conversion_source': 'kg_per_mu = kg_per_ha / 15.0',
            'pixel_count': int(counts_map.get(idx, 0)),
            'percent': float(percent_map.get(str(idx), 0.0))
        }
    return plan


# --- boundary helpers (must be defined before generate_prescription) ---

def _is_boundary_shp_too_large(boundary_path: str, *, max_features: int = 5, max_extent_deg: float = 0.5) -> bool:
    """Heuristic guard against administrative/huge shapefiles.

    Returns True when the boundary looks unsuitable for field-level cropping.

    Rules (best-effort):
    - Too many features => likely admin boundaries / nationwide data.
    - If CRS looks like lon/lat degrees and extent is very large => likely not a field.
    """
    try:
        import fiona  # type: ignore[import-not-found]
        from shapely.geometry import shape
        from shapely.ops import unary_union

        with fiona.open(boundary_path) as src:
            try:
                if len(src) > max_features:
                    return True
            except Exception:
                pass

            geoms = []
            for feat in src:
                if feat.get('geometry'):
                    geoms.append(shape(feat['geometry']))
                if len(geoms) > max_features:
                    return True
            if not geoms:
                return True

            u = unary_union(geoms)
            minx, miny, maxx, maxy = u.bounds

            # Only apply extent-in-degrees check when bounds look like degrees.
            if -180 <= minx <= 180 and -180 <= maxx <= 180 and -90 <= miny <= 90 and -90 <= maxy <= 90:
                if (maxx - minx) > max_extent_deg or (maxy - miny) > max_extent_deg:
                    return True

    except Exception:
        # If we cannot inspect, do not block usage.
        return False

    return False


def _sample_single_band_raster(path: str, lon: float, lat: float) -> dict[str, Any]:
    with rasterio.open(path) as src:
        sample_lon = float(lon)
        sample_lat = float(lat)
        if src.crs and str(src.crs).upper() not in {'EPSG:4326', 'OGC:CRS84'}:
            xs, ys = transform_coords({'init': 'EPSG:4326'}, src.crs, [sample_lon], [sample_lat])
            sample_x = float(xs[0])
            sample_y = float(ys[0])
        else:
            sample_x = sample_lon
            sample_y = sample_lat
        row, col = src.index(sample_x, sample_y)
        if row < 0 or col < 0 or row >= src.height or col >= src.width:
            raise ValueError('查询点不在影像范围内')
        data = next(src.sample([(sample_x, sample_y)]))
        value = float(data[0]) if len(data) else np.nan
        nodata = src.nodata
        if nodata is not None and np.isfinite(value) and np.isclose(value, nodata):
            value = np.nan
        return {
            'path': path,
            'row': int(row),
            'col': int(col),
            'value': (None if not np.isfinite(value) else value),
            'crs': (src.crs.to_string() if src.crs else None),
        }


def sample_pixel_values(
    *,
    multi_band_path: str | None = None,
    lon: float,
    lat: float,
    Ns: float = 100.0,
    DAT: float = 30.0,
    pnc_scale: float = 10.0,
    x_mode: str = 'rb',
    veg_index_mode: str = 'exg',
    crop_variety: str = 'general',
    task_output_dir: str | None = None,
) -> dict[str, Any]:
    """按经纬度查询原始 RGB 与已生成处方结果；若无原图则直接从任务产物采样。"""
    sample_lon = float(lon)
    sample_lat = float(lat)
    sampled_outputs: dict[str, Any] = {}
    for key, name in {
        'agb_raster': 'agb_rgb.tif',
        'pnc_raster': 'pnc_rgb.tif',
        'nni_raster': 'nni_rgb.tif',
        'fertilizer_raster': 'rice_prescription_rgb_dji.tif',
        'nitrogen_raster': 'rice_n_req_rgb.tif',
    }.items():
        p = os.path.join(task_output_dir, name) if task_output_dir else None
        if p and os.path.exists(p):
            try:
                sampled_outputs[key] = _sample_single_band_raster(p, sample_lon, sample_lat)
            except Exception:
                sampled_outputs[key] = {'path': p, 'value': None}

    if not multi_band_path:
        return {
            'coordinate': {
                'lon': sample_lon,
                'lat': sample_lat,
                'row': sampled_outputs.get('fertilizer_raster', {}).get('row'),
                'col': sampled_outputs.get('fertilizer_raster', {}).get('col'),
            },
            'raw_rgb': None,
            'derived': {
                'agb': sampled_outputs.get('agb_raster', {}).get('value'),
                'pnc': sampled_outputs.get('pnc_raster', {}).get('value'),
                'nc': None,
                'nni': sampled_outputs.get('nni_raster', {}).get('value'),
                'recommended_n_kg_ha': sampled_outputs.get('nitrogen_raster', {}).get('value'),
                'exg': None,
                'vari': None,
            },
            'task_outputs': sampled_outputs,
            'summary': {
                'AGB': sampled_outputs.get('agb_raster', {}).get('value'),
                'NNI': sampled_outputs.get('nni_raster', {}).get('value'),
                'suggested_fertilizer_amount': sampled_outputs.get('fertilizer_raster', {}).get('value'),
                'prescription_unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
                'veg_index_mode': veg_index_mode,
            },
        }

    with rasterio.open(multi_band_path) as src:
        if src.count < 3:
            raise ValueError('multi_band_path 必须至少包含 3 个波段(R,G,B)')
        sample_lon = float(lon)
        sample_lat = float(lat)
        if src.crs and str(src.crs).upper() not in {'EPSG:4326', 'OGC:CRS84'}:
            xs, ys = transform_coords({'init': 'EPSG:4326'}, src.crs, [sample_lon], [sample_lat])
            sample_x = float(xs[0])
            sample_y = float(ys[0])
        else:
            sample_x = sample_lon
            sample_y = sample_lat
        row, col = src.index(sample_x, sample_y)
        if row < 0 or col < 0 or row >= src.height or col >= src.width:
            raise ValueError('查询点不在影像范围内')
        rgb = next(src.sample([(sample_x, sample_y)]))
        red = float(rgb[0])
        green = float(rgb[1])
        blue = float(rgb[2])

    red_arr = np.array([[red]], dtype=np.float32)
    green_arr = np.array([[green]], dtype=np.float32)
    blue_arr = np.array([[blue]], dtype=np.float32)
    agb, pnc, nc, nni = compute_rgb_chain(
        red_arr,
        green_arr,
        blue_arr,
        x_mode=x_mode,
        pnc_scale=pnc_scale,
        veg_index_mode=veg_index_mode,
    )
    nr = compute_nr_from_nni(nni, Ns=Ns, DAT=DAT, crop_variety=crop_variety)
    indices = compute_vegetation_indices(red_arr, green_arr, blue_arr)

    derived = {
        'agb': (None if not np.isfinite(agb[0, 0]) else float(agb[0, 0])),
        'pnc': (None if not np.isfinite(pnc[0, 0]) else float(pnc[0, 0])),
        'nc': (None if not np.isfinite(nc[0, 0]) else float(nc[0, 0])),
        'nni': (None if not np.isfinite(nni[0, 0]) else float(nni[0, 0])),
        'recommended_n_kg_ha': (None if not np.isfinite(nr[0, 0]) else float(nr[0, 0])),
        'exg': (None if not np.isfinite(indices['exg'][0, 0]) else float(indices['exg'][0, 0])),
        'vari': (None if not np.isfinite(indices['vari'][0, 0]) else float(indices['vari'][0, 0])),
    }

    sampled_outputs: dict[str, Any] = {}
    if task_output_dir and os.path.isdir(task_output_dir):
        for key, name in {
            'agb_raster': 'agb_rgb.tif',
            'pnc_raster': 'pnc_rgb.tif',
            'nni_raster': 'nni_rgb.tif',
            'fertilizer_raster': 'rice_prescription_rgb_dji.tif',
            'nitrogen_raster': 'rice_n_req_rgb.tif',
        }.items():
            p = os.path.join(task_output_dir, name)
            if os.path.exists(p):
                try:
                    sampled_outputs[key] = _sample_single_band_raster(p, sample_lon, sample_lat)
                except Exception:
                    sampled_outputs[key] = {'path': p, 'value': None}

    fertilizer_amount = None
    if sampled_outputs.get('fertilizer_raster', {}).get('value') is not None:
        fertilizer_amount = sampled_outputs['fertilizer_raster']['value']

    return {
        'coordinate': {
            'lon': sample_lon,
            'lat': sample_lat,
            'row': int(row),
            'col': int(col),
        },
        'raw_rgb': {'red': red, 'green': green, 'blue': blue},
        'derived': derived,
        'task_outputs': sampled_outputs,
        'summary': {
            'AGB': sampled_outputs.get('agb_raster', {}).get('value', derived['agb']),
            'NNI': sampled_outputs.get('nni_raster', {}).get('value', derived['nni']),
            'suggested_fertilizer_amount': fertilizer_amount,
            'prescription_unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
            'veg_index_mode': veg_index_mode,
        },
    }


def compare_growth_periods(
    *,
    previous_tif_path: str,
    current_tif_path: str,
    output_root: str = 'resources/output/',
    Ns: float = 100.0,
    DAT: float = 30.0,
    x_mode: str = 'rb',
    pnc_scale: float = 10.0,
    veg_index_mode: str = 'exg',
    crop_variety: str = 'general',
) -> dict[str, Any]:
    """对同地块双期 RGB 影像做简化对比，输出 delta NNI/推荐差值图。"""
    dat_int = int(DAT)
    current_out = generate_prescription(
        multi_band_path=current_tif_path,
        output_root=output_root,
        Ns=Ns,
        DAT=dat_int,
        x_mode=x_mode,
        pnc_scale=pnc_scale,
        veg_index_mode=veg_index_mode,
        crop_variety=crop_variety,
        skip_classification=True,
    )
    current_dir = current_out.get('output_dir')
    if not current_dir:
        raise ValueError('当前时相结果目录缺失')

    previous_chain = preview_prescription(
        previous_tif_path,
        Ns=Ns,
        DAT=dat_int,
        x_mode=x_mode,
        pnc_scale=pnc_scale,
        veg_index_mode=veg_index_mode,
    )

    with rasterio.open(os.path.join(current_dir, 'nni_rgb.tif')) as cur_nni_src:
        current_nni = cur_nni_src.read(1).astype(np.float32)
        dst_transform = cur_nni_src.transform
        dst_crs = cur_nni_src.crs
        dst_shape = current_nni.shape
        current_bounds = cur_nni_src.bounds

    with rasterio.open(previous_tif_path) as prev_src:
        red = prev_src.read(1).astype(np.float32)
        green = prev_src.read(2).astype(np.float32)
        blue = prev_src.read(3).astype(np.float32)
        prev_chain_maps = compute_rgb_full_chain(
            red,
            green,
            blue,
            Ns=Ns,
            DAT=dat_int,
            x_mode=x_mode,
            pnc_scale=pnc_scale,
            veg_index_mode=veg_index_mode,
            crop_variety=crop_variety,
        )
        prev_nni_native = np.asarray(prev_chain_maps['nni'], dtype=np.float32)
        prev_nr_native = np.asarray(prev_chain_maps['nr'], dtype=np.float32)
        prev_nni = np.full(dst_shape, np.nan, dtype=np.float32)
        prev_nr = np.full(dst_shape, np.nan, dtype=np.float32)
        reproject(
            source=prev_nni_native,
            destination=prev_nni,
            src_transform=prev_src.transform,
            src_crs=prev_src.crs,
            dst_transform=dst_transform,
            dst_crs=dst_crs,
            src_nodata=np.nan,
            dst_nodata=np.nan,
            resampling=Resampling.bilinear,
        )
        reproject(
            source=prev_nr_native,
            destination=prev_nr,
            src_transform=prev_src.transform,
            src_crs=prev_src.crs,
            dst_transform=dst_transform,
            dst_crs=dst_crs,
            src_nodata=np.nan,
            dst_nodata=np.nan,
            resampling=Resampling.bilinear,
        )

    with rasterio.open(os.path.join(current_dir, 'rice_n_req_rgb.tif')) as cur_nr_src:
        current_nr = cur_nr_src.read(1).astype(np.float32)

    delta_nni = (current_nni - prev_nni).astype(np.float32)
    delta_nr = (current_nr - prev_nr).astype(np.float32)
    valid = np.isfinite(delta_nni) & np.isfinite(delta_nr)
    if not valid.any():
        raise ValueError('双期影像无有效重叠区域，无法生成对比结果')

    delta_nni_tif = os.path.join(current_dir, 'delta_nni_rgb.tif')
    delta_fert_tif = os.path.join(current_dir, 'delta_fertilizer_rgb.tif')
    save_float32_geotiff_for_dji(delta_nni, dst_transform, dst_crs, delta_nni_tif)
    save_float32_geotiff_for_dji(delta_nr, dst_transform, dst_crs, delta_fert_tif)

    delta_preview = os.path.join(current_dir, 'delta_nni_preview_rgb.png')
    plt.imsave(
        delta_preview,
        apply_colormap(delta_nni, cmap_name='coolwarm', min_val=float(np.nanmin(delta_nni[valid])), max_val=float(np.nanmax(delta_nni[valid]))),
    )

    comparison = {
        'previous': {
            'path': previous_tif_path,
            'preview': previous_chain,
        },
        'current': {
            'path': current_tif_path,
            'output_dir': current_dir,
        },
        'delta': {
            'nni_mean_change': float(np.nanmean(delta_nni[valid])),
            'nni_min_change': float(np.nanmin(delta_nni[valid])),
            'nni_max_change': float(np.nanmax(delta_nni[valid])),
            'recommended_n_change_mean': float(np.nanmean(delta_nr[valid])),
            'delta_nni_tif': delta_nni_tif,
            'delta_fertilizer_tif': delta_fert_tif,
            'delta_preview_png': delta_preview,
        },
        'bounds': [[float(current_bounds.bottom), float(current_bounds.left)], [float(current_bounds.top), float(current_bounds.right)]],
        'veg_index_mode': veg_index_mode,
    }

    stats = current_out.get('stats') if isinstance(current_out.get('stats'), dict) else {}
    stats['growth_comparison'] = comparison['delta']
    metadata_path = save_analysis_metadata(type('CFG', (), {
        'field_boundary_path': 'dual_date_compare',
        'output_dir': current_dir,
        'Ns': Ns,
        'DAT': dat_int,
        'multi_band_path': current_tif_path,
    })(), current_dir, stats)
    comparison['metadata'] = metadata_path
    return comparison


# --- 核心服务 ---

def generate_prescription(
        multi_band_path,
        output_root="resources/output/",
        fertilizer_type="urea",
        nitrogen_percent=None,
        levels=3,
        level_rates=None,
        classification_mode="kmeans",
        Ns=100.0,
        DAT=30,
        global_min=None,
        global_max=None,
        generate_level_raster=False,
        progress_callback=None,
        level_ranges: List[Tuple[float,float]] | None = None,
        default_rate: float | None = None,
        skip_classification: bool = False,
        x_mode: str | None = None,
        pnc_scale: float | None = None,
        veg_index_mode: str | None = None,
        crop_variety: str = "general",
        boundary_mode: str | None = None,
        field_boundary_path: str | None = None,
        actual_area_mu: float | None = None,
        dose_control_mode: str = DOSE_CONTROL_AUTO,
        min_rate_kg_per_mu: float | None = None,
        max_rate_kg_per_mu: float | None = None,
        min_rate_jin_per_mu: float | None = None,
        max_rate_jin_per_mu: float | None = None,
        dose_min_jin_mu: float | None = None,
        dose_max_jin_mu: float | None = None,
    ):
    # 在函数一开始保存用户输入的区间，便于写入 stats
    level_ranges_input = level_ranges

    dose_control_request = resolve_dose_control_request(
        dose_control_mode,
        min_rate_kg_per_mu=min_rate_kg_per_mu,
        max_rate_kg_per_mu=max_rate_kg_per_mu,
        min_rate_jin_per_mu=min_rate_jin_per_mu,
        max_rate_jin_per_mu=max_rate_jin_per_mu,
        dose_min_jin_mu=dose_min_jin_mu,
        dose_max_jin_mu=dose_max_jin_mu,
    )

    # must be defined early (used by reprojection path)
    is_test_env = bool(
        os.environ.get('SMART_TEST_MODE') == '1'
        or os.environ.get('FAST_MODE') == '1'
        or os.environ.get('PYTEST_CURRENT_TEST')
    )

    # In tests, avoid generating extra heavy artifacts (thematic figures / PDFs / ZIP previews).
    skip_heavy_artifacts = bool(os.environ.get('SMART_TEST_MODE') == '1') or bool(os.environ.get('PYTEST_CURRENT_TEST'))

    fast_mode = (os.environ.get('FAST_MODE') == '1')
    if fast_mode:
        if progress_callback:
            progress_callback(5, 'FAST_MODE: 初始化')
        os.makedirs(output_root, exist_ok=True)
        out_dir = os.path.join(output_root, 'fastmode_output_rgb')
        os.makedirs(out_dir, exist_ok=True)
        # 使用模块级 rasterio
        from rasterio.transform import Affine
        arr = np.full((8,8), 1.23, dtype=np.float32)
        transform = Affine.translation(120.0, 30.0) * Affine.scale(0.0001, -0.0001)
        profile = {'driver':'GTiff','height':arr.shape[0],'width':arr.shape[1],'count':1,'dtype':'float32','crs':'EPSG:4326','transform':transform}
        dummy_tif = os.path.join(out_dir,'dummy_fertilizer_rgb.tif')
        with rasterio.open(dummy_tif,'w',**profile) as dst:
            dst.write(arr,1)
        save_tfw(transform, dummy_tif)
        try: save_prj(dummy_tif, WGS84_WKT)
        except Exception: pass
        fast_auto_machine_values = normalize_prescription_rate(
            arr,
            source_unit='kg/ha',
            valid_mask=np.ones(arr.shape, dtype=bool),
        )
        fast_machine_values, fast_dose_control = apply_final_rate_mapping(
            fast_auto_machine_values,
            np.ones(arr.shape, dtype=bool),
            dose_control_request,
        )
        fast_machine_tif = os.path.join(out_dir, 'rice_prescription_rgb_dji.tif')
        write_machine_geotiff(
            fast_machine_tif,
            fast_machine_values,
            transform,
            'EPSG:4326',
            target_crs='EPSG:4326',
        )
        fast_machine_zip = os.path.join(out_dir, 'prescription_machine.zip')
        build_dji_rx_package(
            fast_machine_tif,
            fast_machine_zip,
            package_basename='rice_prescription_rgb',
        )
        fast_machine_stats = validate_machine_geotiff(fast_machine_tif)
        meta_cfg = type('CFG',(),{
            'field_boundary_path':'FAST_MODE',
            'output_dir':out_dir,
            'Ns':Ns,
            'DAT':DAT,
            # 新增: 为 FAST_MODE 填充一个占位的 multi_band_path，便于 metadata 记录
            'multi_band_path':'FAST_MODE_MULTI_BAND'
        })()
        # 新增: 在 FAST_MODE 下也写入空 fertilizer_plan，避免前端看到 plan=None
        fast_stats = {
            'fast_mode': True,
            'duration_seconds': 0.0,
            'fertilizer_plan': {},
            'prescription_unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
            'rate_semantics': PRESCRIPTION_MACHINE_RATE_SEMANTICS,
            'min_rate_kg_per_mu': fast_machine_stats['min_rate_kg_per_mu'],
            'mean_rate_kg_per_mu': fast_machine_stats['mean_rate_kg_per_mu'],
            'max_rate_kg_per_mu': fast_machine_stats['max_rate_kg_per_mu'],
            'dji_import_mode': DJI_IMPORT_MODE,
            'dji_machine_tiff': fast_machine_stats,
            'dose_control_mode': dose_control_request['mode'],
            'dose_control': fast_dose_control,
            'requested_min_rate_kg_per_mu': (
                (dose_control_request.get('requested') or {}).get('min_rate_kg_per_mu')
            ),
            'requested_max_rate_kg_per_mu': (
                (dose_control_request.get('requested') or {}).get('max_rate_kg_per_mu')
            ),
            'auto_min_rate_kg_per_mu': fast_dose_control['auto']['min_rate_kg_per_mu'],
            'auto_mean_rate_kg_per_mu': fast_dose_control['auto']['mean_rate_kg_per_mu'],
            'auto_max_rate_kg_per_mu': fast_dose_control['auto']['max_rate_kg_per_mu'],
            'actual_min_rate_kg_per_mu': fast_dose_control['actual']['min_rate_kg_per_mu'],
            'actual_mean_rate_kg_per_mu': fast_dose_control['actual']['mean_rate_kg_per_mu'],
            'actual_max_rate_kg_per_mu': fast_dose_control['actual']['max_rate_kg_per_mu'],
            'zone_map_preserved': True,
            'spatial_order_preserved': True,
        }
        save_analysis_metadata(meta_cfg, out_dir, fast_stats)
        if progress_callback:
            progress_callback(100,'FAST_MODE完成')
        # Even in FAST_MODE, return strict download readiness so the UI can keep downloads disabled.
        download_readiness = {
            'strict': True,
            'ok': False,
            'missing': {
                'prescription_main': ['fertilizer_rgb.tif', 'rice_n_req_rgb.tif', 'rice_prescription_nitrogen_rgb.tif'],
                'thematic_maps': ['thematic_*'],
                'indices_and_cluster': ['agb_rgb.tif', 'pnc_rgb.tif', 'nni_rgb.tif', 'cluster_labels_rgb.tif', 'cluster_vis_rgb.png'],
                'meta': ['analysis_report_rgb.pdf'],
            },
            'note': 'FAST_MODE skips most outputs and all ZIP/report generation',
        }
        return {
            'output_dir': out_dir,
            'fertilizer_n_tif': dummy_tif,
            'fertilizer_f_tif': dummy_tif,
            'dji_machine_tif': fast_machine_tif,
            'dji_machine_zip': fast_machine_zip,
            'shapefile': None,
            'colored_tif': None,
            'metadata': os.path.join(out_dir,'metadata.json'),
            'level_raster_uint8': None,
            'stats': fast_stats,
            'fertilizer_plan': {},
            'download_groups': {},
            'zip_bundles': {
                'prescription_machine': (
                    'api/download-pack/prescription_machine/' + os.path.basename(out_dir)
                ),
            },
            'download_readiness': download_readiness,
        }

    """核心服务：根据上传RGB影像与参数生成施肥处方。
    新增:
      global_min/global_max: 对最终每级绝对施肥量的全局范围限制 (kg肥料/ha)。
      generate_level_raster: True 时输出等级 uint8 栅格 (0..levels-1)。
    返回：dict 包含输出文件路径与统计信息。
    """
    start = _time.time()
    # 进度回调兼容层：优先传入 stage，回退到旧版 (pct, msg)
    def _cb(pct, msg, stage=None):
        if not progress_callback:
            return
        try:
            if stage is None:
                progress_callback(int(pct), msg)
                return
            try:
                progress_callback(int(pct), msg, stage)
            except TypeError:
                try:
                    progress_callback(int(pct), msg, stage=stage)
                except TypeError:
                    progress_callback(int(pct), msg)
        except Exception:
            pass

    # Stage 0: 影像读取与预处理 (0% - 30%)
    _cb(2, '初始化分析任务，正在读取配置参数...', 0)

    # 构造配置
    cfg = Config(
        input_dir=os.path.dirname(multi_band_path),
        output_root=output_root,
        Ns=Ns,
        DAT=DAT,
        multi_band_path=multi_band_path,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        levels=levels,
        level_rates=level_rates,
        classification_mode=classification_mode,
        x_mode=(x_mode if x_mode is not None else os.environ.get('SMART_X_MODE', 'rb')),
        pnc_scale=(pnc_scale if pnc_scale is not None else float(os.environ.get('SMART_PNC_SCALE', '10.0'))),
        boundary_mode=(boundary_mode or 'auto'),
        field_boundary_path=field_boundary_path,
        crop_variety=crop_variety,
    )
    cfg.veg_index_mode = (veg_index_mode if veg_index_mode is not None else os.environ.get('SMART_VEG_INDEX_MODE', 'exg'))
    cfg.crop_variety = str(crop_variety or 'general').strip().lower()

    # Backward-compat default:
    # If user didn't specify boundary_mode and we have a boundary file, prefer shp cropping.
    if boundary_mode is None:
        try:
            if cfg.field_boundary_path and os.path.exists(cfg.field_boundary_path) and (not _is_boundary_shp_too_large(cfg.field_boundary_path)):
                cfg.boundary_mode = 'shp'
            else:
                cfg.boundary_mode = 'auto'
        except Exception:
            cfg.boundary_mode = 'auto'

    out_dir = ensure_output_dir(cfg)
    logger = setup_logger(out_dir)
    if not hasattr(logger, 'debug'):
        logger.debug = logger.info  # type: ignore[attr-defined]
    logger.info('开始处方生成: FAST_MODE=%s fertilizer_type=%s levels=%d mode=%s', os.environ.get('FAST_MODE'), cfg.fertilizer_type, cfg.levels, cfg.classification_mode)
    # 全局范围合法性初检
    if global_min is not None and global_max is not None and global_min > global_max:
        raise ValueError(f"global_min({global_min}) 大于 global_max({global_max})")

    # === 边界策略 ===
    # A(默认): auto -> 根据影像有效像元自动裁剪 ROI
    # B: shp  -> 使用用户提供的田块 shp (会对“过大/行政区”做保护性回退到 auto)
    # C: bbox -> 不裁剪/整景（仅外接矩形）

    boundary_mode_eff = str(getattr(cfg, 'boundary_mode', None) or 'auto').lower().strip()

    boundary_path = None
    if boundary_mode_eff in ('shp', 'shape', 'boundary'):
        if cfg.field_boundary_path and os.path.exists(cfg.field_boundary_path):
            # If user explicitly asked for shp cropping, do not auto-fallback just because
            # the shapefile looks "large"; only use the heuristic when mode wasn't explicit.
            if boundary_mode is None and _is_boundary_shp_too_large(cfg.field_boundary_path):
                logger.warning('边界文件过大（疑似行政区边界），已自动回退到 auto 模式: %s', cfg.field_boundary_path)
                boundary_mode_eff = 'auto'
            else:
                boundary_path = cfg.field_boundary_path
        else:
            logger.warning('边界文件缺失，已自动回退到 auto 模式: %s', cfg.field_boundary_path)
            boundary_mode_eff = 'auto'

    if boundary_mode_eff == 'bbox':
        boundary_path = None

    # 若是 shp，保证保存一份 EPSG:4326 的边界（用于 metadata/前端展示；裁剪函数内部仍会对齐 CRS）
    if boundary_path:
        _cb(15, '正在装载田块矢量边界(Shapefile)进行相交分析...', 0)
        gdf_boundary = gpd.read_file(boundary_path)
        if gdf_boundary.crs is None or gdf_boundary.crs.to_string() != 'EPSG:4326':
            boundary_wgs84 = boundary_path.rsplit('.', 1)[0] + '_wgs84.shp'
            gdf_boundary.to_crs('EPSG:4326').to_file(boundary_wgs84)
            boundary_path = boundary_wgs84
        cfg.field_boundary_path = boundary_path
    else:
        cfg.field_boundary_path = None

    # 多波段裁剪 (仅需 RGB)
    if not os.path.exists(multi_band_path):
        raise FileNotFoundError(f"多波段文件不存在: {multi_band_path}")

    # 读取像素上限（必须在后续判断与 warp 调用前定义）
    max_pixels_for_compute = int(os.environ.get('SMART_MAX_PIXELS_FOR_COMPUTE', '1000000'))

    # --- 关键修复：无论是否需要重投影，最终都要在“当前工作 CRS”下裁剪 ---
    orig_multi_band_path = multi_band_path
    source_area_context = _source_area_context(orig_multi_band_path, boundary_path)

    _cb(8, '检测空间坐标系统，准备执行 WGS84 投影对齐...', 0)
    with rasterio.open(multi_band_path) as src:
        src_h, src_w = src.height, src.width
        src_crs_str = src.crs.to_string() if src.crs else None

        def _looks_like_utm_bounds_when_claiming_4326(_src) -> bool:
            """部分数据会错误标注 EPSG:4326，但 bounds 像 UTM 米制坐标（几千/几百万量级）。

            默认策略：仅当 CRS 不是 EPSG:4326 才做重投影。
            但为了应对“错误标注 EPSG:4326”的极端情况，这个检查保留，且仅在显式开启
            SMART_TRUST_CRS_STRICT=0 时启用。
            """
            if str(os.environ.get('SMART_TRUST_CRS_STRICT', '1')).strip() != '0':
                return False
            if not _src.crs or _src.crs.to_string() != 'EPSG:4326':
                return False
            b = _src.bounds
            # lon/lat 合理范围：lon [-180,180], lat [-90,90]
            if (abs(b.left) <= 180 and abs(b.right) <= 180 and abs(b.bottom) <= 90 and abs(b.top) <= 90):
                return False
            # 很可能是 UTM 或其它投影坐标被误标 4326
            return True

        need_reproject = bool(src_crs_str and src_crs_str != 'EPSG:4326') or _looks_like_utm_bounds_when_claiming_4326(src)

    if need_reproject:
        _cb(15, '检测到非标准坐标系，正在将影像重投影至 WGS84 经纬度...', 0)
    else:
        _cb(20, '坐标系校验通过，正在将影像阵列加载至内存...', 0)

    # 统一工作路径：得到一个“可用于裁剪”的 raster 路径（EPSG:4326 或原 CRS）
    work_raster_path = multi_band_path

    if need_reproject:
        if is_test_env or (src_h * src_w > max_pixels_for_compute):
            logger.info('[EPSG:4326] 需要重投影：使用内存 warp 得到 4326 影像后再裁剪')
            bands_wgs84, wgs84_transform, wgs84_crs = warp_rgb_to_wgs84_preview(
                orig_multi_band_path,
                target_max_pixels=max_pixels_for_compute,
                resampling=rasterio.enums.Resampling.bilinear,
            )
            tmp_wgs84_tif = os.path.join(out_dir, '_tmp_wgs84_for_crop.tif')
            stacked = np.stack([bands_wgs84['red'], bands_wgs84['green'], bands_wgs84['blue']], axis=0).astype(np.float32)
            profile = {
                'driver': 'GTiff',
                'height': stacked.shape[1],
                'width': stacked.shape[2],
                'count': 3,
                'dtype': 'float32',
                'crs': wgs84_crs,
                'transform': wgs84_transform,
                'compress': 'LZW',
            }
            profile.setdefault('BIGTIFF', 'IF_SAFER')
            with rasterio.open(tmp_wgs84_tif, 'w', **profile) as dst:
                dst.write(stacked, (1, 2, 3))
            work_raster_path = tmp_wgs84_tif
        else:
            wgs84_path = os.path.join(out_dir, os.path.splitext(os.path.basename(orig_multi_band_path))[0] + '_wgs84.tif')
            if not os.path.exists(wgs84_path):
                logger.info('[EPSG:4326] 需要重投影：落盘 %s', wgs84_path)
                reproject_to_wgs84(orig_multi_band_path, wgs84_path)
            work_raster_path = wgs84_path

    # 最终裁剪：
    # - shp: 按边界裁剪
    # - auto: 按有效像元自动裁剪
    # - bbox: 不裁剪（整景/或已重投影后的整景）
    _cb(22, '执行多波段精确裁剪，提取核心作业区...', 0)
    if boundary_mode_eff == 'bbox':
        _cb(28, '已选择整景模式(BBOX)，正在加载 RGB 波段...', 0)
        if _RGB_BOUNDED_WORKSPACE.get() is not None:
            bands_cropped, ref_transform, ref_crs = _rgb_bbox_bands_disk_backed(
                work_raster_path, _RGB_BOUNDED_WORKSPACE.get()
            )
        else:
            with rasterio.open(work_raster_path) as _src:
                rgb = _src.read((1, 2, 3), out_shape=(3, _src.height, _src.width), resampling=rasterio.enums.Resampling.nearest).astype(np.float32)
                bands_cropped = {'red': rgb[0], 'green': rgb[1], 'blue': rgb[2]}
                ref_transform = _src.transform
                ref_crs = _src.crs
    elif boundary_mode_eff == 'auto':
        _cb(35, '影像飞速处理中，正在自动剔除影像黑边与无效区域...')
        bands_cropped, ref_transform, ref_crs = auto_crop_rgb_by_valid_mask(
            work_raster_path,
            max_pixels=max_pixels_for_compute,
        )
        if _RGB_BOUNDED_WORKSPACE.get() is not None:
            bands_cropped = _rgb_persist_bands(bands_cropped, _RGB_BOUNDED_WORKSPACE.get())
    else:
        _cb(30, '正在应用田块矢量边界(Shapefile)进行精确裁剪...')
        if _RGB_BOUNDED_WORKSPACE.get() is not None:
            gdf_crop = gpd.read_file(boundary_path)
            with rasterio.open(work_raster_path) as _src:
                if gdf_crop.crs is not None and gdf_crop.crs != _src.crs:
                    gdf_crop = gdf_crop.to_crs(_src.crs)
                geometries = [
                    geom.__geo_interface__ for geom in gdf_crop.geometry
                    if geom is not None and not geom.is_empty
                ]
                cropped_arrays, ref_transform, _crop_window = crop_raster_to_disk_backed_arrays(
                    _src,
                    geometries,
                    (1, 2, 3),
                    workspace=_RGB_BOUNDED_WORKSPACE.get(),
                )
                ref_crs = _src.crs
            bands_cropped = dict(zip(('red', 'green', 'blue'), cropped_arrays))
        else:
            bands_cropped, ref_transform, ref_crs = crop_multi_band_by_field_boundary_rgb(work_raster_path, boundary_path)

    for _bn in ['red','green','blue']:
        if _bn not in bands_cropped:
            raise ValueError(f"裁剪结果缺少必要波段: {_bn}")
        _arr = bands_cropped[_bn]
        if _RGB_BOUNDED_WORKSPACE.get() is not None:
            _band_stats = _rgb_array_stats(_arr)
            logger.info('[波段提取] %s shape=%s min=%s max=%s finite=%d', _bn, _arr.shape, _band_stats['min'], _band_stats['max'], _band_stats['count'])
        else:
            logger.info('[波段提取] %s shape=%s min=%.6f max=%.6f nan=%s', _bn, _arr.shape, float(np.nanmin(_arr)), float(np.nanmax(_arr)), bool(np.isnan(_arr).any()))

    # === 🚀 借用多光谱黑科技：前置物理抽稀 (降维打击) ===
    # 目的：直接用 Numpy 指针切片，0内存拷贝，极大缓解大图计算时的内存互换卡顿。
    _cb(28, '物理分辨率重采样，执行前置抽稀降维处理...', 0)
    try:
        from rasterio.transform import Affine
        if ref_transform is not None and ref_crs is not None:
            # 提取经纬度转米的近似比例
            a, b, c, d, e, f = ref_transform[:6]
            meters_per_deg_lat = 110574.0
            lat_deg = float(f)
            cos_lat = max(float(np.cos(np.deg2rad(lat_deg))), 0.2)
            meters_per_deg_lon = 111320.0 * cos_lat

            # 计算当前像元的物理尺寸 (米)
            px_size_m = (abs(a) * meters_per_deg_lon + abs(e) * meters_per_deg_lat) / 2.0

            # 目标精度设为 0.5 米/像元（对农机施肥来说 0.5 米已经足够精细）
            TARGET_GSD_M = 0.5
            if 0 < px_size_m < TARGET_GSD_M:
                ds_step = int(TARGET_GSD_M / px_size_m)
                ds_step = max(1, min(ds_step, 50))  # 限制最大步长

                if ds_step > 1:
                    logger.info('🚀 前置切片抽稀启动: 原始 %.3fm/px -> 步长 %dx%d', px_size_m, ds_step, ds_step)
                    # 纯 Numpy 步长切片，不调用任何底层 C 库
                    for k in list(bands_cropped.keys()):
                        bands_cropped[k] = bands_cropped[k][::ds_step, ::ds_step]

                    # 更新坐标仿射变换矩阵
                    ref_transform = ref_transform * Affine.scale(ds_step, ds_step)
    except Exception as e:
        logger.warning('前置抽稀失败，将使用原图计算: %s', e)
    # =================================================================

    # Stage 1: 长势反演与指数计算 (30% - 60%)
    _cb(32, '进入生化提取层：分离 RGB 光谱矩阵...', 1)

    workspace = _RGB_BOUNDED_WORKSPACE.get()
    if workspace is None:  # wrapped production entrypoints always supply this
        raise RuntimeError('RGB bounded workspace is required')
    _cb(38, '计算超绿特征与植被差异指数，强化冠层信号...', 1)
    bounded_chain = _rgb_compute_chain_disk_backed(
        bands_cropped,
        workspace=workspace,
        cfg=cfg,
        skip_classification=bool(skip_classification),
    )
    agb = bounded_chain['agb']
    pnc = bounded_chain['pnc']
    nni_map = bounded_chain['nni']
    veg_indices = {'exg': bounded_chain['exg'], 'vari': bounded_chain['vari']}
    crop_mask = bounded_chain['crop_mask']
    nr_n_kg = bounded_chain['nr']
    fert_img = bounded_chain['fert']
    nni_usable = bool(bounded_chain['nni_usable'])
    nni_invalid_reason = bounded_chain['nni_invalid_reason']
    _cb(55, '基于模型计算地上部生物量(AGB)与植株全氮量(PNC)...', 1)
    _cb(68, '启动智能决策：基于目标 NNI 动态推演像素级追肥氮量...', 2)
    _cb(72, '执行二维空间平滑滤波，保护无人机播撒电机...', 2)

    fert_stats_bounded = _rgb_array_stats(fert_img)
    fert_min = fert_stats_bounded['min']
    fert_max = fert_stats_bounded['max']
    finite_f = crop_mask
    fert_unique = np.asarray([], dtype=np.float32)
    logger.info('[范围检查] fert_img vmin=%s vmax=%s', fert_min, fert_max)
    logger.info('[步骤1] fertilizer_map 有效像元=%d unique_count=%s', fert_stats_bounded['count'], fert_stats_bounded['unique_count'])

    # ---- 步骤2: 打印解析后的 level_ranges (如提供) ----
    skip_classification_flag = bool(skip_classification)
    fallback_meta = None  # 统一在外层先声明，便于后续写入 stats
    _cb(76, '调用 K-Means 机器学习算法，进行连续施肥量离散化降维...', 2)
    if skip_classification_flag:
        logger.info('[跳过分级] skip_classification=True, 将直接使用连续 fert_img 作为处方图')
        level_map = None
        level_ranges_final = None
        manual_ranges_warnings = []
        fallback_meta = None
        # 仍然派生一个单级的 level_rates_final, 以便 fertilizer_plan 结构存在
        level_rates_final = [float(fert_stats_bounded['mean'])] if fert_stats_bounded['count'] else []
    else:
        if level_ranges:
            logger.info('[步骤2] 用户提供 level_ranges 原始=%s', level_ranges)
            logger.debug('level_ranges_input: %s', level_ranges)
        level_rates_final = _derive_level_rates(cfg.levels, nr_n_kg, cfg.nitrogen_fraction, user_rates=cfg.level_rates)
        manual_ranges_warnings = []
        level_ranges_final = None
        if level_ranges:
            # 先尝试按用户区间分级
            level_map_tmp, level_ranges_final, manual_ranges_warnings = _classify_by_ranges(fert_img, level_ranges)
            logger.info('[步骤2] 用户提供区间清洗后 level_ranges_final=%s warnings=%s', level_ranges_final, manual_ranges_warnings)
            logger.debug('level_ranges_final: %s', level_ranges_final)
            logger.debug('level_ranges_final length: %d', 0 if level_ranges_final is None else len(level_ranges_final))
            manual_ranges_fallback_flag = None
            # 判断有效区间数量
            if not level_ranges_final:
                # 若原始只提供了一个区间且完全无效，则直接抛出异常，满足 test_manual_invalid_range_error
                if len(level_ranges) == 1:
                    raise ValueError('提供的分级区间在数据范围内均无效')
                manual_ranges_warnings.append('所有提供的分级区间均无效，无法分级。回退到自动分级。')
                manual_ranges_fallback_flag = 'auto_due_to_no_effective_ranges'
            elif len(level_ranges_final) < 2:
                manual_ranges_warnings.append('有效区间不足2段，已自动回退到自动分级。')
                manual_ranges_fallback_flag = 'auto_due_to_less_than_2_effective_ranges'
            if manual_ranges_fallback_flag:
                original_attempt = level_ranges_final  # 记录清洗结果（可能为空列表或单区间）
                # 执行自动分级，覆盖 level_map
                level_map, thresholds = _classify_prescription(fert_img, cfg.levels, cfg.classification_mode)
                if cfg.level_rates is None:
                    level_rates_final = _derive_level_rates(cfg.levels, nr_n_kg, cfg.nitrogen_fraction, user_rates=None)
                fallback_meta = {
                    'manual_ranges_fallback': manual_ranges_fallback_flag,
                    'level_ranges_final_attempt': original_attempt
                }
            else:
                # 用户区间合法且数量>=2，采用用户分级结果
                level_map = level_map_tmp
                if cfg.level_rates is None and level_ranges_final:
                    level_rates_final = [(a + b) / 2.0 for a, b in level_ranges_final]
        else:
            level_map, thresholds = _classify_prescription(fert_img, cfg.levels, cfg.classification_mode)
            fallback_meta = None
    # ---- 步骤3: 打印分类前后 unique 值 ----
    if level_map is not None:
        level_unique = np.asarray(sorted(_rgb_value_counts(level_map)), dtype=np.int32)
        logger.info('[步骤3] 分类后 level_map unique=%s (count=%d)', level_unique.tolist(), level_unique.size)
        logger.debug('分类后 level_map unique_count=%d values=%s', level_unique.size, level_unique.tolist())
    else:
        logger.info('[步骤3] skip_classification=True，无 level_map')
    prescription_fert, machine_valid_mask, machine_rates_kg_per_mu, dose_control_trace, prescription_value_counts, default_rate_pixels = _rgb_build_prescription_disk_backed(
        fert_img,
        crop_mask,
        level_map,
        level_rates_final,
        workspace=workspace,
        skip_classification=skip_classification_flag,
        global_min=global_min,
        global_max=global_max,
        default_rate=default_rate,
        dose_control_request=dose_control_request,
    )
    if skip_classification_flag:
        logger.info('[跳过分级] 处方图直接采用连续 fert_img, 未做等级离散化')
    if level_map is not None and dose_control_request['mode'] == DOSE_CONTROL_USER_RANGE:
        level_rates_final = _rgb_level_means(prescription_fert, level_map, len(level_rates_final))
    presc_unique = np.asarray(sorted(prescription_value_counts), dtype=np.float32)
    preview_rates_kg_per_mu = machine_rates_kg_per_mu
    # ---- 步骤4: 极速生成伪彩色预览图 ----
    _cb(82, '生成 WebGIS 高分辨率透明处方覆盖贴图...', 3)
    preview_png_path = None
    preview_png_path_gq = None
    if not os.path.exists(out_dir):
        logger.info('输出目录不存在, 创建: %s', out_dir)
        os.makedirs(out_dir, exist_ok=True)

    try:
        preview_data = _rgb_preview_sample(preview_rates_kg_per_mu)
        preview_stats = _rgb_array_stats(preview_rates_kg_per_mu)
        preview_rgb = apply_colormap(
            preview_data,
            cmap_name=PRESCRIPTION_GIS_CMAP,
            min_val=float(preview_stats['min']),
            max_val=float(preview_stats['max']),
        )
        logger.info('[预览生成] prescription kg/mu vmin=%.6f vmax=%.6f', float(preview_stats['min']), float(preview_stats['max']))

        preview_png_path = os.path.join(out_dir, 'prescription_preview_rgb.png')
        # plt.imsave 底层基于 C，直接将 numpy 矩阵转为 PNG 像素，速度极快
        plt.imsave(preview_png_path, preview_rgb)

        # 🚀 性能核弹级修复：彻底抛弃 matplotlib (ax.imshow) 的矢量渲染
        # 由于 imsave 已经是全分辨率，直接复制一份即可作为高清图，耗时几乎为 0
        if not is_test_env:
                preview_png_path_gq = os.path.join(out_dir, 'prescription_preview_gq_rgb.png')
                shutil.copy(preview_png_path, preview_png_path_gq)

        logger.info("处方预览 PNG 已保存: %s 和 %s", preview_png_path, preview_png_path_gq)
    except Exception as e:
        logger.exception("预览图保存失败: %s", e)

    # 稍微停顿 0.1 秒，确保前端的轮询(Polling)能抓取到上面的进度
    _time.sleep(0.1)
    _cb(88, '正在写入坐标基准，序列化大疆(DJI)兼容数字正射处方图...', 3)

    # 输出 GeoTIFF 主处方与氮需求
    fert_N_tif = os.path.join(out_dir, 'rice_n_req_rgb.tif')
    fert_F_tif = os.path.join(out_dir, 'fertilizer_rgb.tif')
    level_tif = os.path.join(out_dir, 'level_rgb.tif') if not skip_classification_flag else None
    # 默认版：使用 DJI 友好的下采样逻辑，适合平台快速加载
    save_float32_geotiff_for_dji(nr_n_kg, ref_transform, ref_crs, fert_N_tif)
    save_float32_geotiff_for_dji(prescription_fert, ref_transform, ref_crs, fert_F_tif)
    if level_tif and level_map is not None:
        level_float = _rgb_float32_disk_copy(level_map, workspace, 'rgb_level_float')
        save_float32_geotiff_for_dji(level_float, ref_transform, ref_crs, level_tif)

    # 高清版处方 GeoTIFF：测试环境下跳过
    fert_F_tif_hd = None
    if not is_test_env:
        fert_F_tif_hd = os.path.join(out_dir, 'fertilizer_rgb_gq.tif')
        save_float32_geotiff_full_res(prescription_fert, ref_transform, ref_crs, fert_F_tif_hd, compress=None)
        if level_tif and level_map is not None:
            level_hd = os.path.join(out_dir, 'level_rgb_gq.tif')
            save_float32_geotiff_full_res(level_float, ref_transform, ref_crs, level_hd, compress=None)

    legacy_n = os.path.join(out_dir, 'rice_prescription_nitrogen_rgb.tif')
    legacy_f = os.path.join(out_dir, 'rice_prescription_rgb.tif')
    save_float32_geotiff_for_dji(nr_n_kg, ref_transform, ref_crs, legacy_n)
    save_float32_geotiff_for_dji(prescription_fert, ref_transform, ref_crs, legacy_f)

    # Machine export is a separate, canonical boundary. The scientific and
    # compatibility rasters above remain kg product/ha; valid product rates are
    # converted exactly once here and never through a jin/mu intermediate.
    dji_machine_tif = os.path.join(out_dir, 'rice_prescription_rgb_dji.tif')
    write_machine_geotiff(
        dji_machine_tif,
        machine_rates_kg_per_mu,
        ref_transform,
        ref_crs,
        target_crs='EPSG:4326',
        extra_tags={
            'source_internal_unit': 'kg_product_per_ha',
            'unit_conversion': 'kg_ha_div_15_to_kg_mu',
        },
    )
    dji_machine_stats = validate_machine_geotiff(dji_machine_tif)
    dji_machine_zip = os.path.join(out_dir, 'prescription_machine.zip')
    build_dji_rx_package(
        dji_machine_tif,
        dji_machine_zip,
        package_basename='rice_prescription_rgb',
    )
    output_grid_area_m2 = _grid_footprint_area_m2(
        prescription_fert.shape[0], prescription_fert.shape[1], ref_transform, ref_crs
    )
    if np.isfinite(output_grid_area_m2) and output_grid_area_m2 > 0:
        pix_area_m2 = output_grid_area_m2 / float(prescription_fert.size)
        output_area_measurement_method = 'CRS_GRID_FOOTPRINT'
    else:
        # Compatibility for malformed/legacy inputs. This estimate is never labelled
        # as scientifically resolved and must not trigger a guessed 5 cm calibration.
        pix_area_m2 = _pixel_area_m2(ref_transform)
        output_grid_area_m2 = pix_area_m2 * prescription_fert.size
        output_area_measurement_method = 'LEGACY_GEOGRAPHIC_APPROXIMATION_REVIEW_REQUIRED'

    # Keep legacy fertilizer alias for old clients/tests that still read rice_fertilizer_rgb.*
    legacy_f_compat = os.path.join(out_dir, 'rice_fertilizer_rgb.tif')
    for src_p, dst_p in (
        (fert_F_tif, legacy_f_compat),
        (os.path.splitext(fert_F_tif)[0] + '.tfw', os.path.splitext(legacy_f_compat)[0] + '.tfw'),
        (os.path.splitext(fert_F_tif)[0] + '.prj', os.path.splitext(legacy_f_compat)[0] + '.prj'),
    ):
        try:
            if os.path.exists(src_p) and not os.path.exists(dst_p):
                shutil.copy2(src_p, dst_p)
        except Exception:
            logger.debug('legacy fertilizer alias copy skipped: %s -> %s', src_p, dst_p)

    # Save core agronomy index rasters + quick previews that downstream zip groups depend on.
    index_specs: list[tuple[str, np.ndarray, str, str, str]] = [
        ('agb', np.asarray(agb, dtype=np.float32), 'AGB专题图', 'g/m²', 'YlGn'),
        ('pnc', np.asarray(pnc, dtype=np.float32), 'PNC专题图', '%', 'YlOrBr'),
        ('nni', np.asarray(nni_map, dtype=np.float32), 'NNI专题图', '', 'PuBuGn'),
    ]
    for idx_name, idx_arr, idx_title, idx_unit, idx_cmap in index_specs:
        idx_tif = os.path.join(out_dir, f'{idx_name}_rgb.tif')
        save_float32_geotiff_for_dji(idx_arr, ref_transform, ref_crs, idx_tif)
        idx_stats = _rgb_array_stats(idx_arr)
        if idx_stats['count']:
            idx_preview_data = _rgb_preview_sample(idx_arr)
            finite_idx_preview = np.isfinite(idx_preview_data)
            idx_preview = os.path.join(out_dir, f'{idx_name}_vis_rgb.png')
            idx_rgb = apply_colormap(
                idx_preview_data,
                cmap_name=idx_cmap,
                min_val=float(idx_stats['min']),
                max_val=float(idx_stats['max']),
            )
            plt.imsave(idx_preview, idx_rgb)

            if not skip_heavy_artifacts:
                try:
                    idx_thematic = os.path.join(out_dir, f'{idx_name}_thematic_rgb.png')
                    render_thematic_figure(
                        data=idx_preview_data,
                        mask=finite_idx_preview,
                        pix_area_m2=pix_area_m2,
                        title=idx_title,
                        unit=idx_unit,
                        cmap=idx_cmap,
                        output_path=idx_thematic,
                    )
                except Exception as e:
                    logger.warning('%s thematic generation failed: %s', idx_name, e)

    # Cluster output: use classification labels when available; otherwise derive a light quantile cluster.
    if level_map is None:
        cluster_levels = max(3, int(cfg.levels or 3))
        cluster_map, _cluster_thresholds = _classify_prescription(fert_img, cluster_levels, mode='quantile')
        cluster_fallback = 'quantile_from_fert'
    else:
        cluster_map = level_map
        _cluster_thresholds = []
        cluster_fallback = None
    cluster_float = _rgb_float32_disk_copy(
        cluster_map, workspace, 'rgb_cluster_float', negative_to_nan=True
    )
    cluster_tif = os.path.join(out_dir, 'cluster_labels_rgb.tif')
    save_float32_geotiff_for_dji(cluster_float, ref_transform, ref_crs, cluster_tif)
    cluster_stats = _rgb_array_stats(cluster_float)
    if cluster_stats['count']:
        cluster_preview_data = _rgb_preview_sample(cluster_float)
        finite_cluster_preview = np.isfinite(cluster_preview_data)
        cluster_preview = os.path.join(out_dir, 'cluster_vis_rgb.png')
        cluster_rgb = apply_colormap(
            cluster_preview_data,
            cmap_name='tab10',
            min_val=float(cluster_stats['min']),
            max_val=float(cluster_stats['max']),
        )
        plt.imsave(cluster_preview, cluster_rgb)
        if not skip_heavy_artifacts:
            try:
                cluster_categories = {
                    int(v): f'分区{int(v) + 1}'
                    for v in sorted(value for value in _rgb_value_counts(cluster_map) if value >= 0)
                }
                render_thematic_figure(
                    data=cluster_preview_data,
                    mask=finite_cluster_preview,
                    pix_area_m2=pix_area_m2,
                    title='聚类分区专题图',
                    unit='',
                    cmap='tab10',
                    output_path=os.path.join(out_dir, 'cluster_thematic_rgb.png'),
                    is_discrete=True,
                    categories=cluster_categories,
                )
            except Exception as e:
                logger.warning('cluster thematic generation failed: %s', e)

    if not skip_heavy_artifacts:
        try:
            render_thematic_figure(
                data=_rgb_preview_sample(preview_rates_kg_per_mu),
                mask=np.isfinite(_rgb_preview_sample(preview_rates_kg_per_mu)),
                pix_area_m2=pix_area_m2,
                title='处方施肥专题图',
                unit='公斤/亩',
                cmap='RdYlGn_r',
                output_path=os.path.join(out_dir, 'fertilizer_thematic_rgb.png'),
            )
        except Exception as e:
            logger.warning('fertilizer thematic generation failed: %s', e)

    logger.info('已保存新文件: %s 与 %s (全部为 _rgb 命名)', fert_F_tif, fert_N_tif)


    # =====================================================================
    # 降级保底方案：后端直接生成带透明度的处方 PNG 图，供前端无脑贴图
    # =====================================================================
    overlay_png = os.path.join(out_dir, 'fertilizer_overlay.png')
    overlay_png_url = None
    overlay_generated_ok = False
    try:
        overlay_stats = _rgb_array_stats(preview_rates_kg_per_mu)
        if overlay_stats['count']:
            real_vmin = float(overlay_stats['min'])
            real_vmax = float(overlay_stats['max'])
            real_area_ha = (_rgb_count_true(crop_mask) * pix_area_m2) / 10000.0
        else:
            real_vmin, real_vmax = 0.0, 100.0
            real_area_ha = 0.0

        stats_overlay_bounds = None
        overlay_data = _rgb_preview_sample(preview_rates_kg_per_mu)

        # ================= 内存优化：Overlay PNG 先安全降采样再渲染 =================
        try:
            oh, ow = overlay_data.shape
            max_overlay_dim = 1500  # Web 前端贴图 1500 像素已经足够清晰
            if max(oh, ow) > max_overlay_dim:
                scale_o = max_overlay_dim / float(max(oh, ow))
                new_ow = max(1, int(ow * scale_o))
                new_oh = max(1, int(oh * scale_o))

                # 静态类型防卫：cv2 可能在导入失败时为 None
                if cv2 is not None:
                    # 将全局 cv2 绑定到局部变量并显式 cast，消除 IDE/Pylance “可能未赋值/无成员”黄线
                    import typing
                    cv2_mod = typing.cast(Any, cv2)
                    # 最近邻：避免等级/边界被插值破坏
                    overlay_data = cv2_mod.resize(overlay_data, (new_ow, new_oh), interpolation=cv2_mod.INTER_NEAREST)
                    logger.info('[内存优化] Overlay PNG 尺寸已从 %dx%d 安全缩放至 %dx%d', ow, oh, new_ow, new_oh)
                else:
                    # 优雅回退：无 OpenCV 时，用 numpy 步长粗暴降采样兜底（保持真实 I/O 链路）
                    step_val = max(1, int(round(1.0 / max(scale_o, 1e-9))))
                    overlay_data = overlay_data[::step_val, ::step_val]
        except Exception as e:
            logger.warning('Overlay 缩放失败，尝试原图渲染: %s', e)
        # =======================================================================

        cmap_overlay = PRESCRIPTION_GIS_CMAP.copy()
        cmap_overlay.set_bad(color='white', alpha=0.0)
        plt.imsave(overlay_png, overlay_data, cmap=cmap_overlay, vmin=real_vmin, vmax=real_vmax, format='png')

        # 5. 提取真实地理边界 (Bounds)，这是前端地图能否成功贴图的命根子
        from rasterio.transform import array_bounds
        from rasterio.warp import transform_bounds

        _h, _w = prescription_fert.shape
        left, bottom, right, top = array_bounds(_h, _w, ref_transform)

        # 把 UTM 等投影坐标转换为前端地图使用的 EPSG:4326 经纬度
        if ref_crs:
            try:
                left, bottom, right, top = transform_bounds(ref_crs, CRS.from_epsg(4326), left, bottom, right, top, densify_pts=21)
            except Exception as e:
                logger.warning('Bounds坐标转换失败: %s', e)

        stats_overlay_bounds = [[float(bottom), float(left)], [float(top), float(right)]]

        overlay_png_url = f'/resources/output/{os.path.basename(out_dir)}/fertilizer_overlay.png'
        overlay_generated_ok = True
    except Exception as e:
        logger.warning('透明 Overlay PNG 生成失败: %s', e)
        real_vmin = fert_min if fert_min is not None else 0.0
        real_vmax = fert_max if fert_max is not None else 100.0
        real_area_ha = 0.0
        stats_overlay_bounds = None
    # =====================================================================

    # 一致性检查
    try:
        diff_n = _rgb_raster_max_abs_difference(fert_N_tif, nr_n_kg)
        diff_f = _rgb_raster_max_abs_difference(fert_F_tif, prescription_fert)
        logger.info('一致性差异: 氮图 %.3e 处方图 %.3e', diff_n, diff_f)

        output_counts = _rgb_value_counts(prescription_fert, machine_valid_mask)
        valid_f_count = sum(output_counts.values())
        if valid_f_count > 10000:
             # 大数据量：跳过精确 unique 统计，仅记录数量
             fert_out_unique = None
             fert_out_value_counts = None
             logger.info('[步骤5] 输出处方 GeoTIFF 数据量=%d (大于10k，跳过 unique 统计)', valid_f_count)
        else:
             fert_out_unique = np.asarray(sorted(output_counts), dtype=np.float32)
             fert_out_value_counts = output_counts
             logger.info('[步骤5] 输出处方 GeoTIFF unique fertilizer values=%s count=%d', fert_out_unique.tolist(), fert_out_unique.size)
    except Exception as e:
        logger.warning('一致性读取失败: %s', e)
        fert_out_unique = None
        fert_out_value_counts = None
    # 面积与总肥料量统计。兼容字段 total_area_* 明确映射到处方有效像元面积，
    # 不再把自动裁剪矩形的全部像元或猜测的 5 cm GSD 当作田块面积。
    gsd_m = _estimate_meter_per_pixel(ref_transform)
    total_pixels = prescription_fert.size
    processed_pixels = 0
    prescription_pixels = 0
    total_fert_mass_sum_values_kg = 0.0
    for rows, cols in _rgb_tiles(prescription_fert.shape):
        crop_block = np.asarray(crop_mask[rows, cols], dtype=bool)
        nr_block = np.asarray(nr_n_kg[rows, cols], dtype=np.float32)
        prescription_block = np.asarray(prescription_fert[rows, cols], dtype=np.float32)
        processed = crop_block & np.isfinite(nr_block)
        prescribed = processed & np.isfinite(prescription_block)
        processed_pixels += int(np.count_nonzero(processed))
        prescription_pixels += int(np.count_nonzero(prescribed))
        total_fert_mass_sum_values_kg += float(
            np.sum(prescription_block[prescribed], dtype=np.float64)
        )
    output_grid_area_ha = output_grid_area_m2 / 10000.0 if np.isfinite(output_grid_area_m2) else float('nan')
    processed_area_ha = (processed_pixels * pix_area_m2 / 10000.0) if pix_area_m2 > 0 else float('nan')
    prescription_area_ha = (prescription_pixels * pix_area_m2 / 10000.0) if pix_area_m2 > 0 else float('nan')
    total_area_ha = prescription_area_ha
    total_area_m2 = total_area_ha * 10000.0 if np.isfinite(total_area_ha) else float('nan')
    total_fert_mass_area_weighted_kg = (
        float(total_fert_mass_sum_values_kg * (pix_area_m2 / 10000.0))
        if pix_area_m2 > 0 else float('nan')
    )

    # 等级分布
    # skip_classification=True 时 level_map 为 None，连续处方模式不产生假等级方案
    if skip_classification_flag or level_map is None:
        level_counts = []
        level_percent = {}
        fertilizer_plan = {}
    else:
        level_count_map = _rgb_value_counts(level_map)
        level_counts = [(int(i), int(level_count_map.get(float(i), 0))) for i in range(cfg.levels)]
        level_percent = {
            str(i): (cnt / prescription_pixels * 100.0 if prescription_pixels > 0 else 0.0)
            for i, cnt in level_counts
        }
        fertilizer_plan = _build_plan(level_rates_final, level_counts, cfg.fertilizer_type, level_percent)
        if prescription_pixels > 0 and np.isfinite(total_area_ha):
            for idx, cnt in level_counts:
                zone_key = f'zone_{idx+1}'
                if zone_key in fertilizer_plan:
                    fertilizer_plan[zone_key]['area_ha'] = float(cnt * pix_area_m2 / 10000.0)

    # thresholds 兼容：若手动区间模式则用区间上界
    _thr = locals().get('thresholds', None)
    if _thr is not None and isinstance(_thr, (list, np.ndarray)):
        safe_thresholds = [float(x) for x in _thr]
    elif level_ranges_final:
        safe_thresholds = [b for (_,b) in level_ranges_final]
    else:
        safe_thresholds = []

    # cluster_map/cluster_fallback were computed above and written to disk.

    # 新增: 计算指数统计信息和近常量指数表
    index_stats = {}
    near_constant_indices = []
    indices_for_stats = {
        'agb': agb,
        'pnc': pnc,
        'nni': nni_map,
        'exg': veg_indices['exg'],
        'vari': veg_indices['vari'],
    }
    for name, arr in indices_for_stats.items():
        stats_for_index = _rgb_array_stats(arr)
        if not stats_for_index['count']:
            index_stats[name] = {
                'min': None,
                'max': None,
                'mean': None,
                'unique_count': 0,
            }
            continue
        vmin = float(stats_for_index['min'])
        vmax = float(stats_for_index['max'])
        vmean = float(stats_for_index['mean'])
        unique_count = int(stats_for_index['unique_count'])
        index_stats[name] = {
            'min': vmin,
            'max': vmax,
            'mean': vmean,
            'unique_count': unique_count,
        }
        # 近常量判断：范围特别窄或 unique 值很少
        if vmax - vmin < 1e-4 or (0 <= unique_count <= 3):
            near_constant_indices.append(name)

    # 元数据
    if 'cluster_fallback' not in locals():
        cluster_fallback = None  # 确保变量存在，避免 NameError
    # Persist result-root-relative references so promotion never invalidates them.
    agb_png_rel = 'agb_vis_rgb.png'
    pnc_png_rel = 'pnc_vis_rgb.png'
    nni_png_rel = 'nni_vis_rgb.png'
    cluster_png_rel = 'cluster_vis_rgb.png'
    preview_png_rel = 'prescription_preview_rgb.png' if preview_png_path else None

    # ================= 新增：补齐缺失的统计变量 =================
    nr_stats_bounded = _rgb_array_stats(nr_n_kg)
    unique_nr_count = nr_stats_bounded['unique_count']
    synthetic_gradient = False
    # ============================================================

    requested_aoi_area_ha = source_area_context.get('requested_aoi_area_ha')
    aoi_intersection_area_ha = source_area_context.get('aoi_raster_intersection_area_ha')
    comparison_area_ha = aoi_intersection_area_ha if requested_aoi_area_ha is not None else source_area_context.get('raster_valid_pixel_area_ha')
    if output_area_measurement_method != 'CRS_GRID_FOOTPRINT' or not np.isfinite(prescription_area_ha):
        area_consistency_status = 'REVIEW_REQUIRED'
    elif comparison_area_ha is not None and prescription_area_ha > float(comparison_area_ha) * 1.01:
        area_consistency_status = 'CALCULATION_ERROR'
    elif comparison_area_ha is not None and abs(prescription_area_ha - float(comparison_area_ha)) <= max(0.0001, float(comparison_area_ha) * 0.01):
        area_consistency_status = 'CONSISTENT'
    else:
        area_consistency_status = 'EXPLAINED_SUBSET'

    if requested_aoi_area_ha is not None:
        area_definition = 'VALID_PRESCRIPTION_PIXELS_WITHIN_SUBMITTED_AOI_ON_OUTPUT_GRID'
    else:
        area_definition = 'AUTO_RGB_EXG_VALID_PRESCRIPTION_PIXELS_ON_OUTPUT_GRID_NO_SUBMITTED_AOI'

    mean_f_value = (
        float(_rgb_array_stats(prescription_fert)['mean'])
        if dose_control_request['mode'] == DOSE_CONTROL_USER_RANGE
        else (float(fert_stats_bounded['mean']) if fert_stats_bounded['count'] else None)
    )
    machine_value_counts = _rgb_value_counts(machine_rates_kg_per_mu, machine_valid_mask)
    machine_unique_values = sorted(machine_value_counts)
    average_rate_kg_per_mu = (
        kg_per_ha_to_kg_per_mu(mean_f_value)
        if mean_f_value is not None else None
    )

    stats = {
        'Ns': cfg.Ns,
        'DAT': cfg.DAT,
        'crop_variety': getattr(cfg, 'crop_variety', 'general'),
        'fertilizer_type': cfg.fertilizer_type,
        'nitrogen_percent': cfg.nitrogen_percent,
        'actual_area_mu': (float(actual_area_mu) if actual_area_mu is not None else None),
        'levels': cfg.levels,
        'level_rates': [kg_per_ha_to_kg_per_mu(v) for v in level_rates_final],
        'level_rates_kg_per_mu': [kg_per_ha_to_kg_per_mu(v) for v in level_rates_final],
        'level_rates_kg_per_ha_compatibility': list(level_rates_final),
        'thresholds': [kg_per_ha_to_kg_per_mu(v) for v in safe_thresholds],
        'thresholds_kg_per_mu': [kg_per_ha_to_kg_per_mu(v) for v in safe_thresholds],
        'thresholds_kg_per_ha_compatibility': safe_thresholds,
            'duration_seconds': round(_time.time() - start, 2),
        'min_n': nr_stats_bounded['min'],
        'max_n': nr_stats_bounded['max'],
        'mean_n': nr_stats_bounded['mean'],
        'min_f': fert_min,
        'max_f': fert_max,
        'mean_f': mean_f_value,
        'min_rate_kg_per_mu': dji_machine_stats['min_rate_kg_per_mu'],
        'mean_rate_kg_per_mu': dji_machine_stats['mean_rate_kg_per_mu'],
        'max_rate_kg_per_mu': dji_machine_stats['max_rate_kg_per_mu'],
        'average_rate_kg_per_mu': average_rate_kg_per_mu,
        'rate_basis': 'fertilizer_product_mass_per_area',
        'nutrient_or_product': 'PRODUCT',
        'prescription_unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
        'unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
        'internal_analysis_unit': 'kg product/ha',
        'legacy_rate_fields_unit': 'kg product/ha',
        'legacy_rate_fields_deprecated': True,
        'rate_semantics': PRESCRIPTION_MACHINE_RATE_SEMANTICS,
        'dji_import_mode': DJI_IMPORT_MODE,
        'dji_machine_tiff': dji_machine_stats,
        'dose_control_mode': dose_control_request['mode'],
        'dose_control': dose_control_trace,
        'requested_min_rate_kg_per_mu': (
            (dose_control_request.get('requested') or {}).get('min_rate_kg_per_mu')
        ),
        'requested_max_rate_kg_per_mu': (
            (dose_control_request.get('requested') or {}).get('max_rate_kg_per_mu')
        ),
        'auto_min_rate_kg_per_mu': dose_control_trace['auto']['min_rate_kg_per_mu'],
        'auto_mean_rate_kg_per_mu': dose_control_trace['auto']['mean_rate_kg_per_mu'],
        'auto_max_rate_kg_per_mu': dose_control_trace['auto']['max_rate_kg_per_mu'],
        'actual_min_rate_kg_per_mu': dose_control_trace['actual']['min_rate_kg_per_mu'],
        'actual_mean_rate_kg_per_mu': dose_control_trace['actual']['mean_rate_kg_per_mu'],
        'actual_max_rate_kg_per_mu': dose_control_trace['actual']['max_rate_kg_per_mu'],
        'zone_map_preserved': bool(dose_control_trace['zone_map_preserved']),
        'spatial_order_preserved': bool(dose_control_trace['spatial_order_preserved']),
        'dji_package_layout': 'DJI/RX/<basename>.tif|tfw|prj',
        'machine_tiff_nodata': MACHINE_TIFF_NODATA,
        'conversion_source': 'product_rate_kg_per_ha = nitrogen_rate_kg_N_per_ha / (nitrogen_percent / 100); 1 ha = 15 Chinese mu',
        'nitrogen_rate_basis': 'pure_nitrogen_mass_per_area',
        'nitrogen_unit': 'kg N/ha',
        'has_valid_nr_n_kg': bool(nr_stats_bounded['count']),
        'has_valid_fert_img': bool(fert_stats_bounded['count']),
        'fert_img_min': fert_min, 'fert_img_max': fert_max, 'fert_img_unique_count': int(fert_stats_bounded['unique_count']),
        'prescription_unique_values': machine_unique_values,
        'prescription_unique_count': len(machine_unique_values),
        'prescription_value_counts': machine_value_counts,
        'legacy_prescription_unique_values_kg_per_ha': presc_unique.tolist(),
        'legacy_prescription_value_counts_kg_per_ha': prescription_value_counts,
        'fert_out_unique_values': fert_out_unique.tolist() if (fert_out_unique is not None) else None,
        'fert_out_unique_count': int(fert_out_unique.size) if fert_out_unique is not None else None,
        'fert_out_value_counts': fert_out_value_counts,
        'default_rate': default_rate,
        'default_rate_used_pixels': int(default_rate_pixels),
        'default_rate_used_percent': (default_rate_pixels / prescription_fert.size * 100.0) if prescription_fert.size>0 else 0.0,
        'preview_png': preview_png_rel,
        'preview_png_rel': preview_png_rel,
        'agb_png_rel': agb_png_rel,
        'pnc_png_rel': pnc_png_rel,
        'nni_png_rel': nni_png_rel,
        'cluster_png_rel': cluster_png_rel,
        'index_stats': index_stats,
        'global_min': global_min, 'global_max': global_max,
        'generate_level_raster': generate_level_raster,
        'raw_total_area_m2': output_grid_area_m2,
        'raw_total_area_ha': output_grid_area_ha,
        'total_area_m2': total_area_m2,
        'total_area_ha': total_area_ha,
        'area': total_area_ha,
        'raster_footprint_area_ha': source_area_context.get('raster_footprint_area_ha'),
        'raster_valid_pixel_area_ha': source_area_context.get('raster_valid_pixel_area_ha'),
        'valid_pixel_area_ha': source_area_context.get('valid_pixel_area_ha'),
        'submitted_aoi_area_ha': source_area_context.get('submitted_aoi_area_ha'),
        'requested_aoi_area_ha': requested_aoi_area_ha,
        'aoi_raster_intersection_area_ha': aoi_intersection_area_ha,
        'processed_valid_area_ha': processed_area_ha,
        'processed_area_ha': processed_area_ha,
        'prescription_output_area_ha': prescription_area_ha,
        'prescription_area_ha': prescription_area_ha,
        'algorithm_reported_area_ha': total_area_ha,
        'output_grid_footprint_area_ha': output_grid_area_ha,
        'area_definition': area_definition,
        'area_consistency_status': area_consistency_status,
        'result_interpretation_status': area_consistency_status,
        'legacy_area_field_maps_to': 'algorithm_reported_area_ha',
        'output_area_measurement_method': output_area_measurement_method,
        'source_valid_mask_basis': source_area_context.get('source_valid_mask_basis'),
        'source_area_measurement_status': source_area_context.get('source_area_measurement_status'),
        'aoi_measurement_status': source_area_context.get('aoi_measurement_status'),
        'processed_valid_pixel_count': processed_pixels,
        'prescription_output_pixel_count': prescription_pixels,
        'scientific_validation_status': 'LIMITED',
        'total_fertilizer_mass_sum_values_kg': total_fert_mass_sum_values_kg,
        'total_fertilizer_mass_area_weighted_kg': total_fert_mass_area_weighted_kg,
        'cluster_fallback': cluster_fallback,
        'unique_nr_values': int(unique_nr_count),
        'synthetic_gradient': synthetic_gradient,
        'nni_unavailable_policy': (
            RGB_NNI_UNAVAILABLE_POLICY if not nni_usable else None
        ),
        'continuous_spatial_variation': len(machine_unique_values) > 1,
        'execution_levels': len(machine_unique_values),
        'nni_unavailable_reason': nni_invalid_reason,
        'level_counts': {str(i): cnt for i, cnt in level_counts},
        'level_percent': level_percent,
        'fertilizer_plan': fertilizer_plan,
        'near_constant_indices': near_constant_indices,
        'skip_classification': skip_classification_flag,
        'level_ranges_input': level_ranges_input,
        'nni_for_nr': 'used' if nni_usable else 'fallback',
        'prescription_min': dji_machine_stats['min_rate_kg_per_mu'],
        'prescription_max': dji_machine_stats['max_rate_kg_per_mu'],
    }
    legend_ticks = []
    legend_min = dji_machine_stats['min_rate_kg_per_mu']
    legend_max = dji_machine_stats['max_rate_kg_per_mu']
    if np.isfinite(legend_min) and np.isfinite(legend_max):
        if float(legend_max) > float(legend_min):
            legend_ticks = [float(x) for x in np.linspace(float(legend_min), float(legend_max), num=5)]
        else:
            legend_ticks = [float(legend_min)]
    stats['legend'] = {
        'cmap_name': PRESCRIPTION_GIS_CMAP_NAME,
        'gradient_css': PRESCRIPTION_LEGEND_GRADIENT,
        'ticks': legend_ticks,
        'tick_labels': [f'{x:.1f}' for x in legend_ticks],
        'direction': 'low_to_high_bottom_to_top',
        'unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
    }
    # 新增: NNI 统计信息
    nni_stats = _summarize_nni(nni_map)
    stats.update(nni_stats)
    stats['nr_source'] = 'nni'
    stats.pop('nr_fallback_reason', None)
    # 若发生了手动区间回退，则把回退标记和尝试结果写入 stats，满足测试期望
    if not skip_classification_flag and fallback_meta is not None:
        stats['manual_ranges_fallback'] = fallback_meta.get('manual_ranges_fallback')
        stats['level_ranges_final_attempt'] = fallback_meta.get('level_ranges_final_attempt')

    # 面积兼容：用户明确输入面积时保留其覆盖语义；否则使用 CRS 可追溯的
    # 处方有效像元面积。禁止再按猜测的 5 cm/px 自动缩放地理面积。
    area_scale_factor = 1.0
    area_calibration_mode = (
        'crs_valid_prescription_pixels'
        if output_area_measurement_method == 'CRS_GRID_FOOTPRINT'
        else 'legacy_geographic_approximation_review_required'
    )
    if actual_area_mu is not None and float(actual_area_mu) > 0:
        real_area_ha = float(actual_area_mu) / 15.0
        old_area_ha = float(stats.get('total_area_ha') or 0.0)
        if old_area_ha > 0:
            area_scale_factor = real_area_ha / old_area_ha
            area_calibration_mode = 'user_actual_area_mu'
            stats['total_area_ha'] = real_area_ha
            stats['total_area_m2'] = real_area_ha * 10000.0
            stats['area'] = real_area_ha
            stats['algorithm_reported_area_ha'] = real_area_ha
            stats['area_definition'] = 'USER_SUPPLIED_ACTUAL_AREA_MU_WITHOUT_SPATIAL_AOI_GEOMETRY'
            stats['area_consistency_status'] = 'REVIEW_REQUIRED'
            stats['result_interpretation_status'] = 'REVIEW_REQUIRED'
            if (
                dose_control_request['mode'] == DOSE_CONTROL_USER_RANGE
                and stats.get('mean_rate_kg_per_mu') is not None
            ):
                stats['total_fertilizer_mass_area_weighted_kg'] = (
                    float(actual_area_mu) * float(stats['mean_rate_kg_per_mu'])
                )
            elif stats.get('mean_f') is not None:
                stats['total_fertilizer_mass_area_weighted_kg'] = real_area_ha * float(stats['mean_f'])
            if 'fertilizer_plan' in stats:
                for _k, _v in stats['fertilizer_plan'].items():
                    if isinstance(_v, dict) and 'area_ha' in _v and _v.get('area_ha') is not None:
                        _v['area_ha'] = float(_v['area_ha']) * area_scale_factor
            logger.info('已按用户输入强制校准面积为 %.4f 亩', float(actual_area_mu))

    stats['area_scale_factor'] = area_scale_factor
    stats['area_calibration_mode'] = area_calibration_mode
    stats['valid_area_mu'] = float(stats.get('total_area_ha') or 0.0) * 15.0
    stats['total_fertilizer_kg'] = stats.get('total_fertilizer_mass_area_weighted_kg')

    try:
        with rasterio.open(fert_F_tif) as src:
            left, bottom, right, top = src.bounds
            src_crs = src.crs

        fallback_bounds = [[float(bottom), float(left)], [float(top), float(right)]]
        if src_crs:
            try:
                from rasterio.warp import transform_bounds
                left, bottom, right, top = transform_bounds(src_crs, CRS.from_epsg(4326), left, bottom, right, top, densify_pts=21)
                fallback_bounds = [[float(bottom), float(left)], [float(top), float(right)]]
            except Exception as e:
                logger.warning('GeoTIFF bounds 坐标转换失败: %s', e)

        stats['bounds'] = stats_overlay_bounds or fallback_bounds
        logger.info('GeoTIFF bounds 已写入 stats，供前端直接渲染: %s', stats['bounds'])
    except Exception as e:
        logger.warning('GeoTIFF bounds 提取失败: %s', e)

    metadata_path = save_analysis_metadata(cfg, out_dir, stats)
    logger.info('已保存标准结构元数据: %s', metadata_path)

    if not is_test_env and not skip_heavy_artifacts:
        try:
            _time.sleep(0.2)  # 给前端一点时间刷新进度
            _cb(95, '归集全局农学指标，生成 RAG 智能体知识上下文...', 3)
            _cb(98, '正在排版并自动生成处方分析报告 (PDF)...', 3)
            temp_res = {
                'Ns': cfg.Ns,
                'DAT': cfg.DAT,
                'x_mode': cfg.x_mode,
                'pnc_scale': cfg.pnc_scale,
                'output_dir': out_dir,
                'fertilizer_n_tif': fert_N_tif,
                'fertilizer_f_tif': fert_F_tif,
                'metadata': metadata_path,
                'stats': stats,
                'fertilizer_plan': fertilizer_plan,
                'thresholds': stats['thresholds'],
             }
            logger.info('开始生成真实分析报告...')
            # 优化：取消 ProcessPoolExecutor 嵌套（generate_prescription 往往已经在后台进程里运行）
            # 直接调用可避免跨进程通信/复制导致的巨大开销与潜在卡死。
            try:
                _pdf_worker(temp_res, stats, out_dir)

                default_pdf = os.path.join(out_dir, 'analysis_report.pdf')
                target_pdf = os.path.join(out_dir, 'analysis_report_rgb.pdf')
                if os.path.exists(default_pdf) and not os.path.exists(target_pdf):
                    shutil.move(default_pdf, target_pdf)

                logger.info('真实 PDF 报告生成成功: %s', target_pdf)
            except Exception as e:
                logger.warning('分析报告自动生成失败或超时: %s', e)
        except Exception as e:
            logger.warning('分析报告生成失败: %s', e)

    _cb(99, '任务接近完成，正在封装返回结果...', 3)

    task_dir_name = os.path.basename(out_dir)
    zip_urls = {
        'task_zip': f"/api/download-zip/{task_dir_name}",
        'task_hd_zip': f"/api/download-hd-zip/{task_dir_name}",
        'pack_prescription': f"/api/download-pack/prescription/{task_dir_name}",
        'pack_AGB': f"/api/download-pack/AGB/{task_dir_name}",
        'pack_PNC': f"/api/download-pack/PNC/{task_dir_name}",
        'pack_NNI': f"/api/download-pack/NNI/{task_dir_name}",
        'pack_Cluster': None,
    }

    required_groups: dict[str, list[str]] = {
        'prescription_main': [
            'fertilizer_rgb.tif',
            'rice_n_req_rgb.tif',
            'rice_prescription_nitrogen_rgb.tif',
        ],
        'thematic_maps': [
            'fertilizer_thematic_rgb.png',
            'agb_thematic_rgb.png',
            'pnc_thematic_rgb.png',
            'nni_thematic_rgb.png',
            'cluster_thematic_rgb.png',
        ],
        'indices_and_cluster': [
            'agb_rgb.tif', 'agb_vis_rgb.png',
            'pnc_rgb.tif', 'pnc_vis_rgb.png',
            'nni_rgb.tif', 'nni_vis_rgb.png',
            'cluster_labels_rgb.tif', 'cluster_vis_rgb.png',
        ],
        'meta': [
            'metadata.json',
            'analysis_report_rgb.pdf',
        ],
    }

    download_groups = {k: v for k, v in required_groups.items()}

    def _exists_rel(rel_path: str) -> bool:
        if not rel_path:
            return False
        p = os.path.join(out_dir, rel_path)
        return os.path.exists(p) and os.path.isfile(p)

    missing: dict[str, list[str]] = {}
    for gname, rels in required_groups.items():
        miss = [r for r in rels if not _exists_rel(r)]
        if miss:
            missing[gname] = miss

    download_readiness = {
        'strict': True,
        'ok': (len(missing) == 0),
        'missing': missing,
    }

    if missing.get('prescription_main'):
        download_groups.pop('prescription_main', None)
    if missing.get('thematic_maps'):
        download_groups.pop('thematic_maps', None)
    if missing.get('indices_and_cluster'):
        download_groups.pop('indices_and_cluster', None)
    if missing.get('meta'):
        download_groups.pop('meta', None)
        download_groups.pop('reports', None)

    zip_bundles_ui = {
        'prescription_machine': f"api/download-pack/prescription_machine/{task_dir_name}",
        'prescription_map_bundle': f"api/download-pack/prescription_map_bundle/{task_dir_name}",
        'prescription_bundle': f"api/download-pack/prescription_bundle/{task_dir_name}",
        'fertilizer_map_bundle': f"api/download-pack/fertilizer_map/{task_dir_name}",
        'thematic_agb': f"api/download-pack/agb/{task_dir_name}",
        'thematic_pnc': f"api/download-pack/pnc/{task_dir_name}",
        'thematic_nni': f"api/download-pack/nni/{task_dir_name}",
        'thematic_cluster': f"api/download-pack/cluster/{task_dir_name}",
        'thematic_all': f"api/download-pack/thematic_all/{task_dir_name}",
        'project_all': f"api/download-zip/{task_dir_name}",
        'rasters_all': f"api/download-hd-zip/{task_dir_name}",
        'meta_bundle': f"api/download-pack/meta_bundle/{task_dir_name}",
        'reports': f"api/download-pack/meta_bundle/{task_dir_name}",
    }

    return {
        'output_dir': out_dir,
        'fertilizer_n_tif': fert_N_tif,
        'fertilizer_f_tif': fert_F_tif,
        'dji_machine_tif': dji_machine_tif,
        'dji_machine_zip': dji_machine_zip,
        'shapefile': None,
        'colored_tif': None,
        'metadata': metadata_path,
        'metadata_rel': 'metadata.json',
        'level_raster_uint8': None,
        'stats': stats,
        'fertilizer_plan': fertilizer_plan,
        'thresholds': stats['thresholds'],
        'task_dir': task_dir_name,
        'zip_urls': {k: v for k, v in zip_urls.items() if v},
        'zip_bundles': zip_bundles_ui,
        'download_groups': download_groups,
        'download_readiness': download_readiness,
        'fertilizer_overlay_png_url': overlay_png_url,
    }


def preview_prescription(
    multi_band_path: str,
    *,
    fertilizer_type: str = "urea",
    nitrogen_percent: float | None = None,
    Ns: float = 100.0,
    DAT: float = 30.0,
    preview_strategy: str | None = None,
    level_strategy: str | None = None,
    suggest_levels: tuple[int, ...] = (3,),
    x_mode: str | None = None,
    pnc_scale: float | None = None,
    veg_index_mode: str | None = None,
    crop_variety: str = 'general',
) -> dict:
    """生成处方前的快速预览信息（不落盘大文件）。

    设计目标：
    - 前端：拿到 min/max、recommended_breaks、recommended(levels)->rates
    - 单测：验证 kmeans_pnc 在 PNC 退化情况下会回退到 linear

    Parameters
    ----------
    multi_band_path:
        输入 RGB GeoTIFF。
    fertilizer_type/nitrogen_percent:
        用于确定氮含量比例（氮肥系数）。
    Ns/DAT:
        Nr 经验公式链参数。
    preview_strategy/level_strategy:
        预览（分级）策略，兼容历史字段。
    suggest_levels:
        需要输出推荐 rates 的等级数列表。
    x_mode/pnc_scale:
        RGB 公式链参数。

    Returns
    -------
    dict
        见 tests/test_preview_prescription.py 与 tests/test_preview_strategy_kmeans_pnc.py 期望字段。
    """
    cfg = Config(
        input_dir=os.path.dirname(multi_band_path),
        output_root="resources/output/",
        Ns=Ns,
        DAT=DAT,
        multi_band_path=multi_band_path,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        classification_mode="kmeans",
        x_mode=(x_mode if x_mode is not None else "rb"),
        pnc_scale=(pnc_scale if pnc_scale is not None else 10.0),
    )
    cfg.veg_index_mode = (veg_index_mode if veg_index_mode is not None else 'exg')

    logger = setup_logger()
    if not hasattr(logger, 'debug'):
        logger.debug = logger.info  # type: ignore[attr-defined]
    warnings: list[str] = []

    requested_strategy = (level_strategy or preview_strategy or "linear").lower()

    # 读取 RGB（优先走裁剪函数，方便单测 monkeypatch；失败再直接 rasterio 读）
    red: np.ndarray | None = None
    green: np.ndarray | None = None
    blue: np.ndarray | None = None
    try:
        bands, _t, _crs = crop_multi_band_by_field_boundary_rgb(multi_band_path, cfg.field_boundary_path)
        red = np.asarray(bands.get("red"), dtype=np.float32)
        green = np.asarray(bands.get("green"), dtype=np.float32)
        blue = np.asarray(bands.get("blue"), dtype=np.float32)
    except Exception as e:
        logger.info("preview_prescription | crop fallback to direct read: %s", e)
        with rasterio.open(multi_band_path) as src:
            if getattr(src, "count", 3) < 3:
                raise ValueError("multi_band_path 必须至少包含 3 个波段(R,G,B)")
            red = src.read(1).astype(np.float32)
            green = src.read(2).astype(np.float32)
            blue = src.read(3).astype(np.float32)

    if red is None or green is None or blue is None:
        raise ValueError('预览失败：RGB 波段读取为空')

    chain = compute_rgb_full_chain(
        red,
        green,
        blue,
        Ns=float(Ns),
        DAT=int(DAT),
        x_mode=cfg.x_mode,
        pnc_scale=cfg.pnc_scale,
        veg_index_mode=veg_index_mode,
        crop_variety=crop_variety,
    )

    nni = np.asarray(chain.get("nni"), dtype=np.float32)
    pnc = np.asarray(chain.get("pnc"), dtype=np.float32)
    nr = np.asarray(chain.get("nr"), dtype=np.float32)

    valid = np.isfinite(nr)
    if not valid.any():
        raise ValueError("预览失败：Nr 全为无效值")

    min_n = float(np.nanmin(nr[valid]))
    max_n = float(np.nanmax(nr[valid]))

    nf = float(cfg.nitrogen_fraction) if cfg.nitrogen_fraction else 0.46
    fert_min = float(min_n / nf) if nf > 0 else float("nan")
    fert_max = float(max_n / nf) if nf > 0 else float("nan")

    diagnostics = {
        "nni": {
            "min": float(np.nanmin(nni)) if np.isfinite(nni).any() else None,
            "max": float(np.nanmax(nni)) if np.isfinite(nni).any() else None,
            "unique_count": int(np.unique(nni[np.isfinite(nni)]).size) if np.isfinite(nni).any() else 0,
        },
        "pnc": {
            "min": float(np.nanmin(pnc)) if np.isfinite(pnc).any() else None,
            "max": float(np.nanmax(pnc)) if np.isfinite(pnc).any() else None,
            "unique_count": int(np.unique(pnc[np.isfinite(pnc)]).size) if np.isfinite(pnc).any() else 0,
        },
    }

    # kmeans_pnc：若 PNC 退化（unique<=1 或几乎无变幅），回退到 linear
    effective_strategy = requested_strategy
    if requested_strategy == "kmeans_pnc":
        pnc_vals = pnc[np.isfinite(pnc)]
        if pnc_vals.size == 0:
            effective_strategy = "linear"
            warnings.append("kmeans_pnc: PNC 无有效值，已回退到 linear")
        else:
            pmin = float(np.nanmin(pnc_vals))
            pmax = float(np.nanmax(pnc_vals))
            if (pmax - pmin) < 1e-6 or np.unique(pnc_vals).size <= 1:
                effective_strategy = "linear"
                warnings.append("kmeans_pnc: PNC 退化(近常量)，已回退到 linear")

    # recommended: 对每个 levels 返回 rates（等分 fert_min~fert_max）
    recommended: dict[int, dict[str, Any]] = {}
    for lv in suggest_levels or (3,):
        try:
            k = int(lv)
        except Exception:
            continue
        if k <= 0:
            continue
        if np.isfinite(fert_min) and np.isfinite(fert_max):
            if fert_max > fert_min:
                rates = list(np.linspace(fert_min, fert_max, num=k).astype(float))
            else:
                rates = [float(fert_min)] * k
        else:
            rates = [0.0] * k
        rates_kg_per_mu = [kg_per_ha_to_kg_per_mu(rate) for rate in rates]
        recommended[k] = {
            "rates": rates_kg_per_mu,
            "min": min(rates_kg_per_mu) if rates_kg_per_mu else None,
            "max": max(rates_kg_per_mu) if rates_kg_per_mu else None,
            "unit": CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
            "legacy_rates_kg_per_ha": rates,
        }

    recommended_breaks_kg_per_ha = (
        list(np.linspace(fert_min, fert_max, num=6).astype(float))
        if np.isfinite(fert_min) and np.isfinite(fert_max) and fert_max > fert_min
        else []
    )
    recommended_breaks = [
        kg_per_ha_to_kg_per_mu(value) for value in recommended_breaks_kg_per_ha
    ]

    return {
        "level_strategy": effective_strategy,
        "preview_strategy": effective_strategy,
        "warnings": warnings,
        "diagnostics": diagnostics,
        "recommended": recommended,
        "preview": {
            "strategy": preview_strategy or effective_strategy,
            "x_mode": cfg.x_mode,
            "pnc_scale": cfg.pnc_scale,
            "veg_index_mode": getattr(cfg, 'veg_index_mode', 'exg'),
        },
        "min_n": min_n,
        "max_n": max_n,
        "fertilizer_min": (kg_per_ha_to_kg_per_mu(fert_min) if np.isfinite(fert_min) else None),
        "fertilizer_max": (kg_per_ha_to_kg_per_mu(fert_max) if np.isfinite(fert_max) else None),
        "prescription_unit": CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
        "legacy_fertilizer_min_kg_per_ha": fert_min,
        "legacy_fertilizer_max_kg_per_ha": fert_max,
        "nitrogen_fraction": nf,
        "recommended_breaks": recommended_breaks,
        "legacy_recommended_breaks_kg_per_ha": recommended_breaks_kg_per_ha,
        "message": "ok",
    }


def read_latest_fertilizer_plan(output_root: str = "resources/output/") -> dict:
    """读取输出目录下最近一次任务的施肥方案与摘要信息。

    约定：任务输出目录名形如 nyygfx_YYYYmmddHHMMSS。

    Returns
    -------
    dict
        {
          'success': bool,
          'task_basename': str|None,
          'output_dir': str|None,
          'plan': dict,
          'metadata': dict|None,
          'error': str|None
        }
    """
    try:
        root = os.path.abspath(output_root)
        if not os.path.isdir(root):
            return {
                "success": False,
                "error": f"输出根目录不存在: {root}",
                "task_basename": None,
                "output_dir": None,
                "plan": {},
                "metadata": None,
            }

        candidates: list[str] = []
        for name in os.listdir(root):
            p = os.path.join(root, name)
            if os.path.isdir(p) and name.startswith("nyygfx_"):
                candidates.append(name)

        if not candidates:
            return {
                "success": True,
                "task_basename": None,
                "output_dir": None,
                "plan": {},
                "metadata": None,
            }

        latest = sorted(candidates)[-1]
        out_dir = os.path.join(root, latest)
        meta_path = os.path.join(out_dir, "metadata.json")
        meta_path_legacy = os.path.join(out_dir, "metadata_rgb.json")

        metadata = None
        if os.path.exists(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    metadata = json.load(f)
            except Exception:
                metadata = None
        elif os.path.exists(meta_path_legacy):
            try:
                with open(meta_path_legacy, "r", encoding="utf-8") as f:
                    metadata = json.load(f)
            except Exception:
                metadata = None

        plan: dict = {}
        if isinstance(metadata, dict):
            plan_obj = metadata.get("fertilizer_plan") or metadata.get("plan") or {}
            if isinstance(plan_obj, dict):
                plan = plan_obj

        return {
            "success": True,
            "task_basename": latest,
            "output_dir": out_dir,
            "plan": plan,
            "metadata": metadata,
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "task_basename": None,
            "output_dir": None,
            "plan": {},
            "metadata": None,
        }


def generate_prescription_diagnosis(
    multi_band_path: str,
    *,
    output_root: str = "resources/output/",
    Ns: float = 100.0,
    DAT: float = 30.0,
    veg_index_mode: str = 'exg',
) -> dict:
    """统一对外结构：RGB 诊断包装（不改变原处方链路）。"""
    base_data = {
        "health_status": None,
        "recommended_amount": 0.0,
        "confidence_score": None,
        "raw_features": None,
    }

    try:
        dat_int = int(DAT)
        res = generate_prescription(
            multi_band_path=multi_band_path,
            output_root=output_root,
            Ns=Ns,
            DAT=dat_int,
            veg_index_mode=veg_index_mode,
        )
        stats = res.get("stats") if isinstance(res, dict) else None
        if not isinstance(stats, dict):
            return {
                "code": 500,
                "message": "RGB 算法执行失败: 统计信息缺失",
                "data": base_data,
            }

        nni_mean = stats.get("nni_mean")
        if isinstance(nni_mean, (int, float)):
            if nni_mean >= 1.05:
                health_status = "健康"
            elif nni_mean >= 0.9:
                health_status = "轻度缺氮"
            else:
                health_status = "重度缺肥"
        else:
            health_status = None

        recommended_amount = stats.get("mean_f")
        if recommended_amount is None:
            recommended_amount = stats.get("total_fertilizer_mass_area_weighted_kg")

        confidence_score = 1.0 if stats.get("has_valid_fert_img") else 0.0
        raw_features = {
            "nni_mean": nni_mean,
            "nni_min": stats.get("nni_min"),
            "nni_max": stats.get("nni_max"),
            "agb_min": stats.get("index_stats", {}).get("agb", {}).get("min") if isinstance(stats.get("index_stats"), dict) else None,
            "pnc_min": stats.get("index_stats", {}).get("pnc", {}).get("min") if isinstance(stats.get("index_stats"), dict) else None,
            "vari_mean": stats.get("index_stats", {}).get("vari", {}).get("mean") if isinstance(stats.get("index_stats"), dict) else None,
            "veg_index_mode": veg_index_mode,
        }

        return {
            "code": 200,
            "message": "RGB 诊断计算完成",
            "data": {
                "health_status": health_status,
                "recommended_amount": round(float(recommended_amount or 0.0), 2),
                "confidence_score": round(float(confidence_score), 2),
                "raw_features": raw_features,
            },
        }
    except Exception as exc:
        return {
            "code": 500,
            "message": f"RGB 算法执行失败: {exc}",
            "data": base_data,
        }


def _rgb_bounded_entrypoint(function):
    """Give the complete RGB request one admitted, cleanup-safe disk scope."""

    @wraps(function)
    def wrapped(*args, **kwargs):
        if os.environ.get("FAST_MODE") == "1":
            return function(*args, **kwargs)
        input_path = kwargs.get("multi_band_path")
        if input_path is None and args:
            input_path = args[0]
        estimated_pixels = 1
        if input_path and os.path.isfile(os.fspath(input_path)):
            with rasterio.open(os.fspath(input_path)) as source:
                source_pixels = int(source.width) * int(source.height)
                boundary_mode = str(kwargs.get("boundary_mode") or "auto").lower().strip()
                if boundary_mode == "auto":
                    cap = int(os.environ.get("SMART_MAX_PIXELS_FOR_COMPUTE", "1000000"))
                    estimated_pixels = min(source_pixels, max(1, cap))
                else:
                    estimated_pixels = source_pixels
        required_bytes = estimate_temp_storage_bytes(
            max(1, estimated_pixels),
            1,
            layers=22,
            itemsize=4,
            safety_factor=1.15,
        )
        with TemporaryRasterWorkspace(
            root=_rgb_temp_root(),
            prefix="rgb_main_path_",
            required_bytes=required_bytes,
            temp_contract=TempStorageContract.from_environment(),
        ) as workspace:
            token = _RGB_BOUNDED_WORKSPACE.set(os.fspath(workspace.path))
            try:
                return function(*args, **kwargs)
            finally:
                _RGB_BOUNDED_WORKSPACE.reset(token)

    return wrapped


generate_prescription = _rgb_bounded_entrypoint(generate_prescription)

