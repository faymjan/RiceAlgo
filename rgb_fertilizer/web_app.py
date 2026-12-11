"""Fast API 后端: 上传多波段文件 + 参数 -> 生成处方图 -> 返回下载链接"""
import os
# 【关键修复】强制限制 OpenMP/MKL 线程数，防止多进程环境下 Numpy/Scikit-learn 死锁或 CPU 争抢
os.environ['OMP_NUM_THREADS'] = '1'
os.environ['MKL_NUM_THREADS'] = '1'
os.environ['OPENBLAS_NUM_THREADS'] = '1'
os.environ['VECLIB_MAXIMUM_THREADS'] = '1'
os.environ['NUMEXPR_NUM_THREADS'] = '1'

import tempfile, warnings
import shutil
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from typing import Any, cast
import math
import time
import json
import atexit
import threading
from contextlib import asynccontextmanager

import matplotlib
matplotlib.use('Agg')
import rasterio

from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Form
from fastapi.responses import JSONResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware

from starlette.requests import ClientDisconnect
from starlette.responses import Response

from prescription_service import (
    generate_prescription,
    # preview_prescription,  # unused
    read_latest_fertilizer_plan,
    generate_prescription_diagnosis,
    sample_pixel_values,
    compare_growth_periods,
)
from reporting import generate_analysis_report
from sklearn.exceptions import InconsistentVersionWarning
warnings.filterwarnings('ignore', category=InconsistentVersionWarning)
from progress_manager import progress_manager
from file_utils import build_zip_from_files, stack_rgb_bands
from dji_prescription_contract import (
    PrescriptionContractError,
    build_dji_rx_package,
    validate_dji_rx_package,
)
from boundary_upload_utils import prepare_boundary_from_upload
from exceptions import AppError, ErrorCode
from dose_control import (
    DOSE_CONTROL_AUTO,
    DoseControlValidationError,
    resolve_dose_control_request,
)
import uuid
from log_utils import close_output_file_handlers, setup_logger
from result_promotion import promote_rgb_result_directory
from result_manifest import public_rgb_result

# 统一资源根目录
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RESOURCES_DIR = os.path.join(BASE_DIR, 'resources')
INDEX_HTML_PATH = os.path.join(BASE_DIR, 'web', 'index.html')

# ===== 规范化输入输出目录 =====
INPUT_ROOT = os.path.join(RESOURCES_DIR, 'input')
DEFAULT_OUTPUT_ROOT = os.path.join(RESOURCES_DIR, 'output')
os.makedirs(INPUT_ROOT, exist_ok=True)
os.makedirs(DEFAULT_OUTPUT_ROOT, exist_ok=True)
# ==============================

PREVIEW_ROOT = os.path.join(RESOURCES_DIR, 'preview')
TMP_ROOT = os.path.join(RESOURCES_DIR, 'tmp')
os.makedirs(PREVIEW_ROOT, exist_ok=True)
os.makedirs(TMP_ROOT, exist_ok=True)

logger = setup_logger()

try:
    import sys as _sys
    _sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from algorithm_runtime.alg_bypass import (
        bypass_create_job, bypass_start_job, bypass_progress,
        bypass_complete_job, bypass_fail_job, bypass_cancel_job, make_summary_json,
    )
except Exception:
    def bypass_create_job(**_): return None  # type: ignore
    def bypass_start_job(*_, **__): pass  # type: ignore
    def bypass_progress(*_, **__): pass  # type: ignore
    def bypass_complete_job(*_, **__): pass  # type: ignore
    def bypass_fail_job(*_, **__): pass  # type: ignore
    def bypass_cancel_job(*_, **__): pass  # type: ignore
    def make_summary_json(**_): return {}  # type: ignore
from algorithm_runtime.tool_contract_v1 import with_tool_health, with_tool_manifest, with_tool_version
from algorithm_runtime.bounded_raster import (
    HeavyJobTerminated,
    MemoryBudgetExceeded,
    MemoryExecutionContract,
    TemporaryRasterWorkspace,
    heavy_concurrency,
    require_production_resource_configuration,
    run_callable_with_memory_watchdog,
)
from algorithm_runtime.task_cancellation import (
    TaskCancelled,
    cancellation_scope,
    raise_if_cancelled,
    safe_remove_task_path,
)
from algorithm_runtime.result_promotion import ResultPromotionError
from algorithm_runtime.result_manifest import atomic_write_json as atomic_write_result_json
from algorithm_runtime.runtime_identity import stable_manifest_sha256

# Maps task_id -> alg_job_id UUID for bypass lifecycle tracking
_alg_job_registry: dict = {}
_task_future_registry: dict[str, Any] = {}
_task_future_lock = threading.RLock()
# Use a process pool to avoid GIL contention for heavy raster/numpy work.
# NOTE: On Windows this uses the "spawn" start method, so submitted callables/args must be pickle-safe.
# In pytest, a global ProcessPool can keep worker processes alive and make the test run hang on exit.
#
# We therefore:
#   - lazily create the executor (importing web_app shouldn't spawn workers)
#   - default to a ThreadPool under pytest
#   - allow explicit override via SMART_BACKGROUND_EXECUTOR=process|thread|off
_IS_PYTEST = bool(os.environ.get('PYTEST_CURRENT_TEST')) or ('PYTEST_XDIST_WORKER' in os.environ)
_EXECUTOR_MODE = str(os.environ.get('SMART_BACKGROUND_EXECUTOR', '')).strip().lower()

_BACKGROUND_EXECUTOR: ProcessPoolExecutor | ThreadPoolExecutor | None = None


def _make_background_executor() -> ProcessPoolExecutor | ThreadPoolExecutor:
    # Raster jobs have a declared memory class.  CPU count must not silently
    # multiply their per-task working sets; operators can raise this only after
    # sizing RAM and temporary disk for the configured per-task budget.
    max_workers = heavy_concurrency("SMART_HEAVY", default=1)

    mode = _EXECUTOR_MODE
    if mode not in {'process', 'thread', 'off', ''}:
        mode = ''

    if mode == 'off':
        raise RuntimeError('Background executor disabled by SMART_BACKGROUND_EXECUTOR=off')

    if mode == 'thread' or (_IS_PYTEST and mode != 'process'):
        return ThreadPoolExecutor(max_workers=max_workers)
    return ProcessPoolExecutor(max_workers=max_workers)


def _get_background_executor() -> ProcessPoolExecutor | ThreadPoolExecutor:
    global _BACKGROUND_EXECUTOR
    if _BACKGROUND_EXECUTOR is None:
        _BACKGROUND_EXECUTOR = _make_background_executor()
    return _BACKGROUND_EXECUTOR


def _shutdown_background_executor_impl() -> None:
    global _BACKGROUND_EXECUTOR
    ex = _BACKGROUND_EXECUTOR
    _BACKGROUND_EXECUTOR = None
    if ex is None:
        return
    try:
        ex.shutdown(wait=False, cancel_futures=True)
    except TypeError:
        ex.shutdown(wait=False)
    except Exception:
        pass


# Avoid hanging on interpreter exit (e.g. pytest) due to non-daemon worker processes.
atexit.register(_shutdown_background_executor_impl)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # startup
    yield
    # shutdown
    _shutdown_background_executor_impl()


app = FastAPI(
    title='Rice Fertilizer Service — RGB',
    lifespan=_lifespan,
    openapi_tags=[
        {
            'name': 'MVP核心接口',
            'description': '第三方标准接入建议关注这组接口：启动任务、查询进度、下载结果、健康检查。',
        },
    ],
)

# === CORS (Cross-Origin Resource Sharing) ===
# If you deploy UI and API on different origins (e.g. Nginx :80 + FastAPI :18256),
# browsers will block requests unless CORS is enabled.
# For production, replace "*" with your actual front-end origin(s).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# -------------------------
# 可选 API_KEY 鉴权中间件
# -------------------------
def _get_api_keys_rgb() -> set:
    raw = os.environ.get("API_KEYS", "").strip()
    keys = {k.strip() for k in raw.split(",") if k.strip()}
    single = os.environ.get("API_KEY", "").strip()
    if single:
        keys.add(single)
    return keys


_AUTH_EXEMPT_PATHS_RGB = {"/api/health", "/health", "/docs", "/openapi.json", "/redoc", "/favicon.ico"}


@app.middleware("http")
async def _api_key_middleware_rgb(request: Request, call_next):
    keys = _get_api_keys_rgb()
    if keys and request.url.path not in _AUTH_EXEMPT_PATHS_RGB:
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

cast(Any, app).state.progress_manager = progress_manager

# Helper to always read the active ProgressManager (tests may patch app.state.progress_manager).
def _pm():
    """Return the active ProgressManager.

    Rules:
    - If app.state.progress_manager was explicitly injected (and is not the default placeholder), use it.
    - Otherwise, use the module-level `progress_manager` (tests may monkeypatch this).

    This keeps both patterns working:
      * tests that do: web_app.app.state.progress_manager = ProgressManager()
      * tests that do: monkeypatch.setattr(web_app, 'progress_manager', DummyProgress())
    """
    state_pm = getattr(getattr(app, 'state', None), 'progress_manager', None)

    # Explicit injection wins, except when state_pm is the original default and module var was monkeypatched.
    if state_pm is not None and state_pm is not getattr(_pm, '_default_pm', None):
        return state_pm

    # If module-level was monkeypatched, prefer it.
    try:
        cast(Any, app).state.progress_manager = progress_manager
    except Exception:
        pass
    return progress_manager


# Remember the original default progress_manager instance for test/mocking detection.
_pm._default_pm = progress_manager  # type: ignore[attr-defined]


def _submit_background_task(target, **kwargs):
    """统一后台任务提交入口；使用进程池执行计算密集型任务。"""
    return _get_background_executor().submit(target, **kwargs)


def _pm_cleanup(max_age_seconds: int = 3600, *, pm=None) -> None:
    manager = pm or _pm()
    fn = getattr(manager, 'cleanup', None)
    if callable(fn):
        try:
            fn(max_age_seconds=max_age_seconds)
        except TypeError:
            try:
                fn(max_age_seconds)
            except Exception:
                pass
        except Exception:
            pass


def _pm_attach_meta(task_id: str, meta: dict[str, Any]) -> None:
    fn = getattr(_pm(), 'attach_result_meta', None)
    if callable(fn):
        try:
            fn(task_id, meta)
        except Exception:
            pass


def _progress_file_path(tmp_dir: str) -> str:
    return os.path.join(tmp_dir, 'progress.json')


def _cancel_marker_path(tmp_dir: str) -> str:
    return os.path.join(tmp_dir, 'cancel.requested')


def _request_cancel_marker(tmp_dir: str) -> None:
    os.makedirs(tmp_dir, exist_ok=True)
    marker = _cancel_marker_path(tmp_dir)
    tmp = f"{marker}.tmp"
    with open(tmp, 'w', encoding='utf-8') as handle:
        handle.write(str(time.time()))
    os.replace(tmp, marker)


def _cancel_marker_exists(tmp_dir: str | None) -> bool:
    return bool(tmp_dir and os.path.isfile(_cancel_marker_path(tmp_dir)))


def _atomic_write_json(path: str, payload: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp_path, path)


def _worker_progress_update(*, tmp_dir: str | None, task_id: str, progress: int | None = None, message: str | None = None,
                            status: str | None = None, result: Any = None, error: str | None = None,
                            error_code: str | None = None, stage: int | None = None) -> None:
    """Progress channel safe for subprocesses.

    Child processes can't mutate main-process memory. We write progress to a JSON file under tmp_dir.
    The main process later syncs this file into the in-memory progress_manager on polling.
    """
    if not tmp_dir:
        return
    try:
        path = _progress_file_path(tmp_dir)
        data: dict[str, Any] = {}
        if os.path.exists(path):
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f) or {}
            except Exception:
                data = {}

        logs = data.get('logs') if isinstance(data.get('logs'), list) else []
        if message:
            # keep it simple: append raw message; main process will keep its own timestamped logs too
            if not logs or str(logs[-1]) != str(message):
                logs.append(str(message))
            data['message'] = str(message)
        if progress is not None:
            data['progress'] = max(0, min(100, int(progress)))
        if stage is not None:
            try:
                data['stage'] = max(0, min(3, int(stage)))
            except Exception:
                pass
        if status:
            data['status'] = str(status)
        if result is not None:
            data['result'] = result
        if error:
            data['error'] = str(error)
        if error_code:
            data['error_code'] = str(error_code)
        data['task_id'] = task_id
        data['logs'] = logs[-400:]
        data['updated_at'] = time.time()

        _atomic_write_json(path, data)
    except Exception:
        # best-effort only; never crash worker due to progress reporting
        return


def _worker_failure_is_already_recorded(tmp_dir: str | None) -> bool:
    """Do not replace a worker's precise error contract in its done callback."""

    if not tmp_dir:
        return False
    try:
        with open(_progress_file_path(tmp_dir), 'r', encoding='utf-8') as handle:
            payload = json.load(handle) or {}
        return isinstance(payload, dict) and str(payload.get('status') or '').lower() == 'error' and bool(payload.get('error'))
    except (OSError, json.JSONDecodeError, TypeError):
        return False


def _record_background_task_failure(*, task_id: str, tmp_dir: str | None, error: Exception, manager) -> None:
    """Preserve result-promotion failures as publication failures, never OOMs."""

    if _worker_failure_is_already_recorded(tmp_dir):
        return
    if isinstance(error, ResultPromotionError):
        error_message = str(error)
        error_code = error.code
        logger.error("后台任务 %s 的结果发布失败: %s", task_id, error)
    else:
        error_message = f"系统崩溃或内存溢出: {error}"
        error_code = "TASK_FAILED"
        logger.error("后台任务 %s 发生系统级崩溃: %s", task_id, error)
    if tmp_dir:
        _worker_progress_update(
            tmp_dir=tmp_dir,
            task_id=task_id,
            status='error',
            message=error_message,
            error=error_message,
            error_code=error_code,
        )
        return
    manager.fail(task_id, error_message)
    failed_task = manager.get(task_id)
    if isinstance(failed_task, dict):
        failed_task['error_code'] = error_code


def _sync_progress_from_tmp_dir(task_id: str) -> None:
    """If task has an associated tmp_dir progress file, merge it into in-memory progress_manager."""
    pm = _pm()
    t = pm.get(task_id)
    if not t:
        return

    tmp_dir = None
    # Prefer explicit top-level meta if present.
    if isinstance(t, dict):
        tmp_dir = t.get('_tmp_dir') or t.get('tmp_dir')

    # Backward-compatible: older code stores bookkeeping under task['result'].
    if not tmp_dir:
        res = t.get('result') if isinstance(t, dict) else None
        if isinstance(res, dict):
            tmp_dir = res.get('_tmp_dir') or res.get('tmp_dir')

    if not tmp_dir or not isinstance(tmp_dir, str):
        return

    ppath = _progress_file_path(tmp_dir)
    if not os.path.exists(ppath):
        return

    try:
        with open(ppath, 'r', encoding='utf-8') as f:
            pdata = json.load(f) or {}
    except Exception:
        return

    if not isinstance(pdata, dict):
        return

    # Merge progress/message into the main task model.
    if 'progress' in pdata:
        pm.update(task_id, progress=int(pdata.get('progress') or 0), stage=pdata.get('stage'))
        _alg_job = _alg_job_registry.get(task_id)
        if _alg_job is not None:
            bypass_progress(_alg_job, progress_percent=int(pdata.get('progress') or 0))
    if pdata.get('message'):
        pm.update(task_id, message=str(pdata.get('message')), stage=pdata.get('stage'))

    status = str(pdata.get('status') or '')
    if status == 'success' and pdata.get('result') is not None:
        pm.finish(task_id, pdata.get('result'))
        # 写 result_metadata.json（统一接入协议）
        try:
            result = pdata.get('result') or {}
            out_dir = result.get('output_dir') if isinstance(result, dict) else None
            if out_dir and os.path.isdir(out_dir):
                import time as _time
                public_result = public_rgb_result(result)
                meta = {
                    "algorithm_id": "rgb_fertilizer",
                    "algorithm_version": "0.1.0",
                    "task_id": task_id,
                    "status": "success",
                    "created_at": None,
                    "finished_at": _time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "input_summary": {},
                    "result_summary": public_result,
                    "metrics": public_result.get("stats") or {},
                    "quality": {},
                    "files": public_result.get("zip_bundles") or {},
                    "warnings": [],
                }
                atomic_write_result_json(os.path.join(out_dir, "result_metadata.json"), meta)
                # Bypass write: alg schema
                _alg_job = _alg_job_registry.pop(task_id, None)
                _artifacts = []
                for _btype, _bpath in (result.get("zip_bundles") or {}).items():
                    if _bpath and os.path.isfile(_bpath):
                        _artifacts.append({
                            "type": _btype,
                            "file_name": os.path.basename(_bpath),
                            "storage_uri": _bpath,
                            "mime_type": "application/zip",
                            "is_primary": _btype in ("project_all", "project_all_zip"),
                        })
                bypass_complete_job(
                    _alg_job,
                    algorithm_key="rgb_fertilizer_prescription",
                    task_id=task_id,
                    artifacts=_artifacts,
                    result_summary={k: v for k, v in result.items()
                                    if k not in ("output_dir", "_tmp_dir", "tmp_dir", "zip_bundles") and isinstance(v, (str, int, float, bool, type(None)))},
                )
                try:
                    _summary = make_summary_json(
                        algorithm_key="rgb_fertilizer_prescription",
                        alg_job_id=_alg_job,
                        external_task_id=task_id,
                        result_type="prescription_map",
                        artifacts=_artifacts,
                    )
                    atomic_write_result_json(os.path.join(out_dir, "summary.json"), _summary)
                except Exception:
                    pass
        except Exception:
            pass
    elif status == 'error' and pdata.get('error'):
        error_code = str(pdata.get('error_code') or 'TASK_FAILED')
        pm.fail(task_id, str(pdata.get('error')))
        failed_task = pm.get(task_id)
        if isinstance(failed_task, dict):
            failed_task['error_code'] = error_code
        _alg_job = _alg_job_registry.pop(task_id, None)
        bypass_fail_job(_alg_job, error_message=str(pdata.get('error')), error_code=error_code)
    elif status in {'cancelled', 'canceled'}:
        pm.mark_cancelled(task_id, str(pdata.get('message') or '任务已取消'))
        _alg_job = _alg_job_registry.pop(task_id, None)
        bypass_cancel_job(_alg_job, message=str(pdata.get('message') or '任务已取消'))
        try:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


# 确保输出根目录存在
# NOTE: Do not redefine DEFAULT_OUTPUT_ROOT again (static analyzers warn on redefinition).
DEFAULT_PORT = int(os.environ.get('SMART_PORT', '18256'))
_raw_host = os.environ.get('SMART_HOST', '127.0.0.1')
# Guard against accidentally passing non-string into SMART_HOST (e.g. PowerShell $Host),
# which would later break uvicorn with getaddrinfo failed.
DEFAULT_HOST = _raw_host if isinstance(_raw_host, str) and _raw_host.strip() else '127.0.0.1'

# 将线上默认路径和本地测试路径拼在一起，用逗号隔开。这样无论在哪跑都不会被拦！
default_bases = f"/data/mosaic_jobs,{os.path.join(BASE_DIR, 'resources', 'input')}"
env_paths = os.environ.get('ALLOWED_PATH_BASES', default_bases).split(',')

ALLOWED_PATH_BASES = [p.strip() for p in env_paths if p.strip()] or [os.path.join(BASE_DIR, 'resources', 'input')]


def _normalize_whitelist(paths):
    cleaned = []
    for raw in paths:
        abs_p = os.path.realpath(os.path.abspath(raw))
        if not abs_p.endswith(os.sep):
            abs_p += os.sep
        cleaned.append(os.path.normcase(abs_p))
    return cleaned


ALLOWED_BASES = _normalize_whitelist(ALLOWED_PATH_BASES)


def _resolve_user_path(user_path: str) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(user_path)))


def _is_path_allowed(user_path: str) -> bool:
    abs_path = os.path.normcase(_resolve_user_path(user_path))
    for base in ALLOWED_BASES:
        if abs_path.startswith(base):
            return True
    return False


def _assert_safe_tif(path: str):
    path = _resolve_user_path(path)
    if not os.path.exists(path):
        raise FileNotFoundError('指定文件不存在')
    if not os.path.isfile(path):
        raise ValueError('路径必须指向文件')
    suffix = os.path.splitext(path)[1].lower()
    if suffix not in ('.tif', '.tiff'):
        raise ValueError('仅支持 .tif/.tiff 文件')
    return path


def _copy_to_tmp(src_path: str) -> tuple[str, str]:
    task_tmp_dir = tempfile.mkdtemp(prefix='path_task_', dir=TMP_ROOT)
    dst_name = os.path.basename(src_path)
    dst_path = os.path.join(task_tmp_dir, dst_name)
    shutil.copy2(src_path, dst_path)
    return dst_path, task_tmp_dir


def _validate_rgb_band_triplet(red_path: str, green_path: str, blue_path: str) -> None:
    with rasterio.open(red_path) as src_r, rasterio.open(green_path) as src_g, rasterio.open(blue_path) as src_b:
        refs = (src_r.width, src_r.height, src_r.transform, src_r.crs)
        for band_name, src in (('red', src_r), ('green', src_g), ('blue', src_b)):
            if src.count != 1:
                raise ValueError(f'{band_name} 文件必须是单波段 TIF。')
        for src in (src_g, src_b):
            if (src.width, src.height) != refs[:2]:
                raise ValueError('上传波段的宽高不一致，无法合并。')
            if src.transform != refs[2]:
                raise ValueError('上传波段的空间变换不一致，无法合并。')
            if src.crs != refs[3]:
                raise ValueError('上传波段的坐标系不一致，无法合并。')


def _collect_and_save_rgb_uploads(files: list[UploadFile], tmp_dir: str) -> dict[str, str]:
    """Save uploaded single-band files and detect red/green/blue paths by filename."""
    saved_paths: dict[str, str] = {}
    for file in files:
        filename = _sanitize_upload_filename(getattr(file, 'filename', ''), '')
        if not filename:
            continue
        file_path = os.path.join(tmp_dir, filename)
        with open(file_path, 'wb') as buffer:
            shutil.copyfileobj(file.file, buffer)

        lower_name = filename.lower()
        if '_red.tif' in lower_name:
            saved_paths['red'] = file_path
        elif '_green.tif' in lower_name:
            saved_paths['green'] = file_path
        elif '_blue.tif' in lower_name:
            saved_paths['blue'] = file_path
    return saved_paths


def _sanitize_upload_filename(raw_name: str, default_name: str) -> str:
    filename = os.path.basename(str(raw_name or '').strip())
    return filename or default_name


def _submit_prescription_job(*, task_id: str, tif_path: str, params: dict[str, Any], tmp_dir: str | None) -> None:
    """Submit one prescription task and attach crash-guard callback."""
    future = _submit_background_task(
        _run_supervised_prescription_task,
        task_id=task_id,
        tif_path=tif_path,
        params=params,
        tmp_dir=tmp_dir,
    )
    with _task_future_lock:
        _task_future_registry[task_id] = future

    def _on_task_done(fut):
        with _task_future_lock:
            _task_future_registry.pop(task_id, None)
        try:
            fut.result()
        except Exception as e:
            _record_background_task_failure(task_id=task_id, tmp_dir=tmp_dir, error=e, manager=_pm())

    try:
        future.add_done_callback(_on_task_done)
    except Exception:
        pass


def _run_supervised_prescription_task(
    *,
    task_id: str,
    tif_path: str,
    params: dict[str, Any],
    tmp_dir: str | None = None,
):
    """Supervise the production RGB callable from a recoverable process boundary."""

    app_env = str(os.environ.get("SMART_ENV", os.environ.get("APP_ENV", "development"))).strip().lower()
    if app_env not in {"production", "prod"}:
        return _run_prescription_task(task_id=task_id, tif_path=tif_path, params=params, tmp_dir=tmp_dir)

    require_production_resource_configuration()
    contract = MemoryExecutionContract.from_environment()
    timeout_seconds = float(os.environ.get("RQ_JOB_TIMEOUT", os.environ.get("RQ_DEFAULT_TIMEOUT", "3600")))
    with TemporaryRasterWorkspace(
        root=os.environ["SMART_RASTER_TEMP_ROOT"], prefix="rgb_watchdog_"
    ) as workspace:
        result = run_callable_with_memory_watchdog(
            _run_prescription_task,
            kwargs={"task_id": task_id, "tif_path": tif_path, "params": params, "tmp_dir": tmp_dir},
            memory_limit_bytes=contract.budget_bytes,
            workspace=workspace.path,
            timeout_seconds=timeout_seconds,
            cancel_check=lambda: _cancel_marker_exists(tmp_dir),
        )
    if result.cancelled:
        if tmp_dir:
            _worker_progress_update(
                tmp_dir=tmp_dir,
                task_id=task_id,
                status='cancelled',
                message='任务已取消',
            )
        return None
    if result.over_budget:
        raise MemoryBudgetExceeded(
            f"[MEMORY_BUDGET_EXCEEDED] RGB heavy child terminated; "
            f"peak_rss={result.peak_rss_bytes} budget={contract.budget_bytes}"
        )
    if result.timed_out:
        raise HeavyJobTerminated("[HEAVY_JOB_TERMINATED] RGB heavy child exceeded its task timeout")
    if result.returncode != 0:
        detail = result.stderr.strip().splitlines()[-1] if result.stderr.strip() else f"exit={result.returncode}"
        raise HeavyJobTerminated(f"[HEAVY_JOB_TERMINATED] RGB heavy child failed: {detail}")


def _parse_prescription_payload(payload: dict[str, Any]) -> dict[str, Any]:
    fertilizer_type = payload.get('fertilizer_type', 'urea')
    nitrogen_percent = payload.get('nitrogen_percent')
    levels = int(payload.get('levels', '3'))
    level_rates_raw = str(payload.get('level_rates', '')).strip()
    level_ranges_raw = str(payload.get('level_ranges', '')).strip()
    classification_mode = payload.get('classification_mode', 'kmeans')
    Ns = float(payload.get('Ns', '100'))
    DAT = int(payload.get('DAT', '30'))
    actual_area_mu_raw = payload.get('actual_area_mu')
    global_min = payload.get('global_min')
    global_max = payload.get('global_max')
    generate_level_raster = str(payload.get('generate_level_raster', '0')) == '1'
    skip_classification = str(payload.get('skip_classification', '0')) == '1'
    x_mode = str(payload.get('x_mode', payload.get('xMode', 'rb')) or 'rb').strip()
    pnc_scale = float(payload.get('pnc_scale', payload.get('pncScale', '10.0')) or 10.0)
    veg_index_mode = str(payload.get('veg_index_mode', payload.get('vegIndexMode', 'exg')) or 'exg').strip().lower()
    dose_control = resolve_dose_control_request(
        payload.get('dose_control_mode', DOSE_CONTROL_AUTO),
        min_rate_kg_per_mu=payload.get('min_rate_kg_per_mu'),
        max_rate_kg_per_mu=payload.get('max_rate_kg_per_mu'),
        min_kg_per_mu=payload.get('min_kg_per_mu'),
        max_kg_per_mu=payload.get('max_kg_per_mu'),
        min_rate_jin_per_mu=payload.get('min_rate_jin_per_mu'),
        max_rate_jin_per_mu=payload.get('max_rate_jin_per_mu'),
        dose_min_jin_mu=payload.get('dose_min_jin_mu'),
        dose_max_jin_mu=payload.get('dose_max_jin_mu'),
    )
    # New: crop variety affects Nr formula coefficients.
    crop_variety = str(payload.get('crop_variety', 'general') or 'general').strip().lower()
    if crop_variety not in {'general', 'indica', 'japonica'}:
        crop_variety = 'general'

    boundary_mode = str(payload.get('boundary_mode', '')).strip().lower() or None
    field_boundary_path = str(payload.get('field_boundary_path', '')).strip() or None
    if field_boundary_path == '':
        field_boundary_path = None

    level_rates = None
    if level_rates_raw:
        level_rates = [float(x) for x in level_rates_raw.split(',') if x.strip()]
        if len(level_rates) != levels:
            raise AppError(ErrorCode.PARAM_INVALID, f'施肥量数量应为 {levels} 项，请检查输入。', 400)

    level_ranges = None
    if level_ranges_raw:
        ranges = []
        for seg in level_ranges_raw.split(','):
            seg = seg.strip()
            if not seg:
                continue
            parts = seg.split('-')
            if len(parts) != 2:
                raise AppError(ErrorCode.PARAM_INVALID, '施肥分级区间格式有误，请按 10-12,12-14 方式填写。', 400)
            ranges.append((float(parts[0]), float(parts[1])))
        level_ranges = ranges

    gmin = float(global_min) if global_min not in (None, '') else None
    gmax = float(global_max) if global_max not in (None, '') else None
    actual_area_mu = float(actual_area_mu_raw) if actual_area_mu_raw not in (None, '') else None
    if actual_area_mu is not None and actual_area_mu <= 0:
        raise AppError(ErrorCode.PARAM_INVALID, '实际面积(亩)必须大于 0。', 400)

    return {
        'fertilizer_type': fertilizer_type,
        'nitrogen_percent': nitrogen_percent,
        'levels': levels,
        'level_rates': level_rates,
        'level_ranges': level_ranges,
        'classification_mode': classification_mode,
        'Ns': Ns,
        'DAT': DAT,
        'actual_area_mu': actual_area_mu,
        'global_min': gmin,
        'global_max': gmax,
        'generate_level_raster': generate_level_raster,
        'skip_classification': skip_classification,
        'x_mode': x_mode,
        'pnc_scale': pnc_scale,
        'veg_index_mode': veg_index_mode,
        'crop_variety': crop_variety,
        'boundary_mode': boundary_mode,
        'field_boundary_path': field_boundary_path,
        'dose_control_mode': dose_control['mode'],
        'min_rate_kg_per_mu': (dose_control.get('requested') or {}).get('min_rate_kg_per_mu'),
        'max_rate_kg_per_mu': (dose_control.get('requested') or {}).get('max_rate_kg_per_mu'),
    }




# 保持原有 import 不动（index.html 前端与路由实现会用到多数符号）

# --- 轻量辅助 ---
def _safe_jsonable(obj: Any):
    """将包含 NaN/inf 的结构转换为可 JSON 序列化。"""
    if obj is None:
        return None
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, (str, int, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _safe_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_safe_jsonable(v) for v in obj]
    return obj


def _rel_to_project(p: str) -> str:
    """尽量将路径转换为相对项目根目录的相对路径（用于 /download/<rel>）。"""
    if not p:
        return p
    base = os.getcwd()
    try:
        return os.path.relpath(p, base).replace('\\', '/')
    except Exception:
        return p.replace('\\', '/')


def _task_output_dir(task_id: str) -> str | None:
    pm = _pm()
    t = pm.get(task_id)
    if not t:
        return None
    res = t.get('result') or {}
    if isinstance(res, dict):
        return res.get('output_dir')
    return None


def _augment_result_for_mvp_download(result: Any) -> Any:
    """Attach a stable MVP download contract without breaking existing result fields."""
    if not isinstance(result, dict):
        return result

    internal = dict(result)
    task_dir = str(internal.get('task_dir') or '').strip()
    if not task_dir:
        output_dir = str(internal.get('output_dir') or '').strip()
        if output_dir:
            task_dir = os.path.basename(os.path.normpath(output_dir))

    out = public_rgb_result(internal)

    download_url = f"/api/download-zip/{task_dir}" if task_dir else None
    readiness = out.get('download_readiness') if isinstance(out.get('download_readiness'), dict) else {}
    if 'ok' in readiness:
        download_ready = bool(readiness.get('ok'))
    else:
        download_ready = bool(download_url)

    out['download'] = {
        'task_basename': task_dir or None,
        'download_url': download_url,
        'download_ready': download_ready,
    }
    return out


def _ok(data: Any, msg: str = 'ok') -> JSONResponse:
    return JSONResponse({'code': 200, 'data': _safe_jsonable(data), 'msg': msg})


def _err(code: str, message: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse({'code': code, 'message': message}, status_code=status_code)


def _map_exception(e: Exception) -> tuple[str, str, int]:
    if isinstance(e, AppError):
        return e.code.value, e.message, e.status_code
    if isinstance(e, DoseControlValidationError):
        return ErrorCode.PARAM_INVALID.value, str(e), 400
    if isinstance(e, HTTPException):
        detail = getattr(e, 'detail', None)
        if isinstance(detail, dict) and detail.get('code') and detail.get('message'):
            return str(detail.get('code')), str(detail.get('message')), int(e.status_code)
        if isinstance(detail, str) and detail.strip():
            code = ErrorCode.NOT_FOUND.value if int(e.status_code) == 404 else ErrorCode.PARAM_INVALID.value
            return code, detail, int(e.status_code)
        code = ErrorCode.NOT_FOUND.value if int(e.status_code) == 404 else ErrorCode.PARAM_INVALID.value
        return code, '请求参数有误，请检查后重试。', int(e.status_code)
    if isinstance(e, FileNotFoundError):
        return ErrorCode.NOT_FOUND.value, '请求的资源不存在，请检查文件路径。', 404
    if isinstance(e, ValueError):
        msg = str(e)
        if '边界' in msg or '裁剪' in msg or 'shp' in msg.lower():
            return ErrorCode.IMAGE_DATA_INVALID.value, '影像与田块边界无交集，请检查上传文件。', 422
        if '影像' in msg or 'RGB' in msg or '波段' in msg:
            return ErrorCode.IMAGE_DATA_INVALID.value, '影像数据无效，请检查输入影像。', 422
        return ErrorCode.CALCULATION_FAILED.value, '反演计算失败，请检查输入参数或影像质量。', 422
    if isinstance(e, ClientDisconnect):
        return ErrorCode.PARAM_INVALID.value, '上传已取消。', 499
    return ErrorCode.INTERNAL_ERROR.value, '系统内部错误，请稍后重试。', 500


@app.post('/api/start-prescription-multifiles', include_in_schema=False)
async def start_prescription_multifiles(
        files: list[UploadFile] = File(...),
        fertilizer_type: str = Form('urea'),
        nitrogen_percent: float | None = Form(None),
        levels: int = Form(3),
        classification_mode: str = Form('kmeans'),
        Ns: float = Form(100.0),
        DAT: int = Form(30),
        x_mode: str = Form('r-b'),
        pnc_scale: float = Form(10.0),
        veg_index_mode: str = Form('exg'),
        crop_variety: str = Form('general'),
        actual_area_mu: float | None = Form(None),
        dose_control_mode: str = Form(DOSE_CONTROL_AUTO),
        min_rate_kg_per_mu: str | None = Form(None),
        max_rate_kg_per_mu: str | None = Form(None),
):
    _pm_cleanup(3600)
    pm = _pm()
    task_id = pm.create_task()
    _alg_job_registry[task_id] = bypass_create_job(
        algorithm_key="rgb_fertilizer_prescription",
        caller_task_id=task_id,
        input_summary={"mode": "multifile"},
    )

    # 一开始就创建任务级临时目录：上传单波段与合并结果都放这里，任务结束统一清理
    tmp_dir = tempfile.mkdtemp(prefix='multifile_task_', dir=TMP_ROOT)
    _pm_attach_meta(task_id, {'_tmp_dir': tmp_dir})

    # 兼容入口：仍支持多文件上传，但内部与主入口共用同一任务提交链路。
    saved_paths = _collect_and_save_rgb_uploads(files, tmp_dir)

    # 3) 校验是否集齐 RGB 三要素
    if not all(k in saved_paths for k in ['red', 'green', 'blue']):
        msg = "缺失必要的波段文件，请确保上传的文件名包含 _Red.tif, _Green.tif, _Blue.tif。"
        pm.fail(task_id, msg)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return JSONResponse({'code': 400, 'msg': msg, 'data': {'task_id': task_id}})

    # 4) 合并结果同样落在 tmp_dir
    merged_filename = f"merged_rgb_{task_id}.tif"
    merged_path = os.path.join(tmp_dir, merged_filename)

    try:
        _validate_rgb_band_triplet(saved_paths['red'], saved_paths['green'], saved_paths['blue'])
        stack_rgb_bands(saved_paths['red'], saved_paths['green'], saved_paths['blue'], merged_path)
    except Exception as e:
        pm.fail(task_id, f"波段合并失败: {e}")
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return JSONResponse({'code': 500, 'msg': f'合并失败: {e}', 'data': {'task_id': task_id}})

    # 5. 组装参数并投递给现有的后台任务（统一走 payload 解析，保证参数一致）
    params = _parse_prescription_payload({
        'fertilizer_type': fertilizer_type,
        'nitrogen_percent': nitrogen_percent,
        'levels': levels,
        'classification_mode': classification_mode,
        'Ns': Ns,
        'DAT': DAT,
        'x_mode': x_mode,
        'pnc_scale': pnc_scale,
        'veg_index_mode': veg_index_mode,
        'crop_variety': crop_variety,
        'actual_area_mu': actual_area_mu,
        'dose_control_mode': dose_control_mode,
        'min_rate_kg_per_mu': min_rate_kg_per_mu,
        'max_rate_kg_per_mu': max_rate_kg_per_mu,
        # 在多文件合并入口默认跳过分级以提速/保持前端一致
        'skip_classification': '1',
    })

    _submit_prescription_job(task_id=task_id, tif_path=merged_path, params=params, tmp_dir=tmp_dir)

    return JSONResponse({
        'code': 200,
        'task_id': task_id,
        'data': {'task_id': task_id},
        'msg': '多波段文件已写入临时目录并合并，正在后台分析...'
    })


@app.exception_handler(Exception)
async def _handle_all_exceptions(request: Request, exc: Exception):
    code, message, status_code = _map_exception(exc)
    return _err(code, message, status_code)


@app.get('/')
async def index_page():
    if not os.path.exists(INDEX_HTML_PATH):
        raise AppError(ErrorCode.NOT_FOUND, '首页文件不存在。', 404)
    return FileResponse(INDEX_HTML_PATH, media_type='text/html; charset=utf-8')


@app.get('/shared/fertilizer-result-card.js', include_in_schema=False)
async def shared_fertilizer_result_card():
    path = os.path.join(os.path.dirname(BASE_DIR), 'algorithm_runtime', 'web', 'fertilizer_result_card.js')
    return FileResponse(path, media_type='application/javascript; charset=utf-8')


@app.get('/favicon.ico')
async def favicon():
    return Response(status_code=204)


@app.get(
    '/health',
    tags=['MVP核心接口'],
    summary='服务健康检查',
    description='用于探活和状态码检查，不参与处方业务主链路。',
    responses={200: {'description': '服务可用'}},
)
async def health():
    return _ok({'ok': True}, '服务运行正常')


@app.get(
    '/api/health',
    tags=['MVP核心接口'],
    summary='服务健康检查（标准路径）',
    description='统一路径健康检查，与其他算法服务保持一致。',
)
async def api_health():
    data = with_tool_health({"ok": True}, "rgb_fertilization", __file__, ready=True, resource_ready=True)
    return JSONResponse(status_code=200, content={"code": 200, "data": data, "msg": "服务正常"})


_ALGO_VERSION_INFO_RGB = {
    "id": "rgb_fertilizer",
    "name": "RGB 影像施肥处方算法",
    "version": "0.1.0",
    "build": "2026-05-24",
    "updated_at": "2026-05-24T00:00:00",
}

_ALGO_MANIFEST_RGB = {
    "id": "rgb_fertilizer",
    "name": "RGB 影像施肥处方算法",
    "version": "0.1.0",
    "algorithm_key": "rgb_fertilization",
    "contract_version": "fertilizer-dose-control/1.0",
    "machine_rate_unit": "kg/mu",
    "rate_semantics": "fertilizer_product",
    "dose_control_modes": ["AUTO", "USER_RANGE"],
    "service_type": "rgb_fertilizer",
    "capabilities": ["prescription_map", "thematic_figure", "async_task"],
    "input_mode": "multipart",
    "health_path": "/api/health",
    "docs_path": "/docs",
    "start_endpoint": "POST /api/start-prescription",
    "progress_endpoint": "GET /api/progress/{task_id}",
    "result_endpoints": ["GET /api/download-zip/{task_basename}"],
    "download_endpoints": [
        "GET /api/download-zip/{task_basename}",
        "GET /api/download-pack/{group}/{task_basename}",
    ],
    "output_files": ["fertilizer_rgb.tif", "metadata.json", "result_metadata.json"],
    "auth": {"type": "api_key", "header": "X-API-Key", "required": False},
    "safety_notes": ["不直接写中心数据库", "任务状态存储于进程内存"],
}


def _rgb_result_provenance(parameters: dict[str, Any]) -> dict[str, Any]:
    manifest = with_tool_manifest(_ALGO_MANIFEST_RGB, "rgb_fertilization", __file__)
    return {
        "algorithm_commit": manifest.get("algorithm_commit"),
        "manifest_contract_sha256": manifest.get("manifest_contract_sha256"),
        "parameter_hash": stable_manifest_sha256(dict(parameters)),
    }


@app.get('/api/version', tags=['MVP核心接口'], summary='服务版本信息')
async def api_version_rgb():
    return JSONResponse(status_code=200, content={"code": 200, "data": with_tool_version(_ALGO_VERSION_INFO_RGB, "rgb_fertilization", __file__), "msg": "ok"})


@app.get('/api/manifest', tags=['MVP核心接口'], summary='服务能力清单')
async def api_manifest_rgb():
    return JSONResponse(status_code=200, content={"code": 200, "data": with_tool_manifest(_ALGO_MANIFEST_RGB, "rgb_fertilization", __file__), "msg": "ok"})


@app.get('/routes')
async def list_routes():
    # noinspection PyUnresolvedReferences
    return _ok({
        'routes': [
            {
                'path': getattr(r, 'path', ''),
                'name': getattr(r, 'name', ''),
                'methods': sorted(list(getattr(r, 'methods', []) or [])),
            }
            for r in app.router.routes
        ]
    })


@app.get('/.well-known/appspecific/com.chrome.devtools.json')
async def chrome_devtools_probe():
    # Chrome DevTools occasionally probes this; return 204 to avoid noisy 404 logs.
    return Response(status_code=204)


def _run_prescription_task(*, task_id: str, tif_path: str, params: dict[str, Any], tmp_dir: str | None = None):
    staging_root = os.path.join(DEFAULT_OUTPUT_ROOT, '.staging', task_id)
    final_out_dir = ''
    scope = cancellation_scope(lambda: _cancel_marker_exists(tmp_dir))
    scope_entered = False
    try:
        scope.__enter__()
        scope_entered = True
        # Ensure the main process knows where to read progress from.
        if tmp_dir:
            _worker_progress_update(tmp_dir=tmp_dir, task_id=task_id, progress=1, message='任务启动', status='running')

        def cb(pct: int, msg: str, stage: int | None = None):
            raise_if_cancelled(msg)
            # In process mode, report to file; main process will sync on polling.
            if tmp_dir:
                _worker_progress_update(tmp_dir=tmp_dir, task_id=task_id, progress=pct, message=msg, status='running', stage=stage)

        result = generate_prescription(
            tif_path,
            output_root=staging_root,
            fertilizer_type=params.get('fertilizer_type', 'urea'),
            nitrogen_percent=params.get('nitrogen_percent'),
            levels=int(params.get('levels', 3)),
            level_rates=params.get('level_rates'),
            classification_mode=params.get('classification_mode', 'kmeans'),
            Ns=float(params.get('Ns', 100.0)),
            DAT=int(params.get('DAT', 30)),
            actual_area_mu=params.get('actual_area_mu'),
            global_min=params.get('global_min'),
            global_max=params.get('global_max'),
            generate_level_raster=bool(params.get('generate_level_raster', False)),
            level_ranges=params.get('level_ranges'),
            skip_classification=bool(params.get('skip_classification', False)),
            boundary_mode=params.get('boundary_mode'),
            field_boundary_path=params.get('field_boundary_path'),
            x_mode=params.get('x_mode'),
            pnc_scale=params.get('pnc_scale'),
            veg_index_mode=params.get('veg_index_mode'),
            crop_variety=params.get('crop_variety', 'general'),
            dose_control_mode=params.get('dose_control_mode', DOSE_CONTROL_AUTO),
            min_rate_kg_per_mu=params.get('min_rate_kg_per_mu'),
            max_rate_kg_per_mu=params.get('max_rate_kg_per_mu'),
            progress_callback=cb,
        )
        raise_if_cancelled('验证输出')
        staging_output = str(result.get('output_dir') or '') if isinstance(result, dict) else ''
        if not staging_output or not os.path.isdir(staging_output):
            raise RuntimeError('[OUTPUT_DIR_MISSING] RGB staging output directory is unavailable')
        # ``generate_prescription`` owns a task-scoped analysis.log handler.
        # It must be closed before a Windows directory rename can succeed.
        close_output_file_handlers(staging_output)
        result, promotion = promote_rgb_result_directory(
            staging_output,
            DEFAULT_OUTPUT_ROOT,
            task_id,
            result,
            provenance=_rgb_result_provenance(params),
        )
        final_out_dir = str(promotion.destination)
        try:
            safe_remove_task_path(staging_root, allowed_root=DEFAULT_OUTPUT_ROOT)
        except (OSError, ValueError):
            pass
        raise_if_cancelled('发布结果')

        if tmp_dir:
            # Persist final status for the parent to pick up (but rely on return for result).
            _worker_progress_update(
                tmp_dir=tmp_dir,
                task_id=task_id,
                progress=100,
                message='生成完成',
                status='success',
                result=result,
            )

        # 【重要】必须 return 结果，让主进程跨进程获取！
        return result

    except TaskCancelled as e:
        for candidate in (final_out_dir, staging_root):
            try:
                safe_remove_task_path(candidate, allowed_root=DEFAULT_OUTPUT_ROOT)
            except (OSError, ValueError):
                pass
        if tmp_dir:
            _worker_progress_update(
                tmp_dir=tmp_dir,
                task_id=task_id,
                status='cancelled',
                message=str(e),
            )
        return None
    except ResultPromotionError as e:
        if tmp_dir:
            _worker_progress_update(
                tmp_dir=tmp_dir,
                task_id=task_id,
                status='error',
                message=str(e),
                error=str(e),
                error_code=e.code,
            )
        raise
    except Exception as e:
        if tmp_dir:
            _worker_progress_update(tmp_dir=tmp_dir, task_id=task_id, status='error', error=str(e), message=str(e))
        # 【重要】必须向外抛出异常，让主进程捕获！
        raise
    finally:
        if scope_entered:
            scope.__exit__(None, None, None)


def _run_thematic_task(*, task_id: str, tif_path: str, tmp_dir: str | None = None):
    """仅生成专题图：复用 generate_prescription 的专题输出链，避免引入新接口依赖。"""
    try:
        if tmp_dir:
            _worker_progress_update(tmp_dir=tmp_dir, task_id=task_id, progress=1, message='任务启动(专题图)', status='running')

        def cb(pct: int, msg: str, stage: int | None = None):
            if tmp_dir:
                _worker_progress_update(tmp_dir=tmp_dir, task_id=task_id, progress=pct, message=msg, status='running', stage=stage)

        # 仅专题图：跑连续模式+跳过分级+不输出高清，以尽量快
        os.environ.setdefault('SMART_TEST_MODE', '0')
        result = generate_prescription(
            tif_path,
            output_root=DEFAULT_OUTPUT_ROOT,
            fertilizer_type='urea',
            nitrogen_percent=None,
            levels=3,
            level_rates=None,
            classification_mode='kmeans',
            Ns=100.0,
            DAT=30,
            global_min=None,
            global_max=None,
            generate_level_raster=False,
            level_ranges=None,
            skip_classification=True,
            progress_callback=cb,
        )
        # 标记任务类型，前端用来区分
        if isinstance(result, dict):
            result['task_type'] = 'thematic_only'

        if tmp_dir:
            _worker_progress_update(
                tmp_dir=tmp_dir,
                task_id=task_id,
                progress=100,
                message='生成完成',
                status='success',
                result=result,
            )

        return result

    except Exception as e:
        if tmp_dir:
            _worker_progress_update(tmp_dir=tmp_dir, task_id=task_id, status='error', error=str(e), message=str(e))
        raise


@app.post(
    '/api/start-prescription',
    tags=['MVP核心接口'],
    summary='启动处方任务（主入口）',
    description='上传影像并创建后台任务，返回 task_id；支持 image 单文件或 files 三波段上传。',
    responses={200: {'description': '任务创建成功'}, 400: {'description': '参数错误'}, 422: {'description': '影像或边界数据无效'}},
)
async def start_prescription(request: Request):
    try:
        form = await request.form()
    except ClientDisconnect:
        return _err(ErrorCode.PARAM_INVALID.value, '上传已取消。', 499)

    _pm_cleanup(3600)
    pm = _pm()
    task_id = pm.create_task()
    _alg_job_registry[task_id] = bypass_create_job(
        algorithm_key="rgb_fertilizer_prescription",
        caller_task_id=task_id,
        input_summary={"mode": "single_upload"},
    )
    pm.update(task_id, progress=1, message='接收文件')

    tmp_dir = tempfile.mkdtemp(prefix='upload_task_', dir=TMP_ROOT)

    tif_path = None
    used_rgb_triplet = False
    image_upload = form.get('image')
    if image_upload is not None and getattr(image_upload, 'filename', None):
        filename = _sanitize_upload_filename(getattr(image_upload, 'filename', ''), 'upload.tif')
        if not filename.lower().endswith(('.tif', '.tiff')):
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return _err(ErrorCode.PARAM_INVALID.value, '仅支持 .tif/.tiff 影像。', 400)
        tif_path = os.path.join(tmp_dir, filename)
        with open(tif_path, 'wb') as f:
            f.write(await image_upload.read())
    else:
        rgb_files = [f for f in form.getlist('files') if getattr(f, 'filename', None)] if hasattr(form, 'getlist') else []
        if rgb_files:
            used_rgb_triplet = True
            saved_paths = _collect_and_save_rgb_uploads(rgb_files, tmp_dir)
            if not all(k in saved_paths for k in ['red', 'green', 'blue']):
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return _err(ErrorCode.PARAM_INVALID.value, '缺失必要的波段文件，请确保上传 _Red/_Green/_Blue。', 400)
            tif_path = os.path.join(tmp_dir, f'merged_rgb_{task_id}.tif')
            try:
                _validate_rgb_band_triplet(saved_paths['red'], saved_paths['green'], saved_paths['blue'])
                stack_rgb_bands(saved_paths['red'], saved_paths['green'], saved_paths['blue'], tif_path)
            except Exception as e:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return _err(ErrorCode.IMAGE_DATA_INVALID.value, f'波段合并失败: {e}', 422)
        else:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return _err(ErrorCode.PARAM_INVALID.value, '缺少影像文件，请上传 image 或 files。', 400)

    boundary_upload = form.get('boundary_file')
    if boundary_upload is not None and getattr(boundary_upload, 'filename', None):
        bname = _sanitize_upload_filename(getattr(boundary_upload, 'filename', ''), 'boundary.zip')
        bpath = os.path.join(tmp_dir, bname)
        with open(bpath, 'wb') as bf:
            bf.write(await boundary_upload.read())
        try:
            shp_path = prepare_boundary_from_upload(bpath, work_dir=os.path.join(tmp_dir, 'boundary'))
            form = dict(form)
            form['boundary_mode'] = 'shp'
            form['field_boundary_path'] = shp_path
        except Exception:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return _err(ErrorCode.IMAGE_DATA_INVALID.value, '边界文件解析失败，请检查上传文件。', 422)

    params = _parse_prescription_payload({k: (form.get(k) if hasattr(form, 'get') else form[k]) for k in form.keys()})
    if used_rgb_triplet and str(form.get('skip_classification', '')).strip() == '':
        # 与原 multifiles 行为对齐：RGB 三文件合并模式默认跳过分级。
        params['skip_classification'] = True

    # Store tmp_dir on task for parent-side polling sync.
    pm.update(task_id, message='任务已创建，准备启动后台进程')
    _pm_attach_meta(task_id, {'_tmp_dir': tmp_dir})

    _submit_prescription_job(task_id=task_id, tif_path=tif_path, params=params, tmp_dir=tmp_dir)

    return JSONResponse({
        'code': 200,
        'task_id': task_id,
        'data': {'task_id': task_id},
        'msg': '任务已创建，正在后台分析影像...'
    })


@app.post('/api/start-thematic', include_in_schema=False)
async def start_thematic(request: Request):
    try:
        form = await request.form()
    except ClientDisconnect:
        return _err(ErrorCode.PARAM_INVALID.value, '上传已取消。', 499)

    if 'image' not in form:
        return _err(ErrorCode.PARAM_INVALID.value, '缺少影像文件，请重新上传。', 400)

    upload = form['image']
    filename = _sanitize_upload_filename(getattr(upload, 'filename', ''), 'upload.tif')
    if not filename.lower().endswith(('.tif', '.tiff')):
        return _err(ErrorCode.PARAM_INVALID.value, '仅支持 .tif/.tiff 影像。', 400)

    _pm_cleanup(3600)
    pm = _pm()
    task_id = pm.create_task()
    _alg_job_registry[task_id] = bypass_create_job(
        algorithm_key="rgb_fertilizer_prescription",
        caller_task_id=task_id,
        input_summary={"mode": "thematic"},
    )
    pm.update(task_id, progress=1, message='接收文件(专题图)')

    tmp_dir = tempfile.mkdtemp(prefix='thematic_', dir=TMP_ROOT)
    tif_path = os.path.join(tmp_dir, filename)
    with open(tif_path, 'wb') as f:
        f.write(await upload.read())

    # 兼容旧逻辑：直接从 form 读取参数
    params = _parse_prescription_payload({k: (form.get(k) if hasattr(form, 'get') else form[k]) for k in form.keys()})

    # Store tmp_dir on task for parent-side polling sync.
    pm.update(task_id, message='任务已创建，准备启动后台进程')
    _pm_attach_meta(task_id, {'_tmp_dir': tmp_dir})

    # 替换原来的 _submit_background_task 调用：增加“生死监控”回调
    future = _submit_background_task(
        _run_thematic_task,
        task_id=task_id,
        tif_path=tif_path,
        tmp_dir=tmp_dir,
    )
    with _task_future_lock:
        _task_future_registry[task_id] = future

    def _on_task_done(fut):
        with _task_future_lock:
            _task_future_registry.pop(task_id, None)
        try:
            fut.result()
        except Exception as e:
            _record_background_task_failure(task_id=task_id, tmp_dir=tmp_dir, error=e, manager=progress_manager)

    try:
        future.add_done_callback(_on_task_done)
    except Exception:
        pass

    return _ok({'task_id': task_id}, '任务已创建，正在后台分析影像...')


@app.get('/download/{filename:path}')
async def download_file(filename: str):
    base = os.getcwd()
    abs_path = os.path.realpath(os.path.join(base, filename))
    if not _is_under_base(abs_path, base):
        raise AppError(ErrorCode.PARAM_INVALID, '下载路径不合法。', 403)
    if not os.path.exists(abs_path) or not os.path.isfile(abs_path):
        raise AppError(ErrorCode.NOT_FOUND, '请求的下载资源不存在', 404)
    return FileResponse(abs_path, filename=os.path.basename(abs_path))


@app.get('/resources/{resource_path:path}')
async def serve_resource_file(resource_path: str):
    resources_base = os.path.realpath(os.path.abspath(RESOURCES_DIR))
    abs_path = os.path.realpath(os.path.join(resources_base, resource_path))
    if not _is_under_base(abs_path, resources_base):
        raise AppError(ErrorCode.PARAM_INVALID, '资源路径不合法。', 403)
    if not os.path.exists(abs_path) or not os.path.isfile(abs_path):
        # 资源文件缺失：直接返回 404 而不抛出异常，避免 uvicorn 在日志中打印大量 traceback
        return Response(status_code=404)
    return FileResponse(abs_path, filename=os.path.basename(abs_path))


# --- ZIP groups ---

def _rgb_first(*names: str) -> list[str]:
    """Return candidate relative paths in priority order (new *_rgb first)."""
    return [n for n in names if n]


def _collect_group_files(out_dir: str, group: str) -> list[str]:
    """Return relative paths (within out_dir) for a named download group."""
    group_u = (group or '').strip().upper()

    # Front-end expects these keys via result.zip_bundles:
    # - prescription_map_bundle (map + tfw/prj + previews)
    # - prescription_bundle (core prescription rasters)
    # - thematic_agb / thematic_pnc / thematic_nni / thematic_cluster
    # - thematic_all / rasters_all / project_all / meta_bundle

    if group_u in ('PRESCRIPTION_MAP', 'PRESCRIPTION_MAP_BUNDLE', 'PRESCRIPTION_MAP_BUNDLE_ZIP'):
        rels: list[str] = []
        rels += _rgb_first('fertilizer_rgb.tif', 'rice_fertilizer_rgb.tif')
        rels += _rgb_first('fertilizer_rgb.tfw', 'rice_fertilizer_rgb.tfw')
        rels += _rgb_first('fertilizer_rgb.prj', 'rice_fertilizer_rgb.prj')
        rels += _rgb_first('rice_prescription_rgb.tif')
        rels += _rgb_first('rice_prescription_rgb.tfw')
        rels += _rgb_first('rice_prescription_rgb.prj')
        rels += _rgb_first('metadata.json')
        return rels

    if group_u in ('PRESCRIPTION', 'PRESCRIPTION_BUNDLE'):
        rels: list[str] = []
        rels += _rgb_first('rice_n_req_rgb.tif')
        rels += _rgb_first('rice_n_req_rgb.tfw')
        rels += _rgb_first('rice_n_req_rgb.prj')
        rels += _rgb_first('fertilizer_rgb.tif', 'rice_fertilizer_rgb.tif')
        rels += _rgb_first('fertilizer_rgb.tfw', 'rice_fertilizer_rgb.tfw')
        rels += _rgb_first('fertilizer_rgb.prj', 'rice_fertilizer_rgb.prj')
        rels += _rgb_first('rice_prescription_rgb.tif')
        rels += _rgb_first('rice_prescription_rgb.tfw')
        rels += _rgb_first('rice_prescription_rgb.prj')
        rels += _rgb_first('rice_prescription_nitrogen_rgb.tif')
        rels += _rgb_first('rice_prescription_nitrogen_rgb.tfw')
        rels += _rgb_first('rice_prescription_nitrogen_rgb.prj')
        rels += _rgb_first('metadata.json')
        return rels

    if group_u in ('FERTILIZER_MAP', 'FERTILIZER_MAP_BUNDLE', 'FERTILIZER_ONLY'):
        rels: list[str] = []
        rels += _rgb_first('fertilizer_rgb.tif', 'rice_fertilizer_rgb.tif')
        rels += _rgb_first('fertilizer_rgb.tfw', 'rice_fertilizer_rgb.tfw')
        rels += _rgb_first('fertilizer_rgb.prj', 'rice_fertilizer_rgb.prj')
        return rels

    if group_u in ('THEMATIC_ALL', 'THEMATIC'):
        rels: list[str] = []
        for root, _dirs, files in os.walk(out_dir):
            for name in files:
                lower = name.lower()
                if lower.endswith(('.png', '.tif', '.tiff', '.pdf')) and 'thematic' in lower:
                    full = os.path.join(root, name)
                    rels.append(os.path.relpath(full, out_dir).replace('\\', '/'))
        return rels

    if group_u in ('PROJECT_ALL', 'ALL'):
        rels: list[str] = []
        for root, _dirs, files in os.walk(out_dir):
            for name in files:
                full = os.path.join(root, name)
                rels.append(os.path.relpath(full, out_dir).replace('\\', '/'))
        return rels

    if group_u in ('RASTERS_ALL', 'HD'):
        rels: list[str] = []
        for root, _dirs, files in os.walk(out_dir):
            for name in files:
                if name.lower().endswith(('.tif', '.tiff', '.pdf')):
                    full = os.path.join(root, name)
                    rels.append(os.path.relpath(full, out_dir).replace('\\', '/'))
        return rels

    if group_u in ('META', 'META_BUNDLE', 'REPORTS'):
        rels: list[str] = []
        rels += _rgb_first('metadata.json')
        rels += _rgb_first('analysis_report_rgb.pdf')
        return rels

    # keep existing groups (AGB/PNC/NNI/CLUSTER) behavior below
    if group_u == 'AGB':
        rels: list[str] = []
        rels += _rgb_first('agb_rgb.tif')
        rels += _rgb_first('agb_rgb.tfw')
        rels += _rgb_first('agb_rgb.prj')
        rels += _rgb_first('agb_vis_rgb.png')
        rels += _rgb_first('agb_thematic_rgb.png')
        rels += _rgb_first('agb_thematic_gq_rgb.png')
        rels += _rgb_first('agb_thematic_rgb.pdf')
        rels += _rgb_first('agb_thematic_gq_rgb.pdf')
        return rels
    if group_u == 'PNC':
        rels: list[str] = []
        rels += _rgb_first('pnc_rgb.tif')
        rels += _rgb_first('pnc_rgb.tfw')
        rels += _rgb_first('pnc_rgb.prj')
        rels += _rgb_first('pnc_vis_rgb.png')
        rels += _rgb_first('pnc_thematic_rgb.png')
        rels += _rgb_first('pnc_thematic_gq_rgb.png')
        rels += _rgb_first('pnc_thematic_rgb.pdf')
        rels += _rgb_first('pnc_thematic_gq_rgb.pdf')
        return rels
    if group_u == 'NNI':
        rels: list[str] = []
        rels += _rgb_first('nni_rgb.tif')
        rels += _rgb_first('nni_rgb.tfw')
        rels += _rgb_first('nni_rgb.prj')
        rels += _rgb_first('nni_vis_rgb.png')
        rels += _rgb_first('nni_thematic_rgb.png')
        rels += _rgb_first('nni_thematic_gq_rgb.png')
        rels += _rgb_first('nni_thematic_rgb.pdf')
        rels += _rgb_first('nni_thematic_gq_rgb.pdf')
        return rels
    if group_u == 'CLUSTER':
        rels: list[str] = []
        rels += _rgb_first('cluster_labels_rgb.tif')
        rels += _rgb_first('cluster_labels_rgb.tfw')
        rels += _rgb_first('cluster_labels_rgb.prj')
        rels += _rgb_first('cluster_vis_rgb.png')
        rels += _rgb_first('cluster_thematic_rgb.png')
        rels += _rgb_first('cluster_thematic_gq_rgb.png')
        rels += _rgb_first('cluster_thematic_rgb.pdf')
        rels += _rgb_first('cluster_thematic_gq_rgb.pdf')
        return rels
    return []


def _existing_rel_files(out_dir: str, rel_files: list[str]) -> list[str]:
    """Filter a rel-file list down to files that actually exist on disk."""
    out_dir_abs = os.path.realpath(os.path.abspath(out_dir))
    ok: list[str] = []
    for rel in rel_files or []:
        if not rel:
            continue
        abs_p = os.path.realpath(os.path.join(out_dir_abs, rel))
        # avoid zip slip / path traverse
        if not _is_under_base(abs_p, out_dir_abs):
            continue
        if os.path.exists(abs_p) and os.path.isfile(abs_p):
            ok.append(rel)
    return ok


def _build_rgb_dji_machine_package(out_dir: str) -> str:
    """Rebuild and validate the only machine package advertised to users."""
    machine_tif = os.path.join(out_dir, 'rice_prescription_rgb_dji.tif')
    zip_path = os.path.join(out_dir, 'prescription_machine.zip')
    if not os.path.isfile(machine_tif):
        raise HTTPException(status_code=409, detail='DJI machine TIFF is missing')
    try:
        build_dji_rx_package(
            machine_tif,
            zip_path,
            package_basename='rice_prescription_rgb',
        )
        validate_dji_rx_package(zip_path)
    except PrescriptionContractError as exc:
        raise HTTPException(
            status_code=409,
            detail=f'DJI machine package contract failed: {exc}',
        ) from exc
    return zip_path


def _is_under_base(abs_path: str, base: str) -> bool:
    ap = os.path.realpath(os.path.abspath(abs_path))
    bb = os.path.realpath(os.path.abspath(base))
    try:
        return os.path.commonpath([ap, bb]) == bb
    except ValueError:
        return False


def _assert_safe_abs_dir(abs_dir: str) -> str:
    if not abs_dir:
        raise HTTPException(status_code=400, detail='abs_dir missing')
    p = os.path.realpath(os.path.abspath(abs_dir))
    if not os.path.isdir(p):
        raise HTTPException(status_code=404, detail='directory not found')
    # Restrict to output root (and any configured allowed bases) to avoid arbitrary file reads.
    allowed_roots = [os.path.realpath(os.path.abspath(DEFAULT_OUTPUT_ROOT))] + [os.path.realpath(os.path.abspath(b)) for b in ALLOWED_BASES]
    if not any(_is_under_base(p, r) for r in allowed_roots):
        raise HTTPException(status_code=403, detail='absolute path not allowed')
    return p


def _safe_task_dir(task_basename: str) -> str:
    name = os.path.basename(os.path.normpath(str(task_basename or '')))
    if not name or name in {'.', '..'}:
        raise HTTPException(status_code=400, detail='invalid task name')
    out_dir = os.path.realpath(os.path.join(DEFAULT_OUTPUT_ROOT, name))
    if not _is_under_base(out_dir, DEFAULT_OUTPUT_ROOT):
        raise HTTPException(status_code=403, detail='task path not allowed')
    if not os.path.isdir(out_dir):
        raise HTTPException(status_code=404, detail='task not found')
    return out_dir


@app.get('/api/download-pack-abs', include_in_schema=False)
async def api_download_pack_abs(abs_dir: str, group: str = 'project_all'):
    """Download a category zip by providing an absolute directory path.

    Example:
      /api/download-pack-abs?abs_dir=E:/.../resources/output/nyygfx_xxx&group=prescription_bundle
    """
    out_dir = _assert_safe_abs_dir(abs_dir)
    if str(group or '').strip().upper() in {'PRESCRIPTION_MACHINE', 'MACHINE', 'RX_MACHINE'}:
        zip_path = _build_rgb_dji_machine_package(out_dir)
        return FileResponse(zip_path, filename='prescription_machine.zip')
    rel_files = _existing_rel_files(out_dir, _collect_group_files(out_dir, group))
    if not rel_files:
        raise HTTPException(status_code=404, detail='group is empty (no existing files to pack)')
    zip_path = os.path.join(out_dir, f'{group.lower()}_bundle.zip')
    build_zip_from_files(out_dir, rel_files, zip_path)
    # sanity check
    if not os.path.exists(zip_path):
        raise HTTPException(status_code=500, detail='zip build failed')
    return FileResponse(zip_path, filename=os.path.basename(zip_path))


@app.get('/api/download-pack/{group}/{task_basename}', include_in_schema=False)
async def api_download_pack(group: str, task_basename: str):
    out_dir = _safe_task_dir(task_basename)
    if not os.path.isdir(out_dir):
        raise HTTPException(status_code=404, detail='task not found')

    if str(group or '').strip().upper() in {'PRESCRIPTION_MACHINE', 'MACHINE', 'RX_MACHINE'}:
        zip_path = _build_rgb_dji_machine_package(out_dir)
        return FileResponse(zip_path, filename='prescription_machine.zip')

    rel_files = _existing_rel_files(out_dir, _collect_group_files(out_dir, group))
    if not rel_files:
        raise HTTPException(status_code=404, detail='group is empty (no existing files to pack)')

    zip_path = os.path.join(out_dir, f'{group.lower()}_bundle.zip')
    build_zip_from_files(out_dir, rel_files, zip_path)
    if not os.path.exists(zip_path):
        raise HTTPException(status_code=500, detail='zip build failed')
    return FileResponse(zip_path, filename=os.path.basename(zip_path))


@app.get(
    '/api/download-zip/{task_basename}',
    tags=['MVP核心接口'],
    summary='下载任务 ZIP 结果包',
    description='根据任务目录名下载整次结果 ZIP。对接方请优先使用进度接口 result.download.download_url。',
    responses={200: {'description': 'ZIP 文件流'}, 404: {'description': '任务目录不存在'}},
)
async def api_download_all_zip(task_basename: str):
    out_dir = _safe_task_dir(task_basename)
    if not os.path.isdir(out_dir):
        raise HTTPException(status_code=404, detail='task not found')

    all_rel: list[str] = []
    for root, _dirs, files in os.walk(out_dir):
        for name in files:
            full = os.path.join(root, name)
            all_rel.append(os.path.relpath(full, out_dir).replace('\\', '/'))

    zip_path = os.path.join(out_dir, 'project_all_bundle.zip')
    build_zip_from_files(out_dir, all_rel, zip_path)
    return FileResponse(zip_path, filename=os.path.basename(zip_path))


@app.get('/api/download-hd-zip/{task_basename}', include_in_schema=False)
async def api_download_hd_zip(task_basename: str):
    out_dir = _safe_task_dir(task_basename)
    if not os.path.isdir(out_dir):
        raise HTTPException(status_code=404, detail='task not found')

    rasters: list[str] = []
    for root, _dirs, files in os.walk(out_dir):
        for name in files:
            if name.lower().endswith(('.tif', '.tiff', '.pdf')):
                full = os.path.join(root, name)
                if ('prescription_tif' in full) or ('thematic' in full) or name.lower().endswith(('.tif', '.tiff', '.pdf')):
                    rasters.append(os.path.relpath(full, out_dir).replace('\\', '/'))

    zip_path = os.path.join(out_dir, 'rasters_all_bundle.zip')
    build_zip_from_files(out_dir, rasters, zip_path)
    return FileResponse(zip_path, filename=os.path.basename(zip_path))


@app.get('/api/fertilizer/plan', include_in_schema=False)
async def api_latest_plan():
    return _ok(read_latest_fertilizer_plan(DEFAULT_OUTPUT_ROOT), '方案获取成功')


@app.get('/api/report/{task_id}', include_in_schema=False)
async def api_generate_report(task_id: str):
    t = progress_manager.get(task_id)
    if not t:
        return _err(ErrorCode.NOT_FOUND.value, '任务不存在。', 404)
    res = t.get('result') or {}
    if not isinstance(res, dict):
        return _err(ErrorCode.PARAM_INVALID.value, '任务结果无效。', 400)

    output_dir = res.get('output_dir')
    if not output_dir:
        return _err(ErrorCode.PARAM_INVALID.value, '任务输出目录缺失。', 400)

    stats = None
    if isinstance(res.get('stats'), dict):
        stats = res.get('stats')

    rep_info = generate_analysis_report(result=res, stats=stats, output_dir=output_dir)
    return _ok(rep_info, '报告获取成功')


@app.post('/api/rgb-diagnosis', include_in_schema=False)
async def api_rgb_diagnosis(payload: dict[str, Any]):
    path = str(payload.get('multi_band_path') or payload.get('path') or '').strip()
    if not path:
        return JSONResponse({
            "code": 400,
            "message": "Error: 缺少影像路径参数",
            "data": {},
        }, status_code=400)

    try:
        path = _assert_safe_tif(path)
    except Exception:
        return JSONResponse({
            "code": 400,
            "message": "Error: 影像文件不存在或格式不正确",
            "data": {},
        }, status_code=400)

    if not _is_path_allowed(path):
        return JSONResponse({
            "code": 400,
            "message": "Error: 路径不在允许范围内",
            "data": {},
        }, status_code=403)

    ns = payload.get('Ns', 100.0)
    dat = payload.get('DAT', 30.0)
    try:
        ns_val = float(ns)
        dat_val = float(dat)
    except Exception:
        return JSONResponse({
            "code": 400,
            "message": "Error: Ns 或 DAT 参数格式错误",
            "data": {},
        }, status_code=400)

    result = generate_prescription_diagnosis(
        multi_band_path=path,
        output_root=DEFAULT_OUTPUT_ROOT,
        Ns=ns_val,
        DAT=dat_val,
        veg_index_mode=str(payload.get('veg_index_mode', 'exg')),
    )
    return JSONResponse(result)


@app.post('/api/pixel-value', include_in_schema=False)
async def api_pixel_value(payload: dict[str, Any]):
    path = str(payload.get('multi_band_path') or payload.get('path') or '').strip()
    task_output_dir = str(payload.get('task_output_dir') or '').strip() or None
    if not path and not task_output_dir:
        return _err(ErrorCode.PARAM_INVALID.value, '缺少影像路径或任务输出目录参数。', 400)
    if path:
        try:
            path = _assert_safe_tif(path)
        except Exception:
            # 前端常传文件名（非绝对路径）。若已有任务输出目录，则退化为仅基于任务产物点查。
            if task_output_dir:
                path = ''
            else:
                return _err(ErrorCode.PARAM_INVALID.value, '影像文件不存在或格式不正确。', 400)
        if path and (not _is_path_allowed(path)):
            if task_output_dir:
                path = ''
            else:
                return _err(ErrorCode.PARAM_INVALID.value, '路径不在允许范围内。', 403)

    try:
        lon = float(payload.get('lon'))
        lat = float(payload.get('lat'))
    except Exception:
        return _err(ErrorCode.PARAM_INVALID.value, 'lon/lat 参数格式错误。', 400)

    task_output_dir = str(payload.get('task_output_dir') or '').strip() or None
    if task_output_dir:
        try:
            task_output_dir = _assert_safe_abs_dir(task_output_dir)
        except HTTPException as exc:
            return _err(ErrorCode.PARAM_INVALID.value, str(exc.detail), int(exc.status_code))

    try:
        out = sample_pixel_values(
            multi_band_path=(path or None),
            lon=lon,
            lat=lat,
            Ns=float(payload.get('Ns', 100.0)),
            DAT=float(payload.get('DAT', 30.0)),
            pnc_scale=float(payload.get('pnc_scale', 10.0)),
            x_mode=str(payload.get('x_mode', 'rb')),
            veg_index_mode=str(payload.get('veg_index_mode', 'exg')),
            crop_variety=str(payload.get('crop_variety', 'general')).strip().lower(),
            task_output_dir=task_output_dir,
        )
        return _ok(out, '像元值读取成功')
    except Exception as e:
        code, message, status_code = _map_exception(e)
        return _err(code, message, status_code)


@app.post('/api/growth-compare', include_in_schema=False)
async def api_growth_compare(payload: dict[str, Any]):
    previous_path = str(payload.get('previous_multi_band_path') or payload.get('previous_path') or '').strip()
    current_path = str(payload.get('current_multi_band_path') or payload.get('current_path') or '').strip()
    if not previous_path or not current_path:
        return _err(ErrorCode.PARAM_INVALID.value, '缺少前后两期影像路径参数。', 400)
    try:
        previous_path = _assert_safe_tif(previous_path)
        current_path = _assert_safe_tif(current_path)
    except Exception:
        return _err(ErrorCode.PARAM_INVALID.value, '双期影像文件不存在或格式不正确。', 400)
    if (not _is_path_allowed(previous_path)) or (not _is_path_allowed(current_path)):
        return _err(ErrorCode.PARAM_INVALID.value, '路径不在允许范围内。', 403)
    try:
        out = compare_growth_periods(
            previous_tif_path=previous_path,
            current_tif_path=current_path,
            output_root=DEFAULT_OUTPUT_ROOT,
            Ns=float(payload.get('Ns', 100.0)),
            DAT=float(payload.get('DAT', 30.0)),
            x_mode=str(payload.get('x_mode', 'rb')),
            pnc_scale=float(payload.get('pnc_scale', 10.0)),
            veg_index_mode=str(payload.get('veg_index_mode', 'exg')),
            crop_variety=str(payload.get('crop_variety', 'general')).strip().lower(),
        )
        return _ok(out, '双期长势对比完成')
    except Exception as e:
        code, message, status_code = _map_exception(e)
        return _err(code, message, status_code)


@app.get(
    '/api/progress/{task_id}',
    tags=['MVP核心接口'],
    summary='查询任务进度与结果',
    description='按 task_id 查询 status/progress/message/stages/result/error，用于轮询任务状态。',
    responses={200: {'description': '查询成功'}, 404: {'description': '任务不存在'}},
)
async def get_progress(task_id: str):
    pm = _pm()
    t = pm.get(task_id)

    if not t:
        # Even if cleanup was requested elsewhere, don't spend cycles here.
        return _err(ErrorCode.NOT_FOUND.value, '任务不存在。', 404)

    # 清理历史任务（对当前 pm 生效）。放在“确认任务存在”之后，避免误删刚访问的任务。
    _pm_cleanup(3600, pm=pm)

    _sync_progress_from_tmp_dir(task_id)
    t = pm.get(task_id)
    if not t:
        return _err(ErrorCode.NOT_FOUND.value, '任务不存在。', 404)

    status = t.get('status', 'running')
    pct = int(t.get('progress', 0) or 0)
    if status == 'done' or pct >= 100:
        msg = '处方生成已完成！'
    elif pct > 0:
        msg = f'处方计算中 ({pct}%)'
    else:
        msg = '处理中...'

    start_t = t.get('start_time')
    elapsed = 0.0
    try:
        if start_t is not None:
            elapsed = max(0.0, round(time.time() - float(start_t), 1))
    except Exception:
        elapsed = 0.0

    resp = {
        'task_id': task_id,
        'progress': t.get('progress', 0),
        'pct': int(t.get('progress', 0) or 0),
        'status': t.get('status', 'running'),
        'normalized_status': (lambda v: 'finished' if v in {'success', 'done', 'finished', 'completed'} else ('error' if v in {'error', 'failed', 'fail'} else ('cancelled' if v in {'cancelled', 'canceled'} else ('queued' if v in {'queued', 'pending', 'waiting'} else 'running'))))(str(t.get('status', 'running')).lower()),
        'message': t.get('message', ''),
        'logs': t.get('logs', []),
        'stages': t.get('stages', []),
        'elapsed_seconds': elapsed,
        'result': _augment_result_for_mvp_download(t.get('result')),
        'error': t.get('error'),
        'error_code': t.get('error_code'),
    }
    return _ok(resp, msg)


@app.post('/api/tasks/{task_id}/cancel', tags=['MVP核心接口'], summary='取消任务')
async def cancel_task(task_id: str):
    pm = _pm()
    task = pm.get(task_id)
    if not task:
        return _err(ErrorCode.NOT_FOUND.value, '任务不存在。', 404)
    outcome = pm.request_cancel(task_id)
    if outcome is None:
        return _err(ErrorCode.NOT_FOUND.value, '任务不存在。', 404)
    if not outcome.get('accepted'):
        return _ok({
            'task_id': task_id,
            'status': outcome.get('status'),
            'cancelled': False,
            'terminal': True,
        }, '任务已结束，状态不会回退')

    task = pm.get(task_id) or task
    result_meta = task.get('result') if isinstance(task.get('result'), dict) else {}
    tmp_dir = task.get('_tmp_dir') or task.get('tmp_dir') or result_meta.get('_tmp_dir') or result_meta.get('tmp_dir')
    if isinstance(tmp_dir, str) and tmp_dir:
        _request_cancel_marker(tmp_dir)

    queued_cancelled = False
    with _task_future_lock:
        future = _task_future_registry.get(task_id)
    if future is not None:
        try:
            queued_cancelled = bool(future.cancel())
        except Exception:
            queued_cancelled = False
    if queued_cancelled:
        pm.mark_cancelled(task_id)
        _alg_job = _alg_job_registry.pop(task_id, None)
        bypass_cancel_job(_alg_job)
        if isinstance(tmp_dir, str):
            shutil.rmtree(tmp_dir, ignore_errors=True)

    current = pm.get(task_id) or {}
    cancelled = str(current.get('status') or '').lower() in {'cancelled', 'canceled'}
    return _ok({
        'task_id': task_id,
        'status': 'CANCELLED' if cancelled else 'RUNNING',
        'cancel_requested': True,
        'cancelled': cancelled,
        'idempotent': bool(outcome.get('idempotent')),
    }, '任务已取消' if cancelled else '取消请求已接收，正在安全停止任务')


if __name__ == '__main__':
    # 兼容 README：python web_app.py 直接启动
    try:
        import socket
        import uvicorn

        logger.info("[启动] FastAPI 服务启动，推荐使用: uvicorn web_app:app --host %s --port %s", DEFAULT_HOST, DEFAULT_PORT)

        def _is_port_free(host: str, port: int) -> bool:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.bind((host, port))
                return True
            except OSError:
                return False

        host = DEFAULT_HOST
        port = int(DEFAULT_PORT)
        if not _is_port_free(host, port):
            # Windows 常见：WinError 10048（端口被占用）。自动找一个可用端口，避免直接退出。
            for cand in range(port + 1, port + 100):
                if _is_port_free(host, cand):
                    logger.warning("[提示] 端口 %s 已被占用，自动切换到可用端口 %s", port, cand)
                    port = cand
                    break

        logger.info("[提示] 浏览器请打开 http://127.0.0.1:%s/ 或 http://localhost:%s/ 进行访问", port, port)
        uvicorn.run('web_app:app', host=host, port=port, reload=False)
    except Exception:
        logger.exception('[启动失败] FastAPI 服务启动异常')
        raise
