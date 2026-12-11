"""FastAPI 后端: 上传/路径模式 -> 生成处方图 -> 查询进度/下载产物。

本文件同时支持两类调用方式：
1) 上传模式：POST /api/start-prescription (multipart/form-data, image=UploadFile)
2) 路径模式：POST /api/start-prescription-path (application/json)

路径模式约定：
- 入参字段名固定为 input_file_path / output_folder（绝对路径）
- 输出实际落在 output_folder/input/task_xxx/...
- 返回中包含 input_file_path_abs / output_folder_abs / output_subdir 以及所有产物 *_abs

接口响应约定：
- HTTP 状态码 + body.code（业务码）并存
- 成功统一返回：HTTP 200 + {"code": 200, "data": {...}, "msg": "success/进度文案"}
- 失败统一返回：HTTP 4xx/5xx + {"code": "PARAM_INVALID"/"FORBIDDEN"/"NOT_FOUND"/..., "message": "...", "detail": [...] }
"""

# 导入整理：尽量精简并避免重复导入。
import os, warnings, logging, uuid, json, math, asyncio, base64, re
import sys
from datetime import datetime
from io import BytesIO
import shutil
import webbrowser
import time
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit
from typing import Any, cast, Dict
from dotenv import load_dotenv
import httpx
try:
    import qrcode
except Exception:
    qrcode = None


def _init_env() -> None:
    """仅在非生产环境加载本地 .env。"""
    app_env = str(os.getenv('SMART_ENV', 'development')).strip().lower()
    if app_env not in {'prod', 'production'}:
        load_dotenv(override=False)


_init_env()


def _enforce_fast_mode_policy() -> None:
    if os.environ.get('FAST_MODE') != '1':
        return
    app_env = str(os.getenv('SMART_ENV', os.getenv('APP_ENV', 'development'))).strip().lower()
    is_test_env = app_env in {'test', 'testing'} or os.environ.get('PYTEST_CURRENT_TEST') is not None
    allow_mock = os.environ.get('ALLOW_FAST_MODE_MOCK', '0') == '1'
    if not (is_test_env and allow_mock):
        raise RuntimeError(
            '[FAST_MODE_FORBIDDEN] FAST_MODE=1 仅允许测试环境使用，且必须显式设置 ALLOW_FAST_MODE_MOCK=1。'
        )


_enforce_fast_mode_policy()


_district_provider_rr = 0

from fastapi import FastAPI, Request, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse

from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError

from pydantic import BaseModel, Field

# 为 API 端点补充 UploadFile/Form。
from fastapi import UploadFile, File, Form
import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.warp import transform as rio_transform
from rasterio.shutil import copy as rio_copy
from rasterio.vrt import WarpedVRT
from rasterio.windows import from_bounds as rio_window_from_bounds

from prescription_service import (
    generate_analysis_report_from_stats,
    generate_prescription_service,
)
from rx_service import PrescriptionEngine, fetch_and_clip_sentinel2_stac, list_sentinel2_candidates
from satellite_acquisition import Element84EarthSearchProvider, cache_ready
from config import (
    APP_LOGGER_NAMESPACE,
    TASK_QUEUE_NAME,
    WEB_API_TITLE,
    get_output_base,
    get_output_url_prefix,
    get_tmp_root,
    get_input_base,
)
from file_utils import detect_band_order, merge_single_bands_to_multiband
from progress_manager import progress_manager
from tasks import cancel_queued_job, enqueue_generate_prescription, run_task_generate_prescription as task_runner_generate_prescription
from config import PrescriptionError
from agronomy_config import normalize_crop_type
from compat_api import (
    handle_generate_prescription_auto,
    handle_generate_prescription_local,
    handle_start_prescription_path,
)
from api_compat_bootstrap import bootstrap_compat_routes
from api_aoi_preview import register_aoi_preview_routes
from api_aoi_extract import register_aoi_extract_routes
from api_download import register_download_routes
from api_rx import register_rx_routes, run_gen_rx_from_auto
from download_payload_service import (
    build_manifest_index as _svc_build_manifest_index,
    collect_shapefile_sidecar_rels as _svc_collect_shapefile_sidecar_rels,
    collect_download_payload as _svc_collect_download_payload,
    output_abs as _svc_output_abs,
    output_rel as _svc_output_rel,
    download_url as _svc_download_url,
    resolve_sr_result_links as _svc_resolve_sr_result_links,
    resolve_manifest_rel_from_metadata as _svc_resolve_manifest_rel_from_metadata,
    resolve_group_pack_rels as _svc_resolve_group_pack_rels,
    resolve_overlay_pack_rels_from_metadata as _svc_resolve_overlay_pack_rels_from_metadata,
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from algorithm_runtime.tool_contract_v1 import with_tool_health, with_tool_manifest, with_tool_version
from scene_mode_service import (
    build_actionable_explain as _scene_build_actionable_explain,
    choose_rx_mode_from_scene as _scene_choose_rx_mode_from_scene,
    derive_confidence as _scene_derive_confidence,
    format_candidate_scenes_for_ui as _scene_format_candidate_scenes_for_ui,
    merge_mode_decisions as _scene_merge_mode_decisions,
)
from rx_request_normalizer import (
    is_empty_like as _is_empty_like_shared,
    normalize_unified_rx_params as _normalize_unified_rx_params_shared,
    normalize_crop_type_strict as _normalize_crop_type_strict,
    normalize_region_code_strict as _normalize_region_code_strict,
    validate_unsupported_legacy_params as _validate_unsupported_legacy_params_shared,
)

# RQ 队列（CPU 密集任务建议在进程外执行）。
try:
    from redis import Redis  # type: ignore
    from rq import Queue  # type: ignore

    _redis_conn = Redis(
        host=os.environ.get('REDIS_HOST', '127.0.0.1'),
        port=int(os.environ.get('REDIS_PORT', '6379')),
        db=int(os.environ.get('REDIS_DB', '0')),
    )
    task_queue = Queue(TASK_QUEUE_NAME, connection=_redis_conn, default_timeout=int(os.environ.get('RQ_DEFAULT_TIMEOUT', '3600')))
except Exception as _e_rq:
    task_queue = None
    logging.getLogger(APP_LOGGER_NAMESPACE).warning('RQ not available, falling back to in-process execution: %s', _e_rq)

from sklearn.exceptions import InconsistentVersionWarning

warnings.filterwarnings('ignore', category=InconsistentVersionWarning)


# 在 TMP_ROOT_STR = str(TMP_ROOT) 下方，加上 INPUT 的初始化
INPUT_BASE = get_input_base()
INPUT_BASE_STR = str(INPUT_BASE)
os.makedirs(INPUT_BASE_STR, exist_ok=True)


# 统一资源根目录
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# TMP_ROOT 从 config.py 统一管理（可被环境变量覆盖）
TMP_ROOT = get_tmp_root()
TMP_ROOT_STR = str(TMP_ROOT)
os.makedirs(TMP_ROOT_STR, exist_ok=True)

# preview 归类为临时文件 => 放到 tmp/preview
PREVIEW_ROOT = os.path.join(TMP_ROOT_STR, "preview")
os.makedirs(PREVIEW_ROOT, exist_ok=True)

logger = logging.getLogger(APP_LOGGER_NAMESPACE).getChild('web_app')
logging.basicConfig(level=logging.INFO)
if os.environ.get('DEBUG_RASTERIO_SESSION_LOGS', '0') != '1':
    # 本地 TIFF 流程不需要反复输出 S3 会话回退日志。
    logging.getLogger('rasterio.session').setLevel(logging.WARNING)


_AUTO_STAC_TIMEOUT_SEC = int(os.environ.get('AUTO_STAC_TIMEOUT_SEC', '600'))
_AUTO_RX_TIMEOUT_SEC = int(os.environ.get('AUTO_RX_TIMEOUT_SEC', '900'))
_UPLOAD_RX_TIMEOUT_SEC = int(os.environ.get('UPLOAD_RX_TIMEOUT_SEC', '900'))
_STAC_PREFLIGHT_TIMEOUT_SEC = int(os.environ.get('STAC_PREFLIGHT_TIMEOUT_SEC', '90'))


async def _run_threadpool_with_timeout(timeout_sec: int, fn, *args, **kwargs):
    """在线程池执行 CPU/IO 密集同步函数，并加上接口级超时保护。"""
    safe_timeout = max(5, int(timeout_sec or 0))
    return await asyncio.wait_for(run_in_threadpool(fn, *args, **kwargs), timeout=safe_timeout)


# =============================
# 统一 API 响应辅助函数
# =============================

# =============================
# 统一 API 响应辅助函数
# =============================

def _api_ok(data: dict | None = None, msg: str = 'success') -> JSONResponse:
    """统一成功返回（HTTP 200）。"""
    return JSONResponse(status_code=200, content={'code': 200, 'data': data or {}, 'msg': msg})


def _api_err(
    http_status: int,
    code: str,
    message: str,
    detail: list[Any] | dict[str, Any] | str | None = None,
) -> JSONResponse:
    """统一失败返回（HTTP 4xx/5xx），body.code 为字符串业务码。"""
    payload: dict[str, Any] = {'code': str(code).upper(), 'message': _normalize_error_message(code, message)}
    if detail is not None:
        payload['detail'] = detail
    return JSONResponse(status_code=int(http_status), content=payload)


def _normalize_error_message(code: str, message: str | None) -> str:
    default_map = {
        'PARAM_INVALID': '参数错误，请检查输入后重试。',
        'BAND_COUNT_INSUFFICIENT': '波段文件数量不足，请补齐必要波段后重试。',
        'FORBIDDEN': '没有权限访问该路径或资源。',
        'NOT_FOUND': '资源不存在，请确认路径或任务编号。',
        'CONFLICT': '资源状态冲突，请稍后重试。',
        'RATE_LIMIT': '请求过于频繁，请稍后再试。',
        'UNAUTHORIZED': '未授权，请先登录或联系管理员。',
        'INTERNAL_ERROR': '内部错误，请稍后再试。',
        'ERROR': '请求失败，请稍后再试。',
    }
    msg = (message or '').strip()
    default_msg = default_map.get(str(code).upper(), default_map['ERROR'])
    if not msg:
        return default_msg
    if all(ord(c) < 128 for c in msg):
        lowered = msg.lower()
        rewrite = {
            'empty path': '请求路径为空。',
            'invalid path': '请求路径非法。',
            'path traversal': '请求路径越界。',
            'file not found': '文件不存在。',
            'task not found': '任务不存在，请确认任务编号。',
            'unknown group': '未知的打包分组。',
            'no files to pack': '没有可打包的文件。',
            'no hd files to pack': '没有可打包的高清文件。',
        }.get(lowered)
        return rewrite or default_msg
    return msg


def _biz_code_for_http(status: int) -> str:
    mapping = {
        400: 'PARAM_INVALID',
        401: 'UNAUTHORIZED',
        403: 'FORBIDDEN',
        404: 'NOT_FOUND',
        409: 'CONFLICT',
        422: 'PARAM_INVALID',
        429: 'RATE_LIMIT',
        500: 'INTERNAL_ERROR',
    }
    return mapping.get(int(status), 'ERROR')


def _parse_tagged_error(message: Any) -> tuple[str, str]:
    if hasattr(message, 'code') and hasattr(message, 'user_msg'):
        code = str(getattr(message, 'code') or 'PARAM_INVALID').strip().upper() or 'PARAM_INVALID'
        msg = str(getattr(message, 'user_msg') or '参数错误，请检查输入后重试。').strip()
        return code, msg

    text = str(message or '').strip()
    if text.startswith('['):
        end = text.find(']')
        if end > 1:
            code = text[1:end].strip().upper() or 'PARAM_INVALID'
            msg = text[end + 1 :].strip() or '参数错误，请检查输入后重试。'
            return code, msg
    return 'PARAM_INVALID', text or '参数错误，请检查输入后重试。'


class StartPrescriptionPathReq(BaseModel):
    input_file_path: str | None = Field(None, description='多波段TIFF绝对路径')
    input_single_bands: Dict[str, str] | None = Field(None, description='单波段路径字典, 例如 {"R":"/path/R.tif", "G":"...", ...}')
    output_folder: str | None = Field(None, description='【可选】指定输出目录。若不传，则默认走系统内部规则')
    crop_type: str = Field('rice', description='作物类型: rice | wheat')
    region_code: str | None = Field(None, description='区域校准: jiangsu | shanghai')
    dose_control_mode: str = Field('AUTO', description='最终商品肥剂量控制: AUTO | USER_RANGE')
    min_rate_kg_per_mu: float | None = Field(None, description='USER_RANGE 最低商品肥施用量 kg/亩')
    max_rate_kg_per_mu: float | None = Field(None, description='USER_RANGE 最高商品肥施用量 kg/亩')


class MultispectralDiagnosisReq(BaseModel):
    multi_band_path: str = Field(..., description='卫星影像路径')
    fertilizer_type: str = Field('urea', description='肥料类型')
    nitrogen_percent: float | None = Field(None, description='自定义肥料氮含量')
    Ns: float = Field(100.0, description='标准纯氮量')
    DAT: int = Field(30, description='生育天数（历史字段 DAT）')
    crop_type: str = Field('rice', description='作物类型: rice | wheat')
    R_product: float | None = Field(None, description='商品肥基准施用量(kg/亩)，为空时由 Ns 折算')
    band_order: str = Field('AUTO', description='波段顺序')


class AutoPrescriptionReq(BaseModel):
    aoi_geojson: dict = Field(..., description='前端画框 AOI 的 GeoJSON')
    date_start: str = Field(..., description='起始日期 YYYY-MM-DD')
    date_end: str = Field(..., description='结束日期 YYYY-MM-DD')
    max_cloud_cover: int = Field(20, description='最大允许云量(0-100)')
    fertilizer_type: str = Field('urea', description='肥料类型')
    nitrogen_percent: float | None = Field(None, description='自定义肥料氮含量(%)')
    Ns: float = Field(100.0, description='标准纯氮量(kg N/ha)')
    DAT: int = Field(30, description='生育天数（历史字段 DAT）')
    crop_type: str = Field('rice', description='作物类型: rice | wheat')
    baseline_mode: str = Field('nitrogen_target', description='施肥基准: nitrogen_target | product_rate')
    R_product: float | None = Field(None, description='商品肥基准施用量(kg/亩)，baseline_mode=product_rate 时必填')
    target_fertilization_date: str | None = Field(None, description='目标追肥日期 YYYY-MM-DD，缺省按 date_end')
    max_scene_age_days: int = Field(10, description='卫星拍摄距目标追肥日的最大允许天数')
    qualitative_cloud_threshold: float = Field(25.0, description='超过该云量自动转定性模式')
    preferred_scene_id: str | None = Field(None, description='可选：指定优先使用的候选景 ID')
    push_mode: str = Field('local_qr', description='下发模式: local_qr | dji_cloud')
    drone_sn: str = Field('', description='无人机编号（dji_cloud 模式必填）')
    region_code: str | None = Field(None, description='区域校准: jiangsu | shanghai')
    dose_control_mode: str = Field('AUTO', description='最终商品肥剂量控制: AUTO | USER_RANGE')
    min_rate_kg_per_mu: float | None = Field(None, description='USER_RANGE 最低商品肥施用量 kg/亩')
    max_rate_kg_per_mu: float | None = Field(None, description='USER_RANGE 最高商品肥施用量 kg/亩')


class GenRxFromAutoReq(BaseModel):
    aoi_geojson: dict = Field(..., description='前端画出的感兴趣区域')
    date_start: str = Field(..., description='YYYY-MM-DD')
    date_end: str = Field(..., description='YYYY-MM-DD')
    max_cloud_cover: int = Field(15, description='最大云量')
    fertilizer_type: str = Field('urea', description='肥料类型')
    nitrogen_percent: float | None = Field(None, description='自定义肥料氮含量(%)')
    DAT: int = Field(30, description='生育天数（历史字段 DAT）')
    crop_type: str = Field('rice', description='作物类型: rice | wheat')
    Ns: float = Field(100.0, description='标准纯氮量(kg N/ha)')
    baseline_mode: str = Field('nitrogen_target', description='施肥基准: nitrogen_target | product_rate')
    R_product: float | None = Field(None, description='商品肥基准施用量(kg/亩)，baseline_mode=product_rate 时必填')
    target_fertilization_date: str | None = Field(None, description='目标追肥日期 YYYY-MM-DD，缺省按 date_end')
    max_scene_age_days: int = Field(10, description='卫星拍摄距目标追肥日的最大允许天数')
    qualitative_cloud_threshold: float = Field(25.0, description='超过该云量自动转定性模式')
    preferred_scene_id: str | None = Field(None, description='可选：指定优先使用的候选景 ID')
    push_mode: str = Field('local_qr', description='下发模式: local_qr | dji_cloud')
    drone_sn: str = Field('', description='无人机编号（dji_cloud 模式必填）')
    region_code: str | None = Field(None, description='区域校准: jiangsu | shanghai')
    dose_control_mode: str = Field('AUTO', description='最终商品肥剂量控制: AUTO | USER_RANGE')
    min_rate_kg_per_mu: float | None = Field(None, description='USER_RANGE 最低商品肥施用量 kg/亩')
    max_rate_kg_per_mu: float | None = Field(None, description='USER_RANGE 最高商品肥施用量 kg/亩')


def _derive_confidence(
    *,
    quantitative_score: float | None,
    execution_state: str | None,
    field_cloud_mask: dict | None,
    aoi_coverage_ratio: float | int | None,
    reasons: list[str] | None,
) -> tuple[str, float]:
    return _scene_derive_confidence(
        quantitative_score=quantitative_score,
        execution_state=execution_state,
        field_cloud_mask=field_cloud_mask,
        aoi_coverage_ratio=aoi_coverage_ratio,
        reasons=reasons,
    )


def _choose_rx_mode_from_scene(
    scene_info: dict,
    *,
    date_end: str,
    target_fertilization_date: str | None,
    max_scene_age_days: int,
    qualitative_cloud_threshold: float,
) -> tuple[str, dict]:
    return _scene_choose_rx_mode_from_scene(
        scene_info=scene_info,
        date_end=date_end,
        target_fertilization_date=target_fertilization_date,
        max_scene_age_days=max_scene_age_days,
        qualitative_cloud_threshold=qualitative_cloud_threshold,
    )


def _scene_month_hint(scene_info: dict | None) -> int | None:
    text = str((scene_info or {}).get('shoot_date') or '').strip()
    if not text:
        return None
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            return int(datetime.strptime(text, fmt).month)
        except Exception:
            continue
    return None


def _merge_mode_decisions(scene_decision: dict | None, engine_decision: dict | None) -> dict:
    return _scene_merge_mode_decisions(scene_decision=scene_decision, engine_decision=engine_decision)


def _build_actionable_explain(mode_decision: dict | None, candidate_scenes: list[dict] | None = None) -> dict:
    return _scene_build_actionable_explain(mode_decision=mode_decision, candidate_scenes=candidate_scenes)


def _format_candidate_scenes_for_ui(candidate_scenes: list[dict] | None, selected_scene_id: str | None) -> list[dict]:
    return _scene_format_candidate_scenes_for_ui(candidate_scenes=candidate_scenes, selected_scene_id=selected_scene_id)


def _normalize_quality_trace(raw: dict | None) -> dict:
    src = dict(raw or {})
    return {
        'execution_state': src.get('execution_state'),
        'confidence': str(src.get('confidence') or '').strip().lower() or None,
        'quantitative_score': src.get('quantitative_score'),
        'quantitative_score_adjusted': src.get('quantitative_score_adjusted'),
        'reasons': list(src.get('reasons') or []),
    }


def _build_quality_trace_payload(mode_decision: dict | None) -> dict:
    md = dict(mode_decision or {})
    return {
        'execution_state': md.get('execution_state'),
        'confidence': md.get('confidence'),
        'quantitative_score': md.get('quantitative_score'),
        'quantitative_score_adjusted': md.get('quantitative_score_adjusted'),
        'degrade_trigger': md.get('degrade_trigger'),
        'reasons': list(md.get('reasons') or []),
    }


def _build_download_assets(
    *,
    execution_url: str,
    preview_url: str,
    render_url: str,
    package_url: str,
    mode: str,
) -> dict[str, Any]:
    mode_norm = str(mode or 'quantitative').strip().lower() or 'quantitative'
    return {
        'execution': {'url': execution_url or '', 'role': 'machine_execution'},
        'preview': {'url': preview_url or '', 'role': 'visual_preview'},
        'render': {'url': render_url or '', 'role': 'map_render'},
        'package': {'url': package_url or '', 'role': 'delivery_bundle'},
        'mode': mode_norm,
    }


def _resolve_quality_trace_for_report(result: dict, out_dir_abs: str) -> dict:
    mode_decision = result.get('mode_decision') if isinstance(result.get('mode_decision'), dict) else None
    if mode_decision:
        qt = _normalize_quality_trace(mode_decision)
        if any(v is not None and v != [] for v in qt.values()):
            qt['source'] = 'result.mode_decision'
            return qt

    direct_qt = result.get('quality_trace') if isinstance(result.get('quality_trace'), dict) else None
    if direct_qt:
        qt = _normalize_quality_trace(direct_qt)
        if any(v is not None and v != [] for v in qt.values()):
            qt['source'] = 'result.quality_trace'
            return qt

    if out_dir_abs:
        meta_path = os.path.join(out_dir_abs, 'metadata.json')
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, 'r', encoding='utf-8') as f:
                    meta = json.load(f)
                meta_qt = meta.get('quality_trace') if isinstance(meta, dict) else None
                if isinstance(meta_qt, dict):
                    qt = _normalize_quality_trace(meta_qt)
                    if any(v is not None and v != [] for v in qt.values()):
                        qt['source'] = 'metadata.quality_trace'
                        return qt
            except (OSError, ValueError, TypeError) as e:
                logger.warning('读取 report quality_trace 失败: %s', e)

    return {}


def _validate_report_info(rep_info, context: str = ''):
    """校验报告生成器输出的健壮性（不通过时返回 None）。"""
    if not isinstance(rep_info, dict):
        if context:
            logger.warning('report info invalid (%s): %r', context, rep_info)
        return None
    report_path = rep_info.get('report_path') or rep_info.get('pdf_path')
    if not report_path or not isinstance(report_path, str):
        if context:
            logger.warning('report path missing (%s): %r', context, rep_info)
        return None
    if not os.path.exists(report_path):
        if context:
            logger.warning('report path not found (%s): %s', context, report_path)
        return None
    rep_info['report_path'] = report_path
    return rep_info


logger.debug('web_app file path: %s', __file__)

# 静态与模板
MVP_TAG = 'MVP核心接口'
COMPAT_TAG = '兼容接口'
INTERNAL_TAG = '内部接口'
EXT_TAG = '扩展接口'
app = FastAPI(
    title=WEB_API_TITLE,
    openapi_tags=[
        {
            'name': MVP_TAG,
            'description': '第三方首批接入核心链路：健康检查、主任务、进度/结果与核心产物下载��',
        },
        {
            'name': COMPAT_TAG,
            'description': '历史兼容接口：保留旧调用方式，不建议新接入直接使用。',
        },
        {
            'name': INTERNAL_TAG,
            'description': '内部支撑接口：页面、预览、辅助下载与运维能力。',
        },
        {
            'name': EXT_TAG,
            'description': '扩展能力接口：可选业务能力，不属于首批 MVP 对接范围。',
        }
    ],
)

# =============================
# 全局异常处理器
# =============================
@app.exception_handler(HTTPException)
async def _http_exception_handler(request: Request, exc: HTTPException):
    # FastAPI 默认 body 是 {"detail": ...}，这里统一成你的规范
    status = int(getattr(exc, "status_code", 500) or 500)
    biz_code = _biz_code_for_http(status)
    detail = getattr(exc, "detail", None)
    message = detail if isinstance(detail, str) and detail.strip() else None
    return _api_err(status, biz_code, message, detail=detail)


@app.exception_handler(RequestValidationError)
async def _validation_exception_handler(request: Request, exc: RequestValidationError):
    # 统一把 422 也当作参数错误
    return _api_err(
        400,
        "PARAM_INVALID",
        "参数校验失败",
        detail=list(exc.errors()),
    )

@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    # 兜底：保证任何未捕获异常都符合规范
    logger.exception("Unhandled error: %s", exc)
    return _api_err(500, "INTERNAL_ERROR", "内部错误", detail=str(exc))


# -------------------------
# 可选 API_KEY 鉴权中间件
# -------------------------
def _get_api_keys_sat() -> set:
    raw = os.environ.get("API_KEYS", "").strip()
    keys = {k.strip() for k in raw.split(",") if k.strip()}
    single = os.environ.get("API_KEY", "").strip()
    if single:
        keys.add(single)
    return keys


_AUTH_EXEMPT_PATHS_SAT = {"/api/health", "/health", "/docs", "/openapi.json", "/redoc", "/favicon.ico"}


@app.middleware("http")
async def _api_key_middleware_sat(request: Request, call_next):
    keys = _get_api_keys_sat()
    if keys and request.url.path not in _AUTH_EXEMPT_PATHS_SAT:
        key = request.headers.get("x-api-key") or ""
        if not key:
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                key = auth.split(" ", 1)[1].strip()
        if key not in keys:
            return JSONResponse(
                status_code=401,
                content={"code": "UNAUTHORIZED", "message": "缺少或无效的 API Key，请在请求头中携带 X-API-Key。"},
            )
    return await call_next(request)


# FastAPI 的 state 是运行时动态属性；给类型检查一个显式 cast
cast(Any, app).state.progress_manager = progress_manager

# 确保输出根目录存在（来自配置）
OUTPUT_BASE = get_output_base()
OUTPUT_BASE.mkdir(parents=True, exist_ok=True)
OUTPUT_BASE_STR = str(OUTPUT_BASE)
OUTPUT_URL_PREFIX = get_output_url_prefix()

# === 运行时目录（生产友好布局） ===
# - 页面：<project>/web
# - 静态：<project>/static
# - 输出：config.OUTPUT_BASE（默认 resources/outputs）
os.makedirs(os.path.join(BASE_DIR, 'static'), exist_ok=True)
os.makedirs(os.path.join(BASE_DIR, 'web'), exist_ok=True)

app.mount(
    '/static',
    StaticFiles(directory=os.path.join(BASE_DIR, 'static')),
    name='static'
)

# 暴露生成产物用于直链访问（如 /_out/<task>/report/analysis_report_ms.pdf）。
# 说明：仍保留 /download/{rel_path} 作为程序化访问的安全替代方案。
app.mount(
    OUTPUT_URL_PREFIX.rstrip('/'),
    StaticFiles(directory=OUTPUT_BASE_STR),
    name='out'
)

DEFAULT_PORT = int(os.environ.get('SMART_PORT', '24255'))
DEFAULT_HOST = os.environ.get('SMART_HOST', '127.0.0.1')
# 是否在任务完成前预生成全部打包/报告（上线建议 True）
PREGENERATE_ALL_ARTIFACTS = os.environ.get("PREGENERATE_ALL_ARTIFACTS", "1") == "1"

# 1. 动态获取当前项目根目录，并标准化为绝对路径
BASE_DIR = os.path.abspath(os.path.dirname(__file__))

# 2. 尝试读取环境变量（生产环境下通过 Docker 或 .env 注入）
_env_allowed = os.environ.get('ALLOWED_PATH_BASES', '').strip()

# 兼容不同的路径分隔符
for sep in (';', ','):
    _env_allowed = _env_allowed.replace(sep, ',')
env_paths = [p.strip() for p in _env_allowed.split(',') if p.strip()]

# 3. 🚨 核心改造：使用 os.path.abspath 对所有路径进行强制规范化！
# 这样无论在 Windows 还是 Linux，斜杠方向和盘符大小写都会被统一，彻底杜绝 403 误杀。
if env_paths:
    ALLOWED_PATH_BASES = [os.path.realpath(os.path.abspath(p)) for p in env_paths]
else:
    # 生产/本地免配置默认回退逻辑
    ALLOWED_PATH_BASES = [
        os.path.realpath(os.path.abspath(os.path.join(BASE_DIR, 'resources', 'input'))),
        os.path.realpath(os.path.abspath(os.path.join(BASE_DIR, 'resources', 'outputs'))),
        os.path.realpath(os.path.abspath(os.path.join(BASE_DIR, 'tests', 'resources')))
    ]

# 始终把当前配置生效的 input/output 根加入白名单，避免 .env 中 output/outputs
# 拼写不一致时误拒当前任务产物；不扩大到 input/output 之外的目录。
for _configured_base in (INPUT_BASE_STR, OUTPUT_BASE_STR):
    _resolved_base = os.path.realpath(os.path.abspath(_configured_base))
    if _resolved_base not in ALLOWED_PATH_BASES:
        ALLOWED_PATH_BASES.append(_resolved_base)

# 启动时记录生效白名单（避免 stdout 污染，走结构化日志）
logger.info('当前系统生效的白名单路径有：%s', ALLOWED_PATH_BASES)


def _resolve_ui_page(page_name: str) -> tuple[str | None, list[str]]:
    """按 web/ 约定解析 UI 页面路径，并兼容旧版回退。"""
    safe_name = os.path.basename(str(page_name or '').strip())
    if not safe_name:
        return None, []
    candidates = [
        os.path.join(BASE_DIR, 'web', safe_name),
        os.path.join(BASE_DIR, safe_name),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p, candidates
    return None, candidates


def _ensure_task_output_dir(task_basename: str) -> str:
    """解析并校验 OUTPUT_BASE 下的任务输出目录。"""
    if not task_basename:
        raise HTTPException(status_code=400, detail='task_basename 不能为空')
    if any(sep in task_basename for sep in ('..', '/', '\\', ':')):
        raise HTTPException(status_code=400, detail='task_basename 非法')
    candidate = os.path.realpath(os.path.join(OUTPUT_BASE_STR, task_basename))
    base_real = os.path.realpath(OUTPUT_BASE_STR)
    try:
        if os.path.commonpath([base_real, candidate]) != base_real:
            raise HTTPException(status_code=403, detail='路径越界')
    except ValueError:
        raise HTTPException(status_code=403, detail='路径越界')
    if not os.path.isdir(candidate):
        raise HTTPException(status_code=404, detail=f'输出目录不存在: {task_basename}')
    return candidate


def _normalize_whitelist(paths):
    cleaned = []
    for raw in paths:
        if not raw:
            continue
        abs_p = os.path.normcase(os.path.realpath(os.path.abspath(str(raw))))
        cleaned.append(abs_p)
    return sorted(set(cleaned))


ALLOWED_BASES = _normalize_whitelist(ALLOWED_PATH_BASES)

_env_allowed_output = os.environ.get('ALLOWED_OUTPUT_ROOTS', '').strip()
for sep in (';', ','):
    _env_allowed_output = _env_allowed_output.replace(sep, ',')
_env_output_paths = [p.strip() for p in _env_allowed_output.split(',') if p.strip()]
if _env_output_paths:
    ALLOWED_OUTPUT_BASES = _normalize_whitelist(_env_output_paths)
else:
    ALLOWED_OUTPUT_BASES = _normalize_whitelist([OUTPUT_BASE_STR])


def _is_path_allowed(user_path: str) -> bool:
    resolved = os.path.normcase(_resolve_user_path(user_path))
    for base in ALLOWED_BASES:
        try:
            if os.path.commonpath([base, resolved]) == base:
                return True
        except ValueError:
            # Different drive letters on Windows are never allowed.
            continue
    return False


def _is_output_root_allowed(user_path: str) -> bool:
    resolved = os.path.normcase(_resolve_user_path(user_path))
    for base in ALLOWED_OUTPUT_BASES:
        try:
            if os.path.commonpath([base, resolved]) == base:
                return True
        except ValueError:
            continue
    return False


def _resolve_user_path(user_path: str) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(user_path)))


def _build_manifest_index(result: dict | None):
    return _svc_build_manifest_index(result, logger=logger)


def _output_abs(path: str | None) -> str:
    """绝对路径（统一走 download_payload_service）。"""
    return _svc_output_abs(path)


def _output_rel(path: str | None) -> str:
    """相对 OUTPUT_BASE 的路径（用于 /download），越界返回空串。"""
    return _svc_output_rel(path, OUTPUT_BASE_STR)


def _download_url(rel: str | None) -> str:
    """根据相对路径（相对 OUTPUT_BASE）构建公开下载 URL。"""
    return _svc_download_url(rel, OUTPUT_URL_PREFIX)


def _source_download_task_id_from_rel(rel_path: str) -> str:
    rel = str(rel_path or '').replace('\\', '/').strip().lstrip('/')
    parts = [p for p in rel.split('/') if p]
    if not parts or parts[-1] != 'source_original_clip.tif':
        return ''
    task_dir = parts[0]
    if task_dir == 'auto_rx' or 'source_imagery' in parts[:-1] or not task_dir.startswith('auto_rx_'):
        raise HTTPException(status_code=403, detail='源影像下载路径必须位于当前 auto_rx_<task_id> 任务目录内')
    if len(parts) != 2:
        raise HTTPException(status_code=403, detail='源影像下载禁止使用固定子目录或跨任务路径')
    return task_dir


AOI_STAGE_BASE = os.path.join(INPUT_BASE_STR, 'aoi_stage')
os.makedirs(AOI_STAGE_BASE, exist_ok=True)


def _aoi_retention_seconds() -> int:
    try:
        return max(3600, int(float(os.environ.get('AOI_STAGE_RETENTION_SECONDS', '86400'))))
    except Exception:
        return 86400


def _aoi_max_preview_side() -> int:
    try:
        return max(256, min(2048, int(float(os.environ.get('AOI_PREVIEW_MAX_SIDE', '1024')))))
    except Exception:
        return 1024


def _aoi_max_window_wh() -> tuple[int, int]:
    try:
        w = max(256, int(float(os.environ.get('AOI_MAX_WINDOW_WIDTH', '3000'))))
        h = max(256, int(float(os.environ.get('AOI_MAX_WINDOW_HEIGHT', '3000'))))
        return (w, h)
    except Exception:
        return (3000, 3000)


def _aoi_preview_mode() -> str:
    """AOI 预览模式：hybrid（默认）/ image / tiles。"""
    mode = str(os.environ.get('AOI_PREVIEW_MODE', 'hybrid')).strip().lower()
    if mode in ('image', 'tiles', 'hybrid'):
        return mode
    return 'hybrid'


def _frontend_raster_parse_max_mb() -> int:
    try:
        val = int(float(os.environ.get('FRONTEND_RASTER_PARSE_MAX_MB', '24')))
    except Exception:
        val = 24
    return max(1, min(512, val))


def _cleanup_aoi_stage_dirs(base_dir: str | None = None, *, retention_seconds: int | None = None) -> int:
    root = os.path.realpath(base_dir or AOI_STAGE_BASE)
    if not os.path.isdir(root):
        return 0
    keep_sec = int(retention_seconds) if retention_seconds is not None else _aoi_retention_seconds()
    now = time.time()
    deleted = 0
    for name in os.listdir(root):
        path = os.path.join(root, name)
        if not os.path.isdir(path):
            continue
        try:
            age = now - os.path.getmtime(path)
            if age >= keep_sec:
                shutil.rmtree(path, ignore_errors=True)
                deleted += 1
        except Exception:
            continue
    return deleted


def _aoi_stage_dir(file_id: str) -> str:
    safe_id = ''.join(ch for ch in str(file_id or '') if ch.isalnum() or ch in ('_', '-')).strip()
    if not safe_id:
        raise PrescriptionError('AOI_FILE_ID_INVALID', 'file_id 非法')
    p = os.path.realpath(os.path.join(AOI_STAGE_BASE, safe_id))
    base = os.path.realpath(AOI_STAGE_BASE)
    if not p.startswith(base + os.sep):
        raise PrescriptionError('AOI_FILE_ID_INVALID', 'file_id 非法')
    return p


def _make_preview_rgb_u8(src: rasterio.io.DatasetReader, max_side: int = 1024) -> np.ndarray:
    h, w = int(src.height), int(src.width)
    if h <= 0 or w <= 0:
        raise PrescriptionError('AOI_IMAGE_SIZE_INVALID', '影像尺寸非法')
    scale = min(1.0, float(max_side) / float(max(h, w)))
    out_h = max(1, int(round(h * scale)))
    out_w = max(1, int(round(w * scale)))

    band_indices = [1]
    if src.count >= 3:
        band_indices = [1, 2, 3]
    arr = src.read(
        indexes=band_indices,
        out_shape=(len(band_indices), out_h, out_w),
        resampling=Resampling.bilinear,
    ).astype(np.float32, copy=False)

    nodata = src.nodata
    if nodata is not None:
        arr = np.where(arr == float(nodata), np.nan, arr)

    if arr.shape[0] == 1:
        arr = np.repeat(arr, 3, axis=0)

    rgb = np.zeros_like(arr, dtype=np.uint8)
    for c in range(3):
        ch = arr[c]
        vals = ch[np.isfinite(ch)]
        if vals.size <= 0:
            continue
        lo = float(np.nanpercentile(vals, 2))
        hi = float(np.nanpercentile(vals, 98))
        if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
            lo = float(np.nanmin(vals))
            hi = float(np.nanmax(vals))
        if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
            continue
        scaled = np.clip((ch - lo) / (hi - lo + 1e-8) * 255.0, 0.0, 255.0)
        rgb[c] = np.nan_to_num(scaled, nan=0.0).astype(np.uint8, copy=False)
    return np.transpose(rgb, (1, 2, 0))


def _save_as_cog(src_path: str, cog_path: str) -> None:
    """将源 TIFF 转为 COG，便于瓦片预览与 HTTP Range 读取。"""
    os.makedirs(os.path.dirname(cog_path), exist_ok=True)
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
        rio_copy(
            src_path,
            cog_path,
            driver='COG',
            overview_resampling='average',
            blocksize=512,
            compress='DEFLATE',
            bigtiff='IF_SAFER',
        )


def _tile_bounds_3857(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    origin_shift = 20037508.342789244
    n = 2 ** int(z)
    tile_span = (2.0 * origin_shift) / float(n)
    minx = -origin_shift + float(x) * tile_span
    maxx = minx + tile_span
    maxy = origin_shift - float(y) * tile_span
    miny = maxy - tile_span
    return minx, miny, maxx, maxy


def _render_cog_tile_png(cog_path: str, z: int, x: int, y: int, tile_size: int = 256) -> bytes:
    """从 COG 渲染 WebMercator XYZ 瓦片并输出 PNG 字节。"""
    if z < 0 or x < 0 or y < 0 or x >= (2 ** z) or y >= (2 ** z):
        raise PrescriptionError('AOI_TILE_XYZ_INVALID', 'XYZ tile coordinate out of range')

    minx, miny, maxx, maxy = _tile_bounds_3857(z, x, y)

    from PIL import Image

    def _empty_png() -> bytes:
        buf = BytesIO()
        Image.new('RGBA', (tile_size, tile_size), (0, 0, 0, 0)).save(buf, format='PNG')
        return buf.getvalue()

    with rasterio.open(cog_path) as src:
        with WarpedVRT(src, crs='EPSG:3857', resampling=Resampling.bilinear) as vrt:
            left = max(minx, float(vrt.bounds.left))
            right = min(maxx, float(vrt.bounds.right))
            bottom = max(miny, float(vrt.bounds.bottom))
            top = min(maxy, float(vrt.bounds.top))
            if left >= right or bottom >= top:
                return _empty_png()

            win = rio_window_from_bounds(minx, miny, maxx, maxy, transform=vrt.transform)
            if win.width <= 0 or win.height <= 0:
                return _empty_png()

            band_indices = [1, 2, 3] if vrt.count >= 3 else [1]
            arr = vrt.read(
                indexes=band_indices,
                window=win,
                out_shape=(len(band_indices), tile_size, tile_size),
                resampling=Resampling.bilinear,
            ).astype(np.float32, copy=False)

            nodata = vrt.nodata
            if nodata is not None:
                arr = np.where(arr == float(nodata), np.nan, arr)

            if arr.shape[0] == 1:
                arr = np.repeat(arr, 3, axis=0)

            rgb = np.zeros((tile_size, tile_size, 3), dtype=np.uint8)
            for c in range(3):
                ch = arr[c]
                vals = ch[np.isfinite(ch)]
                if vals.size <= 0:
                    continue
                lo = float(np.nanpercentile(vals, 2))
                hi = float(np.nanpercentile(vals, 98))
                if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
                    lo = float(np.nanmin(vals))
                    hi = float(np.nanmax(vals))
                if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
                    continue
                scaled = np.clip((ch - lo) / (hi - lo + 1e-8) * 255.0, 0.0, 255.0)
                rgb[:, :, c] = np.nan_to_num(scaled, nan=0.0).astype(np.uint8, copy=False)


            buf = BytesIO()
            Image.fromarray(rgb).save(buf, format='PNG')
            return buf.getvalue()


def _estimate_preview_zoom_range(bounds_wgs84: list[list[float]], width: int, height: int) -> tuple[int, int]:
    """根据源像元大小估算瓦片预览的最小/最大缩放级别。"""
    try:
        south, west = bounds_wgs84[0]
        north, east = bounds_wgs84[1]
        lon_span = abs(float(east) - float(west))
        lat_mid = (float(north) + float(south)) * 0.5
        lat_rad = math.radians(max(-85.0, min(85.0, lat_mid)))
        meters_per_deg_lon = 111320.0 * max(0.2, math.cos(lat_rad))
        span_m = max(1.0, lon_span * meters_per_deg_lon)
        px_m = span_m / float(max(1, width))
        z = int(round(math.log2(156543.03392804097 / max(1e-6, px_m))))
        max_zoom = max(10, min(22, z))
        min_zoom = max(0, min(12, max_zoom - 6))
        return min_zoom, max_zoom
    except Exception:
        return 0, 18


def _bounds_to_wgs84(bounds, crs) -> list[list[float]]:
    left, bottom, right, top = float(bounds.left), float(bounds.bottom), float(bounds.right), float(bounds.top)
    if not crs:
        return [[bottom, left], [top, right]]
    xs, ys = rio_transform(crs, CRS.from_epsg(4326), [left, left, right, right], [bottom, top, bottom, top])
    west, east = float(min(xs)), float(max(xs))
    south, north = float(min(ys)), float(max(ys))
    return [[south, west], [north, east]]


# 兼容旧名字（如果其他地方还在调用）
_rel_to_base = _output_rel



def _collect_download_payload(result: dict[str, Any]) -> tuple[Any, Any, Any]:
    """
    Build payload pieces for progress/result.

    Returns:
      extra: flat fields (including *_abs)
      download_groups: download urls (if under OUTPUT_BASE)
      zip_bundles: zip bundles (may be empty if not created)
    """
    return _svc_collect_download_payload(
        result,
        output_base_str=OUTPUT_BASE_STR,
        output_url_prefix=OUTPUT_URL_PREFIX,
        logger=logger,
    )


def _to_float_or_none(v: str | None) -> float | None:
    if v is None:
        return None
    v = str(v).strip()
    if v == "":
        return None
    return float(v)


def _parse_band_mapping_json(raw: str | None) -> dict[str, int] | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    data = json.loads(text)
    if not isinstance(data, dict):
        raise PrescriptionError('BAND_MAPPING_INVALID', 'band_mapping_json 必须是 JSON 对象。')
    return data


def _resolve_red_re_nir_mapping(multi_band_path: str, manual_mapping: dict[str, int] | None = None) -> dict[str, int]:
    with rasterio.open(multi_band_path) as src:
        band_count = int(src.count)

    if manual_mapping is not None:
        try:
            red_idx = int(manual_mapping['red'])
            rededge_idx = int(manual_mapping['rededge'])
            nir_idx = int(manual_mapping['nir'])
        except Exception as e:
            raise PrescriptionError('BAND_MAPPING_INVALID', '手工映射必须包含 red、rededge、nir 的整数波段号。') from e
        if (
            red_idx <= 0
            or rededge_idx <= 0
            or nir_idx <= 0
            or red_idx > band_count
            or rededge_idx > band_count
            or nir_idx > band_count
        ):
            raise PrescriptionError('BAND_MAPPING_INVALID', '手工映射波段号超出影像波段范围。')
        return {'red': red_idx, 'rededge': rededge_idx, 'nir': nir_idx}

    if band_count < 3:
        raise PrescriptionError('BAND_COUNT_INSUFFICIENT', '正式处方至少需要 red、rededge、nir 三个关键波段。')

    tags = [str(t or '').strip().upper() for t in detect_band_order(multi_band_path)]
    if 'R' in tags and 'RE' in tags and 'NIR' in tags:
        return {'red': tags.index('R') + 1, 'rededge': tags.index('RE') + 1, 'nir': tags.index('NIR') + 1}

    # Fallback for unlabeled 3-band clips saved as [red, rededge, nir].
    if band_count == 3:
        return {'red': 1, 'rededge': 2, 'nir': 3}

    raise PrescriptionError('BAND_IDENTIFY_FAILED', '未识别到 RED/RE/NIR，请上传含三关键波段的影像或传入 band_mapping_json。')


def _is_empty_like(v: Any) -> bool:
    return _is_empty_like_shared(v)


def _validate_unsupported_legacy_params(params: dict[str, Any]) -> None:
    """调用方若尝试覆盖统一内核已移除参数，则快速失败。"""
    _validate_unsupported_legacy_params_shared(params)


_LEGACY_RX_FORM_KEYS = {
    'global_min',
    'global_max',
    'levels',
    'level_rates',
    'classification_mode',
    'generate_level_raster',
    'skip_classification',
    'level_ranges',
}


async def _reject_legacy_rx_form_fields(request: Request) -> str | None:
    try:
        form = await request.form()
    except Exception:
        return None
    hit = sorted(k for k in _LEGACY_RX_FORM_KEYS if k in form)
    if not hit:
        return None
    return (
        '[LEGACY_PARAM_REMOVED] /api/start-prescription 已切换统一处方内核，不再接收以下旧参数: '
        + ', '.join(hit)
    )


def _normalize_unified_rx_params(raw_params: dict[str, Any]) -> dict[str, Any]:
    return _normalize_unified_rx_params_shared(raw_params, default_output_root=OUTPUT_BASE_STR)

def _save_upload_file(upload, target_path: str):
    """旧版同步文件保存器（为向后兼容保留）。

    注意：在 `async def` 路由中调用会阻塞事件循环。
    新代码应优先使用 `_save_upload_file_async`。
    """
    with open(target_path, 'wb') as f:
        while True:
            chunk = upload.file.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)


from starlette.types import ASGIApp, Receive, Scope, Send
import json as _json


class AsgiLimitUploadSize:
    """底层 ASGI 中间件：精确统计流式传输累计字节数，免疫 chunked 绕过。

    Notes:
    - We purposely read MAX_UPLOAD_BYTES from env per-request so unit tests or
      hot-reloads can adjust limits without needing to re-import the module.
    """

    def __init__(self, app: ASGIApp, max_upload_bytes: int | None = None):
        self.app = app
        # Keep as a default/fallback. Real value is read per-request.
        self.max_upload_bytes = int(max_upload_bytes) if max_upload_bytes is not None else -1

    def _get_limit(self) -> int:
        try:
            return int(os.environ.get('MAX_UPLOAD_BYTES', str(self.max_upload_bytes)))
        except Exception:
            return int(self.max_upload_bytes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope.get('type') != 'http':
            await self.app(scope, receive, send)
            return

        limit = self._get_limit()
        if limit <= 0:
            await self.app(scope, receive, send)
            return

        total_bytes = 0
        limit_exceeded = False

        async def receive_wrapper() -> dict:
            nonlocal total_bytes, limit_exceeded
            message = await receive()
            if message.get('type') == 'http.request':
                body = message.get('body', b'') or b''
                if not limit_exceeded:
                    total_bytes += len(body)
                    if total_bytes > limit:
                        limit_exceeded = True
                        # Cut off request body stream early
                        return {'type': 'http.request', 'body': b'', 'more_body': False}
                else:
                    # If the client keeps sending body after we already exceeded,
                    # keep draining via empty bodies.
                    return {'type': 'http.request', 'body': b'', 'more_body': False}
            return message

        async def send_wrapper(message: dict):
            if limit_exceeded and message.get('type') == 'http.response.start':
                message['status'] = 413
                message['headers'] = [[b'content-type', b'application/json; charset=utf-8']]
            elif limit_exceeded and message.get('type') == 'http.response.body':
                err_body = _json.dumps(
                    {
                        'code': 'PAYLOAD_TOO_LARGE',
                        'message': f'上传文件实际传输超限，最大允许 {limit / (1024 * 1024):.0f} MB',
                    },
                    ensure_ascii=False,
                ).encode('utf-8')
                message['body'] = err_body
                message['more_body'] = False
            await send(message)

        await self.app(scope, receive_wrapper, send_wrapper)


# 挂载上传体积限制中间件。
# 说明：实际限制会按请求读取环境变量，这里仅为默认值。
app.add_middleware(AsgiLimitUploadSize, max_upload_bytes=int(os.environ.get('MAX_UPLOAD_BYTES', str(1024 * 1024 * 1024))))

# ---- TIFF 魔数校验（可选严格模式） ----
STRICT_TIFF_MAGIC = os.environ.get('STRICT_TIFF_MAGIC', '0') == '1'
VALID_TIFF_HEADERS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


async def _validate_tiff_magic(upload: UploadFile) -> None:
    """校验 TIFF 头部魔数。

    兼容模式下仅记录告警；严格模式下抛出 HTTPException(415)。
    """
    try:
        header = await upload.read(4)
        is_valid = any(header.startswith(sig) for sig in VALID_TIFF_HEADERS)
        if not is_valid:
            if STRICT_TIFF_MAGIC:
                raise HTTPException(
                    status_code=415,
                    detail=f"Unsupported Media Type: 文件 {upload.filename} 不是合法的 TIFF 影像格式。",
                )
            logger.warning('[安全警告] 上传的文件 %s 缺失 TIFF 魔数，可能为伪造后缀！header=%r', upload.filename, header)
    finally:
        # 关键：重置读指针，避免后续保存丢字节
        try:
            await upload.seek(0)
        except Exception:
            pass


async def _save_upload_file_async(upload: UploadFile, target_path: str, chunk_size: int = 1024 * 1024) -> None:
    """异步流式保存，避免阻塞 FastAPI 事件循环。

    支持可选 TIFF 魔数校验（STRICT_TIFF_MAGIC）。
    """
    os.makedirs(os.path.dirname(target_path), exist_ok=True)

    try:
        import aiofiles  # type: ignore
    except Exception as e:
        logger.warning("aiofiles not available (%s); falling back to threadpool upload save", e)
        await run_in_threadpool(_save_upload_file, upload, target_path)
        return

    # Magic-number check for TIFF-like uploads (based on filename)
    try:
        fn = (upload.filename or '').lower()
        if fn.endswith('.tif') or fn.endswith('.tiff'):
            await _validate_tiff_magic(upload)
    except HTTPException:
        raise
    except Exception as e:
        logger.warning('TIFF magic validation skipped due to error: %s', e)
        try:
            await upload.seek(0)
        except Exception:
            pass

    async with aiofiles.open(target_path, 'wb') as f:
        while True:
            chunk = await upload.read(chunk_size)
            if not chunk:
                break
            await f.write(chunk)


async def _collect_named_band_uploads_async(files: list[UploadFile], input_dir: str) -> dict[str, str]:
    """Async version of `_collect_named_band_uploads`."""
    band_aliases = {
        'red': 'R',
        'green': 'G',
        'blue': 'B',
        'rededge': 'RE',
        're': 'RE',
        'nir': 'NIR',
    }
    saved_paths: dict[str, str] = {}
    os.makedirs(input_dir, exist_ok=True)
    for idx, file in enumerate(files or [], start=1):
        raw_name = os.path.basename(file.filename or f'band_{idx}.tif')
        target_path = os.path.join(input_dir, raw_name)
        await _save_upload_file_async(file, target_path)
        lower_name = raw_name.lower()
        if not lower_name.endswith(('.tif', '.tiff')):
            continue
        for suffix, band_tag in band_aliases.items():
            if f'_{suffix}.tif' in lower_name or f'_{suffix}.tiff' in lower_name:
                saved_paths[band_tag] = target_path
                break
    return saved_paths


# --- request diagnostics (helpful for duplicate GET / investigations) ---
_SENSITIVE_LOG_QUERY_KEYS = {'key', 'token', 'access_token', 'client_secret', 'api_key'}


def _sanitize_query_for_log(query: str) -> str:
    raw = str(query or '')
    if not raw:
        return ''
    try:
        pairs = parse_qsl(raw, keep_blank_values=True)
        masked = [
            (k, '***' if str(k).lower() in _SENSITIVE_LOG_QUERY_KEYS else v)
            for k, v in pairs
        ]
        return urlencode(masked, doseq=True)
    except Exception:
        sanitized = raw
        for key in _SENSITIVE_LOG_QUERY_KEYS:
            sanitized = re.sub(rf'(?i)(^|[?&])({re.escape(key)})=([^&]*)', rf'\1\2=***', sanitized)
        return sanitized


def _sanitize_url_for_log(url_value: str) -> str:
    raw = str(url_value or '')
    if not raw:
        return ''
    try:
        parts = urlsplit(raw)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, _sanitize_query_for_log(parts.query), parts.fragment))
    except Exception:
        return _sanitize_query_for_log(raw)


@app.middleware('http')
async def _access_diagnostics(request: Request, call_next):
    try:
        out_prefix = OUTPUT_URL_PREFIX.rstrip('/')
        if out_prefix and request.url.path.startswith(out_prefix + '/'):
            rel_pre = unquote(request.url.path[len(out_prefix):].lstrip('/'))
            _source_download_task_id_from_rel(rel_pre)
    except HTTPException as exc:
        return JSONResponse(status_code=int(exc.status_code), content={'code': 'FORBIDDEN', 'message': str(exc.detail)})
    response = await call_next(request)
    try:
        ua = request.headers.get('user-agent', '')
        ref = _sanitize_url_for_log(request.headers.get('referer', ''))
        logger.info(
            'ACCESS %s %s?%s status=%s ua=%r referer=%r',
            request.method,
            request.url.path,
            _sanitize_query_for_log(request.url.query),
            getattr(response, 'status_code', 'NA'),
            ua,
            ref,
        )
        out_prefix = OUTPUT_URL_PREFIX.rstrip('/')
        if out_prefix and request.url.path.startswith(out_prefix + '/'):
            rel = unquote(request.url.path[len(out_prefix):].lstrip('/'))
            target = os.path.realpath(os.path.join(OUTPUT_BASE_STR, rel))
            source_task_id = _source_download_task_id_from_rel(rel)
            logger.info(
                'STATIC_DOWNLOAD task_id=%s result_id=%s rel_path=%s target=%s status=%s',
                source_task_id or '-',
                os.path.basename(rel),
                rel,
                target,
                getattr(response, 'status_code', 'NA'),
            )
    except Exception:
        pass
    return response


@app.get(
    '/api/health',
    tags=[MVP_TAG],
    summary='服务健康检查',
    description='用于接入前联调和运行时探活，快速确认服务是否可用。\n\n适用时机：调用核心业务接口前，先检查服务状态；生产监控可周期探活。\n主要入参：无。\n关键返回字段：data.ok（true 表示服务正常）。\n下一步：服务正常后可调用 /api/gen-rx-from-auto 发起自动生成流程。',
)
async def api_health():
    return _api_ok(with_tool_health({'ok': True, 'CACHE_READY': cache_ready(), 'PROVIDER_SEARCH_READY': 'NOT_PROBED', 'PROVIDER_ASSET_READY': 'NOT_PROBED'}, 'satellite_fertilization', __file__, ready=True, resource_ready=True), msg='服务正常')


class SatelliteSceneSearchReq(BaseModel):
    aoi_geojson: dict
    date_start: str
    date_end: str
    max_cloud_cover: int = Field(15, ge=0, le=100)


@app.post('/api/satellite/scenes', tags=[MVP_TAG], summary='Search Satellite scene metadata')
async def api_satellite_scenes(req: SatelliteSceneSearchReq):
    try:
        result = await run_in_threadpool(list_sentinel2_candidates, req.aoi_geojson, req.date_start, req.date_end, req.max_cloud_cover)
        return _api_ok(result)
    except PrescriptionError as exc:
        return _api_err(502 if exc.code.startswith('SATELLITE_') else 400, exc.code, exc.user_msg)


@app.get('/api/provider-health', tags=[MVP_TAG], summary='卫星数据源健康检查')
async def api_provider_health():
    """Operations endpoint; it is not part of the ordinary user flow."""
    health = await run_in_threadpool(Element84EarthSearchProvider().health)
    return _api_ok(health, msg='卫星数据源健康检查完成')


_ALGO_VERSION_INFO_SAT = {
    "id": "satellite_fertilizer",
    "name": "卫星遥感施肥处方算法",
    "version": "0.1.0",
    "build": "2026-05-24",
    "updated_at": "2026-05-24T00:00:00",
}

_ALGO_MANIFEST_SAT = {
    "id": "satellite_fertilizer",
    "name": "卫星遥感施肥处方算法",
    "version": "0.1.0",
    "algorithm_key": "satellite_fertilization",
    "contract_version": "fertilizer-dose-control/1.0",
    "machine_rate_unit": "kg/mu",
    "rate_semantics": "fertilizer_product",
    "dose_control_modes": ["AUTO", "USER_RANGE"],
    "primary_source_mode": "ACTIVE_LOCAL_UPLOAD",
    "service_type": "satellite_fertilizer",
    "capabilities": ["prescription_map", "thematic_figure", "sync_long_request", "stac_auto", "aoi_preview"],
    "input_mode": "multipart",
    "health_path": "/api/health",
    "docs_path": "/docs",
    "start_endpoint": "POST /api/gen-rx-from-upload",
    "secondary_endpoint": "POST /api/gen-rx-from-auto",
    "progress_endpoint": None,
    "result_endpoints": [],
    "download_endpoints": [
        "GET /download/{rel_path}",
        "GET /api/download-pack/{group}/{task_basename}",
    ],
    "output_files": [
        "*_Prescription.tif",
        "*_Prescription.tfw",
        "*_Prescription.prj",
        "*_Prescription_DJI_Prescription.zip",
    ],
    "auth": {"type": "api_key", "header": "X-API-Key", "required": False},
    "safety_notes": ["自动 STAC 入口当前为同步长请求，直接返回完整结果", "任务状态仅用于后台上传/路径任务", "STAC 场景自动检索"],
}


@app.get('/api/version', tags=[MVP_TAG], summary='服务版本信息')
async def api_version_sat():
    return JSONResponse(status_code=200, content={"code": 200, "data": with_tool_version(_ALGO_VERSION_INFO_SAT, "satellite_fertilization", __file__), "msg": "ok"})


@app.get('/api/manifest', tags=[MVP_TAG], summary='服务能力清单')
async def api_manifest_sat():
    return JSONResponse(status_code=200, content={"code": 200, "data": with_tool_manifest(_ALGO_MANIFEST_SAT, "satellite_fertilization", __file__), "msg": "ok"})


@app.get(
    '/api/config',
    tags=[INTERNAL_TAG],
    summary='获取前端运行配置',
    description='返回前端所需的非敏感运行时配置项。',
)
async def get_app_config():
    """Expose non-sensitive frontend runtime config from server-side environment."""
    return {
        'amap_enabled': bool(os.getenv('AMAP_WEB_SERVICE_KEY', '').strip()),
        'tencent_enabled': bool(
            os.getenv('TENCENT_MAP_KEY', '').strip()
            or os.getenv('TENCENT_MAP_WEB_SERVICE_KEY', '').strip()
        ),
        'frontend_raster_parse_max_mb': _frontend_raster_parse_max_mb(),
    }


def _tencent_key() -> str:
    return (
        os.getenv('TENCENT_MAP_KEY', '').strip()
        or os.getenv('TENCENT_MAP_WEB_SERVICE_KEY', '').strip()
    )


def _fmt_tencent_center(location: Any) -> str:
    if not isinstance(location, dict):
        return ''
    lat = location.get('lat')
    lng = location.get('lng')
    if lat is None or lng is None:
        return ''
    try:
        return f"{float(str(lng))},{float(str(lat))}"
    except Exception:
        return ''


def _is_retryable_district_error(exc: HTTPException) -> bool:
    if int(getattr(exc, 'status_code', 0)) in {408, 429}:
        return True
    return int(getattr(exc, 'status_code', 0)) >= 500


def _is_tencent_quota_message(message: str) -> bool:
    msg = str(message or '').strip().lower()
    if not msg:
        return False
    return any(token in msg for token in ('limit', '配额', 'qps', '上限', '频次', '次数'))


async def _fetch_amap_district(client: httpx.AsyncClient, amap_key: str, keywords: str, subdistrict: int) -> dict[str, Any]:
    url = 'https://restapi.amap.com/v3/config/district'
    params = {
        'key': amap_key,
        'keywords': keywords,
        'subdistrict': int(subdistrict),
        'outputs': 'JSON',
        'extensions': 'base',
    }
    try:
        response = await client.get(url, params=params)
        response.raise_for_status()
        data = response.json()
    except httpx.TimeoutException:
        raise HTTPException(status_code=408, detail='高德API请求超时')
    except Exception as e:
        raise HTTPException(status_code=502, detail=f'请求高德地图行政区划接��失败: {e}')

    if str(data.get('status')) == '1':
        data['provider'] = 'amap'
        return data

    info = str(data.get('info') or 'unknown error')
    infocode = str(data.get('infocode') or 'unknown')
    quota_infocodes = {'10003', '10004', '10015', '10021', '10044'}
    status_code = 429 if infocode in quota_infocodes else 400
    raise HTTPException(status_code=status_code, detail=f'高德API返回错误: {info} (infocode={infocode})')


async def _fetch_tencent_district(client: httpx.AsyncClient, tencent_key: str, keywords: str, subdistrict: int) -> dict[str, Any]:
    def _normalize_tencent_children(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            if payload and isinstance(payload[0], list):
                return [x for x in payload[0] if isinstance(x, dict)]
            return [x for x in payload if isinstance(x, dict)]
        return []

    async def _get_tencent_children(parent_id: str | None) -> list[dict[str, Any]]:
        child_url = 'https://apis.map.qq.com/ws/district/v1/getchildren'
        child_params: dict[str, Any] = {'key': tencent_key}
        if parent_id:
            child_params['id'] = str(parent_id)
        try:
            child_resp = await client.get(child_url, params=child_params)
            child_resp.raise_for_status()
            child_data = child_resp.json()
        except httpx.TimeoutException:
            raise HTTPException(status_code=408, detail='腾讯地图下级行政区接口请求超时')
        except Exception as e:
            raise HTTPException(status_code=502, detail=f'请求腾讯地图下级行政区接口失败: {e}')

        child_status = int(child_data.get('status', -1))
        if child_status != 0:
            msg = str(child_data.get('message') or 'unknown error')
            status_code = 429 if _is_tencent_quota_message(msg) else 400
            raise HTTPException(status_code=status_code, detail=f'腾讯地图下级行政区接口错误: {msg}')

        return _normalize_tencent_children(child_data.get('result'))

    search_url = 'https://apis.map.qq.com/ws/district/v1/search'
    search_params = {
        'key': tencent_key,
        'keyword': keywords,
    }
    try:
        search_resp = await client.get(search_url, params=search_params)
        search_resp.raise_for_status()
        search_data = search_resp.json()
    except httpx.TimeoutException:
        raise HTTPException(status_code=408, detail='腾讯地图API请求超时')
    except Exception as e:
        raise HTTPException(status_code=502, detail=f'请求腾讯地图行政区划接口失败: {e}')

    status = int(search_data.get('status', -1))
    if status != 0:
        msg = str(search_data.get('message') or 'unknown error')
        status_code = 429 if _is_tencent_quota_message(msg) else 400
        raise HTTPException(status_code=status_code, detail=f'腾讯地图API返回错误: {msg}')

    result = search_data.get('result')
    districts = result if isinstance(result, list) else []

    keyword_norm = str(keywords or '').strip()
    is_root_query = keyword_norm in {'中国', '中华人民共和国', '全国'}
    if is_root_query and int(subdistrict) > 0:
        root_children = await _get_tencent_children(parent_id=None)
        children = [
            {
                'name': item.get('fullname') or item.get('name') or '',
                'adcode': str(item.get('id') or ''),
                'center': _fmt_tencent_center(item.get('location')),
                'level': str(item.get('level') or ''),
            }
            for item in root_children
        ]
        return {
            'status': '1',
            'info': 'OK',
            'infocode': '10000',
            'provider': 'tencent',
            'districts': [
                {
                    'name': '中国',
                    'adcode': '0',
                    'center': '',
                    'level': 'country',
                    'districts': children,
                }
            ],
        }

    if not districts:
        return {
            'status': '1',
            'info': 'OK',
            'infocode': '10000',
            'provider': 'tencent',
            'districts': [],
        }

    top = districts[0] if isinstance(districts[0], dict) else {}
    top_id = top.get('id')
    children: list[dict[str, Any]] = []

    if int(subdistrict) > 0 and top_id is not None:
        for item in await _get_tencent_children(parent_id=str(top_id)):
            if not isinstance(item, dict):
                continue
            children.append(
                {
                    'name': item.get('fullname') or item.get('name') or '',
                    'adcode': str(item.get('id') or ''),
                    'center': _fmt_tencent_center(item.get('location')),
                    'level': str(item.get('level') or ''),
                }
            )

    return {
        'status': '1',
        'info': 'OK',
        'infocode': '10000',
        'provider': 'tencent',
        'districts': [
            {
                'name': top.get('fullname') or top.get('name') or keywords,
                'adcode': str(top.get('id') or ''),
                'center': _fmt_tencent_center(top.get('location')),
                'level': str(top.get('level') or ''),
                'districts': children,
            }
        ],
    }


@app.get(
    '/api/district',
    tags=[INTERNAL_TAG],
    summary='查询行政区划',
    description='服务端代理高德行政区划查询，避免前端暴露密钥。',
)
async def api_get_district(
    keywords: str = Query('中国', description='查询的行政区划名称'),
    subdistrict: int = Query(1, ge=0, le=3, description='向下返回的级数，1表示只返回下一级'),
):
    """Administrative district query proxy with strict fallback: amap -> tencent."""
    amap_key = os.getenv('AMAP_WEB_SERVICE_KEY', '').strip()
    tencent_key = _tencent_key()

    if not amap_key and not tencent_key:
        raise HTTPException(status_code=500, detail='服务器未配置地图密钥（AMAP_WEB_SERVICE_KEY / TENCENT_MAP_KEY）')

    amap_error: HTTPException | None = None
    tencent_error: HTTPException | None = None
    async with httpx.AsyncClient(timeout=15.0) as client:
        if amap_key:
            try:
                return await _fetch_amap_district(client, amap_key, keywords, int(subdistrict))
            except HTTPException as exc:
                amap_error = exc

        if tencent_key:
            try:
                return await _fetch_tencent_district(client, tencent_key, keywords, int(subdistrict))
            except HTTPException as exc:
                tencent_error = exc

    if tencent_error is not None:
        raise tencent_error
    if amap_error is not None:
        raise amap_error
    raise HTTPException(status_code=502, detail='地图行政区查询失败')

# Chrome DevTools may probe this endpoint automatically; return a valid empty JSON to avoid noisy 404s.
@app.get(
    '/.well-known/appspecific/com.chrome.devtools.json',
    tags=[INTERNAL_TAG],
    summary='DevTools 探测占位接口',
    description='浏览器开发工具探测用占位接口，返回空 JSON 以减少 404 噪音。',
)
async def chrome_devtools_well_known():
    return JSONResponse({})


@app.get(
    '/',
    tags=[INTERNAL_TAG],
    summary='访问前端首页',
    description='返回系统首页 HTML。',
)
async def index(request: Request):
    tpl_path, searched = _resolve_ui_page('index.html')
    try:
        if tpl_path and os.path.isfile(tpl_path):
            with open(tpl_path, 'r', encoding='utf-8') as f:
                html = f.read()
            return HTMLResponse(html)
        else:
            searched_text = '<br>'.join(searched) if searched else '(无)'
            return HTMLResponse(f"<h1>系统启动成功</h1><p>未找到首页文件 index.html。<br>已尝试路径:<br>{searched_text}</p>")
    except Exception as e:
        return _api_err(500, 'INTERNAL_ERROR', f'页面加载失败: {e}')


@app.get('/shared/fertilizer-result-card.js', include_in_schema=False)
async def shared_fertilizer_result_card():
    path = os.path.join(os.path.dirname(BASE_DIR), 'algorithm_runtime', 'web', 'fertilizer_result_card.js')
    return FileResponse(path, media_type='application/javascript; charset=utf-8')


@app.get(
    '/dual-channel',
    tags=[INTERNAL_TAG],
    summary='访问双通道页面',
    description='兼容双通道页面入口，当前复用首页页面。',
)
async def dual_channel_page(request: Request):
    # Keep a single frontend page file (web/index.html).
    return await index(request)


@app.get(
    '/download/{rel_path:path}',
    tags=[MVP_TAG],
    summary='下载结果文件',
    description='按相对路径下载已生成的产物文件（如处方图、报告、压缩包）。\n\n适用时机：在结果接口返回下载路径后获取实际文件。\n主要入参：rel_path（输出目录下的相对路径，必须在系统输出目录内）。\n关键返回字段：直接返回文件流（FileResponse）。\n下一步：若任务尚未完成，请先调用 /api/progress/{task_id} 或 /api/report/{task_id} 获取可下载文件路径。',
)
async def download(rel_path: str):
    if not rel_path:
        raise HTTPException(status_code=404, detail='请求路径为空')
    # Prevent obvious bad inputs early
    if any(x in rel_path for x in (':', '\\')):
        raise HTTPException(status_code=403, detail='请求路径非法')
    source_task_id = _source_download_task_id_from_rel(rel_path)

    base = os.path.realpath(OUTPUT_BASE_STR)
    target = os.path.realpath(os.path.join(base, rel_path))

    # Ensure target is within base directory (no traversal)
    if not target.startswith(base + os.sep) and target != base:
        raise HTTPException(status_code=403, detail='请求路径越界')

    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail='文件不存在')

    logger.info(
        'DOWNLOAD task_id=%s result_id=%s rel_path=%s target=%s',
        source_task_id or '-',
        os.path.basename(str(rel_path or '')),
        rel_path,
        target,
    )
    return FileResponse(target)


async def api_generate_prescription_local(
    file: UploadFile = File(...),
    fertilizer_type: str = Form('urea'),
    nitrogen_percent: str | None = Form(None),
    DAT: int = Form(30),
    crop_type: str = Form('rice'),
    R_product: float | None = Form(None),
    Ns: float = Form(100.0),
    dose_control_mode: str = Form('AUTO'),
    min_rate_kg_per_mu: float | None = Form(None),
    max_rate_kg_per_mu: float | None = Form(None),
):
    """Deprecated compatibility endpoint; forwards to unified PrescriptionEngine kernel."""
    return await handle_generate_prescription_local(
        file=file,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        dat=DAT,
        crop_type=crop_type,
        r_product=R_product,
        ns=Ns,
        dose_control_mode=dose_control_mode,
        min_rate_kg_per_mu=min_rate_kg_per_mu,
        max_rate_kg_per_mu=max_rate_kg_per_mu,
        deps={
            'tmp_root_str': TMP_ROOT_STR,
            'output_base_str': OUTPUT_BASE_STR,
            'save_upload_file_async': _save_upload_file_async,
            'run_in_threadpool': run_in_threadpool,
            'generate_prescription_service': generate_prescription_service,
            'to_float_or_none': _to_float_or_none,
            'normalize_crop_type': normalize_crop_type,
            'output_rel': _output_rel,
            'download_url': _download_url,
            'normalize_execution_layer_payload': _normalize_execution_layer_payload,
            'build_actionable_explain': _build_actionable_explain,
            'api_ok': _api_ok,
            'api_err': _api_err,
            'parse_tagged_error': _parse_tagged_error,
            'logger': logger,
        },
    )


async def api_generate_prescription_auto(req: AutoPrescriptionReq, request: Request):
    """Deprecated compatibility endpoint; forwards to unified PrescriptionEngine kernel."""
    return await handle_generate_prescription_auto(
        req,
        request,
        {
            'tmp_root_str': TMP_ROOT_STR,
            'output_base_str': OUTPUT_BASE_STR,
            'run_in_threadpool': run_in_threadpool,
            'fetch_and_clip_sentinel2_stac': fetch_and_clip_sentinel2_stac,
            'normalize_crop_type': normalize_crop_type,
            'choose_rx_mode_from_scene': _choose_rx_mode_from_scene,
            'scene_month_hint': _scene_month_hint,
            'generate_prescription_service': generate_prescription_service,
            'output_rel': _output_rel,
            'merge_mode_decisions': _merge_mode_decisions,
            'build_actionable_explain': _build_actionable_explain,
            'normalize_push_mode': _normalize_push_mode,
            'register_task_download': _register_task_download,
            'external_base_url': _external_base_url,
            'download_url': _download_url,
            'generate_qr_base64': generate_qr_base64,
            'normalize_execution_layer_payload': _normalize_execution_layer_payload,
            'api_ok': _api_ok,
            'api_err': _api_err,
            'parse_tagged_error': _parse_tagged_error,
            'logger': logger,
        },
    )


dual_channel_engine = PrescriptionEngine(temp_dir=TMP_ROOT_STR)
_qr_download_registry: dict[str, str] = {}


def _rx_download_url_from_path(path: str | None) -> str:
    if not path:
        return ''
    name = os.path.basename(str(path).strip())
    return f'/api/rx-download/{name}' if name else ''


def _normalize_push_mode(raw: Any) -> str:
    mode = str(raw or 'local_qr').strip().lower()
    return mode if mode in ('local_qr', 'dji_cloud') else 'local_qr'


def _build_dynamic_zone_legend(zone_count: int, crop_type: str) -> list[dict[str, Any]]:
    count = max(3, int(zone_count))
    crop_key = normalize_crop_type(crop_type)
    colors = ['#27ae60', '#2ecc71', '#f1c40f', '#e67e22', '#e74c3c']
    if count <= 3:
        labels = ['低', '中', '高'] if crop_key == 'rice' else ['偏低', '正常', '偏高']
    else:
        labels = ['很低', '偏低', '正常', '偏高', '很高']
    legend: list[dict[str, Any]] = []
    for idx in range(1, count + 1):
        lid = idx if idx <= len(labels) else len(labels)
        cid = idx if idx <= len(colors) else len(colors)
        legend.append(
            {
                'id': int(idx),
                'name': f'zone_{int(idx)}',
                'label': str(labels[lid - 1]),
                'color': str(colors[cid - 1]),
            }
        )
    return legend


def _normalize_execution_layer_payload(execution_layer: dict | None, crop_type: str) -> dict[str, Any]:
    layer = dict(execution_layer or {})
    zone_count = max(3, int(layer.get('zone_count') or 3))
    zone_labels = dict(layer.get('zone_labels') or {})
    if len(zone_labels) < zone_count:
        zone_labels = {str(item['id']): item['label'] for item in _build_dynamic_zone_legend(zone_count, crop_type)}
    layer['zone_count'] = int(zone_count)
    layer['zone_labels'] = zone_labels
    layer['zone_legend'] = _build_dynamic_zone_legend(zone_count, crop_type)
    return layer


def generate_qr_base64(url: str) -> str:
    if qrcode is None:
        raise PrescriptionError('QR_DEPENDENCY_MISSING', '缺少 qrcode 依赖，请先安装 requirements.txt。')
    qr = qrcode.QRCode(version=1, box_size=8, border=2)
    qr.add_data(str(url or '').strip())
    qr.make(fit=True)
    img = qr.make_image(fill_color='black', back_color='white')
    buffered = BytesIO()
    img.save(buffered, format='PNG')
    return base64.b64encode(buffered.getvalue()).decode('utf-8')


def _register_task_download(zip_path: str) -> str:
    task_id = f"task_{uuid.uuid4().hex[:12]}"
    _qr_download_registry[task_id] = os.path.realpath(os.path.abspath(zip_path))
    return task_id


def _external_base_url(request: Request) -> str:
    base = str(os.environ.get('PUBLIC_BASE_URL') or '').strip().rstrip('/')
    if base:
        return base
    return str(request.base_url).rstrip('/')


@app.get('/download_task/{task_id}', tags=[INTERNAL_TAG], summary='扫码下载农机ZIP')
async def download_task(task_id: str):
    safe_task_id = str(task_id or '').strip()
    if not safe_task_id or any(x in safe_task_id for x in ('..', '/', '\\', ':')):
        return _api_err(400, 'PARAM_INVALID', 'task_id 非法')

    zip_path = _qr_download_registry.get(safe_task_id)
    if not zip_path:
        return _api_err(404, 'NOT_FOUND', '文件不存在或已过期')

    zip_abs = os.path.realpath(os.path.abspath(zip_path))
    if not os.path.isfile(zip_abs):
        return _api_err(404, 'NOT_FOUND', '文件不存在或已过期')

    filename = os.path.basename(zip_abs)
    return FileResponse(path=zip_abs, filename=filename, media_type='application/zip')


@app.post(
    '/api/start-prescription-path',
    tags=[INTERNAL_TAG],
    summary='路径模式启动处方任务',
    description='根据输入的文件路径与输出目录，启动后台处方任务。\n\n适用时机：当文件已通过其他方式上传至服务器，或需指定输出位置时调用。\n主要入参：input_file_path、output_folder。\n关键返回字段：task_id（任务编号）。\n下一步：使用 /api/progress/{task_id} 查询任务进度。',
)
async def api_start_prescription_path(req: StartPrescriptionPathReq):
    """Path-mode entrypoint.

    Request JSON:
      {"input_file_path": "/abs/in.tif", "output_folder": "/abs/out"}

    Deprecated compatibility endpoint: retains task payload shape but uses unified prescription kernel.
    """
    return await handle_start_prescription_path(
        req,
        {
            'api_ok': _api_ok,
            'api_err': _api_err,
            'service_start_prescription_path': _service_start_prescription_path,
        },
    )


def _run_task_generate_prescription(*args, **kwargs):
    """Compatibility adapter used by legacy start-prescription route services."""
    return task_runner_generate_prescription(*args, **kwargs)


def _move_file_cross_volume_safe(src: str, dst: str) -> None:
    try:
        os.replace(src, dst)
    except OSError:
        if os.path.exists(dst):
            os.remove(dst)
        shutil.move(src, dst)


def _json_response_to_service_result(resp: Any) -> dict[str, Any]:
    """Convert _api_ok/_api_err JSONResponse payloads into compat service result schema."""
    if isinstance(resp, JSONResponse):
        status_code = int(getattr(resp, 'status_code', 500) or 500)
        payload = json.loads((resp.body or b'{}').decode('utf-8')) if getattr(resp, 'body', None) else {}
        if status_code == 200 and int(payload.get('code') or 0) == 200:
            return {
                'ok': True,
                'data': payload.get('data') or {},
                'msg': str(payload.get('msg') or 'success'),
            }
        return {
            'ok': False,
            'http_status': status_code,
            'code': str(payload.get('code') or _biz_code_for_http(status_code)),
            'message': str(payload.get('message') or payload.get('msg') or '请求失败'),
            'detail': payload.get('detail'),
        }
    return {
        'ok': False,
        'http_status': 500,
        'code': 'INTERNAL_ERROR',
        'message': '服务返回了未知响应类型',
    }


async def _service_generate_prescription_local(
    *,
    file: UploadFile,
    fertilizer_type: str,
    nitrogen_percent: str | None,
    dat: int,
    crop_type: str,
    r_product: float | None,
    ns: float,
    region_code: str | None = None,
    dose_control_mode: str = 'AUTO',
    min_rate_kg_per_mu: float | None = None,
    max_rate_kg_per_mu: float | None = None,
) -> dict[str, Any]:
    uid = uuid.uuid4().hex
    safe_name = os.path.basename(file.filename or f'local_{uid}.tif')
    upload_path = os.path.join(TMP_ROOT_STR, f'compat_local_{uid}_{safe_name}')
    out_path = os.path.join(OUTPUT_BASE_STR, f'compat_local_{uid}.tif')
    try:
        strict_crop_type = _normalize_crop_type_strict(crop_type)
        strict_region_code = None if region_code is None else _normalize_region_code_strict(region_code)
        await _save_upload_file_async(file, upload_path)
        result = await run_in_threadpool(
            generate_prescription_service,
            input_tif=upload_path,
            output_tif=out_path,
            fertilizer_type=fertilizer_type,
            nitrogen_percent=_to_float_or_none(nitrogen_percent),
            dat=int(dat),
            product_dose_kg_mu=float(r_product if r_product is not None else 15.0),
            ns_kg_ha=float(ns),
            output_mode='quantitative',
            crop_geojson=None,
            band_mapping=None,
            scene_month_hint=None,
            crop_type=strict_crop_type,
            quality_decision=None,
            region_code=strict_region_code,
            dose_control_mode=dose_control_mode,
            min_rate_kg_per_mu=min_rate_kg_per_mu,
            max_rate_kg_per_mu=max_rate_kg_per_mu,
        )
        rel = _output_rel((result or {}).get('output_file'))
        data = {
            'prescription_file': rel,
            'prescription_url': _download_url(rel) if rel else '',
            'statistics': (result or {}).get('statistics') or {},
            'nitrogen_statistics': (result or {}).get('nitrogen_statistics') or {},
            'recommendation_summary': (result or {}).get('recommendation_summary') or {},
            'recommendation_units': (result or {}).get('recommendation_units') or {},
        }
        return {'ok': True, 'data': data, 'msg': '本地处方生成成功'}
    except Exception as e:
        code, msg = _parse_tagged_error(e)
        return {'ok': False, 'http_status': 400 if code != 'INTERNAL_ERROR' else 500, 'code': code, 'message': msg}
    finally:
        try:
            if os.path.exists(upload_path):
                os.remove(upload_path)
        except Exception:
            pass


async def _service_generate_prescription_auto(*, req: Any, request: Request) -> dict[str, Any]:
    req_obj = req if isinstance(req, AutoPrescriptionReq) else AutoPrescriptionReq(**dict(req or {}))
    if _normalize_push_mode(req_obj.push_mode) == 'dji_cloud' and not str(req_obj.drone_sn or '').strip():
        return {
            'ok': False,
            'http_status': 400,
            'code': 'PARAM_INVALID',
            'message': '云端推送必须填写无人机编号 drone_sn。',
        }

    mapped = GenRxFromAutoReq(
        aoi_geojson=req_obj.aoi_geojson,
        date_start=req_obj.date_start,
        date_end=req_obj.date_end,
        max_cloud_cover=req_obj.max_cloud_cover,
        fertilizer_type=req_obj.fertilizer_type,
        nitrogen_percent=req_obj.nitrogen_percent,
        DAT=req_obj.DAT,
        crop_type=req_obj.crop_type,
        Ns=req_obj.Ns,
        R_product=req_obj.R_product,
        target_fertilization_date=req_obj.target_fertilization_date,
        max_scene_age_days=req_obj.max_scene_age_days,
        qualitative_cloud_threshold=req_obj.qualitative_cloud_threshold,
        preferred_scene_id=req_obj.preferred_scene_id,
        push_mode=req_obj.push_mode,
        drone_sn=req_obj.drone_sn,
        region_code=req_obj.region_code,
        dose_control_mode=req_obj.dose_control_mode,
        min_rate_kg_per_mu=req_obj.min_rate_kg_per_mu,
        max_rate_kg_per_mu=req_obj.max_rate_kg_per_mu,
    )
    resp = await run_gen_rx_from_auto(
        mapped,
        request,
        {
            'logger': logger,
            'api_ok': _api_ok,
            'api_err': _api_err,
            'parse_tagged_error': _parse_tagged_error,
            'tmp_root_getter': lambda: TMP_ROOT_STR,
            'output_base_getter': lambda: OUTPUT_BASE_STR,
            'run_in_threadpool': run_in_threadpool,
            'run_threadpool_with_timeout': _run_threadpool_with_timeout,
            'auto_stac_timeout_sec_getter': lambda: _AUTO_STAC_TIMEOUT_SEC,
            'auto_rx_timeout_sec_getter': lambda: _AUTO_RX_TIMEOUT_SEC,
            'fetch_stac_getter': lambda: fetch_and_clip_sentinel2_stac,
            'generate_prescription_service': generate_prescription_service,
            'normalize_crop_type': normalize_crop_type,
            'normalize_push_mode': _normalize_push_mode,
            'output_rel': _output_rel,
            'download_url': _download_url,
            'register_task_download': _register_task_download,
            'external_base_url': _external_base_url,
            'generate_qr_base64': generate_qr_base64,
            'normalize_execution_layer_payload': _normalize_execution_layer_payload,
            'api_ok': _api_ok,
            'api_err': _api_err,
            'parse_tagged_error': _parse_tagged_error,
            'logger': logger,
            'build_download_assets': _build_download_assets,
            'build_quality_trace_payload': _build_quality_trace_payload,
            'build_actionable_explain': _build_actionable_explain,
            'choose_rx_mode_from_scene': _choose_rx_mode_from_scene,
            'scene_month_hint': _scene_month_hint,
            'merge_mode_decisions': _merge_mode_decisions,
            'format_candidate_scenes_for_ui': _format_candidate_scenes_for_ui,
        },
    )
    return _json_response_to_service_result(resp)


async def _service_start_prescription_upload(
    *,
    request: Request,
    image: UploadFile,
    fertilizer_type: str,
    nitrogen_percent: str | None,
    ns: float,
    dat: int,
    crop_type: str,
    region_code: str | None,
    dose_control_mode: str = 'AUTO',
    min_rate_kg_per_mu: float | None = None,
    max_rate_kg_per_mu: float | None = None,
) -> dict[str, Any]:
    _ = request
    try:
        strict_crop_type = _normalize_crop_type_strict(crop_type)
        strict_region_code = None if region_code is None else _normalize_region_code_strict(region_code)
        task_id = progress_manager.create_task()
        input_dir = os.path.join(INPUT_BASE_STR, f'task_{task_id}')
        os.makedirs(input_dir, exist_ok=True)
        src_name = os.path.basename(image.filename or f'{task_id}.tif')
        src_path = os.path.join(input_dir, src_name)
        await _save_upload_file_async(image, src_path)
        enqueue_generate_prescription(
            task_id=task_id,
            params={
                'output_root': OUTPUT_BASE_STR,
                'fertilizer_type': fertilizer_type,
                'nitrogen_percent': _to_float_or_none(nitrogen_percent),
                'Ns': float(ns),
                'DAT': int(dat),
                'crop_type': strict_crop_type,
                'region_code': strict_region_code,
                'dose_control_mode': dose_control_mode,
                'min_rate_kg_per_mu': min_rate_kg_per_mu,
                'max_rate_kg_per_mu': max_rate_kg_per_mu,
            },
            img_path=src_path,
            keep_input_file=True,
            runner=task_runner_generate_prescription,
        )
        return {'ok': True, 'data': {'task_id': task_id}, 'msg': '任务已创建'}
    except Exception as e:
        code, msg = _parse_tagged_error(e)
        return {'ok': False, 'http_status': 400 if code != 'INTERNAL_ERROR' else 500, 'code': code, 'message': msg}


async def _service_start_prescription_multifiles(
    *,
    files: list[UploadFile],
    fertilizer_type: str,
    nitrogen_percent: str | None,
    ns: float,
    dat: int,
    crop_type: str,
    region_code: str | None = None,
    dose_control_mode: str = 'AUTO',
    min_rate_kg_per_mu: float | None = None,
    max_rate_kg_per_mu: float | None = None,
) -> dict[str, Any]:
    required_tags = ['R', 'G', 'RE', 'NIR']
    staging_id = uuid.uuid4().hex
    input_dir = os.path.join(TMP_ROOT_STR, f'pending_{staging_id}')
    os.makedirs(input_dir, exist_ok=True)
    try:
        strict_crop_type = _normalize_crop_type_strict(crop_type)
        strict_region_code = None if region_code is None else _normalize_region_code_strict(region_code)
        band_paths = await _collect_named_band_uploads_async(files, input_dir)
        missing_tags = [tag for tag in required_tags if not str((band_paths or {}).get(tag) or '').strip()]
        if missing_tags:
            return {
                'ok': False,
                'http_status': 400,
                'code': 'BAND_COUNT_INSUFFICIENT',
                'message': '多文件波段缺失，至少需要 R/G/RE/NIR。',
                'detail': {'missing_tags': missing_tags, 'required_tags': required_tags},
            }

        merged_path = os.path.join(input_dir, f'{staging_id}_multiband.tif')
        try:
            merge_single_bands_to_multiband(
                {
                    'R': band_paths['R'],
                    'G': band_paths['G'],
                    'RE': band_paths['RE'],
                    'NIR': band_paths['NIR'],
                },
                merged_path,
            )
        except Exception as merge_ex:
            return {
                'ok': False,
                'http_status': 400,
                'code': 'PARAM_INVALID',
                'message': f'波段合并失败: {merge_ex}',
                'detail': {'merge_stage': 'single_bands_to_multiband', 'required_tags': required_tags},
            }

        task_id = progress_manager.create_task()
        task_input_dir = os.path.join(INPUT_BASE_STR, f'task_{task_id}')
        os.makedirs(task_input_dir, exist_ok=True)
        final_merged_path = os.path.join(task_input_dir, f'{task_id}_multiband.tif')
        try:
            if os.path.exists(merged_path):
                _move_file_cross_volume_safe(merged_path, final_merged_path)
            else:
                return {
                    'ok': False,
                    'http_status': 400,
                    'code': 'PARAM_INVALID',
                    'message': '合并后的多波段文件不存在。',
                }
        except Exception as move_ex:
            return {
                'ok': False,
                'http_status': 500,
                'code': 'INTERNAL_ERROR',
                'message': f'多波段文件移动到任务目录失败: {move_ex}',
            }

        enqueue_generate_prescription(
            task_id=task_id,
            params={
                'output_root': OUTPUT_BASE_STR,
                'fertilizer_type': fertilizer_type,
                'nitrogen_percent': _to_float_or_none(nitrogen_percent),
                'Ns': float(ns),
                'DAT': int(dat),
                'crop_type': strict_crop_type,
                'region_code': strict_region_code,
                'dose_control_mode': dose_control_mode,
                'min_rate_kg_per_mu': min_rate_kg_per_mu,
                'max_rate_kg_per_mu': max_rate_kg_per_mu,
            },
            img_path=final_merged_path,
            keep_input_file=True,
            runner=task_runner_generate_prescription,
        )
        return {'ok': True, 'data': {'task_id': task_id}, 'msg': '任务已创建'}
    except Exception as e:
        code, msg = _parse_tagged_error(e)
        return {'ok': False, 'http_status': 400 if code != 'INTERNAL_ERROR' else 500, 'code': code, 'message': msg}
    finally:
        try:
            if os.path.isdir(input_dir):
                shutil.rmtree(input_dir, ignore_errors=True)
        except Exception:
            pass


async def _service_start_prescription_path(*, req: Any) -> dict[str, Any]:
    try:
        payload = req if isinstance(req, StartPrescriptionPathReq) else StartPrescriptionPathReq(**dict(req or {}))
        strict_crop_type = _normalize_crop_type_strict(payload.crop_type)
        strict_region_code = None if payload.region_code is None else _normalize_region_code_strict(payload.region_code)
    except Exception as e:
        code, msg = _parse_tagged_error(e)
        return {'ok': False, 'http_status': 400, 'code': code, 'message': msg}

    try:
        input_path = str(payload.input_file_path or '').strip()
        output_folder = str(payload.output_folder or '').strip()
        single_bands = payload.input_single_bands or None
        keep_input_file = True
        skip_input_whitelist = False
        pending_dir = ''
        move_to_task_dir = False
        if not input_path:
            if not single_bands:
                return {'ok': False, 'http_status': 400, 'code': 'PARAM_INVALID', 'message': 'input_file_path 或 input_single_bands 至少提供一个。'}
            if not isinstance(single_bands, dict):
                return {'ok': False, 'http_status': 400, 'code': 'PARAM_INVALID', 'message': 'input_single_bands 必须是字典。'}
            required_tags = ['R', 'G', 'RE', 'NIR']
            band_paths: dict[str, str] = {}
            for tag in required_tags:
                band_path = str(single_bands.get(tag) or '').strip()
                if not band_path:
                    continue
                if not os.path.isabs(band_path):
                    return {'ok': False, 'http_status': 400, 'code': 'PARAM_INVALID', 'message': f'input_single_bands.{tag} 必须是绝对路径。'}
                if not _is_path_allowed(band_path):
                    return {'ok': False, 'http_status': 403, 'code': 'FORBIDDEN', 'message': f'input_single_bands.{tag} 不在白名单内。'}
                if not os.path.isfile(band_path):
                    return {'ok': False, 'http_status': 400, 'code': 'PARAM_INVALID', 'message': f'input_single_bands.{tag} 文件不存在。'}
                band_paths[tag] = band_path
            missing_tags = [tag for tag in required_tags if not band_paths.get(tag)]
            if missing_tags:
                return {
                    'ok': False,
                    'http_status': 400,
                    'code': 'BAND_COUNT_INSUFFICIENT',
                    'message': '单波段缺失，至少需要 R/G/RE/NIR。',
                    'detail': {'missing_tags': missing_tags, 'required_tags': required_tags},
                }
            merge_id = uuid.uuid4().hex
            pending_dir = os.path.join(INPUT_BASE_STR, f'pending_{merge_id}')
            os.makedirs(pending_dir, exist_ok=True)
            merged_path = os.path.join(pending_dir, f'merged_{merge_id}.tif')
            try:
                merge_single_bands_to_multiband(
                    {
                        'R': band_paths['R'],
                        'G': band_paths['G'],
                        'RE': band_paths['RE'],
                        'NIR': band_paths['NIR'],
                    },
                    merged_path,
                )
            except Exception as merge_ex:
                try:
                    if os.path.isdir(pending_dir):
                        shutil.rmtree(pending_dir, ignore_errors=True)
                except Exception:
                    pass
                return {
                    'ok': False,
                    'http_status': 400,
                    'code': 'PARAM_INVALID',
                    'message': f'波段合并失败: {merge_ex}',
                    'detail': {'merge_stage': 'single_bands_to_multiband', 'required_tags': required_tags},
                }
            input_path = merged_path
            keep_input_file = False
            skip_input_whitelist = True
            move_to_task_dir = True

        if not input_path or not os.path.isabs(input_path):
            return {'ok': False, 'http_status': 400, 'code': 'PARAM_INVALID', 'message': 'input_file_path 必须是绝对路径。'}
        if not skip_input_whitelist and not _is_path_allowed(input_path):
            return {'ok': False, 'http_status': 403, 'code': 'FORBIDDEN', 'message': '输入路径不在白名单内。'}
        if not os.path.isfile(input_path):
            return {
                'ok': False,
                'http_status': 400,
                'code': 'PARAM_INVALID',
                'message': 'input_file_path 文件不存在。',
            }
        if output_folder and not os.path.isabs(output_folder):
            return {'ok': False, 'http_status': 400, 'code': 'PARAM_INVALID', 'message': 'output_folder 必须是绝对路径。'}
        if output_folder and not _is_output_root_allowed(output_folder):
            return {'ok': False, 'http_status': 403, 'code': 'FORBIDDEN', 'message': '输出目录不在允许范围内。'}
        task_id = progress_manager.create_task()
        if move_to_task_dir and input_path:
            task_input_dir = os.path.join(INPUT_BASE_STR, f'task_{task_id}')
            os.makedirs(task_input_dir, exist_ok=True)
            final_merged_path = os.path.join(task_input_dir, f'{task_id}_multiband.tif')
            try:
                if os.path.exists(input_path):
                    _move_file_cross_volume_safe(input_path, final_merged_path)
                else:
                    return {
                        'ok': False,
                        'http_status': 400,
                        'code': 'PARAM_INVALID',
                        'message': '合并后的多波段文件不存在。',
                    }
                input_path = final_merged_path
                pending_dir = ''
            except Exception as move_ex:
                return {
                    'ok': False,
                    'http_status': 500,
                    'code': 'INTERNAL_ERROR',
                    'message': f'单波段合并文件移动到任务目录失败: {move_ex}',
                }
            finally:
                if pending_dir and os.path.isdir(pending_dir):
                    try:
                        os.rmdir(pending_dir)
                    except OSError:
                        pass

        output_root = _resolve_user_path(output_folder or OUTPUT_BASE_STR)
        enqueue_generate_prescription(
            task_id=task_id,
            params={
                'output_root': output_root,
                'fertilizer_type': 'urea',
                'nitrogen_percent': None,
                'Ns': float(100.0),
                'DAT': int(30),
                'crop_type': strict_crop_type,
                'region_code': strict_region_code,
                'dose_control_mode': payload.dose_control_mode,
                'min_rate_kg_per_mu': payload.min_rate_kg_per_mu,
                'max_rate_kg_per_mu': payload.max_rate_kg_per_mu,
            },
            img_path=input_path,
            keep_input_file=keep_input_file,
            path_mode_meta={
                'input_file_path_abs': input_path,
                'requested_output_folder_abs': output_folder,
            },
            runner=task_runner_generate_prescription,
        )
        return {'ok': True, 'data': {'task_id': task_id}, 'msg': '任务已创建'}
    except Exception as e:
        code, msg = _parse_tagged_error(e)
        return {'ok': False, 'http_status': 400 if code != 'INTERNAL_ERROR' else 500, 'code': code, 'message': msg}


@app.get(
    '/api/progress/{task_id}',
    tags=[MVP_TAG],
    summary='查询任务进度',
    description='查询异步任务的实时状态、阶段进度与日志信息。\n\n适用时机：调用异步任务接口并拿到 task_id 后轮询。\n主要入参：task_id（任务编号）。\n关键返回字段：data.status、data.pct、data.stages、data.result。\n下一步：当 status=finished 后调用 /api/report/{task_id} 获取报告与下载信息。',
)
async def api_progress(task_id: str):
    stat = progress_manager.get(task_id)
    if not stat:
        return _api_err(404, 'NOT_FOUND', '任务不存在，请确认 task_id')

    status = stat.get('status')
    _s = str(status or '').lower()
    if _s in {'success', 'done', 'finished', 'completed'}:
        status_out = 'finished'
        msg = stat.get('message') or '✅ 处方生成已完成！'
    elif _s in {'error', 'failed', 'fail'}:
        status_out = 'error'
        msg = '处方生成失败，请稍后重试。'
    elif _s in {'cancelled', 'canceled'}:
        status_out = 'cancelled'
        msg = stat.get('message') or '任务已取消'
    elif _s in {'queued', 'pending', 'waiting'}:
        status_out = 'queued'
        pct = int(stat.get('progress', 0) or 0)
        msg = stat.get('message', f'任务排队中 ({pct}%)')
    else:
        status_out = 'running'
        pct = int(stat.get('progress', 0) or 0)
        msg = stat.get('message', f'处方计算中 ({pct}%)')

    start_time = stat.get('start_time', time.time())
    elapsed = round(time.time() - start_time, 1)

    stages_config = ["影像读取与预处理", "长势反演与指数计算", "智能决策与处方生成", "专题图与报告渲染"]
    current_idx = stat.get('current_stage_idx', 0)

    stages = []
    for i, name in enumerate(stages_config):
        if status_out == 'error':
            s = 'error' if i == current_idx else 'wait'
        elif status_out == 'finished':
            s = 'finish'
        else:
            if i < current_idx:
                s = 'finish'
            elif i == current_idx:
                s = 'process'
            else:
                s = 'wait'
        stages.append({"name": name, "status": s})

    return _api_ok(
        {
            'task_id': task_id,
            'status': status_out,
            'normalized_status': status_out,
            'pct': stat.get('progress', 0),
            'message': msg,
            'msg': msg,
            'elapsed_seconds': elapsed,
            'stages': stages,
            'logs': stat.get('logs', []),
            'error': stat.get('error'),
            'result': stat.get('result'),
        },
        msg=msg,
    )


@app.post('/api/tasks/{task_id}/cancel', tags=[MVP_TAG], summary='取消任务')
async def api_cancel_task(task_id: str):
    outcome = progress_manager.request_cancel(task_id)
    if outcome is None:
        return _api_err(404, 'NOT_FOUND', '任务不存在，请确认 task_id')
    if not outcome.get('accepted'):
        return _api_ok({
            'task_id': task_id,
            'status': outcome.get('status'),
            'cancelled': False,
            'terminal': True,
        }, msg='任务已结束，状态不会回退')
    queued_cancelled = cancel_queued_job(task_id)
    if queued_cancelled:
        progress_manager.mark_cancelled(task_id)
        shutil.rmtree(os.path.join(INPUT_BASE_STR, f'task_{task_id}'), ignore_errors=True)
    current = progress_manager.get(task_id) or {}
    cancelled = str(current.get('status') or '').lower() in {'cancelled', 'canceled'}
    return _api_ok({
        'task_id': task_id,
        'status': 'CANCELLED' if cancelled else 'RUNNING',
        'cancel_requested': True,
        'cancelled': cancelled,
        'idempotent': bool(outcome.get('idempotent')),
    }, msg='任务已取消' if cancelled else '取消请求已接收，正在安全停止任务')


@app.get(
    '/api/report/{task_id}',
    tags=[MVP_TAG],
    summary='获取任务报告',
    description='在任务完成后生成并返回分析报告地址及关键质量追踪信息。\n\n适用时机：/api/progress/{task_id} 返回 finished 后调用。\n主要入参：task_id（任务编号）。\n关键返回字段：data.report_url（报告下载地址）、data.quality_trace（质量追踪摘要）。\n下一步：使用 /download/{rel_path} 下载报告文件，或继续下载处方相关产物。',
)
async def api_report(task_id: str):
    stat = progress_manager.get(task_id)
    if not stat or not stat.get('result'):
        return _api_err(404, 'NOT_FOUND', '任务未完成或不存在：请确认 task_id 是否正确，并等待任务完成后再请求报告。')

    result = stat.get('result') or {}
    stats = (result.get('stats') or {})
    out_dir_rel = result.get('output_dir_rel') or result.get('output_dir') or ''
    out_dir_abs = os.path.realpath(os.path.join(OUTPUT_BASE_STR, out_dir_rel)) if out_dir_rel else ''
    quality_trace = _resolve_quality_trace_for_report(result, out_dir_abs)

    try:
        rep_info = generate_analysis_report_from_stats(result=result, stats=stats, output_dir=out_dir_abs)
        rep_info = _validate_report_info(rep_info, context=f'task={task_id}')
        if not rep_info:
            raise ValueError('报告生成失败')
        report_abs = rep_info['report_path']
        report_rel = _output_rel(report_abs)
        report_url = _download_url(report_rel) if report_rel else ''
        return _api_ok(
            {
                'report_rel': report_rel,
                'report_url': report_url,
                'report_abs': report_abs,
                'quality_trace': quality_trace,
            },
            msg='报告获取成功',
        )
    except Exception as e:
        return _api_err(500, 'INTERNAL_ERROR', f'内部错误：{str(e)}')


register_aoi_preview_routes(
    app,
    {
        'internal_tag': INTERNAL_TAG,
        'logger': logger,
        'progress_manager': progress_manager,
        'cleanup_aoi_stage_dirs': _cleanup_aoi_stage_dirs,
        'aoi_stage_dir': _aoi_stage_dir,
        'save_upload_file_async': _save_upload_file_async,
        'make_preview_rgb_u8': _make_preview_rgb_u8,
        'aoi_max_preview_side': _aoi_max_preview_side,
        'bounds_to_wgs84': _bounds_to_wgs84,
        'estimate_preview_zoom_range': _estimate_preview_zoom_range,
        'aoi_preview_mode': _aoi_preview_mode,
        'save_as_cog': _save_as_cog,
        'aoi_retention_seconds': _aoi_retention_seconds,
        'api_ok': _api_ok,
        'api_err': _api_err,
        'parse_tagged_error': _parse_tagged_error,
        'render_cog_tile_png': _render_cog_tile_png,
        'prescription_error_cls': PrescriptionError,
    },
)


register_aoi_extract_routes(
    app,
    {
        'internal_tag': INTERNAL_TAG,
        'ext_tag': EXT_TAG,
        'logger': logger,
        'progress_manager': progress_manager,
        'api_ok': _api_ok,
        'api_err': _api_err,
        'parse_tagged_error': _parse_tagged_error,
        'prescription_error_cls': PrescriptionError,
        'cleanup_aoi_stage_dirs': _cleanup_aoi_stage_dirs,
        'aoi_stage_dir': _aoi_stage_dir,
        'aoi_max_window_wh': _aoi_max_window_wh,
        'save_upload_file_async': _save_upload_file_async,
        'input_base_str': INPUT_BASE_STR,
        'output_base_str': OUTPUT_BASE_STR,
        'output_url_prefix': OUTPUT_URL_PREFIX,
        'collect_shapefile_sidecar_rels': _svc_collect_shapefile_sidecar_rels,
        'resolve_sr_result_links': _svc_resolve_sr_result_links,
        'download_url': _download_url,
    },
)


register_download_routes(
    app,
    {
        'api_ok': _api_ok,
        'ensure_task_output_dir': _ensure_task_output_dir,
        'output_base_str': OUTPUT_BASE_STR,
        'download_url': _download_url,
        'resolve_overlay_pack_rels_from_metadata': _svc_resolve_overlay_pack_rels_from_metadata,
        'resolve_manifest_rel_from_metadata': _svc_resolve_manifest_rel_from_metadata,
        'resolve_group_pack_rels': _svc_resolve_group_pack_rels,
        'internal_tag': INTERNAL_TAG,
        'logger': logger,
    },
)


register_rx_routes(
    app,
    {
        'internal_tag': INTERNAL_TAG,
        'ext_tag': EXT_TAG,
        'mvp_tag': MVP_TAG,
        'logger': logger,
        'api_ok': _api_ok,
        'api_err': _api_err,
        'parse_tagged_error': _parse_tagged_error,
        'prescription_error_cls': PrescriptionError,
        'tmp_root_getter': lambda: TMP_ROOT_STR,
        'output_base_getter': lambda: OUTPUT_BASE_STR,
        'run_in_threadpool': run_in_threadpool,
        'run_threadpool_with_timeout': _run_threadpool_with_timeout,
        'upload_rx_timeout_sec_getter': lambda: _UPLOAD_RX_TIMEOUT_SEC,
        'auto_stac_timeout_sec_getter': lambda: _AUTO_STAC_TIMEOUT_SEC,
        'auto_rx_timeout_sec_getter': lambda: _AUTO_RX_TIMEOUT_SEC,
        'save_as_cog': _save_as_cog,
        'render_cog_tile_png': _render_cog_tile_png,
        'bounds_to_wgs84': _bounds_to_wgs84,
        'estimate_preview_zoom_range': _estimate_preview_zoom_range,
        'fetch_stac_getter': lambda: fetch_and_clip_sentinel2_stac,
        'generate_prescription_service': generate_prescription_service,
        'dual_channel_engine': dual_channel_engine,
        'normalize_crop_type': normalize_crop_type,
        'normalize_push_mode': _normalize_push_mode,
        'to_float_or_none': _to_float_or_none,
        'output_rel': _output_rel,
        'download_url': _download_url,
        'register_task_download': _register_task_download,
        'external_base_url': _external_base_url,
        'generate_qr_base64': generate_qr_base64,
        'rx_download_url_from_path': _rx_download_url_from_path,
        'normalize_execution_layer_payload': _normalize_execution_layer_payload,
        'build_download_assets': _build_download_assets,
        'build_quality_trace_payload': _build_quality_trace_payload,
        'build_actionable_explain': _build_actionable_explain,
        'choose_rx_mode_from_scene': _choose_rx_mode_from_scene,
        'scene_month_hint': _scene_month_hint,
        'merge_mode_decisions': _merge_mode_decisions,
        'format_candidate_scenes_for_ui': _format_candidate_scenes_for_ui,
        'save_upload_file_async': _save_upload_file_async,
        'aoi_stage_dir': _aoi_stage_dir,
        'parse_band_mapping_json': _parse_band_mapping_json,
        'resolve_red_re_nir_mapping': _resolve_red_re_nir_mapping,
        'gen_rx_auto_req_model': GenRxFromAutoReq,
    },
)

def _resolve_favicon_path() -> str | None:
    """在现有与旧版资源布局中解析 favicon 路径。"""
    candidates = (
        os.path.join(BASE_DIR, 'static', 'favicon.png'),
        os.path.join(BASE_DIR, 'web_static', 'favicon.png'),
        os.path.join(BASE_DIR, 'resources', 'icon', 'rice.png'),
    )
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


@app.get(
    '/favicon.ico',
    tags=[INTERNAL_TAG],
    summary='获取站点图标',
    description='返回站点 favicon，避免浏览器请求 404。',
)
async def favicon():
    """返回 favicon，避免浏览器频繁产生 404 噪音。"""
    icon_path = _resolve_favicon_path()
    if icon_path:
        return FileResponse(icon_path)
    raise HTTPException(status_code=404, detail='图标不存在')


bootstrap_compat_routes(
    app,
    {
        'api_ok': _api_ok,
        'api_err': _api_err,
        'compat_tag': COMPAT_TAG,
        'compat_logger': logger,
        'get_base_dir': lambda: BASE_DIR,
        'resolve_favicon_path': _resolve_favicon_path,
        'service_generate_prescription_local': _service_generate_prescription_local,
        'service_generate_prescription_auto': _service_generate_prescription_auto,
        'service_start_prescription_upload': _service_start_prescription_upload,
        'service_start_prescription_multifiles': _service_start_prescription_multifiles,
        'service_start_prescription_path': _service_start_prescription_path,
        'auto_prescription_req_model': AutoPrescriptionReq,
        'start_prescription_path_req_model': StartPrescriptionPathReq,
    },
)

if __name__ == '__main__':
    # Allow running via: python web_app.py
    import uvicorn

    # ✅ 运行时再次读取环境变量
    host = os.environ.get('SMART_HOST', DEFAULT_HOST)
    port = int(os.environ.get('SMART_PORT', str(DEFAULT_PORT)))

    open_host = host
    # Browser cannot reliably navigate wildcard bind addresses.
    if str(open_host).strip() in {'0.0.0.0', '::', ''}:
        open_host = '127.0.0.1'

    logger.info('[启动] FastAPI 服务启动，推荐使用: uvicorn web_app:app --host %s --port %d', host, port)
    logger.info('[提示] 请手动打开 http://%s:%d/', open_host, port)

    auto_open_browser = str(os.environ.get('SMART_AUTO_OPEN_BROWSER', '0')).strip().lower() in {
        '1',
        'true',
        'yes',
        'on',
    }
    if auto_open_browser:
        # Optional opt-in for local convenience.
        def open_browser():
            import time as _time

            _time.sleep(1.5)
            webbrowser.open(f"http://{open_host}:{port}/")

        import threading as _threading
        _threading.Thread(target=open_browser, daemon=True).start()

    uvicorn.run(
        'web_app:app',
        host=host,
        port=port,
        reload=False,
        log_level=os.environ.get('SMART_LOG_LEVEL', 'info'),
    )
