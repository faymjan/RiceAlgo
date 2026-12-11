import os
import logging
import numpy as np
from skimage.feature import graycomatrix, graycoprops
from sklearn.cluster import KMeans
from sklearn.exceptions import ConvergenceWarning
import warnings

# NEW: optional accelerators
try:
    import numexpr as ne  # type: ignore
except Exception:  # pragma: no cover
    ne = None

try:
    import scipy.ndimage as ndi  # type: ignore
except Exception:  # pragma: no cover
    ndi = None

try:
    from skimage.transform import resize  # type: ignore
except Exception:  # pragma: no cover
    resize = None

from crops import (
    get_crop_strategy,
    resolve_crop_runtime_context,
    resolve_spatial_adaptive_controls,
    resolve_stage_weak_enhance,
)
from config import APP_LOGGER_NAMESPACE, KG_HA_TO_KG_MU, KG_MU_TO_KG_HA, M2_PER_MU
from config import PrescriptionError

logger = logging.getLogger(APP_LOGGER_NAMESPACE).getChild('processing')

def normalize_bands(*bands, epsilon=1e-8):
    """
    多通道归一化（常规卫星影像均可）
    输入：若干波段（如red, green, blue...），形状一致
    输出：归一化后的各通道
    """
    total = np.sum(bands, axis=0) + epsilon
    normed = [band / total for band in bands]
    return tuple(normed)

def _safe_scale_to_uint8(arr):
    arr = np.nan_to_num(arr)
    finite = np.isfinite(arr)
    if not finite.any():
        return np.zeros_like(arr, dtype=np.uint8)
    vmin = float(np.min(arr[finite]))
    vmax = float(np.max(arr[finite]))
    if not np.isfinite(vmin) or not np.isfinite(vmax) or vmax - vmin <= 1e-12:
        return np.zeros_like(arr, dtype=np.uint8)
    scaled = (arr - vmin) / (vmax - vmin)
    return (scaled * 255).clip(0,255).astype(np.uint8)


def apply_display_super_resolution(data: np.ndarray, scale_factor: int = 4) -> np.ndarray:
    """Display-only SR: bicubic upsampling + unsharp masking, NaN-safe."""
    if data is None:
        return np.asarray([], dtype=np.float32)

    arr = np.asarray(data, dtype=np.float32)
    if arr.size == 0:
        return arr

    scale = max(1, int(scale_factor))
    if scale == 1 or resize is None:
        return arr

    valid_mask = np.isfinite(arr)
    fill_value = float(np.nanmean(arr[valid_mask])) if valid_mask.any() else 0.0
    safe_arr = np.where(valid_mask, arr, fill_value)

    h, w = safe_arr.shape
    new_h, new_w = int(h * scale), int(w * scale)

    upscaled = resize(
        safe_arr,
        (new_h, new_w),
        order=3,
        preserve_range=True,
        anti_aliasing=True,
    ).astype(np.float32, copy=False)
    mask_up = resize(
        valid_mask.astype(np.float32),
        (new_h, new_w),
        order=1,
        preserve_range=True,
        anti_aliasing=False,
    ) > 0.5

    if ndi is not None:
        blurred = ndi.gaussian_filter(upscaled, sigma=1.0)
        sharpened = upscaled + 1.5 * (upscaled - blurred)
    else:
        sharpened = upscaled

    return np.where(mask_up, sharpened, np.nan).astype(np.float32, copy=False)

def _normalize_sentinel_dn_to_reflectance(red, nir, rededge, *, band_radiometry: dict | None = None):
    """Decode Sentinel-2 values once, preferring per-band metadata.

    Rasterio reads stored samples without applying GDAL/STAC scale or offset.
    ``band_radiometry`` therefore describes the raw-to-physical transform
    ``physical = raw * scale + offset`` for each participating band.  Bands
    without metadata retain the historical DN/10000 heuristic.
    """
    red_arr = np.asarray(red, dtype=np.float32)
    nir_arr = np.asarray(nir, dtype=np.float32)
    rededge_arr = np.asarray(rededge, dtype=np.float32)

    # NaN-safe max check across all three bands
    m_red = float(np.nanmax(red_arr)) if red_arr.size > 0 else 0.0
    m_nir = float(np.nanmax(nir_arr)) if nir_arr.size > 0 else 0.0
    m_re = float(np.nanmax(rededge_arr)) if rededge_arr.size > 0 else 0.0
    max_val = max(m_red, m_nir, m_re)

    fallback_scale = np.float32(1.0 / 10000.0) if np.isfinite(max_val) and max_val > 100.0 else np.float32(1.0)
    metadata = dict(band_radiometry or {})

    def _decode(values: np.ndarray, band_name: str) -> np.ndarray:
        transform = metadata.get(band_name)
        if transform is None:
            return (values * fallback_scale).astype(np.float32, copy=False)
        scale = float(transform.get('scale', 1.0))
        offset = float(transform.get('offset', 0.0))
        if not np.isfinite(scale) or not np.isfinite(offset):
            raise PrescriptionError('RADIOMETRY_METADATA_INVALID', f'{band_name} scale/offset 必须为有限数值。')
        return (values * np.float32(scale) + np.float32(offset)).astype(np.float32, copy=False)

    return _decode(red_arr, 'red'), _decode(nir_arr, 'nir'), _decode(rededge_arr, 'rededge')

# ------------------- 植被指数（论文主推） -------------------

_NE_ALLOWED_EXPRESSIONS: dict[str, callable] = {
    "nir + re": lambda d: d["nir"] + d["re"],
    "(nir - re) / (nir + re + 1e-8)": lambda d: (d["nir"] - d["re"]) / (d["nir"] + d["re"] + 1e-8),
    "red + 1e-6": lambda d: d["red"] + 1e-6,
    "nir / (red + 1e-8)": lambda d: d["nir"] / (d["red"] + 1e-8),
    "re + eps": lambda d: d["re"] + d["eps"],
    "(nir / (re + 1e-8)) - 1.0": lambda d: (d["nir"] / (d["re"] + 1e-8)) - 1.0,
    "nir + red + 0.16": lambda d: d["nir"] + d["red"] + 0.16,
    "1.16 * (nir - red) / (nir + red + 0.16 + 1e-8)": lambda d: 1.16 * (d["nir"] - d["red"]) / (d["nir"] + d["red"] + 0.16 + 1e-8),
    "local_sqr_mean - local_mean**2": lambda d: d["local_sqr_mean"] - d["local_mean"] ** 2,
    "0.447 * (exg ** 2) - 0.0954 * exg + 0.1401": lambda d: 0.447 * (d["exg"] ** 2) - 0.0954 * d["exg"] + 0.1401,
    "3.57 * (agb_safe ** (-0.31))": lambda d: 3.57 * (d["agb_safe"] ** (-0.31)),
    "705.61 * (rb_index_clipped ** 2) - 3450.2 * rb_index_clipped + 1364.8": lambda d: 705.61 * (d["rb_index_clipped"] ** 2) - 3450.2 * d["rb_index_clipped"] + 1364.8,
    "(pnc_f * 1000.0) / nc_safe": lambda d: (d["pnc_f"] * 1000.0) / d["nc_safe"],
}


def _ne_eval(expr: str, **local_dict):
    """Evaluate known numeric expressions via numexpr or a strict numpy dispatcher."""
    if expr not in _NE_ALLOWED_EXPRESSIONS:
        raise PrescriptionError('UNSAFE_EXPRESSION_BLOCKED', f'表达式不在允许列表中: {expr}')
    if ne is not None:
        return ne.evaluate(expr, local_dict=local_dict)
    return _NE_ALLOWED_EXPRESSIONS[expr](local_dict)


def calculate_ndvi(red_band: np.ndarray, nir_band: np.ndarray) -> np.ndarray:
    """Calculate NDVI from red and NIR bands with stable zero-division handling."""
    red = np.asarray(red_band, dtype=np.float32)
    nir = np.asarray(nir_band, dtype=np.float32)
    denominator = (nir + red).astype(np.float32, copy=False)
    safe_denominator = np.where(np.abs(denominator) < 1e-8, 1e-8, denominator)
    ndvi = (nir - red) / safe_denominator
    return np.clip(ndvi, -1.0, 1.0).astype(np.float32, copy=False)


def calculate_index(band_a: np.ndarray, band_b: np.ndarray) -> np.ndarray:
    """Generic index: (band_b - band_a) / (band_b + band_a)."""
    a = np.asarray(band_a, dtype=np.float32)
    b = np.asarray(band_b, dtype=np.float32)
    denominator = (b + a).astype(np.float32, copy=False)
    safe_denominator = np.where(np.abs(denominator) < 1e-8, 1e-8, denominator)
    idx = (b - a) / safe_denominator
    return np.clip(idx, -1.0, 1.0).astype(np.float32, copy=False)


def kg_ha_to_kg_mu(x: float) -> float:
    return float(x) * KG_HA_TO_KG_MU


def kg_mu_to_kg_ha(x: float) -> float:
    return float(x) * KG_MU_TO_KG_HA


def n_to_product(n_kg_ha: float, n_ratio: float) -> float:
    return kg_ha_to_kg_mu(float(n_kg_ha)) / max(1e-8, float(n_ratio))


def product_to_n(product_kg_mu: float, n_ratio: float) -> float:
    return kg_mu_to_kg_ha(float(product_kg_mu) * float(n_ratio))


def _debug_stats(arr: np.ndarray, mask: np.ndarray) -> tuple[float, float, float]:
    vals = np.asarray(arr, dtype=np.float32)[mask]
    if vals.size == 0:
        return float('nan'), float('nan'), float('nan')
    return float(np.min(vals)), float(np.max(vals)), float(np.mean(vals))


def _resolve_valid_thresholds(
    ndvi: np.ndarray,
    ndre: np.ndarray,
    has_true_red: bool,
    valid_thresholds: dict,
) -> tuple[float, float, dict]:
    ndvi_min = float(valid_thresholds.get('ndvi_min_with_true_red', 0.25))
    ndre_min = float(valid_thresholds.get('ndre_min_two_band', 0.05))
    adaptive = dict(valid_thresholds.get('adaptive') or {})
    enabled = bool(adaptive.get('enabled', False))
    details = {
        'enabled': enabled,
        'ndvi_min_base': ndvi_min,
        'ndre_min_base': ndre_min,
        'ndvi_min_used': ndvi_min,
        'ndre_min_used': ndre_min,
    }
    if not enabled:
        return ndvi_min, ndre_min, details

    min_samples = max(32, int(adaptive.get('min_samples', 400) or 400))
    ndvi_pct = float(adaptive.get('ndvi_percentile', 30) or 30)
    ndre_pct = float(adaptive.get('ndre_percentile', 25) or 25)
    ndvi_floor = float(adaptive.get('ndvi_floor', 0.12) or 0.12)
    ndre_floor = float(adaptive.get('ndre_floor', 0.03) or 0.03)

    ndre_finite = np.asarray(ndre, dtype=np.float32)
    ndre_finite = ndre_finite[np.isfinite(ndre_finite)]
    if ndre_finite.size >= min_samples:
        ndre_p = float(np.percentile(ndre_finite, ndre_pct))
        ndre_min = min(ndre_min, max(ndre_floor, ndre_p))

    if has_true_red:
        ndvi_finite = np.asarray(ndvi, dtype=np.float32)
        ndvi_finite = ndvi_finite[np.isfinite(ndvi_finite)]
        if ndvi_finite.size >= min_samples:
            ndvi_p = float(np.percentile(ndvi_finite, ndvi_pct))
            ndvi_min = min(ndvi_min, max(ndvi_floor, ndvi_p))

    details.update({
        'ndvi_min_used': float(ndvi_min),
        'ndre_min_used': float(ndre_min),
        'min_samples': min_samples,
        'ndvi_percentile': ndvi_pct,
        'ndre_percentile': ndre_pct,
    })
    return float(ndvi_min), float(ndre_min), details


def _build_joint_valid_mask(
    ndvi: np.ndarray,
    ndre: np.ndarray,
    has_true_red: bool,
    ndvi_min: float,
    ndre_min: float,
    crop_mask: np.ndarray | None = None,
    quality_mask: np.ndarray | None = None,
) -> tuple[np.ndarray, dict]:
    ndvi_arr = np.asarray(ndvi, dtype=np.float32)
    ndre_arr = np.asarray(ndre, dtype=np.float32)
    if ndvi_arr.shape != ndre_arr.shape:
        raise PrescriptionError('INDEX_SHAPE_MISMATCH', 'ndvi and ndre shape mismatch.')

    finite_ndre = np.isfinite(ndre_arr)
    finite_ndvi = np.isfinite(ndvi_arr)
    if bool(has_true_red):
        threshold_mask = finite_ndvi & finite_ndre & (ndvi_arr > float(ndvi_min)) & (ndre_arr > float(ndre_min))
    else:
        threshold_mask = finite_ndre & (ndre_arr > float(ndre_min))

    joint_mask = np.asarray(threshold_mask, dtype=bool).copy()
    crop_used = crop_mask is not None
    quality_used = quality_mask is not None
    crop_mask_arr = None
    quality_mask_arr = None

    if crop_used:
        crop_mask_arr = np.asarray(crop_mask, dtype=bool)
        if crop_mask_arr.shape != joint_mask.shape:
            raise PrescriptionError('CROP_MASK_SHAPE_MISMATCH', 'crop_mask shape must match input bands.')
        joint_mask &= crop_mask_arr

    if quality_used:
        quality_mask_arr = np.asarray(quality_mask, dtype=bool)
        if quality_mask_arr.shape != joint_mask.shape:
            raise PrescriptionError('QUALITY_MASK_SHAPE_MISMATCH', 'quality_mask shape must match input bands.')
        joint_mask &= quality_mask_arr

    total_pixels = int(joint_mask.size)
    threshold_count = int(np.count_nonzero(threshold_mask))
    joint_count = int(np.count_nonzero(joint_mask))
    details = {
        'total_pixels': total_pixels,
        'threshold_count': threshold_count,
        'threshold_ratio': float(threshold_count / max(1, total_pixels)),
        'joint_count': joint_count,
        'joint_ratio': float(joint_count / max(1, total_pixels)),
        'has_true_red': bool(has_true_red),
        'crop_mask_used': bool(crop_used),
        'quality_mask_used': bool(quality_used),
    }
    if crop_mask_arr is not None:
        crop_count = int(np.count_nonzero(crop_mask_arr))
        details['crop_count'] = crop_count
        details['crop_ratio'] = float(crop_count / max(1, total_pixels))
    if quality_mask_arr is not None:
        quality_count = int(np.count_nonzero(quality_mask_arr))
        details['quality_count'] = quality_count
        details['quality_ratio'] = float(quality_count / max(1, total_pixels))
    return joint_mask, details


def _resolve_reference_window(
    valid_ndre: np.ndarray,
    ref_percentiles: dict,
    total_valid_pixels: int,
) -> tuple[float, float, dict]:
    p_low = float(ref_percentiles.get('low', 90))
    p_high = float(ref_percentiles.get('high', 98))
    adaptive = dict(ref_percentiles.get('adaptive') or {})
    enabled = bool(adaptive.get('enabled', False))
    details = {
        'enabled': enabled,
        'p_low_base': p_low,
        'p_high_base': p_high,
        'p_low_used': p_low,
        'p_high_used': p_high,
    }
    if not enabled:
        return p_low, p_high, details

    sample_count = int(valid_ndre.size)
    min_samples = max(64, int(adaptive.get('min_samples', 500) or 500))
    coverage_gate = float(adaptive.get('coverage_gate', 0.12) or 0.12)
    coverage = (sample_count / max(1, int(total_valid_pixels))) if total_valid_pixels > 0 else 0.0

    # Dense scenes keep the original high-end window; sparse/unstable scenes widen it.
    if sample_count >= min_samples and coverage >= coverage_gate:
        p_low_used = p_low
        p_high_used = p_high
        strategy = 'default_dense'
    elif sample_count >= max(128, min_samples // 2):
        p_low_used = float(adaptive.get('mid_low', 85) or 85)
        p_high_used = float(adaptive.get('mid_high', 95) or 95)
        strategy = 'mid_widen'
    else:
        p_low_used = float(adaptive.get('sparse_low', 80) or 80)
        p_high_used = float(adaptive.get('sparse_high', 92) or 92)
        strategy = 'sparse_widen'

    p_low_used = max(1.0, min(99.0, p_low_used))
    p_high_used = max(p_low_used + 1.0, min(99.9, p_high_used))
    details.update({
        'p_low_used': p_low_used,
        'p_high_used': p_high_used,
        'sample_count': sample_count,
        'coverage': float(coverage),
        'strategy': strategy,
    })
    return float(p_low_used), float(p_high_used), details


def _mask_aware_smooth(data: np.ndarray, valid_mask: np.ndarray, sigma: float) -> np.ndarray:
    """NaN-safe normalized convolution that avoids background bleed into valid pixels."""
    if ndi is None:
        return np.asarray(data, dtype=np.float32)
    arr = np.asarray(data, dtype=np.float32)
    mask = np.asarray(valid_mask, dtype=bool)
    if not np.any(mask):
        return arr

    values = np.where(mask, arr, 0.0).astype(np.float32, copy=False)
    weights = mask.astype(np.float32, copy=False)
    sigma_safe = max(0.5, float(sigma))
    filtered_values = ndi.gaussian_filter(values, sigma=sigma_safe)
    filtered_weights = ndi.gaussian_filter(weights, sigma=sigma_safe)
    safe_weights = np.where(filtered_weights > 1e-6, filtered_weights, 1.0)
    smoothed = filtered_values / safe_weights
    out = arr.copy()
    out[mask] = smoothed[mask]
    return out.astype(np.float32, copy=False)


def _safe_corrcoef(x: np.ndarray, y: np.ndarray) -> float:
    xv = np.asarray(x, dtype=np.float32)
    yv = np.asarray(y, dtype=np.float32)
    if xv.size < 4 or yv.size < 4:
        return float('nan')
    if float(np.nanstd(xv)) < 1e-8 or float(np.nanstd(yv)) < 1e-8:
        return float('nan')
    try:
        return float(np.corrcoef(xv, yv)[0, 1])
    except Exception:
        return float('nan')


def _safe_rank_corrcoef(x: np.ndarray, y: np.ndarray) -> float:
    xv = np.asarray(x, dtype=np.float32)
    yv = np.asarray(y, dtype=np.float32)
    if xv.size < 4 or yv.size < 4:
        return float('nan')
    try:
        rx = np.argsort(np.argsort(xv)).astype(np.float32, copy=False)
        ry = np.argsort(np.argsort(yv)).astype(np.float32, copy=False)
        return _safe_corrcoef(rx, ry)
    except Exception:
        return float('nan')


def _water_filling_mean_restore(
    values: np.ndarray,
    valid_mask: np.ndarray,
    *,
    lower: float,
    upper: float,
    target_mean: float,
    max_iter: int = 8,
    tol: float = 1e-6,
) -> tuple[np.ndarray, dict]:
    """Restore masked mean under [lower, upper] box constraints.

    Inputs:
        values: 2D float array.
        valid_mask: same shape as values; only True pixels participate.
        lower/upper: hard bounds applied before and during restoration.
        target_mean: desired mean over valid pixels.

    Returns:
        (restored_values, meta)
        - restored_values keeps original shape.
        - pixels outside valid_mask are untouched.
        - when target_mean is infeasible under bounds, outputs saturates at bounds and
          meta['hit_bound'] becomes True.
    """
    out = np.asarray(values, dtype=np.float32).copy()
    valid = np.asarray(valid_mask, dtype=bool)
    meta = {
        'applied': False,
        'iters': 0,
        'target_mean': float(target_mean),
        'before_mean': None,
        'after_mean': None,
        'residual': None,
        'hit_bound': False,
    }
    if not np.any(valid):
        return out, meta

    lo = float(lower)
    hi = float(upper)
    if hi <= lo + 1e-8:
        return out, meta

    out[valid] = np.clip(out[valid], lo, hi).astype(np.float32, copy=False)
    before = float(np.mean(out[valid]))
    meta['before_mean'] = before
    target = float(target_mean)

    for i in range(max(1, int(max_iter))):
        cur = float(np.mean(out[valid]))
        residual = float(target - cur)
        meta['iters'] = int(i + 1)
        if abs(residual) <= float(tol):
            break

        if residual > 0.0:
            movable = valid & (out < (hi - 1e-8))
            movable_count = int(np.count_nonzero(movable))
            if movable_count <= 0:
                meta['hit_bound'] = True
                break
            inc = residual * (int(np.count_nonzero(valid)) / max(1, movable_count))
            out[movable] = np.minimum(np.float32(hi), out[movable] + np.float32(inc)).astype(np.float32, copy=False)
        else:
            movable = valid & (out > (lo + 1e-8))
            movable_count = int(np.count_nonzero(movable))
            if movable_count <= 0:
                meta['hit_bound'] = True
                break
            dec = abs(residual) * (int(np.count_nonzero(valid)) / max(1, movable_count))
            out[movable] = np.maximum(np.float32(lo), out[movable] - np.float32(dec)).astype(np.float32, copy=False)

    after = float(np.mean(out[valid]))
    meta['after_mean'] = after
    meta['residual'] = float(target - after)
    meta['applied'] = True
    return out, meta


def _resolve_vi_ref(valid_ndre: np.ndarray, ref_mask: np.ndarray, ref_details: dict, thresholds: dict) -> tuple[float, dict]:
    vals = np.asarray(valid_ndre[ref_mask], dtype=np.float32) if np.any(ref_mask) else np.asarray(valid_ndre, dtype=np.float32)
    vals = vals[np.isfinite(vals)]
    details = {
        'method': 'fallback_mean',
        'sample_count': int(vals.size),
    }
    if vals.size == 0:
        return 0.0, details

    estimator_cfg = dict((thresholds or {}).get('reference_estimator') or {})
    dense_trim_ratio = float(estimator_cfg.get('dense_trim_ratio', 0.10) or 0.10)
    dense_trim_ratio = min(0.35, max(0.0, dense_trim_ratio))
    sparse_method = str(estimator_cfg.get('sparse_method', 'median') or 'median').strip().lower()

    strategy = str(ref_details.get('strategy') or '').strip().lower()
    if strategy == 'default_dense':
        sorted_vals = np.sort(vals)
        n = int(sorted_vals.size)
        lo = int(n * dense_trim_ratio)
        hi = max(lo + 1, int(n * (1.0 - dense_trim_ratio)))
        vi_ref = float(np.mean(sorted_vals[lo:hi]))
        details.update({'method': 'trimmed_mean', 'trim_ratio': dense_trim_ratio})
        return vi_ref, details

    if sparse_method == 'median':
        vi_ref = float(np.median(vals))
        details.update({'method': 'median'})
        return vi_ref, details

    vi_ref = float(np.mean(vals))
    details.update({'method': 'mean'})
    return vi_ref, details


def _apply_stage_weak_enhance(k_stage: float, thresholds: dict, month_hint: int | None) -> tuple[float, dict]:
    return resolve_stage_weak_enhance(k_stage=float(k_stage), thresholds=dict(thresholds or {}), month_hint=month_hint)


def _resolve_spatial_adaptive_controls(
    thresholds: dict,
    gsd_m: float | None,
    smooth_size: int,
) -> tuple[dict, int]:
    return resolve_spatial_adaptive_controls(thresholds=dict(thresholds or {}), gsd_m=gsd_m, smooth_size=int(smooth_size))


def debug_nfoa_prescription(
    red: np.ndarray,
    nir: np.ndarray,
    rededge: np.ndarray,
    dat: int,
    base_product_kg_mu: float,
    n_content_ratio: float,
    has_true_red: bool = True,
    month_hint: int | None = None,
    crop_type: str = 'rice',
    agronomy_snapshot: dict | None = None,
) -> dict[str, object] | None:
    """Print and return per-stage diagnostic statistics for NFOA calculation."""
    red_arr, nir_arr, rededge_arr = _normalize_sentinel_dn_to_reflectance(red, nir, rededge)

    dat_safe = max(0, int(dat))
    base_product = float(base_product_kg_mu)
    n_ratio = float(n_content_ratio)
    ctx = resolve_crop_runtime_context(dat=dat_safe, crop_type=crop_type, agronomy_snapshot=agronomy_snapshot)
    agronomy_snapshot = dict(ctx.get('agronomy_snapshot') or {})
    _stage_name = str(agronomy_snapshot.get('stage_name') or 'unknown')
    stage_cfg = dict(ctx.get('stage_cfg') or {})
    thresholds = dict(ctx.get('thresholds') or {})
    valid_thresholds = dict(thresholds.get('valid_pixel_thresholds') or {})
    ref_percentiles = dict(thresholds.get('ndre_reference_percentiles') or {})
    k_stage = float(stage_cfg.get('k', 1.0))
    mmin = float(stage_cfg.get('mmin', 0.8))
    mmax = float(stage_cfg.get('mmax', 1.2))
    l_clip = float(stage_cfg.get('L', 0.8))
    u_clip = float(stage_cfg.get('U', 1.2))
    k_stage, stage_enhance_details = _apply_stage_weak_enhance(k_stage, thresholds, month_hint)

    try:
        rx_cont, rx_exec, _zone_map, valid_mask, _allow_quant, diagnostics = generate_nfoa_prescription(
            red=red_arr,
            nir=nir_arr,
            rededge=rededge_arr,
            dat=dat_safe,
            base_product_kg_mu=base_product,
            n_content_ratio=n_ratio,
            has_true_red=bool(has_true_red),
            month_hint=month_hint,
            crop_type=crop_type,
            agronomy_snapshot=agronomy_snapshot,
            debug=False,
            _internal_debug_call=True,
        )
    except Exception as e:
        logger.debug('[NFOA DEBUG] unified debug path failed: %s', e)
        return None

    if not np.any(valid_mask):
        logger.debug('[NFOA DEBUG] No valid pixels found!')
        return None

    ndvi = calculate_index(red_arr, nir_arr)
    ndre = calculate_index(rededge_arr, nir_arr)
    si_stats = (
        (diagnostics.get('si_diag_summary') or {}).get('min'),
        (diagnostics.get('si_diag_summary') or {}).get('max'),
        (diagnostics.get('si_diag_summary') or {}).get('mean'),
    )
    rx_stats = _debug_stats(rx_cont, valid_mask)
    ndre_stats = _debug_stats(ndre, valid_mask)

    logger.debug(
        f"[NFOA DEBUG] Stage={_stage_name} base_product={base_product:.4f} n_ratio={n_ratio:.4f} "
        f"valid_ratio={float(diagnostics.get('valid_ratio') or 0.0):.4f}"
    )
    logger.debug(
        f"[NFOA DEBUG] reference strategy={((diagnostics.get('reference_window_adaptive') or {}).get('strategy') or 'base')} "
        f"method={((diagnostics.get('vi_ref_details') or {}).get('method') or 'mean')}"
    )
    logger.debug(
        f"[NFOA DEBUG] response rule={((diagnostics.get('response_policy') or {}).get('rule') or 'default')} "
        f"gain={float((diagnostics.get('response_policy') or {}).get('gain') or 1.0):.4f}"
    )

    return {
        'ndre_stats': ndre_stats,
        'si_stats': si_stats,
        'm_raw_stats': (
            (diagnostics.get('response_diagnostics') or {}).get('si_min'),
            (diagnostics.get('response_diagnostics') or {}).get('si_max'),
            (diagnostics.get('response_diagnostics') or {}).get('si_mean'),
        ),
        'product_rx_raw_stats': rx_stats,
        'valid_pixel_count': int(np.count_nonzero(valid_mask)),
        'stage_name': _stage_name,
        'stage_params': {
            'k': k_stage,
            'mmin': mmin,
            'mmax': mmax,
            'L': l_clip,
            'U': u_clip,
        },
        'diagnostics': diagnostics,
        'rx_exec_stats': _debug_stats(rx_exec, valid_mask),
        'ndvi_stats': _debug_stats(ndvi, valid_mask),
    }


def generate_nfoa_prescription(
    red: np.ndarray,
    nir: np.ndarray,
    rededge: np.ndarray,
    dat: int,
    base_product_kg_mu: float | None = None,
    n_content_ratio: float = 0.46,
    n_target_kg_ha: float | None = None,
    smooth_size: int = 5,
    has_true_red: bool = True,
    debug: bool = False,
    month_hint: int | None = None,
    crop_type: str = 'rice',
    crop_mask: np.ndarray | None = None,
    quality_mask: np.ndarray | None = None,
    gsd_m: float | None = None,
    agronomy_snapshot: dict | None = None,
    band_radiometry: dict | None = None,
    _internal_debug_call: bool = False,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, bool, dict]:
    """Jiangzhehu final kernel: SI diagnosis + stage tuning + total conservation.

    Returns:
        rx_continuous: 连续剂量处方矩阵(kg/亩)，用于算法评估/诊断
        rx_execution_quantized: 分区量化执行处方矩阵(kg/亩)，用于农机执行
        zone_map: 1低施/2正常/3高施
        valid_mask: 有效水稻像素掩膜
        allow_quant: 当前生育期是否允许定量处方
    """
    red_arr, nir_arr, rededge_arr = _normalize_sentinel_dn_to_reflectance(
        red,
        nir,
        rededge,
        band_radiometry=band_radiometry,
    )

    dat_safe = max(0, int(dat))
    n_ratio = float(n_content_ratio)

    if not bool(has_true_red):
        raise PrescriptionError('BAND_MAPPING_INVALID', '正式处方必须提供红光(red)波段，不支持双波段降级。')

    ctx = resolve_crop_runtime_context(dat=dat_safe, crop_type=crop_type, agronomy_snapshot=agronomy_snapshot)
    agronomy_snapshot = dict(ctx.get('agronomy_snapshot') or {})
    crop_schema = dict(ctx.get('crop_schema') or {})
    crop_key = str(ctx.get('crop_key') or 'rice')
    stage_name = str(ctx.get('stage_name') or '')
    strategy = get_crop_strategy(crop_key)
    crop_algo_cfg = dict(ctx.get('crop_algo_cfg') or {})
    stage_cfg = dict(ctx.get('stage_cfg') or {})
    thresholds = dict(ctx.get('thresholds') or {})
    valid_thresholds = dict(ctx.get('valid_thresholds') or {})
    ref_percentiles = dict(ctx.get('ref_percentiles') or {})
    zone_multipliers = dict(ctx.get('zone_multipliers') or {})
    smoothing_cfg = dict(thresholds.get('smoothing') or {})
    mask_aware_cfg = dict(smoothing_cfg.get('mask_aware') or {})
    si_exec_cfg = dict(thresholds.get('si_exec_clip') or {})
    stress_model_cfg = dict(thresholds.get('stress_model') or {})
    monotonic_guard_cfg = dict(thresholds.get('monotonic_guard') or {})
    allow_quant = bool(ctx.get('allow_quant', True))
    k_stage = float(stage_cfg.get('k', 1.0))
    mmin = float(stage_cfg.get('mmin', 0.8))
    mmax = float(stage_cfg.get('mmax', 1.2))
    l_clip = float(stage_cfg.get('L', 0.8))
    u_clip = float(stage_cfg.get('U', 1.2))
    k_stage, _stage_enhance_details = _apply_stage_weak_enhance(k_stage, thresholds, month_hint)
    spatial_controls, smooth_kernel = _resolve_spatial_adaptive_controls(thresholds, gsd_m=gsd_m, smooth_size=smooth_size)

    if n_ratio <= 0:
        raise PrescriptionError('N_CONTENT_RATIO_INVALID', 'n_content_ratio must be > 0.')

    if n_target_kg_ha is not None:
        n_target = float(n_target_kg_ha)
    elif base_product_kg_mu is not None:
        n_target = product_to_n(float(base_product_kg_mu), n_ratio)
    else:
        raise PrescriptionError('N_TARGET_MISSING', 'Either n_target_kg_ha or base_product_kg_mu must be provided.')
    if n_target <= 0:
        raise PrescriptionError('N_TARGET_INVALID', 'n_target_kg_ha must be > 0.')
    base_product = n_to_product(n_target, n_ratio)

    debug_enabled = (bool(debug) or os.environ.get('DEBUG_NDRE_PRESCRIPTION', '0') == '1') and (not bool(_internal_debug_call))
    if debug_enabled:
        try:
            debug_nfoa_prescription(
                red_arr,
                nir_arr,
                rededge_arr,
                dat=dat_safe,
                base_product_kg_mu=base_product,
                n_content_ratio=n_ratio,
                has_true_red=has_true_red,
                month_hint=month_hint,
                agronomy_snapshot=agronomy_snapshot,
            )
        except Exception as e:
            logger.debug('[NFOA DEBUG] debug_nfoa_prescription failed: %s', e)

    ndvi = calculate_index(red_arr, nir_arr)
    osavi = calculate_osavi(nir_arr, red_arr)
    ndre = calculate_index(rededge_arr, nir_arr)
    primary_index, index_policy = strategy.build_primary_index(
        ndvi=ndvi,
        ndre=ndre,
        osavi=osavi,
        dat=dat_safe,
        stage_name=stage_name,
        algo_cfg=crop_algo_cfg,
    )

    base_mask = np.isfinite(ndvi) & np.isfinite(ndre)
    valid_mask, valid_details = strategy.build_valid_mask(
        ndvi=ndvi,
        ndre=ndre,
        base_mask=base_mask,
        dat=dat_safe,
        stage_name=stage_name,
        algo_cfg=crop_algo_cfg,
        crop_mask=crop_mask,
        quality_mask=quality_mask,
        valid_thresholds=valid_thresholds,
        has_true_red=True,
    )
    ndvi_min = float(valid_details.get('ndvi_min_used', 0.25) or 0.25)
    ndre_min_two_band = float(valid_details.get('ndre_min_used', 0.05) or 0.05)
    adaptive_details = dict(valid_details.get('adaptive_thresholds') or {})
    threshold_policy_details = dict(valid_details.get('threshold_policy') or {})
    mask_details = dict(valid_details.get('mask_constraints') or {})
    if bool(spatial_controls.get('apply_erosion', False)) and ndi is not None and np.any(valid_mask):
        erode_iter = max(1, int(spatial_controls.get('erosion_iterations', 1) or 1))
        eroded_mask = ndi.binary_erosion(valid_mask, iterations=erode_iter)
        if np.any(eroded_mask):
            valid_mask = np.asarray(eroded_mask, dtype=bool)
            mask_details['joint_count_pre_erosion'] = int(mask_details.get('joint_count', int(np.count_nonzero(valid_mask))))
            mask_details['joint_ratio_pre_erosion'] = float(mask_details.get('joint_ratio', 0.0))
            mask_details['joint_count'] = int(np.count_nonzero(valid_mask))
            mask_details['joint_ratio'] = float(mask_details['joint_count'] / max(1, valid_mask.size))
    mask_details['joint_count'] = int(np.count_nonzero(valid_mask))
    mask_details['joint_ratio'] = float(mask_details['joint_count'] / max(1, valid_mask.size))
    if not np.any(valid_mask):
        empty = np.full_like(ndvi, -9999.0, dtype=np.float32)
        diagnostics = {
            'empty_reason': 'no_valid_pixels_after_joint_constraints',
            'ndvi_min_used': float(ndvi_min),
            'ndre_min_used': float(ndre_min_two_band),
            'valid_ratio': 0.0,
            'mask_constraints': mask_details,
            'adaptive_thresholds': adaptive_details,
            'decision_trace': {
                'allow_quant_by_stage': bool(allow_quant),
                'allow_quant_by_quality': None,
                'final_allow_quant': bool(allow_quant),
                'reasons': ['no_valid_pixels_after_joint_constraints'],
            },
        }
        return empty, empty, np.zeros_like(ndvi, dtype=np.uint8), valid_mask, allow_quant, diagnostics

    valid_primary = primary_index[valid_mask]
    ref_mask_2d, ref_selection, vi_ref = strategy.select_reference_mask(
        ndvi=ndvi,
        ndre=ndre,
        osavi=osavi,
        valid_mask=valid_mask,
        dat=dat_safe,
        stage_name=stage_name,
        algo_cfg=crop_algo_cfg,
        ref_percentiles=ref_percentiles,
        thresholds=thresholds,
    )
    ref_mask = np.asarray(ref_mask_2d[valid_mask], dtype=bool)
    ref_details = dict(ref_selection.get('reference_window') or {})
    ref_window_adaptive = dict(ref_selection.get('reference_window_adaptive') or {})
    reference_policy_details = dict(ref_selection.get('reference_policy') or {})
    reference_mask_details = dict(ref_selection.get('reference_mask_policy') or {})
    vi_ref_details = dict(ref_selection.get('vi_ref_details') or {})
    if not np.isfinite(vi_ref):
        vi_ref = float(np.mean(valid_primary))

    si_diag = np.ones_like(primary_index, dtype=np.float32)
    si_diag[valid_mask] = (valid_primary / (vi_ref + 1e-8)).astype(np.float32, copy=False)
    si_diag = np.clip(si_diag, 0.0, 3.0)
    si_exec_min = float(si_exec_cfg.get('min', 0.6) or 0.6)
    si_exec_max = float(si_exec_cfg.get('max', 1.4) or 1.4)
    si_exec_max = max(si_exec_min + 1e-6, si_exec_max)
    si_exec = np.clip(si_diag, si_exec_min, si_exec_max)

    m_raw = np.ones_like(ndre, dtype=np.float32)
    stress_enabled = bool(stress_model_cfg.get('enabled', False))
    response_policy_details = {'rule': 'default'}
    if stress_enabled:
        low_pct = float(stress_model_cfg.get('low_percentile', 5.0) or 5.0)
        low_pct = min(49.0, max(0.1, low_pct))
        vi_low = float(np.percentile(valid_primary, low_pct)) if valid_primary.size > 0 else float('nan')
        si0 = float(vi_low / (vi_ref + 1e-8)) if np.isfinite(vi_low) and np.isfinite(vi_ref) else float('nan')
        denom = max(1e-6, (1.0 - (si0 if np.isfinite(si0) else 0.0)))
        stress = np.zeros_like(si_exec, dtype=np.float32)
        stress[valid_mask] = ((1.0 - si_exec[valid_mask]) / denom).astype(np.float32, copy=False)
        stress = np.clip(stress, 0.0, 1.0)
        m_raw, response_policy_details = strategy.build_response(
            si_diag=(1.0 - stress).astype(np.float32, copy=False),
            dat=dat_safe,
            stage_name=stage_name,
            stage_cfg=stage_cfg,
            algo_cfg=crop_algo_cfg,
            valid_mask=valid_mask,
        )
    else:
        vi_low = float('nan')
        si0 = float('nan')
        m_raw, response_policy_details = strategy.build_response(
            si_diag=si_exec,
            dat=dat_safe,
            stage_name=stage_name,
            stage_cfg=stage_cfg,
            algo_cfg=crop_algo_cfg,
            valid_mask=valid_mask,
        )
    m_raw = np.clip(m_raw, mmin, mmax)

    b_target = kg_ha_to_kg_mu(n_target)
    mean_m_raw = float(np.mean(m_raw[valid_mask]))

    n_matrix = np.zeros_like(ndre, dtype=np.float32)
    if np.isfinite(mean_m_raw) and mean_m_raw > 1e-5:
        n_matrix[valid_mask] = (b_target * (m_raw[valid_mask] / mean_m_raw)).astype(np.float32, copy=False)
    else:
        n_matrix[valid_mask] = np.float32(b_target)

    n_clip = np.zeros_like(n_matrix, dtype=np.float32)
    n_clip[valid_mask] = np.clip(n_matrix[valid_mask], b_target * l_clip, b_target * u_clip)
    product_rx_raw = (n_clip / n_ratio).astype(np.float32, copy=False)

    k = max(1, int(smooth_kernel))
    if ndi is not None and k > 1:
        use_mask_aware = bool(mask_aware_cfg.get('enabled', False))
        if use_mask_aware:
            sigma_override = spatial_controls.get('gaussian_sigma')
            sigma = float(sigma_override) if sigma_override is not None else float(mask_aware_cfg.get('sigma', 1.0) or 1.0)
            kernel_min = max(1, int(mask_aware_cfg.get('kernel_min', 3) or 3))
            if k >= kernel_min:
                product_rx_smooth = _mask_aware_smooth(product_rx_raw, valid_mask, sigma=sigma)
            else:
                mean_rx = float(np.mean(product_rx_raw[valid_mask]))
                product_rx_raw[~valid_mask] = mean_rx
                product_rx_smooth = ndi.median_filter(product_rx_raw, size=k).astype(np.float32, copy=False)
        else:
            mean_rx = float(np.mean(product_rx_raw[valid_mask]))
            product_rx_raw[~valid_mask] = mean_rx
            product_rx_smooth = ndi.median_filter(product_rx_raw, size=k).astype(np.float32, copy=False)
    else:
        product_rx_smooth = product_rx_raw

    final_mean = float(np.mean(product_rx_smooth[valid_mask]))
    if np.isfinite(final_mean) and final_mean > 1e-6:
        product_rx_smooth[valid_mask] = (
            product_rx_smooth[valid_mask] * (base_product / final_mean)
        ).astype(np.float32, copy=False)
    product_rx_smooth[valid_mask] = np.clip(
        product_rx_smooth[valid_mask],
        base_product * l_clip,
        base_product * u_clip,
    ).astype(np.float32, copy=False)

    # One more light correction closes the conservation loop after hard clipping.
    monotonic_enabled = bool(monotonic_guard_cfg.get('enabled', True))
    monotonic_threshold = float(monotonic_guard_cfg.get('min_negative_corr', -0.02) or -0.02)
    monotonic_corr = _safe_corrcoef(si_exec[valid_mask], product_rx_smooth[valid_mask])
    skip_second_conservation = bool(monotonic_enabled and np.isfinite(monotonic_corr) and monotonic_corr > monotonic_threshold)
    final_mean2 = float(np.mean(product_rx_smooth[valid_mask]))
    conservation_restore = {
        'applied': False,
        'reason': 'skip',
    }
    rank_guard_min = float(monotonic_guard_cfg.get('min_rank_corr_after_restore', 0.98) or 0.98)
    rank_corr_after_restore = None
    if (not skip_second_conservation) and np.isfinite(final_mean2) and final_mean2 > 1e-6:
        before_restore = np.asarray(product_rx_smooth, dtype=np.float32).copy()
        product_rx_smooth, conservation_restore = _water_filling_mean_restore(
            product_rx_smooth,
            valid_mask,
            lower=float(base_product * l_clip),
            upper=float(base_product * u_clip),
            target_mean=float(base_product),
            max_iter=8,
            tol=1e-6,
        )
        rank_corr = _safe_rank_corrcoef(before_restore[valid_mask], product_rx_smooth[valid_mask])
        rank_corr_after_restore = float(rank_corr) if np.isfinite(rank_corr) else None
        if np.isfinite(rank_corr) and rank_corr < rank_guard_min:
            product_rx_smooth = before_restore
            conservation_restore['reason'] = 'rank_guard_revert'
            conservation_restore['rank_corr_after_restore'] = float(rank_corr)
        else:
            conservation_restore['rank_corr_after_restore'] = rank_corr_after_restore
            conservation_restore['reason'] = 'water_filling'
    else:
        conservation_restore['reason'] = 'monotonic_guard_skip' if bool(skip_second_conservation) else 'invalid_mean'
    product_rx_smooth[~valid_mask] = 0.0

    execution_rate_mode = str(thresholds.get('execution_rate_mode', 'zone_mean') or 'zone_mean').strip().lower()
    rx_execution_quantized, zone_map, execution_policy_details = strategy.quantize_execution(
        rx_continuous=product_rx_smooth,
        valid_mask=valid_mask,
        base_product=float(base_product),
        dat=dat_safe,
        stage_name=stage_name,
        algo_cfg=crop_algo_cfg,
        execution_zone_multipliers=zone_multipliers,
        execution_rate_mode=execution_rate_mode,
        stage_cfg=stage_cfg,
    )
    execution_zone_count = int(execution_policy_details.get('zone_count') or 3)
    execution_ratios = [float(x) for x in (execution_policy_details.get('zone_ratio_thresholds') or [0.93, 1.07])]

    cont_mean = float(np.mean(product_rx_smooth[valid_mask])) if np.any(valid_mask) else float('nan')
    exec_mean = float(np.mean(rx_execution_quantized[valid_mask])) if np.any(valid_mask) else float('nan')
    cont_rel_err = (float(cont_mean - base_product) / float(base_product)) if (np.isfinite(cont_mean) and base_product > 1e-8) else float('nan')
    exec_rel_err = (float(exec_mean - base_product) / float(base_product)) if (np.isfinite(exec_mean) and base_product > 1e-8) else float('nan')

    rx_continuous = product_rx_smooth.astype(np.float32, copy=False)
    rx_continuous[~valid_mask] = -9999.0
    diagnostics = {
        'empty_reason': None,
        'ndvi_min_used': float(ndvi_min),
        'ndre_min_used': float(ndre_min_two_band),
        'valid_ratio': float(np.count_nonzero(valid_mask) / max(1, valid_mask.size)),
        'mask_constraints': mask_details,
        'adaptive_thresholds': adaptive_details,
        'index_policy': index_policy,
        'index_diagnostics': {
            'primary_index_name': index_policy.get('primary_index'),
            'ndvi_weight': index_policy.get('ndvi_weight'),
            'ndvi_guard_min': index_policy.get('ndvi_guard_min'),
            'stage_segment_hit': (index_policy.get('segment') or {}).get('selected'),
            'score_fusion_enabled': bool((index_policy.get('score_fusion') or {}).get('enabled', False)),
            'score_fusion_osavi_source': ((index_policy.get('score_fusion_runtime') or {}).get('osavi_source') or None),
            'score_fusion_weights': {
                'ndre': (index_policy.get('score_fusion') or {}).get('ndre_weight'),
                'ndvi': (index_policy.get('score_fusion') or {}).get('ndvi_weight'),
                'osavi': (index_policy.get('score_fusion') or {}).get('osavi_weight'),
                'texture': (index_policy.get('score_fusion') or {}).get('texture_weight'),
            },
        },
        'threshold_policy': threshold_policy_details,
        'spatial_adaptive': spatial_controls,
        'reference_window': ref_details,
        'reference_window_adaptive': ref_window_adaptive,
        'reference_policy': reference_policy_details,
        'reference_mask_policy': reference_mask_details,
        'vi_ref': float(vi_ref),
        'vi_ref_details': vi_ref_details,
        'reference_diagnostics': {
            'ref_method': ref_selection.get('ref_method'),
            'ref_percentile_window': ref_selection.get('reference_window'),
            'ref_pixels': ref_selection.get('ref_pixels'),
            'ref_connectivity_filter_used': ref_selection.get('ref_connectivity_filter_used'),
        },
        'si_exec_clip': {'min': si_exec_min, 'max': si_exec_max},
        'stress_model': {
            'enabled': bool(stress_enabled),
            'vi_low': float(vi_low) if np.isfinite(vi_low) else None,
            'si0': float(si0) if np.isfinite(si0) else None,
        },
        'si_diag_summary': {
            'min': float(np.min(si_diag[valid_mask])) if np.any(valid_mask) else None,
            'max': float(np.max(si_diag[valid_mask])) if np.any(valid_mask) else None,
            'mean': float(np.mean(si_diag[valid_mask])) if np.any(valid_mask) else None,
        },
        'monotonic_guard': {
            'enabled': bool(monotonic_enabled),
            'corr_si_vs_rx': float(monotonic_corr) if np.isfinite(monotonic_corr) else None,
            'rank_corr_min_after_restore': float(rank_guard_min),
            'rank_corr_after_restore': rank_corr_after_restore,
            'min_negative_corr': float(monotonic_threshold),
            'skip_second_conservation': bool(skip_second_conservation),
        },
        'conservation': {
            'target_base_product': float(base_product),
            'continuous_mean': float(cont_mean) if np.isfinite(cont_mean) else None,
            'execution_mean': float(exec_mean) if np.isfinite(exec_mean) else None,
            'continuous_relative_error': float(cont_rel_err) if np.isfinite(cont_rel_err) else None,
            'execution_relative_error': float(exec_rel_err) if np.isfinite(exec_rel_err) else None,
            'post_clip_restore': conservation_restore,
        },
        'response_policy': response_policy_details,
        'response_diagnostics': {
            'response_curve_name': response_policy_details.get('response_curve_name') or response_policy_details.get('rule'),
            'response_gain': response_policy_details.get('response_gain') or response_policy_details.get('gain'),
            'si_min': response_policy_details.get('si_min'),
            'si_max': response_policy_details.get('si_max'),
            'si_mean': response_policy_details.get('si_mean'),
            'corr_si_vs_rx': float(monotonic_corr) if np.isfinite(monotonic_corr) else None,
        },
        'execution_rate_mode': execution_rate_mode,
        'execution_policy': {
            **execution_policy_details,
            'zone_count': int(execution_zone_count),
            'zone_ratio_thresholds': [float(x) for x in execution_ratios],
            'zone_boundaries': [float(x) for x in (execution_policy_details.get('zone_boundaries') or [])],
            'zone_pixel_counts': execution_policy_details.get('zone_pixel_counts') or {},
            'zone_mean_rates': execution_policy_details.get('zone_mean_rates') or {},
            'zone_labels': execution_policy_details.get('zone_labels') or {},
        },
        'decision_trace': {
            'allow_quant_by_stage': bool(allow_quant),
            'allow_quant_by_quality': None,
            'final_allow_quant': bool(allow_quant),
            'reasons': [],
        },
    }
    return rx_continuous, rx_execution_quantized, zone_map, valid_mask, allow_quant, diagnostics


def generate_adaptive_prescription_matrix(
    index_matrix: np.ndarray,
    valid_mask: np.ndarray,
    crop_mask: np.ndarray | None = None,
    base_dose: float = 10.0,
    step_dose: float = 5.0,
    ag_threshold: float = 0.15,
    smooth_kernel: int = 5,
) -> np.ndarray:
    """Adaptive prescription by local distribution + spatial smoothing.

    - background is controlled by valid/crop masks (not ag_threshold)
    - thresholds are dynamic: mean +/- 0.5*std
    - median filter merges speckle zones to machinery-friendly patches
    """
    idx = np.asarray(index_matrix, dtype=np.float32)
    rx = np.zeros_like(idx, dtype=np.float32)

    base_valid = np.asarray(valid_mask, dtype=bool) & np.isfinite(idx)
    effective_mask = base_valid
    if crop_mask is not None:
        effective_mask = effective_mask & np.asarray(crop_mask, dtype=bool)

    valid = idx[effective_mask]
    if valid.size == 0:
        return rx

    mean_val = float(np.nanmean(valid))
    std_val = float(np.nanstd(valid))
    low_threshold = mean_val - 0.5 * std_val
    high_threshold = mean_val + 0.5 * std_val

    base = float(base_dose)
    step = float(step_dose)

    rx[effective_mask & (idx < low_threshold)] = base + step
    rx[effective_mask & (idx >= low_threshold) & (idx <= high_threshold)] = base
    rx[effective_mask & (idx > high_threshold)] = max(0.0, base - step)

    k = max(1, int(smooth_kernel))
    if (k % 2) == 0:
        k += 1

    if ndi is not None and k > 1:
        smoothed = ndi.median_filter(rx, size=k).astype(np.float32, copy=False)
    else:
        smoothed = rx

    smoothed[~effective_mask] = 0.0

    # ag_threshold is retained for diagnostics/analysis only, no longer used as background mask.
    _ = float(ag_threshold)
    return smoothed


def generate_prescription_matrix(ndvi: np.ndarray) -> np.ndarray:
    """Map NDVI values to fertilizer rates (kg/mu) for stage-1 agronomy workflow."""
    ndvi_arr = np.asarray(ndvi, dtype=np.float32)
    rx = np.zeros_like(ndvi_arr, dtype=np.float32)
    rx[(ndvi_arr >= 0.2) & (ndvi_arr < 0.4)] = 15.0
    rx[(ndvi_arr >= 0.4) & (ndvi_arr < 0.6)] = 10.0
    rx[ndvi_arr >= 0.6] = 5.0
    return rx


def calculate_ndre(nir, rededge):
    nir = np.asarray(nir, dtype=np.float32)
    re = np.asarray(rededge, dtype=np.float32)

    denom = _ne_eval("nir + re", nir=nir, re=re)
    mask = np.isfinite(nir) & np.isfinite(re) & (denom > 1e-6)

    out = np.full_like(denom, np.nan, dtype=np.float32)
    if mask.any():
        out_calc = _ne_eval("(nir - re) / (nir + re + 1e-8)", nir=nir, re=re)
        out[mask] = out_calc[mask].astype(np.float32, copy=False)

    # ...existing debug prints...
    finite = np.isfinite(out)
    finite_count = int(finite.sum())
    if finite_count > 0:
        _vals = out[finite]
        vmin = float(np.min(_vals)); vmax = float(np.max(_vals))
    else:
        vmin = None; vmax = None
    logger.debug("NDRE finite=%d min=%s max=%s", finite_count, vmin, vmax)

    return out


def calculate_rvi(nir, red):
    nir = np.asarray(nir, dtype=np.float32)
    red = np.asarray(red, dtype=np.float32)
    denom = _ne_eval("red + 1e-6", red=red)
    mask = np.isfinite(nir) & np.isfinite(red) & (denom > 1e-6)
    out = np.full_like(denom, np.nan, dtype=np.float32)
    if mask.any():
        out_calc = _ne_eval("nir / (red + 1e-8)", nir=nir, red=red)
        out[mask] = out_calc[mask].astype(np.float32, copy=False)

    finite = np.isfinite(out)
    finite_count = int(finite.sum())
    if finite_count > 0:
        _vals = out[finite]
        vmin = float(np.min(_vals)); vmax = float(np.max(_vals))
    else:
        vmin = None; vmax = None
    logger.debug("RVI finite=%d min=%s max=%s", finite_count, vmin, vmax)

    return out


def calculate_cire(nir, rededge, eps=1e-6):
    nir = np.asarray(nir, dtype=np.float32)
    re = np.asarray(rededge, dtype=np.float32)
    denom = _ne_eval("re + eps", re=re, eps=float(eps))
    mask = np.isfinite(nir) & np.isfinite(re) & (denom > float(eps))
    out = np.full_like(denom, np.nan, dtype=np.float32)
    if mask.any():
        out_calc = _ne_eval("(nir / (re + 1e-8)) - 1.0", nir=nir, re=re)
        out[mask] = out_calc[mask].astype(np.float32, copy=False)

    finite = np.isfinite(out)
    finite_count = int(finite.sum())
    if finite_count > 0:
        _vals = out[finite]
        vmin = float(np.min(_vals)); vmax = float(np.max(_vals))
    else:
        vmin = None; vmax = None
    logger.debug("CIRE finite=%d min=%s max=%s", finite_count, vmin, vmax)

    return out


# 保持 OSAVI 计算逻辑仅在分母>eps 时输出，其余为 NaN
def calculate_osavi(nir, red, eps=1e-6):
    nir = np.asarray(nir, dtype=np.float32)
    red = np.asarray(red, dtype=np.float32)
    denom = _ne_eval("nir + red + 0.16", nir=nir, red=red)
    mask = np.isfinite(nir) & np.isfinite(red) & (denom > float(eps))
    out = np.full_like(denom, np.nan, dtype=np.float32)
    if mask.any():
        out_calc = _ne_eval("1.16 * (nir - red) / (nir + red + 0.16 + 1e-8)", nir=nir, red=red)
        out[mask] = out_calc[mask].astype(np.float32, copy=False)
    return out

# 可自行添加更多植被指数，如EVI、GNDVI等

# ------------------- 纹理特征提取 -------------------

def fast_local_texture(band: np.ndarray, size: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """O(1) 复杂度的局部均值/方差纹理特征。

    在 3x3 微窗口下，局部方差可作为 GLCM Contrast/Variance 的高效替代。
    """
    if ndi is None:
        # Fallback: naive mean/var using convolution-like rolling; keep it simple.
        band_f = np.nan_to_num(np.asarray(band, dtype=np.float32), nan=0.0)
        # very small fallback: use uniform filter equivalent via np.pad and mean of local windows
        pad = size // 2
        p = np.pad(band_f, ((pad, pad), (pad, pad)), mode='edge')
        H, W = band_f.shape
        mean = np.empty_like(band_f)
        var = np.empty_like(band_f)
        for i in range(H):
            for j in range(W):
                w = p[i:i+size, j:j+size]
                m = float(np.mean(w))
                mean[i, j] = m
                var[i, j] = float(np.mean(w * w) - m * m)
        return mean.astype(np.float32), np.clip(var.astype(np.float32), 0.0, None)

    band_f = np.nan_to_num(np.asarray(band, dtype=np.float32), nan=0.0)
    local_mean = ndi.uniform_filter(band_f, size=size)
    local_sqr_mean = ndi.uniform_filter(band_f * band_f, size=size)
    local_var = _ne_eval("local_sqr_mean - local_mean**2", local_sqr_mean=local_sqr_mean, local_mean=local_mean)
    local_var = np.clip(local_var, 0.0, None).astype(np.float32, copy=False)
    return local_mean.astype(np.float32, copy=False), local_var


def extract_glcm_features(band: np.ndarray) -> list[float]:
    """Compute lightweight global GLCM stats for compatibility with legacy callers."""
    arr = np.asarray(band, dtype=np.float32)
    if arr.size == 0:
        return [0.0, 0.0, 0.0, 0.0]

    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    vmin = float(np.min(arr))
    vmax = float(np.max(arr))
    if not np.isfinite(vmin) or not np.isfinite(vmax) or (vmax - vmin) < 1e-6:
        return [1.0, 0.0, 1.0, 1.0]

    # Quantize to 32 levels to keep GLCM computation inexpensive.
    q = ((arr - vmin) / (vmax - vmin) * 31.0).clip(0, 31).astype(np.uint8)
    glcm = graycomatrix(q, distances=[1], angles=[0], levels=32, symmetric=True, normed=True)
    hom = float(graycoprops(glcm, 'homogeneity')[0, 0])
    con = float(graycoprops(glcm, 'contrast')[0, 0])
    ene = float(graycoprops(glcm, 'energy')[0, 0])
    cor = float(graycoprops(glcm, 'correlation')[0, 0])
    return [hom, con, ene, cor]


# ------------------- 主流程/特征拼接 -------------------

def assemble_feature_stack(band_dict):
    """
    输入一个dict，包含各波段和其索引名，自动生成特征堆叠（像元级）。
    band_dict: {"red":..., "green":..., "rededge":..., "nir":...}
    输出：shape = (h, w, n_features)
    """
    ndre = calculate_ndre(band_dict['nir'], band_dict['rededge'])
    rvi = calculate_rvi(band_dict['nir'], band_dict['red'])
    cire = calculate_cire(band_dict['nir'], band_dict['rededge'])
    osavi = calculate_osavi(band_dict['nir'], band_dict['red'])
    # 你可以继续拓展更多指数

    feature_stack = [ndre, rvi, cire, osavi]

    # 纹理特征（全图统计）也可合并作为全局特征输入RF
    glcm_red = extract_glcm_features(band_dict['red'])
    glcm_green = extract_glcm_features(band_dict['green'])
    glcm_re = extract_glcm_features(band_dict['rededge'])
    glcm_nir = extract_glcm_features(band_dict['nir'])
    # 可选择拓展：把所有纹理特征 repeat 填充到每个像元，或者仅做整体平均/统计建模
    # 这里只给出拼接思路
    # feature_stack.extend([np.full_like(ndre, v) for v in glcm_red + glcm_green + glcm_re + glcm_nir])

    # 组合特征（像元级：shape=(h, w, n_feature)）
    features = np.stack(feature_stack, axis=-1)
    return features

# ------------------- 聚类（分区分级） -------------------

def cluster_data(arr, n_clusters=3):
    """
    arr: 输入为二维图像（如施肥量/模型输出），聚类分级
    """
    X = arr.reshape(-1, 1)
    # 去掉 NaN
    mask = np.isfinite(X[:,0])
    X_valid = X[mask]
    if X_valid.size == 0:
        logger.debug("cluster_data 输入为空或全 NaN, 返回全零图")
        return np.zeros_like(arr, dtype=np.int32)
    unique_vals = np.unique(X_valid)
    logger.debug("cluster_data 输入 unique_count=%d sample=%s", unique_vals.size, unique_vals[:10])
    if unique_vals.size < 2:
        logger.debug("cluster_data 只有一个唯一值, 直接返回全零簇")
        return np.zeros_like(arr, dtype=np.int32)
    k = min(n_clusters, unique_vals.size)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=ConvergenceWarning)
        km = KMeans(n_clusters=k, random_state=0, n_init=10)
        try:
            km.fit(X_valid)
            centers = km.cluster_centers_.flatten()
            logger.debug("cluster_data 聚类成功 k=%d centers=%s", k, centers)
        except Exception as e:
            logger.exception("cluster_data 聚类失败: %s", e)
            return np.zeros_like(arr, dtype=np.int32)
    labels = np.zeros_like(X[:,0], dtype=np.int32) - 1
    labels[mask] = km.labels_
    return labels.reshape(arr.shape)

# ------------------- 传统经验反演（可选） -------------------
# 若后续需要与论文算法做对比、混合建模等可保留

def calculate_agb(rb_index):
    """
    经验公式反演地上部生物量 AGB（单位：g/m²）

    输入 rb_index 在 [-1.0, 1.5] 外时二次函数会反转飙升，因此在底层做裁剪。
    NaN/Inf 输入对应位置输出 0.0，输出限制在 [0, AGB_MAX_G_M2] g/m²。
    上限默认 1500 g/m²（≈15 t/ha，水稻/小麦合理上限），可通过环境变量 AGB_MAX_G_M2 覆盖。
    """
    _agb_max = float(os.environ.get('AGB_MAX_G_M2', '1500'))
    rb = np.asarray(rb_index, dtype=np.float32)
    invalid = ~np.isfinite(rb)
    rb_clipped = np.clip(np.where(invalid, 0.0, rb), -1.0, 1.5)
    agb = 705.61 * (rb_clipped ** 2) - 3450.2 * rb_clipped + 1364.8
    agb = np.clip(np.where(np.isfinite(agb), agb, 0.0), 0.0, _agb_max)
    agb = np.where(invalid, 0.0, agb)
    return agb.astype(np.float32)

def calculate_pnc(exg_index):
    """
    经验公式反演植株氮浓度 PNC
    """
    exg = np.asarray(exg_index, dtype="float32")
    return _ne_eval("0.447 * (exg ** 2) - 0.0954 * exg + 0.1401", exg=exg).astype(np.float32)

def calculate_nutrient_index(agb):
    """
    经验公式计算临界氮浓度 Nc（单位：g/kg）
    - agb 单位：g/m²
    - 对 agb <= 0 的位置返回 NaN
    """
    agb_t_ha = np.asarray(agb, dtype="float32") * 0.01  # g/m² → t/ha (agb / 100)

    # 避免 divide by zero
    agb_safe = np.where(agb_t_ha > 1e-6, agb_t_ha, np.nan).astype(np.float32)

    # 使用 numexpr 加速幂运算
    out = _ne_eval("3.57 * (agb_safe ** (-0.31))", agb_safe=agb_safe)
    return out.astype(np.float32)

# GLCM 3x3 窗口统计
def _glcm_4stats_3x3(window):
    """对单波段3×3窗口计算少量GLCM统计，返回[homogeneity, contrast, energy, correlation] 4维。"""
    if window.size < 9:
        return [0.0, 0.0, 0.0, 0.0]
    w = window.astype(np.float32)
    w = np.nan_to_num(w)
    wmin, wmax = float(np.min(w)), float(np.max(w))
    if wmax - wmin < 1e-6:
        return [1.0, 0.0, 1.0, 1.0]  # 全同值窗口的退化情况
    # 量化到32级，减少GLCM大小
    q = ((w - wmin) / (wmax - wmin) * 31).astype(np.uint8)
    glcm = graycomatrix(q, distances=[1], angles=[0], levels=32, symmetric=True, normed=True)
    hom = float(graycoprops(glcm, 'homogeneity')[0, 0])
    con = float(graycoprops(glcm, 'contrast')[0, 0])
    ene = float(graycoprops(glcm, 'energy')[0, 0])
    cor = float(graycoprops(glcm, 'correlation')[0, 0])
    return [hom, con, ene, cor]

def compute_fusion_features_per_pixel(bands_dict):
    """向量化重构：毫秒级完成全图特征计算。

    输出维度保持为 12 维以兼容历史模型/流程：
    - 4 个指数特征：NDRE/RVI/CIRE/OSAVI
    - 8 个纹理特征：NIR_mean/NIR_var/NIR_mean(重复)/NIR_var(重复) + RED_mean/RED_var/RED_mean(重复)/RED_var(重复)

    说明：历史实现的 8 维来自 GLCM 4stats * 2band。
    这里用局部均值/方差替代，并通过重复填充保持维度不变，避免下游维度不匹配。
    """
    red = np.asarray(bands_dict['red'], dtype=np.float32)
    nir = np.asarray(bands_dict['nir'], dtype=np.float32)
    re = np.asarray(bands_dict['rededge'], dtype=np.float32)

    ndre = _ne_eval("(nir - re) / (nir + re + 1e-8)", nir=nir, re=re).astype(np.float32, copy=False)
    rvi = _ne_eval("nir / (red + 1e-8)", nir=nir, red=red).astype(np.float32, copy=False)
    cire = _ne_eval("(nir / (re + 1e-8)) - 1.0", nir=nir, re=re).astype(np.float32, copy=False)
    osavi = _ne_eval("1.16 * (nir - red) / (nir + red + 0.16 + 1e-8)", nir=nir, red=red).astype(np.float32, copy=False)

    nir_mean, nir_var = fast_local_texture(nir, size=3)
    red_mean, red_var = fast_local_texture(red, size=3)

    feats12 = np.dstack([
        ndre, rvi, cire, osavi,
        nir_mean, nir_var, nir_mean, nir_var,
        red_mean, red_var, red_mean, red_var,
    ]).astype(np.float32, copy=False)
    return feats12

import pandas as pd

def build_dataset_from_excel(spec_path, target, year2017_path, year2018_path, date_tolerance_days=3):
    """
    从Excel表格中构建训练数据集
    参数:
        spec_path: 光谱数据 Excel
        target: 预测目标列 (如 "AND", "NNI", "AGB")
        year2017_path, year2018_path: 农学参数 Excel
        date_tolerance_days: 日期匹配的容差
    返回:
        X: 特征矩阵 (numpy.ndarray)
        y: 标签 (numpy.ndarray)
    """
    # 读取光谱数据
    spec_df = pd.read_excel(spec_path)
    agr2017_df = pd.read_excel(year2017_path)
    agr2018_df = pd.read_excel(year2018_path)

    # 合并数据，这里简化处理，假设 PlotID + Date 是关键字段
    agr_df = pd.concat([agr2017_df, agr2018_df], ignore_index=True)

    # 尝试按 PlotID 和 Date 合并
    merged = pd.merge(spec_df, agr_df, on=["PlotID", "Date"], how="inner")

    if target not in merged.columns:
        raise ValueError(f"目标列 {target} 不在合并后的表格中，实际可用列: {list(merged.columns)}")

    # 构造 X 和 y
    feature_cols = [c for c in merged.columns if c not in ["Year", "PlotID", "Date", target]]
    X = merged[feature_cols].to_numpy(dtype=np.float32)
    y = merged[target].to_numpy(dtype=np.float32)

    logger.info("从Excel构建数据集: 特征维度 %s, 标签维度 %s", X.shape, y.shape)
    return X, y


def build_dataset(tif_path, feature_mode="indices", sample_max=1000, row_step=5, col_step=5):
    """
    从遥感影像构建数据集（示例简化版）
    参数:
        tif_path: 卫星影像路径
        feature_mode: 特征模式 (indices/texture等)
        sample_max: 最大样本数
        row_step, col_step: 采样步长
    返回:
        X: 特征矩阵
        y: 标签 (这里只返回空数组，需要与田间实测数据结合)
    """
    import rasterio

    with rasterio.open(tif_path) as src:
        bands = src.read()  # shape: (C, H, W)

    # 简单做法：按像元提取光谱作为特征
    C, H, W = bands.shape
    pixels = bands.reshape(C, -1).T  # (H*W, C)

    # 下采样减少规模
    pixels = pixels[::row_step * col_step]
    if pixels.shape[0] > sample_max:
        pixels = pixels[:sample_max]

    # 注意：这里的 y 需要外部标注/农学参数，不在 tif 中
    y = np.zeros((pixels.shape[0],), dtype=np.float32)

    logger.info("从影像构建数据集: 特征维度 %s, 标签占位 %s", pixels.shape, y.shape)
    return pixels, y

# ------------------- End -------------------

def compute_rb_index(red: np.ndarray, green: np.ndarray, blue: np.ndarray | None = None, eps: float = 1e-6) -> np.ndarray:
    """基于 RGB 计算一个通用的绿色指数(类似 ExG/RB)，用于 AGB/PNC.

    这里采用简单、鲁棒的写法：
      - 若提供 blue，则使用 ExG 形式: 2*G - R - B;
      - 否则使用 (G - R) / (G + R + eps) 归一化差值。
    """
    red_f = np.asarray(red, dtype="float32")
    green_f = np.asarray(green, dtype="float32")
    if blue is not None:
        blue_f = np.asarray(blue, dtype="float32")
        exg = 2.0 * green_f - red_f - blue_f
        return exg.astype("float32")
    denom = green_f + red_f + eps
    rb = (green_f - red_f) / denom
    return rb.astype("float32")


def compute_agb_from_rgb(red: np.ndarray, green: np.ndarray, blue: np.ndarray | None = None) -> np.ndarray:
    """从 RGB 波段计算 AGB 图（单位：g/m²）。

    委托给 calculate_agb，保证上限裁剪和 NaN/Inf 处理与底层一致。
    """
    rb_index = compute_rb_index(red, green, blue).astype(np.float32)
    return calculate_agb(rb_index)


def compute_pnc_from_rgb(red: np.ndarray, green: np.ndarray, blue: np.ndarray | None = None) -> np.ndarray:
    """从 RGB 波段估算 PNC 图.

    先计算 ExG/RB, 再用 calculate_pnc 经验公式反演氮浓度.
    """
    exg = compute_rb_index(red, green, blue)
    pnc = calculate_pnc(exg.astype("float32"))
    # PNC 物理上在 [0, 0.06] 左右, 做温和裁剪
    pnc = np.clip(pnc.astype("float32"), 0.0, 0.1)
    return pnc


def compute_nni_from_agb_pnc(agb: np.ndarray, pnc: np.ndarray) -> np.ndarray:
    """基于 AGB 与 PNC 计算 NNI.

    使用 calculate_nutrient_index(agb) 计算临界氮浓度 Nc (g/kg),
    将 PNC 视作质量分数, 近似转换为 g/kg 后与 Nc 比值得到 NNI.
    """
    agb_f = np.asarray(agb, dtype="float32")
    pnc_f = np.asarray(pnc, dtype="float32")
    nc = calculate_nutrient_index(agb_f).astype("float32")  # g/kg
    # 将 PNC 视作 g/g, 乘以 1000 转为 g/kg, 避免 Nc 接近 0 的除零
    with np.errstate(divide="ignore", invalid="ignore"):
        nc_safe = np.where(nc > 1e-6, nc, np.nan).astype(np.float32)
        nni = _ne_eval("(pnc_f * 1000.0) / nc_safe", pnc_f=pnc_f, nc_safe=nc_safe)
    nni = np.clip(nni.astype("float32"), 0.0, 2.0)
    return nni
