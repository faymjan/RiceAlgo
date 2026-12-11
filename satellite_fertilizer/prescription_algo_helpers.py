from __future__ import annotations

import os
import logging
from typing import List, Tuple

import numpy as np
from sklearn.cluster import MiniBatchKMeans

from config import APP_LOGGER_NAMESPACE

APP_LOGGER = logging.getLogger(APP_LOGGER_NAMESPACE).getChild('prescription_algo_helpers')

try:
    import scipy.ndimage as ndi
    from skimage.transform import resize
except Exception:  # pragma: no cover
    ndi = None
    resize = None

# KMeans large-image protection: max samples used for fitting.
KMEANS_MAX_FIT_SAMPLES = int(os.environ.get('KMEANS_MAX_FIT_SAMPLES', '200000'))


def safe_gaussian_filter(data: np.ndarray, mask: np.ndarray, sigma: float = 1.5) -> np.ndarray:
    """NaN-safe Gaussian smoothing using normalized convolution."""
    if ndi is None:
        return data
    m = mask.astype(bool, copy=False)
    weights = m.astype(np.float32, copy=False)
    data_filled = np.where(m & np.isfinite(data), data, 0.0).astype(np.float32, copy=False)

    filtered_data = ndi.gaussian_filter(data_filled, sigma=float(sigma))
    filtered_weights = ndi.gaussian_filter(weights, sigma=float(sigma))

    safe_w = np.where(filtered_weights > 1e-6, filtered_weights, 1.0).astype(np.float32, copy=False)
    out = (filtered_data / safe_w).astype(np.float32, copy=False)
    return np.where(m, out, np.nan).astype(np.float32, copy=False)


def fast_safe_gaussian_filter(data: np.ndarray, mask: np.ndarray, sigma=1.5, downscale_factor=4):
    """Fast NaN-safe normalized Gaussian smoothing by downsampling first."""
    if resize is None or data.shape[0] < 1000 or data.shape[1] < 1000:
        return safe_gaussian_filter(data, mask, sigma)

    H, W = data.shape
    new_H, new_W = H // downscale_factor, W // downscale_factor

    data_small = resize(data, (new_H, new_W), order=0, anti_aliasing=False, preserve_range=True)
    mask_small = resize(mask.astype(np.float32), (new_H, new_W), order=0, anti_aliasing=False, preserve_range=True) > 0.5

    small_sigma = max(0.5, sigma / downscale_factor)

    weights_small = mask_small.astype(np.float32)
    data_filled_small = np.where(mask_small, data_small, 0.0).astype(np.float32)

    filtered_data = ndi.gaussian_filter(data_filled_small, sigma=small_sigma)
    filtered_weights = ndi.gaussian_filter(weights_small, sigma=small_sigma)

    safe_weights = np.where(filtered_weights > 1e-6, filtered_weights, 1.0)
    result_small = filtered_data / safe_weights

    result_large = resize(result_small, (H, W), order=1, anti_aliasing=False, preserve_range=True)

    return np.where(mask, result_large, np.nan).astype(np.float32)


def classify_prescription(fert_img, levels, mode='kmeans'):
    logger = APP_LOGGER
    flat = fert_img.reshape(-1, 1)
    valid = ~np.isnan(flat[:, 0])
    vals = flat[valid]
    if levels <= 0:
        raise ValueError('levels 必须>=1')

    if vals.size > 0:
        vmin = float(np.nanmin(vals))
        vmax = float(np.nanmax(vals))
        if (vmax - vmin) < 1e-4:
            logger.warning('fert_img 数值变化过小 (max-min=%.8f < 1e-4)，自动退化为单级(level=0)，跳过 %s 分级', vmax - vmin, mode)
            level_map = np.zeros(fert_img.shape, dtype=np.int32)
            thresholds = [vmin]
            return level_map, thresholds

    if mode == 'kmeans':
        if vals.size == 0:
            level_map = np.full(fert_img.shape, -1, dtype=np.int32)
            thresholds = []
            logger.debug('classify_prescription 输入全部 NaN，返回全 -1')
            return level_map, thresholds

        vals_fit = vals
        if KMEANS_MAX_FIT_SAMPLES > 0 and vals.shape[0] > KMEANS_MAX_FIT_SAMPLES:
            rng = np.random.default_rng(0)
            idx = rng.choice(vals.shape[0], size=KMEANS_MAX_FIT_SAMPLES, replace=False)
            vals_fit = vals[idx]
            logger.info('KMeans 采样拟合: total_valid=%d fit_samples=%d', int(vals.shape[0]), int(vals_fit.shape[0]))

        uniq_vals = np.unique(vals_fit)
        uniq_count = uniq_vals.size
        if uniq_count <= 1:
            logger.info('输入仅一个唯一值，输出单级(level=0)，跳过 KMeans')
            level_map = np.zeros(fert_img.shape, dtype=np.int32)
            thresholds = [float(uniq_vals[0])] if uniq_count == 1 else []
            return level_map, thresholds

        k = min(levels, uniq_count)
        try:
            vals_fit_f32 = np.asarray(vals_fit, dtype=np.float32)
            km = MiniBatchKMeans(
                n_clusters=k,
                random_state=42,
                batch_size=10000,
                n_init='auto',
                max_iter=100,
            ).fit(vals_fit_f32)

            centers = km.cluster_centers_.flatten()  # type: ignore[attr-defined]
            order = np.argsort(centers)
            centers_sorted = centers[order]

            v = vals[:, 0].astype(np.float32)
            boundaries = (centers_sorted[:-1] + centers_sorted[1:]) / 2.0
            ranked = np.digitize(v, boundaries).astype(np.int32)

            labels = np.full(flat.shape[0], -1, dtype=np.int32)
            labels[valid] = ranked
            level_map = labels.reshape(fert_img.shape)
            thresholds = centers_sorted
        except Exception:
            logger.exception('KMeans 聚类失败')
            raise
    elif mode == 'quantile':
        if vals.size == 0:
            level_map = np.full(fert_img.shape, -1, dtype=np.int32)
            thresholds = []
        else:
            qs = np.linspace(0, 1, levels + 1)
            quantiles = np.quantile(vals, qs)
            thresholds = quantiles[1:]
            # np.digitize with right=True assigns the max value to bin `levels` (out of range).
            # Clip to [0, levels-1] so every valid pixel maps to a valid level.
            ranked = np.clip(
                np.digitize(vals[:, 0], thresholds, right=True).astype(np.int32),
                0, levels - 1,
            )
            labels = np.full(flat.shape[0], -1, dtype=np.int32)
            labels[valid] = ranked
            level_map = labels.reshape(fert_img.shape)
        logger.debug('quantile 分级完成 thresholds=%s', thresholds)
    elif mode == 'equal':
        vmin = float(np.nanmin(vals))
        vmax = float(np.nanmax(vals))
        thresholds = np.linspace(vmin, vmax, levels + 1)[1:]
        ranked = np.clip(
            np.digitize(vals[:, 0], thresholds, right=True).astype(np.int32),
            0, levels - 1,
        )
        labels = np.full(flat.shape[0], -1, dtype=np.int32)
        labels[valid] = ranked
        level_map = labels.reshape(fert_img.shape)
        logger.debug('equal 分级完成 thresholds=%s', thresholds)
    else:
        raise ValueError(f'未知分级模式: {mode}')
    return level_map, thresholds


def derive_level_rates(levels, nr_n_kg_img, nitrogen_fraction, user_rates=None):
    if user_rates is not None:
        if len(user_rates) != int(levels):
            raise ValueError('level_rates 长度必须与 levels 一致')
        return list(user_rates)
    if not nitrogen_fraction or float(nitrogen_fraction) <= 0:
        raise ValueError(f'nitrogen_fraction 必须大于 0，当前值: {nitrogen_fraction}')
    finite = np.isfinite(nr_n_kg_img)
    if not finite.any():
        return [0.0 for _ in range(int(levels))]
    n_min = float(np.min(nr_n_kg_img[finite]))
    n_max = float(np.max(nr_n_kg_img[finite]))
    fert_min = n_min / nitrogen_fraction
    fert_max = n_max / nitrogen_fraction
    return list(np.linspace(fert_min, fert_max, int(levels)))


def classify_by_ranges(fert_img: np.ndarray, level_ranges: List[Tuple[float, float]]):
    logger = APP_LOGGER
    warnings_list = []
    flat = fert_img.reshape(-1)
    _f = np.isfinite(flat)
    if not _f.any():
        logger.warning('classify_by_ranges 输入 fert_img 全为无效值，无法按区间分级')
        return None, [], ['fert_img 全为无效值，无法按区间分级']
    vmin = float(np.min(flat[_f]))
    vmax = float(np.max(flat[_f]))
    logger.debug('classify_by_ranges 输入 fert_img 范围: min=%.6f max=%.6f', vmin, vmax)
    cleaned = []
    for idx, (a, b) in enumerate(level_ranges):
        orig_a, orig_b = a, b
        if a < vmin or b > vmax:
            warnings_list.append(f'范围第{idx + 1}段超出边界, 已裁剪到 {max(vmin, a):.4f}-{min(vmax, b):.4f}')
            a = max(vmin, a)
            b = min(vmax, b)
        if a >= b:
            warnings_list.append(f'范围第{idx + 1}段无效(起止相同或倒置): {orig_a}-{orig_b}, 已跳过')
            continue
        cleaned.append((a, b))
    if not cleaned:
        return None, [], warnings_list
    level_map = np.full(fert_img.shape, -1, dtype=np.int16)
    for lvl, (a, b) in enumerate(cleaned):
        mask = (fert_img >= a) & (fert_img < b if lvl < len(cleaned) - 1 else fert_img <= b)
        level_map[mask] = lvl
    if (level_map == -1).any():
        last_idx = len(cleaned) - 1
        unclassified_finite = (level_map == -1) & ~np.isnan(fert_img)
        if unclassified_finite.any():
            logger.warning('classify_by_ranges: %d 个有效像素未被任何区间覆盖，归入最后一级', int(unclassified_finite.sum()))
        level_map[unclassified_finite] = last_idx
    # NaN pixels remain -1; cast sentinel to 255 intentionally for uint8 callers
    result = level_map.copy()
    result[level_map == -1] = 255
    result = result.astype(np.uint8)
    unique_levels, counts = np.unique(result, return_counts=True)
    logger.debug(
        'classify_by_ranges level_map 等级分布: %s',
        ', '.join([f'level={int(l)} count={int(c)}' for l, c in zip(unique_levels, counts)]),
    )
    return result, cleaned, warnings_list


def build_plan(level_rates, level_counts, fertilizer_type, level_percent):
    plan = {}
    if not level_rates:
        return plan
    counts_map = {idx: cnt for idx, cnt in (level_counts or [])}
    percent_map = level_percent or {}
    for idx, rate in enumerate(level_rates):
        zone_key = f'zone_{idx + 1}'
        plan[zone_key] = {
            'label': f'等级{idx + 1}',
            'fertilizer_type': fertilizer_type,
            'amount': float(rate),
            'pixel_count': int(counts_map.get(idx, 0)),
            'percent': float(percent_map.get(str(idx), 0.0)),
        }
    return plan


def safe_float(x: float) -> float | None:
    try:
        v = float(x)
        if np.isnan(v) or np.isinf(v):
            return None
        return v
    except Exception:
        return None


def build_overlay_data(fert_img: np.ndarray, crop_mask: np.ndarray | None) -> np.ndarray:
    arr = np.asarray(fert_img, dtype=np.float32)
    valid = np.isfinite(arr) & (arr != -9999.0)
    if crop_mask is not None:
        valid = valid & np.asarray(crop_mask, dtype=bool)
    return np.where(valid, arr, np.nan).astype(np.float32, copy=False)

