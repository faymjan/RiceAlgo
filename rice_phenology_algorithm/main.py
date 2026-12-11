"""
rice-phenology-algorithm — 水稻生育期预测算法服务

架构：FastAPI HTTP 服务 + Java CLI subprocess 调用 RiceDeve 算法核心
算法来源：老师提供 RiceDeve.java（已通过宜兴 12 年完整数据验证）
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, List, Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

# Algorithm runtime DB logging (optional — no-op when DB not configured)
sys.path.insert(0, str(Path(__file__).parent.parent))
from algorithm_runtime.task_cancellation import (
    TaskCancelled,
    is_cancel_status,
    is_terminal_status,
    mark_cancelled_state,
    request_cancel_state,
)
from algorithm_runtime.tool_contract_v1 import with_tool_health, with_tool_manifest, with_tool_version

try:
    from algorithm_runtime.alg_bypass import bypass_log_phenology_prediction
    _ALG_BYPASS_AVAILABLE = True
except ImportError:
    _ALG_BYPASS_AVAILABLE = False

    def bypass_log_phenology_prediction(**kwargs) -> None:  # type: ignore[misc]
        pass

# ── 路径配置 ──────────────────────────────────────────────
BASE_DIR  = Path(__file__).parent
JAVA_DIR  = BASE_DIR / "java_core"
RUNNER_CLASS = "RiceDeveRunner"

SERVICE_NAME    = "rice-phenology-algorithm"
SERVICE_VERSION = "0.1.0"
ALGORITHM_ID    = "rice-phenology"
# 算法来源文件（只读引用，不修改）
ALGO_SOURCE     = str(JAVA_DIR / "RiceDeve.java")

# YearAndDay 哨兵值（算法内部用于表示"未触发"）
_SENTINEL = 1111001

# ── 工具函数 ──────────────────────────────────────────────

def ok(data: Any = None, msg: str = "success") -> JSONResponse:
    return JSONResponse(status_code=200, content={"code": 200, "data": data, "msg": msg})

def err(msg: str, code: int = 400) -> JSONResponse:
    return JSONResponse(status_code=code, content={"code": code, "data": None, "msg": msg})


def _yad_to_iso(yad: int) -> Optional[str]:
    """YearAndDay 整数 → ISO 日期字符串，哨兵值返回 None"""
    if yad <= 0 or yad == _SENTINEL or yad == 1111315:
        return None
    year = yad // 1000
    doy  = yad % 1000
    try:
        d = datetime.date(year, 1, 1) + datetime.timedelta(days=doy - 1)
        return d.isoformat()
    except Exception:
        return None


def _iso_to_yad(date_str: str) -> int:
    """ISO 日期字符串 → YearAndDay 整数"""
    d = datetime.date.fromisoformat(date_str)
    return d.year * 1000 + d.timetuple().tm_yday


def _ensure_java_compiled() -> bool:
    """确保 Java 已编译，返回是否成功"""
    class_file = JAVA_DIR / "RiceDeveRunner.class"
    if class_file.exists():
        return True
    # 编译
    pkg_dir = JAVA_DIR / "org" / "netcia" / "cropgrow"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    # 复制 RiceDeve.java 到包目录（如果不存在）
    src = JAVA_DIR / "RiceDeve.java"
    dst = pkg_dir / "RiceDeve.java"
    if not dst.exists():
        import shutil
        shutil.copy2(src, dst)
    # 编译 RiceDeve
    r = subprocess.run(
        ["javac", "-encoding", "UTF-8", str(pkg_dir / "RiceDeve.java")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(JAVA_DIR)
    )
    if r.returncode != 0:
        return False
    # 编译 Runner
    r = subprocess.run(
        ["javac", "-encoding", "UTF-8", "-cp", str(JAVA_DIR), str(JAVA_DIR / "RiceDeveRunner.java")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(JAVA_DIR)
    )
    return r.returncode == 0


def _stop_process(proc: subprocess.Popen[str]) -> None:
    """Stop the Java wrapper cooperatively, then force it if it does not exit."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def _call_java(
    payload: dict,
    *,
    cancel_check: Callable[[], bool] | None = None,
    timeout_seconds: float = 30.0,
) -> tuple[Optional[list], Optional[str]]:
    """调用 Java CLI；异步任务可真实终止仍在运行的 Java 进程。"""
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(
            ["java", "-cp", str(JAVA_DIR), RUNNER_CLASS],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creationflags,
            start_new_session=os.name != "nt",
        )
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload))
        proc.stdin.close()
        proc.stdin = None
        deadline = time.monotonic() + timeout_seconds
        while proc.poll() is None:
            if cancel_check is not None and cancel_check():
                _stop_process(proc)
                raise TaskCancelled("任务已取消（Java 预测进程已停止）")
            if time.monotonic() >= deadline:
                _stop_process(proc)
                return None, f"Java process timed out (>{timeout_seconds:g}s)"
            time.sleep(0.05)
        stdout, stderr = proc.communicate()
        if proc.returncode != 0:
            return None, stderr.strip() or "Java process exited with code " + str(proc.returncode)
        out = json.loads(stdout.strip())
        if not out.get("ok"):
            return None, out.get("error", "unknown Java error")
        return out["result"], None
    except TaskCancelled:
        raise
    except Exception as e:
        return None, str(e)


# ── Pydantic 模型 ─────────────────────────────────────────

class WeatherInput(BaseModel):
    """逐日气象数据。
    dates: ISO 日期字符串列表，如 ["2000-01-01", ...]
    tmax:  日最高温（℃），浮点数列表
    tmin:  日最低温（℃），浮点数列表
    三个列表长度必须相同。
    """
    dates: List[str] = Field(..., description="逐日日期，ISO 格式 YYYY-MM-DD")
    tmax:  List[float] = Field(..., description="日最高温 ℃")
    tmin:  List[float] = Field(..., description="日最低温 ℃")

    @field_validator("dates")
    @classmethod
    def dates_not_empty(cls, v):
        if not v:
            raise ValueError("weather.dates must not be empty")
        return v


class DatesInput(BaseModel):
    """播种期和移栽期。
    sowing_date:       ISO 日期，如 "2000-06-06"
    transplanting_date: ISO 日期，直播稻填 null 或省略
    """
    sowing_date: str = Field(..., description="播种日期 YYYY-MM-DD")
    transplanting_date: Optional[str] = Field(None, description="移栽日期 YYYY-MM-DD，直播稻填 null")


class VarietyParams(BaseModel):
    """品种参数，double[11]，顺序固定：
    [0] 播种深度 cm
    [1] 纬度 °
    [2] 最适基点温度 OT ℃
    [3] 温度敏感性 TS
    [4] 光周期敏感性 PS
    [5] 基本早熟性 IE
    [6] 基本灌浆期因子 FDF
    [7] 伸长节间数
    [8] 花期热胁迫系数
    [9] 移栽 GDD（直播填 0）
    [10] 移栽 PDT（直播填 0）
    """
    params: List[float] = Field(..., description="品种参数 double[11]，顺序见文档")

    @field_validator("params")
    @classmethod
    def params_length(cls, v):
        if len(v) != 11:
            raise ValueError(f"variety_params.params must have exactly 11 elements, got {len(v)}")
        return v


class PredictMetadata(BaseModel):
    region: Optional[str] = Field(None, description="地区名称，仅用于记录")
    year:   Optional[int] = Field(None, description="年份，仅用于记录")
    rice_type: Optional[str] = Field(None, description="direct_seeded 或 transplanted")
    parameter_status: Optional[str] = Field(
        "needs_parameter_confirmation",
        description="品种参数来源状态，未经专家确认时保持 needs_parameter_confirmation"
    )


class PredictRequest(BaseModel):
    weather:       WeatherInput
    dates:         DatesInput
    variety_params: VarietyParams
    metadata:      Optional[PredictMetadata] = None


_TASKS: dict[str, dict[str, Any]] = {}
_TASKS_LOCK = threading.RLock()


def _task_snapshot(task_id: str) -> dict[str, Any] | None:
    with _TASKS_LOCK:
        task = _TASKS.get(task_id)
        return dict(task) if task is not None else None


def _task_patch(task_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    with _TASKS_LOCK:
        task = _TASKS.get(task_id)
        if task is None:
            return None
        if is_terminal_status(task.get("status")):
            return dict(task)
        if task.get("cancel_requested") and str(patch.get("status") or "").upper() not in {"", "CANCELLED"}:
            mark_cancelled_state(task)
            return dict(task)
        task.update(patch)
        task["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        return dict(task)


def _task_cancel_requested(task_id: str) -> bool:
    task = _task_snapshot(task_id)
    return bool(task and (task.get("cancel_requested") or is_cancel_status(task.get("status"))))


def _execute_prediction(
    req: PredictRequest,
    *,
    cancel_check: Callable[[], bool] | None = None,
    caller_task_id: str | None = None,
) -> dict[str, Any]:
    weather = req.weather
    if len(weather.dates) != len(weather.tmax) or len(weather.dates) != len(weather.tmin):
        raise ValueError("weather.dates / tmax / tmin 长度不一致")
    try:
        yad_list = [_iso_to_yad(d) for d in weather.dates]
        tmax_x10 = [int(round(t * 10)) for t in weather.tmax]
        tmin_x10 = [int(round(t * 10)) for t in weather.tmin]
        sowing_yad = _iso_to_yad(req.dates.sowing_date)
        transplant_yad = _iso_to_yad(req.dates.transplanting_date) if req.dates.transplanting_date else 0
    except Exception as exc:
        raise ValueError(f"日期格式错误：{exc}") from exc

    payload = {
        "weather_yad": yad_list,
        "weather_tmax": tmax_x10,
        "weather_tmin": tmin_x10,
        "sowing_yad": sowing_yad,
        "transplant_yad": transplant_yad,
        "params": req.variety_params.params,
    }
    t0 = time.time()
    result, error = _call_java(payload, cancel_check=cancel_check)
    elapsed_ms = int((time.time() - t0) * 1000)
    if error:
        raise RuntimeError(error)
    assert result is not None

    stage_keys = ["sowing", "emergence", "transplanting", "tillering",
                  "jointing", "booting", "heading", "flowering", "filling", "maturity"]
    phenology_dates = {key: _yad_to_iso(value) for key, value in zip(stage_keys, result)}
    warnings: List[str] = []
    meta = req.metadata or PredictMetadata()
    if transplant_yad == 0 and phenology_dates.get("transplanting") is None:
        warnings.append("直播稻无移栽期，transplanting 为 null，符合预期")
    param_status = meta.parameter_status or "needs_parameter_confirmation"
    if param_status == "needs_parameter_confirmation":
        warnings.append("品种参数来源未经专家确认，结果仅供参考，不能直接用于生产决策")
    untriggered = [key for key, value in phenology_dates.items() if value is None and key != "transplanting"]
    if untriggered:
        warnings.append(f"以下阶段未触发（气象数据可能不足或参数异常）：{untriggered}")

    bypass_log_phenology_prediction(
        caller_task_id=caller_task_id,
        sowing_date=req.dates.sowing_date,
        region=meta.region,
        rice_type=meta.rice_type,
        parameter_status=param_status,
        phenology_dates=phenology_dates,
        elapsed_ms=elapsed_ms,
        warnings=warnings,
    )
    return {
        "phenology_dates": phenology_dates,
        "raw_stage_values": result,
        "elapsed_ms": elapsed_ms,
        "warnings": warnings,
        "validation_status": "ready_for_service_wrapper",
        "parameter_status": param_status,
    }


# ── FastAPI 应用 ──────────────────────────────────────────

from contextlib import asynccontextmanager

_java_ready: Optional[bool] = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    global _java_ready
    _java_ready = _ensure_java_compiled()
    status = "OK" if _java_ready else "FAILED"
    print(f"[{SERVICE_NAME}] Java compilation: {status}", flush=True)
    yield

app = FastAPI(
    title=SERVICE_NAME,
    version=SERVICE_VERSION,
    description="水稻生育期预测算法服务，基于 RiceDeve.java 逐日模拟模型",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _configured_api_keys() -> set[str]:
    values = {item.strip() for item in os.environ.get("API_KEYS", "").split(",") if item.strip()}
    single = os.environ.get("API_KEY", "").strip()
    if single:
        values.add(single)
    return values


@app.middleware("http")
async def service_auth(request: Request, call_next):
    """Fail closed in production while keeping health probes credential-free."""

    exempt = {"/api/health", "/health"}
    auth_required = (
        os.environ.get("SMART_ENV", "development").strip().lower() == "production"
        or os.environ.get("ENABLE_AUTH", "0").strip().lower() in {"1", "true", "yes"}
    )
    if auth_required and request.url.path not in exempt:
        keys = _configured_api_keys()
        if not keys:
            return JSONResponse(
                status_code=503,
                content={"code": "SERVICE_AUTH_NOT_CONFIGURED", "message": "service authentication unavailable"},
            )
        if (request.headers.get("x-api-key") or "") not in keys:
            return JSONResponse(
                status_code=401,
                content={"code": "UNAUTHORIZED", "message": "missing or invalid service credential"},
            )
    return await call_next(request)

WEB_DIR = BASE_DIR / "web"
if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="phenology-static")


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def product_page():
    index = WEB_DIR / "index.html"
    if not index.is_file():
        return HTMLResponse("<h1>水稻生育期预测</h1><p>页面资源未安装，请访问 /docs。</p>", status_code=503)
    return FileResponse(index)

# ── 接口 ─────────────────────────────────────────────────

@app.get("/api/health")
async def health():
    return ok(
        data=with_tool_health(
            {"ok": _java_ready is True, "service": SERVICE_NAME},
            "phenology",
            __file__,
            ready=_java_ready is True,
            resource_ready=_java_ready is True,
            dependencies={"java": "READY" if _java_ready else "NOT_READY"},
        ),
        msg="服务正常" if _java_ready else "Java 编译失败，服务不可用"
    )


@app.get("/api/version")
async def version():
    java_ver = "unknown"
    try:
        r = subprocess.run(["java", "-version"], capture_output=True, text=True, timeout=5)
        java_ver = (r.stderr or r.stdout).strip().split("\n")[0]
    except Exception:
        pass
    legacy_version = {
        "service":          SERVICE_NAME,
        "service_version":  SERVICE_VERSION,
        "algorithm_id":     ALGORITHM_ID,
        "algorithm_source": "RiceDeve.java (teacher-provided, 2020)",
        "java_version":     java_ver,
        "validation_status": "ready_for_service_wrapper",
        "validation_report": "rice_deve_java_yixing_validation.md",
    }
    return ok(data=with_tool_version(legacy_version, "phenology", __file__))


@app.get("/api/manifest")
async def manifest():
    legacy_manifest = {
        "algorithm_id":   ALGORITHM_ID,
        "service_name":   SERVICE_NAME,
        "version":        SERVICE_VERSION,
        "category":       "phenology",
        "description":    "水稻生育期预测与关键发育节点推算，支持直播和移栽场景，输出出苗、分蘖、拔节、孕穗、抽穗、开花、灌浆、成熟等日期结果。",
        "service_type":   "rice-phenology",
        "capabilities":   ["phenology_prediction", "direct_seeded", "transplanted"],
        "input_mode":     "json",
        "health_path":    "/api/health",
        "docs_path":      "/docs",
        "start_endpoint":    "POST /api/predict",
        "progress_endpoint": "",
        "result_endpoints":  ["POST /api/predict"],
        "download_endpoints": [],
        "output_files":   [],
        "auth": {"type": "none", "required": False},
        "safety_notes": [
            "大模型不能伪造生育期日期，必须调用本服务获取结果",
            "品种参数来源不明时必须标记 needs_parameter_confirmation",
            "结果不能直接作为最终农事处方，需结合业务规则和人工复核",
        ],
        "supported_modes": ["direct_seeded", "transplanted"],
        "input_schema": {
            "weather": {
                "dates": "List[str] ISO YYYY-MM-DD",
                "tmax":  "List[float] 日最高温 ℃",
                "tmin":  "List[float] 日最低温 ℃",
            },
            "dates": {
                "sowing_date":        "str ISO YYYY-MM-DD",
                "transplanting_date": "str ISO YYYY-MM-DD | null（直播稻填 null）",
            },
            "variety_params": {
                "params": "List[float] 长度 11，顺序：播种深度/纬度/OT/TS/PS/IE/FDF/伸长节间数/花期热胁迫系数/移栽GDD/移栽PDT"
            },
        },
        "output_schema": {
            "phenology_dates": {
                "sowing":        "str ISO | null",
                "emergence":     "str ISO | null",
                "transplanting": "str ISO | null（直播稻为 null）",
                "tillering":     "str ISO | null",
                "jointing":      "str ISO | null",
                "booting":       "str ISO | null",
                "heading":       "str ISO | null",
                "flowering":     "str ISO | null",
                "filling":       "str ISO | null",
                "maturity":      "str ISO | null",
            },
            "raw_stage_values": "List[int] YearAndDay 原始值，长度 10",
            "warnings":         "List[str]",
            "validation_status": "str",
            "parameter_status":  "str",
        },
        "limitations": [
            "仅完成江苏宜兴单站点 12 年验证，不代表全国通用",
            "仅完成直播稻路径验证，移栽稻路径需补充验证",
            "品种参数来源不明时必须标记 needs_parameter_confirmation",
            "大模型不能伪造生育期日期，必须调用本服务获取结果",
            "结果不能直接作为最终农事处方，需结合业务规则和人工复核",
        ],
        "validation_status":  "ready_for_service_wrapper",
        "validation_report":  "rice_deve_java_yixing_validation.md",
        "warning": "品种参数来源不明时不能直接用于生产决策，需标记 needs_parameter_confirmation",
    }
    return ok(data=with_tool_manifest(legacy_manifest, "phenology", __file__))


@app.post("/api/predict")
async def predict(req: PredictRequest):
    if not _java_ready:
        return err("Java 未就绪，服务不可用", code=503)
    try:
        return ok(data=_execute_prediction(req), msg="预测成功")
    except ValueError as exc:
        return err(str(exc))
    except RuntimeError as exc:
        return err(f"算法执行失败：{exc}", code=500)


@app.post("/api/tasks")
async def submit_task(req: PredictRequest):
    if not _java_ready:
        return err("Java 未就绪，服务不可用", code=503)
    task_id = uuid.uuid4().hex
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with _TASKS_LOCK:
        _TASKS[task_id] = {
            "task_id": task_id,
            "status": "QUEUED",
            "progress_percent": 0,
            "current_stage": "VALIDATING_INPUT",
            "message": "任务已提交",
            "result": None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }

    def run() -> None:
        try:
            if _task_cancel_requested(task_id):
                raise TaskCancelled()
            _task_patch(task_id, {
                "status": "RUNNING",
                "progress_percent": 10,
                "current_stage": "COMPUTING",
                "message": "正在调用 RiceDeve 模型",
                "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            })
            result = _execute_prediction(
                req,
                cancel_check=lambda: _task_cancel_requested(task_id),
                caller_task_id=task_id,
            )
            if _task_cancel_requested(task_id):
                raise TaskCancelled()
            _task_patch(task_id, {
                "status": "SUCCEEDED",
                "progress_percent": 100,
                "current_stage": "FINALIZING",
                "message": "预测完成",
                "result": result,
                "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            })
        except TaskCancelled as exc:
            with _TASKS_LOCK:
                task = _TASKS.get(task_id)
                if task is not None and not is_terminal_status(task.get("status")):
                    mark_cancelled_state(task, message=str(exc))
        except ValueError as exc:
            _task_patch(task_id, {
                "status": "FAILED", "progress_percent": 100,
                "message": "输入校验失败", "error": str(exc), "error_code": "INVALID_INPUT",
                "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            })
        except Exception as exc:
            _task_patch(task_id, {
                "status": "FAILED", "progress_percent": 100,
                "message": "算法执行失败", "error": str(exc), "error_code": "INTERNAL_ERROR",
                "finished_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            })

    threading.Thread(target=run, name=f"phenology-{task_id[:8]}", daemon=True).start()
    return ok(data={"task_id": task_id, "status": "QUEUED"}, msg="任务已提交")


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str):
    task = _task_snapshot(task_id)
    if task is None:
        return err("task not found", code=404)
    task.pop("result", None)
    return ok(data=task)


@app.get("/api/tasks/{task_id}/result")
async def get_task_result(task_id: str):
    task = _task_snapshot(task_id)
    if task is None:
        return err("task not found", code=404)
    if task.get("status") != "SUCCEEDED" or not isinstance(task.get("result"), dict):
        return err("任务尚未成功，不能读取有效结果", code=409)
    return ok(data=task["result"])


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    with _TASKS_LOCK:
        task = _TASKS.get(task_id)
        if task is None:
            return err("task not found", code=404)
        outcome = request_cancel_state(task)
        if outcome.get("accepted") and str(outcome.get("status")) == "CANCEL_REQUESTED" and task.get("status") == "cancel_requested":
            # The worker owns the final CANCELLED transition after the Java process exits.
            pass
        response = {
            "task_id": task_id,
            "status": (
                "CANCELLED" if str(task.get("status") or "").lower() in {"cancelled", "canceled"}
                else str(task.get("status") or "RUNNING").upper()
                if not outcome.get("accepted")
                else "RUNNING"
            ),
            "cancel_requested": bool(task.get("cancel_requested")),
            "cancelled": str(task.get("status") or "").lower() in {"cancelled", "canceled"},
            "terminal": bool(outcome.get("terminal")),
            "idempotent": bool(outcome.get("idempotent")),
        }
    return ok(data=response, msg="取消请求已接收" if outcome.get("accepted") else "任务已结束，状态不会回退")


# ── 启动入口 ──────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("SMART_PORT", "19094"))
    uvicorn.run("main:app", host="127.0.0.1", port=port, reload=False)
