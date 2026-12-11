from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import shapes
from shapely.geometry import MultiPolygon, Polygon, box, mapping
from shapely.geometry import shape as shp_shape

from config import APP_LOGGER_NAMESPACE, PrescriptionError, M2_PER_MU
from file_utils import detect_band_order
from processing import apply_display_super_resolution
from sam_runtime import get_sam_generator as _runtime_get_sam_generator
from sam_runtime import get_sam_runtime_device

try:
    import scipy.ndimage as ndi
    from skimage.filters import threshold_otsu, scharr
except Exception:  # pragma: no cover
    ndi = None
    threshold_otsu = None
    scharr = None

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

APP_LOGGER = logging.getLogger(APP_LOGGER_NAMESPACE).getChild('vector_extraction')


def _get_sam_generator():
    return _runtime_get_sam_generator()


def _get_sam_runtime_device() -> str:
    try:
        return get_sam_runtime_device()
    except Exception:
        return 'cpu'


def _process_sr_and_extract_vector_impl(
    input_tif: str,
    output_dir: str,
    scale_factor: int = 4,
    regularization_preset: str = 'standard',
    opening_iterations: int = 3,
    min_area_ratio: float = 0.01,
    max_area_ratio: float = 0.30,
    compactness_min: float = 0.12,
    elongation_max: float = 8.0,
    rectangularity_min: float = 0.30,
    edge_texture_factor: float = 0.65,
    veg_mask_percentile: float | None = None,
    sam_veg_keep_ratio: float | None = None,
    output_format: str = 'shp',
) -> dict[str, Any]:
    """Run display SR and extract independent field polygons with SAM + Dual Edge Correction."""
    _ = output_format  # kept for backward compatibility with older callers.
    sf = max(1, int(scale_factor))
    requested_sf = sf
    preset = str(regularization_preset or 'standard').strip().lower()
    if preset not in ('conservative', 'standard', 'aggressive'):
        preset = 'standard'
    preset_defaults = {
        'conservative': {'opening': 2, 'area_ratio': 0.006, 'sim_m': 3.5, 'sim_deg': 0.000032, 'buf_m': 1.6, 'buf_deg': 0.000016, 'edge_q': 90, 'edge_dilate': 2},
        'standard': {'opening': 4, 'area_ratio': 0.015, 'sim_m': 6.0, 'sim_deg': 0.000060, 'buf_m': 3.0, 'buf_deg': 0.000030, 'edge_q': 85, 'edge_dilate': 2},
        'aggressive': {'opening': 5, 'area_ratio': 0.020, 'sim_m': 7.5, 'sim_deg': 0.000075, 'buf_m': 4.0, 'buf_deg': 0.000040, 'edge_q': 82, 'edge_dilate': 3},
    }
    dft = preset_defaults[preset]
    opening_iter = max(0, int(opening_iterations))
    if opening_iter <= 0:
        opening_iter = int(dft['opening'])
    area_ratio = min(max(float(min_area_ratio), 0.0), 0.5)
    if area_ratio <= 0:
        area_ratio = float(dft['area_ratio'])
    sam_max_area_ratio = min(max(float(max_area_ratio), 0.02), 0.50)
    compactness_thr = min(max(float(compactness_min), 0.02), 0.60)
    elongation_thr = max(float(elongation_max), 1.1)
    rectangularity_thr = min(max(float(rectangularity_min), 0.05), 0.95)
    edge_texture_thr_factor = min(max(float(edge_texture_factor), 0.30), 1.20)
    os.makedirs(output_dir, exist_ok=True)

    user_veg_mask_percentile = float(veg_mask_percentile) if veg_mask_percentile is not None else None
    user_sam_veg_keep_ratio = float(sam_veg_keep_ratio) if sam_veg_keep_ratio is not None else None

    base_name = os.path.splitext(os.path.basename(input_tif))[0] or 'image'
    out_sr_tif = os.path.join(output_dir, f'{base_name}_sr.tif')
    out_shp = os.path.join(output_dir, f'{base_name}_boundary.shp')
    out_geojson = os.path.join(output_dir, f'{base_name}_boundary.geojson')
    out_diag_geojson = os.path.join(output_dir, f'{base_name}_diagnostic.geojson')

    with rasterio.open(input_tif) as src:
        bands = src.read()
        profile = src.profile.copy()
        orig_transform = src.transform
        crs = src.crs
        src_nodata = src.nodata

    # Guardrail: cap SR outputs pixels to avoid OOM on large source imagery.
    sr_cap_note = ''
    max_output_pixels = int(os.environ.get('SR_MAX_OUTPUT_PIXELS', '80000000'))
    in_h, in_w = int(bands.shape[1]), int(bands.shape[2])
    input_pixels = max(1, in_h * in_w)
    if max_output_pixels > 0:
        max_sf = max(1, int(np.sqrt(float(max_output_pixels) / float(input_pixels))))
        if sf > max_sf:
            sf = max_sf
            sr_cap_note = (
                f'SR scale auto-capped from {requested_sf} to {sf} '
                f'(input={in_h}x{in_w}, max_output_pixels={max_output_pixels}).'
            )

    sr_list: list[np.ndarray] = []
    out_nodata = -9999.0
    for i in range(bands.shape[0]):
        band_arr = np.asarray(bands[i], dtype=np.float32)
        if src_nodata is not None:
            band_arr = np.where(band_arr == src_nodata, np.nan, band_arr)
        sr_band = apply_display_super_resolution(band_arr, scale_factor=sf)
        sr_list.append(np.asarray(sr_band, dtype=np.float32))

    sr_bands = np.stack(sr_list, axis=0)

    from rasterio.transform import Affine
    new_transform = orig_transform * Affine.scale(1.0 / sf, 1.0 / sf)
    _, new_h, new_w = sr_bands.shape

    profile.update({
        'height': int(new_h),
        'width': int(new_w),
        'transform': new_transform,
        'dtype': 'float32',
        'nodata': out_nodata,
        'count': int(sr_bands.shape[0]),
    })

    sr_bands_to_write = np.nan_to_num(sr_bands, nan=out_nodata).astype(np.float32, copy=False)
    with rasterio.open(out_sr_tif, 'w', **profile) as dst:
        dst.write(sr_bands_to_write)

    valid_mask = np.isfinite(sr_bands[0]) & (sr_bands_to_write[0] != out_nodata)
    if not np.any(valid_mask):
        raise PrescriptionError('SR_EMPTY_NONZERO_REGION', '未能从影像中提取到有效的非空区域。')

    # Indicator for fallback segmentation and spectral edge.
    # Prefer band tags from detect_band_order to avoid assuming [R,G,B] order.
    _band_count_early = int(sr_bands.shape[0])
    _early_tags: list[str] = []
    try:
        _early_tags = [str(t).upper() for t in detect_band_order(input_tif) if str(t).strip()]
    except Exception:
        _early_tags = []

    def _early_pick(tag: str, positional_fallback: int | None) -> int | None:
        if tag in _early_tags:
            idx = _early_tags.index(tag)
            if 0 <= idx < _band_count_early:
                return idx
        if positional_fallback is not None and 0 <= positional_fallback < _band_count_early:
            return positional_fallback
        return None

    _r_idx = _early_pick('R', 0)
    _g_idx = _early_pick('G', 1 if _band_count_early > 1 else 0)
    _b_idx = _early_pick('B', 2 if _band_count_early > 2 else (1 if _band_count_early > 1 else 0))

    if _band_count_early >= 3 and _r_idx is not None and _g_idx is not None and _b_idx is not None:
        indicator = (2.0 * sr_bands[_g_idx] - sr_bands[_r_idx] - sr_bands[_b_idx]).astype(np.float32)
    else:
        indicator = sr_bands[0]
    finite_indicator_mask = valid_mask & np.isfinite(indicator)
    indicator_valid = indicator[finite_indicator_mask]
    if indicator_valid.size == 0:
        raise PrescriptionError('SR_INDICATOR_INVALID', '未能计算有效分割特征。')

    def _clamp_float(v: float, lo: float, hi: float) -> float:
        return float(min(max(float(v), float(lo)), float(hi)))

    def _extract_month_from_filename(path_like: str) -> int | None:
        name = os.path.basename(path_like or '')
        # Common patterns: 20260313 / 2026-03-13 / 2026_03_13
        m = re.search(r'(19|20)\d{2}[-_]?([01]\d)[-_]?[0-3]\d', name)
        if m:
            mon = int(m.group(2))
            if 1 <= mon <= 12:
                return mon
        # Fallback pattern: _0313 / -03-13
        m2 = re.search(r'(?:^|[_\-\.])([01]\d)[_\-\.]?[0-3]\d(?:[_\-\.]|\D|$)', name)
        if m2:
            mon = int(m2.group(1))
            if 1 <= mon <= 12:
                return mon
        return None

    def _resolve_scene_adaptive_profile(
        file_path: str,
        values: np.ndarray,
        user_veg: float | None,
        user_keep: float | None,
    ) -> dict[str, Any]:
        def _env_float(key: str, default: float) -> float:
            try:
                return float(os.environ.get(key, str(default)))
            except Exception:
                return float(default)

        # Baseline defaults remain environment-tunable.
        default_veg = _env_float('VEG_MASK_PERCENTILE', 60.0)
        default_keep = _env_float('SAM_VEG_KEEP_RATIO', 0.50)
        low_month_veg = _env_float('SCENE_DORMANT_VEG_MASK_PERCENTILE', 20.0)
        low_month_keep = _env_float('SCENE_DORMANT_SAM_VEG_KEEP_RATIO', 0.05)
        grow_month_veg = _env_float('SCENE_GROWING_VEG_MASK_PERCENTILE', default_veg)
        grow_month_keep = _env_float('SCENE_GROWING_SAM_VEG_KEEP_RATIO', default_keep)

        mean_low = _env_float('SCENE_AUTO_MEAN_LOW', 0.05)
        mean_high = _env_float('SCENE_AUTO_MEAN_HIGH', 0.15)
        stats_sparse_veg = _env_float('SCENE_STATS_SPARSE_VEG_MASK_PERCENTILE', 30.0)
        stats_sparse_keep = _env_float('SCENE_STATS_SPARSE_SAM_VEG_KEEP_RATIO', 0.05)
        stats_mid_veg = _env_float('SCENE_STATS_TRANSITION_VEG_MASK_PERCENTILE', 50.0)
        stats_mid_keep = _env_float('SCENE_STATS_TRANSITION_SAM_VEG_KEEP_RATIO', 0.30)
        stats_lush_veg = _env_float('SCENE_STATS_LUSH_VEG_MASK_PERCENTILE', 60.0)
        stats_lush_keep = _env_float('SCENE_STATS_LUSH_SAM_VEG_KEEP_RATIO', 0.50)

        source = 'default'
        profile = 'default_standard'
        profile_label = '默认标准模式'
        threshold_mode = 'percentile'
        reason = '未启用自动判定，使用默认阈值。'
        auto_veg = float(default_veg)
        auto_keep = float(default_keep)

        month = _extract_month_from_filename(file_path)
        mean_green = float(np.nanmean(values)) if values.size > 0 else float('nan')

        if month is not None:
            if month in (11, 12, 1, 2, 3, 4):
                source = 'phenology'
                profile = 'spring_dormant'
                profile_label = '春季裸土/翻耕期'
                auto_veg = float(low_month_veg)
                auto_keep = float(low_month_keep)
                threshold_mode = 'percentile'
                reason = f'文件名识别到月份={month}，命中非生长期规则。'
            else:
                source = 'phenology'
                profile = 'summer_growing'
                profile_label = '生长旺季'
                auto_veg = float(grow_month_veg)
                auto_keep = float(grow_month_keep)
                threshold_mode = 'otsu_prefer'
                reason = f'文件名识别到月份={month}，命中生长期规则。'
        else:
            source = 'stats'
            if np.isfinite(mean_green) and mean_green < mean_low:
                profile = 'stats_sparse'
                profile_label = '统计判定: 低绿度场景'
                auto_veg = float(stats_sparse_veg)
                auto_keep = float(stats_sparse_keep)
                threshold_mode = 'percentile'
                reason = f'平均绿度 {mean_green:.4f} < {mean_low:.4f}，放宽植被约束。'
            elif np.isfinite(mean_green) and mean_green > mean_high:
                profile = 'stats_lush'
                profile_label = '统计判定: 高绿度场景'
                auto_veg = float(stats_lush_veg)
                auto_keep = float(stats_lush_keep)
                threshold_mode = 'otsu_prefer'
                reason = f'平均绿度 {mean_green:.4f} > {mean_high:.4f}，采用较严格约束。'
            else:
                profile = 'stats_transition'
                profile_label = '统计判定: 过渡场景'
                auto_veg = float(stats_mid_veg)
                auto_keep = float(stats_mid_keep)
                threshold_mode = 'percentile'
                reason = f'平均绿度 {mean_green:.4f} 位于过渡区间。'

        effective_veg = float(user_veg) if user_veg is not None else auto_veg
        effective_keep = float(user_keep) if user_keep is not None else auto_keep
        source_effective = source
        if user_veg is not None and user_keep is not None:
            source_effective = 'user'
            profile = 'manual_override'
            profile_label = '手动参数覆盖'
            reason = '用户显式设置 veg_mask_percentile 与 sam_veg_keep_ratio。'
            threshold_mode = 'percentile'
        elif user_veg is not None or user_keep is not None:
            source_effective = 'mixed'
            profile = f'mixed_{profile}'
            profile_label = f'部分手动覆盖 + {profile_label}'
            reason = '用户部分参数手动覆盖，其余由自动判定提供。'

        effective_veg = _clamp_float(effective_veg, 5.0, 95.0)
        effective_keep = _clamp_float(effective_keep, 0.01, 0.98)
        auto_veg = _clamp_float(auto_veg, 5.0, 95.0)
        auto_keep = _clamp_float(auto_keep, 0.01, 0.98)

        return {
            'source': source_effective,
            'profile': profile,
            'profile_label': profile_label,
            'reason': reason,
            'threshold_mode': threshold_mode,
            'month_detected': int(month) if month is not None else None,
            'mean_greenness': float(mean_green) if np.isfinite(mean_green) else None,
            'auto_veg_mask_percentile': float(auto_veg),
            'auto_sam_veg_keep_ratio': float(auto_keep),
            'veg_mask_percentile': float(effective_veg),
            'sam_veg_keep_ratio': float(effective_keep),
            'user_override': bool(user_veg is not None or user_keep is not None),
        }

    scene_profile = _resolve_scene_adaptive_profile(
        input_tif,
        indicator_valid,
        user_veg_mask_percentile,
        user_sam_veg_keep_ratio,
    )
    veg_mask_percentile = float(scene_profile['veg_mask_percentile'])
    sam_veg_keep_ratio = float(scene_profile['sam_veg_keep_ratio'])

    # Compute vegetation prior before SAM so each SAM instance is constrained to plant-like pixels.
    if scene_profile.get('threshold_mode') == 'otsu_prefer' and threshold_otsu is not None and np.unique(indicator_valid).size > 1:
        threshold = float(threshold_otsu(indicator_valid))
    else:
        threshold = float(np.nanpercentile(indicator_valid, veg_mask_percentile))
    veg_mask = (indicator > threshold) & finite_indicator_mask

    # Build SAM-ready RGB uint8 image.
    if sr_bands.shape[0] >= 3:
        rgb = sr_bands[:3].copy()
    else:
        rgb = np.repeat(sr_bands[:1], 3, axis=0)
    rgb = np.where(valid_mask[None, :, :], rgb, np.nan)
    rgb_u8 = np.zeros_like(rgb, dtype=np.uint8)
    for c in range(3):
        channel = rgb[c]
        vals = channel[np.isfinite(channel)]
        if vals.size == 0:
            continue
        lo = float(np.nanpercentile(vals, 2))
        hi = float(np.nanpercentile(vals, 98))
        if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
            lo, hi = float(np.nanmin(vals)), float(np.nanmax(vals))
        if hi <= lo:
            continue
        scaled = np.clip((channel - lo) / (hi - lo + 1e-8) * 255.0, 0.0, 255.0)
        rgb_u8[c] = np.nan_to_num(scaled, nan=0.0).astype(np.uint8, copy=False)
    img_hwc = np.transpose(rgb_u8, (1, 2, 0))

    APP_LOGGER.info('[%s] 正在呼叫 SAM 大模型进行智能实例分割...', base_name)
    sam_used = False
    sam_message = sr_cap_note
    geometries: list[Any] = []

    # Edge source for texture filtering and dual-edge correction.
    if cv2 is not None:
        gray_img = cv2.cvtColor(img_hwc, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    else:
        gray_img = (0.299 * img_hwc[:, :, 0] + 0.587 * img_hwc[:, :, 1] + 0.114 * img_hwc[:, :, 2]).astype(np.float32) / 255.0

    if scharr is not None:
        edges = np.asarray(scharr(gray_img), dtype=np.float32)
    else:
        gy, gx = np.gradient(gray_img)
        edges = np.hypot(gx, gy).astype(np.float32)

    edge_valid = edges[valid_mask]
    if edge_valid.size > 0:
        edge_thr = float(np.nanpercentile(edge_valid, 85))
        strong_edges = (edges > edge_thr) & valid_mask
        if ndi is not None:
            strong_edges = ndi.binary_dilation(strong_edges, iterations=1)
    else:
        edge_thr = 0.1
        strong_edges = np.zeros_like(valid_mask, dtype=bool)

    total_area_px = int(new_h * new_w)
    is_geo = bool(crs and getattr(crs, 'is_geographic', False))
    buf_inst = 0.00003 if is_geo else 3.0
    sim_inst = 0.000025 if is_geo else 2.5

    # Spectral farmland prior: suppress obvious non-farmland before polygonization.
    band_count = int(sr_bands.shape[0])
    band_tags: list[str] = []
    try:
        band_tags = [str(t).upper() for t in detect_band_order(input_tif) if str(t).strip()]
    except Exception:
        band_tags = []

    def _pick_band_idx(tag: str, fallback: int | None) -> int | None:
        if tag in band_tags:
            idx = int(band_tags.index(tag))
            if 0 <= idx < band_count:
                return idx
        if fallback is not None and 0 <= int(fallback) < band_count:
            return int(fallback)
        return None

    red_idx = _pick_band_idx('R', 0)
    green_idx = _pick_band_idx('G', 1 if band_count > 1 else 0)
    blue_idx = _pick_band_idx('B', 2 if band_count > 2 else (1 if band_count > 1 else 0))
    nir_idx = _pick_band_idx('NIR', 4 if band_count > 4 else (3 if band_count > 3 else None))

    red = sr_bands[red_idx] if red_idx is not None else sr_bands[0]
    green = sr_bands[green_idx] if green_idx is not None else sr_bands[0]
    blue = sr_bands[blue_idx] if blue_idx is not None else sr_bands[0]
    exg = (2.0 * green - red - blue).astype(np.float32, copy=False)
    exg_valid = exg[valid_mask & np.isfinite(exg)]
    exg_thr = float(np.nanpercentile(exg_valid, 55)) if exg_valid.size > 0 else 0.0
    exg_mask = valid_mask & np.isfinite(exg) & (exg >= exg_thr)

    ndvi_mask = np.zeros_like(valid_mask, dtype=bool)
    if nir_idx is not None and red_idx is not None:
        nir = sr_bands[nir_idx]
        ndvi = ((nir - red) / (nir + red + 1e-6)).astype(np.float32, copy=False)
        ndvi_valid = ndvi[valid_mask & np.isfinite(ndvi)]
        if ndvi_valid.size > 0:
            ndvi_thr = max(0.02, float(np.nanpercentile(ndvi_valid, 50)))
            ndvi_mask = valid_mask & np.isfinite(ndvi) & (ndvi >= ndvi_thr)

    farmland_prior_mask = exg_mask.copy()
    if np.any(ndvi_mask):
        farmland_prior_mask &= ndvi_mask
    if ndi is not None:
        farmland_prior_mask = ndi.binary_opening(farmland_prior_mask, iterations=1)
        farmland_prior_mask = ndi.binary_fill_holes(farmland_prior_mask)

    valid_pixels = int(np.count_nonzero(valid_mask))
    prior_pixels = int(np.count_nonzero(farmland_prior_mask))
    if valid_pixels > 0 and (prior_pixels / float(valid_pixels)) < 0.04:
        relax_thr = float(np.nanpercentile(exg_valid, 45)) if exg_valid.size > 0 else exg_thr
        farmland_prior_mask = valid_mask & np.isfinite(exg) & (exg >= relax_thr)
        if np.any(ndvi_mask):
            farmland_prior_mask &= ndvi_mask

    if not np.any(farmland_prior_mask):
        farmland_prior_mask = valid_mask.copy()

    sam_filter_stats: dict[str, int] = {
        'ann_total': 0,
        'drop_tiny_or_huge': 0,
        'drop_veg_intersection': 0,
        'drop_overlap': 0,
        'drop_texture': 0,
        'drop_after_cleanup': 0,
        'drop_compactness': 0,
        'drop_elongation': 0,
        'drop_rectangularity': 0,
        'drop_touching_edge': 0,
        'kept_polygons': 0,
    }
    diag_records: list[dict[str, Any]] = []

    def _append_diag_from_mask(
        mask: np.ndarray,
        reason: str,
        ann_idx: int,
        area_px: int,
        overlap_ratio: float | None = None,
        mean_edge: float | None = None,
    ) -> None:
        if mask is None:
            return
        m = np.asarray(mask, dtype=bool)
        if np.count_nonzero(m) <= 0:
            return
        try:
            for geom, val in shapes(m.astype('uint8'), mask=m, transform=new_transform):
                if int(val) != 1:
                    continue
                poly = shp_shape(geom)
                if poly.is_empty or poly.area <= 1e-9:
                    continue
                diag_records.append({
                    'geometry': poly,
                    'ann_idx': int(ann_idx),
                    'reason': str(reason),
                    'area_px': int(area_px),
                    'overlap_ratio': float(overlap_ratio) if overlap_ratio is not None else None,
                    'mean_edge': float(mean_edge) if mean_edge is not None else None,
                })
        except Exception:
            ys, xs = np.where(m)
            if ys.size <= 0 or xs.size <= 0:
                return
            r0, r1 = int(ys.min()), int(ys.max())
            c0, c1 = int(xs.min()), int(xs.max())
            x0, y0 = new_transform * (c0, r0)
            x1, y1 = new_transform * (c1 + 1, r1 + 1)
            diag_records.append({
                'geometry': box(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)),
                'ann_idx': int(ann_idx),
                'reason': str(reason),
                'area_px': int(area_px),
                'overlap_ratio': float(overlap_ratio) if overlap_ratio is not None else None,
                'mean_edge': float(mean_edge) if mean_edge is not None else None,
            })
            return

    try:
        mask_generator = _get_sam_generator()
        sam_annotations = mask_generator.generate(img_hwc)
        APP_LOGGER.info('[%s] SAM 识别完毕，共发现 %d 个初始对象。', base_name, len(sam_annotations))
        sam_filter_stats['ann_total'] = int(len(sam_annotations))

        # Instance-aware: prioritize smaller parcels, reject later giant/background masks via claimed mask.
        sam_annotations = sorted(sam_annotations, key=lambda x: int(x.get('area', 0)))
        claimed_mask = np.zeros((new_h, new_w), dtype=bool)

        for ann_idx, ann in enumerate(sam_annotations, start=1):
            seg_raw = ann.get('segmentation', None)
            if seg_raw is None:
                continue
            seg_raw_bool = np.asarray(seg_raw, dtype=bool)
            seg_raw_valid = seg_raw_bool & valid_mask
            raw_area_px = int(np.count_nonzero(seg_raw_valid))

            # Core guardrail: keep only the plant-like portion of each SAM mask.
            seg = seg_raw_valid & veg_mask
            area_px = int(np.count_nonzero(seg))

            # Drop masks that lose too much area after vegetation intersection.
            if area_px < 150 or area_px < int(max(1, raw_area_px) * sam_veg_keep_ratio):
                sam_filter_stats['drop_veg_intersection'] += 1
                _append_diag_from_mask(
                    seg if np.any(seg) else seg_raw_valid,
                    'veg_intersection',
                    ann_idx,
                    area_px,
                    overlap_ratio=(float(area_px) / float(max(1, raw_area_px))),
                )
                continue

            # Filter 1: drop tiny fragments and giant background-like regions.
            if area_px < 150:
                sam_filter_stats['drop_tiny_or_huge'] += 1
                _append_diag_from_mask(seg, 'tiny_fragment', ann_idx, area_px)
                continue
            if area_px > int(total_area_px * sam_max_area_ratio):
                sam_filter_stats['drop_tiny_or_huge'] += 1
                _append_diag_from_mask(seg, 'area_too_large', ann_idx, area_px)
                continue

            # Filter 2: skip masks mostly covered by previously claimed fine instances.
            overlap_ratio = float(np.count_nonzero(seg & claimed_mask)) / float(max(1, area_px))
            if overlap_ratio > 0.5:
                sam_filter_stats['drop_overlap'] += 1
                _append_diag_from_mask(seg, 'overlap', ann_idx, area_px, overlap_ratio=overlap_ratio)
                continue

            # Filter 3: SIDEST-style split policy.
            mean_edge = float(np.nanmean(edges[seg])) if area_px > 0 else 0.0
            if mean_edge >= edge_thr * edge_texture_thr_factor:
                sam_filter_stats['drop_texture'] += 1
                _append_diag_from_mask(seg, 'texture', ann_idx, area_px, mean_edge=mean_edge)
                continue

            if mean_edge < edge_thr * 0.30:
                # Explicit polygons: SAM already clean, keep shape and avoid cutting.
                clean_seg = seg.copy()
            else:
                # Implicit polygons: split by strong edges to break merged parcels.
                clean_seg = seg & (~strong_edges)
                if ndi is not None:
                    clean_seg = ndi.binary_opening(clean_seg, iterations=1)

            clean_seg = clean_seg & farmland_prior_mask
            if ndi is not None:
                clean_seg = ndi.binary_fill_holes(clean_seg)

            if np.count_nonzero(clean_seg) < 100:
                sam_filter_stats['drop_after_cleanup'] += 1
                _append_diag_from_mask(clean_seg if np.any(clean_seg) else seg, 'cleanup', ann_idx, area_px)
                claimed_mask |= clean_seg
                continue

            touches_edge = bool(
                np.any(clean_seg[0, :]) or np.any(clean_seg[-1, :]) or np.any(clean_seg[:, 0]) or np.any(clean_seg[:, -1])
            )

            polys = [
                shp_shape(g)
                for g, v in shapes(clean_seg.astype('uint8'), mask=clean_seg, transform=new_transform)
                if int(v) == 1
            ]

            for poly in polys:
                if poly.is_empty or poly.area < 1e-9:
                    continue
                perimeter = float(poly.length)
                if perimeter <= 1e-12:
                    continue

                # Filter 4: compactness to reject long roads/channels.
                compactness = float(4.0 * np.pi * poly.area / (perimeter * perimeter))
                if compactness < compactness_thr:
                    sam_filter_stats['drop_compactness'] += 1
                    diag_records.append({
                        'geometry': poly,
                        'ann_idx': int(ann_idx),
                        'reason': 'compactness',
                        'area_px': int(area_px),
                        'compactness': float(compactness),
                    })
                    continue

                rect = poly.minimum_rotated_rectangle
                if rect.is_empty or not hasattr(rect, 'exterior'):
                    continue
                rect_area = float(getattr(rect, 'area', 0.0))
                if rect_area <= 1e-12:
                    continue
                coords = list(rect.exterior.coords)
                if len(coords) < 5:
                    continue
                edge_lengths: list[float] = []
                for i in range(4):
                    x0, y0 = coords[i]
                    x1, y1 = coords[i + 1]
                    edge_lengths.append(float(np.hypot(x1 - x0, y1 - y0)))
                if not edge_lengths:
                    continue
                long_edge = max(edge_lengths)
                short_edge = max(min(edge_lengths), 1e-9)
                elongation = float(long_edge / short_edge)
                if elongation > elongation_thr:
                    sam_filter_stats['drop_elongation'] += 1
                    diag_records.append({
                        'geometry': poly,
                        'ann_idx': int(ann_idx),
                        'reason': 'elongation',
                        'area_px': int(area_px),
                        'elongation': float(elongation),
                        'rectangularity': float(poly.area / max(rect_area, 1e-9)),
                    })
                    continue

                rectangularity = float(poly.area / max(rect_area, 1e-9))
                if rectangularity < rectangularity_thr:
                    sam_filter_stats['drop_rectangularity'] += 1
                    diag_records.append({
                        'geometry': poly,
                        'ann_idx': int(ann_idx),
                        'reason': 'rectangularity',
                        'area_px': int(area_px),
                        'elongation': float(elongation),
                        'rectangularity': float(rectangularity),
                    })
                    continue

                if touches_edge and elongation > max(4.0, elongation_thr * 0.75):
                    sam_filter_stats['drop_touching_edge'] += 1
                    diag_records.append({
                        'geometry': poly,
                        'ann_idx': int(ann_idx),
                        'reason': 'touching_edge',
                        'area_px': int(area_px),
                        'elongation': float(elongation),
                        'touches_edge': True,
                    })
                    continue

                try:
                    poly = Polygon(poly.exterior)
                    poly = poly.buffer(buf_inst, join_style='mitre').buffer(-buf_inst, join_style='mitre')
                    poly = poly.simplify(sim_inst, preserve_topology=True)
                    if not poly.is_empty and poly.area > 0:
                        geometries.append(poly)
                        sam_filter_stats['kept_polygons'] += 1
                        diag_records.append({
                            'geometry': poly,
                            'ann_idx': int(ann_idx),
                            'reason': 'kept',
                            'area_px': int(area_px),
                            'compactness': float(compactness),
                            'elongation': float(elongation),
                            'rectangularity': float(rectangularity),
                            'touches_edge': bool(touches_edge),
                        })
                except Exception:
                    continue

            claimed_mask |= clean_seg

        sam_used = len(geometries) > 0
        ok_msg = f"SAM运行成功，设备={_get_sam_runtime_device()}" if sam_used else 'SAM运行完成，但实例过滤后无有效田块，已触发回退分割'
        sam_message = f'{sam_message} {ok_msg}'.strip() if sam_message else ok_msg
    except Exception as ex:
        fail_msg = f'SAM不可用，已回退到阈值分割: {ex}'
        sam_message = f'{sam_message} {fail_msg}'.strip() if sam_message else fail_msg

    # Fallback branch: threshold segmentation when SAM failed or all instances are filtered out.
    if not sam_used:
        field_mask = veg_mask & (~strong_edges)
        if ndi is not None and opening_iter > 0:
            field_mask = ndi.binary_opening(field_mask, iterations=opening_iter)
            field_mask = ndi.binary_fill_holes(field_mask)
            labels, num = ndi.label(field_mask)
            if num > 0:
                component_sizes = np.bincount(labels.ravel())
                component_sizes[0] = 0
                min_keep_pixels = max(50, int(valid_mask.sum() * 0.00008))
                keep = component_sizes >= min_keep_pixels
                field_mask = keep[labels]

        if not np.any(field_mask):
            raise PrescriptionError('SR_FARMLAND_NOT_DETECTED', '未能识别出有效农田区域，请检查影像质量或调整阈值。')

        geometries = [
            shp_shape(geom)
            for geom, val in shapes(field_mask.astype('uint8'), mask=field_mask, transform=new_transform)
            if int(val) == 1
        ]

    if not geometries:
        raise PrescriptionError('SR_FILTER_EMPTY', '经过多维过滤后，未能识别出符合农田特征的田块。')

    gdf = gpd.GeoDataFrame(geometry=geometries, crs=crs)
    gdf = gdf[~gdf.geometry.is_empty].explode(index_parts=False).reset_index(drop=True)
    if gdf.empty:
        raise PrescriptionError('SR_RESULT_EMPTY', '提取结果为空：请检查输入影像与分割参数。')

    is_geo = bool(crs and getattr(crs, 'is_geographic', False))
    sim_dist = float(dft['sim_deg'] if is_geo else dft['sim_m'])
    buf_dist = float(dft['buf_deg'] if is_geo else dft['buf_m'])

    def _regularize_geom(geom):
        if geom is None or getattr(geom, 'is_empty', True):
            return geom
        try:
            if not geom.is_valid:
                geom = geom.buffer(0)

            if isinstance(geom, MultiPolygon):
                parts = [p for p in geom.geoms if isinstance(p, Polygon) and not p.is_empty]
            elif isinstance(geom, Polygon):
                parts = [geom]
            else:
                return geom

            cleaned_parts: list[Polygon] = []
            for part in parts:
                shell_only = Polygon(part.exterior)
                shell_only = shell_only.buffer(buf_dist, join_style='mitre').buffer(-buf_dist, join_style='mitre')
                shell_only = shell_only.buffer(-buf_dist, join_style='mitre').buffer(buf_dist, join_style='mitre')
                shell_only = shell_only.simplify(sim_dist, preserve_topology=True)
                if not shell_only.is_empty:
                    cleaned_parts.append(shell_only)

            if not cleaned_parts:
                return geom
            if len(cleaned_parts) == 1:
                return cleaned_parts[0]
            return MultiPolygon(cleaned_parts)
        except Exception:
            return geom

    gdf['geometry'] = gdf.geometry.apply(_regularize_geom)
    gdf = gdf[~gdf.geometry.is_empty & gdf.geometry.is_valid].reset_index(drop=True)
    if gdf.empty:
        raise PrescriptionError('SR_REGULARIZED_EMPTY', '规则化后无有效田块，请调整提取参数。')

    # Remove tiny fragments while preserving independent field instances.
    area_series = gdf.geometry.area
    max_area = float(area_series.max()) if len(area_series) else 0.0
    if max_area > 0 and area_ratio > 0:
        min_area = max_area * area_ratio
        gdf = gdf[area_series > min_area].copy()
    if gdf.empty:
        raise PrescriptionError('SR_AREA_FILTER_EMPTY', '面积过滤后无有效田块，请调整阈值。')

    final_tolerance = max(sim_dist * 0.35, 1e-9)
    gdf['geometry'] = gdf.geometry.simplify(float(final_tolerance), preserve_topology=True)
    gdf = gdf[~gdf.geometry.is_empty & gdf.geometry.is_valid].reset_index(drop=True)
    if gdf.empty:
        raise PrescriptionError('SR_SMOOTH_EMPTY', '边界平滑后无有效田块，请检查输入数据。')

    gdf['field_id'] = np.arange(1, len(gdf) + 1, dtype=np.int32)
    gdf['area_unit'] = gdf.geometry.area.astype(float)

    # Use metric area for UI popup display when source CRS is geographic.
    gdf_metric = gdf
    try:
        if gdf.crs and getattr(gdf.crs, 'is_geographic', False):
            gdf_metric = gdf.to_crs('EPSG:3857')
    except Exception:
        gdf_metric = gdf
    gdf['area_m2'] = gdf_metric.geometry.area.astype(float)
    gdf['area_mu'] = (gdf['area_m2'] / M2_PER_MU).astype(float)

    # Export SHP in source CRS.
    gdf.to_file(out_shp, driver='ESRI Shapefile')

    # Export GeoJSON in EPSG:4326 for frontend/GIS interoperability.
    gdf_geo = gdf
    try:
        if gdf.crs and str(gdf.crs).upper() != 'EPSG:4326':
            gdf_geo = gdf.to_crs('EPSG:4326')
    except Exception:
        gdf_geo = gdf
    gdf_geo.to_file(out_geojson, driver='GeoJSON')

    diagnostic_geojson_path = ''
    diagnostic_reason_counts: dict[str, int] = {}
    if diag_records:
        reason_hist: dict[str, int] = {}
        for rec in diag_records:
            reason_key = str(rec.get('reason') or 'unknown')
            reason_hist[reason_key] = int(reason_hist.get(reason_key, 0)) + 1
        diagnostic_reason_counts = reason_hist

    reason_text_map = {
        'tiny_fragment': '面积过小(碎斑)',
        'area_too_large': '面积过大',
        'tiny_or_huge': '面积过大/过小',
        'overlap': '被已占区域覆盖过高',
        'texture': '内部纹理太复杂(疑似村庄)',
        'cleanup': '边缘切割后像元不足',
        'compactness': '过于细长(疑似道路/河流)',
        'elongation': '过于细长(疑似道路/河流)',
        'rectangularity': '形状极度不规则(碎裂地)',
        'touching_edge': '触边且细长(边界异常)',
        'veg_intersection': '与植被先验交集后面积不足',
        'kept': '通过筛选',
    }

    def _diag_value_text(rec: dict[str, Any]) -> str:
        reason = str(rec.get('reason_key') or rec.get('reason') or 'unknown')
        if reason in ('tiny_fragment', 'area_too_large', 'tiny_or_huge'):
            ratio = float(rec.get('area_px', 0)) / float(max(1, total_area_px))
            return f'{ratio:.3f}'
        if reason == 'overlap':
            return f"{float(rec.get('overlap_ratio', 0.0)):.3f}"
        if reason == 'veg_intersection':
            return f"保留率:{float(rec.get('overlap_ratio', 0.0)):.3f}"
        if reason == 'texture':
            return f"{float(rec.get('mean_edge', 0.0)):.3f}"
        if reason == 'compactness':
            return f"紧凑度:{float(rec.get('compactness', 0.0)):.3f}"
        if reason == 'elongation':
            return f"长宽比:{float(rec.get('elongation', 0.0)):.2f}"
        if reason == 'rectangularity':
            return f"矩形度:{float(rec.get('rectangularity', 0.0)):.2f}"
        if reason == 'touching_edge':
            return f"长宽比:{float(rec.get('elongation', 0.0)):.2f}"
        if reason == 'kept':
            return 'accepted'
        return ''

    if diag_records:
        try:
            diag_gdf = gpd.GeoDataFrame(diag_records, geometry='geometry', crs=crs)
            diag_gdf = diag_gdf[~diag_gdf.geometry.is_empty].reset_index(drop=True)
            if diag_gdf.empty:
                diag_gdf = gpd.GeoDataFrame(diag_records, geometry='geometry', crs=crs)
            if not diag_gdf.empty:
                if 'reason' in diag_gdf.columns:
                    diag_gdf['reason_key'] = diag_gdf['reason'].astype(str)
                    diag_gdf['status'] = np.where(diag_gdf['reason_key'] == 'kept', 'accepted', 'rejected')
                    diag_gdf['reason'] = diag_gdf['reason_key'].map(lambda k: reason_text_map.get(str(k), str(k)))
                    diag_gdf['value'] = diag_gdf.apply(lambda row: _diag_value_text(dict(row)), axis=1)
                diag_geo = diag_gdf
                try:
                    if diag_geo.crs and str(diag_geo.crs).upper() != 'EPSG:4326':
                        diag_geo = diag_geo.to_crs('EPSG:4326')
                except Exception:
                    diag_geo = diag_gdf
                diag_geo.to_file(out_diag_geojson, driver='GeoJSON')
                diagnostic_geojson_path = out_diag_geojson
                if 'reason' in diag_geo.columns:
                    reason_series = diag_geo['reason'].astype(str)
                    diagnostic_reason_counts = {str(k): int(v) for k, v in reason_series.value_counts().to_dict().items()}
        except Exception:
            features: list[dict[str, Any]] = []
            for rec in diag_records:
                geom = rec.get('geometry')
                if geom is None or getattr(geom, 'is_empty', True):
                    continue
                reason_key = str(rec.get('reason') or 'unknown')
                props = {k: v for k, v in rec.items() if k != 'geometry'}
                props['reason_key'] = reason_key
                props['status'] = 'accepted' if reason_key == 'kept' else 'rejected'
                props['reason'] = reason_text_map.get(reason_key, reason_key)
                props['value'] = _diag_value_text(rec)
                clean_props: dict[str, Any] = {}
                for k, v in props.items():
                    if isinstance(v, (np.floating, float)):
                        clean_props[k] = float(v)
                    elif isinstance(v, (np.integer, int)):
                        clean_props[k] = int(v)
                    elif isinstance(v, (bool, str)) or v is None:
                        clean_props[k] = v
                    else:
                        clean_props[k] = str(v)
                features.append({'type': 'Feature', 'geometry': mapping(geom), 'properties': clean_props})
            if features:
                with open(out_diag_geojson, 'w', encoding='utf-8') as f:
                    json.dump({'type': 'FeatureCollection', 'features': features}, f, ensure_ascii=False)
                diagnostic_geojson_path = out_diag_geojson

    return {
        'sr_tif_path': out_sr_tif,
        'boundary_shp_path': out_shp,
        'boundary_geojson_path': out_geojson,
        'diagnostic_geojson_path': diagnostic_geojson_path,
        'field_count': int(len(gdf)),
        'scale_factor': int(sf),
        'requested_scale_factor': int(requested_sf),
        'sr_cap_applied': bool(sf != requested_sf),
        'sam_enabled': bool(sam_used),
        'sam_message': sam_message,
        'sam_filter_stats': sam_filter_stats,
        'farmland_prior_pixels': int(np.count_nonzero(farmland_prior_mask)),
        'valid_pixels': int(np.count_nonzero(valid_mask)),
        'diagnostic_reason_counts': diagnostic_reason_counts,
        'regularization_preset': preset,
        'opening_iterations': int(opening_iter),
        'min_area_ratio': float(area_ratio),
        'max_area_ratio': float(sam_max_area_ratio),
        'compactness_min': float(compactness_thr),
        'elongation_max': float(elongation_thr),
        'rectangularity_min': float(rectangularity_thr),
        'edge_texture_factor': float(edge_texture_thr_factor),
        'veg_mask_percentile': float(veg_mask_percentile),
        'sam_veg_keep_ratio': float(sam_veg_keep_ratio),
        'veg_threshold_value': float(threshold),
        'scene_profile_source': str(scene_profile.get('source') or ''),
        'scene_profile': str(scene_profile.get('profile') or ''),
        'scene_profile_label': str(scene_profile.get('profile_label') or ''),
        'scene_profile_reason': str(scene_profile.get('reason') or ''),
        'scene_threshold_mode': str(scene_profile.get('threshold_mode') or ''),
        'scene_month_detected': scene_profile.get('month_detected'),
        'scene_mean_greenness': scene_profile.get('mean_greenness'),
        'auto_veg_mask_percentile': float(scene_profile.get('auto_veg_mask_percentile') or veg_mask_percentile),
        'auto_sam_veg_keep_ratio': float(scene_profile.get('auto_sam_veg_keep_ratio') or sam_veg_keep_ratio),
        # Backward compatible aliases for callers expecting legacy keys.
        'shp_path': out_shp,
        'geojson_path': out_geojson,
        'base_name': base_name,
    }



def process_sr_and_extract_vector(
    input_tif: str,
    output_dir: str,
    scale_factor: int = 4,
    regularization_preset: str = 'standard',
    opening_iterations: int = 3,
    min_area_ratio: float = 0.01,
    max_area_ratio: float = 0.30,
    compactness_min: float = 0.12,
    elongation_max: float = 8.0,
    rectangularity_min: float = 0.30,
    edge_texture_factor: float = 0.65,
    veg_mask_percentile: float | None = None,
    sam_veg_keep_ratio: float | None = None,
    output_format: str = 'shp',
) -> dict[str, Any]:
    """Dedicated vector extraction entry delegating to the migrated in-module implementation."""
    return _process_sr_and_extract_vector_impl(
        input_tif=input_tif,
        output_dir=output_dir,
        scale_factor=scale_factor,
        regularization_preset=regularization_preset,
        opening_iterations=opening_iterations,
        min_area_ratio=min_area_ratio,
        max_area_ratio=max_area_ratio,
        compactness_min=compactness_min,
        elongation_max=elongation_max,
        rectangularity_min=rectangularity_min,
        edge_texture_factor=edge_texture_factor,
        veg_mask_percentile=veg_mask_percentile,
        sam_veg_keep_ratio=sam_veg_keep_ratio,
        output_format=output_format,
    )
