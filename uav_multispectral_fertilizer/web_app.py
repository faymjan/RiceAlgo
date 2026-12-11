"""FastAPI 后端: 上传/路径模式 -> 生成处方图 -> 查询进度/下载产物。

本文件同时支持两类调用方式：
1) 上传模式：POST /api/start-prescription (multipart/form-data, image=UploadFile)
2) 路径模式：POST /api/start-prescription-path (application/json, 兼容保留)

路径模式约定：
- 入参字段名固定为 input_file_path / output_folder（绝对路径）
- 输出实际落在 output_folder/task_<task_id>/...
- 返回中包含 input_file_path_abs / output_folder_abs / output_subdir="task_<task_id>" 以及所有产物 *_abs

接口响应约定：
- HTTP 状态码 + body.code（业务码）并存
- 成功统一返回：HTTP 200 + {"code": 200, "data": {...}, "msg": "success/进度文案"}
- 失败统一返回：HTTP 4xx/5xx + {"code": "PARAM_INVALID"/"FORBIDDEN"/"NOT_FOUND"/..., "message": "...", "detail": [...] }

第一阶段对外主接入建议：
- POST /api/start-prescription
- GET /api/progress/{task_id}
- GET /api/download-zip/{task_basename}
"""

# Import cleanup: keep imports minimal and avoid duplicates.
import os, tempfile, warnings, logging
import sys
import shutil
import time
from typing import Any, cast, Dict

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi

from pydantic import BaseModel, Field

# add UploadFile/Form for API endpoints
from fastapi import UploadFile, File, Form, BackgroundTasks

from prescription_service import (
    generate_prescription,
    preview_prescription,
    generate_analysis_report_from_stats,
    multispectral_diagnosis,
)
from config import OUTPUT_BASE, OUTPUT_URL_PREFIX, TMP_ROOT, INPUT_BASE
from file_utils import build_zip_from_files, read_machine_execution_raster_stats
from execution_policy import (
    DOSE_CONTROL_AUTO_STAGE,
    DoseControlValidationError,
    resolve_dose_control_request,
)
from dji_prescription_contract import (
    PrescriptionContractError,
    build_dji_rx_package,
    validate_dji_rx_package,
)
from progress_manager import progress_manager
from task_queue import cancel_queued_job, enqueue_generate_prescription
from tasks import run_task_generate_prescription

from sklearn.exceptions import InconsistentVersionWarning

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from algorithm_runtime.tool_contract_v1 import with_tool_health, with_tool_manifest, with_tool_version

warnings.filterwarnings('ignore', category=InconsistentVersionWarning)


# 在 TMP_ROOT_STR = str(TMP_ROOT) 下方，加上 INPUT 的初始化
INPUT_BASE_STR = str(INPUT_BASE)
os.makedirs(INPUT_BASE_STR, exist_ok=True)


# 统一资源根目录
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# TMP_ROOT 从 config.py 统一管理（可被环境变量覆盖）
TMP_ROOT_STR = str(TMP_ROOT)
os.makedirs(TMP_ROOT_STR, exist_ok=True)

# preview 归类为临时文件 => 放到 tmp/preview
PREVIEW_ROOT = os.path.join(TMP_ROOT_STR, "preview")
os.makedirs(PREVIEW_ROOT, exist_ok=True)

logger = logging.getLogger('smart_rice_app')
logging.basicConfig(level=logging.INFO)

_UNVERIFIED_DIAGNOSTIC_KEYS = {
    'pnc', 'nc', 'nni', 'agb',
    'pnc_tif_url', 'nni_tif_url', 'agb_tif_url', 'cluster_labels_tif_url',
    'pnc_png_rel', 'nni_png_rel', 'agb_png_rel', 'cluster_png_rel',
    'percent_nni_less_1', 'percent_nni_equal_1', 'percent_nni_more_1',
    'cluster_count',
}
_UNVERIFIED_DIAGNOSTIC_OUTPUT_NAMES = {
    'agb_tif', 'pnc_tif', 'nni_tif', 'cluster_labels_tif',
    'agb_visualization_png', 'pnc_visualization_png',
    'nni_visualization_png', 'cluster_visualization_png',
    'agb_thematic_png', 'pnc_thematic_png', 'nni_thematic_png',
    'cluster_thematic_png',
}


def _is_unverified_diagnostic_key(value: Any) -> bool:
    key = str(value or '').strip().lower()
    return (
        key in _UNVERIFIED_DIAGNOSTIC_KEYS
        or key.startswith(('pnc_', 'nni_', 'nc_', 'agb_'))
        or key.endswith(('_pnc', '_nni', '_nc', '_agb'))
    )


def _sanitize_unverified_diagnostics(value: Any) -> Any:
    """Strip unverified diagnostic values/artifacts from public result views."""
    if isinstance(value, dict):
        output_name = str(value.get('name') or '').strip().lower()
        if output_name in _UNVERIFIED_DIAGNOSTIC_OUTPUT_NAMES:
            return None
        sanitized: dict[str, Any] = {}
        for key, child in value.items():
            if key != 'unverified_diagnostics' and _is_unverified_diagnostic_key(key):
                continue
            safe_child = _sanitize_unverified_diagnostics(child)
            if safe_child is not None:
                sanitized[key] = safe_child
        return sanitized
    if isinstance(value, list):
        sanitized_items = [_sanitize_unverified_diagnostics(item) for item in value]
        return [item for item in sanitized_items if item is not None]
    return value


# =============================
# Unified API response helpers
# =============================

# =============================
# Unified API response helpers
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
    _ = detail  # keep for logging hooks if needed later
    payload: dict[str, Any] = {'code': str(code).upper(), 'message': _normalize_error_message(code, message)}
    return JSONResponse(status_code=int(http_status), content=payload)


def _normalize_error_message(code: str, message: str | None) -> str:
    default_map = {
        'PARAM_INVALID': '参数错误，请检查输入后重试。',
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


class StartPrescriptionPathReq(BaseModel):
    input_file_path: str | None = Field(None, description='多波段TIFF绝对路径')
    input_single_bands: Dict[str, str] | None = Field(None, description='单波段路径字典, 例如 {"R":"/path/R.tif", "G":"...", ...}')
    field_boundary_path: str | None = Field(None, description='【可选】受控目录内的 GeoJSON/Shapefile 显式AOI绝对路径')
    output_folder: str | None = Field(None, description='【可选】指定输出目录。若不传，则默认走系统内部规则')
    fertilizer_type: str = Field('urea', description='肥料类型')
    nitrogen_percent: Any | None = Field(None, description='自定义肥料氮含量')
    levels: int = Field(3, description='执行档位数')
    classification_mode: str = Field('kmeans', description='空间分区方法')
    Ns: float = Field(100.0, description='标准纯氮量 kg N/ha')
    DAT: int = Field(30, description='移栽后天数')
    band_order: str = Field('AUTO', description='多波段顺序')
    generate_level_raster: bool = Field(False, description='是否生成等级栅格')
    skip_classification: bool = Field(False, description='是否跳过分级')
    dose_control_mode: str = Field(DOSE_CONTROL_AUTO_STAGE, description='最终商品肥剂量控制模式')
    min_rate_kg_per_mu: Any | None = Field(None, description='USER_RANGE 最低商品肥施用量（公斤/亩）')
    max_rate_kg_per_mu: Any | None = Field(None, description='USER_RANGE 最高商品肥施用量（公斤/亩）')
    min_kg_per_mu: Any | None = Field(None, description='Deprecated: USER_RANGE 最低商品肥施用量（公斤/亩）')
    max_kg_per_mu: Any | None = Field(None, description='Deprecated: USER_RANGE 最高商品肥施用量（公斤/亩）')
    dose_min_jin_mu: Any | None = Field(None, description='Deprecated: USER_RANGE 最低商品肥施用量（斤/亩）')
    dose_max_jin_mu: Any | None = Field(None, description='Deprecated: USER_RANGE 最高商品肥施用量（斤/亩）')


class MultispectralDiagnosisReq(BaseModel):
    multi_band_path: str = Field(..., description='多光谱影像路径')
    fertilizer_type: str = Field('urea', description='肥料类型')
    nitrogen_percent: float | None = Field(None, description='自定义肥料氮含量')
    Ns: float = Field(100.0, description='标准纯氮量')
    DAT: int = Field(30, description='移栽后天数')
    band_order: str = Field('AUTO', description='波段顺序')


def _validate_report_info(rep_info, context: str = ''):
    """Validate report generator output for robustness (may return None)."""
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


def _validate_boundary_for_raster(boundary_path: str, raster_path: str) -> tuple[bool, str, str, dict[str, Any]]:
    """Validate an explicit AOI without changing prescription calculations."""
    try:
        import geopandas as gpd
        import rasterio
        from shapely.geometry import box

        boundary = gpd.read_file(boundary_path)
        if boundary.empty or boundary.geometry.is_empty.all():
            return False, 'INVALID_GEOMETRY', 'AOI为空，无法用于影像裁剪。', {}
        if boundary.crs is None:
            return False, 'UNSUPPORTED_CRS', 'AOI缺少坐标系，无法与影像对齐。', {}
        if not bool(boundary.geometry.is_valid.all()):
            return False, 'INVALID_GEOMETRY', 'AOI几何无效，请修复自相交或空环。', {}

        with rasterio.open(raster_path) as src:
            if src.crs is None:
                return False, 'UNSUPPORTED_CRS', '输入影像缺少坐标系。', {}
            boundary_in_raster_crs = boundary.to_crs(src.crs)
            raster_footprint = box(*src.bounds)
            intersection = boundary_in_raster_crs.geometry.unary_union.intersection(raster_footprint)
            if intersection.is_empty or float(intersection.area) <= 0.0:
                return False, 'AOI_OUTSIDE_RASTER', 'AOI与输入影像不相交。', {}
            return True, '', '', {
                'aoi_crs': str(boundary.crs),
                'raster_crs': str(src.crs),
                'intersection_area_raster_crs': float(intersection.area),
            }
    except Exception as exc:
        return False, 'INVALID_GEOMETRY', f'AOI无法解析或校验: {exc}', {}


def _map_execution_error(error_msg: str | None) -> dict[str, str]:
    raw = str(error_msg or '').strip()
    lowered = raw.lower()
    if '缺失必要波段' in raw or '波段数量' in raw or ('band' in lowered and 'missing' in lowered):
        status = 'missing_band'
    elif '有效像元' in raw or 'nan/inf' in lowered or 'crop_mask' in raw:
        status = 'poor_image_quality'
    elif 'crs' in lowered or '坐标系' in raw:
        status = 'unsupported_crs'
    elif 'aoi' in lowered or '边界' in raw or 'geometry' in lowered:
        status = 'invalid_geometry'
    elif '不存在' in raw or 'not found' in lowered or '无法打开' in raw or 'supported file format' in lowered:
        status = 'invalid_file'
    else:
        status = 'execution_failed'
    return {'status': status, 'native_message': raw or '处方生成失败'}


print('[DEBUG] web_app file path:', __file__)

MVP_TAG = 'MVP核心接口'
MVP_CORE_PATHS = (
    '/api/start-prescription',
    '/api/download-zip/{task_path}',
    '/api/progress/{task_id}',
    '/api/health',
)

# 静态与模板
app = FastAPI(
    title='Rice Fertilizer Service — Multi-spectral',
    openapi_tags=[
        {
            'name': MVP_TAG,
            'description': 'MVP核心接口（4个）：启动任务、下载结果、查询进度、健康检查。',
        }
    ],
)


def _custom_openapi() -> dict[str, Any]:
    if app.openapi_schema:
        return cast(dict[str, Any], app.openapi_schema)

    schema = get_openapi(
        title=app.title,
        version='0.1.0',
        description=app.description,
        routes=app.routes,
        tags=app.openapi_tags,
    )

    # Keep docs MVP-first, but still retain all non-MVP endpoints in default group.
    original_paths = cast(dict[str, Any], schema.get('paths') or {})
    ordered_paths: dict[str, Any] = {}
    for p in MVP_CORE_PATHS:
        if p in original_paths:
            ordered_paths[p] = original_paths[p]
    for p, item in original_paths.items():
        if p not in ordered_paths:
            ordered_paths[p] = item
    schema['paths'] = ordered_paths
    schema['tags'] = [
        {
            'name': MVP_TAG,
            'description': 'MVP核心接口（4个）：启动任务、下载结果、查询进度、健康检查。',
        }
    ]

    app.openapi_schema = schema
    return cast(dict[str, Any], schema)


app.openapi = _custom_openapi

# =============================
# Global exception handlers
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
def _get_api_keys_uav() -> set:
    raw = os.environ.get("API_KEYS", "").strip()
    keys = {k.strip() for k in raw.split(",") if k.strip()}
    single = os.environ.get("API_KEY", "").strip()
    if single:
        keys.add(single)
    return keys


_AUTH_EXEMPT_PATHS_UAV = {"/api/health", "/health", "/docs", "/openapi.json", "/redoc", "/favicon.ico"}


@app.middleware("http")
async def _api_key_middleware_uav(request: Request, call_next):
    keys = _get_api_keys_uav()
    if keys and request.url.path not in _AUTH_EXEMPT_PATHS_UAV:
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
OUTPUT_BASE.mkdir(parents=True, exist_ok=True)
OUTPUT_BASE_STR = str(OUTPUT_BASE)

# === Runtime directories (production-friendly layout) ===
# - Templates: <project>/web_templates
# - Static:    <project>/static
# - Outputs:   config.OUTPUT_BASE (default resources/outputs)
os.makedirs(os.path.join(BASE_DIR, 'static'), exist_ok=True)
os.makedirs(os.path.join(BASE_DIR, 'web_templates'), exist_ok=True)

app.mount(
    '/static',
    StaticFiles(directory=os.path.join(BASE_DIR, 'static')),
    name='static'
)

# Expose generated outputs for direct links (e.g. /_out/<task>/report/analysis_report_ms.pdf)
# NOTE: We still keep /download/{rel_path} as a safe alternative for programmatic access.
app.mount(
    OUTPUT_URL_PREFIX.rstrip('/'),
    StaticFiles(directory=OUTPUT_BASE_STR),
    name='out'
)

templates = Jinja2Templates(directory=os.path.join(BASE_DIR, 'web_templates'))


DEFAULT_PORT = int(os.environ.get('SMART_PORT', '18255'))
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
    ALLOWED_PATH_BASES = [os.path.abspath(p) for p in env_paths]
else:
    # 生产/本地免配置默认回退逻辑
    ALLOWED_PATH_BASES = [
        os.path.abspath(os.path.join(BASE_DIR, 'resources', 'input')),
        os.path.abspath(os.path.join(BASE_DIR, 'resources', 'outputs')),
        os.path.abspath(os.path.join(BASE_DIR, 'tests', 'resources'))
    ]

# 为了让你能亲眼看到它到底认了哪些路径，我们加一行打印（排雷神器）
import sys as _sys
try:
    print(f"[INFO] ALLOWED_PATH_BASES: {ALLOWED_PATH_BASES}", flush=True)
except UnicodeEncodeError:
    _sys.stdout.buffer.write(f"[INFO] ALLOWED_PATH_BASES: {ALLOWED_PATH_BASES}\n".encode("utf-8", errors="replace"))


def _normalize_task_rel_path(task_path: str) -> str:
    raw = str(task_path or '').strip().replace('\\', '/')
    if not raw:
        raise HTTPException(status_code=400, detail='task_path 不能为空')
    if raw.startswith(('/', '\\')) or ':' in raw:
        raise HTTPException(status_code=400, detail='task_path 非法')
    parts = [p for p in raw.split('/') if p]
    if not parts or any(p in ('.', '..') for p in parts):
        raise HTTPException(status_code=400, detail='task_path 非法')
    return '/'.join(parts)


def _ensure_task_output_dir_rel(task_path: str) -> str:
    """Resolve and validate a (possibly nested) task output directory under OUTPUT_BASE."""
    rel = _normalize_task_rel_path(task_path)
    base = os.path.realpath(OUTPUT_BASE_STR)
    candidate = os.path.realpath(os.path.join(base, rel))
    try:
        if os.path.commonpath([base, candidate]) != base:
            raise HTTPException(status_code=403, detail='路径越界')
    except ValueError:
        raise HTTPException(status_code=403, detail='路径越界')
    if not os.path.isdir(candidate):
        raise HTTPException(status_code=404, detail=f'输出目录不存在: {rel}')
    return candidate


def _ensure_task_output_dir(task_basename: str) -> str:
    return _ensure_task_output_dir_rel(task_basename)


def _normalize_whitelist(paths):
    cleaned = []
    for raw in paths:
        abs_p = os.path.realpath(os.path.abspath(raw))
        if not abs_p.endswith(os.sep):
            abs_p += os.sep
        cleaned.append(os.path.normcase(abs_p))
    return cleaned


ALLOWED_BASES = _normalize_whitelist(ALLOWED_PATH_BASES)


def _is_path_allowed(user_path: str) -> bool:
    resolved = os.path.normcase(_resolve_user_path(user_path))
    # 🚨 核心修复：给被检查的路径自动补齐末尾斜杠，防止精确匹配目录时被误杀
    if not resolved.endswith(os.sep):
        resolved += os.sep
    return any(resolved.startswith(base) for base in ALLOWED_BASES)


def _resolve_user_path(user_path: str) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(user_path)))


def _build_manifest_index(result: dict | None):
    result = _sanitize_unverified_diagnostics(result or {})
    stats = result.get('stats') or {}
    manifest = result.get('outputs') or stats.get('outputs') or []
    index = {item.get('name'): item for item in manifest if item.get('name')}
    return index, stats


def _load_manifest_index_from_metadata(out_dir: str) -> dict:
    """Load outputs-manifest index from output_dir/metadata.json (best-effort).

    Some download endpoints are manifest-driven. When only an output directory is
    available (no in-memory `result`), we load metadata.json to reconstruct the
    outputs index.
    """
    meta_path = os.path.join(out_dir, 'metadata.json')
    if not os.path.isfile(meta_path):
        return {}
    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta = _json.load(f)
    except Exception:
        return {}
    idx, _stats = _build_manifest_index(meta)
    return idx


def _output_abs(path: str | None) -> str:
    """绝对路径（规范化）。"""
    if not path:
        return ''
    return os.path.realpath(os.path.abspath(path))


def _output_rel(path: str | None) -> str:
    """相对 OUTPUT_BASE 的路径（用于 /download），越界返回空串。"""
    if not path:
        return ''
    abs_p = _output_abs(path)
    base = os.path.realpath(OUTPUT_BASE_STR)
    try:
        rel = os.path.relpath(abs_p, base).replace('\\', '/')
    except Exception:
        return ''
    # 越界保护：不允许 ../ 以及绝对/UNC
    if rel.startswith('..') or rel.startswith('/') or rel.startswith('\\'):
        return ''
    return rel


def _download_url(rel: str | None) -> str:
    """Build a public download URL from a rel path (relative to OUTPUT_BASE)."""
    if not rel:
        return ''
    rel_clean = str(rel).lstrip('/').replace('\\', '/')
    # 保证前缀带且仅带一个尾随 '/'
    prefix = (OUTPUT_URL_PREFIX or '/').rstrip('/') + '/'
    return prefix + rel_clean


# 兼容旧名字（如果其他地方还在调用）
_rel_to_base = _output_rel


def _manifest_abs(index: dict, name: str, fallback: str | None = None) -> str:
    entry = index.get(name)
    abs_path = entry.get('path') if entry else None
    return _output_abs(abs_path or fallback)


def _manifest_rel(index: dict, name: str, fallback: str | None = None) -> str:
    entry = index.get(name)
    abs_path = entry.get('path') if entry else None
    rel = _output_rel(abs_path) if abs_path else ''
    if rel:
        return rel
    if fallback:
        if os.path.isabs(str(fallback)):
            return _output_rel(str(fallback))
        return str(fallback).replace('\\', '/')
    return ''


def _manifest_url(index: dict, name: str, fallback: str | None = None) -> str:
    entry = index.get(name)
    url = entry.get('url') if entry else None
    return url or (fallback or '')

def _collect_download_payload(result: dict[str, Any]) -> tuple[Any, Any, Any]:
    """
    Build payload pieces for progress/result.

    Returns:
      extra: flat fields (including *_abs)
      download_groups: download urls (if under OUTPUT_BASE)
      zip_bundles: zip bundles (may be empty if not created)
    """
    result = _sanitize_unverified_diagnostics(result or {})
    manifest_index, stats = _build_manifest_index(result)

    # output dir (may be abs already)
    out_dir = result.get('output_dir') or stats.get('output_dir') or ''
    out_dir_abs = _output_abs(out_dir) if out_dir else ''
    out_dir_rel = _output_rel(out_dir_abs) if out_dir_abs else ''
    out_dir_url = _download_url(out_dir_rel) if out_dir_rel else ''

    # Never leak absolute output_dir in API payload; keep it strictly relative when possible
    out_dir_public = out_dir_rel or (out_dir.replace('\\', '/') if isinstance(out_dir, str) else '')

    # zip bundles: first read from manifest, then normalize legacy payload keys.
    zip_manifest_names = {
        'project_all': 'project_all_zip',
        'rasters_all': 'rasters_all_zip',
        'meta_bundle': 'meta_bundle_zip',
        'prescription_bundle': 'prescription_bundle_zip',
    }
    zip_bundles: dict[str, str] = {}
    for public_name, manifest_name in zip_manifest_names.items():
        zip_bundles[public_name] = _manifest_url(manifest_index, manifest_name, '')

    legacy_zip = cast(dict[str, Any], (result.get('zip_bundles') or stats.get('zip_bundles') or {}))
    for public_name in zip_manifest_names:
        if zip_bundles.get(public_name):
            continue
        raw_val = legacy_zip.get(public_name) or legacy_zip.get(f'{public_name}_zip') or ''
        if raw_val:
            zip_bundles[public_name] = _download_url(_output_rel(str(raw_val)))

    # Ensure expected keys exist even if zip files haven't been created yet
    for _k in ("project_all", "rasters_all", "meta_bundle", "prescription_bundle"):
        if _k not in zip_bundles:
            zip_bundles[_k] = ''
    zip_bundles['prescription_machine_url'] = (
        f"/api/download-pack/prescription_machine/{out_dir_rel}"
        if out_dir_rel
        else ''
    )

    # Core rasters resolve only from manifest entries.
    rice_n_abs = _manifest_abs(manifest_index, 'rice_n_requirement_tif', None)
    rice_f_abs = _manifest_abs(manifest_index, 'rice_fertilizer_prescription_tif', None)
    dji_machine_abs = _manifest_abs(manifest_index, 'dji_machine_execution_tif', None)
    fert_overlay_abs = _manifest_abs(manifest_index, 'fertilizer_overlay_png', None)

    # other variants (optional)
    rice_f_quick_abs = _manifest_abs(manifest_index, 'rice_fertilizer_prescription_tif_quick', None)
    rice_f_gq_abs = _manifest_abs(manifest_index, 'rice_fertilizer_prescription_tif_gq', None)
    rice_f_10mb_abs = _manifest_abs(manifest_index, 'rice_fertilizer_prescription_tif_10mb', None)

    # -----------------------------
    # Build abs fields (core)
    # -----------------------------
    rice_n_rel = _output_rel(rice_n_abs)
    rice_f_rel = _output_rel(rice_f_abs)
    dji_machine_rel = _output_rel(dji_machine_abs)
    fert_overlay_rel = _output_rel(fert_overlay_abs)

    extra_abs = {
        # Core “compat” fields (older clients may read these)
        'fertilizer_n_tif_abs': rice_n_abs,
        'fertilizer_f_tif_abs': rice_f_abs,

        # Core “rice_*” fields (recommended)
        'rice_n_requirement_tif_abs': rice_n_abs,
        'rice_fertilizer_prescription_tif_abs': rice_f_abs,
        'dji_machine_execution_tif_abs': dji_machine_abs,

        # Optional variants
        'rice_fertilizer_prescription_tif_quick_abs': rice_f_quick_abs,
        'rice_fertilizer_prescription_tif_gq_abs': rice_f_gq_abs,
        'rice_fertilizer_prescription_tif_10mb_abs': rice_f_10mb_abs,

        # Output directory traceability
        'output_dir_abs': out_dir_abs,
        'output_dir_rel': out_dir_rel,
        'output_dir_url': out_dir_url,
    }

    # -----------------------------
    # Build rel/url groups (only if under OUTPUT_BASE)
    # -----------------------------
    # 专题图只从 manifest 读取；允许在不同 manifest name 之间兼容。
    download_groups = {
        'rasters': {
            'rice_n_requirement_tif_url': _download_url(rice_n_rel),
            'rice_fertilizer_prescription_tif_url': _download_url(rice_f_rel),
            'dji_machine_execution_tif_url': _download_url(dji_machine_rel),
            'rice_fertilizer_prescription_tif_10mb_url': _download_url(_output_rel(rice_f_10mb_abs)),
            'fertilizer_overlay_png_url': _download_url(fert_overlay_rel),
            'fertilizer_tif_url': _download_url(_manifest_rel(manifest_index, 'fertilizer_tif')),
        },
        # Stable main prescription output contract (security tests rely on it)
        'prescription_main': {
            'tif_rel': rice_f_rel,
            'tif_url': _download_url(rice_f_rel),
            'tif_gq_rel': _output_rel(rice_f_gq_abs),
            'tif_gq_url': _download_url(_output_rel(rice_f_gq_abs)),
            'tif_10mb_rel': _output_rel(rice_f_10mb_abs),
            'tif_10mb_url': _download_url(_output_rel(rice_f_10mb_abs)),
            # N requirement (historical field name: n_tif_*)
            'n_tif_rel': rice_n_rel,
            'n_tif_url': _download_url(rice_n_rel),
            'n_tif_10mb_rel': '',
            'n_tif_10mb_url': '',
            # Keep newer explicit naming too
            'nreq_tif_rel': rice_n_rel,
            'nreq_tif_url': _download_url(rice_n_rel),
            'overlay_png_rel': fert_overlay_rel,
            'overlay_png_url': _download_url(fert_overlay_rel),
        },
        'meta': {
            'metadata_url': _download_url(_manifest_rel(manifest_index, 'metadata_json')),
            'analysis_report_url': _download_url(_manifest_rel(manifest_index, 'analysis_report_pdf')),
        },
        'zips': zip_bundles,
    }

    # -----------------------------
    # extra fields (keep existing if you had more)
    # -----------------------------
    extra = {
        **extra_abs,
        # Keep any existing legacy fields if present
        'output_dir': out_dir_public,
    }
    # NOTE: 保持单一 download_groups 结构；历史上此处曾误重复定义。
    return extra, download_groups, zip_bundles


def _ensure_progress_stats_contract(
    stats: dict[str, Any] | None,
    *,
    output_dir_rel: str,
    output_dir_abs: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Normalize key stats fields that frontend and integrators depend on."""
    normalized = dict(stats or {})

    # Keep map positioning contract stable even for edge outputs.
    if 'bounds' not in normalized:
        normalized['bounds'] = []

    if 'prescription_min' not in normalized:
        normalized['prescription_min'] = normalized.get('fertilizer_min')
    if 'prescription_max' not in normalized:
        normalized['prescription_max'] = normalized.get('fertilizer_max')

    if normalized.get('level_rates') is None:
        normalized['level_rates'] = params.get('level_rates') or []

    if normalized.get('skip_classification') is None:
        normalized['skip_classification'] = bool(params.get('skip_classification', False))

    if not normalized.get('output_dir_name'):
        rel = str(output_dir_rel or '').replace('\\', '/').strip('/')
        if rel:
            normalized['output_dir_name'] = rel.split('/')[-1]
        else:
            abs_dir = str(output_dir_abs or '').strip()
            normalized['output_dir_name'] = os.path.basename(os.path.normpath(abs_dir)) if abs_dir else ''

    return normalized


def _basename_from_rel(rel_path: str) -> str:
    rel = str(rel_path or '').replace('\\', '/').strip('/')
    return rel.split('/')[-1] if rel else ''


def _output_entry_url(entry: dict[str, Any] | None) -> str:
    entry = entry or {}
    url = str(entry.get('url') or '').strip()
    if url:
        return url
    rel = _output_rel(entry.get('path'))
    return _download_url(rel) if rel else ''


def _output_entry_rel(entry: dict[str, Any] | None) -> str:
    entry = entry or {}
    rel = str(entry.get('rel') or '').strip()
    if rel:
        return rel.replace('\\', '/')
    return _output_rel(entry.get('path'))


def _build_compact_result_view(full_result: dict[str, Any] | None) -> dict[str, Any]:
    """Build a minimal result contract for first-phase integrators."""
    full_result = full_result or {}
    stats = dict(full_result.get('stats') or {})
    outputs = full_result.get('outputs') or stats.get('outputs') or []
    index: dict[str, dict[str, Any]] = {}
    for item in outputs:
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        if name:
            index[name] = dict(item)

    explicit_rel = str(full_result.get('output_dir_rel') or '').replace('\\', '/').strip()
    if explicit_rel:
        output_dir_rel = explicit_rel
    else:
        output_dir_rel = _output_rel(full_result.get('output_dir') or stats.get('output_dir') or '')
    output_dir_name = str(stats.get('output_dir_name') or _basename_from_rel(output_dir_rel) or '')
    task_basename = output_dir_name or _basename_from_rel(output_dir_rel)
    task_path = output_dir_rel or task_basename
    download_url = f'/api/download-zip/{task_path}' if task_path else ''

    groups = cast(dict[str, Any], full_result.get('download_groups') or {})
    rasters = cast(dict[str, Any], groups.get('rasters') or {})

    prescription_entry = cast(dict[str, Any], index.get('rice_fertilizer_prescription_tif') or index.get('fertilizer_tif') or {})
    dji_machine_entry = cast(dict[str, Any], index.get('dji_machine_execution_tif') or {})
    overlay_entry = cast(dict[str, Any], index.get('fertilizer_overlay_png') or {})
    metadata_entry = cast(dict[str, Any], index.get('metadata_json') or {})

    nreq_entry = cast(dict[str, Any], index.get('rice_n_requirement_tif') or index.get('fertilizer_n_tif') or {})

    prescription_abs = str(full_result.get('rice_fertilizer_prescription_tif_abs') or _output_abs(prescription_entry.get('path')) or '')
    prescription_url = str(rasters.get('rice_fertilizer_prescription_tif_url') or _output_entry_url(prescription_entry) or '')
    dji_machine_abs = str(full_result.get('dji_machine_execution_tif_abs') or _output_abs(dji_machine_entry.get('path')) or '')
    dji_machine_url = str(rasters.get('dji_machine_execution_tif_url') or _output_entry_url(dji_machine_entry) or '')

    overlay_abs = str(full_result.get('fertilizer_overlay_png_abs') or _output_abs(overlay_entry.get('path')) or '')
    overlay_url = str(rasters.get('fertilizer_overlay_png_url') or _output_entry_url(overlay_entry) or '')

    nreq_abs = str(full_result.get('rice_n_requirement_tif_abs') or _output_abs(nreq_entry.get('path')) or full_result.get('fertilizer_n_tif_abs') or '')
    nreq_url = str(rasters.get('rice_n_requirement_tif_url') or _download_url(_output_entry_rel(nreq_entry)) or '')
    metadata_url = _output_entry_url(metadata_entry)
    metadata_rel = _output_entry_rel(metadata_entry)

    compact_stats = {
        'bounds': stats.get('bounds') or [],
        'prescription_min': stats.get('prescription_min'),
        'prescription_max': stats.get('prescription_max'),
        'level_rates': stats.get('level_rates') or [],
        'skip_classification': bool(stats.get('skip_classification', False)),
        'overlay_diagnostic': stats.get('overlay_diagnostic') or {},
        'dose_control': stats.get('dose_control') or {},
        'execution_units': stats.get('execution_units') or {},
        'dji_machine_export': stats.get('dji_machine_export') or {},
        'unverified_diagnostics': stats.get('unverified_diagnostics') or {},
        'scientific_unit_status': stats.get('scientific_unit_status'),
        'scientific_validation_status': stats.get('scientific_validation_status'),
        'diagnostic_trust_level': stats.get('diagnostic_trust_level'),
    }

    return {
        # Flat core artifact fields (first-phase stable contract)
        'rice_fertilizer_prescription_tif_abs': prescription_abs,
        'rice_fertilizer_prescription_tif_url': prescription_url,
        'dji_machine_execution_tif_abs': dji_machine_abs,
        'dji_machine_execution_tif_url': dji_machine_url,
        'fertilizer_overlay_png_abs': overlay_abs,
        'fertilizer_overlay_png_url': overlay_url,
        'rice_n_requirement_tif_abs': nreq_abs,
        'rice_n_requirement_tif_url': nreq_url,

        # Nested compatibility fields for existing UI code
        'rice_fertilizer_prescription_tif': {
            'url': prescription_url,
            'rel': _output_entry_rel(prescription_entry),
        },
        'dji_machine_execution_tif': {
            'url': dji_machine_url,
            'rel': _output_entry_rel(dji_machine_entry),
        },
        'fertilizer_overlay_png': {
            'url': overlay_url,
            'rel': _output_entry_rel(overlay_entry),
        },
        'fertilizer_plan': stats.get('fertilizer_plan') or {},
        'stats': compact_stats,
        'metadata': {
            'output_dir_name': output_dir_name,
            'output_dir_rel': output_dir_rel,
            'metadata_json_url': metadata_url,
            'metadata_json_rel': metadata_rel,
            'dose_control': stats.get('dose_control') or {},
            'execution_units': stats.get('execution_units') or {},
            'dji_machine_export': stats.get('dji_machine_export') or {},
        },
        'download': {
            'task_basename': task_basename,
            'task_path': task_path,
            'download_url': download_url,
        },
    }


def _to_float_or_none(v: str | None) -> float | None:
    if v is None:
        return None
    v = str(v).strip()
    if v == "":
        return None
    return float(v)


def _dose_control_task_params(
    mode: Any = None,
    min_rate_kg_per_mu: Any = None,
    max_rate_kg_per_mu: Any = None,
    min_kg_per_mu: Any = None,
    max_kg_per_mu: Any = None,
    dose_min_jin_mu: Any = None,
    dose_max_jin_mu: Any = None,
) -> dict[str, Any]:
    """Normalize public dose-control inputs through the single policy source."""
    resolved = resolve_dose_control_request(
        mode=mode,
        min_rate_kg_per_mu=min_rate_kg_per_mu,
        max_rate_kg_per_mu=max_rate_kg_per_mu,
        dose_min_kg_per_mu=min_kg_per_mu,
        dose_max_kg_per_mu=max_kg_per_mu,
        dose_min_jin_mu=dose_min_jin_mu,
        dose_max_jin_mu=dose_max_jin_mu,
    )
    requested = resolved.get('requested') or {}
    return {
        'dose_control_mode': resolved['mode'],
        'min_rate_kg_per_mu': requested.get('min_rate_kg_per_mu'),
        'max_rate_kg_per_mu': requested.get('max_rate_kg_per_mu'),
        'dose_min_kg_per_mu': requested.get('min_kg_mu'),
        'dose_max_kg_per_mu': requested.get('max_kg_mu'),
    }

def _save_upload_file(upload, target_path: str):
    """Legacy synchronous file saver (kept for backwards compatibility).

    Note: calling this inside an `async def` route will block the event loop.
    New code should prefer `_save_upload_file_async`.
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


# Attach upload size limiter.
# Note: actual limit is read from env per-request; this is only a default.
app.add_middleware(AsgiLimitUploadSize, max_upload_bytes=int(os.environ.get('MAX_UPLOAD_BYTES', str(2 * 1024 * 1024 * 1024))))

# ---- TIFF magic-number guard (optional strict mode) ----
STRICT_TIFF_MAGIC = os.environ.get('STRICT_TIFF_MAGIC', '0') == '1'
VALID_TIFF_HEADERS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


async def _validate_tiff_magic(upload: UploadFile) -> None:
    """Validate TIFF header magic number.

    In compat mode, only logs a warning; in strict mode, raises HTTPException(415).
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
        # Critical: rewind so we don't lose bytes in later save
        try:
            await upload.seek(0)
        except Exception:
            pass


async def _save_upload_file_async(upload: UploadFile, target_path: str, chunk_size: int = 1024 * 1024) -> None:
    """Async streaming save to prevent blocking the FastAPI event loop.

    Adds optional TIFF magic-number validation (STRICT_TIFF_MAGIC).
    """
    try:
        import aiofiles  # type: ignore
    except Exception as e:
        logger.warning("aiofiles not available (%s); falling back to sync upload save", e)
        return _save_upload_file(upload, target_path)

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

    os.makedirs(os.path.dirname(target_path), exist_ok=True)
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
@app.middleware('http')
async def _access_diagnostics(request: Request, call_next):
    response = await call_next(request)
    try:
        ua = request.headers.get('user-agent', '')
        ref = request.headers.get('referer', '')
        logger.info(
            'ACCESS %s %s?%s status=%s ua=%r referer=%r',
            request.method,
            request.url.path,
            request.url.query,
            getattr(response, 'status_code', 'NA'),
            ua,
            ref,
        )
    except Exception:
        pass
    return response


@app.api_route('/health', methods=['GET', 'HEAD'])
async def health():
    return _api_ok({'ok': True}, msg='服务正常')

@app.api_route(
    '/api/health',
    methods=['GET', 'HEAD'],
    tags=[MVP_TAG],
    summary='服务状态检查',
    description='返回服务状态码与可用性信息，用于联调和监控探活。',
)
async def api_health():
    return _api_ok(with_tool_health({'ok': True}, 'multispectral_fertilization', __file__, ready=True, resource_ready=True), msg='服务正常')


_ALGO_VERSION_INFO_UAV = {
    "id": "uav_multispectral_fertilizer",
    "name": "无人机多光谱施肥处方算法",
    "version": "0.1.0",
    "build": "2026-05-24",
    "updated_at": "2026-05-24T00:00:00",
}

_ALGO_MANIFEST_UAV = {
    "id": "uav_multispectral_fertilizer",
    "name": "无人机多光谱施肥处方算法",
    "version": "0.1.0",
    "algorithm_key": "multispectral_fertilization",
    "contract_version": "fertilizer-dose-control/1.0",
    "machine_rate_unit": "kg/mu",
    "rate_semantics": "fertilizer_product",
    "dose_control_modes": ["AUTO", "USER_RANGE"],
    "unverified_diagnostics": ["PNC", "Nc", "NNI"],
    "unverified_diagnostic_policy": "DIAGNOSTIC_ONLY_FAIL_CLOSED",
    "service_type": "uav_multispectral_fertilizer",
    "capabilities": ["prescription_map", "thematic_figure", "async_task", "multispectral_diagnosis"],
    "input_mode": "multipart",
    "health_path": "/api/health",
    "docs_path": "/docs",
    "start_endpoint": "POST /api/start-prescription",
    "progress_endpoint": "GET /api/progress/{task_id}",
    "result_endpoints": ["GET /api/report/{task_id}", "GET /api/download-zip/{task_basename}"],
    "download_endpoints": [
        "GET /api/download-zip/{task_basename}",
        "GET /api/download-pack/{group}/{task_basename}",
    ],
    "output_files": [
        "rice_prescription_ms.tif",
        "rice_prescription_ms_dji.tif",
        "rice_n_req_ms.tif",
        "metadata.json",
        "result_metadata.json",
    ],
    "output_units": {
        "rice_prescription_ms.tif": "kg_product_per_ha",
        "rice_prescription_ms_dji.tif": "kg_product_per_mu",
    },
    "auth": {"type": "api_key", "header": "X-API-Key", "required": False},
    "safety_notes": ["不直接写中心数据库", "任务状态存储于进程内存"],
}


@app.get('/api/version', tags=[MVP_TAG], summary='服务版本信息')
async def api_version_uav():
    return JSONResponse(status_code=200, content={"code": 200, "data": with_tool_version(_ALGO_VERSION_INFO_UAV, "multispectral_fertilization", __file__), "msg": "ok"})


@app.get('/api/manifest', tags=[MVP_TAG], summary='服务能力清单')
async def api_manifest_uav():
    return JSONResponse(status_code=200, content={"code": 200, "data": with_tool_manifest(_ALGO_MANIFEST_UAV, "multispectral_fertilization", __file__), "msg": "ok"})

# Chrome DevTools may probe this endpoint automatically; return a valid empty JSON to avoid noisy 404s.
@app.get('/.well-known/appspecific/com.chrome.devtools.json')
async def chrome_devtools_well_known():
    return JSONResponse({})


@app.get('/')
async def index(request: Request):
    # 修改：直接指向项目根目录下的 web/index.html
    tpl_path = os.path.join(BASE_DIR, 'web', 'index.html')
    try:
        if os.path.isfile(tpl_path):
            with open(tpl_path, 'r', encoding='utf-8') as f:
                html = f.read()
            return HTMLResponse(html)
        else:
            return HTMLResponse(f"<h1>系统启动成功</h1><p>请在项目根目录下创建 web 文件夹，并将 index.html 放入其中。<br>当前查找路径: {tpl_path}</p>")
    except Exception as e:
        return _api_err(500, 'INTERNAL_ERROR', f'页面加载失败: {e}')


@app.get('/shared/fertilizer-result-card.js', include_in_schema=False)
async def shared_fertilizer_result_card():
    path = os.path.join(os.path.dirname(BASE_DIR), 'algorithm_runtime', 'web', 'fertilizer_result_card.js')
    return FileResponse(path, media_type='application/javascript; charset=utf-8')


@app.get('/download/{rel_path:path}')
async def download(rel_path: str):
    if not rel_path:
        raise HTTPException(status_code=404, detail='请求路径为空')
    # Prevent obvious bad inputs early
    if any(x in rel_path for x in (':', '\\')):
        raise HTTPException(status_code=403, detail='请求路径非法')

    base = os.path.realpath(OUTPUT_BASE_STR)
    target = os.path.realpath(os.path.join(base, rel_path))

    # Ensure target is within base directory (no traversal)
    if not target.startswith(base + os.sep) and target != base:
        raise HTTPException(status_code=403, detail='请求路径越界')

    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail='文件不存在')

    return FileResponse(target)


@app.post('/api/prescription-preview')
async def api_prescription_preview(
    image: UploadFile = File(...),
    fertilizer_type: str = Form('urea'),
    nitrogen_percent: str | None = Form(None),
    Ns: float = Form(100.0),
    DAT: int = Form(30),
    band_order: str = Form('AUTO'),
    suggest_levels: str = Form('2,3,4,5'),
):
    """Compute preview fertilizer range; returns {success, preview} for the frontend."""
    tmp_dir = tempfile.mkdtemp(prefix='preview_', dir=TMP_ROOT)
    try:
        tmp_path = os.path.join(tmp_dir, os.path.basename(image.filename) or 'upload.tif')
        await _save_upload_file_async(image, tmp_path)
        levels = tuple(int(x) for x in str(suggest_levels).split(',') if str(x).strip().isdigit())
        info = preview_prescription(
            tmp_path,
            fertilizer_type=fertilizer_type,
            nitrogen_percent=_to_float_or_none(nitrogen_percent),
            Ns=float(Ns),
            DAT=int(DAT),
            band_order=band_order,
            suggest_levels=levels or (2, 3, 4, 5),
        )
        return _api_ok({'preview': info}, msg='预览完成')
    except Exception as e:
        return _api_err(400, 'PARAM_INVALID', str(e))
    finally:
        try:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


@app.post('/api/multispectral-diagnosis')
async def api_multispectral_diagnosis(req: MultispectralDiagnosisReq):
    """多光谱诊断接口：透传 multispectral_diagnosis 返回结构。"""
    return multispectral_diagnosis(
        multi_band_path=req.multi_band_path,
        fertilizer_type=req.fertilizer_type,
        nitrogen_percent=req.nitrogen_percent,
        Ns=req.Ns,
        DAT=req.DAT,
        band_order=req.band_order,
    )


def _run_task_generate_prescription(
    task_id: str,
    params: dict[str, Any],
    image_path: str,
    *,
    keep_input_file: bool = False,
    path_mode_meta: dict[str, str] | None = None,
):
    def cb(pct: int | None, msg: str, stage_idx: int | None = None):
        progress_manager.update(task_id, progress=pct, message=msg, stage_idx=stage_idx)

    try:
        res = generate_prescription(progress_callback=cb, multi_band_path=image_path, **params)

        from file_utils import force_group_sidecars
        force_group_sidecars(res.get("output_dir") or res.get("stats", {}).get("output_dir"))

        out_dir = res.get("output_dir") or (res.get("stats") or {}).get("output_dir") or ""
        out_dir_abs = os.path.realpath(out_dir) if out_dir else ""

        # ✅ 预生成：报告 + 常用 ZIP（只要 out_dir_abs 有效）
        if PREGENERATE_ALL_ARTIFACTS and out_dir_abs and os.path.isdir(out_dir_abs):
            report_abs = None
            project_zip = None
            rasters_zip = None
            # 1) 预生成报告（等同于 /api/report/{task_id} 做的事，但提前做）
            try:
                rep_info = generate_analysis_report_from_stats(result=res, stats=(res.get("stats") or {}),
                                                               output_dir=out_dir_abs)
                rep_info = _validate_report_info(rep_info, context=f"pregenerate task={task_id}")
                if rep_info and rep_info.get("report_path"):
                    report_abs = rep_info["report_path"]
                    logger.info("[pregenerate] report ready: %s", report_abs)
            except Exception as e:
                logger.warning("[pregenerate] report failed: %s", e)

            # 2) 预生成 ZIP（让目录里“全量就绪”，客户端想下就直接下）
            try:
                # 基本上“打包全部”（等同 /api/download-zip/{task_basename} 的效果）
                zip_abs = os.path.join(out_dir_abs, "project_all.zip")
                if not os.path.isfile(zip_abs):
                    rels = []
                    for root, _, files in os.walk(out_dir_abs):
                        for fn in files:
                            if fn.lower().endswith(".zip"):
                                continue
                            abs_p = os.path.join(root, fn)
                            if os.path.isfile(abs_p):
                                rels.append(os.path.relpath(abs_p, str(out_dir_abs)).replace("\\", "/"))
                    if rels:
                        build_zip_from_files(out_dir_abs, sorted(set(rels)), zip_abs)
                        logger.info("[pregenerate] zip ready: %s", zip_abs)
                if os.path.isfile(zip_abs):
                    project_zip = zip_abs
            except Exception as e:
                logger.warning("[pregenerate] zip failed: %s", e)

            # 3) 可选：再生成一个“高清栅格包” rasters_all.zip（如果你希望也必有）
            try:
                zip_abs = os.path.join(out_dir_abs, "rasters_all.zip")
                if not os.path.isfile(zip_abs):
                    rels = []
                    exts = (".tif", ".tiff", ".tfw", ".prj", ".ovr", ".aux.xml", ".png", ".pdf", ".json", ".xml")
                    for root, _, files in os.walk(out_dir_abs):
                        for fn in files:
                            if not fn.lower().endswith(exts):
                                continue
                            abs_p = os.path.join(root, fn)
                            if os.path.isfile(abs_p):
                                rels.append(os.path.relpath(abs_p, str(out_dir_abs)).replace("\\", "/"))
                    if rels:
                        build_zip_from_files(out_dir_abs, sorted(set(rels)), zip_abs)
                        logger.info("[pregenerate] rasters zip ready: %s", zip_abs)
                if os.path.isfile(zip_abs):
                    rasters_zip = zip_abs
            except Exception as e:
                logger.warning("[pregenerate] rasters zip failed: %s", e)

            if report_abs or project_zip or rasters_zip:
                from tasks import _register_runtime_output
                _register_runtime_output(res, report_abs, 'analysis_report_pdf')
                _register_runtime_output(res, project_zip, 'project_all_zip')
                _register_runtime_output(res, rasters_zip, 'rasters_all_zip')
                if project_zip or rasters_zip or report_abs:
                    res.setdefault('zip_bundles', {})
                if report_abs:
                    res['zip_bundles']['analysis_report_pdf'] = report_abs
                if project_zip:
                    res['zip_bundles']['project_all'] = project_zip
                if rasters_zip:
                    res['zip_bundles']['rasters_all'] = rasters_zip

        # Fail closed before persistence as well as at the public progress
        # endpoint.  This also protects historical/extension-shaped results.
        res = _sanitize_unverified_diagnostics(res)

        # normalize to the progress API shape
        extra, groups, zip_bundles = _collect_download_payload(res)

        # Path-mode: attach required absolute-path fields
        if path_mode_meta:
            output_subdir = str(path_mode_meta.get('output_subdir') or '').strip()
            if not output_subdir:
                rel_dir = str(extra.get('output_dir_rel') or '').replace('\\', '/').strip('/')
                output_subdir = rel_dir.split('/')[-1] if rel_dir else ''
            extra = {
                **extra,
                'input_file_path_abs': _output_abs(path_mode_meta.get('input_file_path_abs')),
                # 新规范：requested_output_folder_abs；同时保持 output_folder_abs 兼容旧字段名
                'requested_output_folder_abs': _output_abs(path_mode_meta.get('requested_output_folder_abs')),
                'output_folder_abs': _output_abs(path_mode_meta.get('requested_output_folder_abs')),
                'output_subdir': output_subdir,
            }

        stats_payload = _ensure_progress_stats_contract(
            res.get('stats') or {},
            output_dir_rel=str(extra.get('output_dir_rel') or ''),
            output_dir_abs=str(extra.get('output_dir_abs') or ''),
            params=params,
        )

        payload = {
            'success': True,
            'result': {
                **extra,
                'download_groups': groups,
                'zip_bundles': zip_bundles,
                'outputs': res.get('outputs') or (res.get('stats') or {}).get('outputs') or [],
                'stats': stats_payload,
            },
        }
        progress_manager.finish(task_id, payload['result'])
        # 写 result_metadata.json（统一接入协议）
        try:
            out_dir_abs = str(extra.get('output_dir_abs') or '')
            if out_dir_abs and os.path.isdir(out_dir_abs):
                import time as _time
                meta = {
                    "algorithm_id": "uav_multispectral_fertilizer",
                    "algorithm_version": "0.1.0",
                    "task_id": task_id,
                    "status": "success",
                    "created_at": None,
                    "finished_at": _time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "input_summary": {"params": {k: v for k, v in params.items() if k not in ("image_path",)}},
                    "result_summary": {"output_dir_rel": str(extra.get('output_dir_rel') or '')},
                    "metrics": stats_payload if isinstance(stats_payload, dict) else {},
                    "quality": {
                        "scientific_validation_status": stats_payload.get("scientific_validation_status", "NOT_EVALUATED"),
                    },
                    "files": zip_bundles if isinstance(zip_bundles, dict) else {},
                    "warnings": stats_payload.get("quality_warnings", []),
                }
                with open(os.path.join(out_dir_abs, "result_metadata.json"), "w", encoding="utf-8") as _f:
                    _json.dump(meta, _f, ensure_ascii=False)
        except Exception:
            pass
    except Exception as e:
        progress_manager.fail(task_id, str(e))
    finally:
        # cleanup upload input dir with retention
        # - upload mode: image_path is under INPUT_BASE_STR/task_{task_id}/...
        # - path mode: image_path is user-provided and must NEVER be deleted
        if not keep_input_file:
            try:
                if os.environ.get('CLEANUP_INPUT_TASKS', '1') != '1':
                    return

                retention_days = int(os.environ.get('INPUT_RETENTION_DAYS', '7') or '7')
                retention_days = max(0, retention_days)
                ttl_seconds = float(retention_days) * 86400.0
                now = time.time()

                base = os.path.realpath(INPUT_BASE_STR)
                tmp_dir = os.path.realpath(os.path.dirname(image_path))

                # Only delete directories under INPUT_BASE_STR
                try:
                    if os.path.commonpath([base, tmp_dir]) != base:
                        return
                except Exception:
                    return

                # Safety: only delete task_* folders
                if not os.path.basename(tmp_dir).startswith('task_'):
                    return

                # retention_days == 0 -> delete immediately
                if ttl_seconds <= 0:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    return

                # Use directory mtime as last-activity marker
                try:
                    mtime = float(os.path.getmtime(tmp_dir))
                except Exception:
                    mtime = now

                if (now - mtime) >= ttl_seconds:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception as e:
                logger.warning('清理临时文件夹失败: %s', e)

@app.post(
    '/api/start-prescription',
    tags=[MVP_TAG],
    summary='启动处方任务（主入口）',
    description='上传多波段 TIFF（或单波段组合）并启动异步任务，返回 task_id。',
)
async def api_start_prescription(
    request: Request,
    background_tasks: BackgroundTasks,
    image: UploadFile | None = File(None),
    image_r: UploadFile | None = File(None),
    image_g: UploadFile | None = File(None),
    image_b: UploadFile | None = File(None),
    image_re: UploadFile | None = File(None),
    image_nir: UploadFile | None = File(None),
    boundary_file: UploadFile | None = File(None),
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
    band_order: str = Form('AUTO'),
    generate_level_raster: int = Form(0),
    skip_classification: int = Form(0),
    dose_control_mode: str = Form(DOSE_CONTROL_AUTO_STAGE),
    min_rate_kg_per_mu: str | None = Form(None),
    max_rate_kg_per_mu: str | None = Form(None),
    min_kg_per_mu: str | None = Form(None),
    max_kg_per_mu: str | None = Form(None),
    dose_min_jin_mu: str | None = Form(None),
    dose_max_jin_mu: str | None = Form(None),
):
    try:
        dose_control_params = _dose_control_task_params(
            mode=dose_control_mode,
            min_rate_kg_per_mu=min_rate_kg_per_mu,
            max_rate_kg_per_mu=max_rate_kg_per_mu,
            min_kg_per_mu=min_kg_per_mu,
            max_kg_per_mu=max_kg_per_mu,
            dose_min_jin_mu=dose_min_jin_mu,
            dose_max_jin_mu=dose_max_jin_mu,
        )
    except DoseControlValidationError as exc:
        return _api_err(400, 'PARAM_INVALID', str(exc))

    task_id = progress_manager.create_task()

    input_dir = os.path.join(INPUT_BASE_STR, f'task_{task_id}')
    os.makedirs(input_dir, exist_ok=True)

    if image is not None:
        img_path = os.path.join(input_dir, os.path.basename(image.filename) or f'{task_id}.tif')
        await _save_upload_file_async(image, img_path)
    else:
        band_files = {'R': image_r, 'G': image_g, 'B': image_b, 'RE': image_re, 'NIR': image_nir}
        band_paths_dict = {}

        for band_name, file_obj in band_files.items():
            if file_obj is not None:
                p = os.path.join(input_dir, f"{band_name}_{task_id}.tif")
                await _save_upload_file_async(file_obj, p)
                band_paths_dict[band_name] = p

        if len(band_paths_dict) < 4:
            msg = '缺少 image 上传：请上传一个多波段影像，或者至少分别上传 R, G, RE, NIR 四个单波段影像。'
            progress_manager.fail(task_id, msg)
            shutil.rmtree(input_dir, ignore_errors=True)
            return _api_err(400, 'PARAM_INVALID', msg)

        try:
            from file_utils import merge_single_bands_to_multiband
            img_path = os.path.join(input_dir, f"merged_{task_id}.tif")
            img_path, used_order = merge_single_bands_to_multiband(band_paths_dict, img_path)
            band_order = ",".join(used_order)
        except Exception as e:
            msg = f'单波段合并失败: {e}'
            progress_manager.fail(task_id, msg)
            shutil.rmtree(input_dir, ignore_errors=True)
            return _api_err(400, 'PARAM_INVALID', msg)

    boundary_path: str | None = None
    if boundary_file is not None:
        boundary_name = os.path.basename(boundary_file.filename or 'field_boundary.geojson')
        if not boundary_name.lower().endswith(('.geojson', '.json')):
            progress_manager.fail(task_id, 'boundary_file 仅支持 GeoJSON/JSON。')
            shutil.rmtree(input_dir, ignore_errors=True)
            return _api_err(400, 'INVALID_GEOMETRY', 'boundary_file 仅支持 GeoJSON/JSON。')
        boundary_path = os.path.join(input_dir, boundary_name)
        await _save_upload_file_async(boundary_file, boundary_path)
        ok, err_code, err_message, _ = _validate_boundary_for_raster(boundary_path, img_path)
        if not ok:
            progress_manager.fail(task_id, err_message)
            shutil.rmtree(input_dir, ignore_errors=True)
            return _api_err(400, err_code, err_message)

    def _parse_floats_csv(s: str) -> list[float]:
        if not s:
            return []
        out: list[float] = []
        for part in str(s).split(','):
            part = part.strip()
            if not part:
                continue
            out.append(float(part))
        return out

    def _parse_ranges(s: str) -> list[tuple[float, float]] | None:
        if not s or not str(s).strip():
            return None
        raw = str(s).strip()
        pairs: list[tuple[float, float]] = []
        for seg in raw.split(';'):
            seg = seg.strip()
            if not seg:
                continue
            if '-' in seg and ',' not in seg:
                a, b = seg.split('-', 1)
            else:
                parts = [p.strip() for p in seg.split(',') if p.strip()]
                if len(parts) < 2:
                    continue
                a, b = parts[0], parts[1]
            try:
                pairs.append((float(a), float(b)))
            except ValueError:
                continue
        return pairs or None

    rates = _parse_floats_csv(level_rates)
    ranges_pairs = _parse_ranges(level_ranges)

    params: dict[str, Any] = {
        'output_root': OUTPUT_BASE_STR,
        'fertilizer_type': fertilizer_type,
        'nitrogen_percent': _to_float_or_none(nitrogen_percent),
        'global_min': _to_float_or_none(global_min),
        'global_max': _to_float_or_none(global_max),
        'levels': int(levels),
        'level_rates': rates or None,
        'classification_mode': classification_mode,
        'Ns': float(Ns),
        'DAT': int(DAT),
        'band_order': band_order,
        'generate_level_raster': bool(int(generate_level_raster)),
        'level_ranges': ranges_pairs,
        'skip_classification': bool(int(skip_classification)),
        'field_boundary_path': boundary_path,
        'aoi_source': 'provided_geojson' if boundary_path else 'raster_footprint_fallback',
        **dose_control_params,
    }

    enqueue_generate_prescription(
        task_id=task_id,
        params=params,
        img_path=img_path,
        keep_input_file=False,
        runner=run_task_generate_prescription,
        runner_inline=_run_task_generate_prescription,
    )

    return _api_ok({'task_id': task_id}, msg='任务已创建，正在后台分析影像...')


@app.post('/api/start-prescription-multifiles')
async def start_prescription_multifiles(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    fertilizer_type: str = Form('urea'),
    nitrogen_percent: str | None = Form(None),
    levels: int = Form(3),
    classification_mode: str = Form('kmeans'),
    Ns: float = Form(100.0),
    DAT: int = Form(30),
    x_mode: str = Form('r-b'),
    pnc_scale: float = Form(10.0),
    dose_control_mode: str = Form(DOSE_CONTROL_AUTO_STAGE),
    min_rate_kg_per_mu: str | None = Form(None),
    max_rate_kg_per_mu: str | None = Form(None),
    min_kg_per_mu: str | None = Form(None),
    max_kg_per_mu: str | None = Form(None),
    dose_min_jin_mu: str | None = Form(None),
    dose_max_jin_mu: str | None = Form(None),
):
    try:
        dose_control_params = _dose_control_task_params(
            mode=dose_control_mode,
            min_rate_kg_per_mu=min_rate_kg_per_mu,
            max_rate_kg_per_mu=max_rate_kg_per_mu,
            min_kg_per_mu=min_kg_per_mu,
            max_kg_per_mu=max_kg_per_mu,
            dose_min_jin_mu=dose_min_jin_mu,
            dose_max_jin_mu=dose_max_jin_mu,
        )
    except DoseControlValidationError as exc:
        return _api_err(400, 'PARAM_INVALID', str(exc))

    task_id = progress_manager.create_task()
    input_dir = os.path.join(INPUT_BASE_STR, f'task_{task_id}')

    if not files:
        msg = '请至少上传一个 TIFF 文件。'
        progress_manager.fail(task_id, msg)
        return _api_err(400, 'PARAM_INVALID', msg)

    try:
        saved_paths = await _collect_named_band_uploads_async(files, input_dir)
    except Exception as e:
        msg = f'上传文件保存失败: {e}'
        progress_manager.fail(task_id, msg)
        return _api_err(400, 'PARAM_INVALID', msg)

    required = ('R', 'G', 'RE', 'NIR')
    if not all(tag in saved_paths for tag in required):
        msg = '缺失必要的波段文件，请确保上传 R、G、RE、NIR 四个波段文件。'
        progress_manager.fail(task_id, msg)
        return _api_err(400, 'PARAM_INVALID', msg)

    merged_path = os.path.join(input_dir, f'merged_rgb_{task_id}.tif')
    try:
        from file_utils import merge_single_bands_to_multiband
        merged_path, used_order = merge_single_bands_to_multiband(saved_paths, merged_path)
    except Exception as e:
        msg = f'波段合并失败: {e}'
        progress_manager.fail(task_id, msg)
        return _api_err(500, 'INTERNAL_ERROR', msg)

    params: dict[str, Any] = {
        'output_root': OUTPUT_BASE_STR,
        'fertilizer_type': fertilizer_type,
        'nitrogen_percent': _to_float_or_none(nitrogen_percent),
        'global_min': None,
        'global_max': None,
        'levels': int(levels),
        'level_rates': None,
        'classification_mode': classification_mode,
        'Ns': float(Ns),
        'DAT': int(DAT),
        'band_order': ','.join(used_order) if used_order else 'AUTO',
        'generate_level_raster': False,
        'level_ranges': None,
        'skip_classification': False,
        **dose_control_params,
    }

    enqueue_generate_prescription(
        task_id=task_id,
        params=params,
        img_path=merged_path,
        keep_input_file=False,
        runner=run_task_generate_prescription,
        runner_inline=_run_task_generate_prescription,
    )

    return _api_ok({'task_id': task_id}, msg='多波段文件已存入 input 目录并合并，正在后台分析...')


@app.post('/api/start-prescription-path')
async def api_start_prescription_path(req: StartPrescriptionPathReq):
    """Path-mode entrypoint.

    Request JSON:
      {"input_file_path": "/abs/in.tif", "output_folder": "/abs/out"}
    """
    input_file_path = str(req.input_file_path or '').strip()
    input_single_bands = req.input_single_bands or None
    field_boundary_path = str(req.field_boundary_path or '').strip()
    output_folder = str(req.output_folder or '').strip()

    try:
        dose_control_params = _dose_control_task_params(
            mode=req.dose_control_mode,
            min_rate_kg_per_mu=req.min_rate_kg_per_mu,
            max_rate_kg_per_mu=req.max_rate_kg_per_mu,
            min_kg_per_mu=req.min_kg_per_mu,
            max_kg_per_mu=req.max_kg_per_mu,
            dose_min_jin_mu=req.dose_min_jin_mu,
            dose_max_jin_mu=req.dose_max_jin_mu,
        )
    except DoseControlValidationError as exc:
        return _api_err(400, 'PARAM_INVALID', str(exc))

    # ---- basic validation ----
    if not input_file_path and not input_single_bands:
        return _api_err(400, 'PARAM_INVALID', '必须提供 input_file_path 或 input_single_bands')
    if output_folder and not os.path.isabs(output_folder):
        return _api_err(
            400,
            'PARAM_INVALID',
            'output_folder 必须是绝对路径',
            detail=[{'field': 'output_folder', 'reason': 'not_absolute'}],
        )
    if input_file_path and not os.path.isabs(input_file_path):
        return _api_err(
            400,
            'PARAM_INVALID',
            'input_file_path 必须是绝对路径',
            detail=[{'field': 'input_file_path', 'reason': 'not_absolute'}],
        )
    if field_boundary_path and not os.path.isabs(field_boundary_path):
        return _api_err(
            400,
            'INVALID_GEOMETRY',
            'field_boundary_path 必须是绝对路径',
            detail=[{'field': 'field_boundary_path', 'reason': 'not_absolute'}],
        )

    band_paths_dict: dict[str, str] = {}
    if input_single_bands and not input_file_path:
        if not isinstance(input_single_bands, dict):
            return _api_err(400, 'PARAM_INVALID', 'input_single_bands 必须是字典类型')
        for band_name, raw_path in input_single_bands.items():
            if not raw_path:
                continue
            if not os.path.isabs(str(raw_path)):
                return _api_err(
                    400,
                    'PARAM_INVALID',
                    'input_single_bands 中的路径必须是绝对路径',
                    detail=[{'band': band_name, 'reason': 'not_absolute'}],
                )
            abs_path = _resolve_user_path(str(raw_path))
            if not _is_path_allowed(abs_path):
                return _api_err(
                    403,
                    'FORBIDDEN',
                    '路径不在允许范围内（ALLOWED_PATH_BASES）',
                    detail=[{'band': band_name, 'path': abs_path}],
                )
            if not os.path.isfile(abs_path):
                return _api_err(
                    404,
                    'NOT_FOUND',
                    f'输入文件不存在: {abs_path}',
                    detail=[{'band': band_name, 'path': abs_path}],
                )
            band_paths_dict[str(band_name).upper()] = abs_path

    input_abs = ''
    boundary_abs = ''
    computed_band_order = None
    if input_file_path:
        input_abs = _resolve_user_path(input_file_path)
        if not _is_path_allowed(input_abs):
            return _api_err(
                403,
                'FORBIDDEN',
                '路径不在允许范围内（ALLOWED_PATH_BASES）',
                detail=[{'input_file_path_abs': input_abs}],
            )
        if not os.path.isfile(input_abs):
            return _api_err(
                404,
                'NOT_FOUND',
                f'输入文件不存在: {input_abs}',
                detail=[{'input_file_path_abs': input_abs}],
            )
        if not input_abs.lower().endswith(('.tif', '.tiff')):
            return _api_err(
                400,
                'PARAM_INVALID',
                'input_file_path 必须是 .tif/.tiff',
                detail=[{'input_file_path_abs': input_abs, 'reason': 'not_tif'}],
            )

    if field_boundary_path:
        boundary_abs = _resolve_user_path(field_boundary_path)
        if not _is_path_allowed(boundary_abs):
            return _api_err(403, 'FORBIDDEN', 'AOI路径不在允许范围内（ALLOWED_PATH_BASES）')
        if not os.path.isfile(boundary_abs):
            return _api_err(404, 'NOT_FOUND', f'AOI文件不存在: {boundary_abs}')
        if not boundary_abs.lower().endswith(('.geojson', '.json', '.shp')):
            return _api_err(400, 'INVALID_GEOMETRY', 'AOI文件必须是 GeoJSON/JSON/Shapefile。')

    # === 核心规则边界：系统内部决定输出位置 ===
    # 如果脚本/调用方没有指定，系统就强行使用 config.py 里统一定义的 OUTPUT_BASE_STR
    if not req.output_folder:
        requested_output_folder_abs = OUTPUT_BASE_STR
    else:
        # 保留这个口子只是为了极少数特殊情况（比如测试特定跨盘符写入），常规调用不传
        requested_output_folder_abs = _resolve_user_path(req.output_folder)

    base_out = os.path.realpath(OUTPUT_BASE_STR)
    req_out = os.path.realpath(requested_output_folder_abs)
    try:
        if os.path.commonpath([base_out, req_out]) != base_out:
            return _api_err(400, 'PARAM_INVALID', 'output_folder 必须位于 OUTPUT_BASE 下')
    except Exception:
        return _api_err(400, 'PARAM_INVALID', 'output_folder 必须位于 OUTPUT_BASE 下')

    if not _is_path_allowed(requested_output_folder_abs):
        return _api_err(
            403,
            'FORBIDDEN',
            '路径不在允许范围内（ALLOWED_PATH_BASES）',
            detail=[
                {'output_folder_abs': requested_output_folder_abs},
            ],
        )

    # ---- create output folder if missing ----
    try:
        os.makedirs(requested_output_folder_abs, exist_ok=True)
    except Exception as e:
        return _api_err(
            400,
            'PARAM_INVALID',
            f'无法创建输出目录: {requested_output_folder_abs}: {e}',
            detail=[{'output_folder_abs': requested_output_folder_abs}],
        )

    task_id = progress_manager.create_task()

    # 修改：直接输出到以 task_id 命名的子目录，确保每次生成独立存放不冲突
    output_subdir = f'task_{task_id}'
    output_root = _resolve_user_path(os.path.join(requested_output_folder_abs, output_subdir))

    # ✅ 二次白名单确认：防止父目录允许但子目录因 realpath/mount/symlink 等绕行
    if not _is_path_allowed(output_root):
        return _api_err(
            403,
            'FORBIDDEN',
            '输出目录不在允许范围内（output_root 越界）',
            detail=[{'output_root_abs': output_root}],
        )

    try:
        os.makedirs(output_root, exist_ok=True)
    except Exception as e:
        return _api_err(
            400,
            'PARAM_INVALID',
            f'无法创建输出目录: {output_root}: {e}',
            detail=[{'output_root_abs': output_root}],
        )

    if band_paths_dict and not input_file_path:
        from file_utils import merge_single_bands_to_multiband
        merged_path = os.path.join(output_root, "merged_input.tif")
        try:
            input_abs, used_order = merge_single_bands_to_multiband(band_paths_dict, merged_path)
            computed_band_order = ",".join(used_order)
        except Exception as e:
            return _api_err(400, 'PARAM_INVALID', f'单波段合并失败: {e}')

    if not input_abs:
        return _api_err(400, 'PARAM_INVALID', '必须提供 input_file_path 或 input_single_bands')

    if boundary_abs:
        ok, err_code, err_message, _ = _validate_boundary_for_raster(boundary_abs, input_abs)
        if not ok:
            return _api_err(400, err_code, err_message)


    params: dict[str, Any] = {
        # NOTE: path-mode uses caller-provided output folder
        'output_root': output_root,
        'fertilizer_type': req.fertilizer_type,
        'nitrogen_percent': _to_float_or_none(req.nitrogen_percent),
        'global_min': None,
        'global_max': None,
        'levels': int(req.levels),
        'level_rates': None,
        'classification_mode': req.classification_mode,
        'Ns': float(req.Ns),
        'DAT': int(req.DAT),
        'band_order': computed_band_order or req.band_order,
        'generate_level_raster': bool(req.generate_level_raster),
        'level_ranges': None,
        'skip_classification': bool(req.skip_classification),
        'field_boundary_path': boundary_abs or None,
        'aoi_source': 'provided_geojson' if boundary_abs else 'raster_footprint_fallback',
        **dose_control_params,
    }

    enqueue_generate_prescription(
        task_id=task_id,
        params=params,
        img_path=input_abs,
        keep_input_file=True,
        path_mode_meta={
            'input_file_path_abs': input_abs,
            'requested_output_folder_abs': requested_output_folder_abs,
            'output_subdir': output_subdir,
        },
        runner=run_task_generate_prescription,
        runner_inline=_run_task_generate_prescription,
    )

    return _api_ok({'task_id': task_id}, msg='任务已创建，正在后台分析影像...')


# Backward compatible alias if frontend calls a different path.
@app.post('/api/start-prescription-compat')
async def api_start_prescription_compat(
    request: Request,
    background_tasks: BackgroundTasks,
    image: UploadFile | None = File(None),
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
    band_order: str = Form('AUTO'),
    generate_level_raster: int = Form(0),
    skip_classification: int = Form(0),
    dose_control_mode: str = Form(DOSE_CONTROL_AUTO_STAGE),
    min_rate_kg_per_mu: str | None = Form(None),
    max_rate_kg_per_mu: str | None = Form(None),
    min_kg_per_mu: str | None = Form(None),
    max_kg_per_mu: str | None = Form(None),
    dose_min_jin_mu: str | None = Form(None),
    dose_max_jin_mu: str | None = Form(None),
):
    return await api_start_prescription(
        request=request,
        background_tasks=background_tasks,
        image=image,
        image_r=None,
        image_g=None,
        image_b=None,
        image_re=None,
        image_nir=None,
        boundary_file=None,
        fertilizer_type=fertilizer_type,
        nitrogen_percent=nitrogen_percent,
        levels=levels,
        level_rates=level_rates,
        level_ranges=level_ranges,
        classification_mode=classification_mode,
        Ns=Ns,
        DAT=DAT,
        band_order=band_order,
        global_min=global_min,
        global_max=global_max,
        generate_level_raster=generate_level_raster,
        skip_classification=skip_classification,
        dose_control_mode=dose_control_mode,
        min_rate_kg_per_mu=min_rate_kg_per_mu,
        max_rate_kg_per_mu=max_rate_kg_per_mu,
        min_kg_per_mu=min_kg_per_mu,
        max_kg_per_mu=max_kg_per_mu,
        dose_min_jin_mu=dose_min_jin_mu,
        dose_max_jin_mu=dose_max_jin_mu,
    )


@app.get(
    '/api/progress/{task_id}',
    tags=[MVP_TAG],
    summary='查询任务进度与结果',
    description='轮询任务状态、进度和日志；完成后返回核心产物字段与 download.download_url。',
)
async def api_progress(task_id: str, include_extensions: int = 0):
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

    raw_result = _sanitize_unverified_diagnostics(stat.get('result'))
    compact_result = _build_compact_result_view(raw_result) if status_out == 'finished' and raw_result else raw_result
    if status_out == 'finished' and raw_result and bool(int(include_extensions or 0)):
        compact_result = {
            **cast(dict[str, Any], compact_result or {}),
            'extensions': raw_result,
        }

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
            'error_info': _map_execution_error(stat.get('error')) if status_out == 'error' else None,
            'result': compact_result,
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


@app.get('/api/report/{task_id}')
async def api_report(task_id: str):
    stat = progress_manager.get(task_id)
    if not stat or not stat.get('result'):
        return _api_err(404, 'NOT_FOUND', '任务未完成或不存在：请确认 task_id 是否正确，并等待任务完成后再请求报告。')

    result = stat.get('result') or {}
    stats = (result.get('stats') or {})
    out_dir_rel = result.get('output_dir_rel') or result.get('output_dir') or ''
    out_dir_abs = os.path.realpath(os.path.join(OUTPUT_BASE_STR, out_dir_rel)) if out_dir_rel else ''

    try:
        rep_info = generate_analysis_report_from_stats(result=result, stats=stats, output_dir=out_dir_abs)
        rep_info = _validate_report_info(rep_info, context=f'task={task_id}')
        if not rep_info:
            raise ValueError('报告生成失败')
        report_abs = rep_info['report_path']
        report_rel = _output_rel(report_abs)
        return _api_ok(
            {
                'report_rel': report_rel,
                'report_url': _download_url(report_rel) if report_rel else '',
            },
            msg='报告获取成功',
        )
    except Exception as e:
        return _api_err(500, 'INTERNAL_ERROR', f'内部错误：{str(e)}')


@app.get('/api/pack-info/{task_path:path}')
async def api_pack_info(task_path: str):
    task_rel = _normalize_task_rel_path(task_path)
    out_dir = _ensure_task_output_dir_rel(task_rel)

    bundles = {
        'project_all': {'zip_rel': f"{task_rel}/project_all.zip"},
        'rasters_all': {'zip_rel': f"{task_rel}/rasters_all.zip"},
        'meta_bundle': {'zip_rel': f"{task_rel}/meta_bundle.zip"},
        'prescription_bundle': {'zip_rel': f"{task_rel}/prescription_bundle.zip"},
        # 专门给农机导入的处方包：只包含处方 GeoTIFF + sidecars（tfw/prj/...），不含叠加 PNG 等。
        'prescription_machine': {'zip_rel': f"{task_rel}/prescription_machine.zip"},
    }

    for k, v in bundles.items():
        zip_rel = v['zip_rel']
        if k == 'prescription_machine':
            # Never advertise a pre-existing ZIP directly: older task folders
            # may contain kg/ha packages.  The dynamic endpoint always reselects
            # and validates the dedicated kg/mu TIFF before rebuilding it.
            v['zip_url'] = f"/api/download-pack/prescription_machine/{task_rel}"
            continue
        abs_p = os.path.realpath(os.path.join(OUTPUT_BASE_STR, zip_rel))
        if os.path.isfile(abs_p):
            v['zip_url'] = _download_url(zip_rel)
            continue

        if k == 'project_all':
            v['zip_url'] = f"/api/download-zip/{task_rel}"
        elif k == 'rasters_all':
            v['zip_url'] = f"/api/download-hd-zip/{task_rel}"
        elif k == 'prescription_machine':
            v['zip_url'] = f"/api/download-pack/prescription_machine/{task_rel}"
        else:
            v['zip_url'] = ''

    return _api_ok({'bundles': bundles}, msg='打包信息获取成功')


@app.get('/api/download-pack/prescription_with_overlay/{task_path:path}')
async def api_download_pack_prescription_with_overlay(task_path: str):
    """Download a ZIP containing prescription GeoTIFF(s) and overlay PNG together."""
    out_dir = _ensure_task_output_dir_rel(task_path)

    from file_utils import force_group_sidecars
    force_group_sidecars(out_dir)

    rels: list[str] = []

    # --- prescription_tif directory (preferred) ---
    pres_dir = os.path.join(out_dir, 'prescription_tif')
    exts = ('.tif', '.tiff', '.tfw', '.prj', '.ovr', '.aux.xml', '.xml', '.json')
    if os.path.isdir(pres_dir):
        for root, _, files in os.walk(pres_dir):
            for fn in files:
                if not fn.lower().endswith(exts):
                    continue
                abs_p = os.path.join(root, fn)
                if os.path.isfile(abs_p):
                    rels.append(os.path.relpath(abs_p, str(out_dir)).replace('\\', '/'))
    else:
        # fallback: scan task out_dir
        for root, _, files in os.walk(out_dir):
            for fn in files:
                if not fn.lower().endswith(exts):
                    continue
                abs_p = os.path.join(root, fn)
                if os.path.isfile(abs_p):
                    rels.append(os.path.relpath(abs_p, str(out_dir)).replace('\\', '/'))

    # --- overlay png (and optional world file) ---
    # Prefer manifest-driven rel path when available
    overlay_rel = None
    try:
        manifest_index = _load_manifest_index_from_metadata(out_dir)
        overlay_rel = _manifest_rel(manifest_index, 'fertilizer_overlay_png')
    except Exception:
        overlay_rel = None

    overlay_candidates: list[str] = []
    if overlay_rel:
        overlay_candidates.append(overlay_rel)
    # Fallback for older outputs
    overlay_candidates.extend([
        'fertilizer_overlay.png',
        'fertilizer_overlay_ms.png',
        'fertilizer_overlay.png',
        'overlay.png',
    ])

    for cand in overlay_candidates:
        if not cand:
            continue
        cand_rel = cand.replace('\\', '/')
        p = os.path.join(out_dir, cand_rel)
        if os.path.isfile(p):
            rels.append(cand_rel)
            base, _ = os.path.splitext(cand_rel)
            for wext in ('.pgw', '.wld'):
                wp = os.path.join(out_dir, base + wext)
                if os.path.isfile(wp):
                    rels.append((base + wext).replace('\\', '/'))
            break

    # include preview as convenience
    for cand in ('preview.png', 'preview_gq.png'):
        p = os.path.join(out_dir, cand)
        if os.path.isfile(p):
            rels.append(cand)

    rels = sorted(set(rels))
    if not rels:
        raise HTTPException(status_code=404, detail='没有可打包的文件')

    zip_name = 'prescription_with_overlay.zip'
    zip_abs = os.path.join(out_dir, zip_name)
    build_zip_from_files(out_dir, rels, zip_abs)
    return FileResponse(zip_abs, filename=zip_name)


@app.get('/api/download-pack/{group}/{task_path:path}')
async def api_download_pack(group: str, task_path: str):
    out_dir = _ensure_task_output_dir_rel(task_path)

    from file_utils import force_group_sidecars
    force_group_sidecars(out_dir)

    group = str(group).strip().lower()
    # Backward/forward compatible group naming:
    # - canonical: meta, prescription
    # - aliases: metadata, pres, rx
    group_alias = {
        'metadata': 'meta',
        'meta_bundle': 'meta',
        'pres': 'prescription',
        'rx': 'prescription',
        'prescription_bundle': 'prescription',
        'machine': 'prescription_machine',
        'rx_machine': 'prescription_machine',
        'prescriptionmachine': 'prescription_machine',
    }
    group = group_alias.get(group, group)
    allowed = {'prescription', 'meta', 'prescription_machine'}
    if group not in allowed:
        raise HTTPException(status_code=400, detail='未知的打包分组')

    rels: list[str] = []
    arcname_overrides: dict[str, str] = {}
    selected_tif_abs: str | None = None

    # ---- meta：只打 metadata + report ----
    if group == 'meta':
        for cand in ('metadata.json', 'report/analysis_report_ms.pdf'):
            p = os.path.join(out_dir, cand)
            if os.path.isfile(p):
                rels.append(cand)

    # ---- prescription：打包处方目录（核心）----
    elif group == 'prescription':
        pres_dir = os.path.join(out_dir, 'prescription_tif')

        if os.path.isdir(pres_dir):
            exts = ('.tif', '.tiff', '.tfw', '.prj', '.ovr', '.aux.xml', '.xml', '.json')
            for root, _, files in os.walk(pres_dir):
                for fn in files:
                    if not fn.lower().endswith(exts):
                        continue
                    abs_p = os.path.join(root, fn)
                    if os.path.isfile(abs_p):
                        rels.append(os.path.relpath(abs_p, str(out_dir)).replace('\\', '/'))
        else:
            exts = ('.tif', '.tiff', '.tfw', '.prj', '.ovr', '.aux.xml', '.xml', '.json')
            for root, _, files in os.walk(out_dir):
                for fn in files:
                    if not fn.lower().endswith(exts):
                        continue
                    abs_p = os.path.join(root, fn)
                    if os.path.isfile(abs_p):
                        rels.append(os.path.relpath(abs_p, str(out_dir)).replace('\\', '/'))

        for cand in ('preview.png', 'preview_gq.png'):
            p = os.path.join(out_dir, cand)
            if os.path.isfile(p):
                rels.append(cand)

    # ---- prescription_machine：仅农机肥料处方 GeoTIFF + 同名 TFW（不含 overlay/png/专题图/氮需求图） ----
    elif group == 'prescription_machine':
        # Prefer manifest-driven discovery when metadata.json exists.
        rel_candidates: list[str] = []
        try:
            manifest_index = _load_manifest_index_from_metadata(out_dir)
            entry = manifest_index.get('dji_machine_execution_tif') or {}
            task_root = os.path.realpath(out_dir)
            manifest_paths = []
            if entry.get('path'):
                manifest_paths.append(str(entry['path']))
            if entry.get('rel_path'):
                manifest_paths.append(os.path.join(out_dir, str(entry['rel_path'])))
            for raw_path in manifest_paths:
                candidate_abs = os.path.realpath(raw_path)
                try:
                    contained = os.path.commonpath(
                        [task_root, candidate_abs]
                    ) == task_root
                except ValueError:
                    contained = False
                if contained:
                    rel_candidates.append(
                        os.path.relpath(candidate_abs, task_root).replace('\\', '/')
                    )
                    break
        except Exception:
            pass

        # Strict fallback to canonical filenames in task directory.
        rel_candidates.extend([
            'prescription_tif/rice_prescription_ms_dji.tif',
            'rice_prescription_ms_dji.tif',
        ])

        # Add the selected tif (first existing); then add same-named .tfw if present.
        selected_tif_rel = None
        for cand in rel_candidates:
            if not cand:
                continue
            cand_rel = cand.replace('\\', '/')
            p = os.path.join(out_dir, cand_rel)
            if os.path.isfile(p):
                selected_tif_rel = cand_rel
                break

        if selected_tif_rel:
            base, _ext = os.path.splitext(selected_tif_rel)
            tfw_rel = f"{base}.tfw"
            prj_rel = f"{base}.prj"
            required_rel_paths = [selected_tif_rel, tfw_rel, prj_rel]
            missing = [
                rel
                for rel in required_rel_paths
                if not os.path.isfile(os.path.join(out_dir, rel))
            ]
            if missing:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        'DJI machine package contract failed: missing '
                        + ', '.join(missing)
                    ),
                )

            selected_tif_abs = os.path.join(out_dir, selected_tif_rel)
            try:
                machine_stats = read_machine_execution_raster_stats(
                    selected_tif_abs
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=409,
                    detail=f'DJI machine TIFF cannot be validated: {exc}',
                ) from exc

            required_contract = {
                'raster_role': 'MACHINE_EXECUTION_RASTER',
                'resampling': 'nearest',
                'dose_unit': 'kg_product_per_mu',
                'unit': 'kg/mu',
                'fertilizer_quantity_type': 'product',
                'source_internal_unit': 'kg_product_per_ha',
                'unit_conversion': 'kg_ha_div_15_to_kg_mu',
                'dtype': 'float32',
            }
            contract_errors = [
                key
                for key, expected in required_contract.items()
                if machine_stats.get(key) != expected
            ]
            if (
                machine_stats.get('nodata') is None
                or abs(float(machine_stats['nodata']) - (-9999.0)) > 1e-6
            ):
                contract_errors.append('nodata')
            if int(machine_stats.get('nonfinite_pixel_count') or 0) != 0:
                contract_errors.append('nonfinite_pixels')
            if int(machine_stats.get('valid_count') or 0) <= 0:
                contract_errors.append('valid_pixels')
            if contract_errors:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        'DJI machine TIFF unit contract failed: '
                        + ', '.join(contract_errors)
                    ),
                )

            rels.extend(required_rel_paths)
            arcname_overrides[selected_tif_rel] = 'rice_prescription_ms.tif'
            arcname_overrides[tfw_rel] = 'rice_prescription_ms.tfw'
            arcname_overrides[prj_rel] = 'rice_prescription_ms.prj'

    rels = sorted(set(rels))

    if not rels:
        raise HTTPException(status_code=404, detail='没有可打包的文件')

    zip_name = f"{group}.zip"
    zip_abs = os.path.join(out_dir, zip_name)

    if group == 'prescription_machine':
        if not selected_tif_abs:
            raise HTTPException(status_code=409, detail='DJI machine TIFF is missing')
        try:
            build_dji_rx_package(
                selected_tif_abs,
                zip_abs,
                package_basename='rice_prescription_ms',
            )
            validate_dji_rx_package(zip_abs)
        except PrescriptionContractError as exc:
            raise HTTPException(
                status_code=409,
                detail=f'DJI machine package contract failed: {exc}',
            ) from exc
        return FileResponse(zip_abs, filename=zip_name)

    build_zip_from_files(
        out_dir,
        rels,
        zip_abs,
        arcname_overrides=arcname_overrides,
    )
    return FileResponse(zip_abs, filename=zip_name)

@app.get(
    '/api/download-zip/{task_path:path}',
    tags=[MVP_TAG],
    summary='下载任务 ZIP 结果包',
    description='下载任务完整结果包（含 tif + tfw + prj + overlay + metadata 等）。',
)
async def api_download_all_zip(task_path: str):
    """Download a single ZIP containing all outputs of a task.

    UI contract: this endpoint must exist. If the ZIP isn't pre-generated,
    we build it on demand from the task output directory.
    """
    out_dir = _ensure_task_output_dir_rel(task_path)

    from file_utils import force_group_sidecars
    force_group_sidecars(out_dir)

    zip_name = 'project_all.zip'
    zip_abs = os.path.join(out_dir, zip_name)

    if not os.path.isfile(zip_abs):
        rels: list[str] = []
        # pack everything under out_dir (recursively), but skip nested zip to avoid huge self-inclusion
        for root, _, files in os.walk(out_dir):
            for fn in files:
                if fn.lower().endswith('.zip'):
                    continue
                abs_p = os.path.join(root, fn)
                # only files
                if not os.path.isfile(abs_p):
                    continue
                rels.append(os.path.relpath(abs_p, out_dir).replace('\\', '/'))

        if not rels:
            raise HTTPException(status_code=404, detail='没有可打包的文件')
        build_zip_from_files(out_dir, rels, zip_abs)

    return FileResponse(zip_abs, filename=zip_name)


@app.get('/api/download-hd-zip/{task_path:path}')
async def api_download_hd_zip(task_path: str):
    """Download a ZIP of high-definition rasters.

    If a pre-generated rasters_all.zip doesn't exist, we build a conservative
    HD bundle: all GeoTIFF/TFW/PNG/PDF files.
    """
    out_dir = _ensure_task_output_dir_rel(task_path)

    from file_utils import force_group_sidecars
    force_group_sidecars(out_dir)

    zip_name = 'rasters_all.zip'
    zip_abs = os.path.join(out_dir, zip_name)

    if not os.path.isfile(zip_abs):
        rels: list[str] = []
        exts = ('.tif', '.tiff', '.tfw', '.prj', '.ovr', '.aux.xml', '.png', '.pdf', '.json', '.xml')
        for root, _, files in os.walk(out_dir):
            for fn in files:
                if not fn.lower().endswith(exts):
                    continue
                abs_p = os.path.join(root, fn)
                if not os.path.isfile(abs_p):
                    continue
                rels.append(os.path.relpath(abs_p, out_dir).replace('\\', '/'))

        if not rels:
            raise HTTPException(status_code=404, detail='没有可打包的高清文件')
        build_zip_from_files(out_dir, rels, zip_abs)

    return FileResponse(zip_abs, filename=zip_name)

@app.get('/favicon.ico')
async def favicon():
    """Serve favicon to avoid noisy 404s from browsers."""
    # 优先使用 /static 挂载目录下的 favicon
    ico = os.path.join(BASE_DIR, 'static', 'favicon.png')
    if os.path.isfile(ico):
        return FileResponse(ico)
    # 兼容历史路径（若某些部署仍保留 web_static）
    legacy = os.path.join(BASE_DIR, 'web_static', 'favicon.png')
    if os.path.isfile(legacy):
        return FileResponse(legacy)
    raise HTTPException(status_code=404, detail='图标不存在')

@app.get('/style.css')
async def style_css_compat():
    """Compatibility route for older templates that referenced /style.css directly."""
    css_path = os.path.join(BASE_DIR, 'static', 'style.css')
    if os.path.isfile(css_path):
        return FileResponse(css_path, media_type='text/css')
    legacy = os.path.join(BASE_DIR, 'web_static', 'style.css')
    if os.path.isfile(legacy):
        return FileResponse(legacy, media_type='text/css')
    raise HTTPException(status_code=404, detail='样式文件不存在')


# （legacy upload limiter removed）


if __name__ == '__main__':
    import uvicorn
    import datetime
    import logging

    logger = logging.getLogger('smart_rice_app')
    logging.basicConfig(
        level=logging.INFO,
        format='[%(asctime)s] %(levelname)s: %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    )

    host = os.environ.get('SMART_HOST', '127.0.0.1')
    port = int(os.environ.get('SMART_PORT', str(DEFAULT_PORT)))
    now_str = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    logger.info('[启动] [%s] FastAPI 服务启动，推荐使用: uvicorn web_app:app --host %s --port %d', now_str, host, port)
    logger.info('[提示] 浏览器请打开 http://%s:%d/ 或 http://localhost:%d/ 进行访问', host, port, port)

    uvicorn.run(
        'web_app:app',
        host=host,
        port=port,
        reload=True,
        log_level=os.environ.get('SMART_LOG_LEVEL', 'info'),
    )
