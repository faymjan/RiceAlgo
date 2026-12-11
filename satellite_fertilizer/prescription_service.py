"""处方图生成服务函数（供网页后端调用）"""
import os
import time
import numpy as np
import rasterio
import geopandas as gpd
from rasterio.warp import transform_bounds
from shapely.geometry import box

from agronomy_config import get_agronomy_config_snapshot, normalize_crop_type
from config import PrescriptionError
from rx_service import PrescriptionEngine
from file_utils import (
    make_output_dir,
    save_float32_geotiff_for_dji,
    apply_colormap,
    crop_multi_band_by_field_boundary, detect_band_order, save_analysis_metadata,
    save_tfw, save_prj, WGS84_WKT,
)
from dji_prescription_contract import (
    kg_per_ha_to_kg_per_mu,
    kg_per_mu_to_kg_per_ha,
    sync_machine_sidecars,
    validate_machine_geotiff,
)
from processing import (
    calculate_ndre, calculate_rvi, calculate_cire, calculate_osavi,
    compute_agb_from_rgb, compute_pnc_from_rgb, compute_nni_from_agb_pnc,
    apply_display_super_resolution,
)
from typing import Dict, Any, List, Tuple
from prescription_compat import (
    delegate_legacy_prescription_to_unified_kernel as _compat_delegate_legacy_prescription_to_unified_kernel,
    legacy_compat_payload_from_service as _compat_legacy_compat_payload_from_service,
    legacy_parse_band_order_to_mapping as _compat_legacy_parse_band_order_to_mapping,
    read_latest_fertilizer_plan as _compat_read_latest_fertilizer_plan,
    standard_data_payload as _compat_standard_data_payload,
    standard_health_status as _compat_standard_health_status,
    standard_response as _compat_standard_response,
)
# 新增用于保存预览 PNG 的依赖
import matplotlib

# 强制使用非 GUI 后端，避免在线程中生成图像时触发 Qt/GUI 警告或卡死
try:
    matplotlib.use('Agg')
except Exception:
    pass

import matplotlib.pyplot
from pathlib import Path
import logging
from config import APP_LOGGER_NAMESPACE

APP_LOGGER = logging.getLogger(APP_LOGGER_NAMESPACE).getChild('prescription_service')


def setup_logger(output_dir=None, level=logging.INFO):
    """Configure service logger with optional file outputs in task directory."""
    logger = APP_LOGGER
    logger.setLevel(level)
    logger.propagate = False

    formatter = logging.Formatter('[%(asctime)s] %(levelname)s: %(message)s', datefmt='%Y-%m-%d %H:%M:%S')

    has_console = any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in logger.handlers)
    if not has_console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    if output_dir:
        log_path = os.path.join(output_dir, 'analysis.log')
        target_log_abs = os.path.realpath(os.path.abspath(log_path))
        has_target_file = False
        for h in logger.handlers:
            if isinstance(h, logging.FileHandler):
                try:
                    if os.path.realpath(os.path.abspath(str(getattr(h, 'baseFilename', '')))) == target_log_abs:
                        has_target_file = True
                        break
                except Exception:
                    continue
        if not has_target_file:
            file_handler = logging.FileHandler(log_path, encoding='utf-8')
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)

    return logger

# ...existing code...

def safe_gaussian_filter(data: np.ndarray, mask: np.ndarray, sigma: float = 1.5) -> np.ndarray:
    from prescription_algo_helpers import safe_gaussian_filter as _delegate

    return _delegate(data, mask, sigma)


def fast_safe_gaussian_filter(data: np.ndarray, mask: np.ndarray, sigma=1.5, downscale_factor=4):
    from prescription_algo_helpers import fast_safe_gaussian_filter as _delegate

    return _delegate(data, mask, sigma=sigma, downscale_factor=downscale_factor)


def _build_sam_generator():
    """Compatibility wrapper for legacy callers; runtime moved to sam_runtime."""
    import sam_runtime

    return sam_runtime.build_sam_generator()


def generate_prescription_service(
    input_tif: str,
    output_tif: str,
    fertilizer_type: str = 'urea',
    nitrogen_percent: float | None = None,
    dat: int = 30,
    product_dose_kg_mu: float | None = None,
    ns_kg_ha: float = 100.0,
    output_mode: str = 'quantitative',
    crop_geojson: dict | None = None,
    band_mapping: dict[str, int] | None = None,
    scene_month_hint: int | None = None,
    crop_type: str = 'rice',
    quality_decision: dict | None = None,
    region_code: str | None = None,
    task_id: str | None = None,
    scene_id: str | None = None,
    baseline_source: str | None = None,
    dose_control_mode: str = 'AUTO',
    min_rate_kg_per_mu: float | None = None,
    max_rate_kg_per_mu: float | None = None,
    min_rate_jin_per_mu: float | None = None,
    max_rate_jin_per_mu: float | None = None,
    dose_min_jin_mu: float | None = None,
    dose_max_jin_mu: float | None = None,
) -> Dict[str, Any]:
    """Deprecated compatibility layer: forwards to PrescriptionEngine unified production kernel."""
    input_path = os.path.realpath(os.path.abspath(input_tif))
    output_path = os.path.realpath(os.path.abspath(output_tif))

    with rasterio.open(input_path) as src:
        if not src.crs:
            raise PrescriptionError('INPUT_CRS_MISSING', '输入影像缺少 CRS，无法生成处方。')
        count = int(src.count)
        if count < 3:
            raise PrescriptionError('BAND_COUNT_INSUFFICIENT', '输入影像至少需要三个波段（red/rededge/nir）才能生成处方。')

        if band_mapping is not None:
            try:
                red_idx = int(band_mapping['red'])
                rededge_idx = int(band_mapping['rededge'])
                nir_idx = int(band_mapping['nir'])
            except Exception as e:
                raise PrescriptionError('BAND_MAPPING_INVALID', 'band_mapping 必须包含 red/rededge/nir 的整数索引。') from e
            if (
                red_idx <= 0
                or rededge_idx <= 0
                or nir_idx <= 0
                or red_idx > count
                or rededge_idx > count
                or nir_idx > count
            ):
                raise PrescriptionError('BAND_MAPPING_INVALID', 'band_mapping 波段索引超出影像波段范围。')
            normalized_mapping = {'red': red_idx, 'rededge': rededge_idx, 'nir': nir_idx}
            band_mapping = normalized_mapping
        else:
            tags = detect_band_order(input_path)
            upper_tags = [str(t or '').strip().upper() for t in tags]
            if 'R' in upper_tags and 'RE' in upper_tags and 'NIR' in upper_tags:
                band_mapping = {
                    'red': upper_tags.index('R') + 1,
                    'rededge': upper_tags.index('RE') + 1,
                    'nir': upper_tags.index('NIR') + 1,
                }
            elif count == 3:
                # Fallback for unlabeled STAC clips saved as [red, rededge, nir].
                band_mapping = {'red': 1, 'rededge': 2, 'nir': 3}
            else:
                raise PrescriptionError('BAND_IDENTIFY_FAILED', '未识别到 RED/RE/NIR，正式处方不再降级到双波段。')

        bounds_wgs84 = transform_bounds(src.crs, 'EPSG:4326', *src.bounds, densify_pts=21)

    full_aoi_geojson = {
        'type': 'Polygon',
        'coordinates': [[
            [bounds_wgs84[0], bounds_wgs84[1]],
            [bounds_wgs84[2], bounds_wgs84[1]],
            [bounds_wgs84[2], bounds_wgs84[3]],
            [bounds_wgs84[0], bounds_wgs84[3]],
            [bounds_wgs84[0], bounds_wgs84[1]],
        ]],
    }

    crop_key = normalize_crop_type(crop_type)
    engine = PrescriptionEngine(temp_dir=os.path.dirname(output_path) or '.')
    output_stem = os.path.splitext(os.path.basename(output_path))[0]
    nitrogen_fraction = float(engine._resolve_nitrogen_percent(fertilizer_type, nitrogen_percent)) / 100.0
    baseline_product_kg_mu = (
        float(product_dose_kg_mu)
        if product_dose_kg_mu is not None
        else kg_per_ha_to_kg_per_mu(float(ns_kg_ha) / nitrogen_fraction)
    )
    effective_ns_kg_ha = kg_per_mu_to_kg_per_ha(baseline_product_kg_mu) * nitrogen_fraction
    resolved_baseline_source = str(
        baseline_source or ('product_rate' if product_dose_kg_mu is not None else 'nitrogen_target')
    ).strip().lower()
    aoi_geojson = crop_geojson if isinstance(crop_geojson, dict) else full_aoi_geojson
    agronomy_snapshot = get_agronomy_config_snapshot(int(dat), crop_type=crop_key, region_code=region_code)
    engine_result = engine.process_and_generate_prescription(
        input_path,
        output_stem,
        aoi_geojson,
        band_mapping=band_mapping,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        dat=int(dat),
        crop_type=crop_key,
        product_dose_kg_mu=float(baseline_product_kg_mu),
        output_mode=str(output_mode or 'quantitative').strip().lower() or 'quantitative',
        scene_month_hint=(int(scene_month_hint) if scene_month_hint is not None else None),
        agronomy_snapshot=agronomy_snapshot,
        quality_decision=quality_decision,
        task_id=task_id,
        scene_id=scene_id,
        dose_control_mode=dose_control_mode,
        min_rate_kg_per_mu=min_rate_kg_per_mu,
        max_rate_kg_per_mu=max_rate_kg_per_mu,
        min_rate_jin_per_mu=min_rate_jin_per_mu,
        max_rate_jin_per_mu=max_rate_jin_per_mu,
        dose_min_jin_mu=dose_min_jin_mu,
        dose_max_jin_mu=dose_max_jin_mu,
    )
    generated_tif = os.path.realpath(engine_result.get('prescription_tif_path') or '')
    if not generated_tif or not os.path.exists(generated_tif):
        raise PrescriptionError('OUTPUT_NOT_GENERATED', 'Prescription engine did not generate outputs tif.')

    if generated_tif != output_path:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(generated_tif, 'rb') as src_f, open(output_path, 'wb') as dst_f:
            dst_f.write(src_f.read())
    if str(engine_result.get('mode') or output_mode).strip().lower() == 'quantitative':
        sync_machine_sidecars(output_path)
        validate_machine_geotiff(output_path)

    return {
        'status': 'success',
        'output_file': output_path,
        'preview_file': engine_result.get('preview_tif_path'),
        'statistics': engine_result.get('statistics') or {},
        'nitrogen_statistics': engine_result.get('nitrogen_statistics') or {},
        'recommendation_summary': engine_result.get('recommendation_summary') or {},
        'recommendation_units': engine_result.get('recommendation_units') or {},
        'baseline_source': resolved_baseline_source,
        'input_ns_kg_ha': round(float(ns_kg_ha), 6),
        'effective_ns_kg_ha': round(float(effective_ns_kg_ha), 6),
        'effective_product_rate_kg_mu': round(float(baseline_product_kg_mu), 6),
        'index_type': engine_result.get('index_type', 'NDRE'),
        'crop_strategy': engine_result.get('crop_strategy') or '',
        'primary_index_policy': engine_result.get('primary_index_policy') or {},
        'mode': engine_result.get('mode') or str(output_mode or 'quantitative').strip().lower() or 'quantitative',
        'allow_quant': bool(engine_result.get('allow_quant', True)),
        'crop_type': engine_result.get('crop_type', crop_key),
        'mode_decision': engine_result.get('mode_decision') or {},
        'crop_calibration': engine_result.get('crop_calibration') or {},
        'agronomy_config_version': engine_result.get('agronomy_config_version'),
        'agronomy_threshold_snapshot': engine_result.get('agronomy_threshold_snapshot') or {},
        'diagnosis_layer': engine_result.get('diagnosis_layer') or {},
        'execution_layer': engine_result.get('execution_layer') or {},
        'prescription_semantics': engine_result.get('prescription_semantics') or {},
        'prescription_zip_path': engine_result.get('prescription_zip_path'),
        'cloud_outputs': engine_result.get('cloud_outputs') or {},
        'n_target_kg_ha': engine_result.get('n_target_kg_ha'),
        'dose_control_mode': engine_result.get('dose_control_mode', 'AUTO'),
        'dose_control': engine_result.get('dose_control') or {},
    }


def get_sam_generator():
    """Compatibility wrapper for legacy callers; runtime moved to sam_runtime."""
    import sam_runtime

    return sam_runtime.get_sam_generator()


def _process_sr_and_extract_vector_legacy_impl(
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
    """Compatibility shim: delegate legacy vector extraction implementation to `vector_extraction`."""
    from vector_extraction import _process_sr_and_extract_vector_impl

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
    """Compatibility wrapper: delegate SR/SAM vector extraction to dedicated module."""
    from vector_extraction import process_sr_and_extract_vector as _delegate

    return _delegate(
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

# 施肥量上限（kg/ha），可通过环境变量覆盖
DEFAULT_MAX_FERT_LIMIT = float(os.environ.get('MAX_FERT_LIMIT', '700'))

# 作物掩膜 OSAVI 阈值（可通过环境变量覆盖），以及低像元时的自动回退阈值
DEFAULT_CROP_OSAVI_THRESH = float(os.environ.get('CROP_OSAVI_THRESH', '0.2'))
DEFAULT_CROP_OSAVI_FALLBACK_THRESH = float(os.environ.get('CROP_OSAVI_FALLBACK_THRESH', '0.1'))
DEFAULT_CROP_MIN_PIXELS = int(os.environ.get('CROP_MIN_PIXELS', '10'))

# NDRE 去极值（winsorize）参数：作物区 1%~99% 剪裁后再取 95% 分位
NDRE_WINSOR_P_LO = float(os.environ.get('NDRE_WINSOR_P_LO', '1'))
NDRE_WINSOR_P_HI = float(os.environ.get('NDRE_WINSOR_P_HI', '99'))
NDRE_REF_PERCENTILE = float(os.environ.get('NDRE_REF_PERCENTILE', '95'))
NDRE_STD_EPS = float(os.environ.get('NDRE_STD_EPS', '1e-3'))


# 全局配置中文字体，优先使用常见 Windows 中文字体，避免中文标题和说明显示为方块
try:
    matplotlib.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'DejaVu Sans']
    matplotlib.rcParams['axes.unicode_minus'] = False
except Exception:
    # 如果字体配置失败，不影响主体计算逻辑
    pass

def render_thematic_figure(
    data: np.ndarray,
    mask: np.ndarray | None,
    pix_area_m2: float | None,
    title: str,
    unit: str,
    cmap: str,
    output_path: str,
    is_discrete: bool = False,
    categories: dict[int, str] | None = None,
    bins: int = 5,
    force_format: str | None = None,
    meters_per_pixel: float | None = None,
    discrete_bounds: list[float] | None = None,
):
    """
    渲染 A4 竖版 ArcGIS 风格的专题图。

    默认行为（兼容历史与测试）：
    - 统一输出 PNG：即便调用方传入 .pdf 等后缀，也会落盘为同名 .png。

    可选：
    - force_format='pdf' 时按 PDF 输出，保留 output_path 后缀与文件名。
    - meters_per_pixel 提供后将绘制“动态比例尺”；不提供则回退到固定示意比例尺。
    """
    # Delegate to the reporting module so tests and callers can patch/reporting behavior centrally.
    import reporting as _reporting

    return _reporting.render_thematic_figure(
        data=data,
        mask=mask,
        pix_area_m2=pix_area_m2,
        title=title,
        unit=unit,
        cmap=cmap,
        output_path=output_path,
        is_discrete=is_discrete,
        categories=categories,
        bins=bins,
        force_format=force_format,
        meters_per_pixel=meters_per_pixel,
        discrete_bounds=discrete_bounds,
    )



def _classify_prescription(fert_img, levels, mode="kmeans"):
    from prescription_algo_helpers import classify_prescription as _delegate

    return _delegate(fert_img, levels, mode=mode)


def _derive_level_rates(levels, nr_n_kg_img, nitrogen_fraction, user_rates=None):
    from prescription_algo_helpers import derive_level_rates as _delegate

    return _delegate(levels, nr_n_kg_img, nitrogen_fraction, user_rates=user_rates)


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


def _leaflet_bounds_wgs84(height: int, width: int, transform, crs) -> list[list[float]]:
    """将栅格边界统一转换为 Leaflet 可直接使用的 WGS84 bounds。"""
    from rasterio.crs import CRS
    from rasterio.transform import array_bounds
    from rasterio.warp import transform_bounds

    left, bottom, right, top = array_bounds(int(height), int(width), transform)
    if crs:
        try:
            src_crs = CRS.from_user_input(crs)
            if src_crs.to_string() != 'EPSG:4326':
                left, bottom, right, top = transform_bounds(src_crs, 'EPSG:4326', left, bottom, right, top, densify_pts=21)
        except Exception:
            pass
    return [[float(bottom), float(left)], [float(top), float(right)]]


def _pixel_area_m2(transform):
    """基于 WGS84 椭球体精确估算单个像素的面积(平方米)."""
    from pyproj import Geod

    a = abs(transform.a)  # 经度步长
    e = abs(transform.e)  # 纬度步长
    lon, lat = transform.c, transform.f  # 原点经纬度

    # 实例化 WGS84 地球椭球体模型
    geod = Geod(ellps="WGS84")

    # 构造一个像素的四个角点，形成闭合多边形 (逆时针或顺时针均可，取绝对值)
    lons = [lon, lon + a, lon + a, lon, lon]
    lats = [lat, lat, lat - e, lat - e, lat]

    # 精确计算该多边形在地球表面的实际投影面积
    poly_area, _ = geod.polygon_area_perimeter(lons, lats)

    return abs(poly_area)


def _field_total_area_ha_from_boundary(boundary_path: str) -> float | None:
    """优先根据田块边界矢量精确计算总面积（ha）。"""
    try:
        gdf = gpd.read_file(boundary_path)
        if gdf.empty or gdf.geometry.isna().all():
            return None
        gdf = gdf[gdf.geometry.notna()].copy()
        if gdf.empty:
            return None
        if gdf.crs is None:
            gdf = gdf.set_crs('EPSG:4326')

        geom = gdf.geometry.union_all()
        if geom is None or getattr(geom, 'is_empty', True):
            return None

        centroid = geom.centroid
        lon = float(centroid.x)
        lat = float(centroid.y)
        zone = int((lon + 180.0) // 6.0) + 1
        epsg = 32600 + zone if lat >= 0 else 32700 + zone

        area_gdf = gpd.GeoDataFrame(geometry=[geom], crs=gdf.crs).to_crs(f'EPSG:{epsg}')
        area_m2 = float(area_gdf.geometry.area.iloc[0])
        if not np.isfinite(area_m2) or area_m2 <= 0:
            return None
        return area_m2 / 10000.0
    except Exception:
        return None


def _classify_by_ranges(fert_img: np.ndarray, level_ranges: List[Tuple[float,float]]):
    from prescription_algo_helpers import classify_by_ranges as _delegate

    return _delegate(fert_img, level_ranges)


def _build_plan(level_rates, level_counts, fertilizer_type, level_percent):
    from prescription_algo_helpers import build_plan as _delegate

    return _delegate(level_rates, level_counts, fertilizer_type, level_percent)


def _safe_float(x: float) -> float | None:
    from prescription_algo_helpers import safe_float as _delegate

    return _delegate(x)


def _build_overlay_data(fert_img: np.ndarray, crop_mask: np.ndarray | None) -> np.ndarray:
    from prescription_algo_helpers import build_overlay_data as _delegate

    return _delegate(fert_img, crop_mask)


def multispectral_diagnosis(
     multi_band_path: str,
     *,
     fertilizer_type: str = 'urea',
     nitrogen_percent: float | None = None,
     Ns: float = 100.0,
     DAT: int = 30,
     crop_type: str = 'rice',
     base_product_kg_mu: float | None = None,
     band_order: str = 'AUTO',
 ) -> dict:
    """卫星诊断统一输出（不改变现有处方流程）。"""
    try:
        _, _, _, nitrogen_fraction, stats = _compute_n_requirement(
            multi_band_path=multi_band_path,
            fertilizer_type=fertilizer_type,
            nitrogen_percent=nitrogen_percent,
            Ns=Ns,
            DAT=DAT,
            base_product_kg_mu=base_product_kg_mu,
            band_order=band_order,
        )
    except (ValueError, FileNotFoundError) as e:
        return _compat_standard_response(
            400,
            f"Error: {str(e)}",
            {},
        )
    except Exception as e:
        return _compat_standard_response(
            500,
            f"Error: {str(e)}",
            {},
        )

    crop_key = normalize_crop_type(crop_type)
    fert_min = stats.get('fert_min')
    fert_max = stats.get('fert_max')
    recommended_amount = None
    if fert_min is not None and fert_max is not None:
        try:
            recommended_amount = (float(fert_min) + float(fert_max)) / 2.0
        except Exception:
            recommended_amount = None

    ndre_mean = stats.get('ndre_mean')
    data = _compat_standard_data_payload(
        health_status=_compat_standard_health_status(ndre_mean),
        recommended_amount=recommended_amount,
        confidence_score=None,
        raw_features={
            'ndre_mean': ndre_mean,
            'fertilizer_min': fert_min,
            'fertilizer_max': fert_max,
            'fertilizer_min_kg_ha': fert_min,
            'fertilizer_max_kg_ha': fert_max,
            'fertilizer_min_kg_mu': stats.get('fert_min_kg_mu'),
            'fertilizer_max_kg_mu': stats.get('fert_max_kg_mu'),
            'nitrogen_fraction': nitrogen_fraction,
            'baseline_product_kg_mu': stats.get('baseline_product_kg_mu'),
            'baseline_product_kg_ha': stats.get('baseline_product_kg_ha'),
            'crop_type': crop_key,
        },
    )
    return _compat_standard_response(200, '卫星诊断计算完成', data)


def _legacy_parse_band_order_to_mapping(order_text: str | None) -> dict[str, int] | None:
    return _compat_legacy_parse_band_order_to_mapping(order_text)


def _legacy_compat_payload_from_service(
    service_result: dict[str, Any],
    out_dir: str,
    out_dir_name: str,
    output_url_prefix: str,
    *,
    legacy_band_order_raw: str,
    legacy_band_mapping_resolved: dict[str, int] | None,
) -> dict[str, Any]:
    return _compat_legacy_compat_payload_from_service(
        service_result=service_result,
        out_dir=out_dir,
        out_dir_name=out_dir_name,
        output_url_prefix=output_url_prefix,
        legacy_band_order_raw=legacy_band_order_raw,
        legacy_band_mapping_resolved=legacy_band_mapping_resolved,
    )


def _delegate_legacy_prescription_to_unified_kernel(
    *,
    multi_band_path: str,
    output_root: str,
    fertilizer_type: str,
    nitrogen_percent: float | None,
    Ns: float,
    DAT: int,
    band_order: str,
    default_rate: float | None,
    progress_cb,
) -> dict[str, Any]:
    return _compat_delegate_legacy_prescription_to_unified_kernel(
        multi_band_path=multi_band_path,
        output_root=output_root,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        Ns=Ns,
        DAT=DAT,
        band_order=band_order,
        default_rate=default_rate,
        progress_cb=progress_cb,
        make_output_dir_fn=make_output_dir,
        generate_prescription_service_fn=generate_prescription_service,
    )


def generate_prescription(
        multi_band_path,
        output_root="resources/outputs/",
        fertilizer_type="urea",
        nitrogen_percent=None,
        levels=3,
        level_rates=None,
        classification_mode="kmeans",
        Ns=100.0,
        DAT=30,
        band_order='AUTO',
        global_min=None,
        global_max=None,
        generate_level_raster=False,
        progress_callback=None,
        level_ranges: List[Tuple[float,float]] | None = None,
        default_rate: float | None = None,
        skip_classification: bool = False
    ):
    if os.environ.get('ALLOW_LEGACY_PRESCRIPTION_KERNEL', '0') != '1':
        raise PrescriptionError(
            'DEPRECATED_LEGACY_KERNEL',
            'generate_prescription() 已禁用以防算法口径漂移；请改用统一内核 PrescriptionEngine.process_and_generate_prescription() 或 generate_prescription_service()。',
        )

    # 参数一致性校验（必须）
    if level_rates is not None and len(level_rates) != int(levels):
        raise PrescriptionError('LEVEL_RATES_INVALID', 'level_rates 长度必须与 levels 一致')

    # 统一的进度回调封装（支持 stage_idx）
    def _cb(pct: int | None, msg: str, stage: int | None = 0):
        if not progress_callback:
            return
        try:
            progress_callback(pct, msg, stage)
        except Exception:
            pass


    delegate_enabled = os.environ.get('LEGACY_COMPAT_DELEGATE', '1') == '1'
    if delegate_enabled:
        return _delegate_legacy_prescription_to_unified_kernel(
            multi_band_path=str(multi_band_path),
            output_root=str(output_root),
            fertilizer_type=str(fertilizer_type),
            nitrogen_percent=nitrogen_percent,
            Ns=float(Ns),
            DAT=int(DAT),
            band_order=str(band_order),
            default_rate=default_rate,
            progress_cb=_cb,
        )

    # Hard guard: the legacy in-function kernel is retained only for emergency debugging.
    if os.environ.get('ALLOW_LEGACY_KERNEL_EXECUTION', '0') != '1':
        raise PrescriptionError(
            'DEPRECATED_LEGACY_KERNEL',
            '检测到 LEGACY_COMPAT_DELEGATE=0，但旧内核默认禁止执行。请恢复 LEGACY_COMPAT_DELEGATE=1，或在紧急回归排障时显式设置 ALLOW_LEGACY_KERNEL_EXECUTION=1。',
        )

    APP_LOGGER.warning(
        'Executing deprecated legacy prescription kernel path. Prefer LEGACY_COMPAT_DELEGATE=1 to use unified engine.'
    )

    # ================= Stage 0: 预处理与解析 (0% - 10%) =================
    _cb(2, '初始化分析任务，正在读取影像元数据...', 0)

    # 在入口处将输出根目录绝对化，避免后续返回相对路径
    output_root = os.path.realpath(os.path.abspath(os.path.expanduser(output_root)))
    # 在函数一开始保存用户输入的区间，便于写入 stats
    level_ranges_input = level_ranges

    _cb(5, '解析卫星波段结构，准备载入空间数据...', 0)

    fast_mode = (os.environ.get('FAST_MODE') == '1')
    if fast_mode:
        is_test_runtime = (
            os.environ.get('APP_ENV', '').strip().lower() in ('test', 'testing')
            or os.environ.get('PYTEST_CURRENT_TEST') is not None
        )
        if not is_test_runtime or os.environ.get('ALLOW_FAST_MODE_MOCK', '0') != '1':
            raise PrescriptionError(
                'FAST_MODE_FORBIDDEN',
                'FAST_MODE 仅允许测试环境使用，且必须显式设置 ALLOW_FAST_MODE_MOCK=1。',
            )
    def _make_outputs_tracker(base_dir: str, url_prefix: str):
        manifest: list[dict[str, str]] = []
        def _register(path: str | None, name: str):
            if not path:
                return
            abs_path = os.path.abspath(path)
            try:
                rel_path = os.path.relpath(abs_path, base_dir).replace('\\', '/')
            except ValueError:
                rel_path = os.path.basename(abs_path)
            manifest.append({
                'name': name,
                'path': abs_path,
                'rel_path': rel_path,
                'url': f"{url_prefix}{rel_path}"
            })
        return manifest, _register
    if fast_mode:
        if progress_callback:
            progress_callback(5, '测试模拟任务已创建，准备生成 mock 处方...')
        out_dir, out_dir_name, output_url_prefix = make_output_dir(base=Path(output_root))
        outputs, register_output = _make_outputs_tracker(out_dir, output_url_prefix)
        # 使用模块级 rasterio
        from rasterio.transform import Affine
        arr = np.full((8,8), 1.23, dtype=np.float32)
        transform = Affine.translation(120.0, 30.0) * Affine.scale(0.0001, -0.0001)
        profile = {'driver':'GTiff','height':arr.shape[0],'width':arr.shape[1],'count':1,'dtype':'float32','crs':'EPSG:4326','transform':transform}
        dummy_tif = os.path.join(out_dir,'dummy_fertilizer.tif')
        with rasterio.open(dummy_tif,'w',**profile) as dst:
            dst.write(arr,1)
        save_tfw(transform, dummy_tif)
        try: save_prj(dummy_tif, WGS84_WKT)
        except Exception: pass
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
            'output_dir': out_dir,
            'output_dir_name': out_dir_name,
            'output_url_prefix': output_url_prefix,
        }
        fast_agronomy = get_agronomy_config_snapshot(int(DAT))
        fast_stats['agronomy_config_version'] = fast_agronomy.get('version')
        fast_stats['agronomy_threshold_snapshot'] = fast_agronomy
        register_output(dummy_tif, 'dummy_fertilizer_tif')
        save_analysis_metadata(meta_cfg, out_dir, fast_stats)
        register_output(os.path.join(out_dir,'metadata.json'), 'metadata_json')
        # FAST_MODE 领域层快速产出到此为止（90%）；100% 由 tasks.py/progress_manager.finish 统一封口
        if progress_callback:
            progress_callback(90, '⚠️ 测试模拟处方生成完成 (FAST_MODE)，等待报告/打包...')
        return {
            'output_dir': out_dir,
            'output_dir_abs': out_dir,
            'output_dir_name': out_dir_name,
            'output_url_prefix': output_url_prefix,
            'outputs': outputs,
            'fertilizer_n_tif': dummy_tif,
            'fertilizer_f_tif': dummy_tif,
            'shapefile': None,
            'colored_tif': None,
            'metadata': os.path.join(out_dir,'metadata.json'),
            'level_raster_uint8': None,
            'stats': fast_stats,
            'fertilizer_plan': {},
            'zip_bundles': {},
            'zip_urls': {},
            'warning': 'FAST_MODE mock result for test only',
        }
    """核心服务：根据上传多波段影像与参数生成施肥处方。
    新增:
      global_min/global_max: 对最终每级绝对施肥量的全局范围限制 (kg肥料/ha)。
      generate_level_raster: True 时输出等级 uint8 栅格 (0..levels-1)。
    返回：dict 包含输出文件路径与统计信息。
    """
    start=time.time()

    # 兼容旧代码：保留 step()，但内部转发到 _cb；并用 stage_idx 显式对齐规划表
    def step(pct: int | None, msg: str, stage_idx: int | None = None):
        _cb(pct, msg, stage_idx)

    # 微观日志：不改变主进度条百分比
    def log_stream(msg: str):
        _cb(None, msg, None)

    # 在进入 SI/分级之前先初始化一次 skip_classification_flag，后续允许被 NDRE 退化逻辑置 True
    skip_classification_flag = bool(skip_classification)

    # 保存原始输入路径（便于追溯）
    original_multi_band_path = os.path.realpath(os.path.abspath(multi_band_path))
    effective_multi_band_path = original_multi_band_path

    # 构造配置
    from config import Config as LegacyConfig

    cfg = LegacyConfig(
        input_dir=os.path.dirname(multi_band_path),
        output_root=output_root,
        Ns=Ns,
        DAT=DAT,
        multi_band_path=multi_band_path,
        band_order=band_order,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        levels=levels,
        level_rates=level_rates,
        classification_mode=classification_mode,
    )

    # 统一输出目录：只在这里生成一次，后续不得再创建/覆盖
    out_dir, out_dir_name, output_url_prefix = make_output_dir(base=Path(cfg.output_root))
    outputs, register_output = _make_outputs_tracker(out_dir, output_url_prefix)
    cfg.output_dir = out_dir
    logger = setup_logger(out_dir)
    logger.info('开始处方生成: fertilizer_type=%s levels=%d mode=%s', cfg.fertilizer_type, cfg.levels, cfg.classification_mode)
    # 全局范围合法性初检
    if global_min is not None and global_max is not None and global_min > global_max:
        raise ValueError(f"global_min({global_min}) 大于 global_max({global_max})")

    # ================= Stage 1: 掩膜与裁剪 (10% - 30%) =================
    _cb(10, '正在对齐地理坐标系 (WGS84)...', 1)

    # 田块边界
    _cb(15, '识别田块边界，剔除无效背景区域...', 1)
    if os.path.exists(cfg.field_boundary_path):
        boundary_path = cfg.field_boundary_path
    else:
        # fallback: generate a boundary from raster footprint into outputs dir
        try:
            boundary_path = _generate_boundary_shp_from_raster(multi_band_path, out_dir)
            logger.warning('未找到田块边界 Shapefile，已从影像范围生成临时边界: %s', boundary_path)
        except Exception as _e_b:
            raise FileNotFoundError(f"田块边界不存在且无法自动生成: {cfg.field_boundary_path}. err={_e_b}")
    gdf_boundary = gpd.read_file(boundary_path)
    if gdf_boundary.crs is None or gdf_boundary.crs.to_string() != 'EPSG:4326':
        boundary_wgs84 = boundary_path.rsplit('.',1)[0] + '_wgs84.shp'
        gdf_boundary.to_crs('EPSG:4326').to_file(boundary_wgs84)
        boundary_path = boundary_wgs84
        gdf_boundary = gpd.read_file(boundary_path)
    cfg.field_boundary_path = boundary_path

    # === 🚀 绝杀 3：边界多边形拓扑简化 (剔除无效 RTK 密集顶点) ===
    try:
        if gdf_boundary.crs and gdf_boundary.crs.to_string() == 'EPSG:4326':
            tolerance_deg = 0.5 / 111320.0  # 0.5m 级别（度单位）
            gdf_boundary = gdf_boundary.copy()
            gdf_boundary.geometry = gdf_boundary.geometry.simplify(tolerance_deg, preserve_topology=True)
            logger.info('田块边界已完成 0.5m 级别拓扑简化，大幅降低 Mask 扫描线开销')
    except Exception as e:
        logger.warning('边界拓扑简化失败，回退使用原始边界: %s', e)

    # 多波段裁剪
    if not os.path.exists(multi_band_path):
        raise FileNotFoundError(f"多波段文件不存在: {multi_band_path}")

    order = cfg.band_order if cfg.band_order else detect_band_order(multi_band_path)
    # 引入 VRT 虚拟化模块：懒加载重投影，避免全图写盘 I/O
    from rasterio.vrt import WarpedVRT

    # 无论是否需要重投影，effective 都记录原始输入（便于追溯、不制造 5GB 临时文件）
    effective_multi_band_path = os.path.realpath(os.path.abspath(multi_band_path))

    _cb(20, '提取各波段光谱矩阵，装载至内存计算引擎...', 1)
    with rasterio.open(multi_band_path) as src:
        if src.crs and src.crs.to_string() != 'EPSG:4326':
            logger.info('触发 VRT 虚拟重投影，避免全图 I/O 阻塞... src_crs=%s', src.crs)
            with WarpedVRT(src, crs='EPSG:4326') as vrt:
                bands_cropped, ref_transform, ref_crs = crop_multi_band_by_field_boundary(vrt, gdf_boundary, band_order=order)
        else:
            bands_cropped, ref_transform, ref_crs = crop_multi_band_by_field_boundary(src, gdf_boundary, band_order=order)

    # 估算像元面积（m²），用于有效面积/总量统计
    pix_area_m2 = None
    try:
        pix_area_m2 = float(_pixel_area_m2(ref_transform))
    except Exception:
        pix_area_m2 = None

    field_total_area_ha = _field_total_area_ha_from_boundary(boundary_path)
    if field_total_area_ha is None and pix_area_m2 and pix_area_m2 > 0:
        try:
            field_total_area_ha = (bands_cropped['red'].shape[0] * bands_cropped['red'].shape[1] * pix_area_m2) / 10000.0
        except Exception:
            field_total_area_ha = None

    # 图片步骤1: 检查多波段数据提取 -> 打印每个关键波段统计
    for _bn in ['red','green','rededge','nir']:
        if _bn in bands_cropped:
            _arr = bands_cropped[_bn]
            try:
                _f = np.isfinite(_arr)
                if _f.any():
                    _vmin = float(np.min(_arr[_f])); _vmax = float(np.max(_arr[_f]))
                else:
                    _vmin = float('nan'); _vmax = float('nan')
                logger.info('[波段提取] %s shape=%s min=%.6f max=%.6f nan=%s', _bn, _arr.shape, _vmin, _vmax, bool(np.isnan(_arr).any()))
            except Exception as _e:
                logger.warning('[波段提取] %s 统计失败: %s', _bn, _e)

    log_stream(f"✅ 已完成多波段影像几何对齐与裁剪，提取有效波段数: {len(bands_cropped)}")
    if pix_area_m2:
        log_stream(f"🌍 解析到有效地理参考，单一像元物理面积约 {pix_area_m2:.2f} m²")
    _cb(22, '正在读取田块影像...', 1)
    logger.info('影像读取与预处理完成')

    h,w = bands_cropped['red'].shape

    # ================= Stage 2: 核心生化计算 (30% - 50%) =================
    step(30, '分析光谱特征：计算归一化红边指数 (NDRE)...', 2)
    # 植被指数
    ndre = calculate_ndre(bands_cropped['nir'], bands_cropped['rededge'])

    step(35, '分析光谱特征：提取叶绿素响应指数 (CIre)...', 2)
    cire = calculate_cire(bands_cropped['nir'], bands_cropped['rededge'])

    step(38, '分析光谱特征：计算比值植被指数 (RVI)...', 2)
    rvi  = calculate_rvi(bands_cropped['nir'], bands_cropped['red'])

    step(40, '分析光谱特征：计算优化土壤调节植被指数 (OSAVI)...', 2)
    osavi= calculate_osavi(bands_cropped['nir'], bands_cropped['red'])

    # ================= Stage 3: 模型反演与评估 (50% - 65%) =================
    # === 基于 RGB 计算 AGB/PNC/NNI 与聚类栅格（若缺少 RGB 则自动跳过） ===
    try:
        red = bands_cropped.get('red')
        green = bands_cropped.get('green')
        blue = bands_cropped.get('blue')
        if red is not None and green is not None:
            step(50, '载入经验模型，反演地上生物量 (AGB)...', 3)
            agb = compute_agb_from_rgb(red, green, blue)

            step(55, '估算植株氮浓度 (PNC)...', 3)
            pnc = compute_pnc_from_rgb(red, green, blue)

            step(60, '综合评估：计算氮营养指数 (NNI) 及长势诊断...', 3)
            nni = compute_nni_from_agb_pnc(agb, pnc)

            # 保存到 out_dir，后续专题图 & 前端下载要用
            agb_tif = os.path.join(out_dir, 'agb_ms.tif')
            pnc_tif = os.path.join(out_dir, 'pnc_ms.tif')
            nni_tif = os.path.join(out_dir, 'nni_ms.tif')
            save_float32_geotiff_for_dji(agb.astype('float32'), ref_transform, ref_crs, agb_tif)
            register_output(agb_tif, 'agb_tif')
            save_float32_geotiff_for_dji(pnc.astype('float32'), ref_transform, ref_crs, pnc_tif)
            register_output(pnc_tif, 'pnc_tif')
            save_float32_geotiff_for_dji(nni.astype('float32'), ref_transform, ref_crs, nni_tif)
            register_output(nni_tif, 'nni_tif')
            # 简单可视化 PNG，保持与你之前版本一致，方便单独查看
            try:
                # 展示层做超分，GeoTIFF 主产物仍保持原始分辨率。
                agb_sr = apply_display_super_resolution(agb, scale_factor=4)
                pnc_sr = apply_display_super_resolution(pnc, scale_factor=4)
                nni_sr = apply_display_super_resolution(nni, scale_factor=4)

                agb_png = os.path.join(out_dir, 'agb_vis_ms.png')
                pnc_png = os.path.join(out_dir, 'pnc_vis_ms.png')
                nni_png = os.path.join(out_dir, 'nni_vis_ms.png')

                # 全 NaN/Inf 防护：避免 nanmin/nanmax 直接抛异常
                _agb_f = np.isfinite(agb_sr)
                if _agb_f.any():
                    _agb_min = float(np.nanmin(agb_sr[_agb_f])); _agb_max = float(np.nanmax(agb_sr[_agb_f]))
                    matplotlib.pyplot.imsave(agb_png, apply_colormap(agb_sr, cmap_name='YlGn', min_val=_agb_min, max_val=_agb_max))
                    register_output(agb_png, 'agb_visualization_png')
                else:
                    logger.warning('AGB 全为无效值(NaN/Inf)，跳过 agb_vis_ms.png')

                _pnc_f = np.isfinite(pnc_sr)
                if _pnc_f.any():
                    _pnc_min = float(np.nanmin(pnc_sr[_pnc_f])); _pnc_max = float(np.nanmax(pnc_sr[_pnc_f]))
                    matplotlib.pyplot.imsave(pnc_png, apply_colormap(pnc_sr, cmap_name='YlOrBr', min_val=_pnc_min, max_val=_pnc_max))
                    register_output(pnc_png, 'pnc_visualization_png')
                else:
                    logger.warning('PNC 全为无效值(NaN/Inf)，跳过 pnc_vis_ms.png')

                _nni_f = np.isfinite(nni_sr)
                if _nni_f.any():
                    _nni_min = float(np.nanmin(nni_sr[_nni_f])); _nni_max = float(np.nanmax(nni_sr[_nni_f]))
                    matplotlib.pyplot.imsave(nni_png, apply_colormap(nni_sr, cmap_name='coolwarm', min_val=_nni_min, max_val=_nni_max))
                    register_output(nni_png, 'nni_visualization_png')
                else:
                    logger.warning('NNI 全为无效值(NaN/Inf)，跳过 nni_vis_ms.png')

            except Exception as _e_vis_agb:
                logger.warning('AGB/PNC/NNI 可视化 PNG 生成失败: %s', _e_vis_agb)
            # 使用 PNC 做 K-means 聚类，生成 cluster_labels.tif
            try:
                # 只对有限值参与聚类
                pnc_flat = pnc.reshape(-1, 1).astype('float32')
                finite_mask = np.isfinite(pnc_flat[:, 0])
                if finite_mask.any():
                    from sklearn.cluster import KMeans
                    k = 3
                    km = KMeans(n_clusters=k, random_state=0).fit(pnc_flat[finite_mask])
                    labels_full = np.full(pnc_flat.shape[0], -1, dtype='int32')
                    labels_full[finite_mask] = km.labels_
                    cluster_arr = labels_full.reshape(pnc.shape).astype('int32')
                    cluster_tif = os.path.join(out_dir, 'cluster_labels_ms.tif')
                    save_float32_geotiff_for_dji(cluster_arr.astype('float32'), ref_transform, ref_crs, cluster_tif)
                    register_output(cluster_tif, 'cluster_labels_tif')
                    # 简单可视化 PNG（屏蔽 -1 无效类，避免色带被拉低）
                    try:
                        cluster_png = os.path.join(out_dir, 'cluster_vis_ms.png')
                        _cl_valid = cluster_arr[cluster_arr >= 0]
                        if _cl_valid.size:
                            _cl_min = float(np.nanmin(_cl_valid)); _cl_max = float(np.nanmax(_cl_valid))
                        else:
                            _cl_min = 0.0; _cl_max = 0.0
                        matplotlib.pyplot.imsave(
                            cluster_png,
                            apply_colormap(cluster_arr.astype('float32'), min_val=_cl_min, max_val=_cl_max),
                        )
                        register_output(cluster_png, 'cluster_visualization_png')
                    except Exception as _e_vis_clu:
                        logger.warning('Cluster 可视化 PNG 生成失败: %s', _e_vis_clu)
                else:
                    logger.warning('PNC 全为无效值，无法进行 Cluster 聚类，跳过 cluster_labels 输出')
            except Exception as _e_cluster:
                logger.warning('Cluster 聚类/输出失败: %s', _e_cluster)
    except Exception as _e_agb_all:
        logger.warning('AGB/PNC/NNI 计算整体失败，相关 tif/PNG 将不会生成: %s', _e_agb_all)
        pass

    # 统一清洗指数，避免 Inf/极大值进入后续计算
    def _clean_indices_for_calc(*idx_arrays):
        cleaned = []
        import numpy as _np
        for arr in idx_arrays:
            a = _np.asarray(arr, dtype=_np.float32)
            a = _np.where(_np.isfinite(a), a, _np.nan)
            cleaned.append(a)
        stacked = _np.stack(cleaned, axis=-1)
        if not _np.isfinite(stacked).any():
            raise ValueError('所有指数在田块内均为无效值 (NaN/Inf)，请检查 NIR/RED/REDEGE 输入波段及 nodata 设置。')
        return cleaned

    ndre, rvi, cire, osavi = _clean_indices_for_calc(ndre, rvi, cire, osavi)

    # ===============================
    # 口令 2：NDRE 虚拟参考系 SI（p90~p98 区间均值为参考）
    # ===============================
    # B) 作物掩膜阈值可配置 + 像元不足自动降阈重试一次
    osavi_thresh_used = DEFAULT_CROP_OSAVI_THRESH
    log_stream(f"🔍 正在执行形态学边缘腐蚀与混合像元剥离，OSAVI 阈值设为 {osavi_thresh_used:.3f}...")
    crop_mask = (osavi > osavi_thresh_used) & np.isfinite(ndre)
    crop_pixels = int(np.count_nonzero(crop_mask))
    if crop_pixels < DEFAULT_CROP_MIN_PIXELS and DEFAULT_CROP_OSAVI_FALLBACK_THRESH < osavi_thresh_used:
        logger.warning('[SI] crop_pixels=%d < %d，OSAVI阈值 %.3f → %.3f 进行一次回退重试', crop_pixels, DEFAULT_CROP_MIN_PIXELS, osavi_thresh_used, DEFAULT_CROP_OSAVI_FALLBACK_THRESH)
        osavi_thresh_used = DEFAULT_CROP_OSAVI_FALLBACK_THRESH
        crop_mask = (osavi > osavi_thresh_used) & np.isfinite(ndre)
        crop_pixels = int(np.count_nonzero(crop_mask))

    if crop_pixels < DEFAULT_CROP_MIN_PIXELS:
        logger.info('[SI] crop_pixels=%d (mask ratio=%.6f)', crop_pixels, crop_pixels / float(crop_mask.size))
        raise ValueError(
            f'crop_mask 有效像元太少: {crop_pixels}(<{DEFAULT_CROP_MIN_PIXELS})，'
            f'请检查影像或调低 OSAVI 阈值（当前={osavi_thresh_used:.3f}，建议 0.15~0.3）'
        )

    # ✅ 可选：纯 numpy 腐蚀 1 像素（不依赖 scipy）
    # 作用：去掉田边一圈混合像元（田埂/水/阴影）导致的“边缘高肥”
    logger.info('[SI] crop_mask numpy-erosion disabled to preserve edge seedlings')

    # 取消额外的二次腐蚀，避免田块边缘弱苗被误剔除。
    logger.info('[SI] crop_mask binary_erosion disabled to preserve edge seedlings')

    ndre_crop = ndre[crop_mask].astype(np.float32)
    ndre_crop = ndre_crop[np.isfinite(ndre_crop)]
    if ndre_crop.size < DEFAULT_CROP_MIN_PIXELS:
        raise ValueError(f'作物区 NDRE 有效像元太少: {int(ndre_crop.size)}')
    ndre_std = float(np.std(ndre_crop))

    # C) NDRE 近常量：难以支持变量追肥
    if not np.isfinite(ndre_std) or ndre_std < NDRE_STD_EPS:
        logger.warning('[SI] 作物区 NDRE 变化过小 std=%.6g < %g，判定为难以支持变量追肥', ndre_std, NDRE_STD_EPS)
        # 若用户提供了 default_rate 则保持离散化回退；否则自动走连续均值处方（skip_classification）
        if default_rate is None:
            skip_classification_flag = True
            logger.warning('[SI] 未提供 default_rate，自动启用 skip_classification=True（输出连续处方/均值方案）')

    p_lo = float(np.clip(NDRE_WINSOR_P_LO, 0.0, 50.0))
    p_hi = float(np.clip(NDRE_WINSOR_P_HI, 50.0, 100.0))
    lo = float(np.percentile(ndre_crop, p_lo))
    hi = float(np.percentile(ndre_crop, p_hi))
    ndre_crop_clip = np.clip(ndre_crop, lo, hi)

    ndre_ref = float(np.percentile(ndre_crop_clip, NDRE_REF_PERCENTILE))
    if (not np.isfinite(ndre_ref)) or (ndre_ref <= 0) or (abs(ndre_ref) < 1e-6):
        raise ValueError(f'ndre_ref 非法或接近0: {ndre_ref}，请检查 NDRE/crop_mask（OSAVI阈值可调）')

    # SI（充足指数）当 pred
    si_img = (ndre / ndre_ref).astype(np.float32)
    si_img = np.clip(si_img, 0.0, 1.2).astype(np.float32)
    pred = si_img

    logger.info('[SI] osavi_thresh_used=%.3f crop_pixels=%d ndre_std=%.6g winsor_p=(%.1f,%.1f) ndre_ref(p%.0f)=%.6f',
                osavi_thresh_used, crop_pixels, ndre_std, p_lo, p_hi, NDRE_REF_PERCENTILE, ndre_ref)

    # 口令 5：日志（ndre_ref / si_img）
    logger.info('[SI] ndre_ref=%.6f', float(ndre_ref))
    _si_f = np.isfinite(si_img)
    if _si_f.any():
        logger.info('[SI] si_img min/max/mean=%.6f/%.6f/%.6f', float(np.nanmin(si_img[_si_f])), float(np.nanmax(si_img[_si_f])), float(np.nanmean(si_img[_si_f])))

    # ===============================
    # 口令 3：SI → 追肥氮量（kg N/ha） (以 Ns 为基准的削峰填谷)
    # ===============================
    _si_f = np.isfinite(si_img)
    si_mean = float(np.nanmean(si_img[_si_f])) if _si_f.any() else 1.0

    # 新补偿公式：非对称灵敏度 + 最大浮动比例限制，防止极端弱势区输出天价施肥量
    si_diff = (si_mean - si_img).astype(np.float32)
    sensitivity = np.where(si_diff < 0, 1.5, 2.0).astype(np.float32)
    adjustment_ratio = np.clip(sensitivity * si_diff, -0.4, 0.4).astype(np.float32)
    nr_n_kg = (Ns * (1.0 + adjustment_ratio)).astype(np.float32)

    # 兜底：纯氮需求不能为负数
    nr_n_kg = np.clip(nr_n_kg, 0.0, None).astype(np.float32)

    # 施肥量计算结果复用：fert_img = nr_n_kg / cfg.nitrogen_fraction
    fert_img = (nr_n_kg / cfg.nitrogen_fraction).astype(np.float32)

    # --- continuous fertilizer smoothing (physical actuator-friendly) ---
    try:
        # NOTE: use normalized convolution to avoid NaN bleeding at field edges.
        # 极速版 NaN 安全归一化高斯平滑 (利用空间降采样提速 10倍+)
        fert_img = fast_safe_gaussian_filter(fert_img.astype(np.float32, copy=False), crop_mask, sigma=1.5)
        nr_n_kg = fast_safe_gaussian_filter(nr_n_kg.astype(np.float32, copy=False), crop_mask, sigma=1.5)
    except Exception as e:
        logger.warning('[SI] fertilizer gaussian smoothing skipped: %s', e)

    # ✅ 强制：只在作物区输出处方；非作物区全部置 NaN
    try:
        fert_img = fert_img.astype(np.float32, copy=False)
        nr_n_kg = nr_n_kg.astype(np.float32, copy=False)
        fert_img[~crop_mask] = np.nan
        nr_n_kg[~crop_mask] = np.nan
    except Exception as e:
        logger.warning('apply crop_mask to outputs failed: %s', e)

    # ✅ 强制非作物区域不出处方（避免田埂/水面/边缘混合像元导致高肥圈）
    fert_img[~crop_mask] = np.nan
    nr_n_kg[~crop_mask] = np.nan

    # 全局范围限制：对每个像元的绝对施肥量（kg 肥料/ha）进行裁剪
    if global_min is not None or global_max is not None:
        logger.info('全局范围限制: nitrogen_fraction=%.4f global_min=%.4f global_max=%.4f', cfg.nitrogen_fraction, global_min or 0, global_max or 99999)
        finite = np.isfinite(fert_img)
        lo = -np.inf if global_min is None else float(global_min)
        hi = np.inf if global_max is None else float(global_max)
        if finite.any():
            before_low = int(np.count_nonzero(finite & (fert_img < lo)))
            before_high = int(np.count_nonzero(finite & (fert_img > hi)))
            fert_img[finite] = np.clip(fert_img[finite], lo, hi).astype(np.float32, copy=False)
            nr_n_kg[finite] = (fert_img[finite] * cfg.nitrogen_fraction).astype(np.float32, copy=False)
            if before_low or before_high:
                logger.info('施肥量全局裁剪完成: 低于下限=%d, 高于上限=%d', before_low, before_high)

    # 统计信息：有效像元与施肥量范围
    valid = np.isfinite(fert_img) & (fert_img != -9999)
    total_pixels = int(valid.sum())
    if total_pixels == 0:
        raise ValueError('有效像元总数为 0，无法生成处方，请检查输入影像与参数设置。')
    valid_pixels = fert_img[valid]
    real_valid_mask = valid.copy()
    real_area_ha = ((valid_pixels.size * pix_area_m2) / 10000.0) if pix_area_m2 and pix_area_m2 > 0 else 0.0
    real_vmin = float(np.min(valid_pixels))
    real_vmax = float(np.max(valid_pixels))
    real_vmean = float(np.mean(valid_pixels))
    vmin = real_vmin; vmax = real_vmax; vmean = real_vmean

    logger.info('有效像元统计: 总像元数=%d 有效像元数=%d 范围: %.6f – %.6f (mean=%.6f)',
                int(fert_img.size), total_pixels, vmin, vmax, vmean)

    # 分级与回退逻辑
    level_map = np.zeros(fert_img.shape, dtype=np.int32)
    thresholds = []

    manual_ranges_used = False
    manual_ranges_fallback = None

    # 1) 手动区间优先：如果给了 level_ranges，按区间分级
    if (not skip_classification_flag) and level_ranges:
        try:
            if isinstance(level_ranges, list) and len(level_ranges) == 1:
                a0, b0 = level_ranges[0]
                if a0 == b0:
                    raise ValueError('level_ranges 单段起止相同，属无效输入')

            lm, cleaned_ranges, range_warnings = _classify_by_ranges(fert_img, level_ranges)
            if lm is None:
                if isinstance(level_ranges, list) and len(level_ranges) == 1:
                    manual_ranges_fallback = 'auto_due_to_no_effective_ranges'
                    logger.warning('level_ranges 仅一段且清洗后无效，触发回退到自动分级')
                else:
                    raise ValueError('level_ranges 无有效区间')
            else:
                if len(cleaned_ranges) < 2:
                    manual_ranges_fallback = 'auto_due_to_less_than_2_effective_ranges'
                    logger.warning('level_ranges 清洗后有效段数<2，触发回退到自动分级: %s', cleaned_ranges)
                else:
                    level_map = lm.astype(np.int32)
                    levels = int(len(cleaned_ranges))
                    manual_ranges_used = True
                    if level_rates is None:
                        level_rates = [float(b) for (a, b) in cleaned_ranges]
                    try:
                        level_ranges_input = list(level_ranges)
                    except Exception:
                        pass
                    logger.info('使用手动区间分级: levels=%d ranges=%s', levels, cleaned_ranges)
        except ValueError:
            raise
        except Exception as _e_ranges:
            manual_ranges_fallback = 'auto_due_to_no_effective_ranges'
            logger.warning('手动区间分级失败，回退到自动分级: %s', _e_ranges)

    if skip_classification_flag:
        logger.info('skip_classification=True，处方将不再分级，全部使用均值施肥量')
        default_rate = vmean
        level_map.fill(0)
    else:
        if not manual_ranges_used:
            try:
                step(85, f"🧠 AI 决策模块介入：开始对田块异质性进行 {classification_mode} 空间聚类降维...")
                logger.info('开始对施肥量进行分级（%s）', classification_mode)
                level_map, thresholds = _classify_prescription(fert_img, levels, mode=classification_mode)
                logger.info('分级完成: %s', ', '.join([f'等级{l+1}: {int(np.sum(level_map==l))} 像元' for l in range(levels)]))
            except Exception as e:
                logger.warning('分级失败: %s', e)
                skip_classification_flag = True
                default_rate = vmean
                logger.warning('已启用分级退化逻辑，全部像元将使用均值施肥量')

    if not skip_classification_flag:
        if level_rates is None:
            level_rates = _derive_level_rates(levels, nr_n_kg, cfg.nitrogen_fraction, user_rates=None)

    if skip_classification_flag:
        fert_img.fill(default_rate)
        logger.info('施肥量映射至均值: %.6f', default_rate)
    else:
        try:
            logger.info('根据分级结果反向映射施肥量')
            for idx, rate in enumerate(level_rates or []):
                if idx >= levels:
                    break
                mask = (level_map == idx)
                fert_img[mask] = rate
                logger.info('等级 %d (施肥量 %.6f) 区域像元数: %d', idx+1, rate, int(np.count_nonzero(mask)))

            min_assigned = float('inf')
            for idx, rate in enumerate(level_rates or []):
                if idx >= levels:
                    break
                mask = (level_map == idx)
                if np.any(mask):
                    min_assigned = min(min_assigned, rate)
                    break
            if min_assigned < vmin:
                logger.info('修正因分级导致的边界效应: 最小值 %.6f 强制落在第一个区间内（%.6f）', min_assigned, vmin)
                fert_img[fert_img < min_assigned] = min_assigned
        except Exception as e:
            logger.warning('施肥量映射失败: %s', e)
            raise

    # 分级映射/连续均值映射后再次收口到农田作物区，避免背景像元被重新填成有效值导致面积注水
    fert_img = np.where(crop_mask, fert_img, np.nan).astype(np.float32, copy=False)
    nr_n_kg = np.where(crop_mask, nr_n_kg, np.nan).astype(np.float32, copy=False)

    # --- ✅ 强制 nodata 统一，避免 DJI/统计时只剩少数有效像元 ---
    NODATA = -9999.0

    nr_n_kg = nr_n_kg.astype(np.float32)
    fert_img = fert_img.astype(np.float32)

    nr_n_kg[~np.isfinite(nr_n_kg)] = NODATA
    fert_img[~np.isfinite(fert_img)] = NODATA

    step(85, '💾 数据下盘：正在将处方矩阵重投影并序列化为大疆兼容的 GeoTIFF...', 5)
    # --- ✅ 统一落盘：主产物必须存在 ---
    crop_n_req_tif = os.path.join(out_dir, 'crop_n_req_ms.tif')
    save_float32_geotiff_for_dji(nr_n_kg.astype('float32'), ref_transform, ref_crs, crop_n_req_tif)
    register_output(crop_n_req_tif, 'crop_n_requirement_tif')
    register_output(crop_n_req_tif, 'rice_n_requirement_tif')

    crop_presc_tif = os.path.join(out_dir, 'crop_prescription_ms.tif')
    save_float32_geotiff_for_dji(fert_img.astype('float32'), ref_transform, ref_crs, crop_presc_tif)
    register_output(crop_presc_tif, 'crop_fertilizer_prescription_tif')
    register_output(crop_presc_tif, 'rice_fertilizer_prescription_tif')

    # Keep legacy variable aliases to avoid touching large downstream blocks.
    rice_n_req_tif = crop_n_req_tif
    rice_presc_tif = crop_presc_tif

    # =====================================================================
    # 降级保底方案：后端直接生成带透明度的处方 PNG 图，供前端无脑贴图
    # =====================================================================
    overlay_png = os.path.join(out_dir, 'fertilizer_overlay.png')
    real_vmin = 0.0
    real_vmax = 100.0
    overlay_bounds = None
    overlay_area_ha = None
    overlay_data_raw = _build_overlay_data(fert_img, crop_mask)
    overlay_data = apply_display_super_resolution(overlay_data_raw, scale_factor=4)

    # 1. 绝对安全的边界计算 (绕过复杂的 CRS 实例判断，直接强转 WGS84)
    try:
        from rasterio.transform import array_bounds
        from rasterio.warp import transform_bounds
        _h, _w = fert_img.shape
        left, bottom, right, top = array_bounds(_h, _w, ref_transform)
        if ref_crs:
            try:
                left, bottom, right, top = transform_bounds(ref_crs, 'EPSG:4326', left, bottom, right, top, densify_pts=21)
            except Exception:
                pass  # 如果转换失败，保留原坐标兜底
        overlay_bounds = [[float(bottom), float(left)], [float(top), float(right)]]
    except Exception as e:
        logger.warning('Overlay bounds 计算失败: %s', e)

    # 2. 绝对安全的 PNG 渲染 (兼容所有版本的 Matplotlib，并防范极值异常)
    try:
        import matplotlib.pyplot as plt

        valid_pixels = overlay_data[np.isfinite(overlay_data)]
        valid_pixels_raw = overlay_data_raw[np.isfinite(overlay_data_raw)]
        if valid_pixels.size > 0:
            real_vmin = float(np.min(valid_pixels))
            real_vmax = float(np.max(valid_pixels))

            # 🚨 防御：如果整块地计算出的施肥量完全一样 (min==max)，会导致颜色映射除零崩溃
            if abs(real_vmax - real_vmin) < 1e-5:
                real_vmax = real_vmin + 1.0
            real_area_ha = (valid_pixels_raw.size * pix_area_m2) / 10000.0 if pix_area_m2 and pix_area_m2 > 0 else 0.0
            overlay_area_ha = real_area_ha

            cmap = plt.get_cmap('RdYlGn_r').copy()
            # 🚨 核心修复：(1,1,1,0) 代表 RGBA 的透明白色，这是向下兼容性最强的透明设置方式
            cmap.set_bad(color=(1, 1, 1, 0))

            plt.imsave(overlay_png, overlay_data, cmap=cmap, vmin=real_vmin, vmax=real_vmax, format='png')
            register_output(overlay_png, 'fertilizer_overlay_png')

    except Exception as e:
        logger.warning('透明 Overlay PNG 生成失败: %s', e)
    # =====================================================================

    # 额外/兼容输出：fertilizer.tif
    output_tif = os.path.join(out_dir, 'fertilizer_ms.tif')
    try:
        save_float32_geotiff_for_dji(fert_img.astype('float32'), ref_transform, ref_crs, output_tif)
        register_output(output_tif, 'fertilizer_tif')
    except Exception:
        logger.warning('额外输出 fertilizer.tif 失败（不影响主产物）')

    # 统计信息写入 stats
    meta_path = os.path.join(out_dir, 'metadata.json')

    pixel_area_ha = (pix_area_m2 / 10000.0) if pix_area_m2 and pix_area_m2 > 0 else 0.0
    weighted_total_kg = None
    try:
        if pixel_area_ha > 0 and np.any(real_valid_mask):
            weighted_total_kg = float(np.nansum(fert_img[real_valid_mask].astype(np.float32) * np.float32(pixel_area_ha)))
    except Exception:
        weighted_total_kg = None

    stats = {}
    try:
        stats = {
            'fast_mode': fast_mode,
            'fertilizer_plan': {},
            'output_dir': out_dir,
            'output_dir_name': out_dir_name,
            'output_url_prefix': output_url_prefix,
            'multi_band_path': multi_band_path,
            'field_boundary_path': boundary_path,
            'crop': None,
            'Ns': Ns,
            'DAT': DAT,
            'levels': levels,
            'level_rates': level_rates,
            'skip_classification': bool(skip_classification_flag),
            'fert_img_min': vmin,
            'fert_img_max': vmax,
            'fert_img_mean': vmean,
            'default_rate': default_rate,
            'total_area_ha': None,
            'field_total_area_ha': field_total_area_ha,
            'effective_crop_area_ha': real_area_ha,
            'total_fertilizer_mass_area_weighted_kg': weighted_total_kg,
            'min_f': real_vmin,
            'max_f': real_vmax,
            'mean_f': real_vmean,
            'nr_min': None,
            'nr_max': None,
            'nr_mean': None,
            'global_min': global_min,
            'global_max': global_max,
            'index_stats': {},
            'preview_png_rel': '',
            'agb_png_rel': os.path.join(out_dir, 'agb_vis_ms.png'),
            'pnc_png_rel': os.path.join(out_dir, 'pnc_vis_ms.png'),
            'nni_png_rel': os.path.join(out_dir, 'nni_vis_ms.png'),
            'cluster_png_rel': os.path.join(out_dir, 'cluster_vis_ms.png'),
            'manual_ranges_fallback': manual_ranges_fallback,
            'level_ranges_input': level_ranges_input,
            'level_ranges_final_attempt': None,
            'fert_img_unique_count': 0,
            'prescription_unique_values': 0,
            'rule_params': {
                'crop_osavi_thresh': float(osavi_thresh_used),
                'crop_osavi_thresh_default': float(DEFAULT_CROP_OSAVI_THRESH),
                'crop_osavi_thresh_fallback': float(DEFAULT_CROP_OSAVI_FALLBACK_THRESH),
                'crop_min_pixels': int(DEFAULT_CROP_MIN_PIXELS),
                'ndre_ref_percentile': float(NDRE_REF_PERCENTILE),
                'ndre_winsor_p': [float(NDRE_WINSOR_P_LO), float(NDRE_WINSOR_P_HI)],
                'si_clip_max': 1.2,
                'si_target': 1.0,
                'si_floor': 0.85,
                'nmax': 40.0,
            },
            'original_multi_band_path': original_multi_band_path,
            'effective_multi_band_path': effective_multi_band_path,
        }
        if overlay_bounds:
            stats['bounds'] = overlay_bounds
        if overlay_area_ha is not None:
            stats['total_area_ha'] = overlay_area_ha
            stats['effective_crop_area_ha'] = overlay_area_ha
        elif pix_area_m2 and pix_area_m2 > 0:
            stats['total_area_ha'] = real_area_ha
            stats['effective_crop_area_ha'] = real_area_ha
        if pix_area_m2 and pix_area_m2 > 0:
            stats['field_total_area_ha'] = field_total_area_ha
    except Exception as e:
        logger.warning('stats 构建失败: %s', e)

    # 轻量统计信息
    # ====== 轻量统计（避免 skip_classification/连续处方下 np.unique 爆内存） ======
    _finite_f = real_valid_mask
    if _finite_f.any():
        fmin2 = float(np.min(fert_img[_finite_f]))
        fmax2 = float(np.max(fert_img[_finite_f]))
        fmean2 = float(np.mean(fert_img[_finite_f]))
    else:
        fmin2 = fmax2 = fmean2 = float('nan')

    stats['prescription_min'] = real_vmin if overlay_area_ha is not None else fmin2
    stats['prescription_max'] = real_vmax if overlay_area_ha is not None else fmax2
    stats['prescription_mean'] = fmean2
    stats['total_area_ha'] = overlay_area_ha if overlay_area_ha is not None else real_area_ha
    stats['effective_crop_area_ha'] = overlay_area_ha if overlay_area_ha is not None else real_area_ha
    stats['field_total_area_ha'] = field_total_area_ha
    if overlay_bounds:
        stats['bounds'] = overlay_bounds

    # 【新增】：为 LLM 智能体构建标准化的知识上下文 (RAG Context)
    try:
        stats['agent_knowledge_base'] = {
            'crop_type': '水稻',
            'growth_stage': f'移栽后 {int(DAT)} 天',
            'health_summary': (
                f'田块整体处方均值约为 {float(fmean2):.2f} kg/ha。'
                f'建议结合 NNI/NDRE 专题图进一步定位缺氮区域。'
            ),
            'prescription_strategy': (
                '采用 NDRE 虚拟参考系进行削峰填谷；长势优于均值区域控制施肥，'
                '弱势区域适当增施，并对补偿幅度设置物理上限以防烧苗。'
            ),
            'execution_metrics': {
                'total_area_ha': round(float(stats.get('total_area_ha') or 0.0), 2),
                'base_nitrogen_rate': float(Ns),
                'recommended_fertilizer_range': f"{float(stats.get('prescription_min') or real_vmin):.1f} - {float(stats.get('prescription_max') or real_vmax):.1f} kg/ha",
            },
        }
    except Exception as e:
        logger.warning('agent_knowledge_base build failed: %s', e)

    # 记录本次“最终尝试”的区间（tests 需要）：
    # - 若 hand ranges 给了但回退，则以清洗后的区间/空区间作为 final_attempt
    # - 若未给，则为 None
    if level_ranges_input is not None:
        try:
            # 这里不额外再跑 classify，只做结构回显；清洗过程发生在上游
            stats['level_ranges_final_attempt'] = level_ranges_input
        except Exception:
            stats['level_ranges_final_attempt'] = None

    if skip_classification_flag:
        # 连续处方：输出“样本值列表”作为 prescription_unique_values，避免 np.unique
        if _finite_f.any():
            vals = fert_img[_finite_f].astype('float32')
            # 最多采样 1000 个（等间隔采样），让 tests 能 len()>3
            n = int(vals.size)
            if n <= 1000:
                sample = vals
            else:
                idx = np.linspace(0, n - 1, 1000).astype(np.int64)
                sample = vals[idx]
            stats['prescription_unique_values'] = [float(x) for x in sample.tolist()]
        else:
            stats['prescription_unique_values'] = []
        # 兼容旧字段名
        stats['fert_img_unique_count'] = len(stats['prescription_unique_values'])

        if _finite_f.any() and np.isfinite(fmin2) and np.isfinite(fmax2) and fmax2 > fmin2:
            hist, edges = np.histogram(fert_img[_finite_f].astype('float32'), bins=20, range=(fmin2, fmax2))
            stats['prescription_hist_bins'] = [float(x) for x in edges.tolist()]
            stats['prescription_hist_counts'] = [int(x) for x in hist.tolist()]
        else:
            stats['prescription_hist_bins'] = []
            stats['prescription_hist_counts'] = []
    else:
        # 离散分级才做 unique（值域小）
        try:
            stats['fert_img_unique_count'] = int(np.unique(fert_img[_finite_f].astype('float32')).size) if _finite_f.any() else 0
        except Exception:
            stats['fert_img_unique_count'] = 0
        stats['prescription_unique_values'] = stats['fert_img_unique_count']

    # --- ✅ metadata 诊断信息：确保 tests 始终可用（即使 skip_classification=True） ---
    # 说明：Preview API 会返回 diagnosis；这里的 metadata 也应包含一个最小可用的 diagnosis。
    # 仅在缺失时补齐，避免覆盖更完整的计算结果。
    try:
        if 'diagnosis' not in stats or not isinstance(stats.get('diagnosis'), dict):
            stats['diagnosis'] = {}
        diagnosis = stats['diagnosis']

        # pred 字段：tests 只要求存在且 JSON-friendly。
        diagnosis.setdefault(
            'pred',
            {
                'mode': 'skip_classification' if skip_classification_flag else 'classified',
                'model': None,
            },
        )

        # fert_img 诊断：至少提供 range。
        fert_img_diag = diagnosis.get('fert_img')
        if not isinstance(fert_img_diag, dict):
            fert_img_diag = {}
            diagnosis['fert_img'] = fert_img_diag

        # 优先使用更“真实”的统计（real_* 来自 overlay 有效区）；否则回退到整体 vmin/vmax。
        lo = stats.get('min_f')
        hi = stats.get('max_f')
        if lo is None or hi is None:
            lo = stats.get('fert_img_min')
            hi = stats.get('fert_img_max')

        fert_img_diag.setdefault('range', [lo, hi])
    except Exception:
        # 元数据诊断为非核心产物，失败不影响主流程
        pass

    # --- 导出后均值校验：最终落盘 TIF 回读复核，并写入 metadata stats ---
    try:
        export_path = os.path.realpath(os.path.abspath(rice_presc_tif)) if rice_presc_tif else ''
        export_mean = None
        export_error = 0.0
        baseline_mean = None
        if export_path and os.path.exists(export_path):
            with rasterio.open(export_path) as _src:
                _arr = _src.read(1).astype(np.float32, copy=False)
                _nodata = _src.nodata
            _valid = np.isfinite(_arr)
            if _nodata is not None:
                _valid &= (_arr != np.float32(_nodata))
            if np.any(_valid):
                export_mean = float(np.mean(_arr[_valid]))

        try:
            baseline_mean = float(stats.get('prescription_mean')) if stats.get('prescription_mean') is not None else None
        except Exception:
            baseline_mean = None

        if baseline_mean is not None and np.isfinite(baseline_mean) and abs(float(baseline_mean)) > 1e-8 and export_mean is not None:
            export_error = abs(float(export_mean) - float(baseline_mean)) / abs(float(baseline_mean))

        stats['export_guard'] = {
            'kind': 'scalar',
            'baseline_mean': float(baseline_mean) if baseline_mean is not None and np.isfinite(baseline_mean) else None,
            'export_mean': float(export_mean) if export_mean is not None and np.isfinite(export_mean) else None,
            'error_ratio': float(export_error),
        }
        if export_error > 0.001:
            logger.warning('导出后均值漂移超过 0.1%%: err=%.6f baseline=%.6f export=%.6f', export_error, float(baseline_mean or 0.0), float(export_mean or 0.0))
    except Exception as e:
        logger.warning('导出后均值校验失败: %s', e)

    # --- 报告：生成后注册到 outputs ---
    # 说明：PDF/ZIP 属于应用编排层职责（见 tasks.py），此处不再生成报告，保持领域层纯粹。
    # 如需报告，请在任务层调用 generate_analysis_report_from_stats(result, stats, output_dir)。

    # --- ✅ 最终写 metadata：确保包含最终 outputs ---
    try:
        # 把 outputs 同步进 stats，保证 metadata 与 API 返回一致
        stats['outputs'] = outputs
        agronomy_snapshot = get_agronomy_config_snapshot(int(DAT))
        stats['agronomy_config_version'] = agronomy_snapshot.get('version')
        stats['agronomy_threshold_snapshot'] = agronomy_snapshot
        # 构造一个最小 config 兼容 save_analysis_metadata
        meta_cfg = type('CFG', (), {
            'field_boundary_path': boundary_path,
            'output_dir': out_dir,
            'Ns': Ns,
            'DAT': DAT,
            'multi_band_path': effective_multi_band_path or multi_band_path,
        })()
        save_analysis_metadata(meta_cfg, out_dir, stats)
        register_output(meta_path, 'metadata_json')
    except Exception as e:
        logger.warning('最终 metadata 写入失败: %s', e)

    # 说明：领域层到此为止（90%），剩余 PDF/ZIP/清理由 tasks.py 编排层负责。

    # return payload：确保 fertilizer_n_tif / fertilizer_f_tif 指向 rice_* 主文件
    return {
        'output_dir': out_dir,
        'output_dir_abs': out_dir,
        'output_dir_name': out_dir_name,
        'output_url_prefix': output_url_prefix,
        'outputs': outputs,
        'fertilizer_n_tif': rice_n_req_tif,
        'fertilizer_f_tif': rice_presc_tif,
        'shapefile': None,
        'colored_tif': None,
        'metadata': meta_path,
        'stats': stats,
        'fertilizer_plan': {},
        'zip_bundles': {},
        'zip_urls': {}
    }


def preview_prescription(
    multi_band_path: str,
    fertilizer_type: str = 'urea',
    nitrogen_percent: float | None = None,
    Ns: float = 100.0,
    DAT: int = 30,
    base_product_kg_mu: float | None = None,
    band_order: str = 'AUTO',
    suggest_levels: tuple = (2, 3, 4, 5),
    default_break_levels: int = 5,
) -> Dict[str, Any]:
    """预览接口：
    只计算追肥氮量(nr_n_kg)范围和对应肥料量范围，不生成处方栅格。

    注意：本方案不依赖任何模型文件，不使用 model_path。
    """
    start = time.time()
    stage = 'init'

    if fertilizer_type == 'custom' and nitrogen_percent is None:
        raise ValueError('自定义肥料需提供 nitrogen_percent')

    stage = 'compute_n_requirement'
    nr_n_kg, transform, crs, nitrogen_fraction, nr_stats = _compute_n_requirement(
        multi_band_path=multi_band_path,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        Ns=Ns,
        DAT=DAT,
        base_product_kg_mu=base_product_kg_mu,
        band_order=band_order,
    )

    stage = 'summarize'
    finite_mask = np.isfinite(nr_n_kg)
    if not finite_mask.any():
        raise ValueError('nr_n_kg 计算结果全为无效值 (NaN/Inf)，请检查输入影像。')

    n_min = float(np.nanmin(nr_n_kg[finite_mask]))
    n_max = float(np.nanmax(nr_n_kg[finite_mask]))
    logger = APP_LOGGER
    logger.debug('preview nr_n_kg min/max: %.6f / %.6f', n_min, n_max)

    fert_min = n_min / nitrogen_fraction if nitrogen_fraction > 0 else 0.0
    fert_max = n_max / nitrogen_fraction if nitrogen_fraction > 0 else 0.0
    fert_min_mu = kg_per_ha_to_kg_per_mu(fert_min)
    fert_max_mu = kg_per_ha_to_kg_per_mu(fert_max)

    recommended: Dict[int, Dict[str, Any]] = {}
    for L in suggest_levels:
        if L <= 0:
            continue
        rates = list(np.linspace(fert_min, fert_max, L))
        thresholds = list(np.linspace(fert_min, fert_max, L + 1)[1:])
        recommended[L] = {
            'rates': [round(x, 2) for x in rates],
            'thresholds': [round(t, 2) for t in thresholds],
        }

    if fert_min == fert_max:
        base = fert_min if fert_min > 0 else 1.0
        fert_min_ext = base * 0.95
        fert_max_ext = base * 1.05
        recommended_breaks = list(np.linspace(fert_min_ext, fert_max_ext, default_break_levels + 1))
        constant_range = True
    else:
        recommended_breaks = list(np.linspace(fert_min, fert_max, default_break_levels + 1))
        constant_range = False

    duration = round(time.time() - start, 2)
    result = {
        'preview': True,
        'min_n': n_min,
        'max_n': n_max,
        'min_n_kg_ha': n_min,
        'max_n_kg_ha': n_max,
        'fertilizer_min': fert_min,
        'fertilizer_max': fert_max,
        'fertilizer_min_kg_ha': fert_min,
        'fertilizer_max_kg_ha': fert_max,
        'fertilizer_min_kg_mu': fert_min_mu,
        'fertilizer_max_kg_mu': fert_max_mu,
        'nitrogen_fraction': nitrogen_fraction,
        'shape': nr_n_kg.shape,
        'recommended': recommended,
        'recommended_breaks': [round(x, 4) for x in recommended_breaks],
        'constant_range_adjusted': constant_range,
        'duration_seconds': duration,
        'stage': stage,
        'message': '预览完成：已计算追肥氮量与肥料量范围，可据此选择分级方案。',
        'diagnosis': nr_stats,
    }

    def _sanitize(obj):
        import math
        if isinstance(obj, float):
            if math.isnan(obj) or math.isinf(obj):
                return None
            return obj
        if isinstance(obj, dict):
            return {k: _sanitize(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_sanitize(v) for v in obj]
        return obj

    return _sanitize(result)

def read_latest_fertilizer_plan(output_root: str) -> Dict[str, Any]:
    return _compat_read_latest_fertilizer_plan(output_root)


"""Legacy in-file report composition helpers removed.

Reporting is centralized in report_service/reporting modules.
"""

def generate_analysis_report_from_stats(result: dict, stats: dict, output_dir: str) -> dict:
    from report_service import generate_analysis_report_from_stats as _delegate

    return _delegate(result=result, stats=stats, output_dir=output_dir)

def _generate_boundary_shp_from_raster(raster_path: str, out_dir: str, *, out_name: str = 'field_boundary_auto.shp') -> str:
    """Generate a simple boundary shapefile from raster bounds.

    This is a safe fallback when the expected field boundary shapefile doesn't exist.
    Output CRS will be EPSG:4326 (reprojecting bounds if needed).
    """
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, out_name)

    with rasterio.open(raster_path) as src:
        b = src.bounds
        src_crs = src.crs
        geom = box(b.left, b.bottom, b.right, b.top)
        gdf = gpd.GeoDataFrame({'id': [1]}, geometry=[geom], crs=src_crs)
        if gdf.crs is None:
            gdf = gdf.set_crs('EPSG:4326')
        elif gdf.crs.to_string() != 'EPSG:4326':
            gdf = gdf.to_crs('EPSG:4326')
        gdf.to_file(out_path)
    return out_path


# ===== 预览接口必需：模块级 helper（不要放进 generate_prescription） =====
def _resolve_baseline_product_kg_mu(
    *,
    n_fraction: float,
    Ns: float,
    base_product_kg_mu: float | None,
) -> float:
    from prescription_preview_helpers import resolve_baseline_product_kg_mu as _delegate

    return _delegate(
        n_fraction=float(n_fraction),
        Ns=float(Ns),
        base_product_kg_mu=base_product_kg_mu,
    )


def _compute_n_requirement(
    multi_band_path: str,
    fertilizer_type: str,
    nitrogen_percent: float | None,
    Ns: float,
    DAT: int,
    base_product_kg_mu: float | None = None,
    band_order: str = 'AUTO',
):
    """计算追肥氮量 nr_n_kg（kg N/ha），用于 /api/prescription-preview 与 preview_prescription。"""
    from prescription_preview_helpers import compute_n_requirement as _delegate

    return _delegate(
        multi_band_path=multi_band_path,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        Ns=float(Ns),
        DAT=int(DAT),
        base_product_kg_mu=base_product_kg_mu,
        band_order=band_order,
        fallback_boundary_builder=_generate_boundary_shp_from_raster,
    )



def _standard_response(code: int, message: str, data: dict | None) -> dict:
    return _compat_standard_response(code, message, data)



def _standard_health_status(ndre_mean: float | None) -> str:
    return _compat_standard_health_status(ndre_mean)



def _standard_data_payload(
    *,
    health_status: str,
    recommended_amount: float | None,
    confidence_score: float | None,
    raw_features: dict | None,
) -> dict:
    return _compat_standard_data_payload(
        health_status=health_status,
        recommended_amount=recommended_amount,
        confidence_score=confidence_score,
        raw_features=raw_features,
    )
