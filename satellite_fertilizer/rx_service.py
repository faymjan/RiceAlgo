import hashlib
import json
import os
import sys
import threading
import time
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict

import numpy as np
import rasterio
import rasterio.features
import rasterio.mask
from pyproj import Geod
from rasterio.crs import CRS
from rasterio.transform import array_bounds
from rasterio.warp import Resampling, calculate_default_transform, reproject, transform_bounds, transform_geom
from shapely.geometry import shape as shp_shape

from processing import generate_nfoa_prescription
from agronomy_config import get_agronomy_config_snapshot, normalize_crop_type
from config import APP_LOGGER_NAMESPACE, PrescriptionError, KG_HA_TO_KG_MU, KG_MU_TO_KG_HA, M2_PER_MU
from crops import resolve_crop_runtime_context
from file_utils import preview_export_raster_bounded
from dji_prescription_contract import (
    CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
    DJI_IMPORT_MODE,
    PRESCRIPTION_MACHINE_RATE_SEMANTICS,
    build_dji_rx_package,
    safe_ascii_basename,
    sync_machine_sidecars,
    validate_machine_geotiff,
)
from dose_control import (
    DOSE_CONTROL_AUTO,
    apply_final_rate_mapping,
    resolve_dose_control_request,
)
from satellite_acquisition import Element84EarthSearchProvider, public_source_reference, safe_provider_detail

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from algorithm_runtime.bounded_raster import (  # noqa: E402
    MemoryExecutionContract,
    StreamingStatistics,
    gdal_warp_memory_mib,
    iter_windows,
    plan_window_shape,
)

DEFAULT_STAC_API_URL = 'https://earth-search.aws.element84.com/v1'
STAC_API_URL = os.environ.get('STAC_API_URL', DEFAULT_STAC_API_URL).strip() or DEFAULT_STAC_API_URL
COLLECTION_ID = os.environ.get('STAC_COLLECTION_ID', 'sentinel-2-l2a').strip() or 'sentinel-2-l2a'


def _get_stac_api_urls() -> list:
    """返回逗号分隔的多 STAC 来源列表（去空去重），至少回落到 Element84。"""
    urls: list = []
    for part in (STAC_API_URL or '').split(','):
        u = part.strip()
        if u and u not in urls:
            urls.append(u)
    return urls or [DEFAULT_STAC_API_URL]

# STAC 结果缓存：key = SHA256(aoi+日期+云量+作物+DAT)，value = fetch_and_clip_sentinel2_stac 返回值
# 命中时直接复用裁剪 TIFF，跳过网络下载。
_stac_cache: dict[str, dict] = {}
_stac_cache_lock = threading.Lock()

DEFAULT_FERTILIZER_N_PERCENT = {
    'urea': 46.0,
    'ammonium_sulfate': 21.0,
    'mono_ammonium_phosphate': 11.0,
}

logger = logging.getLogger(APP_LOGGER_NAMESPACE).getChild('rx_service')
_MAX_EXACT_MACHINE_EXECUTION_LEVELS = 256
_RADIOMETRY_PRESENT_TAG = 'RICE_RADIOMETRY_METADATA_PRESENT'
_SATELLITE_PROVIDER = Element84EarthSearchProvider()


def _asset_radiometry(asset: Any) -> dict[str, float | str] | None:
    """Return one STAC asset's raw-to-physical transform, if declared."""

    extra_fields = dict(getattr(asset, 'extra_fields', {}) or {})
    raster_bands = extra_fields.get('raster:bands')
    if not isinstance(raster_bands, list) or not raster_bands or not isinstance(raster_bands[0], dict):
        return None
    band = raster_bands[0]
    if 'scale' not in band and 'offset' not in band:
        return None
    scale = float(band.get('scale', 1.0))
    offset = float(band.get('offset', 0.0))
    if not np.isfinite(scale) or not np.isfinite(offset):
        raise PrescriptionError('RADIOMETRY_METADATA_INVALID', 'STAC raster:bands scale/offset 必须为有限数值。')
    return {'scale': scale, 'offset': offset, 'source': 'stac:raster:bands'}


def _materialize_scene_assets(item: Any, asset_keys: list[str]) -> dict[str, dict[str, Any]]:
    """Resolve remote STAC assets once, then expose only verified local files to GDAL.

    The caller still owns STAC ranking and all scientific processing.  This is
    intentionally an acquisition-only boundary.
    """
    acquired_at = ''
    item_dt = getattr(item, 'datetime', None)
    if item_dt is not None:
        try:
            acquired_at = item_dt.isoformat()
        except Exception:
            acquired_at = str(item_dt)
    provenance: dict[str, dict[str, Any]] = {}
    for asset_key in dict.fromkeys(asset_keys):
        asset = item.assets.get(asset_key)
        if asset is None:
            continue
        original_href = str(getattr(asset, 'href', '') or '')
        if not original_href:
            raise PrescriptionError('SATELLITE_ASSET_UNAVAILABLE', '卫星影像资源当前不可访问。')
        manifest = _SATELLITE_PROVIDER.materialize_asset(
            scene_id=str(getattr(item, 'id', '')),
            asset_id=str(asset_key),
            href=original_href,
            acquired_at=acquired_at,
            metadata=dict(getattr(asset, 'extra_fields', {}) or {}),
        )
        asset.href = str(manifest['local_path'])
        provenance[str(asset_key)] = {
            'provider': _SATELLITE_PROVIDER.provider_id,
            'asset_id': str(asset_key),
            'source_reference': public_source_reference(original_href),
            'checksum_sha256': manifest.get('checksum_sha256'),
            'etag': manifest.get('etag'),
            'cached_at': manifest.get('cached_at'),
            'source_mode': manifest.get('source_mode'),
            'raster': manifest.get('raster') or {},
        }
    return provenance


def _write_dataset_radiometry(path: str, band_names: list[str], radiometry: dict[str, dict | None]) -> None:
    """Persist per-band transforms on the merged raw-DN algorithm input."""

    if not any(radiometry.get(name) is not None for name in band_names):
        return
    with rasterio.open(path, 'r+') as dst:
        scales = list(dst.scales)
        offsets = list(dst.offsets)
        for index, band_name in enumerate(band_names, start=1):
            transform = radiometry.get(band_name)
            if transform is None:
                continue
            scales[index - 1] = float(transform.get('scale', 1.0))
            offsets[index - 1] = float(transform.get('offset', 0.0))
            dst.update_tags(
                index,
                **{
                    _RADIOMETRY_PRESENT_TAG: 'YES',
                    'RICE_RADIOMETRY_SOURCE': str(transform.get('source') or 'unknown'),
                },
            )
        dst.scales = tuple(scales)
        dst.offsets = tuple(offsets)


def _dataset_band_radiometry(dataset: Any, mapping: dict) -> dict[str, dict[str, float | str]]:
    """Probe raw-read dataset transforms without guessing missing metadata."""

    resolved: dict[str, dict[str, float | str]] = {}
    for band_name in ('red', 'rededge', 'nir'):
        index = int(mapping[band_name])
        scale = float(dataset.scales[index - 1])
        offset = float(dataset.offsets[index - 1])
        explicit = str(dataset.tags(index).get(_RADIOMETRY_PRESENT_TAG, '')).strip().upper() == 'YES'
        if explicit or scale != 1.0 or offset != 0.0:
            resolved[band_name] = {
                'scale': scale,
                'offset': offset,
                'source': 'dataset_band_metadata',
            }
    return resolved


def _array_mean_windowed(
    values: np.ndarray,
    *,
    valid_mask: np.ndarray | None,
    nodata_value: float,
    contract: MemoryExecutionContract,
) -> float:
    """Compute a finite mean without materializing a raster-sized boolean selection."""

    rows, cols = values.shape
    plan = plan_window_shape(cols, rows, contract)
    stats = StreamingStatistics()
    for window in iter_windows(cols, rows, plan):
        row_slice = slice(int(window.row_off), int(window.row_off + window.height))
        col_slice = slice(int(window.col_off), int(window.col_off + window.width))
        block = values[row_slice, col_slice]
        block_valid = np.isfinite(block) & (block != np.float32(nodata_value))
        if valid_mask is not None:
            block_valid &= valid_mask[row_slice, col_slice]
        stats.update(block, valid_mask=block_valid)
    return float(stats.mean) if stats.count else float('nan')


def _raster_mean_windowed(path: str, *, nodata_value: float, contract: MemoryExecutionContract) -> float:
    """Verify the final artifact through bounded window reads."""

    stats = StreamingStatistics()
    with rasterio.open(path) as src:
        plan = plan_window_shape(src.width, src.height, contract)
        for window in iter_windows(src.width, src.height, plan):
            block = src.read(1, window=window, out_dtype='float32')
            stats.update(block, valid_mask=np.isfinite(block) & (block != np.float32(nodata_value)))
    return float(stats.mean) if stats.count else float('nan')


def _raster_execution_summary_windowed(
    path: str,
    *,
    nodata_value: float,
    contract: MemoryExecutionContract,
) -> dict[str, Any]:
    """Summarize the final quantized machine raster with bounded window reads."""

    stats = StreamingStatistics()
    execution_values: set[float] = set()
    with rasterio.open(path) as src:
        plan = plan_window_shape(src.width, src.height, contract)
        for window in iter_windows(src.width, src.height, plan):
            block = src.read(1, window=window, out_dtype='float32')
            valid = np.isfinite(block) & (block != np.float32(nodata_value))
            stats.update(block, valid_mask=valid)
            if np.any(valid):
                execution_values.update(float(value) for value in np.unique(block[valid]))
                if len(execution_values) > _MAX_EXACT_MACHINE_EXECUTION_LEVELS:
                    raise RuntimeError(
                        'final machine raster exceeds the bounded exact execution-level contract'
                    )
    if not stats.count:
        return {'valid_count': 0, 'min': None, 'mean': None, 'max': None, 'levels_kg_per_mu': []}
    summary = stats.as_dict()
    return {
        'valid_count': int(stats.count),
        'min': float(summary['min']),
        'mean': float(summary['mean']),
        'max': float(summary['max']),
        'levels_kg_per_mu': sorted(execution_values),
    }


def _stac_network_error(exc: Exception) -> PrescriptionError:
    return PrescriptionError(
        'SATELLITE_DATA_SOURCE_UNAVAILABLE',
        '卫星数据服务暂时不可用，处方计算尚未开始。已有缓存影像仍可正常使用。',
        detail=safe_provider_detail(exc),
    )


def utm_epsg_for_lon_lat(lon: float, lat: float) -> tuple[int, int]:
    zone = int(np.floor((float(lon) + 180.0) / 6.0) + 1)
    zone = max(1, min(60, zone))
    epsg = (32600 if float(lat) >= 0.0 else 32700) + zone
    return zone, epsg


def _aoi_spatial_metadata(pure_geom_dict: dict) -> dict[str, Any]:
    geom = shp_shape(pure_geom_dict)
    west, south, east, north = [float(x) for x in geom.bounds]
    center_lon = (west + east) * 0.5
    center_lat = (south + north) * 0.5
    zone, epsg = utm_epsg_for_lon_lat(center_lon, center_lat)
    return {
        'crs': 'EPSG:4326',
        'bounds': {'west': west, 'south': south, 'east': east, 'north': north},
        'center': {'lon': center_lon, 'lat': center_lat},
        'expected_utm_zone': zone,
        'expected_utm_epsg': epsg,
    }


def _is_url_path(path: str) -> bool:
    return str(path or '').startswith(('http://', 'https://', 's3://', 'vsis3://', '/vsis3/'))


def _dataset_spatial_metadata(src, path_label: str) -> dict[str, Any]:
    crs = CRS.from_user_input(src.crs) if src.crs else None
    epsg = int(crs.to_epsg()) if crs and crs.to_epsg() else None
    bounds_native = src.bounds
    if crs:
        west, south, east, north = transform_bounds(crs, CRS.from_epsg(4326), *bounds_native, densify_pts=21)
    else:
        west, south, east, north = (
            float(bounds_native.left),
            float(bounds_native.bottom),
            float(bounds_native.right),
            float(bounds_native.top),
        )
    center_lon = (float(west) + float(east)) * 0.5
    center_lat = (float(south) + float(north)) * 0.5
    try:
        res_x, res_y = src.res
    except Exception:
        res_x, res_y = (None, None)
    return {
        'path': path_label,
        'crs': str(crs) if crs else '',
        'epsg': epsg,
        'width': int(src.width),
        'height': int(src.height),
        'count': int(src.count),
        'resolution': {
            'x': float(res_x) if res_x is not None else None,
            'y': float(res_y) if res_y is not None else None,
        },
        'bounds_native': {
            'left': float(bounds_native.left),
            'bottom': float(bounds_native.bottom),
            'right': float(bounds_native.right),
            'top': float(bounds_native.top),
        },
        'bounds_wgs84': {
            'west': float(west),
            'south': float(south),
            'east': float(east),
            'north': float(north),
        },
        'center_wgs84': {'lon': center_lon, 'lat': center_lat},
    }


def _geotiff_spatial_metadata(tif_path: str) -> dict[str, Any]:
    raw_path = str(tif_path or '')
    path = raw_path if _is_url_path(raw_path) else os.path.realpath(os.path.abspath(raw_path))
    with rasterio.open(path) as src:
        return _dataset_spatial_metadata(src, path)


def _log_raster_metadata(*, task_id: str, scene_id: str, label: str, path: str) -> dict[str, Any]:
    try:
        meta = _geotiff_spatial_metadata(path)
    except Exception as exc:
        meta = {'path': str(path or ''), 'error': str(exc)}
        logger.warning(
            'RASTER_META_FAILED task_id=%s scene_id=%s label=%s path=%s err=%s',
            task_id,
            scene_id,
            label,
            path,
            exc,
        )
        return meta
    logger.info(
        'RASTER_META task_id=%s scene_id=%s label=%s path=%s crs=%s epsg=%s bounds=%s center=%s size=%sx%s res=%s bands=%s',
        task_id,
        scene_id,
        label,
        meta.get('path'),
        meta.get('crs'),
        meta.get('epsg'),
        meta.get('bounds_wgs84'),
        meta.get('center_wgs84'),
        meta.get('width'),
        meta.get('height'),
        meta.get('resolution'),
        meta.get('count'),
    )
    return meta


def _assert_not_known_wrong_output(meta: dict[str, Any], aoi_meta: dict[str, Any], *, label: str) -> None:
    epsg = meta.get('epsg')
    center = meta.get('center_wgs84') or {}
    lon = float(center.get('lon') or 0.0)
    lat = float(center.get('lat') or 0.0)
    expected_epsg = int((aoi_meta or {}).get('expected_utm_epsg') or 0)
    aoi_center = (aoi_meta or {}).get('center') or {}
    aoi_lon = float(aoi_center.get('lon') or 0.0)
    aoi_lat = float(aoi_center.get('lat') or 0.0)
    output_is_known_wrong_point = abs(lon - 120.473935) <= 0.05 and abs(lat - 31.645096) <= 0.05
    aoi_is_near_output = abs(lon - aoi_lon) <= 0.05 and abs(lat - aoi_lat) <= 0.05
    if epsg == 32651 and expected_epsg and expected_epsg != 32651:
        raise PrescriptionError(
            'STAC_OUTPUT_UTM_MISMATCH',
            f'{label} 输出 UTM 分区错误：AOI 应为 EPSG:{expected_epsg}，实际为 EPSG:32651。',
            detail=json.dumps({'aoi': aoi_meta, 'tif': meta}, ensure_ascii=False),
        )
    if output_is_known_wrong_point and not aoi_is_near_output:
        raise PrescriptionError(
            'STAC_OUTPUT_SPATIAL_MISMATCH',
            f'{label} 输出中心接近已知旧错图位置 120.47E,31.64N，但本次 AOI 不在该区域，已阻止下载。',
            detail=json.dumps({'aoi': aoi_meta, 'tif': meta}, ensure_ascii=False),
        )


def _squeeze_band_values(arr: Any) -> np.ndarray:
    vals = np.asarray(arr, dtype=np.float32)
    if vals.ndim == 3:
        vals = vals[0]
    return vals


def _field_mask_from_values(values: Any) -> np.ndarray:
    vals = _squeeze_band_values(values)
    return np.isfinite(vals)


def _is_non_rectangular_geometry(geom: Any) -> bool:
    try:
        env_area = float(geom.envelope.area)
        geom_area = float(geom.area)
        if env_area <= 0.0:
            return False
        return (geom_area / env_area) < 0.999
    except Exception:
        return False


def _geometry_fill_metrics(geom: Any) -> dict[str, float]:
    try:
        polygon_area = float(geom.area)
        bbox_area = float(geom.envelope.area)
        fill_ratio = float(polygon_area / bbox_area) if bbox_area > 0.0 else 1.0
        return {
            'polygon_area': polygon_area,
            'bbox_area': bbox_area,
            'polygon_bbox_fill_ratio': fill_ratio,
        }
    except Exception:
        return {
            'polygon_area': 0.0,
            'bbox_area': 0.0,
            'polygon_bbox_fill_ratio': 1.0,
        }


def _aoi_mask_from_dataarray(
    raster_arr: Any,
    aoi_geometry_wgs84: dict,
    *,
    task_id: str = '-',
    scene_id: str = '-',
    label: str = 'raster',
    require_non_rectangular_outside: bool = True,
) -> tuple[np.ndarray, dict[str, Any]]:
    values_2d = _squeeze_band_values(raster_arr.values)
    out_shape = tuple(int(x) for x in values_2d.shape)
    raster_transform = raster_arr.rio.transform()
    raster_crs = raster_arr.rio.crs or CRS.from_epsg(4326)
    raster_crs_obj = CRS.from_user_input(raster_crs)
    aoi_in_raster_crs = transform_geom(CRS.from_epsg(4326), raster_crs_obj, aoi_geometry_wgs84)
    aoi_geom_in_raster_crs = shp_shape(aoi_in_raster_crs)
    aoi_mask = rasterio.features.geometry_mask(
        [aoi_in_raster_crs],
        out_shape=out_shape,
        transform=raster_transform,
        invert=True,
        all_touched=False,
    )
    bounding_count = int(values_2d.size)
    field_count = int(np.count_nonzero(aoi_mask))
    outside_count = int(bounding_count - field_count)
    non_rectangular = _is_non_rectangular_geometry(aoi_geom_in_raster_crs)
    fill_metrics = _geometry_fill_metrics(aoi_geom_in_raster_crs)
    fill_ratio = float(fill_metrics.get('polygon_bbox_fill_ratio', 1.0))
    if field_count > bounding_count:
        raise PrescriptionError(
            'AOI_MASK_INVALID',
            'AOI 栅格掩膜像元数不能大于裁剪矩形总像元数。',
            detail=json.dumps({'field': field_count, 'bounding': bounding_count}, ensure_ascii=False),
        )
    suspicious_zero_outside = (
        require_non_rectangular_outside
        and non_rectangular
        and outside_count <= 0
        and bounding_count >= 100
        and fill_ratio <= 0.92
    )
    zero_outside_warning = (
        require_non_rectangular_outside
        and non_rectangular
        and outside_count <= 0
        and not suspicious_zero_outside
    )
    if suspicious_zero_outside:
        raise PrescriptionError(
            'AOI_MASK_INVALID',
            '当前 AOI 为非矩形 polygon，但栅格化后 AOI 外像元为 0，云影统计不能使用矩形栅格作为田块掩膜。',
            detail=json.dumps(
                {
                    'shape': out_shape,
                    'transform': repr(raster_transform),
                    'aoi_bounds': tuple(float(x) for x in aoi_geom_in_raster_crs.bounds),
                    'bounding': bounding_count,
                    'field': field_count,
                    'outside': outside_count,
                    **fill_metrics,
                },
                ensure_ascii=False,
            ),
        )
    if zero_outside_warning:
        logger.warning(
            'STAC AOI raster mask zero outside warning task_id=%s scene_id=%s label=%s shape=%s bounding=%s field=%s outside=%s polygon_area=%.6f bbox_area=%.6f fill_ratio=%.4f',
            task_id,
            scene_id,
            label,
            out_shape,
            bounding_count,
            field_count,
            outside_count,
            float(fill_metrics.get('polygon_area', 0.0)),
            float(fill_metrics.get('bbox_area', 0.0)),
            fill_ratio,
        )
    meta = {
        'shape': out_shape,
        'transform': repr(raster_transform),
        'crs': str(raster_crs_obj),
        'aoi_geometry': aoi_in_raster_crs,
        'aoi_bounds': tuple(float(x) for x in aoi_geom_in_raster_crs.bounds),
        'bounding_pixel_count': bounding_count,
        'field_pixel_count': field_count,
        'outside_pixel_count': outside_count,
        'non_rectangular_polygon': bool(non_rectangular),
        'mask_method': 'rasterio.features.geometry_mask(invert=True, all_touched=False)',
        **fill_metrics,
    }
    logger.info(
        'STAC AOI raster mask task_id=%s scene_id=%s label=%s method=%s shape=%s transform=%s aoi_geometry=%s aoi_bounds=%s bounding=%s field=%s outside=%s non_rectangular=%s polygon_area=%.6f bbox_area=%.6f fill_ratio=%.4f',
        task_id,
        scene_id,
        label,
        meta['mask_method'],
        out_shape,
        repr(raster_transform),
        json.dumps(aoi_in_raster_crs, ensure_ascii=False),
        meta['aoi_bounds'],
        bounding_count,
        field_count,
        outside_count,
        bool(non_rectangular),
        float(fill_metrics.get('polygon_area', 0.0)),
        float(fill_metrics.get('bbox_area', 0.0)),
        fill_ratio,
    )
    return aoi_mask, meta


def _apply_boolean_mask_to_dataarray(arr: Any, invalid_mask: np.ndarray, *, fill_value: float = np.nan):
    vals = np.asarray(arr.values, dtype=np.float32)
    if vals.ndim == 3:
        vals[:, invalid_mask] = fill_value
    else:
        vals[invalid_mask] = fill_value
    return arr.copy(data=vals)


def compute_scl_field_cloud_stats(
    scl_values: Any,
    field_mask: np.ndarray,
    *,
    bounding_raster_pixel_count: int | None = None,
    scl_asset_key: str = '',
) -> dict[str, Any]:
    scl_arr = _squeeze_band_values(scl_values)
    field_mask_bool = np.asarray(field_mask, dtype=bool)
    if scl_arr.shape != field_mask_bool.shape:
        raise PrescriptionError(
            'SCL_SHAPE_MISMATCH',
            f'SCL 与 AOI field mask 尺寸不一致: scl={scl_arr.shape}, field={field_mask_bool.shape}',
        )

    bounding_count = int(bounding_raster_pixel_count if bounding_raster_pixel_count is not None else scl_arr.size)
    field_count = int(np.count_nonzero(field_mask_bool))
    outside_count = max(0, bounding_count - field_count)

    scl_i16 = np.nan_to_num(scl_arr, nan=-9999.0).astype(np.int16)
    shadow_mask = scl_i16 == 3
    medium_cloud_mask = scl_i16 == 8
    high_cloud_mask = scl_i16 == 9
    cirrus_mask = scl_i16 == 10
    snow_mask = scl_i16 == 11
    cloud_mask = medium_cloud_mask | high_cloud_mask
    cloud_shadow_mask = shadow_mask | medium_cloud_mask | high_cloud_mask | cirrus_mask
    invalid_scl = cloud_shadow_mask | snow_mask

    cloud_shadow_field = field_mask_bool & cloud_shadow_mask
    valid_non_cloud = field_mask_bool & ~cloud_shadow_mask
    invalid_field = field_mask_bool & invalid_scl

    cloud_shadow_px = int(np.count_nonzero(cloud_shadow_field))
    valid_non_cloud_px = int(np.count_nonzero(valid_non_cloud))
    invalid_px = int(np.count_nonzero(invalid_field))

    def _ratio(px: int) -> float:
        return float(px / field_count) if field_count > 0 else 0.0

    old_bounding_ratio = float(cloud_shadow_px / bounding_count) if bounding_count > 0 else 0.0
    return {
        'enabled': True,
        'bounding_raster_pixel_count': bounding_count,
        'field_pixel_count': field_count,
        'outside_aoi_pixel_count': outside_count,
        'cloud_shadow_pixel_count': cloud_shadow_px,
        'valid_non_cloud_pixel_count': valid_non_cloud_px,
        'field_cloud_ratio': round(_ratio(cloud_shadow_px), 6),
        'valid_non_cloud_ratio': round(_ratio(valid_non_cloud_px), 6),
        'old_bounding_cloud_ratio': round(old_bounding_ratio, 6),
        'masked_pixels': invalid_px,
        'total_pixels': field_count,
        'masked_ratio': round(_ratio(invalid_px), 6),
        'scl_asset_key': str(scl_asset_key or ''),
        'cloud_pixels': int(np.count_nonzero(field_mask_bool & cloud_mask)),
        'shadow_pixels': int(np.count_nonzero(field_mask_bool & shadow_mask)),
        'medium_cloud_pixels': int(np.count_nonzero(field_mask_bool & medium_cloud_mask)),
        'high_cloud_pixels': int(np.count_nonzero(field_mask_bool & high_cloud_mask)),
        'cirrus_pixels': int(np.count_nonzero(field_mask_bool & cirrus_mask)),
        'snow_pixels': int(np.count_nonzero(field_mask_bool & snow_mask)),
        'cloud_ratio': round(_ratio(int(np.count_nonzero(field_mask_bool & cloud_mask))), 6),
        'shadow_ratio': round(_ratio(int(np.count_nonzero(field_mask_bool & shadow_mask))), 6),
        'medium_cloud_ratio': round(_ratio(int(np.count_nonzero(field_mask_bool & medium_cloud_mask))), 6),
        'high_cloud_ratio': round(_ratio(int(np.count_nonzero(field_mask_bool & high_cloud_mask))), 6),
        'cirrus_ratio': round(_ratio(int(np.count_nonzero(field_mask_bool & cirrus_mask))), 6),
        'snow_ratio': round(_ratio(int(np.count_nonzero(field_mask_bool & snow_mask))), 6),
        'quality_valid_ratio': round(_ratio(valid_non_cloud_px), 6),
        'scl_class_counts': {
            '3': int(np.count_nonzero(field_mask_bool & shadow_mask)),
            '8': int(np.count_nonzero(field_mask_bool & medium_cloud_mask)),
            '9': int(np.count_nonzero(field_mask_bool & high_cloud_mask)),
            '10': int(np.count_nonzero(field_mask_bool & cirrus_mask)),
            '11': int(np.count_nonzero(field_mask_bool & snow_mask)),
        },
        'legend': {
            '3': '云影',
            '8': '中概率云',
            '9': '高概率云',
            '10': '卷云',
            'outside_aoi': 'AOI外 NoData',
            'valid': '有效像元',
        },
        'cloud_shadow_mask': cloud_shadow_mask,
        'invalid_mask': invalid_scl,
        'field_mask': field_mask_bool,
    }
def validate_geotiff_matches_aoi(
    tif_path: str,
    pure_geom_dict: dict,
    *,
    label: str = 'geotiff',
) -> dict[str, Any]:
    aoi_meta = _aoi_spatial_metadata(pure_geom_dict)
    tif_meta = _geotiff_spatial_metadata(tif_path)
    _assert_not_known_wrong_output(tif_meta, aoi_meta, label=label)
    aoi_bounds = aoi_meta['bounds']
    tif_bounds = tif_meta['bounds_wgs84']
    intersects = not (
        tif_bounds['east'] < aoi_bounds['west']
        or tif_bounds['west'] > aoi_bounds['east']
        or tif_bounds['north'] < aoi_bounds['south']
        or tif_bounds['south'] > aoi_bounds['north']
    )
    if not intersects:
        raise PrescriptionError(
            'STAC_OUTPUT_SPATIAL_MISMATCH',
            f'{label} 输出范围与本次 AOI 不相交，已阻止下载，避免返回旧影像。',
            detail=json.dumps({'aoi': aoi_meta, 'tif': tif_meta}, ensure_ascii=False),
        )

    lon_span = max(1e-9, float(aoi_bounds['east']) - float(aoi_bounds['west']))
    lat_span = max(1e-9, float(aoi_bounds['north']) - float(aoi_bounds['south']))
    tolerance_lon = max(0.05, lon_span * 2.5)
    tolerance_lat = max(0.05, lat_span * 2.5)
    center = tif_meta['center_wgs84']
    aoi_center = aoi_meta['center']
    center_near = (
        abs(float(center['lon']) - float(aoi_center['lon'])) <= tolerance_lon
        and abs(float(center['lat']) - float(aoi_center['lat'])) <= tolerance_lat
    )
    if not center_near:
        raise PrescriptionError(
            'STAC_OUTPUT_SPATIAL_MISMATCH',
            f'{label} 输出中心点偏离本次 AOI，已阻止下载，避免返回旧影像。',
            detail=json.dumps({'aoi': aoi_meta, 'tif': tif_meta}, ensure_ascii=False),
        )

    epsg = tif_meta.get('epsg')
    if isinstance(epsg, int) and (32601 <= epsg <= 32660 or 32701 <= epsg <= 32760):
        expected_epsg = int(aoi_meta['expected_utm_epsg'])
        if epsg != expected_epsg:
            raise PrescriptionError(
                'STAC_OUTPUT_UTM_MISMATCH',
                f'{label} 输出 UTM 分区错误：AOI 应为 EPSG:{expected_epsg}，实际为 EPSG:{epsg}。',
                detail=json.dumps({'aoi': aoi_meta, 'tif': tif_meta}, ensure_ascii=False),
            )

    return {'aoi': aoi_meta, 'tif': tif_meta}


def _storage_backend() -> str:
    backend = str(os.environ.get('RX_STORAGE_BACKEND', 'local') or 'local').strip().lower()
    return backend if backend in ('local', 's3') else 'local'


def _bool_env(name: str, default: bool) -> bool:
    raw = str(os.environ.get(name, '1' if default else '0') or '').strip().lower()
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    return bool(default)


def _s3_client():
    try:
        import boto3  # type: ignore
    except Exception as e:  # pragma: no cover
        raise RuntimeError('S3 backend requires boto3. Please install boto3 first.') from e

    kwargs: dict[str, Any] = {}
    endpoint = str(os.environ.get('RX_S3_ENDPOINT', '') or '').strip()
    if endpoint:
        kwargs['endpoint_url'] = endpoint

    access_key = str(os.environ.get('RX_S3_ACCESS_KEY_ID', '') or '').strip()
    secret_key = str(os.environ.get('RX_S3_SECRET_ACCESS_KEY', '') or '').strip()
    if access_key and secret_key:
        kwargs['aws_access_key_id'] = access_key
        kwargs['aws_secret_access_key'] = secret_key

    region = str(os.environ.get('RX_S3_REGION', '') or '').strip()
    if region:
        kwargs['region_name'] = region
    return boto3.client('s3', **kwargs)


def _build_object_key(local_path: str, *, prefix: str = '') -> str:
    name = Path(local_path).name
    date_prefix = datetime.now(UTC).strftime('%Y/%m/%d')
    head = prefix.strip('/').strip()
    if head:
        return f'{head}/{date_prefix}/{name}'
    return f'rx/{date_prefix}/{name}'


def publish_outputs(paths: dict[str, str | None]) -> dict[str, Any]:
    backend = _storage_backend()
    cleanup_local = _bool_env('RX_STORAGE_CLEANUP_LOCAL_AFTER_UPLOAD', False)
    outputs: dict[str, Any] = {
        'backend': backend,
        'cleanup_local': bool(cleanup_local),
        'urls': {},
    }

    existing_paths = {
        k: str(v)
        for k, v in (paths or {}).items()
        if v and os.path.isfile(str(v))
    }
    if not existing_paths:
        return outputs

    if backend == 'local':
        return outputs

    bucket = str(os.environ.get('RX_S3_BUCKET', '') or '').strip()
    if not bucket:
        raise RuntimeError('RX_S3_BUCKET is required when RX_STORAGE_BACKEND=s3.')

    prefix = str(os.environ.get('RX_S3_KEY_PREFIX', 'rx') or 'rx')
    expires = int(float(os.environ.get('RX_S3_SIGNED_URL_EXPIRES_SEC', '3600') or '3600'))
    expires = max(60, expires)

    client = _s3_client()
    for key, local_path in existing_paths.items():
        object_key = _build_object_key(local_path, prefix=prefix)
        content_type = 'application/octet-stream'
        suffix = Path(local_path).suffix.lower()
        if suffix == '.zip':
            content_type = 'application/zip'
        elif suffix in ('.tif', '.tiff'):
            content_type = 'image/tiff'

        client.upload_file(
            local_path,
            bucket,
            object_key,
            ExtraArgs={'ContentType': content_type},
        )
        signed_url = client.generate_presigned_url(
            ClientMethod='get_object',
            Params={'Bucket': bucket, 'Key': object_key},
            ExpiresIn=expires,
        )
        outputs['urls'][f'{key}_url'] = signed_url

        if cleanup_local:
            try:
                os.remove(local_path)
            except Exception:
                pass
    return outputs


def _resolve_pixel_limit_guard() -> dict[str, int | str]:
    raw_limit = str(os.environ.get('RX_MAX_PIXELS', '20000000')).strip()
    try:
        max_pixels = int(float(raw_limit))
    except Exception:
        max_pixels = 20_000_000
    max_pixels = max(1, max_pixels)

    strategy = str(os.environ.get('RX_PIXEL_LIMIT_STRATEGY', 'warn')).strip().lower()
    if strategy not in ('warn', 'error', 'ignore'):
        strategy = 'warn'
    return {'max_pixels': max_pixels, 'strategy': strategy}


def _resolve_scene_policy(crop_type: str, dat: int, agronomy_snapshot: dict | None = None) -> dict[str, Any]:
    ctx = resolve_crop_runtime_context(dat=max(0, int(dat)), crop_type=normalize_crop_type(crop_type), agronomy_snapshot=agronomy_snapshot)
    policy = dict((ctx.get('crop_algo_cfg') or {}).get('scene_policy') or {})
    segments = list(policy.pop('stage_segments', []) or [])
    dat_safe = max(0, int(dat))
    for item in segments:
        seg = dict(item or {})
        try:
            dmin = int(seg.get('dat_min', 0))
            dmax = int(seg.get('dat_max', 10_000))
        except Exception:
            continue
        if dmin <= dat_safe < dmax:
            merged = dict(policy)
            merged.update(seg)
            merged['segment'] = {'dat_min': int(dmin), 'dat_max': int(dmax)}
            return merged
    return dict(policy)


def _extract_quality_metrics(quality_decision: dict | None) -> dict[str, float | int | None | bool]:
    decision = dict(quality_decision or {})
    field_cloud_mask = dict(decision.get('field_cloud_mask') or {}) if isinstance(decision.get('field_cloud_mask'), dict) else {}

    def _as_float(v: Any) -> float | None:
        try:
            fv = float(v)
            return fv if np.isfinite(fv) else None
        except Exception:
            return None

    cloud_ratio = _as_float(field_cloud_mask.get('cloud_ratio'))
    shadow_ratio = _as_float(field_cloud_mask.get('shadow_ratio'))
    cirrus_ratio = _as_float(field_cloud_mask.get('cirrus_ratio'))
    snow_ratio = _as_float(field_cloud_mask.get('snow_ratio'))
    masked_ratio = _as_float(field_cloud_mask.get('masked_ratio'))
    quality_valid_ratio = _as_float(field_cloud_mask.get('quality_valid_ratio'))
    scene_cloud_cover = _as_float(decision.get('scene_cloud_cover'))

    return {
        'scl_enabled': bool(field_cloud_mask.get('enabled', False)),
        'cloud_ratio': cloud_ratio,
        'shadow_ratio': shadow_ratio,
        'cirrus_ratio': cirrus_ratio,
        'snow_ratio': snow_ratio,
        'masked_ratio': masked_ratio,
        'quality_valid_ratio': quality_valid_ratio,
        'total_pixels': int(field_cloud_mask.get('total_pixels') or 0),
        'scene_cloud_cover': scene_cloud_cover,
    }


def _parse_ymd(date_text: str, fallback: datetime | None = None) -> datetime:
    text = str(date_text or '').strip()
    for fmt in ('%Y-%m-%d', '%Y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(text, fmt)
        except Exception:
            continue
    if fallback is not None:
        return fallback
    return datetime.now(UTC).replace(tzinfo=None)


def _item_datetime(item) -> datetime | None:
    try:
        if item.datetime:
            return item.datetime.replace(tzinfo=None)
    except Exception:
        pass
    return None


def _has_required_rx_assets(item) -> bool:
    keys = set(getattr(item, 'assets', {}).keys())
    has_nir = 'nir' in keys or 'B08' in keys
    has_red = 'red' in keys or 'B04' in keys
    if not (has_nir and has_red):
        return False
    return any(k in keys for k in ('rededge1', 'rededge', 'B05'))


def _collect_candidates(aoi_geom, time_range: str, cloud_limit: int) -> list:
    """多 STAC 来源检索合并，按 tile@日期去重（保留首个来源 Element84 的 item）。"""
    try:
        from pystac_client import Client
    except Exception as e:
        raise PrescriptionError('STAC_DEPENDENCY_MISSING', 'STAC dependencies are not installed.') from e
    merged = {}
    for url in _get_stac_api_urls():
        try:
            catalog = Client.open(url, timeout=(min(30, int(os.getenv("SATELLITE_CONNECT_TIMEOUT_SEC", "15"))), min(120, int(os.getenv("SATELLITE_SEARCH_TIMEOUT_SEC", "30")))))
            search = catalog.search(
                collections=[COLLECTION_ID],
                bbox=aoi_geom.bounds,
                datetime=time_range,
                query={'eo:cloud_cover': {'lte': cloud_limit}},
            )
            for it in search.items():
                if not _has_required_rx_assets(it):
                    continue
                key = _scene_dedup_key(it)
                if key and key not in merged:
                    merged[key] = it
        except Exception as e:
            logger.warning('STAC source %s failed (%s), skip', url, e.__class__.__name__)
    return list(merged.values())


def _scene_dedup_key(item) -> str:
    import re
    sid = str(getattr(item, 'id', ''))
    m = re.search(r'[0-9]{2}[A-Z]{3}', sid)
    tile = m.group(0) if m else sid
    dt = getattr(item, 'datetime', None)
    day = dt.date().isoformat() if dt is not None else ''
    return f'{tile}@{day}'


def _rank_candidate_items(items: list, target_dt: datetime, limit: int = 5) -> list:
    def _score(it) -> tuple[float, float]:
        cloud = float((it.properties or {}).get('eo:cloud_cover', 100.0) or 100.0)
        shot = _item_datetime(it)
        age_days = 365.0 if shot is None else float(abs((target_dt.date() - shot.date()).days))
        band_bonus = 8.0 if _has_required_rx_assets(it) else -80.0
        # Higher is better: reward recency and low cloud, hard-penalize missing required bands.
        final = 100.0 - (cloud * 1.2) - (age_days * 1.7) + band_bonus
        timestamp = 0.0 if shot is None else shot.timestamp()
        return final, timestamp

    ranked = sorted(items, key=lambda it: _score(it), reverse=True)
    return ranked[: max(1, int(limit))]


def get_pure_geometry(geojson_dict: dict) -> dict:
    """万能扒皮器：无论前端传什么套娃，只提取纯净 Polygon/MultiPolygon。"""
    if not isinstance(geojson_dict, dict):
        raise PrescriptionError('AOI_GEOJSON_INVALID', 'AOI 必须是合法的 GeoJSON 对象。')

    geom_data: Any = geojson_dict
    if geom_data.get('type') == 'FeatureCollection':
        features = geom_data.get('features')
        if not isinstance(features, list) or len(features) == 0:
            raise PrescriptionError('AOI_FEATURE_COLLECTION_EMPTY', 'AOI FeatureCollection 为空，请先在地图上框选地块。')
        first_feature = features[0]
        if not isinstance(first_feature, dict):
            raise PrescriptionError('AOI_FEATURE_INVALID', 'AOI FeatureCollection 首要素格式非法。')
        geom_data = first_feature.get('geometry')
    elif geom_data.get('type') == 'Feature':
        geom_data = geom_data.get('geometry')
    elif 'geometry' in geom_data:
        geom_data = geom_data.get('geometry')

    if not isinstance(geom_data, dict):
        raise PrescriptionError('AOI_GEOMETRY_MISSING', 'AOI 缺少 geometry 几何信息。')

    if geom_data.get('type') not in ('Polygon', 'MultiPolygon'):
        raise PrescriptionError('AOI_GEOMETRY_UNSUPPORTED', 'AOI 几何类型不支持，仅支持 Polygon/MultiPolygon。')

    return geom_data


def _normalize_aoi_geojson(geojson_aoi: Dict[str, Any]) -> Dict[str, Any]:
    return get_pure_geometry(geojson_aoi)


def _validate_dates(date_start: str, date_end: str) -> tuple[str, str]:
    try:
        ds = datetime.strptime(str(date_start), '%Y-%m-%d')
        de = datetime.strptime(str(date_end), '%Y-%m-%d')
    except Exception as e:
        raise PrescriptionError('DATE_RANGE_INVALID', 'date_start/date_end must be YYYY-MM-DD.') from e

    if de < ds:
        raise PrescriptionError('DATE_RANGE_INVALID', 'date_end must be >= date_start.')
    return ds.strftime('%Y-%m-%d'), de.strftime('%Y-%m-%d')


def _search_sentinel2_candidates(
    *,
    geojson_aoi: dict,
    date_start: str,
    date_end: str,
    max_cloud_cover: int,
):
    try:
        from pystac_client import Client
        from shapely.geometry import shape
    except Exception as e:
        raise PrescriptionError('STAC_DEPENDENCY_MISSING', 'STAC dependencies are not installed (pystac-client/shapely).') from e

    geom_json = _normalize_aoi_geojson(geojson_aoi)
    ds, de = _validate_dates(date_start, date_end)
    aoi_geom = shape(geom_json)
    _validate_aoi_shape(aoi_geom)

    cloud_limit = max(0, min(100, int(max_cloud_cover)))
    time_range = f'{ds}T00:00:00Z/{de}T23:59:59Z'

    items = _collect_candidates(aoi_geom, time_range, cloud_limit)

    target_dt = _parse_ymd(date_end)
    return _rank_candidate_items(items, target_dt=target_dt, limit=max(1, int(os.getenv('STAC_CANDIDATE_LIMIT', '2'))))


def _validate_aoi_shape(geometry) -> None:
    if geometry.is_empty:
        raise PrescriptionError('AOI_GEOMETRY_EMPTY', 'AOI geometry is empty.')
    if not geometry.is_valid:
        raise PrescriptionError('AOI_GEOMETRY_INVALID', 'AOI must be a valid polygon without self intersections.')
    west, south, east, north = geometry.bounds
    if not (-180 <= west <= east <= 180 and -90 <= south <= north <= 90):
        raise PrescriptionError('AOI_COORDINATES_INVALID', 'AOI coordinates must use EPSG:4326 longitude/latitude.')


def list_sentinel2_candidates(geojson_aoi: dict, date_start: str, date_end: str, max_cloud_cover: int = 15) -> dict:
    """Metadata-only search; final pixel quality is evaluated at execution."""
    items = _search_sentinel2_candidates(geojson_aoi=geojson_aoi, date_start=date_start, date_end=date_end, max_cloud_cover=max_cloud_cover)
    candidates = [{
        'id': str(item.id),
        'shoot_date': item.datetime.isoformat() if item.datetime else '',
        'cloud_cover': float(item.properties['eo:cloud_cover']) if item.properties.get('eo:cloud_cover') is not None else None,
        'provider': _SATELLITE_PROVIDER.provider_id,
        'stac_url': public_source_reference(item.get_self_href()),
        'quality_status': 'NOT_EVALUATED_UNTIL_CLIP',
    } for item in items]
    return {'available': bool(candidates), 'candidate_scenes': candidates,
            'provider': _SATELLITE_PROVIDER.provider_id, 'raster_acquired': False,
            'code': 'SCENES_AVAILABLE' if candidates else 'STAC_SCENE_NOT_FOUND'}


def _search_best_sentinel2_item(**kwargs):
    items = _search_sentinel2_candidates(**kwargs)
    return items[0] if items else None


def check_sentinel2_availability(
    geojson_aoi: dict,
    date_start: str,
    date_end: str,
    max_cloud_cover: int = 15,
) -> dict:
    """Return best available Sentinel-2 scene info for AOI/date filters without downloading rasters."""
    best_item = _search_best_sentinel2_item(
        geojson_aoi=geojson_aoi,
        date_start=date_start,
        date_end=date_end,
        max_cloud_cover=max_cloud_cover,
    )
    if best_item is None:
        return {'available': False, 'scene_info': {}}

    cloud_cover = float(best_item.properties.get('eo:cloud_cover', 0.0))
    shoot_date = best_item.datetime.strftime('%Y-%m-%d %H:%M:%S') if best_item.datetime else ''
    return {
        'available': True,
        'scene_info': {
            'id': best_item.id,
            'shoot_date': shoot_date,
            'cloud_cover': round(cloud_cover, 2),
            'stac_url': public_source_reference(best_item.get_self_href()),
        },
    }


def fetch_and_clip_sentinel2_stac(
    geojson_aoi: dict,
    date_start: str,
    date_end: str,
    output_tif_path: str,
    max_cloud_cover: int = 15,
    target_fertilization_date: str | None = None,
    max_scene_age_days: int = 10,
    qualitative_cloud_threshold: float = 25.0,
    preferred_scene_id: str | None = None,
    crop_type: str = 'rice',
    dat: int = 30,
    agronomy_snapshot: dict | None = None,
    task_id: str | None = None,
) -> dict:
    """Cloud-native STAC search + AOI clip for Sentinel-2 red/red-edge/nir."""
    try:
        import geopandas as gpd
        import rioxarray
        import xarray as xr
    except Exception as e:
        raise PrescriptionError('STAC_DEPENDENCY_MISSING', 'STAC dependencies are not installed (pystac-client/rioxarray/xarray/geopandas).') from e

    ds, de = _validate_dates(date_start, date_end)
    target_dt = _parse_ymd(target_fertilization_date or de, fallback=_parse_ymd(de))

    from shapely.geometry import shape
    pure_geom_dict = get_pure_geometry(geojson_aoi)
    aoi_geom = shape(pure_geom_dict)
    _validate_aoi_shape(aoi_geom)
    task_label = str(task_id or '').strip() or '-'
    aoi_spatial = _aoi_spatial_metadata(pure_geom_dict)
    logger.info(
        'STAC AOI task_id=%s crs=EPSG:4326 bbox=%s center=%s expected_utm_zone=%s expected_epsg=%s raw_polygon=%s',
        task_label,
        aoi_spatial.get('bounds'),
        aoi_spatial.get('center'),
        aoi_spatial.get('expected_utm_zone'),
        aoi_spatial.get('expected_utm_epsg'),
        json.dumps(pure_geom_dict, ensure_ascii=False),
    )

    cache_enabled = str(os.environ.get('STAC_RESULT_CACHE', '0')).strip().lower() in {'1', 'true', 'yes', 'on'}
    # 缓存命中检查。默认关闭整结果缓存，避免复用上一任务的本地文件路径。
    _aoi_hash = hashlib.sha256(json.dumps(pure_geom_dict, sort_keys=True).encode()).hexdigest()
    _cache_key_raw = json.dumps({
        'task_id': task_label,
        'scene_id': str(preferred_scene_id or ''),
        'aoi_hash': _aoi_hash,
        'aoi': pure_geom_dict,
        'ds': ds, 'de': de,
        'cloud': int(max_cloud_cover),
        'crop': str(crop_type),
        'dat': int(dat),
    }, sort_keys=True)
    _cache_key = hashlib.sha256(_cache_key_raw.encode()).hexdigest()
    if cache_enabled:
        with _stac_cache_lock:
            _cached = _stac_cache.get(_cache_key)
        if _cached is not None and os.path.isfile(str(_cached.get('local_tif_path', ''))):
            logger.info('STAC cache 命中: task_id=%s key=%s tif=%s', task_label, _cache_key[:12], _cached['local_tif_path'])
            return _cached

    t0_total = time.perf_counter()

    try:
        from pystac_client import Client
    except Exception as e:
        raise PrescriptionError('STAC_DEPENDENCY_MISSING', 'STAC dependencies are not installed (pystac-client/rioxarray/xarray/geopandas).') from e

    t0_search = time.perf_counter()
    cloud_limit = max(0, min(100, int(max_cloud_cover)))
    _candidate_limit = int(os.environ.get('STAC_CANDIDATE_LIMIT', '2'))
    candidates = _rank_candidate_items(
        _collect_candidates(aoi_geom, f'{ds}T00:00:00Z/{de}T23:59:59Z', cloud_limit),
        target_dt=target_dt,
        limit=_candidate_limit,
    )

    logger.info('STAC search+rank 耗时 %.2fs，候选场景数=%d (limit=%d)',
                time.perf_counter() - t0_search, len(candidates), _candidate_limit)
    logger.info('STAC search params task_id=%s bbox=%s datetime=%s~%s cloud<=%s collection=%s',
                task_label, tuple(float(x) for x in aoi_geom.bounds), ds, de, cloud_limit, COLLECTION_ID)
    if not candidates:
        raise PrescriptionError(
            'STAC_SCENE_NOT_FOUND',
            '当前筛选条件没有可用 Sentinel-2 影像，请放宽最大云量、扩大日期范围，或检查 AOI 是否画在目标地块上。',
        )

    preferred_id = str(preferred_scene_id or '').strip()
    scene_policy = _resolve_scene_policy(crop_type=crop_type, dat=dat, agronomy_snapshot=agronomy_snapshot)
    policy_segment = dict(scene_policy.get('segment') or {}) if isinstance(scene_policy.get('segment'), dict) else {}
    policy_notes = str(scene_policy.get('notes') or '').strip()
    if preferred_id:
        preferred = [it for it in candidates if str(getattr(it, 'id', '')) == preferred_id]
        if not preferred:
            raise PrescriptionError('STAC_PREFERRED_SCENE_UNAVAILABLE', 'Selected scene is no longer in the eligible candidates. Search again before executing.')
        others = [it for it in candidates if str(getattr(it, 'id', '')) != preferred_id]
        candidates = preferred + others

    best_pack: dict | None = None
    candidate_summaries: list[dict[str, Any]] = []
    acquisition_failures: list[PrescriptionError] = []
    aoi_gdf = gpd.GeoDataFrame(geometry=[aoi_geom], crs='EPSG:4326')
    _ = aoi_gdf

    for item in candidates:
        try:
            t0_scene = time.perf_counter()
            scene_id_log = getattr(item, 'id', '<unknown>')
            rededge_key = None
            for k in ('rededge1', 'rededge', 'B05'):
                if k in item.assets:
                    rededge_key = k
                    break
            if rededge_key is None:
                rededge_key = 'red' if 'red' in item.assets else ('B04' if 'B04' in item.assets else None)
            red_key = 'red' if 'red' in item.assets else ('B04' if 'B04' in item.assets else None)
            nir_key = 'nir' if 'nir' in item.assets else ('B08' if 'B08' in item.assets else None)
            if rededge_key is None or red_key is None or nir_key is None:
                continue

            # Production calculation never streams tiles from an external COG.
            # Fetch all assets the existing path can use into the validated
            # shared cache before any raster reader is opened.
            materialize_keys = [red_key, rededge_key, nir_key]
            materialize_keys.extend(k for k in ('SCL', 'scl', 'scene_classification', 'blue', 'B02', 'green', 'B03') if k in item.assets)
            asset_provenance = _materialize_scene_assets(item, materialize_keys)

            t0_dl = time.perf_counter()
            nir_href = item.assets[nir_key].href
            red_href = item.assets[red_key].href
            rededge_href = item.assets[rededge_key].href
            scene_radiometry = {
                'red': _asset_radiometry(item.assets[red_key]),
                'rededge': _asset_radiometry(item.assets[rededge_key]),
                'nir': _asset_radiometry(item.assets[nir_key]),
            }
            logger.info(
                'STAC scene=%s task_id=%s input_assets red=%s rededge=%s nir=%s',
                scene_id_log,
                task_label,
                red_href,
                rededge_href,
                nir_href,
            )
            red_meta = _log_raster_metadata(task_id=task_label, scene_id=scene_id_log, label='remote_B04_red', path=red_href)
            rededge_meta = _log_raster_metadata(task_id=task_label, scene_id=scene_id_log, label='remote_B05_rededge', path=rededge_href)
            nir_meta = _log_raster_metadata(task_id=task_label, scene_id=scene_id_log, label='remote_B08_nir', path=nir_href)
            expected_epsg = int(aoi_spatial.get('expected_utm_epsg') or 0)
            if str(scene_id_log).startswith('S2C_50SNC') and any(int((m or {}).get('epsg') or 0) != 32650 for m in [red_meta, rededge_meta, nir_meta]):
                raise PrescriptionError(
                    'STAC_SOURCE_UTM_MISMATCH',
                    '源场景 S2C_50SNC 必须位于 EPSG:32650，但远程资产 CRS 不一致。',
                    detail=json.dumps({'red': red_meta, 'rededge': rededge_meta, 'nir': nir_meta}, ensure_ascii=False),
                )
            if expected_epsg and str(scene_id_log).startswith('S2C_50SNC') and expected_epsg != 32650:
                raise PrescriptionError('STAC_AOI_UTM_MISMATCH', '当前 AOI 对 S2C_50SNC 的期望 UTM EPSG 必须是 32650。')
            src_crs_for_log = red_meta.get('crs') or nir_meta.get('crs') or 'EPSG:4326'
            aoi_in_src_crs = shp_shape(transform_geom(CRS.from_epsg(4326), CRS.from_user_input(src_crs_for_log), pure_geom_dict))
            logger.info(
                'STAC clip geometry task_id=%s scene_id=%s source_crs=%s aoi_bounds_src=%s aoi_bounds_wgs84=%s',
                task_label,
                scene_id_log,
                src_crs_for_log,
                tuple(float(x) for x in aoi_in_src_crs.bounds),
                tuple(float(x) for x in aoi_geom.bounds),
            )
            logger.info(
                'STAC clip params task_id=%s scene_id=%s api=rio.clip crs=EPSG:4326 drop=True from_disk=True geometry_bounds=%s',
                task_label,
                scene_id_log,
                tuple(float(x) for x in aoi_geom.bounds),
            )
            logger.info('STAC open remote asset task_id=%s scene_id=%s band=B08 path=%s', task_label, scene_id_log, nir_href)
            nir = rioxarray.open_rasterio(
                nir_href, overview_level=0, mask_and_scale=False
            ).rio.clip(
                [pure_geom_dict],
                'EPSG:4326',
                drop=True,
                from_disk=True,
            )
            logger.info('STAC band temp task_id=%s scene_id=%s band=B08 temp_path=in_memory', task_label, scene_id_log)
            logger.info('STAC open remote asset task_id=%s scene_id=%s band=B04 path=%s', task_label, scene_id_log, red_href)
            red = rioxarray.open_rasterio(
                red_href, overview_level=0, mask_and_scale=False
            ).rio.clip(
                [pure_geom_dict],
                'EPSG:4326',
                drop=True,
                from_disk=True,
            ).rio.reproject_match(nir)
            logger.info('STAC band temp task_id=%s scene_id=%s band=B04 temp_path=in_memory', task_label, scene_id_log)
            logger.info('STAC open remote asset task_id=%s scene_id=%s band=B05 path=%s', task_label, scene_id_log, rededge_href)
            rededge = rioxarray.open_rasterio(
                rededge_href, overview_level=0, mask_and_scale=False
            ).rio.clip(
                [pure_geom_dict],
                'EPSG:4326',
                drop=True,
                from_disk=True,
            ).rio.reproject_match(nir)
            logger.info('STAC band temp task_id=%s scene_id=%s band=B05 temp_path=in_memory', task_label, scene_id_log)
            logger.info('STAC scene=%s 下载+clip 耗时 %.2fs', scene_id_log, time.perf_counter() - t0_dl)

            nir_vals_pre = _squeeze_band_values(nir.values)
            bounding_raster_px = int(nir_vals_pre.size)
            field_mask, field_mask_meta = _aoi_mask_from_dataarray(
                nir,
                pure_geom_dict,
                task_id=task_label,
                scene_id=scene_id_log,
                label='B08_nir_clip',
            )
            field_px_pre = int(np.count_nonzero(field_mask))
            coverage_ratio = (field_px_pre / bounding_raster_px) if bounding_raster_px > 0 else 0.0
            red_original = red.copy()
            rededge_original = rededge.copy()
            nir_original = nir.copy()
            scl_original = None
            cloud_shadow_mask_for_analysis = np.zeros_like(field_mask, dtype=bool)

            cloud_mask_stats = {
                'enabled': False,
                'masked_pixels': 0,
                'total_pixels': field_px_pre,
                'bounding_raster_pixel_count': bounding_raster_px,
                'field_pixel_count': field_px_pre,
                'outside_aoi_pixel_count': max(0, bounding_raster_px - field_px_pre),
                'cloud_shadow_pixel_count': 0,
                'valid_non_cloud_pixel_count': field_px_pre,
                'field_cloud_ratio': 0.0,
                'valid_non_cloud_ratio': 1.0,
                'old_bounding_cloud_ratio': 0.0,
                'masked_ratio': 0.0,
                'scl_asset_key': '',
                'cloud_pixels': 0,
                'shadow_pixels': 0,
                'medium_cloud_pixels': 0,
                'high_cloud_pixels': 0,
                'cirrus_pixels': 0,
                'snow_pixels': 0,
                'cloud_ratio': 0.0,
                'shadow_ratio': 0.0,
                'cirrus_ratio': 0.0,
                'snow_ratio': 0.0,
                'quality_valid_ratio': 1.0,
            }
            scl_asset_key = None
            for k in ('SCL', 'scl', 'scene_classification'):
                if k in item.assets:
                    scl_asset_key = k
                    break
            if scl_asset_key:
                scl_href = item.assets[scl_asset_key].href
                _log_raster_metadata(task_id=task_label, scene_id=scene_id_log, label='remote_SCL_quality', path=scl_href)
                logger.info('STAC quality read task_id=%s scene_id=%s band=SCL path=%s', task_label, scene_id_log, scl_href)
                scl = rioxarray.open_rasterio(
                    scl_href, overview_level=0, mask_and_scale=False
                ).rio.clip(
                    [pure_geom_dict],
                    'EPSG:4326',
                    drop=True,
                    from_disk=True,
                ).rio.reproject_match(nir)
                scl_arr = np.asarray(scl.values, dtype=np.float32)
                if scl_arr.ndim == 3:
                    scl_arr = scl_arr[0]
                scl_original = scl.copy()

                scl_field_mask, scl_field_mask_meta = _aoi_mask_from_dataarray(
                    scl,
                    pure_geom_dict,
                    task_id=task_label,
                    scene_id=scene_id_log,
                    label='SCL_clip',
                )
                bounding_raster_px = int(scl_arr.size)
                field_mask = scl_field_mask
                field_px_pre = int(np.count_nonzero(field_mask))
                coverage_ratio = (field_px_pre / bounding_raster_px) if bounding_raster_px > 0 else 0.0
                cloud_mask_stats_full = compute_scl_field_cloud_stats(
                    scl_arr,
                    field_mask,
                    bounding_raster_pixel_count=bounding_raster_px,
                    scl_asset_key=str(scl_asset_key),
                )
                cloud_shadow_mask_for_analysis = np.asarray(cloud_mask_stats_full['cloud_shadow_mask'], dtype=bool)
                invalid_for_analysis = np.asarray(cloud_mask_stats_full['field_mask'], dtype=bool) & cloud_shadow_mask_for_analysis

                red = _apply_boolean_mask_to_dataarray(red, invalid_for_analysis)
                rededge = _apply_boolean_mask_to_dataarray(rededge, invalid_for_analysis)
                nir = _apply_boolean_mask_to_dataarray(nir, invalid_for_analysis)

                cloud_mask_stats = {
                    k: v
                    for k, v in cloud_mask_stats_full.items()
                    if k not in {'cloud_shadow_mask', 'invalid_mask', 'field_mask'}
                }
                logger.info(
                    'STAC field cloud stats task_id=%s scene_id=%s shape=%s transform=%s aoi_geometry=%s aoi_bounds=%s bounding=%s field=%s outside=%s cloud_shadow=%s valid_non_cloud=%s field_cloud_ratio=%.4f old_bounding_ratio=%.4f classes=%s',
                    task_label,
                    scene_id_log,
                    scl_field_mask_meta.get('shape'),
                    scl_field_mask_meta.get('transform'),
                    json.dumps(scl_field_mask_meta.get('aoi_geometry'), ensure_ascii=False),
                    scl_field_mask_meta.get('aoi_bounds'),
                    cloud_mask_stats.get('bounding_raster_pixel_count'),
                    cloud_mask_stats.get('field_pixel_count'),
                    cloud_mask_stats.get('outside_aoi_pixel_count'),
                    cloud_mask_stats.get('cloud_shadow_pixel_count'),
                    cloud_mask_stats.get('valid_non_cloud_pixel_count'),
                    float(cloud_mask_stats.get('field_cloud_ratio') or 0.0),
                    float(cloud_mask_stats.get('old_bounding_cloud_ratio') or 0.0),
                    cloud_mask_stats.get('scl_class_counts'),
                )

            shot_dt = _item_datetime(item)
            age_days = 365 if shot_dt is None else int(abs((target_dt.date() - shot_dt.date()).days))
            scene_cloud = float(item.properties.get('eo:cloud_cover', 0.0) or 0.0)
            field_cloud_pct = float(cloud_mask_stats['field_cloud_ratio']) * 100.0 if cloud_mask_stats['enabled'] else scene_cloud
            cloud_penalty = field_cloud_pct if cloud_mask_stats['enabled'] else min(40.0, scene_cloud * 0.8)
            score = float(scene_policy.get('score_base', 100.0) or 100.0)
            age_weight = float(scene_policy.get('age_weight', 2.2) or 2.2)
            age_cap = float(scene_policy.get('age_penalty_cap', 60.0) or 60.0)
            cloud_weight = float(scene_policy.get('cloud_weight', 0.9) or 0.9)
            cloud_cap = float(scene_policy.get('cloud_penalty_cap', 45.0) or 45.0)
            coverage_weight = float(scene_policy.get('coverage_weight', 80.0) or 80.0)
            coverage_cap = float(scene_policy.get('coverage_penalty_cap', 40.0) or 40.0)
            score -= min(age_cap, float(age_days) * age_weight)
            score -= min(cloud_cap, cloud_penalty * cloud_weight)
            score -= min(coverage_cap, (1.0 - float(coverage_ratio)) * coverage_weight)
            if not cloud_mask_stats['enabled']:
                score -= float(scene_policy.get('scl_missing_penalty', 8.0) or 8.0)
            score = max(0.0, min(100.0, score))

            hard_reasons: list[str] = []
            soft_reasons: list[str] = []
            if age_days > max(0, int(max_scene_age_days)):
                soft_reasons.append('scene_age_exceeded')
            if field_cloud_pct > float(qualitative_cloud_threshold):
                soft_reasons.append('cloud_cover_exceeded')
            if cloud_mask_stats['enabled']:
                hard_cloud_ratio_pct = float(scene_policy.get('hard_cloud_ratio_pct', 45.0) or 45.0)
                if field_cloud_pct >= hard_cloud_ratio_pct:
                    hard_reasons.append('field_cloud_mask_too_high')
            if float(coverage_ratio) < float(scene_policy.get('hard_coverage_ratio_min', 0.35) or 0.35):
                hard_reasons.append('aoi_coverage_too_low')
            if not cloud_mask_stats['enabled']:
                soft_reasons.append('scl_missing')

            if hard_reasons:
                execution_state = 'qualitative_reference'
            elif soft_reasons or score < float(scene_policy.get('ready_score_threshold', 70.0) or 70.0):
                execution_state = 'quantitative_low_confidence'
            else:
                execution_state = 'quantitative_ready'

            decision_reasons = hard_reasons + soft_reasons
            candidate_summary = {
                'id': item.id,
                'shoot_date': shot_dt.strftime('%Y-%m-%d %H:%M:%S') if shot_dt else '',
                'cloud_cover': round(scene_cloud, 2),
                'field_cloud_ratio': round(float(cloud_mask_stats['field_cloud_ratio']), 4),
                'coverage_ratio': round(float(coverage_ratio), 4),
                'age_days': int(age_days),
                'quantitative_score': round(float(score), 2),
                'execution_state': execution_state,
                'reasons': decision_reasons,
                'selected_by_user': bool(preferred_id and str(item.id) == preferred_id),
                'scene_policy_segment': dict(policy_segment),
                'scene_policy_notes': (policy_notes or None),
            }
            candidate_summaries.append(candidate_summary)

            if best_pack is None:
                best_pack = {
                    'item': item,
                    'red': red,
                    'rededge': rededge,
                    'nir': nir,
                    'red_original': red_original,
                    'rededge_original': rededge_original,
                    'nir_original': nir_original,
                    'radiometry': scene_radiometry,
                    'scl_original': scl_original,
                    'cloud_shadow_mask_for_analysis': cloud_shadow_mask_for_analysis,
                    'field_mask': field_mask,
                    'cloud_mask_stats': cloud_mask_stats,
                    'coverage_ratio': coverage_ratio,
                    'score': score,
                    'execution_state': execution_state,
                    'reasons': decision_reasons,
                    'age_days': age_days,
                    'selected_by_user': bool(preferred_id and str(item.id) == preferred_id),
                    'scene_policy_segment': dict(policy_segment),
                    'scene_policy_notes': (policy_notes or None),
                    'asset_provenance': asset_provenance,
                }
            else:
                if preferred_id and str(item.id) == preferred_id:
                    best_pack = {
                        'item': item,
                        'red': red,
                        'rededge': rededge,
                        'nir': nir,
                        'red_original': red_original,
                        'rededge_original': rededge_original,
                        'nir_original': nir_original,
                        'radiometry': scene_radiometry,
                        'scl_original': scl_original,
                        'cloud_shadow_mask_for_analysis': cloud_shadow_mask_for_analysis,
                        'field_mask': field_mask,
                        'cloud_mask_stats': cloud_mask_stats,
                        'coverage_ratio': coverage_ratio,
                        'score': score,
                        'execution_state': execution_state,
                        'reasons': decision_reasons,
                        'age_days': age_days,
                        'selected_by_user': True,
                        'scene_policy_segment': dict(policy_segment),
                        'scene_policy_notes': (policy_notes or None),
                        'asset_provenance': asset_provenance,
                    }
                    continue
                if preferred_id and bool(best_pack.get('selected_by_user', False)):
                    continue
                cur_state_rank = {'quantitative_ready': 2, 'quantitative_low_confidence': 1, 'qualitative_reference': 0}
                old_rank = cur_state_rank.get(str(best_pack.get('execution_state')), 0)
                new_rank = cur_state_rank.get(execution_state, 0)
                if (new_rank > old_rank) or (new_rank == old_rank and score > float(best_pack.get('score', 0.0))):
                    best_pack = {
                        'item': item,
                        'red': red,
                        'rededge': rededge,
                        'nir': nir,
                        'red_original': red_original,
                        'rededge_original': rededge_original,
                        'nir_original': nir_original,
                        'radiometry': scene_radiometry,
                        'scl_original': scl_original,
                        'cloud_shadow_mask_for_analysis': cloud_shadow_mask_for_analysis,
                        'field_mask': field_mask,
                        'cloud_mask_stats': cloud_mask_stats,
                        'coverage_ratio': coverage_ratio,
                        'score': score,
                        'execution_state': execution_state,
                        'reasons': decision_reasons,
                        'age_days': age_days,
                        'selected_by_user': bool(preferred_id and str(item.id) == preferred_id),
                        'scene_policy_segment': dict(policy_segment),
                        'scene_policy_notes': (policy_notes or None),
                        'asset_provenance': asset_provenance,
                    }
            logger.info('STAC scene=%s 处理完成 state=%s score=%.1f 总耗时 %.2fs',
                        scene_id_log, execution_state, score, time.perf_counter() - t0_scene)
        except Exception as exc:
            scene_id = getattr(item, 'id', '<unknown>')
            if isinstance(exc, PrescriptionError) and str(exc.code).startswith('SATELLITE_'):
                acquisition_failures.append(exc)
            logger.warning(
                'STAC 候选场景处理失败，跳过: scene_id=%s exc_type=%s exc=%s',
                scene_id, type(exc).__name__, exc,
            )
            continue

    if best_pack is None:
        if acquisition_failures:
            raise acquisition_failures[-1]
        raise PrescriptionError(
            'STAC_CLIP_FAILED',
            '找到了候选 Sentinel-2 影像，但当前 AOI 无法成功裁剪，请稍微扩大 AOI、调整日期范围或重新框选地块。',
        )

    best_item = best_pack['item']
    red = best_pack['red']
    rededge = best_pack['rededge']
    nir = best_pack['nir']
    red_original_candidate = best_pack.get('red_original')
    rededge_original_candidate = best_pack.get('rededge_original')
    nir_original_candidate = best_pack.get('nir_original')
    red_original = red if red_original_candidate is None else red_original_candidate
    rededge_original = rededge if rededge_original_candidate is None else rededge_original_candidate
    nir_original = nir if nir_original_candidate is None else nir_original_candidate
    scl_original = best_pack.get('scl_original')
    cloud_shadow_mask_for_analysis = np.asarray(best_pack.get('cloud_shadow_mask_for_analysis'), dtype=bool) if best_pack.get('cloud_shadow_mask_for_analysis') is not None else None
    cloud_mask_stats = best_pack['cloud_mask_stats']

    out_abs = os.path.realpath(os.path.abspath(output_tif_path))
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)

    t0_write = time.perf_counter()
    combined = xr.concat([red, rededge, nir], dim='band')
    combined.coords['band'] = [1, 2, 3]
    logger.info(
        'STAC algorithm input merge write task_id=%s scene_id=%s path=%s bands=red,rededge,nir temp_band_paths=in_memory',
        task_label,
        best_item.id,
        out_abs,
    )
    combined.rio.to_raster(out_abs, compress='lzw', tiled=True)
    _write_dataset_radiometry(
        out_abs,
        ['red', 'rededge', 'nir'],
        dict(best_pack.get('radiometry') or {}),
    )
    _log_raster_metadata(task_id=task_label, scene_id=str(best_item.id), label='merged_algorithm_input', path=out_abs)
    logger.info('STAC 合并 TIFF 写入耗时 %.2fs path=%s', time.perf_counter() - t0_write, out_abs)
    local_spatial = validate_geotiff_matches_aoi(out_abs, pure_geom_dict, label='algorithm_input')
    logger.info(
        'STAC output validation task_id=%s label=algorithm_input path=%s crs=%s bounds=%s center=%s',
        task_label,
        out_abs,
        (local_spatial.get('tif') or {}).get('crs'),
        (local_spatial.get('tif') or {}).get('bounds_wgs84'),
        (local_spatial.get('tif') or {}).get('center_wgs84'),
    )

    def _find_asset_key(item, names: tuple[str, ...]) -> str | None:
        for name in names:
            if name in item.assets:
                return name
        return None

    def _clip_source_asset(asset_key: str, band_name: str):
        href = best_item.assets[asset_key].href
        _log_raster_metadata(task_id=task_label, scene_id=str(best_item.id), label=f'remote_source_{band_name}', path=href)
        logger.info('STAC open remote asset task_id=%s scene_id=%s band=%s path=%s', task_label, best_item.id, band_name, href)
        clipped = rioxarray.open_rasterio(href, overview_level=0).rio.clip(
            [pure_geom_dict],
            'EPSG:4326',
            drop=True,
            from_disk=True,
        ).rio.reproject_match(nir)
        logger.info('STAC band temp task_id=%s scene_id=%s band=%s temp_path=in_memory', task_label, best_item.id, band_name)
        return clipped

    source_imagery_tif_path = ''
    analysis_cloud_masked_tif_path = ''
    source_imagery_bands: list[str] = []
    source_imagery_mode = 'algorithm_3band'
    try:
        extra_enabled = str(os.environ.get('STAC_SOURCE_EXTRA_BANDS', '1')).strip().lower() not in {'0', 'false', 'no', 'off'}
        extra_start_before_sec = float(os.environ.get('STAC_SOURCE_EXTRA_BANDS_START_BEFORE_SEC', '999999'))
        elapsed_before_source = time.perf_counter() - t0_total
        allow_extra_bands = extra_enabled and elapsed_before_source <= max(0.0, extra_start_before_sec)

        source_layers = []
        source_band_names = []
        source_reflectance_layers = []
        source_reflectance_names = []

        if allow_extra_bands:
            for band_name, asset_key in [
                ('blue', _find_asset_key(best_item, ('blue', 'B02'))),
                ('green', _find_asset_key(best_item, ('green', 'B03'))),
            ]:
                if not asset_key:
                    continue
                clipped_band = _clip_source_asset(asset_key, band_name)
                source_layers.append(clipped_band)
                source_band_names.append(band_name)
                source_reflectance_layers.append(clipped_band)
                source_reflectance_names.append(band_name)
        else:
            logger.info(
                'STAC 源影像增强波段跳过 elapsed=%.2fs threshold=%.2fs',
                elapsed_before_source,
                extra_start_before_sec,
            )

        # Reuse unmasked arrays for source_original_clip.tif.
        source_layers.extend([red_original, rededge_original, nir_original])
        source_band_names.extend(['red', 'rededge', 'nir'])
        source_reflectance_layers.extend([red_original, rededge_original, nir_original])
        source_reflectance_names.extend(['red', 'rededge', 'nir'])

        if allow_extra_bands:
            scl_key = _find_asset_key(best_item, ('SCL', 'scl', 'scene_classification'))
            if scl_original is not None:
                source_layers.append(scl_original)
                source_band_names.append('scl')
            elif scl_key:
                source_layers.append(_clip_source_asset(scl_key, 'scl'))
                source_band_names.append('scl')

        if source_layers:
            source_abs = os.path.splitext(out_abs)[0] + '_source_original_clip.tif'
            source_combined = xr.concat(source_layers, dim='band')
            source_combined.coords['band'] = list(range(1, len(source_layers) + 1))
            logger.info(
                'STAC source merge write task_id=%s scene_id=%s path=%s bands=%s temp_band_paths=in_memory',
                task_label,
                best_item.id,
                source_abs,
                ','.join(source_band_names),
            )
            source_combined.rio.to_raster(source_abs, compress='lzw', tiled=True)
            _log_raster_metadata(task_id=task_label, scene_id=str(best_item.id), label='source_original_clip', path=source_abs)
            try:
                import rasterio as _rio
                with _rio.open(source_abs, 'r+') as dst:
                    for idx, band_name in enumerate(source_band_names, start=1):
                        dst.set_band_description(idx, band_name)
            except Exception:
                pass
            source_imagery_tif_path = source_abs
            source_imagery_bands = source_band_names
            has_required_six = all(name in source_band_names for name in ['blue', 'green', 'red', 'rededge', 'nir', 'scl'])

            if source_reflectance_layers:
                analysis_layers = []
                analysis_names = []
                if cloud_shadow_mask_for_analysis is not None and cloud_shadow_mask_for_analysis.size > 0:
                    analysis_invalid = cloud_shadow_mask_for_analysis
                else:
                    analysis_invalid = np.zeros_like(_field_mask_from_values(source_reflectance_layers[0].values), dtype=bool)
                for band_name, layer in zip(source_reflectance_names, source_reflectance_layers):
                    analysis_layers.append(_apply_boolean_mask_to_dataarray(layer.copy(), analysis_invalid))
                    analysis_names.append(band_name)
                if scl_original is not None:
                    analysis_layers.append(scl_original)
                    analysis_names.append('scl')
                analysis_abs = os.path.splitext(out_abs)[0] + '_analysis_cloud_masked.tif'
                analysis_combined = xr.concat(analysis_layers, dim='band')
                analysis_combined.coords['band'] = list(range(1, len(analysis_layers) + 1))
                logger.info(
                    'STAC analysis cloud-masked write task_id=%s scene_id=%s path=%s bands=%s mask_source=SCL',
                    task_label,
                    best_item.id,
                    analysis_abs,
                    ','.join(analysis_names),
                )
                analysis_combined.rio.to_raster(analysis_abs, compress='lzw', tiled=True)
                try:
                    import rasterio as _rio
                    with _rio.open(analysis_abs, 'r+') as dst:
                        for idx, band_name in enumerate(analysis_names, start=1):
                            dst.set_band_description(idx, band_name)
                except Exception:
                    pass
                analysis_cloud_masked_tif_path = analysis_abs
                _log_raster_metadata(task_id=task_label, scene_id=str(best_item.id), label='analysis_cloud_masked', path=analysis_abs)

            if has_required_six:
                source_imagery_mode = 'enhanced_6band'
            elif allow_extra_bands:
                source_imagery_mode = 'enhanced_partial'
                logger.warning('STAC 源影像未凑齐 6 波段，实际 bands=%s', ','.join(source_band_names))
            else:
                source_imagery_mode = 'algorithm_3band'
            logger.info(
                'STAC 源影像 TIFF 写入完成 mode=%s bands=%s path=%s analysis_path=%s',
                source_imagery_mode,
                ','.join(source_imagery_bands),
                source_imagery_tif_path,
                analysis_cloud_masked_tif_path,
            )
            source_spatial = validate_geotiff_matches_aoi(source_imagery_tif_path, pure_geom_dict, label='source_imagery')
            logger.info(
                'STAC output validation task_id=%s label=source_imagery path=%s crs=%s bounds=%s center=%s',
                task_label,
                source_imagery_tif_path,
                (source_spatial.get('tif') or {}).get('crs'),
                (source_spatial.get('tif') or {}).get('bounds_wgs84'),
                (source_spatial.get('tif') or {}).get('center_wgs84'),
            )
    except Exception as exc:
        if isinstance(exc, PrescriptionError):
            raise
        logger.warning('STAC 源影像增强包写入失败，回退使用 3 波段算法输入: %s', exc)

    cloud_cover = float(best_item.properties.get('eo:cloud_cover', 0.0))
    shoot_date = best_item.datetime.strftime('%Y-%m-%d %H:%M:%S') if best_item.datetime else ''
    execution_state = str(best_pack.get('execution_state') or 'quantitative_low_confidence')
    quantitative_score = round(float(best_pack.get('score', 0.0)), 2)
    decision_reasons = list(best_pack.get('reasons') or [])
    asset_provenance = dict(best_pack.get('asset_provenance') or {})
    desired_mode = 'qualitative' if execution_state == 'qualitative_reference' else 'quantitative'
    result = {
        'local_tif_path': out_abs,
        'source_imagery_tif_path': source_imagery_tif_path or out_abs,
        'source_original_tif_path': source_imagery_tif_path or out_abs,
        'analysis_cloud_masked_tif_path': analysis_cloud_masked_tif_path or out_abs,
        'source_imagery_bands': source_imagery_bands or ['red', 'rededge', 'nir'],
        'source_imagery_mode': source_imagery_mode,
        'aoi_spatial': aoi_spatial,
        'local_tif_spatial': local_spatial,
        'source_imagery_spatial': validate_geotiff_matches_aoi(source_imagery_tif_path or out_abs, pure_geom_dict, label='source_imagery'),
        'analysis_cloud_masked_spatial': validate_geotiff_matches_aoi(analysis_cloud_masked_tif_path or out_abs, pure_geom_dict, label='analysis_cloud_masked'),
        'candidate_scenes': sorted(
            candidate_summaries,
            key=lambda x: ({'quantitative_ready': 2, 'quantitative_low_confidence': 1, 'qualitative_reference': 0}.get(str(x.get('execution_state')), 0), float(x.get('quantitative_score', 0.0))),
            reverse=True,
        ),
        'scene_info': {
            'id': best_item.id,
            'shoot_date': shoot_date,
            'cloud_cover': round(cloud_cover, 2),
            'stac_url': public_source_reference(best_item.get_self_href()),
            'field_cloud_mask': cloud_mask_stats,
            'aoi_coverage_ratio': round(float(best_pack.get('coverage_ratio', 0.0)), 4),
            'scene_age_days': int(best_pack.get('age_days', 0)),
            'execution_state': execution_state,
            'quantitative_score': quantitative_score,
            'decision_reasons': decision_reasons,
            'desired_mode': desired_mode,
            'selected_by_user': bool(best_pack.get('selected_by_user', False)),
            'scene_policy_segment': dict(best_pack.get('scene_policy_segment') or {}),
            'scene_policy_notes': best_pack.get('scene_policy_notes'),
            'provider': _SATELLITE_PROVIDER.provider_id,
            'source_mode': 'CACHE' if asset_provenance and all(v.get('source_mode') == 'CACHE' for v in asset_provenance.values()) else 'ONLINE',
            'asset_identities': asset_provenance,
            'acquisition_date': shoot_date,
        },
        'provenance': {
            'provider': _SATELLITE_PROVIDER.provider_id,
            'scene_id': str(best_item.id),
            'acquisition_date': shoot_date,
            'source_mode': 'CACHE' if asset_provenance and all(v.get('source_mode') == 'CACHE' for v in asset_provenance.values()) else 'ONLINE',
            'asset_identities': asset_provenance,
        },
    }
    logger.info('STAC fetch_and_clip 全流程耗时 %.2fs scene=%s', time.perf_counter() - t0_total, best_item.id)
    if cache_enabled:
        with _stac_cache_lock:
            _stac_cache[_cache_key] = result
    return result


class PrescriptionEngine:
    """Orchestrates AOI crop + NDVI calculation + prescription export."""

    def __init__(self, temp_dir: str = 'resources/tmp'):
        self.temp_dir = os.path.realpath(os.path.abspath(temp_dir))
        os.makedirs(self.temp_dir, exist_ok=True)

    @staticmethod
    def _compute_statistics(rx_matrix: np.ndarray, pixel_area_mu: float, stats_mask: np.ndarray) -> Dict[str, float]:
        valid_mask = np.asarray(stats_mask, dtype=bool) & np.isfinite(rx_matrix)
        valid_pixel_count = int(np.count_nonzero(valid_mask))
        if valid_pixel_count <= 0:
            return {
                'total_area_mu': 0.0,
                'total_fertilizer_kg': 0.0,
                'avg_fertilizer_per_mu': 0.0,
            }

        total_area_mu = float(valid_pixel_count) * float(pixel_area_mu)
        total_fertilizer_kg = float(np.sum(rx_matrix[valid_mask] * float(pixel_area_mu)))
        avg = total_fertilizer_kg / total_area_mu if total_area_mu > 0 else 0.0
        return {
            'total_area_mu': round(total_area_mu, 2),
            'total_fertilizer_kg': round(total_fertilizer_kg, 2),
            'avg_fertilizer_per_mu': round(avg, 2),
        }

    @staticmethod
    def _compute_n_statistics(n_kg_ha: np.ndarray, pixel_area_mu: float, stats_mask: np.ndarray) -> Dict[str, float]:
        valid_mask = np.asarray(stats_mask, dtype=bool) & np.isfinite(n_kg_ha)
        valid_pixel_count = int(np.count_nonzero(valid_mask))
        if valid_pixel_count <= 0:
            return {
                'total_n_kg': 0.0,
                'avg_n_kg_ha': 0.0,
                'min_n_kg_ha': 0.0,
                'max_n_kg_ha': 0.0,
            }

        pixel_area_ha = float(pixel_area_mu) * KG_HA_TO_KG_MU
        total_n_kg = float(np.sum(n_kg_ha[valid_mask] * pixel_area_ha))
        vals = np.asarray(n_kg_ha[valid_mask], dtype=np.float32)
        return {
            'total_n_kg': round(total_n_kg, 2),
            'avg_n_kg_ha': round(float(np.mean(vals)), 2),
            'min_n_kg_ha': round(float(np.min(vals)), 2),
            'max_n_kg_ha': round(float(np.max(vals)), 2),
        }

    @staticmethod
    def _layer_summary(matrix: np.ndarray, valid_mask: np.ndarray) -> dict[str, float | int | None]:
        vals = np.asarray(matrix, dtype=np.float32)[np.asarray(valid_mask, dtype=bool)]
        vals = vals[np.isfinite(vals)]
        if vals.size <= 0:
            return {
                'pixel_count': 0,
                'min': None,
                'max': None,
                'mean': None,
                'p10': None,
                'p90': None,
            }
        return {
            'pixel_count': int(vals.size),
            'min': round(float(np.min(vals)), 4),
            'max': round(float(np.max(vals)), 4),
            'mean': round(float(np.mean(vals)), 4),
            'p10': round(float(np.percentile(vals, 10)), 4),
            'p90': round(float(np.percentile(vals, 90)), 4),
        }

    @staticmethod
    def _pixel_area_mu(transform, src_crs: CRS, aoi_shape_wgs84, aoi_pixel_count: int) -> float:
        if aoi_pixel_count <= 0:
            return 0.0

        if src_crs and src_crs.is_projected:
            pixel_width = abs(float(transform.a))
            pixel_height = abs(float(transform.e))
            sqm = pixel_width * pixel_height
            return (sqm / M2_PER_MU) if sqm > 0 else 0.0

        geod = Geod(ellps='WGS84')
        area_m2, _ = geod.geometry_area_perimeter(aoi_shape_wgs84)
        area_m2 = abs(float(area_m2))
        return (area_m2 / M2_PER_MU) / float(aoi_pixel_count) if area_m2 > 0 else 0.0

    @staticmethod
    def _resolve_nitrogen_percent(fertilizer_type: str, nitrogen_percent: float | None) -> float:
        ftype = str(fertilizer_type or '').strip().lower() or 'urea'
        if ftype == 'custom':
            if nitrogen_percent is None:
                raise PrescriptionError('NITROGEN_PERCENT_REQUIRED', '选择自定义肥料时必须填写含氮量(%)。')
            pct = float(nitrogen_percent)
        else:
            if ftype not in DEFAULT_FERTILIZER_N_PERCENT:
                raise PrescriptionError('FERTILIZER_TYPE_INVALID', '肥料类型不支持，请选择预设类型或 custom。')
            pct = float(DEFAULT_FERTILIZER_N_PERCENT[ftype])

        if pct <= 0.0 or pct > 100.0:
            raise PrescriptionError('NITROGEN_PERCENT_INVALID', '含氮量必须在 (0, 100] 范围内。')
        return pct

    @staticmethod
    def _compute_rx_core(
        *,
        red: np.ndarray | None,
        nir: np.ndarray,
        rededge: np.ndarray,
        dat: int,
        month_hint: int | None,
        n_target_kg_ha: float,
        n_fraction: float,
        crop_type: str = 'rice',
        smooth_size: int = 5,
        gsd_m: float | None = None,
        crop_mask: np.ndarray | None = None,
        quality_mask: np.ndarray | None = None,
        agronomy_snapshot: dict | None = None,
        band_radiometry: dict | None = None,
    ) -> dict:
        red_arr = np.asarray(rededge if red is None else red, dtype=np.float32)
        nir_arr = np.asarray(nir, dtype=np.float32)
        rededge_arr = np.asarray(rededge, dtype=np.float32)

        if agronomy_snapshot is None:
            agronomy_snapshot = get_agronomy_config_snapshot(int(dat), crop_type=normalize_crop_type(crop_type))

        rx_continuous_mu, rx_execution_quantized_mu, zone_map, valid_mask, allow_quant, diagnostics = generate_nfoa_prescription(
            red=red_arr,
            nir=nir_arr,
            rededge=rededge_arr,
            dat=int(dat),
            n_target_kg_ha=float(n_target_kg_ha),
            n_content_ratio=float(n_fraction),
            smooth_size=int(smooth_size),
            has_true_red=(red is not None),
            month_hint=month_hint,
            crop_type=normalize_crop_type(crop_type),
            crop_mask=crop_mask,
            quality_mask=quality_mask,
            gsd_m=gsd_m,
            agronomy_snapshot=agronomy_snapshot,
            band_radiometry=band_radiometry,
        )
        rx_continuous_mu = np.asarray(rx_continuous_mu, dtype=np.float32)
        rx_execution_quantized_mu = np.asarray(rx_execution_quantized_mu, dtype=np.float32)
        base_product_kg_mu = float(n_target_kg_ha) * KG_HA_TO_KG_MU / float(n_fraction)
        rx_ha = (rx_execution_quantized_mu * np.float32(KG_MU_TO_KG_HA)).astype(np.float32, copy=False)
        n_ha = (rx_ha * np.float32(n_fraction)).astype(np.float32, copy=False)
        valid_mask_arr = np.asarray(valid_mask, dtype=bool)
        if np.any(valid_mask_arr):
            final_mean = float(np.mean(rx_continuous_mu[valid_mask_arr]))
        else:
            final_mean = float('nan')
        conservation_error = (
            abs(final_mean - base_product_kg_mu) / base_product_kg_mu
            if np.isfinite(final_mean) and base_product_kg_mu > 0
            else 0.0
        )
        if conservation_error > 0.005:
            logger.warning(
                '[Engine] conservation drift is high before reprojection: err=%.6f final=%.6f base=%.6f',
                conservation_error,
                final_mean,
                base_product_kg_mu,
            )

        thresholds = dict((agronomy_snapshot or {}).get('thresholds') or {})
        stage_cfg = dict((agronomy_snapshot or {}).get('stage_params') or {})
        stage_enhance_cfg = dict(thresholds.get('stage_weak_enhance') or {})
        stage_enhance_details = {
            'enabled': bool(stage_enhance_cfg.get('enabled', False)),
            'month_hint': int(month_hint) if month_hint is not None else None,
            'k_stage_base': float(stage_cfg.get('k', 1.0)),
            'k_multiplier': 1.0,
            'k_stage_used': float(stage_cfg.get('k', 1.0)),
        }
        if stage_enhance_details['enabled'] and stage_enhance_details['month_hint'] is not None:
            multipliers = dict(stage_enhance_cfg.get('k_month_multipliers') or {})
            mm = stage_enhance_details['month_hint']
            if 1 <= int(mm) <= 12:
                multiplier = float(multipliers.get(str(int(mm)), 1.0) or 1.0)
                stage_enhance_details['k_multiplier'] = multiplier
                stage_enhance_details['k_stage_used'] = float(stage_enhance_details['k_stage_base']) * multiplier
        diagnostics = diagnostics or {}
        index_policy = dict(diagnostics.get('index_policy') or {}) if isinstance(diagnostics, dict) else {}
        return {
            'rx_continuous_mu': rx_continuous_mu,
            'rx_execution_quantized_mu': rx_execution_quantized_mu,
            'rx_ha': rx_ha,
            'n_ha': n_ha,
            'n_target_kg_ha': float(n_target_kg_ha),
            'base_product_kg_mu': float(base_product_kg_mu),
            'zone_map': np.asarray(zone_map, dtype=np.uint8),
            'valid_mask': valid_mask_arr,
            'allow_quant': bool(allow_quant),
            'conservation_error': float(conservation_error),
            'conservation_final_mean_kg_mu': float(final_mean) if np.isfinite(final_mean) else None,
            'stage_enhance_details': stage_enhance_details,
            'diagnostics': diagnostics,
            'crop_strategy': str(index_policy.get('strategy') or ''),
            'primary_index': str(index_policy.get('primary_index') or 'ndre'),
            'primary_index_policy': index_policy,
        }

    def process_and_generate_prescription(
        self,
        raw_tif_path: str,
        output_prefix: str,
        crop_geojson: dict,
        band_mapping: dict | None = None,
        fertilizer_type: str = 'urea',
        nitrogen_percent: float | None = None,
        dat: int = 30,
        crop_type: str = 'rice',
        product_dose_kg_mu: float = 15.0,
        output_mode: str = 'quantitative',
        scene_month_hint: int | None = None,
        agronomy_snapshot: dict | None = None,
        quality_decision: dict | None = None,
        quality_mask_path: str | None = None,
        region_code: str | None = None,
        task_id: str | None = None,
        scene_id: str | None = None,
        dose_control_mode: str = DOSE_CONTROL_AUTO,
        min_rate_kg_per_mu: float | None = None,
        max_rate_kg_per_mu: float | None = None,
        min_rate_jin_per_mu: float | None = None,
        max_rate_jin_per_mu: float | None = None,
        dose_min_jin_mu: float | None = None,
        dose_max_jin_mu: float | None = None,
    ) -> dict:
        safe_prefix = safe_ascii_basename(output_prefix)
        output_tif_path = os.path.join(self.temp_dir, f'{safe_prefix}_Prescription.tif')
        src_path = os.path.realpath(os.path.abspath(raw_tif_path))
        crop_key = normalize_crop_type(crop_type)
        trace_task_id = str(task_id or output_prefix or '-')
        trace_scene_id = str(scene_id or '-')
        dose_control_request = resolve_dose_control_request(
            dose_control_mode,
            min_rate_kg_per_mu=min_rate_kg_per_mu,
            max_rate_kg_per_mu=max_rate_kg_per_mu,
            min_rate_jin_per_mu=min_rate_jin_per_mu,
            max_rate_jin_per_mu=max_rate_jin_per_mu,
            dose_min_jin_mu=dose_min_jin_mu,
            dose_max_jin_mu=dose_max_jin_mu,
        )
        logger.info(
            '[Engine] NDVI/NDRE analysis read task_id=%s scene_id=%s path=%s',
            trace_task_id,
            trace_scene_id,
            src_path,
        )
        _log_raster_metadata(task_id=trace_task_id, scene_id=trace_scene_id, label='engine_analysis_input', path=src_path)

        if agronomy_snapshot is None:
            agronomy_snapshot = get_agronomy_config_snapshot(int(dat), crop_type=crop_key, region_code=region_code)

        pixel_guard_cfg = _resolve_pixel_limit_guard()
        pixel_limit_guard = {
            'max_pixels': int(pixel_guard_cfg['max_pixels']),
            'strategy': str(pixel_guard_cfg['strategy']),
            'source_pixels': 0,
            'triggered': False,
        }

        with rasterio.open(src_path) as src:
            if not src.crs:
                raise PrescriptionError('INPUT_CRS_MISSING', '输入影像缺少 CRS，无法生成处方。')

            src_pixels = int(src.width) * int(src.height)
            pixel_limit_guard['source_pixels'] = int(src_pixels)
            if src_pixels > int(pixel_guard_cfg['max_pixels']):
                pixel_limit_guard['triggered'] = True
                guard_msg = (
                    f'input pixels={src_pixels} exceed RX_MAX_PIXELS={int(pixel_guard_cfg["max_pixels"])} '
                    f'(strategy={str(pixel_guard_cfg["strategy"])})'
                )
                if str(pixel_guard_cfg['strategy']) == 'error':
                    raise PrescriptionError('PIXEL_LIMIT_EXCEEDED', guard_msg)
                if str(pixel_guard_cfg['strategy']) == 'warn':
                    logger.warning('[Engine] %s', guard_msg)

            src_crs = CRS.from_user_input(src.crs)
            pure_geom_dict = get_pure_geometry(crop_geojson)
            aoi_shape_wgs84 = shp_shape(pure_geom_dict)
            if aoi_shape_wgs84.is_empty:
                raise PrescriptionError('AOI_GEOMETRY_EMPTY', 'AOI 几何为空，请重新框选有效地块。')

            wgs84_crs = CRS.from_epsg(4326)
            aoi_shape_tif_crs = shp_shape(transform_geom(wgs84_crs, src_crs, pure_geom_dict))
            logger.info(
                '[Engine] AOI transform task_id=%s scene_id=%s src_crs=%s aoi_bounds_src=%s aoi_bounds_wgs84=%s',
                trace_task_id,
                trace_scene_id,
                src_crs,
                tuple(float(x) for x in aoi_shape_tif_crs.bounds),
                tuple(float(x) for x in aoi_shape_wgs84.bounds),
            )

            try:
                logger.info(
                    '[Engine] rasterio.mask params task_id=%s scene_id=%s path=%s crop=True filled=False geometry_bounds_src=%s',
                    trace_task_id,
                    trace_scene_id,
                    src_path,
                    tuple(float(x) for x in aoi_shape_tif_crs.bounds),
                )
                out_image_ma, out_transform = rasterio.mask.mask(
                    src,
                    [aoi_shape_tif_crs],
                    crop=True,
                    filled=False,
                )
            except Exception as e:
                raise PrescriptionError('AOI_NOT_INTERSECT', f'AOI 与影像无重叠: {e}') from e

            aoi_mask = ~out_image_ma.mask[0]
            aoi_pixel_count = int(np.count_nonzero(aoi_mask))
            pixel_area_mu = self._pixel_area_mu(out_transform, src.crs, aoi_shape_wgs84, aoi_pixel_count)

            out_image = out_image_ma.filled(0)

            mapping = band_mapping or {'red': 1, 'rededge': 2, 'nir': 3}
            try:
                red = out_image[int(mapping['red']) - 1]
                rededge = out_image[int(mapping['rededge']) - 1]
                nir = out_image[int(mapping['nir']) - 1]
            except Exception:
                raise PrescriptionError('BAND_MAPPING_INVALID', '正式处方需要 red、rededge、nir 波段映射，请检查 band mapping。')

            band_radiometry = _dataset_band_radiometry(src, mapping)

            out_meta = src.meta.copy()
            cropped_bounds = array_bounds(out_image.shape[1], out_image.shape[2], out_transform)

        # Engine 4.0: NFOA + total-conservation prescription kernel.
        resolved_n_percent = self._resolve_nitrogen_percent(fertilizer_type, nitrogen_percent)
        resolved_n_fraction = resolved_n_percent / 100.0
        baseline_product = float(product_dose_kg_mu)
        if baseline_product <= 0:
            raise PrescriptionError('PRODUCT_DOSE_INVALID', '商品肥基准施用量必须大于 0。')
        n_target_kg_ha = baseline_product * KG_MU_TO_KG_HA * resolved_n_fraction
        thresholds = dict((agronomy_snapshot.get('thresholds') or {}))
        smoothing_cfg = dict(thresholds.get('smoothing') or {})
        target_smooth_m = float(smoothing_cfg.get('target_ground_m', 30.0) or 30.0)
        gsd_m = (float(pixel_area_mu) * M2_PER_MU) ** 0.5 if pixel_area_mu and pixel_area_mu > 0 else 10.0
        smooth_size = int(round(target_smooth_m / max(0.2, gsd_m)))
        smooth_size = max(3, smooth_size)
        if (smooth_size % 2) == 0:
            smooth_size += 1
        quality_mask = np.isfinite(red) & np.isfinite(rededge) & np.isfinite(nir)
        local_quality_metrics: dict[str, float | int | bool | None] = {
            'scl_enabled': False,
            'total_pixels': int(quality_mask.size),
            'masked_ratio': 0.0,
            'quality_valid_ratio': float(np.count_nonzero(quality_mask) / max(1, quality_mask.size)),
            'cloud_ratio': 0.0,
            'shadow_ratio': None,
            'cirrus_ratio': None,
            'snow_ratio': None,
            'scene_cloud_cover': None,
        }
        if quality_mask_path:
            qa_path = os.path.realpath(os.path.abspath(str(quality_mask_path)))
            logger.info('[Engine] quality evaluation read task_id=%s scene_id=%s path=%s', trace_task_id, trace_scene_id, qa_path)
            _log_raster_metadata(task_id=trace_task_id, scene_id=trace_scene_id, label='engine_quality_mask_input', path=qa_path)
            if not os.path.isfile(qa_path):
                raise PrescriptionError('QUALITY_MASK_NOT_FOUND', 'quality_mask_path 对应文件不存在。')
            with rasterio.open(qa_path) as qa_src:
                qa_crs = CRS.from_user_input(qa_src.crs) if qa_src.crs else src_crs
                qa_shape = shp_shape(transform_geom(wgs84_crs, qa_crs, pure_geom_dict))
                qa_ma, _qa_transform = rasterio.mask.mask(
                    qa_src,
                    [qa_shape],
                    crop=True,
                    filled=False,
                )
                qa_band = np.asarray(qa_ma.filled(0)[0], dtype=np.float32)
                if qa_band.shape != quality_mask.shape:
                    qa_reproj = np.zeros_like(red, dtype=np.float32)
                    reproject(
                        source=qa_band,
                        destination=qa_reproj,
                        src_transform=_qa_transform,
                        src_crs=qa_crs,
                        dst_transform=out_transform,
                        dst_crs=src_crs,
                        resampling=Resampling.nearest,
                    )
                    qa_band = qa_reproj
                qa_clear_mask = np.isfinite(qa_band) & (qa_band <= 0.0)
                quality_mask &= qa_clear_mask
                invalid_ratio = 1.0 - float(np.count_nonzero(qa_clear_mask) / max(1, qa_clear_mask.size))
                local_quality_metrics.update({
                    'scl_enabled': True,
                    'masked_ratio': round(float(invalid_ratio), 4),
                    'quality_valid_ratio': round(float(np.count_nonzero(qa_clear_mask) / max(1, qa_clear_mask.size)), 4),
                    'cloud_ratio': round(float(invalid_ratio), 4),
                    'total_pixels': int(qa_clear_mask.size),
                })
        else:
            logger.info('[Engine] quality evaluation read task_id=%s scene_id=%s path=None source=stac_decision_or_internal_mask', trace_task_id, trace_scene_id)

        core = self._compute_rx_core(
            red=red,
            nir=nir,
            rededge=rededge,
            dat=int(dat),
            month_hint=(int(scene_month_hint) if scene_month_hint is not None else None),
            crop_type=crop_key,
            n_target_kg_ha=float(n_target_kg_ha),
            n_fraction=resolved_n_fraction,
            smooth_size=smooth_size,
            gsd_m=gsd_m,
            crop_mask=np.asarray(aoi_mask, dtype=bool),
            quality_mask=np.asarray(quality_mask, dtype=bool),
            agronomy_snapshot=agronomy_snapshot,
            band_radiometry=band_radiometry,
        )
        rx_continuous_mu = np.asarray(core['rx_continuous_mu'], dtype=np.float32)
        rx_execution_quantized_mu = np.asarray(core['rx_execution_quantized_mu'], dtype=np.float32)
        zone_map = np.asarray(core['zone_map'], dtype=np.uint8)
        valid_mask_nfoa = np.asarray(core['valid_mask'], dtype=bool)
        allow_quant = bool(core['allow_quant'])
        baseline_product = float(core['base_product_kg_mu'])
        valid_mask = np.asarray(valid_mask_nfoa, dtype=bool) & np.asarray(aoi_mask, dtype=bool)
        rx_continuous_mu[~valid_mask] = 0.0
        rx_execution_quantized_mu[~valid_mask] = 0.0
        zone_map[~valid_mask] = 0

        requested_mode = str(output_mode or 'quantitative').strip().lower()
        if requested_mode not in ('quantitative', 'qualitative'):
            requested_mode = 'quantitative'
        final_mode = requested_mode
        mode_reasons: list[str] = []
        allow_quant_by_stage = bool(allow_quant)
        allow_quant_by_quality: bool | None = None

        quality_decision_obj = dict(quality_decision or {})
        quality_metrics = _extract_quality_metrics(quality_decision_obj)
        if quality_decision_obj:
            for key, value in quality_metrics.items():
                if value is None and key in local_quality_metrics:
                    quality_metrics[key] = local_quality_metrics[key]
        else:
            quality_metrics = dict(local_quality_metrics)

        quality_policy_cfg = dict((agronomy_snapshot.get('thresholds') or {}).get('quality_policy') or {})
        cloud_ratio_gate = float(quality_policy_cfg.get('qualitative_cloud_threshold_ratio', 0.25) or 0.25)
        masked_ratio = quality_metrics.get('masked_ratio')
        local_quality_forces_qualitative = bool(masked_ratio is not None and float(masked_ratio) > cloud_ratio_gate)
        if quality_decision_obj:
            q_final_mode = str(quality_decision_obj.get('final_mode') or '').strip().lower()
            if q_final_mode:
                allow_quant_by_quality = bool(q_final_mode != 'qualitative')
            q_reasons = [str(x) for x in (quality_decision_obj.get('reasons') or []) if str(x).strip()]
            mode_reasons.extend(q_reasons)
        elif local_quality_forces_qualitative:
            allow_quant_by_quality = False
            mode_reasons.append('cloud_cover_exceeded')

        valid_count = int(np.count_nonzero(valid_mask))
        high_cloud_reference = bool(
            requested_mode == 'qualitative'
            or allow_quant_by_quality is False
            or 'field_cloud_mask_too_high' in mode_reasons
            or 'cloud_cover_exceeded' in mode_reasons
        )
        if valid_count <= 0:
            if not high_cloud_reference:
                raise PrescriptionError('VALID_MASK_EMPTY', '有效作物像素为空，请检查AOI、云量或输入波段质量。')
            logger.warning(
                '[Engine] valid crop mask empty, fallback to AOI-level qualitative reference: task_id=%s scene_id=%s reasons=%s quality_metrics=%s',
                trace_task_id,
                trace_scene_id,
                sorted(set(mode_reasons)),
                quality_metrics,
            )
            mode_reasons.append('valid_mask_empty_reference')
            final_mode = 'qualitative'
            allow_quant_by_quality = False
            valid_mask = np.asarray(aoi_mask, dtype=bool)
            rx_continuous_mu[valid_mask] = np.float32(baseline_product)
            rx_execution_quantized_mu[valid_mask] = np.float32(baseline_product)
            zone_map[valid_mask] = 2

        degrade_to_qualitative = bool(
            requested_mode != 'qualitative' and allow_quant_by_quality is False
        )
        degrade_trigger = None
        if degrade_to_qualitative:
            if 'field_cloud_mask_too_high' in mode_reasons or 'cloud_cover_exceeded' in mode_reasons:
                degrade_trigger = 'cloud_cover_exceeded'
            elif mode_reasons:
                degrade_trigger = str(mode_reasons[0])
            else:
                degrade_trigger = 'quality_policy_reject_quantitative'

        if not allow_quant:
            final_mode = 'qualitative'
            mode_reasons.append('dat_stage_disallow_quantitative')
            if requested_mode != 'qualitative':
                logger.warning('[Engine] allow_quant=False, output_mode is forced from %s to qualitative.', requested_mode)

        if allow_quant_by_quality is False:
            final_mode = 'qualitative'
        if final_mode == 'qualitative' and dose_control_request['mode'] != DOSE_CONTROL_AUTO:
            raise PrescriptionError(
                'DOSE_CONTROL_QUANTITATIVE_REQUIRED',
                'USER_RANGE 仅适用于通过阶段与质量门禁的定量商品肥处方。',
            )

        auto_rx_execution_quantized_mu = rx_execution_quantized_mu.copy()
        dose_control_trace: dict[str, Any] = {
            **dose_control_request,
            'policy': 'MONOTONIC_FINAL_RATE_MAPPING',
            'zone_map_preserved': True,
            'spatial_order_preserved': True,
        }
        if final_mode != 'qualitative':
            rx_execution_quantized_mu, dose_control_trace = apply_final_rate_mapping(
                auto_rx_execution_quantized_mu,
                valid_mask,
                dose_control_request,
            )
            rx_execution_quantized_mu[~valid_mask] = 0.0
        mode_decision = {
            'requested_mode': requested_mode,
            'final_mode': final_mode,
            'reason_source': 'engine',
            'reasons': sorted(set(mode_reasons)),
            'confidence': (
                'low'
                if final_mode == 'qualitative'
                else ('medium' if mode_reasons else 'high')
            ),
            'degrade_to_qualitative': bool(degrade_to_qualitative),
            'degrade_trigger': degrade_trigger,
            'quality_metrics': quality_metrics,
            'decision_trace': {
                'allow_quant_by_stage': allow_quant_by_stage,
                'allow_quant_by_quality': allow_quant_by_quality,
                'final_allow_quant': bool(final_mode != 'qualitative'),
                'degrade_to_qualitative': bool(degrade_to_qualitative),
                'degrade_trigger': degrade_trigger,
                'quality_policy_cloud_threshold_ratio': float(cloud_ratio_gate),
                'reasons': sorted(set(mode_reasons)),
            },
        }
        zone_multipliers = dict((agronomy_snapshot.get('thresholds') or {}).get('execution_zone_multipliers') or {})
        exec_policy = dict(((core.get('diagnostics') or {}).get('execution_policy') or {}))
        zone_count = int(exec_policy.get('zone_count') or 3)
        zone_count = max(3, zone_count)
        zone_pixel_counts = {str(i): int(np.count_nonzero(zone_map == i)) for i in range(1, zone_count + 1)}
        zone_stats = {
            str(i): {
                'pixel_count': int(np.count_nonzero(zone_map == i)),
                'mean_rate_kg_mu': (
                    float(np.mean(rx_execution_quantized_mu[zone_map == i]))
                    if np.any(zone_map == i)
                    else None
                ),
            }
            for i in range(1, zone_count + 1)
        }
        zone_ratio_thresholds = [float(x) for x in (exec_policy.get('zone_ratio_thresholds') or []) if x is not None]
        if len(zone_ratio_thresholds) >= 3 and zone_count >= 5:
            low_ratio_for_legend = float(zone_ratio_thresholds[1])
            normal_ratio_for_legend = float(zone_ratio_thresholds[2])
        elif len(zone_ratio_thresholds) >= 2:
            low_ratio_for_legend = float(zone_ratio_thresholds[0])
            normal_ratio_for_legend = float(zone_ratio_thresholds[1])
        else:
            low_ratio_for_legend = float(zone_multipliers.get('low_max', 0.93))
            normal_ratio_for_legend = float(zone_multipliers.get('normal_max', 1.07))
        low_max = float(low_ratio_for_legend) * baseline_product
        normal_max = float(normal_ratio_for_legend) * baseline_product
        effective_zone_rates = {
            zone_id: payload.get('mean_rate_kg_mu')
            for zone_id, payload in zone_stats.items()
            if payload.get('mean_rate_kg_mu') is not None
        }
        if dose_control_request['mode'] != DOSE_CONTROL_AUTO:
            requested = dose_control_request.get('requested') or {}
            requested_min = float(requested['min_rate_kg_per_mu'])
            requested_max = float(requested['max_rate_kg_per_mu'])
            requested_span = requested_max - requested_min
            low_max = requested_min + requested_span / 3.0
            normal_max = requested_min + requested_span * 2.0 / 3.0

        if final_mode == 'qualitative':
            rx_matrix = zone_map.astype(np.float32, copy=False)
            stats = {
                'total_area_mu': round(float(np.count_nonzero(valid_mask)) * float(pixel_area_mu), 2),
                'zone_stats': zone_stats,
                'zone_pixel_counts': zone_pixel_counts,
            }
        else:
            # Current field execution prescription is quantized by strategy-defined zone_count.
            rx_matrix = rx_execution_quantized_mu.astype(np.float32, copy=False)
            stats = self._compute_statistics(rx_matrix, pixel_area_mu, stats_mask=valid_mask)
            valid_rates = rx_matrix[valid_mask & np.isfinite(rx_matrix)]
            stats.update({
                'prescription_unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
                'rate_semantics': PRESCRIPTION_MACHINE_RATE_SEMANTICS,
                'min_rate_kg_per_mu': float(np.min(valid_rates)),
                'mean_rate_kg_per_mu': float(np.mean(valid_rates, dtype=np.float64)),
                'max_rate_kg_per_mu': float(np.max(valid_rates)),
                'valid_area_mu': float(np.count_nonzero(valid_mask) * pixel_area_mu),
                'dose_control_mode': dose_control_request['mode'],
                'dose_control': dose_control_trace,
                'requested_min_rate_kg_per_mu': (dose_control_request.get('requested') or {}).get('min_rate_kg_per_mu'),
                'requested_max_rate_kg_per_mu': (dose_control_request.get('requested') or {}).get('max_rate_kg_per_mu'),
                'auto_min_rate_kg_per_mu': dose_control_trace['auto']['min_rate_kg_per_mu'],
                'auto_mean_rate_kg_per_mu': dose_control_trace['auto']['mean_rate_kg_per_mu'],
                'auto_max_rate_kg_per_mu': dose_control_trace['auto']['max_rate_kg_per_mu'],
                'actual_min_rate_kg_per_mu': dose_control_trace['actual']['min_rate_kg_per_mu'],
                'actual_mean_rate_kg_per_mu': dose_control_trace['actual']['mean_rate_kg_per_mu'],
                'actual_max_rate_kg_per_mu': dose_control_trace['actual']['max_rate_kg_per_mu'],
                'zone_map_preserved': True,
                'spatial_order_preserved': True,
            })
        n_stats = self._compute_n_statistics(np.asarray(core['n_ha'], dtype=np.float32), pixel_area_mu, stats_mask=valid_mask)
        recommendation_summary = {
            'n_target_kg_ha': round(float(core['n_target_kg_ha']), 2),
            'recommended_n_kg_ha': n_stats.get('avg_n_kg_ha', 0.0),
            'recommended_product_kg_mu': (
                round(float(stats.get('avg_fertilizer_per_mu', 0.0)), 2)
                if 'avg_fertilizer_per_mu' in stats
                else round(float(np.nanmean(rx_execution_quantized_mu[valid_mask])), 2)
            ),
            'recommended_product_kg_ha': (
                round(float(stats.get('avg_fertilizer_per_mu', 0.0)) * KG_MU_TO_KG_HA, 2)
                if 'avg_fertilizer_per_mu' in stats
                else round(float(np.nanmean(rx_execution_quantized_mu[valid_mask])) * KG_MU_TO_KG_HA, 2)
            ),
        }
        recommendation_units = {
            'n_target_kg_ha': 'kg N/ha',
            'recommended_n_kg_ha': 'kg N/ha',
            'recommended_product_kg_mu': 'kg/mu',
            'recommended_product_kg_ha': 'kg/ha',
        }

        diagnosis_layer = {
            'product_rx_continuous_kg_mu': {
                'kind': 'continuous',
                'summary': self._layer_summary(rx_continuous_mu, valid_mask),
            },
            'dose_control': {
                'kind': 'execution_constraint',
                'summary': dose_control_trace,
            },
            'n_continuous_kg_ha': {
                'kind': 'continuous',
                'summary': self._layer_summary(rx_continuous_mu * np.float32(15.0 * resolved_n_fraction), valid_mask),
            },
            'conservation_guard': {
                'kind': 'scalar',
                'base_product_kg_mu': round(float(baseline_product), 6),
                'final_mean_kg_mu': (
                    round(float(core.get('conservation_final_mean_kg_mu')), 6)
                    if core.get('conservation_final_mean_kg_mu') is not None
                    else None
                ),
                'error_ratio': round(float(core.get('conservation_error', 0.0)), 8),
            },
            'stage_enhance_details': {
                'kind': 'config',
                'summary': core.get('stage_enhance_details') or {},
            },
            'nfoa_diagnostics': {
                'kind': 'debug',
                'summary': core.get('diagnostics') or {},
            },
            'crop_calibration': {
                'kind': 'config',
                'summary': dict((agronomy_snapshot or {}).get('crop_calibration') or {}),
            },
            'quality_mask_guard': {
                'kind': 'guard',
                'summary': quality_metrics,
            },
            'pixel_limit_guard': {
                'kind': 'guard',
                'summary': pixel_limit_guard,
            },
        }
        execution_layer = {
            'active': 'zone_id' if final_mode == 'qualitative' else 'rx_execution_quantized_mu',
            'available': ['rx_execution_quantized_mu', 'zone_id'],
            'zone_count': int(zone_count),
            'zone_pixel_counts': zone_pixel_counts,
            'zone_rates': (
                effective_zone_rates
                if (
                    final_mode != 'qualitative'
                    and dose_control_request['mode'] != DOSE_CONTROL_AUTO
                )
                else dict(exec_policy.get('zone_mean_rates') or {})
            ),
            'zone_labels': dict(exec_policy.get('zone_labels') or {}),
            'thresholds': {
                'low_max_ratio': round(float(low_ratio_for_legend), 4),
                'normal_max_ratio': round(float(normal_ratio_for_legend), 4),
            },
            'summary': {
                'zone_stats': zone_stats,
                'zone_pixel_counts': zone_pixel_counts,
            },
            'dose_control_mode': dose_control_request['mode'],
            'dose_control': dose_control_trace,
        }

        nodata_value = -9999.0
        rx_matrix = np.asarray(rx_matrix, dtype=np.float32)
        rx_matrix[~valid_mask] = np.float32(nodata_value)

        legend_config = {
            'kind': 'zone_id' if final_mode == 'qualitative' else 'dose_threshold',
            'base_product_kg_mu': round(float(baseline_product), 4),
            'thresholds': {
                'low_max': round(float(low_max), 4),
                'normal_max': round(float(normal_max), 4),
            },
            'zones': (
                [
                    {'id': 1, 'name': 'low', 'label': '较好区', 'color': '#2ecc71'},
                    {'id': 2, 'name': 'normal', 'label': '适中区', 'color': '#f1c40f'},
                    {'id': 3, 'name': 'high', 'label': '偏弱区', 'color': '#e74c3c'},
                ]
                if zone_count <= 3
                else [
                    {'id': 1, 'name': 'very_low', 'label': '高势区', 'color': '#27ae60'},
                    {'id': 2, 'name': 'low', 'label': '较好区', 'color': '#2ecc71'},
                    {'id': 3, 'name': 'normal', 'label': '适中区', 'color': '#f1c40f'},
                    {'id': 4, 'name': 'high', 'label': '偏弱区', 'color': '#e67e22'},
                    {'id': 5, 'name': 'very_high', 'label': '弱势区', 'color': '#e74c3c'},
                ]
            ),
        }

        out_meta.update(
            {
                'driver': 'GTiff',
                'height': int(out_image.shape[1]),
                'width': int(out_image.shape[2]),
                'transform': out_transform,
                'count': 1,
                'dtype': 'float32',
                'nodata': nodata_value,
            }
        )

        # ==================== 大疆专属：栅格重投影与无压缩导出 ====================
        logger.info('[Engine] 正在为大疆农机进行 WGS84 坐标重投影与无压缩处理...')

        # 1. 强制目标坐标系为 WGS84 经纬度 (大疆唯一指定防漂移坐标系)
        dst_crs = CRS.from_user_input('EPSG:4326')

        # 2. 计算重投影后的新矩阵大小和仿射变换参数
        transform, width, height = calculate_default_transform(
            src_crs, dst_crs, out_meta['width'], out_meta['height'], *cropped_bounds
        )

        # 3. 更新大疆友好的元数据
        out_meta.update(
            {
                'crs': dst_crs,
                'transform': transform,
                'width': width,
                'height': height,
                'dtype': 'float32',
                'compress': None,
                'tiled': False,
                'nodata': nodata_value,
            }
        )

        # 4. 保存大疆标准 TIF。目标 band 直接交给 GDAL，避免 height×width 的 dst_matrix。
        # 必须使用最近邻插值，防止离散施肥值在重采样后被平滑。
        logger.info('[Engine] final geotiff write task_id=%s scene_id=%s path=%s', trace_task_id, trace_scene_id, output_tif_path)
        if final_mode == 'quantitative':
            band_description = 'Fertilizer product rate (kg/mu)'
            export_tags = {
                'UNIT': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
                'RATE_SEMANTICS': PRESCRIPTION_MACHINE_RATE_SEMANTICS,
                'NODATA': str(nodata_value),
                'NORMALIZED': 'false',
                'raster_role': 'MACHINE_PRESCRIPTION',
                'unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
                'rate_semantics': PRESCRIPTION_MACHINE_RATE_SEMANTICS,
                'fertilizer_quantity_type': 'product',
                'source_internal_unit': 'kg_product_per_mu',
                'unit_conversion': 'identity',
                'resampling': 'nearest',
            }
        else:
            band_description = 'Human preview prescription zone id'
            export_tags = {
                'UNIT': 'zone_id',
                'RATE_SEMANTICS': 'qualitative_zone',
                'NODATA': str(nodata_value),
                'NORMALIZED': 'false',
                'raster_role': 'HUMAN_PREVIEW',
                'unit': 'zone_id',
                'rate_semantics': 'qualitative_zone',
                'resampling': 'nearest',
            }
        memory_contract = MemoryExecutionContract.from_environment()
        src_mean = _array_mean_windowed(
            rx_matrix,
            valid_mask=valid_mask,
            nodata_value=nodata_value,
            contract=memory_contract,
        )
        with rasterio.open(output_tif_path, 'w', **out_meta) as dst:
            reproject(
                source=rx_matrix,
                destination=rasterio.band(dst, 1),
                src_transform=out_transform,
                src_crs=src_crs,
                dst_transform=transform,
                dst_crs=dst_crs,
                src_nodata=nodata_value,
                dst_nodata=nodata_value,
                resampling=Resampling.nearest,
                warp_mem_limit=gdal_warp_memory_mib(memory_contract),
            )
            dst.set_band_description(1, band_description)
            dst.update_tags(**export_tags)
            dst.update_tags(1, UNIT=export_tags['UNIT'], RATE_SEMANTICS=export_tags['RATE_SEMANTICS'])
        _log_raster_metadata(task_id=trace_task_id, scene_id=trace_scene_id, label='engine_final_geotiff', path=output_tif_path)

        dst_mean = _raster_mean_windowed(
            output_tif_path,
            nodata_value=nodata_value,
            contract=memory_contract,
        )
        reproj_error = (
            abs(dst_mean - src_mean) / abs(src_mean)
            if np.isfinite(src_mean) and abs(src_mean) > 1e-8 and np.isfinite(dst_mean)
            else 0.0
        )
        if reproj_error > 0.001:
            logger.warning(
                '[Engine] reprojection mean drift exceeds 0.1%%: err=%.6f src=%.6f dst=%.6f',
                reproj_error,
                src_mean,
                dst_mean,
            )
        diagnosis_layer['reprojection_guard'] = {
            'kind': 'scalar',
            'src_mean_kg_mu': round(float(src_mean), 6) if np.isfinite(src_mean) else None,
            'dst_mean_kg_mu': round(float(dst_mean), 6) if np.isfinite(dst_mean) else None,
            'error_ratio': round(float(reproj_error), 8),
        }

        # 5.0 导出后守恒复核：从最终文件回读均值，确保落盘后未引入额外偏移。
        export_mean = float('nan')
        export_error = 0.0
        try:
            export_mean = _raster_mean_windowed(
                output_tif_path,
                nodata_value=nodata_value,
                contract=memory_contract,
            )
            if np.isfinite(src_mean) and abs(src_mean) > 1e-8 and np.isfinite(export_mean):
                export_error = abs(export_mean - src_mean) / abs(src_mean)
            if export_error > 0.001:
                logger.warning(
                    '[Engine] export mean drift exceeds 0.1%%: err=%.6f src=%.6f export=%.6f',
                    export_error,
                    src_mean,
                    export_mean,
                )
        except Exception as e:
            logger.warning('[Engine] export guard readback failed: %s', e)

        diagnosis_layer['export_guard'] = {
            'kind': 'scalar',
            'src_mean_kg_mu': round(float(src_mean), 6) if np.isfinite(src_mean) else None,
            'export_mean_kg_mu': round(float(export_mean), 6) if np.isfinite(export_mean) else None,
            'error_ratio': round(float(export_error), 8),
        }

        # 5.1 预览图单独导出（可视化专用，允许平滑重采样）
        preview_tif_path = output_tif_path.replace('.tif', '_preview.tif')
        try:
            preview_export_raster_bounded(
                output_tif_path,
                preview_tif_path,
                desired_gsd_m=2.0,
                max_pixels=1_000_000,
                compress='lzw',
            )
        except Exception as e:
            logger.warning('[Engine] preview geotiff export failed, fallback to execution tif for rendering: %s', e)
            preview_tif_path = ''

        # 6. 定量模式才生成正式农机配套 TFW/PRJ。
        tfw_path = ''
        prj_path = ''
        zip_path = None

        # 7. 仅定量模式打包大疆 ZIP，定性模式严禁导出农机作业包
        if final_mode == 'quantitative':
            tfw_path, prj_path = sync_machine_sidecars(output_tif_path)
            machine_contract = validate_machine_geotiff(output_tif_path)
            final_execution_summary = _raster_execution_summary_windowed(
                output_tif_path,
                nodata_value=nodata_value,
                contract=memory_contract,
            )
            final_min = float(final_execution_summary['min'])
            final_mean = float(final_execution_summary['mean'])
            final_max = float(final_execution_summary['max'])
            final_levels = list(final_execution_summary['levels_kg_per_mu'])
            stats.update({
                'min_rate_kg_per_mu': final_min,
                'mean_rate_kg_per_mu': final_mean,
                'max_rate_kg_per_mu': final_max,
                'actual_min_rate_kg_per_mu': final_min,
                'actual_mean_rate_kg_per_mu': final_mean,
                'actual_max_rate_kg_per_mu': final_max,
                'final_machine_valid_pixel_count': int(final_execution_summary['valid_count']),
                'final_machine_execution_levels_kg_per_mu': final_levels,
                'result_summary_memory_mode': 'BOUNDED_WINDOW_SCAN',
            })
            execution_layer['execution_levels_kg_per_mu'] = final_levels
            execution_layer['final_machine_summary'] = final_execution_summary
            recommendation_summary['recommended_product_kg_mu'] = round(final_mean, 2)
            recommendation_summary['recommended_product_kg_ha'] = round(final_mean * KG_MU_TO_KG_HA, 2)
            zip_path = output_tif_path.replace('.tif', '_DJI_Prescription.zip')
            build_dji_rx_package(
                output_tif_path,
                zip_path,
                package_basename=f'{safe_prefix}_Prescription',
            )
            diagnosis_layer['machine_contract'] = {
                **machine_contract,
                'dji_import_mode': DJI_IMPORT_MODE,
                'package_layout': 'DJI/RX/<basename>.tif|tfw|prj',
            }
            logger.info('[Engine] 📦 大疆处方图 (TIF ZIP) 打包完成: %s', os.path.basename(zip_path))
        else:
            zip_path = None
            logger.info('[Engine] 当前为定性分析模式 (qualitative)，跳过正式 TFW/PRJ 与农机 ZIP 打包，prescription_zip_path=None。')

        cloud_publish = {'backend': 'local', 'cleanup_local': False, 'urls': {}}
        try:
            cloud_publish = publish_outputs(
                {
                    'prescription_tif': output_tif_path,
                    'preview_tif': preview_tif_path,
                    'prescription_zip': zip_path,
                }
            )
        except Exception as e:
            logger.warning('[Engine] publish outputs to object storage failed, fallback to local files: %s', e)
        # ==============================================================================

        return {
            'prescription_tif_path': output_tif_path,
            'preview_tif_path': preview_tif_path,
            'prescription_zip_path': zip_path,
            'statistics': stats,
            'nitrogen_statistics': n_stats,
            'recommendation_summary': recommendation_summary,
            'recommendation_units': recommendation_units,
            'fertilizer_type': str(fertilizer_type or 'urea').strip().lower() or 'urea',
            'nitrogen_percent': round(float(resolved_n_percent), 4),
            'index_type': str(core.get('primary_index') or 'ndre').upper(),
            'crop_strategy': str(core.get('crop_strategy') or ''),
            'primary_index_policy': dict(core.get('primary_index_policy') or {}),
            'stage': 'nfoa',
            'dat': int(dat),
            'crop_type': crop_key,
            'product_dose_kg_mu': round(float(baseline_product), 4),
            'dose_control_mode': dose_control_request['mode'],
            'dose_control': dose_control_trace,
            'n_target_kg_ha': round(float(core['n_target_kg_ha']), 4),
            'mode': final_mode,
            'allow_quant': bool(final_mode != 'qualitative'),
            'mode_decision': mode_decision,
            'agronomy_config_version': agronomy_snapshot.get('version'),
            'crop_calibration': dict((agronomy_snapshot or {}).get('crop_calibration') or {}),
            'agronomy_threshold_snapshot': agronomy_snapshot,
            'diagnosis_layer': diagnosis_layer,
            'execution_layer': execution_layer,
            'prescription_semantics': {
                'continuous_layer': 'rx_continuous_mu',
                'execution_layer': 'rx_execution_quantized_mu',
                'prescription_unit': CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
                'rate_semantics': PRESCRIPTION_MACHINE_RATE_SEMANTICS,
                'source_internal_unit': 'kg_product_per_mu',
                'unit_conversion': 'identity',
                'dji_import_mode': DJI_IMPORT_MODE,
                'dji_package_layout': 'DJI/RX/<basename>.tif|tfw|prj',
                'quantitative_note': f'当前执行处方为{int(zone_count)}档量化剂量，不是像素级连续输出。',
            },
            'legend_config': legend_config,
            'cloud_outputs': cloud_publish,
        }

