from __future__ import annotations

import os
from typing import Any

from fastapi import BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse


def _normalize_compat_mode(raw_mode: str | None) -> str:
    mode = str(raw_mode or 'maintain').strip().lower()
    aliases = {
        '0': 'disabled',
        'off': 'disabled',
        'false': 'disabled',
        '1': 'maintain',
        'on': 'maintain',
        'true': 'maintain',
    }
    mode = aliases.get(mode, mode)
    return mode if mode in {'maintain', 'warn', 'disabled'} else 'maintain'


def _map_service_result(result: dict[str, Any], api_ok, api_err):
    if bool(result.get('ok', False)):
        return api_ok(result.get('data') or {}, msg=str(result.get('msg') or 'success'))
    return api_err(
        int(result.get('http_status') or 500),
        str(result.get('code') or 'INTERNAL_ERROR'),
        str(result.get('message') or '请求失败'),
        detail=result.get('detail'),
    )


async def handle_start_prescription_upload(
    request: Request,
    background_tasks: BackgroundTasks,
    image: UploadFile,
    fertilizer_type: str,
    nitrogen_percent: str | None,
    ns: float,
    dat: int,
    crop_type: str,
    region_code: str | None,
    deps: dict[str, Any],
    dose_control_mode: str = 'AUTO',
    min_rate_kg_per_mu: float | None = None,
    max_rate_kg_per_mu: float | None = None,
):
    _ = background_tasks
    service = deps['service_start_prescription_upload']
    return _map_service_result(
        await service(
            request=request,
            image=image,
            fertilizer_type=fertilizer_type,
            nitrogen_percent=nitrogen_percent,
            ns=ns,
            dat=dat,
            crop_type=crop_type,
            region_code=region_code,
            dose_control_mode=dose_control_mode,
            min_rate_kg_per_mu=min_rate_kg_per_mu,
            max_rate_kg_per_mu=max_rate_kg_per_mu,
        ),
        deps['api_ok'],
        deps['api_err'],
    )


async def handle_start_prescription_multifiles(
    background_tasks: BackgroundTasks,
    files: list[UploadFile],
    fertilizer_type: str,
    nitrogen_percent: str | None,
    levels: int,
    classification_mode: str,
    ns: float,
    dat: int,
    crop_type: str,
    x_mode: str,
    pnc_scale: float,
    deps: dict[str, Any],
    region_code: str | None,
    dose_control_mode: str = 'AUTO',
    min_rate_kg_per_mu: float | None = None,
    max_rate_kg_per_mu: float | None = None,
):
    _ = (background_tasks, levels, classification_mode, x_mode, pnc_scale)
    service = deps['service_start_prescription_multifiles']
    return _map_service_result(
        await service(
            files=files,
            fertilizer_type=fertilizer_type,
            nitrogen_percent=nitrogen_percent,
            ns=ns,
            dat=dat,
            crop_type=crop_type,
            region_code=region_code,
            dose_control_mode=dose_control_mode,
            min_rate_kg_per_mu=min_rate_kg_per_mu,
            max_rate_kg_per_mu=max_rate_kg_per_mu,
        ),
        deps['api_ok'],
        deps['api_err'],
    )


async def handle_generate_prescription_local(
    file: UploadFile,
    fertilizer_type: str,
    nitrogen_percent: str | None,
    dat: int,
    crop_type: str,
    r_product: float | None,
    ns: float,
    deps: dict[str, Any],
    region_code: str | None,
    dose_control_mode: str = 'AUTO',
    min_rate_kg_per_mu: float | None = None,
    max_rate_kg_per_mu: float | None = None,
):
    service = deps['service_generate_prescription_local']
    return _map_service_result(
        await service(
            file=file,
            fertilizer_type=fertilizer_type,
            nitrogen_percent=nitrogen_percent,
            dat=dat,
            crop_type=crop_type,
            r_product=r_product,
            ns=ns,
            region_code=region_code,
            dose_control_mode=dose_control_mode,
            min_rate_kg_per_mu=min_rate_kg_per_mu,
            max_rate_kg_per_mu=max_rate_kg_per_mu,
        ),
        deps['api_ok'],
        deps['api_err'],
    )


async def handle_generate_prescription_auto(req: Any, request: Request, deps: dict[str, Any]):
    service = deps['service_generate_prescription_auto']
    return _map_service_result(await service(req=req, request=request), deps['api_ok'], deps['api_err'])


async def handle_start_prescription_path(req: Any, deps: dict[str, Any]):
    service = deps['service_start_prescription_path']
    return _map_service_result(await service(req=req), deps['api_ok'], deps['api_err'])


def register_compat_routes(app, deps: dict[str, Any]) -> None:
    """Register deprecated/compat routes while keeping web_app focused on primary API assembly."""
    api_ok = deps['api_ok']
    api_err = deps.get('api_err')
    compat_tag = deps['compat_tag']
    resolve_favicon_path = deps.get('resolve_favicon_path')
    get_base_dir = deps.get('get_base_dir')
    compat_logger = deps.get('compat_logger')

    compat_mode = _normalize_compat_mode(os.getenv('COMPAT_API_MODE', 'maintain'))
    compat_enabled = compat_mode in {'maintain', 'warn'}
    compat_include_in_schema = compat_mode == 'maintain'
    compat_block_message = '兼容接口已停用，请切换至主 API（/api/gen-rx-from-local 或 /api/gen-rx-from-auto）。'
    compat_doc_note = f'生命周期阶段: {compat_mode}. 推荐迁移到主链路。'

    async def _compat_guard(request: Request):
        route_path = str(request.url.path)
        if compat_logger is not None:
            try:
                compat_logger.warning(
                    'DEPRECATED_COMPAT_ROUTE_USED phase=%s path=%s method=%s',
                    compat_mode,
                    route_path,
                    str(request.method or '').upper(),
                )
            except Exception:
                pass
        if compat_enabled:
            return
        if callable(api_err):
            # In disabled mode we prefer a business-style payload if available.
            raise HTTPException(status_code=410, detail=compat_block_message)
        raise HTTPException(status_code=410, detail=compat_block_message)

    if not callable(get_base_dir):
        base_dir = str(deps.get('base_dir') or '')

        def _base_dir_getter() -> str:
            return base_dir

        get_base_dir = _base_dir_getter

    # Compat is protocol-only: it maps legacy payload fields to service-level params.
    svc_generate_local = deps.get('service_generate_prescription_local') or deps.get('api_generate_prescription_local')
    svc_generate_auto = deps.get('service_generate_prescription_auto') or deps.get('api_generate_prescription_auto')
    svc_start_upload = deps.get('service_start_prescription_upload') or deps.get('api_start_prescription')
    svc_start_multifiles = deps.get('service_start_prescription_multifiles') or deps.get('start_prescription_multifiles')
    svc_start_path = deps.get('service_start_prescription_path') or deps.get('api_start_prescription_path')
    auto_req_model = deps.get('auto_prescription_req_model')
    start_path_req_model = deps.get('start_prescription_path_req_model')

    def _fallback_favicon_path() -> str | None:
        base_dir = str(get_base_dir())
        candidates = (
            os.path.join(base_dir, 'static', 'favicon.png'),
            os.path.join(base_dir, 'web_static', 'favicon.png'),
            os.path.join(base_dir, 'resources', 'icon', 'rice.png'),
        )
        for path in candidates:
            if os.path.isfile(path):
                return path
        return None

    def _resolve_icon_path() -> str | None:
        if callable(resolve_favicon_path):
            value = resolve_favicon_path()
            return str(value) if value else None
        return _fallback_favicon_path()

    @app.get(
        '/health',
        tags=[compat_tag],
        dependencies=[Depends(_compat_guard)],
        summary='服务健康检查（兼容入口）',
        description='兼容历史调用方的健康检查入口。\n\n适用时机：老版本脚本或探针仍访问 /health 时调用。\n主要入参：无。\n关键返回字段：data.ok（true 表示服务可用）。\n下一步：新接入方请优先改用 /api/health。\n\n' + compat_doc_note,
        include_in_schema=compat_include_in_schema,
    )
    async def health():
        return api_ok({'ok': True}, msg='服务正常')

    @app.get(
        '/resources/icon/rice.png',
        tags=[compat_tag],
        dependencies=[Depends(_compat_guard)],
        summary='旧图标路径兼容入口',
        description='兼容旧前端图标地址，返回当前站点图标文件。',
        deprecated=True,
        include_in_schema=compat_include_in_schema,
    )
    async def icon_compat():
        icon_path = _resolve_icon_path()
        if icon_path:
            return FileResponse(icon_path)
        raise HTTPException(status_code=404, detail='图标不存在')

    @app.get(
        '/style.css',
        tags=[compat_tag],
        dependencies=[Depends(_compat_guard)],
        summary='旧样式路径兼容入口',
        description='兼容旧模板直接引用 /style.css 的场景。',
        deprecated=True,
        include_in_schema=compat_include_in_schema,
    )
    async def style_css_compat():
        base_dir = str(get_base_dir())
        css_path = os.path.join(base_dir, 'static', 'style.css')
        if os.path.isfile(css_path):
            return FileResponse(css_path, media_type='text/css')
        legacy = os.path.join(base_dir, 'web_static', 'style.css')
        if os.path.isfile(legacy):
            return FileResponse(legacy, media_type='text/css')
        raise HTTPException(status_code=404, detail='样式文件不存在')

    api_start_prescription_compat = None
    if callable(svc_start_upload):
        async def _api_start_prescription_compat(
            request: Request,
            background_tasks: BackgroundTasks,
            image: UploadFile = File(...),
            fertilizer_type: str = Form('urea'),
            nitrogen_percent: str | None = Form(None),
            global_min: str | None = Form(None),
            global_max: str | None = Form(None),
            levels: int = Form(3),
            level_rates: str = Form(''),
            level_ranges: str = Form(''),
            classification_mode: str = Form('kmeans'),
            Ns: float = Form(100.0),
            DAT: int = Form(30),
            crop_type: str = Form('rice'),
            band_order: str = Form('AUTO'),
            generate_level_raster: int = Form(0),
            skip_classification: int = Form(0),
            region_code: str | None = Form(None),
            dose_control_mode: str = Form('AUTO'),
            min_rate_kg_per_mu: float | None = Form(None),
            max_rate_kg_per_mu: float | None = Form(None),
        ):
            # Keep full legacy form signature for backward compatibility.
            _ = (
                global_min,
                global_max,
                levels,
                level_rates,
                level_ranges,
                classification_mode,
                band_order,
                generate_level_raster,
                skip_classification,
            )
            return await handle_start_prescription_upload(
                request=request,
                background_tasks=background_tasks,
                image=image,
                fertilizer_type=fertilizer_type,
                nitrogen_percent=nitrogen_percent,
                ns=Ns,
                dat=DAT,
                crop_type=crop_type,
                region_code=region_code,
                dose_control_mode=dose_control_mode,
                min_rate_kg_per_mu=min_rate_kg_per_mu,
                max_rate_kg_per_mu=max_rate_kg_per_mu,
                deps={
                    'api_ok': api_ok,
                    'api_err': api_err,
                    'service_start_prescription_upload': svc_start_upload,
                },
            )

        api_start_prescription_compat = _api_start_prescription_compat

    if callable(svc_generate_local):
        @app.post(
            '/api/generate-prescription-local',
            tags=[compat_tag],
            dependencies=[Depends(_compat_guard)],
            summary='本地上传生成处方（兼容）',
            description='历史兼容接口：上传影像后直接生成处方，建议新接入使用统一主链路。',
            deprecated=True,
            include_in_schema=compat_include_in_schema,
        )
        async def _compat_generate_local(
            file: UploadFile = File(...),
            fertilizer_type: str = Form('urea'),
            nitrogen_percent: str | None = Form(None),
            DAT: int = Form(30),
            crop_type: str = Form('rice'),
            R_product: float | None = Form(None),
            Ns: float = Form(100.0),
            region_code: str | None = Form(None),
            dose_control_mode: str = Form('AUTO'),
            min_rate_kg_per_mu: float | None = Form(None),
            max_rate_kg_per_mu: float | None = Form(None),
        ):
            return await handle_generate_prescription_local(
                file=file,
                fertilizer_type=fertilizer_type,
                nitrogen_percent=nitrogen_percent,
                dat=DAT,
                crop_type=crop_type,
                r_product=R_product,
                ns=Ns,
                region_code=region_code,
                dose_control_mode=dose_control_mode,
                min_rate_kg_per_mu=min_rate_kg_per_mu,
                max_rate_kg_per_mu=max_rate_kg_per_mu,
                deps={
                    'api_ok': api_ok,
                    'api_err': api_err,
                    'service_generate_prescription_local': svc_generate_local,
                },
            )

    if callable(svc_generate_auto):
        @app.post(
            '/api/generate-prescription-auto',
            tags=[compat_tag],
            dependencies=[Depends(_compat_guard)],
            summary='自动检索并生成处方（兼容）',
            description='历史兼容接口：自动检索 Sentinel-2 并生成处方，建议新接入使用 /api/gen-rx-from-auto。',
            deprecated=True,
            include_in_schema=compat_include_in_schema,
        )
        async def _compat_generate_auto(req: dict[str, Any], request: Request):
            req_payload = req
            if isinstance(req, dict) and callable(auto_req_model):
                try:
                    req_payload = auto_req_model(**req)
                except Exception:
                    req_payload = req
            return await handle_generate_prescription_auto(
                req=req_payload,
                request=request,
                deps={
                    'api_ok': api_ok,
                    'api_err': api_err,
                    'service_generate_prescription_auto': svc_generate_auto,
                },
            )

    if callable(svc_start_upload):
        @app.post(
            '/api/start-prescription',
            tags=[compat_tag],
            dependencies=[Depends(_compat_guard)],
            summary='上传影像创建异步任务（兼容）',
            description='历史异步任务入口：上传影像后返回 task_id，建议新接入使用 MVP 核心接口。',
            deprecated=True,
            include_in_schema=compat_include_in_schema,
        )
        async def _compat_start_upload(
            request: Request,
            background_tasks: BackgroundTasks,
            image: UploadFile = File(...),
            fertilizer_type: str = Form('urea'),
            nitrogen_percent: str | None = Form(None),
            Ns: float = Form(100.0),
            DAT: int = Form(30),
            crop_type: str = Form('rice'),
            region_code: str | None = Form(None),
        ):
            return await handle_start_prescription_upload(
                request=request,
                background_tasks=background_tasks,
                image=image,
                fertilizer_type=fertilizer_type,
                nitrogen_percent=nitrogen_percent,
                ns=Ns,
                dat=DAT,
                crop_type=crop_type,
                region_code=region_code,
                deps={
                    'api_ok': api_ok,
                    'api_err': api_err,
                    'service_start_prescription_upload': svc_start_upload,
                },
            )

    if callable(svc_start_multifiles):
        @app.post(
            '/api/start-prescription-multifiles',
            tags=[compat_tag],
            dependencies=[Depends(_compat_guard)],
            summary='多文件波段上传建任务（兼容）',
            description='历史兼容入口：上传多个波段文件后合并并创建异步任务。',
            deprecated=True,
            include_in_schema=compat_include_in_schema,
        )
        async def _compat_start_multifiles(
            background_tasks: BackgroundTasks,
            files: list[UploadFile] = File(...),
            fertilizer_type: str = Form('urea'),
            nitrogen_percent: str | None = Form(None),
            levels: int = Form(3),
            classification_mode: str = Form('kmeans'),
            Ns: float = Form(100.0),
            DAT: int = Form(30),
            crop_type: str = Form('rice'),
            x_mode: str = Form('stable'),
            pnc_scale: float = Form(1.0),
            region_code: str | None = Form(None),
            dose_control_mode: str = Form('AUTO'),
            min_rate_kg_per_mu: float | None = Form(None),
            max_rate_kg_per_mu: float | None = Form(None),
        ):
            return await handle_start_prescription_multifiles(
                background_tasks=background_tasks,
                files=files,
                fertilizer_type=fertilizer_type,
                nitrogen_percent=nitrogen_percent,
                levels=levels,
                classification_mode=classification_mode,
                ns=Ns,
                dat=DAT,
                crop_type=crop_type,
                x_mode=x_mode,
                pnc_scale=pnc_scale,
                region_code=region_code,
                dose_control_mode=dose_control_mode,
                min_rate_kg_per_mu=min_rate_kg_per_mu,
                max_rate_kg_per_mu=max_rate_kg_per_mu,
                deps={
                    'api_ok': api_ok,
                    'api_err': api_err,
                    'service_start_prescription_multifiles': svc_start_multifiles,
                },
            )

    if callable(svc_start_path):
        @app.post(
            '/api/start-prescription-path-compat',
            tags=[compat_tag],
            dependencies=[Depends(_compat_guard)],
            summary='按本地路径创建异步任务（兼容）',
            description='历史路径模式入口：传入本地绝对路径后创建异步任务（兼容路由）。',
            deprecated=True,
            include_in_schema=compat_include_in_schema,
        )
        async def _compat_start_path(req: dict[str, Any]):
            req_payload = req
            if isinstance(req, dict) and callable(start_path_req_model):
                try:
                    req_payload = start_path_req_model(**req)
                except Exception:
                    req_payload = req
            return await handle_start_prescription_path(
                req=req_payload,
                deps={
                    'api_ok': api_ok,
                    'api_err': api_err,
                    'service_start_prescription_path': svc_start_path,
                },
            )

    if callable(api_start_prescription_compat):
        app.add_api_route(
            '/api/start-prescription-compat',
            api_start_prescription_compat,
            methods=['POST'],
            tags=[compat_tag],
            dependencies=[Depends(_compat_guard)],
            summary='异步任务兼容别名入口',
            description='兼容旧前端字段的别名入口，内部转发到 /api/start-prescription。',
            deprecated=True,
            include_in_schema=compat_include_in_schema,
        )

