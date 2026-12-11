from __future__ import annotations

import os
import json
from typing import Any

import rasterio
from fastapi import File, Form, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from rasterio.crs import CRS
from rasterio.features import geometry_window
from rasterio.mask import mask as rio_mask
from rasterio.warp import transform_geom
from shapely.geometry import mapping as shp_mapping
from shapely.geometry import shape as shp_shape

from file_utils import build_zip_from_files


class AOIExtractReq(BaseModel):
    file_id: str = Field(..., description='上传阶段返回的 file_id')
    aoi_geojson: dict[str, Any] = Field(..., description='WGS84 AOI 多边形（GeoJSON Polygon/MultiPolygon）')
    scale_factor: int = Field(2, description='SR 放大倍数')
    export_format: str = Field('geojson', description="导出格式：'shp' 或 'geojson'")
    regularization_preset: str = Field('standard')
    opening_iterations: int = Field(3)
    min_area_ratio: float = Field(0.01)
    max_area_ratio: float = Field(0.10)
    compactness_min: float = Field(0.16)
    elongation_max: float = Field(8.0)
    rectangularity_min: float = Field(0.40)
    edge_texture_factor: float = Field(0.58)
    veg_mask_percentile: float | None = Field(None, description='植被先验分位阈值，建议 50~70')
    sam_veg_keep_ratio: float | None = Field(None, description='SAM与植被先验交集最小保留率，建议 0.4~0.7')


def register_aoi_extract_routes(app: Any, deps: dict[str, Any]) -> None:
    """Register AOI extraction routes extracted from web_app."""

    internal_tag = deps['internal_tag']
    ext_tag = deps['ext_tag']
    logger = deps['logger']
    progress_manager = deps['progress_manager']

    api_ok = deps['api_ok']
    api_err = deps['api_err']
    parse_tagged_error = deps['parse_tagged_error']
    prescription_error_cls = deps['prescription_error_cls']

    cleanup_aoi_stage_dirs = deps['cleanup_aoi_stage_dirs']
    aoi_stage_dir = deps['aoi_stage_dir']
    aoi_max_window_wh = deps['aoi_max_window_wh']
    save_upload_file_async = deps['save_upload_file_async']

    input_base_str = deps['input_base_str']
    output_base_str = deps['output_base_str']
    output_url_prefix = deps['output_url_prefix']

    collect_shapefile_sidecar_rels = deps['collect_shapefile_sidecar_rels']
    resolve_sr_result_links = deps['resolve_sr_result_links']
    download_url = deps['download_url']

    @app.post(
        '/api/extract-boundary-sr-aoi',
        tags=[internal_tag],
        summary='按 AOI 提取田块边界',
        description='基于已上传影像和 AOI，执行局部超分与边界提取，返回矢量下载信息。',
    )
    async def api_extract_boundary_sr_aoi(req: AOIExtractReq):
        """阶段2：按 AOI 局部读取 + SR/SAM 提取，避免全图 OOM。"""
        task_id = progress_manager.create_task()
        cleanup_aoi_stage_dirs()
        try:
            fmt = str(req.export_format or 'geojson').strip().lower()
            if fmt not in ('shp', 'geojson'):
                return api_err(400, 'PARAM_INVALID', "export_format 必须是 'shp' 或 'geojson'")

            stage_dir = aoi_stage_dir(req.file_id)
            meta_path = os.path.join(stage_dir, 'meta.json')
            if not os.path.isfile(meta_path):
                return api_err(404, 'NOT_FOUND', 'file_id 不存在或已过期，请重新上传。')
            with open(meta_path, 'r', encoding='utf-8') as f:
                meta = json.load(f)

            src_path = str(meta.get('source_path') or '')
            if not src_path or not os.path.isfile(src_path):
                return api_err(404, 'NOT_FOUND', '原始影像不存在或已清理，请重新上传。')

            aoi_geo = req.aoi_geojson
            if isinstance(aoi_geo, dict) and str(aoi_geo.get('type', '')).lower() == 'feature':
                aoi_geo = aoi_geo.get('geometry') or {}
            if isinstance(aoi_geo, dict) and str(aoi_geo.get('type', '')).lower() == 'featurecollection':
                feats = aoi_geo.get('features') or []
                aoi_geo = (feats[0] or {}).get('geometry') if feats else {}
            aoi_obj = shp_shape(aoi_geo)
            if aoi_obj.is_empty:
                return api_err(400, 'PARAM_INVALID', 'AOI 几何为空。')

            output_dir = os.path.join(output_base_str, f'sr_task_{task_id}')
            os.makedirs(output_dir, exist_ok=True)
            aoi_tif_path = os.path.join(output_dir, f'{req.file_id}_aoi_crop.tif')

            with rasterio.open(src_path) as src:
                src_crs = src.crs
                if src_crs is None:
                    return api_err(400, 'PARAM_INVALID', '输入影像缺少 CRS，无法执行 AOI 坐标转换。')

                aoi_geom_in_src = transform_geom(CRS.from_epsg(4326), src_crs, shp_mapping(aoi_obj), precision=9)

                try:
                    win = geometry_window(src, [aoi_geom_in_src], pad_x=0, pad_y=0)
                except Exception:
                    return api_err(400, 'PARAM_INVALID', 'AOI 与影像无重叠，请重新框选。')

                max_w, max_h = aoi_max_window_wh()
                if int(win.width) > max_w or int(win.height) > max_h:
                    return api_err(
                        400,
                        'PARAM_INVALID',
                        f'您框选的区域过大（约 {int(win.width)}x{int(win.height)} 像素），请缩小范围后重试。',
                    )

                crop_data, crop_transform = rio_mask(src, [aoi_geom_in_src], crop=True, nodata=src.nodata)
                if crop_data.size <= 0 or crop_data.shape[1] <= 0 or crop_data.shape[2] <= 0:
                    return api_err(400, 'PARAM_INVALID', 'AOI 裁剪结果为空，请重新框选。')

                profile = src.profile.copy()
                profile.update(
                    {
                        'height': int(crop_data.shape[1]),
                        'width': int(crop_data.shape[2]),
                        'transform': crop_transform,
                        'count': int(crop_data.shape[0]),
                    }
                )
                with rasterio.open(aoi_tif_path, 'w', **profile) as dst:
                    dst.write(crop_data)

            from vector_extraction import process_sr_and_extract_vector

            result_paths = await run_in_threadpool(
                process_sr_and_extract_vector,
                input_tif=aoi_tif_path,
                output_dir=output_dir,
                scale_factor=max(1, int(req.scale_factor)),
                regularization_preset=str(req.regularization_preset or 'standard'),
                opening_iterations=int(req.opening_iterations),
                min_area_ratio=float(req.min_area_ratio),
                max_area_ratio=float(req.max_area_ratio),
                compactness_min=float(req.compactness_min),
                elongation_max=float(req.elongation_max),
                rectangularity_min=float(req.rectangularity_min),
                edge_texture_factor=float(req.edge_texture_factor),
                veg_mask_percentile=req.veg_mask_percentile,
                sam_veg_keep_ratio=req.sam_veg_keep_ratio,
            )

            links = resolve_sr_result_links(
                result_paths,
                output_base_str=output_base_str,
                output_url_prefix=output_url_prefix,
            )
            sr_tif_rel = links.get('sr_tif_rel') or ''
            shp_rel = links.get('shp_rel') or ''
            geojson_rel = links.get('geojson_rel') or ''
            diag_geojson_rel = links.get('diag_geojson_rel') or ''
            if not sr_tif_rel or not geojson_rel:
                raise prescription_error_cls('AOI_OUTPUT_PATH_INVALID', 'AOI 提取产物路径异常，无法生成下载链接。')

            boundary_download_url = ''
            shp_zip_url = ''
            if fmt == 'shp':
                shp_rels = collect_shapefile_sidecar_rels(output_dir, str(result_paths.get('boundary_shp_path') or ''))
                if not shp_rels:
                    raise prescription_error_cls('AOI_SHAPEFILE_SIDECAR_MISSING', '未找到 Shapefile 侧车文件，无法打包。')
                zip_rel = f'sr_task_{task_id}/boundary_shapefile.zip'
                zip_abs = os.path.join(output_base_str, zip_rel.replace('/', os.sep))
                build_zip_from_files(output_dir, sorted(set(shp_rels)), zip_abs)
                boundary_download_url = download_url(zip_rel)
                shp_zip_url = download_url(zip_rel)
            else:
                boundary_download_url = download_url(geojson_rel)

            data = {
                'task_id': task_id,
                'file_id': req.file_id,
                'aoi_window_size': {'width': int(win.width), 'height': int(win.height)},
                'scale_factor': int(result_paths.get('scale_factor') or req.scale_factor),
                'requested_scale_factor': int(result_paths.get('requested_scale_factor') or req.scale_factor),
                'sr_cap_applied': bool(result_paths.get('sr_cap_applied', False)),
                'regularization_preset': str(result_paths.get('regularization_preset') or req.regularization_preset),
                'opening_iterations': int(result_paths.get('opening_iterations') or req.opening_iterations),
                'min_area_ratio': float(result_paths.get('min_area_ratio') or req.min_area_ratio),
                'max_area_ratio': float(result_paths.get('max_area_ratio') or req.max_area_ratio),
                'compactness_min': float(result_paths.get('compactness_min') or req.compactness_min),
                'elongation_max': float(result_paths.get('elongation_max') or req.elongation_max),
                'rectangularity_min': float(result_paths.get('rectangularity_min') or req.rectangularity_min),
                'edge_texture_factor': float(result_paths.get('edge_texture_factor') or req.edge_texture_factor),
                'veg_mask_percentile': float(result_paths.get('veg_mask_percentile') or 60.0),
                'sam_veg_keep_ratio': float(result_paths.get('sam_veg_keep_ratio') or 0.50),
                'veg_threshold_value': result_paths.get('veg_threshold_value'),
                'scene_profile_source': str(result_paths.get('scene_profile_source') or ''),
                'scene_profile': str(result_paths.get('scene_profile') or ''),
                'scene_profile_label': str(result_paths.get('scene_profile_label') or ''),
                'scene_profile_reason': str(result_paths.get('scene_profile_reason') or ''),
                'scene_threshold_mode': str(result_paths.get('scene_threshold_mode') or ''),
                'scene_month_detected': result_paths.get('scene_month_detected'),
                'scene_mean_greenness': result_paths.get('scene_mean_greenness'),
                'auto_veg_mask_percentile': result_paths.get('auto_veg_mask_percentile'),
                'auto_sam_veg_keep_ratio': result_paths.get('auto_sam_veg_keep_ratio'),
                'export_format': fmt,
                'field_count': int(result_paths.get('field_count') or 0),
                'sam_enabled': bool(result_paths.get('sam_enabled', False)),
                'sam_message': str(result_paths.get('sam_message', '')),
                'sam_filter_stats': result_paths.get('sam_filter_stats') or {},
                'farmland_prior_pixels': int(result_paths.get('farmland_prior_pixels') or 0),
                'valid_pixels': int(result_paths.get('valid_pixels') or 0),
                'sr_tif_url': links.get('sr_tif_url') or download_url(sr_tif_rel),
                'boundary_download_url': boundary_download_url,
                'preview_geojson_url': links.get('geojson_url') or download_url(geojson_rel),
                'diagnostic_geojson_url': links.get('diag_geojson_url') or download_url(diag_geojson_rel),
                'diagnostic_enabled': bool(diag_geojson_rel),
                'diagnostic_reason_counts': result_paths.get('diagnostic_reason_counts') or {},
                'boundary_shp_zip_url': shp_zip_url,
                'boundary_shp_url': links.get('shp_url') or download_url(shp_rel),
                'boundary_geojson_url': links.get('geojson_url') or download_url(geojson_rel),
            }
            progress_manager.update(task_id, progress=100, message='AOI 局部提取完成')
            progress_manager.finish(task_id, data)
            return api_ok(data, msg=f'AOI 局部提取成功，已生成 {fmt.upper()} 下载链接。')
        except prescription_error_cls as e:
            code, msg = parse_tagged_error(e)
            logger.warning('AOI 提取参数/数据错误: %s', msg)
            progress_manager.fail(task_id, f'处理失败: {msg}')
            return api_err(400, code, f'处理失败: {msg}')
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            logger.warning('AOI 提取参数/数据错误: %s', msg)
            progress_manager.fail(task_id, f'处理失败: {msg}')
            return api_err(400, code, f'处理失败: {msg}')
        except Exception as e:
            logger.exception('AOI 提取任务失败: %s', e)
            progress_manager.fail(task_id, f'处理失败: {e}')
            return api_err(500, 'INTERNAL_ERROR', f'处理失败: {e}')

    @app.post(
        '/api/extract-boundary-sr',
        tags=[ext_tag],
        summary='超分增强并提取田块边界',
        description='上传影像后执行超分增强与边界提取，输出栅格与矢量下载地址。\n\n适用时机：需要田块矢量边界或超分中间结果时调用。\n主要入参：image、scale_factor、export_format、regularization_preset 及一组几何过滤参数。\n关键返回字段：sr_tif_url、boundary_download_url、preview_geojson_url。\n下一步：通过 /download/{rel_path} 下载结果，或结合 /api/pack-info/{task_basename} 获取打包信息。',
    )
    async def api_extract_boundary_sr(
        image: UploadFile = File(...),
        scale_factor: int = Form(4, description='超分放大的倍数'),
        export_format: str = Form('shp', description="导出格式：'shp' 或 'geojson'"),
        regularization_preset: str = Form('standard', description='规则化强度预设：conservative/standard/aggressive'),
        opening_iterations: int = Form(3, description='形态学开运算迭代次数，越大越容易切断细连接'),
        min_area_ratio: float = Form(0.01, description='按最大田块面积过滤碎斑的比例阈值'),
        max_area_ratio: float = Form(0.10, description='SAM 实例面积上限（占图像比例）'),
        compactness_min: float = Form(0.16, description='紧凑度下限，过滤细长地物'),
        elongation_max: float = Form(8.0, description='长宽比上限，过滤运河/道路类长条'),
        rectangularity_min: float = Form(0.40, description='矩形度下限，过滤碎裂不规则物体'),
        edge_texture_factor: float = Form(0.58, description='纹理边缘过滤强度系数，越小越严格'),
        veg_mask_percentile: float | None = Form(None, description='植被先验分位阈值，建议 50~70'),
        sam_veg_keep_ratio: float | None = Form(None, description='SAM与植被先验交集最小保留率，建议 0.4~0.7'),
    ):
        """轻量工具接口：上传卫星影像，输出 SR GeoTIFF + 可选格式边界矢量。"""
        task_id = progress_manager.create_task()

        sf = max(1, min(int(scale_factor), 16))
        preset = str(regularization_preset or 'standard').strip().lower()
        if preset not in ('conservative', 'standard', 'aggressive'):
            preset = 'standard'
        opening_iter = max(0, min(int(opening_iterations), 8))
        area_ratio = min(max(float(min_area_ratio), 0.0), 0.5)
        sam_max_area_ratio = min(max(float(max_area_ratio), 0.02), 0.30)
        compactness_thr = min(max(float(compactness_min), 0.02), 0.60)
        elongation_thr = max(float(elongation_max), 1.1)
        rectangularity_thr = min(max(float(rectangularity_min), 0.05), 0.95)
        edge_texture_thr_factor = min(max(float(edge_texture_factor), 0.30), 1.20)
        fmt = str(export_format or 'shp').strip().lower()
        if fmt not in ('shp', 'geojson'):
            return api_err(400, 'PARAM_INVALID', "export_format 必须是 'shp' 或 'geojson'")

        input_dir = os.path.join(input_base_str, f'sr_task_{task_id}')
        output_dir = os.path.join(output_base_str, f'sr_task_{task_id}')
        os.makedirs(input_dir, exist_ok=True)
        os.makedirs(output_dir, exist_ok=True)

        img_path = os.path.join(input_dir, os.path.basename(image.filename) or f'{task_id}_raw.tif')
        await save_upload_file_async(image, img_path)

        try:
            from vector_extraction import process_sr_and_extract_vector

            result_paths = await run_in_threadpool(
                process_sr_and_extract_vector,
                input_tif=img_path,
                output_dir=output_dir,
                scale_factor=sf,
                regularization_preset=preset,
                opening_iterations=opening_iter,
                min_area_ratio=area_ratio,
                max_area_ratio=sam_max_area_ratio,
                compactness_min=compactness_thr,
                elongation_max=elongation_thr,
                rectangularity_min=rectangularity_thr,
                edge_texture_factor=edge_texture_thr_factor,
                veg_mask_percentile=veg_mask_percentile,
                sam_veg_keep_ratio=sam_veg_keep_ratio,
            )

            links = resolve_sr_result_links(
                result_paths,
                output_base_str=output_base_str,
                output_url_prefix=output_url_prefix,
            )
            sr_tif_rel = links.get('sr_tif_rel') or ''
            shp_rel = links.get('shp_rel') or ''
            geojson_rel = links.get('geojson_rel') or ''
            diag_geojson_rel = links.get('diag_geojson_rel') or ''
            if not sr_tif_rel:
                raise prescription_error_cls('OUTPUT_PATH_OUTSIDE_BASE', '输出文件未落在系统输出目录内，无法生成下载链接。')
            if not geojson_rel:
                raise prescription_error_cls('AOI_GEOJSON_OUTPUT_MISSING', '未生成 GeoJSON 预览输出，无法在地图上展示提取边界。')
            if fmt == 'shp' and not shp_rel:
                raise prescription_error_cls('AOI_SHAPEFILE_OUTPUT_MISSING', '未生成 Shapefile 输出，无法提供下载链接。')

            boundary_download_url = ''
            shp_zip_url = ''
            if fmt == 'shp':
                shp_rels = collect_shapefile_sidecar_rels(output_dir, str(result_paths.get('boundary_shp_path') or ''))
                if not shp_rels:
                    raise prescription_error_cls('AOI_SHAPEFILE_SIDECAR_MISSING', 'Shapefile 侧车文件不存在，无法打包。')

                zip_rel = f'sr_task_{task_id}/boundary_shapefile.zip'
                zip_abs = os.path.join(output_base_str, zip_rel.replace('/', os.sep))
                build_zip_from_files(output_dir, sorted(set(shp_rels)), zip_abs)
                boundary_download_url = download_url(zip_rel)
                shp_zip_url = download_url(zip_rel)
            else:
                boundary_download_url = download_url(geojson_rel)

            data = {
                'task_id': task_id,
                'scale_factor': int(result_paths.get('scale_factor') or sf),
                'requested_scale_factor': int(result_paths.get('requested_scale_factor') or sf),
                'sr_cap_applied': bool(result_paths.get('sr_cap_applied', False)),
                'regularization_preset': str(result_paths.get('regularization_preset') or preset),
                'opening_iterations': int(result_paths.get('opening_iterations') or opening_iter),
                'min_area_ratio': float(result_paths.get('min_area_ratio') or area_ratio),
                'max_area_ratio': float(result_paths.get('max_area_ratio') or sam_max_area_ratio),
                'compactness_min': float(result_paths.get('compactness_min') or compactness_thr),
                'elongation_max': float(result_paths.get('elongation_max') or elongation_thr),
                'rectangularity_min': float(result_paths.get('rectangularity_min') or rectangularity_thr),
                'edge_texture_factor': float(result_paths.get('edge_texture_factor') or edge_texture_thr_factor),
                'veg_mask_percentile': float(result_paths.get('veg_mask_percentile') or 60.0),
                'sam_veg_keep_ratio': float(result_paths.get('sam_veg_keep_ratio') or 0.50),
                'veg_threshold_value': result_paths.get('veg_threshold_value'),
                'scene_profile_source': str(result_paths.get('scene_profile_source') or ''),
                'scene_profile': str(result_paths.get('scene_profile') or ''),
                'scene_profile_label': str(result_paths.get('scene_profile_label') or ''),
                'scene_profile_reason': str(result_paths.get('scene_profile_reason') or ''),
                'scene_threshold_mode': str(result_paths.get('scene_threshold_mode') or ''),
                'scene_month_detected': result_paths.get('scene_month_detected'),
                'scene_mean_greenness': result_paths.get('scene_mean_greenness'),
                'auto_veg_mask_percentile': result_paths.get('auto_veg_mask_percentile'),
                'auto_sam_veg_keep_ratio': result_paths.get('auto_sam_veg_keep_ratio'),
                'export_format': fmt,
                'field_count': int(result_paths.get('field_count') or 0),
                'sam_enabled': bool(result_paths.get('sam_enabled', False)),
                'sam_message': str(result_paths.get('sam_message', '')),
                'sam_filter_stats': result_paths.get('sam_filter_stats') or {},
                'farmland_prior_pixels': int(result_paths.get('farmland_prior_pixels') or 0),
                'valid_pixels': int(result_paths.get('valid_pixels') or 0),
                'sr_tif_url': links.get('sr_tif_url') or download_url(sr_tif_rel),
                'boundary_download_url': boundary_download_url,
                'preview_geojson_url': links.get('geojson_url') or download_url(geojson_rel),
                'diagnostic_geojson_url': links.get('diag_geojson_url') or download_url(diag_geojson_rel),
                'diagnostic_enabled': bool(diag_geojson_rel),
                'diagnostic_reason_counts': result_paths.get('diagnostic_reason_counts') or {},
                'boundary_shp_zip_url': shp_zip_url,
                'boundary_shp_url': links.get('shp_url') or download_url(shp_rel),
                'boundary_geojson_url': links.get('geojson_url') or download_url(geojson_rel),
            }
            return api_ok(data, msg=f'超分增强与田块矢量提取成功，已生成 {fmt.upper()} 下载链接！')
        except prescription_error_cls as e:
            code, msg = parse_tagged_error(e)
            logger.warning('提取边界超分任务参数/数据错误: %s', msg)
            progress_manager.fail(task_id, f'处理失败: {msg}')
            return api_err(400, code, f'处理失败: {msg}')
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            logger.warning('提取边界超分任务参数/数据错误: %s', msg)
            progress_manager.fail(task_id, f'处理失败: {msg}')
            return api_err(400, code, f'处理失败: {msg}')
        except Exception as e:
            logger.exception('提取边界超分任务失败: %s', e)
            progress_manager.fail(task_id, f'处理失败: {e}')
            return api_err(500, 'INTERNAL_ERROR', f'处理失败: {e}')

