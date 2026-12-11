from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

import rasterio
from fastapi import File, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response


def register_aoi_preview_routes(app: Any, deps: dict[str, Any]) -> None:
    """Register AOI preview/upload/tile routes extracted from web_app."""

    internal_tag = deps['internal_tag']
    logger = deps['logger']
    progress_manager = deps['progress_manager']
    cleanup_aoi_stage_dirs = deps['cleanup_aoi_stage_dirs']
    aoi_stage_dir = deps['aoi_stage_dir']
    save_upload_file_async = deps['save_upload_file_async']
    make_preview_rgb_u8 = deps['make_preview_rgb_u8']
    aoi_max_preview_side = deps['aoi_max_preview_side']
    bounds_to_wgs84 = deps['bounds_to_wgs84']
    estimate_preview_zoom_range = deps['estimate_preview_zoom_range']
    aoi_preview_mode = deps['aoi_preview_mode']
    save_as_cog = deps['save_as_cog']
    aoi_retention_seconds = deps['aoi_retention_seconds']
    api_ok = deps['api_ok']
    api_err = deps['api_err']
    parse_tagged_error = deps['parse_tagged_error']
    render_cog_tile_png = deps['render_cog_tile_png']
    prescription_error_cls = deps['prescription_error_cls']

    @app.post(
        '/api/upload-preview-sr',
        tags=[internal_tag],
        summary='上传影像并生成 AOI 预览',
        description='上传原始影像并生成轻量预览数据，供前端进行 AOI 框选。',
    )
    async def api_upload_preview_sr(image: UploadFile = File(...)):
        """阶段1：保存大图并返回轻量预览与空间范围，不触发重计算。"""
        task_id = progress_manager.create_task()
        cleanup_aoi_stage_dirs()
        try:
            file_id = uuid.uuid4().hex
            stage_dir = aoi_stage_dir(file_id)
            os.makedirs(stage_dir, exist_ok=True)

            src_name = os.path.basename(image.filename or '') or f'{file_id}.tif'
            src_path = os.path.join(stage_dir, src_name)
            cog_path = os.path.join(stage_dir, 'preview_cog.tif')
            preview_path = os.path.join(stage_dir, 'preview.jpg')
            meta_path = os.path.join(stage_dir, 'meta.json')

            await save_upload_file_async(image, src_path)

            with rasterio.open(src_path) as src:
                preview_rgb = make_preview_rgb_u8(src, max_side=aoi_max_preview_side())
                bounds_wgs84 = bounds_to_wgs84(src.bounds, src.crs)
                min_zoom, max_zoom = estimate_preview_zoom_range(bounds_wgs84, int(src.width), int(src.height))
                meta = {
                    'file_id': file_id,
                    'source_path': src_path,
                    'cog_path': cog_path,
                    'preview_path': preview_path,
                    'source_filename': src_name,
                    'crs': str(src.crs) if src.crs else '',
                    'bounds_wgs84': bounds_wgs84,
                    'width': int(src.width),
                    'height': int(src.height),
                    'band_count': int(src.count),
                    'band_descriptions': list(src.descriptions),
                    'band_dtypes': list(src.dtypes),
                    'tile_min_zoom': int(min_zoom),
                    'tile_max_zoom': int(max_zoom),
                    'created_at': int(time.time()),
                }

            from PIL import Image

            Image.fromarray(preview_rgb).save(preview_path, format='JPEG', quality=88)
            cog_ready = False
            cog_error = ''
            if aoi_preview_mode() in ('hybrid', 'tiles'):
                try:
                    save_as_cog(src_path, cog_path)
                    cog_ready = os.path.isfile(cog_path)
                except Exception as cog_ex:
                    cog_error = str(cog_ex)
                    logger.warning('AOI COG conversion failed (fallback to image preview): %s', cog_ex)

            meta['cog_ready'] = bool(cog_ready)
            if cog_error:
                meta['cog_error'] = cog_error
            with open(meta_path, 'w', encoding='utf-8') as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)

            progress_manager.update(task_id, progress=100, message='轻量预览上传完成')
            progress_manager.finish(task_id, {'file_id': file_id})
            return api_ok(
                {
                    'task_id': task_id,
                    'file_id': file_id,
                    'preview_url': f'/api/aoi-preview/{file_id}',
                    'preview_mode': 'tiles' if cog_ready else 'image',
                    'tile_url_template': f'/api/aoi-preview-tiles/{file_id}/{{z}}/{{x}}/{{y}}.png' if cog_ready else '',
                    'cog_url': f'/api/aoi-preview-cog/{file_id}' if cog_ready else '',
                    'tile_bounds': bounds_wgs84,
                    'tile_min_zoom': int(meta['tile_min_zoom']),
                    'tile_max_zoom': int(meta['tile_max_zoom']),
                    'bounds': bounds_wgs84,
                    'crs': meta['crs'],
                    'width': meta['width'],
                    'height': meta['height'],
                    'band_count': meta['band_count'],
                    'band_descriptions': meta['band_descriptions'],
                    'band_dtypes': meta['band_dtypes'],
                    'retention_seconds': aoi_retention_seconds(),
                    'cog_ready': bool(cog_ready),
                    'cog_error': cog_error,
                },
                msg='轻量预览上传成功，可开始框选 AOI。',
            )
        except prescription_error_cls as e:
            code, msg = parse_tagged_error(e)
            progress_manager.fail(task_id, msg)
            return api_err(400, code, msg)
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            progress_manager.fail(task_id, msg)
            return api_err(400, code, msg)
        except Exception as e:
            logger.exception('AOI 预览上传失败: %s', e)
            progress_manager.fail(task_id, str(e))
            return api_err(500, 'INTERNAL_ERROR', f'上传失败: {e}')

    @app.get(
        '/api/aoi-preview/{file_id}',
        tags=[internal_tag],
        summary='获取 AOI 预览图片',
        description='根据 file_id 返回预览 JPEG 图片，用于地图初始展示。',
    )
    async def api_get_aoi_preview(file_id: str):
        try:
            stage_dir = aoi_stage_dir(file_id)
            preview_path = os.path.join(stage_dir, 'preview.jpg')
            if not os.path.isfile(preview_path):
                return api_err(404, 'NOT_FOUND', '预览文件不存在，可能已过期清理。')
            return FileResponse(preview_path, media_type='image/jpeg')
        except prescription_error_cls as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)

    @app.get(
        '/api/aoi-preview-cog/{file_id}',
        tags=[internal_tag],
        summary='获取 AOI 预览 COG',
        description='返回预览阶段生成的 COG 影像，供前端直渲染模式使用。',
    )
    async def api_get_aoi_preview_cog(file_id: str):
        try:
            stage_dir = aoi_stage_dir(file_id)
            meta_path = os.path.join(stage_dir, 'meta.json')
            if not os.path.isfile(meta_path):
                return api_err(404, 'NOT_FOUND', 'file_id 不存在或已过期，请重新上传。')
            with open(meta_path, 'r', encoding='utf-8') as f:
                meta = json.load(f)
            if not bool(meta.get('cog_ready')):
                return api_err(404, 'NOT_FOUND', '当前任务未生成 COG 预览。')

            cog_path = str(meta.get('cog_path') or '')
            if not cog_path or not os.path.isfile(cog_path):
                return api_err(404, 'NOT_FOUND', 'COG 预览不存在，可能已过期。')
            return FileResponse(cog_path, media_type='image/tiff')
        except prescription_error_cls as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)

    @app.get(
        '/api/aoi-preview-tiles/{file_id}/meta',
        tags=[internal_tag],
        summary='获取 AOI 预览瓦片元数据',
        description='返回瓦片模板、边界与缩放级别，供前端初始化瓦片图层。',
    )
    async def api_get_aoi_preview_tiles_meta(file_id: str):
        try:
            stage_dir = aoi_stage_dir(file_id)
            meta_path = os.path.join(stage_dir, 'meta.json')
            if not os.path.isfile(meta_path):
                return api_err(404, 'NOT_FOUND', 'file_id 不存在或已过期，请重新上传。')
            with open(meta_path, 'r', encoding='utf-8') as f:
                meta = json.load(f)
            if not bool(meta.get('cog_ready')):
                return api_err(404, 'NOT_FOUND', '当前任务未生成 COG 瓦片预览。')
            data = {
                'file_id': file_id,
                'tile_url_template': f'/api/aoi-preview-tiles/{file_id}/{{z}}/{{x}}/{{y}}.png',
                'cog_url': f'/api/aoi-preview-cog/{file_id}',
                'bounds': meta.get('bounds_wgs84') or [],
                'min_zoom': int(meta.get('tile_min_zoom') or 0),
                'max_zoom': int(meta.get('tile_max_zoom') or 18),
            }
            return api_ok(data)
        except prescription_error_cls as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)

    @app.get(
        '/api/aoi-preview-tiles/{file_id}/{z}/{x}/{y}.png',
        tags=[internal_tag],
        summary='获取 AOI 预览瓦片',
        description='按 z/x/y 返回 AOI 预览 PNG 瓦片。',
    )
    async def api_get_aoi_preview_tile(file_id: str, z: int, x: int, y: int):
        try:
            stage_dir = aoi_stage_dir(file_id)
            meta_path = os.path.join(stage_dir, 'meta.json')
            if not os.path.isfile(meta_path):
                return api_err(404, 'NOT_FOUND', 'file_id 不存在或已过期，请重新上传。')
            with open(meta_path, 'r', encoding='utf-8') as f:
                meta = json.load(f)

            cog_path = str(meta.get('cog_path') or '')
            if not cog_path or not os.path.isfile(cog_path):
                return api_err(404, 'NOT_FOUND', 'COG 预览不存在。')

            png_bytes = await run_in_threadpool(render_cog_tile_png, cog_path, int(z), int(x), int(y), 256)
            return Response(content=png_bytes, media_type='image/png')
        except prescription_error_cls as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)
        except ValueError as e:
            code, msg = parse_tagged_error(e)
            return api_err(400, code, msg)
        except Exception as e:
            logger.warning('AOI tile render failed: file_id=%s z/x/y=%s/%s/%s err=%s', file_id, z, x, y, e)
            return api_err(500, 'INTERNAL_ERROR', f'瓦片渲染失败: {e}')

