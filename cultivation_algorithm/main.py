from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, FastAPI, HTTPException, Request

try:
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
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
from algorithm_runtime.batch_runtime_v1 import BatchRuntimeV1
from algorithm_runtime.runtime_identity import runtime_source_identity
from algorithm_runtime.tool_contract_v1 import ToolContractError, with_tool_health, with_tool_manifest, with_tool_version
from algorithm_runtime.task_cancellation import (
    TaskCancelled,
    atomic_promote_task_directory,
    is_cancel_status,
    is_terminal_status,
    mark_cancelled_state,
    request_cancel_state,
    safe_remove_task_path,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from artifact_paths import find_latest_task_artifact
from external_data import ExternalDataError
from weather_error_safety import sanitize_payload, sanitize_text
from generate_full_plan import build_full_plan
from logging_utils import METRICS, RequestContextLoggingMiddleware, Timer, get_logger, setup_logging
from models import FrontendReport
from pdf_display_contract import build_pdf_display_debug, build_pdf_display_debug_summary, inject_pdf_display_metadata
from report_pdf import generate_pdf_report

try:
    import redis
except ImportError:
    redis = None

setup_logging()
logger = get_logger(__name__)


def ok(data: Any = None, msg: str = "success") -> JSONResponse:
    # 成功：永远 HTTP 200
    return JSONResponse(status_code=200, content=sanitize_payload({"code": 200, "data": data, "msg": msg}))


def err(*, http_status: int, code: str, message: str, detail: List[Any] | None = None) -> JSONResponse:
    # 失败：HTTP 状态码反映协议语义；body.code 放业务码
    body: dict[str, Any] = {"code": code, "message": message}
    if detail is not None:
        body["detail"] = detail
    return JSONResponse(status_code=http_status, content=sanitize_payload(body))


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------
# 核心优化：强制使用 Redis 接管任务状态 (支持多进程 Workers)
# ---------------------------------------------------------
_TASK_REDIS_PREFIX = os.getenv("TASK_REDIS_PREFIX", "rice_task").strip() or "rice_task"
_TASK_REDIS_TTL_SECONDS = max(60, int(os.getenv("TASK_REDIS_TTL_SECONDS", "86400")))
_TASK_TERMINAL_STATUSES: set[str] = {"SUCCESS", "FAILED", "CANCELLED"}
_BATCH_REDIS_PREFIX = os.getenv("BATCH_REDIS_PREFIX", "rice_cultivation_batch").strip() or "rice_cultivation_batch"

redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0").strip()
redis_client = None

# ✅ 新增：本地内存缓存，用于在 Redis 连接失败时降级
_local_task_store: dict[str, dict] = {}
_local_task_lock = threading.Lock()
_local_batch_store: dict[str, dict] = {}
_local_batch_fingerprints: dict[str, str] = {}

if redis is not None:
    try:
        # 尝试连接 Redis
        r = redis.Redis.from_url(redis_url, decode_responses=True)
        r.ping()
        redis_client = r
        logger.info("Redis connected; task state stored in Redis.")
    except Exception as e:
        logger.warning(
            "Redis connection failed (%s). Falling back to local in-memory task store (single-process only).",
            e,
        )
        redis_client = None
else:
    logger.warning(
        "Redis package not installed. Set ALLOW_LOCAL_TASK_STORE=1 for local dev or install redis.")
    redis_client = None


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value)
    except Exception:
        return None


def _artifact_end_time_from_task(task: dict[str, Any]) -> datetime | None:
    result = task.get("result")
    if not isinstance(result, dict):
        return None
    candidates: list[Path] = []
    for key in ("meta_path", "pdf_path"):
        raw_path = result.get(key)
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        try:
            p = Path(raw_path)
            if p.exists():
                candidates.append(p)
        except Exception:
            continue
    if not candidates:
        return None
    try:
        latest_mtime = max(p.stat().st_mtime for p in candidates)
        return datetime.fromtimestamp(latest_mtime)
    except Exception:
        return None


def _resolve_task_end_time(task: dict[str, Any]) -> datetime | None:
    end_dt = _parse_iso_datetime(task.get("end_time"))
    if end_dt is not None:
        return end_dt
    status = str(task.get("status") or "").upper()
    if status in _TASK_TERMINAL_STATUSES:
        return _artifact_end_time_from_task(task)
    return None


def _compute_elapsed_seconds(task: dict[str, Any]) -> float | None:
    start_dt = _parse_iso_datetime(task.get("start_time"))
    if start_dt is None:
        return None
    end_dt = _resolve_task_end_time(task)
    if end_dt is None:
        end_dt = datetime.now()
    elapsed = (end_dt - start_dt).total_seconds()
    return round(max(0.0, elapsed), 1)


def _public_progress_result(result: Any) -> dict[str, Any] | None:
    """Expose only stable public result fields for external callers."""
    if not isinstance(result, dict):
        return None

    public: dict[str, Any] = {}
    for key in ("report_id", "pdf_download_url", "json_result_url"):
        val = result.get(key)
        if isinstance(val, str) and val.strip():
            public[key] = val

    return public or None


def _task_key(task_id: str) -> str:
    return f"{_TASK_REDIS_PREFIX}:{task_id}"


def _task_lock_key(task_id: str) -> str:
    return f"lock:{_TASK_REDIS_PREFIX}:{task_id}"


def _batch_key(batch_id: str) -> str:
    return f"{_BATCH_REDIS_PREFIX}:{batch_id}"


def _batch_fingerprint_key(fingerprint: str) -> str:
    return f"{_BATCH_REDIS_PREFIX}:fingerprint:{fingerprint}"


def _batch_get(batch_id: str) -> dict | None:
    if redis_client:
        try:
            raw = redis_client.get(_batch_key(batch_id))
            return json.loads(raw) if raw else None
        except Exception:
            logger.exception("读取 batch 状态失败 batch_id=%s", batch_id)
            return None
    with _local_task_lock:
        value = _local_batch_store.get(batch_id)
        return json.loads(json.dumps(value, ensure_ascii=False)) if value else None


def _batch_set(batch_id: str, record: dict) -> None:
    payload = json.dumps(record, ensure_ascii=False, default=str)
    if redis_client:
        try:
            redis_client.setex(_batch_key(batch_id), _TASK_REDIS_TTL_SECONDS, payload)
        except Exception:
            logger.exception("写入 batch 状态失败 batch_id=%s", batch_id)
        return
    with _local_task_lock:
        _local_batch_store[batch_id] = json.loads(payload)


def _batch_get_fingerprint(fingerprint: str) -> str | None:
    if redis_client:
        try:
            return redis_client.get(_batch_fingerprint_key(fingerprint))
        except Exception:
            logger.exception("读取 batch fingerprint 失败")
            return None
    with _local_task_lock:
        return _local_batch_fingerprints.get(fingerprint)


def _batch_set_fingerprint(fingerprint: str, batch_id: str) -> None:
    if redis_client:
        try:
            redis_client.setex(_batch_fingerprint_key(fingerprint), _TASK_REDIS_TTL_SECONDS, batch_id)
        except Exception:
            logger.exception("写入 batch fingerprint 失败")
        return
    with _local_task_lock:
        _local_batch_fingerprints[fingerprint] = batch_id


def _task_store_available() -> bool:
    if redis_client is not None:
        return True
    return _env_flag("ALLOW_LOCAL_TASK_STORE")


def _raise_if_task_store_unavailable() -> None:
    if not _task_store_available():
        raise HTTPException(status_code=503, detail="Task store unavailable")


def _task_get(task_id: str) -> dict | None:
    """获取任务状态（优先 Redis，降级内存）"""
    if redis_client:
        try:
            data = redis_client.get(_task_key(task_id))
            if not data:
                return None
            return json.loads(data)
        except Exception as e:
            logger.exception(f"从 Redis 读取任务失败 task_id={task_id}: {e}")
            return None
    else:
        # 使用本地内存降级
        with _local_task_lock:
            return _local_task_store.get(task_id)


def _task_set(task_id: str, patch: dict) -> None:
    """更新任务状态（优先 Redis，降级内存）"""
    patch = sanitize_payload(patch)

    def apply_patch(cur: dict) -> dict:
        current_status = cur.get("status")
        next_status = patch.get("status")
        if is_terminal_status(current_status):
            return cur
        if (cur.get("cancel_requested") or is_cancel_status(current_status)) and next_status:
            if str(next_status).strip().lower() not in {"cancelled", "canceled"}:
                mark_cancelled_state(cur)
                return cur
        cur.update(patch)
        return cur

    if redis_client:
        try:
            with redis_client.lock(_task_lock_key(task_id), timeout=10):
                cur_data = redis_client.get(_task_key(task_id))
                cur = json.loads(cur_data) if cur_data else {}
                cur = apply_patch(cur)
                redis_client.setex(
                    _task_key(task_id),
                    _TASK_REDIS_TTL_SECONDS,
                    json.dumps(cur, ensure_ascii=False),
                )
        except Exception as e:
            logger.exception(f"更新 Redis 状态失败 task_id={task_id}: {e}")
    else:
        # 使用本地内存降级
        with _local_task_lock:
            cur = _local_task_store.get(task_id, {})
            cur = apply_patch(cur)
            _local_task_store[task_id] = cur


def _task_request_cancel(task_id: str) -> dict[str, Any] | None:
    if redis_client:
        try:
            with redis_client.lock(_task_lock_key(task_id), timeout=10):
                raw = redis_client.get(_task_key(task_id))
                if not raw:
                    return None
                task = json.loads(raw)
                outcome = request_cancel_state(task)
                redis_client.setex(
                    _task_key(task_id),
                    _TASK_REDIS_TTL_SECONDS,
                    json.dumps(task, ensure_ascii=False),
                )
                return outcome
        except Exception:
            logger.exception("取消任务状态写入失败 task_id=%s", task_id)
            return None
    with _local_task_lock:
        task = _local_task_store.get(task_id)
        if task is None:
            return None
        return request_cancel_state(task)


def _task_cancel_requested(task_id: str) -> bool:
    task = _task_get(task_id)
    return bool(task and (task.get("cancel_requested") or is_cancel_status(task.get("status"))))


def _raise_if_task_cancelled(task_id: str, stage: str) -> None:
    if _task_cancel_requested(task_id):
        raise TaskCancelled(f"任务已取消（停止于：{stage}）")


def _task_mark_cancelled(task_id: str, message: str = "任务已取消") -> None:
    task = _task_get(task_id)
    if not task or (is_terminal_status(task.get("status")) and not is_cancel_status(task.get("status"))):
        return
    cancelled = dict(task)
    mark_cancelled_state(cancelled, message=message)
    _task_set(task_id, cancelled)


def _new_task_id() -> str:
    # 你代码里 report_id 用 uuid4().hex，我们保持一致（方便）
    return uuid.uuid4().hex


# ==========================================
# 定制 OpenAPI 文档的分组与说明
# ==========================================
tags_metadata = [
    {
        "name": "MVP核心接口",
        "description": "第三方标准接入仅需这组接口：启动任务、查询进度、下载结果。",
    }
]

# ✅ Swagger/OpenAPI 只展示 /v1/* 和核心主接口
app = FastAPI(
    title="Rice Cultivation Service — PRO",
    version="0.1.0",
    openapi_tags=tags_metadata,
    docs_url="/docs",
    redoc_url=None,
    openapi_url="/openapi.json",
)

app.add_middleware(RequestContextLoggingMiddleware)

# Mount static asset directories from web/ if they exist
_web_dir = Path(__file__).resolve().parent / "web"
_assets_dir = _web_dir / "assets"
_static_dir = _web_dir / "static"
if _assets_dir.is_dir():
    app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")
if _static_dir.is_dir():
    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")


# -------------------------
# Auth (optional)
# -------------------------

def _parse_keys(raw: str) -> Set[str]:
    keys = set()
    for part in (raw or "").split(","):
        k = part.strip()
        if k:
            keys.add(k)
    return keys


def get_api_keys() -> Set[str]:
    keys = _parse_keys(os.getenv("API_KEYS", ""))
    single = os.getenv("API_KEY", "").strip()
    if single:
        keys.add(single)
    return keys


def is_auth_enabled() -> bool:
    if os.getenv("ENABLE_AUTH", "0").strip() not in ("1", "true", "True", "yes", "YES"):
        return False
    return bool(get_api_keys())


def get_client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def should_skip_auth(request: Request) -> bool:
    raw = os.getenv(
        "AUTH_EXEMPT_PATHS",
        "/v1/health,/v1/metrics,/docs,/openapi.json,/redoc,/v1/openapi.json",
    )
    exempt = {p.strip() for p in raw.split(",") if p.strip()}
    path = request.url.path
    if path in exempt:
        return True
    if any(path.startswith(p.rstrip("/") + "/") for p in exempt if p not in ("/", "")):
        return True
    return False


def require_api_key(request: Request) -> Optional[str]:
    if not is_auth_enabled():
        return None
    if should_skip_auth(request):
        return None

    key = request.headers.get("x-api-key")
    if not key:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            key = auth.split(" ", 1)[1].strip()

    if not key:
        raise HTTPException(status_code=401, detail="Missing API key")

    allowed = get_api_keys()
    if key not in allowed:
        raise HTTPException(status_code=403, detail="Invalid API key")

    return key


# -------------------------
# Rate limit (optional)
# -------------------------

@dataclass
class _SlidingWindow:
    window_seconds: int
    limit: int
    hits: Deque[float]

    def allow(self, now: float) -> bool:
        cutoff = now - self.window_seconds
        while self.hits and self.hits[0] <= cutoff:
            self.hits.popleft()
        if len(self.hits) >= self.limit:
            return False
        self.hits.append(now)
        return True


class _InMemoryRateLimiter:
    def __init__(self) -> None:
        self._buckets: Dict[Tuple[str, str], _SlidingWindow] = {}

    def check(self, *, key: str, scope: str, limit: int, window_seconds: int) -> None:
        now = time.time()
        bucket_key = (scope, key)
        b = self._buckets.get(bucket_key)
        if b is None or b.window_seconds != window_seconds or b.limit != limit:
            b = _SlidingWindow(window_seconds=window_seconds, limit=limit, hits=deque())
            self._buckets[bucket_key] = b
        if not b.allow(now):
            raise HTTPException(status_code=429, detail="Rate limit exceeded")


_LIMITER = _InMemoryRateLimiter()


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except Exception:
        return default


def _should_exempt_rate_limit_path(path: str) -> bool:
    raw = os.getenv(
        "RATE_LIMIT_EXEMPT_PATHS",
        "/v1/health,/v1/metrics,/docs,/openapi.json,/redoc,/v1/openapi.json",
    )
    exempt = {p.strip() for p in raw.split(",") if p.strip()}
    if path in exempt:
        return True
    if any(path.startswith(p.rstrip("/") + "/") for p in exempt if p not in ("/", "")):
        return True
    return False


def enforce_rate_limits(request: Request) -> None:
    if os.getenv("ENABLE_RATE_LIMIT", "0").strip() not in ("1", "true", "True", "yes", "YES"):
        return

    path = request.url.path
    if _should_exempt_rate_limit_path(path):
        return

    ip = get_client_ip(request)

    ip_limit = _env_int("RATE_LIMIT_IP_PER_MIN", 60)
    global_limit = _env_int("RATE_LIMIT_GLOBAL_PER_MIN", 600)
    heavy_ip_limit = _env_int("RATE_LIMIT_HEAVY_IP_PER_MIN", 10)

    is_heavy = path.endswith("/full-plan") or "/full-plan/" in path
    limit_for_ip = heavy_ip_limit if is_heavy else ip_limit

    _LIMITER.check(key=ip, scope="ip", limit=limit_for_ip, window_seconds=60)
    _LIMITER.check(key="_global", scope="global", limit=global_limit, window_seconds=60)


@app.exception_handler(HTTPException)
async def sanitized_http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code,
                        content={"detail": sanitize_payload(exc.detail)}, headers=exc.headers)


@app.middleware("http")
async def security_and_rate_limit_middleware(request: Request, call_next):
    try:
        require_api_key(request)
        enforce_rate_limits(request)
        return await call_next(request)
    except HTTPException as e:
        code_map = {
            400: "PARAM_INVALID",
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            429: "RATE_LIMITED",
        }
        biz = code_map.get(e.status_code, "ERROR")
        return err(http_status=e.status_code, code=biz, message=sanitize_text(e.detail),
                   detail=[{"request_id": _get_request_id(request)}])

    except Exception as e:
        logger.exception("Unhandled middleware error: %s", e)
        return err(
            http_status=500,
            code="INTERNAL_ERROR",
            message="Internal Server Error",
            detail=[{"request_id": _get_request_id(request)}], )


def _get_request_id(request: Request) -> str | None:
    try:
        return getattr(getattr(request, "state", None), "request_id", None)
    except Exception:
        return None


def _file_response_no_range(*, request: Request | None, path: str, media_type: str, filename: str) -> FileResponse:
    """构造 PDF 下载响应，并显式禁用 Range。

    tests 要求：accept-ranges == 'none'
    """
    if request is not None and request.headers.get("range"):
        # 真正禁用 Range 请求（DoS 缓解）
        raise HTTPException(status_code=416, detail="Range requests are not supported")

    resp = FileResponse(path=path, media_type=media_type, filename=filename)
    resp.headers["Accept-Ranges"] = "none"
    return resp


def _wrap_build_full_plan(payload: dict) -> dict:
    """统一把 build_full_plan 的业务错误转成 400。

    - ExternalDataError: 400
    - ValueError: 400（严格肥料比例等）
    """
    try:
        # Compatibility: many existing API callers/tests use a minimal payload.
        # Red-line: non-weather defaults are forbidden unless caller explicitly opts in.
        # Do NOT set allow_non_weather_defaults=True by default.
        try:
            if isinstance(payload, dict):
                opts = payload.get('options')
                if not isinstance(opts, dict):
                    opts = {}
                    payload['options'] = opts
                # Keep old key alias support, but never default it to True.
                if 'allowNonWeatherDefaults' in opts and 'allow_non_weather_defaults' not in opts:
                    opts['allow_non_weather_defaults'] = bool(opts.get('allowNonWeatherDefaults'))

                allow_non_weather_defaults = bool(opts.get('allow_non_weather_defaults'))

                if allow_non_weather_defaults:
                    # Legacy API compatibility: some tests/clients omit targetYield.
                    # This is an explicit API-layer fallback (not silent): record it in diagnostics.
                    if payload.get('targetYield') is None and payload.get('target_yield_t_ha') is None:
                        payload['targetYield'] = 900
                        diag = payload.get('diagnostics')
                        if not isinstance(diag, dict):
                            diag = {}
                            payload['diagnostics'] = diag
                        nw = diag.get('non_weather_defaults')
                        if not isinstance(nw, dict):
                            nw = {}
                            diag['non_weather_defaults'] = nw
                        nw['api_injected_targetYield'] = True
                        nw.setdefault('api_injected_targetYield_reason', 'legacy /full-plan compatibility default')

                    # Legacy API compatibility: some tests/clients omit cultivar.gw.
                    if payload.get('cultivar') is None or (
                            isinstance(payload.get('cultivar'), dict) and payload.get('cultivar').get('gw') is None
                    ):
                        cv = payload.get('cultivar') if isinstance(payload.get('cultivar'), dict) else {}
                        cv.setdefault('gw', 25.0)
                        payload['cultivar'] = cv
                        diag = payload.get('diagnostics')
                        if not isinstance(diag, dict):
                            diag = {}
                            payload['diagnostics'] = diag
                        nw = diag.get('non_weather_defaults')
                        if not isinstance(nw, dict):
                            nw = {}
                            diag['non_weather_defaults'] = nw
                        nw['api_injected_cultivar_gw'] = True
                        nw.setdefault('api_injected_cultivar_gw_reason', 'legacy /full-plan compatibility default')

                    # Legacy API compatibility: seed purity / germination / emergence.
                    def _ensure_prob_default(key: str, default_v: float) -> None:
                        if payload.get(key) is None:
                            payload[key] = default_v
                            diag = payload.get('diagnostics')
                            if not isinstance(diag, dict):
                                diag = {}
                                payload['diagnostics'] = diag
                            nw = diag.get('non_weather_defaults')
                            if not isinstance(nw, dict):
                                nw = {}
                                diag['non_weather_defaults'] = nw
                            nw[f'api_injected_{key}'] = True
                            nw.setdefault(f'api_injected_{key}_reason', 'legacy /full-plan compatibility default')

                    _ensure_prob_default('seedPurity', 0.95)
                    _ensure_prob_default('germinationRate', 0.90)
                    _ensure_prob_default('emergenceRate', 0.85)
        except Exception:
            pass

        plan = build_full_plan(payload)

        # Red-line: core failure is a veto.
        try:
            cc = (plan or {}).get('computed_core')
            if isinstance(cc, dict) and cc.get('error'):
                raise HTTPException(status_code=422, detail=str(cc.get('error')))
        except HTTPException:
            raise
        except Exception:
            # unexpected structure -> treat as failure
            raise HTTPException(status_code=422, detail='core calculation failed')

        return plan
    except ExternalDataError as e:
        raise HTTPException(status_code=400, detail=sanitize_text(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=sanitize_text(e))


def _pdf_need_daily_weather(raw: dict) -> bool:
    try:
        sow = (raw or {}).get('actualSowingDate') or (raw or {}).get('sowingDate')
        td = (raw or {}).get('growthDays') or (raw or {}).get('total_days') or (raw or {}).get('totalDays')
        mat = (raw or {}).get('maturityDate')
        if sow and (td or mat):
            return True
    except Exception:
        pass
    try:
        opts = raw.get('options') if isinstance(raw, dict) else None
        strict_weather = bool(
            (opts or {}).get('strict_weather') or (opts or {}).get('strictWeather')) if isinstance(opts, dict) else False
    except Exception:
        strict_weather = False
    return bool(strict_weather)



def _pdf_has_latlon_in_payload(raw: dict) -> bool:
    if not isinstance(raw, dict):
        return False
    try:
        lat = raw.get('latitude') if raw.get('latitude') is not None else raw.get('lat')
        lon = raw.get('longitude') if raw.get('longitude') is not None else raw.get('lon')
        if lat is None or lon is None:
            loc = raw.get('location')
            if isinstance(loc, str) and ',' in loc:
                parts = [p.strip() for p in loc.split(',')]
                if len(parts) >= 2:
                    lat = parts[0]
                    lon = parts[1]
        if lat is None or lon is None:
            return False
        lat_f = float(lat)
        lon_f = float(lon)
        if lat_f == 0.0 and lon_f == 0.0:
            return False
        if not (-90.0 <= lat_f <= 90.0):
            return False
        if not (-180.0 <= lon_f <= 180.0):
            return False
        return True
    except Exception:
        return False



def _inject_payload_into_pdf_plan(plan: dict, raw: dict) -> None:
    if not isinstance(plan, dict) or not isinstance(raw, dict):
        return

    oi = plan.get('original_input')
    if not isinstance(oi, dict):
        oi = {}
        plan['original_input'] = oi
    for k, v in (raw or {}).items():
        if k not in oi:
            oi[k] = v

    summary = plan.get('summary')
    if not isinstance(summary, dict):
        summary = {}
        plan['summary'] = summary
    if summary.get('目标产量_kg每亩') is None and raw.get('targetYield') is not None:
        summary['目标产量_kg每亩'] = raw.get('targetYield')
    if (summary.get('栽培品种') is None or (
            isinstance(summary.get('栽培品种'), str) and summary.get('栽培品种').strip() == '')) and raw.get('plantingVariety') is not None:
        summary['栽培品种'] = raw.get('plantingVariety')
    if (summary.get('播种期') is None or (
            isinstance(summary.get('播种期'), str) and summary.get('播种期').strip() == '')) and raw.get('actualSowingDate') is not None:
        summary['播种期'] = raw.get('actualSowingDate')

    tables = plan.get('tables')
    if not isinstance(tables, dict):
        tables = {}
        plan['tables'] = tables

    base = tables.get('基准信息')
    if not isinstance(base, dict):
        base = {}
        tables['基准信息'] = base
    if not base.get('地点') and raw.get('location'):
        base['地点'] = raw.get('location')
    lat = raw.get('latitude') if raw.get('latitude') is not None else raw.get('lat')
    lon = raw.get('longitude') if raw.get('longitude') is not None else raw.get('lon')
    if base.get('纬度') is None and lat is not None:
        base['纬度'] = lat
    if base.get('经度') is None and lon is not None:
        base['经度'] = lon

    sow = tables.get('播种信息')
    if not isinstance(sow, dict):
        sow = {}
        tables['播种信息'] = sow
    if not sow.get('品种名称') and summary.get('栽培品种'):
        sow['品种名称'] = summary.get('栽培品种')
    if not sow.get('播种期') and summary.get('播种期'):
        sow['播种期'] = summary.get('播种期')

    tables['基准信息'] = base
    tables['播种信息'] = sow
    plan['tables'] = tables



def _resolve_pdf_plan_input(payload: dict, *, allow_build_when_missing: bool) -> tuple[dict, dict]:
    plan = payload.get("plan") or payload.get("plan_json")
    raw_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else payload
    raw_payload = raw_payload if isinstance(raw_payload, dict) else {}

    if plan is None:
        if not allow_build_when_missing:
            raise HTTPException(status_code=422, detail='缺少 plan：/pdf2 不允许重算，请传入 plan')
        try:
            plan = _wrap_build_full_plan(raw_payload)
        except HTTPException as e:
            if e.status_code == 400:
                det = sanitize_text(e.detail)
                if 'WEATHER_ERROR' in det or 'latitude/longitude' in det or '经纬度' in det:
                    raise HTTPException(status_code=422, detail=det)
                raise
            raise

    _inject_payload_into_pdf_plan(plan, raw_payload)

    if _pdf_need_daily_weather(raw_payload):
        if not _pdf_has_latlon_in_payload(raw_payload):
            raise HTTPException(status_code=422,
                                detail='缺少 latitude/longitude（或 location="lat,lon"），无法获取逐日天气，禁止导出 PDF')

    return plan, raw_payload


def _inject_pdf_display_metadata(plan: dict, payload: dict) -> None:
    inject_pdf_display_metadata(plan, payload)


def _prepare_pdf_plan(plan: dict, raw_payload: dict) -> None:
    _inject_pdf_display_metadata(plan, raw_payload)
    from plan_normalization import normalize_for_pdf, normalize_for_pdf_strict
    normalize_for_pdf(plan)
    normalize_for_pdf_strict(plan, payload=raw_payload)
    if isinstance(plan, dict):
        debug = build_pdf_display_debug(plan)
        plan['pdf_display_debug'] = debug
        plan['pdf_display_debug_summary'] = build_pdf_display_debug_summary(debug)


# -------------------------
# v1 router (出现在文档里)
# -------------------------

v1 = APIRouter(prefix="/v1")


@v1.get("/health", tags=["MVP核心接口"], summary="服务状态检查")
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def index(request: Request):
    web_dir = Path(__file__).resolve().parent / "web"
    index_html = web_dir / "index.html"
    if not index_html.exists():
        raise HTTPException(status_code=500, detail="web/index.html not found")
    html = index_html.read_text(encoding="utf-8")
    # Inject API base URL so the frontend JS can reach the correct backend origin
    api_base_url = str(request.base_url).rstrip("/")
    config_script = (
        "<script>window.__API_BASE_URL__ = "
        + json.dumps(api_base_url, ensure_ascii=False)
        + ";</script>"
    )
    html = html.replace("</head>", f"    {config_script}\n</head>", 1)
    return HTMLResponse(content=html)


@app.get("/api/health", tags=["MVP核心接口"], summary="服务健康检查")
def api_health():
    data = with_tool_health({"ok": True}, "cultivation", __file__, ready=True)
    return JSONResponse(status_code=200, content={"code": 200, "data": data, "msg": "服务正常"})


_ALGO_VERSION_INFO = {
    "id": "cultivation_algorithm",
    "name": "水稻栽培方案算法",
    "version": "0.1.0",
    "build": "2026-05-24",
    "updated_at": "2026-05-24T00:00:00",
}

_ALGO_MANIFEST = {
    "id": "cultivation_algorithm",
    "name": "水稻栽培方案算法",
    "version": "0.1.0",
    "algorithm_key": "cultivation",
    "contract_version": "cultivation-service/1.0",
    "machine_rate_unit": "NOT_APPLICABLE",
    "dose_control_modes": [],
    "service_type": "cultivation",
    "capabilities": ["full_plan", "pdf_report", "async_task", "single_task", "cancel", "batch"],
    "input_mode": "json",
    "health_path": "/api/health",
    "docs_path": "/docs",
    "start_endpoint": "POST /api/full-plan/pdf/save",
    "progress_endpoint": "GET /api/progress/{task_id}",
    "result_endpoints": ["GET /api/download/json/{report_id}"],
    "download_endpoints": ["GET /api/download/pdf/{report_id}", "GET /api/download/json/{report_id}"],
    "batch_endpoints": [
        "POST /api/v1/tools/cultivation/batches",
        "GET /api/v1/batches/{batch_id}",
        "GET /api/v1/batches/{batch_id}/result",
        "POST /api/v1/batches/{batch_id}/cancel",
    ],
    "output_files": ["result_plan.pdf", "result.json", "result_metadata.json"],
    "auth": {"type": "api_key", "header": "X-API-Key", "required": False},
    "safety_notes": ["不直接写中心数据库", "任务状态存储于 Redis 或本地内存"],
}


@app.get("/api/version", tags=["MVP核心接口"], summary="服务版本信息")
def api_version():
    return JSONResponse(status_code=200, content={"code": 200, "data": with_tool_version(_ALGO_VERSION_INFO, "cultivation", __file__), "msg": "ok"})


@app.get("/api/manifest", tags=["MVP核心接口"], summary="服务能力清单")
def api_manifest():
    return JSONResponse(status_code=200, content={"code": 200, "data": with_tool_manifest(_ALGO_MANIFEST, "cultivation", __file__), "msg": "ok"})


@v1.post("/calculate")
def calculate_v1(payload: dict):
    """保持与旧版本一致的 /v1/calculate（OpenAPI 测试依赖该路径存在）。"""
    from models import InputModel
    from calculations import calculate_all

    try:
        input_model = InputModel(**(payload or {}))
        result = calculate_all(input_model)
        return result.model_dump()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=sanitize_text(e))
    except Exception as e:
        logger.exception("calculate_v1 failed: %s", e)
        raise HTTPException(status_code=500, detail="内部计算错误")


@v1.post(
    "/full-plan",
    summary="联调接口：同步获取完整方案 JSON（非 PDF 主业务链路）",
    description="用于联调、预览和二次处理；正式业务生成报告请走 /api/full-plan/pdf/save + /api/progress/{task_id}。",
)
def full_plan_v1(payload: dict):
    t = Timer()
    try:
        return _wrap_build_full_plan(payload)
    finally:
        try:
            logger.info("timing v1_full_plan_ms=%.2f", t.ms())
        except Exception:
            pass


@v1.post("/frontend-report", response_model=FrontendReport)
def frontend_report_v1(payload: dict):
    t = Timer()
    try:
        from models import InputModel
        from calculations import prepare_db_record_with_results

        input_model = InputModel(**(payload or {}))
        rec = prepare_db_record_with_results(input_model)
        fr = (rec or {}).get("computed", {}).get("frontend_report")
        if not fr:
            raise HTTPException(status_code=500, detail="frontend_report build failed")
        return fr
    except ValueError as e:
        raise HTTPException(status_code=400, detail=sanitize_text(e))
    finally:
        try:
            logger.info("timing v1_frontend_report_ms=%.2f", t.ms())
        except Exception:
            pass


@v1.post("/full-plan/pdf")
def full_plan_pdf_v1(payload: dict, request: Request):
    """PDF: accept either raw payload (build plan) or client-provided plan_json.

    Red line:
      - do NOT recompute when plan_json provided
      - do payload -> plan injection only (fill missing)
      - keep normalize_for_pdf(plan) -> normalize_for_pdf_strict(plan) -> render
    """
    t = Timer()
    try:
        plan, raw_payload = _resolve_pdf_plan_input(payload if isinstance(payload, dict) else {}, allow_build_when_missing=True)

        from plan_normalization import normalize_for_pdf, normalize_for_pdf_strict

        try:
            normalize_for_pdf(plan)
            normalize_for_pdf_strict(plan, payload=raw_payload)
        except Exception as e:
            raise HTTPException(status_code=422, detail=sanitize_text(e))

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            pdf_path = Path(f.name)

        generate_pdf_report(plan, pdf_path, strict=False)
        return _file_response_no_range(
            request=request,
            path=str(pdf_path),
            filename=f"rice_plan_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf",
            media_type="application/pdf",
        )
    except ExternalDataError as e:
        # strict PDF 路径：缺经纬度/天气等视为 422（而不是 400），满足测试约定
        raise HTTPException(status_code=422, detail=sanitize_text(e))
    finally:
        try:
            logger.info("timing v1_full_plan_pdf_ms=%.2f", t.ms())
        except Exception:
            pass


@v1.post("/full-plan/pdf2")
def full_plan_pdf2_v1(payload: dict, request: Request):
    """PDF2：前端直传 plan（不重算），并对 plan 做严格归一化。"""
    t = Timer()
    try:
        plan, raw_payload = _resolve_pdf_plan_input(payload if isinstance(payload, dict) else {}, allow_build_when_missing=False)

        from plan_normalization import normalize_for_pdf, normalize_for_pdf_strict

        try:
            normalize_for_pdf(plan)
            normalize_for_pdf_strict(plan, payload=raw_payload)
        except Exception as e:
            raise HTTPException(status_code=422, detail=sanitize_text(e))

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            pdf_path = Path(f.name)

        generate_pdf_report(plan, pdf_path, strict=False)
        return _file_response_no_range(
            request=request,
            path=str(pdf_path),
            filename=f"rice_plan_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf",
            media_type="application/pdf",
        )
    finally:
        try:
            logger.info("timing v1_full_plan_pdf2_ms=%.2f", t.ms())
        except Exception:
            pass


@v1.post("/full-plan/pdf/save")
def full_plan_pdf_save_v1(payload: dict):
    t = Timer()
    try:
        plan, raw_payload = _resolve_pdf_plan_input(payload if isinstance(payload, dict) else {}, allow_build_when_missing=True)

        try:
            _prepare_pdf_plan(plan, raw_payload)
        except Exception as e:
            raise HTTPException(status_code=422, detail=sanitize_text(e))

        base = Path(__file__).resolve().parent
        out_dir = base / "resources" / "output"
        out_dir.mkdir(parents=True, exist_ok=True)

        report_id = uuid.uuid4().hex
        report_dir = out_dir / report_id
        report_dir.mkdir(parents=True, exist_ok=True)

        pdf_path = report_dir / "result_plan.pdf"
        meta_path = report_dir / "result.json"

        generate_pdf_report(plan, pdf_path)
        meta_path.write_text(json.dumps({"report_id": report_id, "plan": plan}, ensure_ascii=False), encoding="utf-8")

        return {"report_id": report_id, "download_url": f"/v1/reports/{report_id}"}
    except ExternalDataError as e:
        raise HTTPException(status_code=422, detail=sanitize_text(e))
    finally:
        try:
            logger.info("timing v1_full_plan_pdf_save_ms=%.2f", t.ms())
        except Exception:
            pass


@v1.get("/reports")
def list_reports(limit: int = 50):
    base = Path(__file__).resolve().parent
    out_dir = base / "resources" / "output"
    if not out_dir.exists():
        return []

    items = []
    for p in out_dir.iterdir():
        if p.is_dir() and (p / "result_plan.pdf").exists():
            rid = p.name
            items.append({
                "report_id": rid,
                "pdf": f"/api/v1/reports/{rid}",
                "meta": f"/api/v1/reports/{rid}/meta",
                "pdf_compat": f"/api/api/v1/reports/{rid}",
                "meta_compat": f"/api/api/v1/reports/{rid}/meta",
                "pdf_legacy": f"/v1/reports/{rid}",
                "meta_legacy": f"/v1/reports/{rid}/meta",
            })
    items.sort(key=lambda x: (out_dir / x['report_id'] / "result_plan.pdf").stat().st_mtime, reverse=True)
    return items[: max(1, min(limit, 200))]


@v1.get("/reports/{report_id}")
def download_report(report_id: str):
    base = Path(__file__).resolve().parent
    pdf_path = base / "resources" / "output" / report_id / "result_plan.pdf"

    if not pdf_path.exists():
        logger.warning("report pdf not found report_id=%s path=%s", report_id, pdf_path)
        raise HTTPException(status_code=404, detail=f"PDF 文件未找到: {pdf_path}")

    logger.info("report pdf download report_id=%s", report_id)
    download_name = f"prescription_{report_id}.pdf"
    return FileResponse(str(pdf_path), filename=download_name, media_type="application/pdf")


@v1.get("/reports/{report_id}/meta")
def report_meta(report_id: str):
    base = Path(__file__).resolve().parent
    meta_path = base / "resources" / "output" / report_id / "result.json"

    if not meta_path.exists():
        logger.warning("report json not found report_id=%s path=%s", report_id, meta_path)
        raise HTTPException(status_code=404, detail=f"JSON 文件未找到: {meta_path}")

    logger.info("report json read report_id=%s", report_id)
    return JSONResponse(content=json.loads(meta_path.read_text(encoding="utf-8")))


@v1.get("/metrics")
def metrics_snapshot():
    try:
        return METRICS.snapshot()
    except Exception:
        return {"ok": True}


@v1.get("/last-plan-json")
def last_plan_json_v1():
    """返回最近一次生成的方案 JSON（供 /preview 页面使用）。

    逻辑：
    1) 优先读取 output/last_generated_path.txt（由 generate_full_plan.py 写入）
    2) 若不存在则扫描 output/**/rice_plan_result.json 取最新
    """
    base = Path(__file__).resolve().parent
    out_dir = base / "output"
    last_path_file = out_dir / "last_generated_path.txt"

    json_path: Path | None = None

    if last_path_file.exists():
        try:
            json_path = Path(last_path_file.read_text(encoding="utf-8").strip())
        except Exception:
            raise HTTPException(status_code=500, detail="last_generated_path.txt 内容无效")

        if json_path and not json_path.is_absolute():
            json_path = (base / json_path).resolve()

    if json_path is None or not json_path.exists():
        json_path = find_latest_task_artifact(out_dir, "json")
        if json_path is None:
            raise HTTPException(status_code=404,
                                detail="未找到历史方案 JSON（output/**/2_result.json | rice_plan_result.json）")

    if not json_path.exists():
        raise HTTPException(status_code=404, detail=f"JSON 文件不存在: {json_path}")

    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取 JSON 失败: {e}")

    return data


# 同时支持：
# - /api/v1/*：联调/预览接口口径
# - /v1/*：兼容路径（不作为主文档）
app.include_router(v1)  # /v1/* (public compatibility contract)
app.include_router(v1, prefix="/api")  # /api/v1/* (integration)


@app.get("/api/progress/{task_id}", tags=["MVP核心接口"], summary="查询异步任务进度与结果")
def get_progress(task_id: str):
    # 1) 参数校验（你也可以加更严格：长度/hex）
    if not task_id or not isinstance(task_id, str):
        return err(http_status=400, code="PARAM_INVALID", message="task_id is required", detail=[])

    if not _task_store_available():
        return err(
            http_status=503,
            code="REDIS_UNAVAILABLE",
            message="Redis 未连接，任务状态查询暂不可用，请先修复 Redis 后重试",
            detail=[{"task_id": task_id}],
        )

    t = _task_get(task_id)
    if not t:
        return err(http_status=404, code="NOT_FOUND", message="task not found", detail=[{"task_id": task_id}])

    # 稳定对外协议：固定 HTTP 200 + code=200，字段尽量少且长期稳定。
    msg = t.get("message") or "success"
    status = str(t.get("status", "RUNNING") or "RUNNING")
    # normalized_status: 兼容大模型统一调度层（running/finished/error/queued）
    def _normalize_status(s: str) -> str:
        v = s.strip().lower()
        if v in {"success", "done", "finished", "completed"}:
            return "finished"
        if v in {"error", "failed", "fail"}:
            return "error"
        if v in {"cancelled", "canceled"}:
            return "cancelled"
        if v in {"queued", "pending", "waiting"}:
            return "queued"
        return "running"
    normalized_status = _normalize_status(status)
    end_time = _resolve_task_end_time(t)
    public_result = _public_progress_result(t.get("result")) or {}
    progress_val = t.get("progress", 0)
    data = {
        "task_id": task_id,
        "status": status,  # RUNNING / SUCCESS / FAILED (原始值保留)
        "normalized_status": normalized_status,  # running / finished / error (统一字段)
        "progress": progress_val,  # 0~100
        "pct": progress_val,  # 与 progress 相同，兼容统一调度层
        "message": msg,
        "report_id": public_result.get("report_id"),
        "pdf_download_url": public_result.get("pdf_download_url"),
        "json_result_url": public_result.get("json_result_url"),
        "error": t.get("error"),  # 失败时填
        "error_code": t.get("error_code"),
        "start_time": t.get("start_time"),
        "end_time": end_time.isoformat(timespec="seconds") if end_time else None,
        "elapsed_seconds": _compute_elapsed_seconds(t),
    }
    return ok(data=data, msg=msg)


_REQUIRED_BATCH_SOIL = (
    "organic_matter_g_per_kg",
    "total_n_g_per_kg",
)
_REQUIRED_BATCH_SOIL_TEST = (
    "alkali_hydrolyzable_n_mg_per_kg",
    "available_p_mg_per_kg",
    "available_k_mg_per_kg",
)


def _finite_batch_value(value: Any) -> bool:
    try:
        numeric = float(value)
        return numeric == numeric and abs(numeric) != float("inf")
    except (TypeError, ValueError):
        return False


def _cultivation_payload_from_batch_item(item: dict[str, Any]) -> dict[str, Any]:
    """Materialize one explicitly frozen child payload without data inference.

    Sampling points remain in batch provenance.  This primitive already accepts
    explicit externalSoil/soilTest values; it has no canonical IDW contract, so
    batch orchestration must never average/select points on its behalf.
    """
    inputs = item.get("inputs") if isinstance(item.get("inputs"), dict) else {}
    raw_algorithm_input = inputs.get("algorithm_input")
    if not isinstance(raw_algorithm_input, dict):
        raise ValueError("BATCH_ITEM_INVALID: inputs.algorithm_input 必须是已冻结的对象")
    payload = json.loads(json.dumps(raw_algorithm_input, ensure_ascii=False))
    parameters = item.get("parameters") if isinstance(item.get("parameters"), dict) else {}
    legacy_payload = parameters.get("legacy_payload")
    if isinstance(legacy_payload, dict):
        payload.update(json.loads(json.dumps(legacy_payload, ensure_ascii=False)))
    elif parameters:
        payload.update(json.loads(json.dumps(parameters, ensure_ascii=False)))
    soil = payload.get("externalSoil") if isinstance(payload.get("externalSoil"), dict) else None
    soil_test = payload.get("soilTest") if isinstance(payload.get("soilTest"), dict) else None
    missing = []
    if soil is None:
        missing.append("externalSoil")
    else:
        missing.extend(key for key in _REQUIRED_BATCH_SOIL if not _finite_batch_value(soil.get(key)))
    if soil_test is None:
        missing.append("soilTest")
    else:
        missing.extend(key for key in _REQUIRED_BATCH_SOIL_TEST if not _finite_batch_value(soil_test.get(key)))
    if missing:
        raise ValueError(f"BATCH_ITEM_INVALID: 禁止默认土壤值；缺少显式冻结值 {missing}")
    return payload


def _submit_batch_child(item: dict[str, Any]) -> str:
    response = start_pdf_save_task(_cultivation_payload_from_batch_item(item))
    if response.status_code >= 400:
        raise RuntimeError(f"child submit rejected: {response.body.decode('utf-8', errors='replace')}")
    body = json.loads(response.body.decode("utf-8"))
    task_id = ((body.get("data") or {}).get("task_id") if isinstance(body, dict) else None)
    if not task_id:
        raise RuntimeError("child submit response missing task_id")
    return str(task_id)


def _batch_child_progress(task_id: str) -> dict[str, Any] | None:
    return _task_get(task_id)


def _batch_child_result(task_id: str) -> dict[str, Any] | None:
    task = _task_get(task_id) or {}
    result = task.get("result")
    return dict(result) if isinstance(result, dict) else None


def _batch_child_cancel(task_id: str) -> dict[str, Any] | None:
    return _task_request_cancel(task_id)


def _batch_algorithm_commit() -> str:
    return str(runtime_source_identity(__file__).get("source_commit") or "RUNTIME_RESOLVED")


def _cultivation_batch_artifacts(task_id: str, result: dict[str, Any]) -> list[dict[str, Any]]:
    if not result.get("report_id"):
        return []
    return [
        {"artifact_id": f"{task_id}:json", "artifact_type": "REPORT_JSON", "role": "PRIMARY_RESULT", "validity": "VALID", "reference": result.get("json_result_url")},
        {"artifact_id": f"{task_id}:pdf", "artifact_type": "REPORT_PDF", "role": "REPORT", "validity": "VALID", "reference": result.get("pdf_download_url")},
    ]


cultivation_batch_runtime = BatchRuntimeV1(
    get_record=_batch_get,
    set_record=_batch_set,
    get_fingerprint=_batch_get_fingerprint,
    set_fingerprint=_batch_set_fingerprint,
    submit_child=_submit_batch_child,
    get_child=_batch_child_progress,
    get_child_result=_batch_child_result,
    cancel_child=_batch_child_cancel,
    default_artifacts=_cultivation_batch_artifacts,
    algorithm_commit=_batch_algorithm_commit,
)


@app.post("/api/v1/tools/cultivation/batches", tags=["MVP核心接口"], summary="提交逐田块独立栽培批次")
def submit_cultivation_batch(payload: dict):
    try:
        return ok(data=cultivation_batch_runtime.submit(payload), msg="batch 已提交")
    except ToolContractError as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return err(
            http_status=422,
            code=str(detail.get("code") or "BATCH_PREFLIGHT_FAILED"),
            message=str(exc),
            detail=list(detail.get("invalid_items") or [detail]),
        )


@app.get("/api/v1/batches/{batch_id}", tags=["MVP核心接口"], summary="查询栽培批次状态")
def get_cultivation_batch(batch_id: str):
    batch = cultivation_batch_runtime.get(batch_id)
    if batch is None:
        return err(http_status=404, code="NOT_FOUND", message="batch not found", detail=[{"batch_id": batch_id}])
    return ok(data=batch)


@app.get("/api/v1/batches/{batch_id}/result", tags=["MVP核心接口"], summary="读取逐田块栽培批次结果")
def get_cultivation_batch_result(batch_id: str):
    result = cultivation_batch_runtime.get_result(batch_id)
    if result is None:
        return err(http_status=404, code="NOT_FOUND", message="batch not found", detail=[{"batch_id": batch_id}])
    return ok(data=result)


@app.post("/api/v1/batches/{batch_id}/cancel", tags=["MVP核心接口"], summary="取消栽培批次")
def cancel_cultivation_batch(batch_id: str):
    outcome = cultivation_batch_runtime.cancel(batch_id)
    if outcome is None:
        return err(http_status=404, code="NOT_FOUND", message="batch not found", detail=[{"batch_id": batch_id}])
    return ok(data=outcome, msg="批次取消请求已接收")


@app.post("/api/tasks/{task_id}/cancel", tags=["MVP核心接口"], summary="取消任务")
def cancel_task(task_id: str):
    if not _task_store_available():
        return err(
            http_status=503,
            code="REDIS_UNAVAILABLE",
            message="任务状态存储不可用，无法安全取消",
            detail=[],
        )
    outcome = _task_request_cancel(task_id)
    if outcome is None:
        return err(http_status=404, code="NOT_FOUND", message="task not found", detail=[{"task_id": task_id}])
    if not outcome.get("accepted"):
        return ok(data={
            "task_id": task_id,
            "status": outcome.get("status"),
            "cancelled": False,
            "terminal": True,
        }, msg="任务已结束，状态不会回退")
    current = _task_get(task_id) or {}
    cancelled = str(current.get("status") or "").lower() in {"cancelled", "canceled"}
    return ok(data={
        "task_id": task_id,
        "status": "CANCELLED" if cancelled else "RUNNING",
        "cancel_requested": True,
        "cancelled": cancelled,
        "idempotent": bool(outcome.get("idempotent")),
    }, msg="任务已取消" if cancelled else "取消请求已接收，正在安全停止任务")


# 兼容统一 /api 前缀：/api/v1/last-plan-json
# 注意：主路由已经在 /api/v1 下提供；此 alias 是为了兼容某些旧部署脚本。
@app.get("/api/v1/last-plan-json", include_in_schema=False)
def last_plan_json_api_alias():
    return last_plan_json_v1()


# 兼容旧前端：裸奔 /v1/last-plan-json（已由 v1 router 提供；这里保留 alias 但不再必须）
# @app.get("/v1/last-plan-json", include_in_schema=False)
# def last_plan_json_legacy_alias():
#     return last_plan_json_v1()


# -------------------------
# Legacy endpoints（仍兼容，且必须出现在 OpenAPI 中并标记 deprecated=true）
# -------------------------


@app.post("/calculate", deprecated=True)
def calculate_legacy(payload: dict):
    # 兼容旧接口：/calculate -> 同 /v1/calculate
    return calculate_v1(payload)


@app.post("/full-plan", deprecated=True)
def full_plan_legacy(payload: dict, request: Request):
    try:
        return _wrap_build_full_plan(payload)
    except HTTPException as e:
        return JSONResponse({"detail": e.detail, "request_id": _get_request_id(request)}, status_code=e.status_code)


@app.post("/full-plan/pdf", deprecated=True)
def full_plan_pdf_legacy(payload: dict, request: Request):
    try:
        return full_plan_pdf_v1(payload, request)
    except HTTPException as e:
        return JSONResponse({"detail": e.detail, "request_id": _get_request_id(request)}, status_code=e.status_code)


@app.post("/full-plan/pdf2", deprecated=True)
def full_plan_pdf2_legacy(payload: dict, request: Request):
    return full_plan_pdf2_v1(payload, request)


@app.post("/full-plan/pdf/save", deprecated=True)
def full_plan_pdf_save_legacy(payload: dict):
    return full_plan_pdf_save_v1(payload)


@app.post("/api/full-plan/pdf/save", tags=["MVP核心接口"], summary="启动处方任务 (主入口)")
def start_pdf_save_task(payload: dict):
    _raise_if_task_store_unavailable()
    task_id = _new_task_id()

    _task_set(task_id, {
        "status": "RUNNING",
        "progress": 0,
        "message": "任务已创建",
        "result": None,
        "error": None,
        "start_time": _now_iso(),
        "end_time": None,
    })

    def _run():
        base = Path(__file__).resolve().parent
        output_root = (base / "resources" / "output").resolve()
        staging_root = (output_root / ".staging" / task_id).resolve()
        task_dir: Path | None = None
        final_task_dir: Path | None = None
        final_promoted = False
        alg_job_id = bypass_create_job(
            algorithm_key="rice_cultivation_plan",
            caller_task_id=task_id,
            input_summary={"payload_keys": list(payload.keys()) if isinstance(payload, dict) else []},
        )
        bypass_start_job(alg_job_id, external_task_id=task_id)
        try:
            _raise_if_task_cancelled(task_id, "任务启动")
            logger.info("pdf task started task_id=%s", task_id)
            _task_set(task_id, {"progress": 5, "message": "开始生成方案"})
            bypass_progress(alg_job_id, progress_percent=5, message="开始生成方案")
            plan, raw_payload = _resolve_pdf_plan_input(payload if isinstance(payload, dict) else {}, allow_build_when_missing=True)

            _raise_if_task_cancelled(task_id, "方案计算")
            logger.info("pdf task plan resolved task_id=%s", task_id)
            _task_set(task_id, {"progress": 35, "message": "归一化 PDF 数据"})
            bypass_progress(alg_job_id, progress_percent=35, message="归一化 PDF 数据")
            _prepare_pdf_plan(plan, raw_payload)

            _raise_if_task_cancelled(task_id, "PDF 数据归一化")
            logger.info("pdf task normalized task_id=%s", task_id)
            _task_set(task_id, {"progress": 70, "message": "渲染 PDF 并写入文件"})
            bypass_progress(alg_job_id, progress_percent=70, message="渲染 PDF 并写入文件")
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            report_id = f"{timestamp}_{uuid.uuid4().hex[:6]}"

            task_dir = staging_root / report_id
            task_dir.mkdir(parents=True, exist_ok=True)

            pdf_path = (task_dir / "result_plan.pdf").resolve()
            meta_path = (task_dir / "result.json").resolve()

            generate_pdf_report(plan, pdf_path)
            if not pdf_path.exists() or pdf_path.stat().st_size == 0:
                raise RuntimeError("PDF generation failed: output file missing or empty")
            _raise_if_task_cancelled(task_id, "PDF 渲染")

            # 写 JSON
            meta_path.write_text(json.dumps({"report_id": report_id, "plan": plan}, ensure_ascii=False), encoding="utf-8")
            logger.info("pdf task artifacts saved task_id=%s report_id=%s", task_id, report_id)

            # 写 result_metadata.json（统一接入协议）
            finished_at = _now_iso()
            result_metadata = {
                "algorithm_id": "cultivation_algorithm",
                "algorithm_version": "0.1.0",
                "task_id": task_id,
                "status": "success",
                "created_at": _now_iso(),
                "finished_at": finished_at,
                "input_summary": {"payload_keys": list(payload.keys()) if isinstance(payload, dict) else []},
                "result_summary": {"report_id": report_id},
                "metrics": {},
                "quality": {},
                "files": {
                    "pdf": f"/api/download/pdf/{report_id}",
                    "json": f"/api/download/json/{report_id}",
                },
                "warnings": [],
            }
            (task_dir / "result_metadata.json").write_text(
                json.dumps(result_metadata, ensure_ascii=False), encoding="utf-8"
            )

            _raise_if_task_cancelled(task_id, "结果校验")
            final_task_dir = output_root / report_id
            if final_task_dir.exists():
                existing_pdf = final_task_dir / "result_plan.pdf"
                existing_json = final_task_dir / "result.json"
                if existing_pdf.is_file() and existing_json.is_file():
                    raise FileExistsError(f"valid report already exists: {report_id}")
                # A prior crash/test cleanup may leave metadata without either
                # required primary artifact. It is not a valid published
                # report, so remove only this exact report directory before
                # promoting the already-validated staging directory.
                safe_remove_task_path(final_task_dir, allowed_root=output_root)
            path_payload = atomic_promote_task_directory(
                task_dir,
                final_task_dir,
                {"pdf_path": str(pdf_path), "meta_path": str(meta_path)},
            )
            final_promoted = True
            pdf_path = Path(path_payload["pdf_path"])
            meta_path = Path(path_payload["meta_path"])
            safe_remove_task_path(staging_root, allowed_root=output_root)

            # Bypass write: alg schema
            _artifacts = [
                {"type": "report_pdf", "file_name": "result_plan.pdf",
                 "storage_uri": str(pdf_path),
                 "public_download_path": f"/api/download/pdf/{report_id}",
                 "mime_type": "application/pdf", "is_primary": True},
                {"type": "result_json", "file_name": "result.json",
                 "storage_uri": str(meta_path),
                 "public_download_path": f"/api/download/json/{report_id}",
                 "mime_type": "application/json"},
            ]
            _raise_if_task_cancelled(task_id, "最终发布")
            bypass_complete_job(
                alg_job_id,
                algorithm_key="rice_cultivation_plan",
                task_id=task_id,
                artifacts=_artifacts,
                result_summary={"report_id": report_id},
            )
            try:
                _summary = make_summary_json(
                    algorithm_key="rice_cultivation_plan",
                    alg_job_id=alg_job_id,
                    external_task_id=task_id,
                    result_type="cultivation_plan",
                    summary={"report_id": report_id},
                    artifacts=_artifacts,
                )
                (pdf_path.parent / "summary.json").write_text(
                    json.dumps(_summary, ensure_ascii=False), encoding="utf-8"
                )
            except Exception:
                pass

            # 结果返回给前端
            _task_set(task_id, {
                "status": "SUCCESS",
                "progress": 100,
                "message": "生成完成",
                "end_time": _now_iso(),
                "result": {
                    "report_id": report_id,
                    "pdf_path": str(pdf_path),
                    "meta_path": str(meta_path),
                    "pdf_download_url": f"/api/download/pdf/{report_id}",
                    "json_result_url": f"/api/download/json/{report_id}",
                }
            })
            logger.info("pdf task succeeded task_id=%s report_id=%s", task_id, report_id)
        except TaskCancelled as e:
            logger.info("pdf task cancelled task_id=%s detail=%s", task_id, e)
            cleanup_candidates = [staging_root]
            if final_promoted:
                cleanup_candidates.append(final_task_dir)
            for candidate in cleanup_candidates:
                if candidate is not None:
                    try:
                        safe_remove_task_path(candidate, allowed_root=output_root)
                    except (OSError, ValueError):
                        logger.warning("cancel cleanup failed task_id=%s path=%s", task_id, candidate)
            _task_mark_cancelled(task_id, sanitize_text(e))
            bypass_cancel_job(alg_job_id, message=sanitize_text(e))
        except HTTPException as e:
            logger.warning("pdf task failed task_id=%s detail=%s", task_id, e.detail)
            detail_text = sanitize_text(e.detail)
            if "WEATHER_ERROR" in detail_text:
                stable_error_code = "WEATHER_ERROR"
            elif e.status_code in {400, 422}:
                stable_error_code = "PARAM_INVALID"
            else:
                stable_error_code = "HTTP_EXCEPTION"
            _task_set(task_id, {"status": "FAILED", "progress": 100, "message": "任务失败", "error": detail_text, "error_code": stable_error_code,
                                "end_time": _now_iso()})
            bypass_fail_job(alg_job_id, error_message=detail_text, error_code=stable_error_code)
        except ExternalDataError as e:
            logger.warning("pdf task external dependency failed task_id=%s detail=%s", task_id, e)
            _task_set(task_id, {"status": "FAILED", "progress": 100, "message": "任务失败", "error": sanitize_text(e), "error_code": "WEATHER_ERROR",
                                "end_time": _now_iso()})
            bypass_fail_job(alg_job_id, error_message=sanitize_text(e), error_code="WEATHER_ERROR")
        except ValueError as e:
            logger.warning("pdf task input invalid task_id=%s detail=%s", task_id, e)
            _task_set(task_id, {"status": "FAILED", "progress": 100, "message": "任务失败", "error": sanitize_text(e), "error_code": "PARAM_INVALID",
                                "end_time": _now_iso()})
            bypass_fail_job(alg_job_id, error_message=sanitize_text(e), error_code="PARAM_INVALID")
        except Exception as e:
            logger.exception("pdf task crashed task_id=%s", task_id)
            _task_set(task_id, {"status": "FAILED", "progress": 100, "message": "任务失败", "error": sanitize_text(e), "error_code": "TASK_CRASHED",
                                "end_time": _now_iso()})
            bypass_fail_job(alg_job_id, error_message=sanitize_text(e), error_code="TASK_CRASHED")

    # 👇 关键！这里就是刚刚丢失的两行护城河代码！
    threading.Thread(target=_run, daemon=True).start()
    return ok(data={"task_id": task_id}, msg="任务已提交")


# Legacy reports endpoints keep compatible but can be hidden from schema
@app.get("/reports", include_in_schema=False)
def reports_legacy(limit: int = 50):
    return list_reports(limit=limit)


@app.get("/reports/{report_id}", include_in_schema=False)
def report_download_legacy(report_id: str):
    return download_report(report_id)


@app.get("/reports/{report_id}/meta", include_in_schema=False)
def report_meta_legacy(report_id: str):
    return report_meta(report_id)


# ==========================================
# 终极直达下载通道 (暴力内存直读防截断版)
# ==========================================
from fastapi.responses import Response, JSONResponse


@app.get("/api/download/pdf/{report_id}", tags=["MVP核心接口"], summary="下载 PDF 结果文件")
def direct_download_pdf(report_id: str):
    base = Path(__file__).resolve().parent
    pdf_path = base / "resources" / "output" / report_id / "result_plan.pdf"

    if not pdf_path.exists():
        logger.warning("download pdf not found report_id=%s path=%s", report_id, pdf_path)
        return JSONResponse(status_code=404, content={"detail": "PDF 文件未找到，请检查后台生成情况。"})

    logger.info("download pdf report_id=%s", report_id)

    with open(pdf_path, "rb") as f:
        pdf_bytes = f.read()

    download_name = f"prescription_{report_id}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"inline; filename={download_name}",
            "Access-Control-Allow-Origin": "*"
        }
    )


@app.get("/api/download/json/{report_id}", tags=["MVP核心接口"], summary="下载 JSON 结果文件")
def direct_download_json(report_id: str):
    base = Path(__file__).resolve().parent
    meta_path = base / "resources" / "output" / report_id / "result.json"

    if not meta_path.exists():
        logger.warning("download json not found report_id=%s path=%s", report_id, meta_path)
        return JSONResponse(status_code=404, content={"detail": "JSON 文件未找到。"})

    logger.info("download json report_id=%s", report_id)

    with open(meta_path, "rb") as f:
        json_bytes = f.read()

    return Response(
        content=json_bytes,
        media_type="application/json",
        headers={
            "Content-Disposition": f"inline; filename=prescription_{report_id}.json",
            "Access-Control-Allow-Origin": "*"
        }
    )


if __name__ == "__main__":
    import uvicorn
    host = os.getenv("SMART_HOST", "127.0.0.1")
    port = int(os.getenv("SMART_PORT", "18001"))
    uvicorn.run("main:app", host=host, port=port, reload=False)
