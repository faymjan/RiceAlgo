"""一键启动：Web UI + API。

运行：
  python web_app.py

默认入口：
- Web UI:      http://127.0.0.1:19425/
- API (主链路): http://127.0.0.1:19425/api/full-plan/pdf/save + /api/progress/{task_id} + /api/download/*
- API (联调):   http://127.0.0.1:19425/api/v1/full-plan
- API (兼容):   http://127.0.0.1:19425/api/prescription/*, /v1/*
- Reports:     http://127.0.0.1:19425/reports/*
- API Docs:    http://127.0.0.1:19425/api/docs   (后端文档)

环境变量覆盖：
- WEB_APP_HOST (默认 127.0.0.1)
- WEB_APP_PORT (默认 19425)
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response, JSONResponse
from artifact_paths import find_latest_task_artifact, resolve_task_artifact
from config import BASE_DIR, INPUT_DIR, OUTPUT_DIR, FONTS_DIR, DATA_DIR
from logging_utils import get_logger, setup_logging
from weather_error_safety import sanitize_text

from generate_full_plan import execute_prescription_task
from main import app as backend_app

setup_logging()
logger = get_logger(__name__)

# 资源目录规范：以共享配置为准
for d in [INPUT_DIR, OUTPUT_DIR, FONTS_DIR, DATA_DIR]:
    d.mkdir(parents=True, exist_ok=True)

WEB_DIR = BASE_DIR / "web"
INDEX_HTML = WEB_DIR / "index.html"
PREVIEW_HTML = WEB_DIR / "preview.html"

HOST = os.getenv("WEB_APP_HOST", "127.0.0.1")
PORT = int(os.getenv("WEB_APP_PORT", "19425"))
AUTO_PORT = os.getenv("WEB_APP_AUTO_PORT", "0").strip() in {"1", "true", "True", "yes", "on"}


def _is_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.2)
        try:
            return s.connect_ex((host, port)) != 0
        except OSError:
            return False


def _netstat_pid(port: int) -> int | None:
    """通过 netstat 查找占用端��的 PID（Windows）。"""
    try:
        out = subprocess.check_output(["netstat", "-ano"], text=True, encoding="utf-8", errors="ignore")
    except Exception:
        return None
    for line in out.splitlines():
        if f":{port}" not in line:
            continue
        if "LISTENING" not in line.upper():
            continue
        parts = [p for p in line.split() if p]
        if not parts:
            continue
        try:
            return int(parts[-1])
        except Exception:
            continue
    return None


def _pick_free_port(host: str, start_port: int) -> int:
    for p in range(start_port, start_port + 200):
        if _is_port_free(host, p):
            return p
    return start_port


# 本地一键运行的默认环境开关（保持注释仅供参考）
# - 默认使用 VisualCrossing（实时日尺度气象）
# - 如果你已设置 VISUAL_CROSSING_API_KEY，则不覆盖
# os.environ.setdefault("WEATHER_PROVIDER", "visualcrossing")
# os.environ.setdefault("VISUAL_CROSSING_API_KEY", "DNZV8C3HXRMTT9DKBM93N2VFB")
# # 为保证产品一致性，默认禁止合成 daily
# os.environ.setdefault("ALLOW_DEV_PLACEHOLDER_DAILY", "0")
# 默认不强行覆盖环境变量，便于后期部署/容器化。
# 如需本地使用 VisualCrossing，请在环境变量中自行设置：
#   WEATHER_PROVIDER=visualcrossing
#   VISUAL_CROSSING_API_KEY=your_key
# 允许开发占位气象数据的开关仍保留，但默认关闭。
# 本地一键启动默认放开：仅用于本机演示/联调。
if os.getenv("APP_ENV", "dev") == "dev":
    os.environ.setdefault("ALLOW_LOCAL_TASK_STORE", "1")
    os.environ.setdefault("ALLOW_DEV_PLACEHOLDER_DAILY", "1")


app = FastAPI(title="Rice Plan Web", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None)


def _prescription_compat_headers() -> dict[str, str]:
    return {
        "Deprecation": "true",
        "Sunset": "2026-12-31",
        "Link": "</api/full-plan/pdf/save>; rel=\"successor-version\"",
        "Warning": "299 - Deprecated API, use /api/full-plan/pdf/save + /api/progress/{task_id}",
    }


def _render_index_html() -> str:
    html = INDEX_HTML.read_text(encoding="utf-8")
    api_base_url = os.getenv("WEB_API_BASE_URL", f"http://{HOST}:{PORT}").rstrip("/")
    config_script = (
        "<script>window.__API_BASE_URL__ = "
        + json.dumps(api_base_url, ensure_ascii=False)
        + ";</script>"
    )
    return html.replace("</head>", f"    {config_script}\n</head>", 1)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def ui_index():
    if not INDEX_HTML.exists():
        return HTMLResponse("web/index.html not found", status_code=500)
    return HTMLResponse(_render_index_html())


@app.get("/index.html", response_class=HTMLResponse, include_in_schema=False)
def ui_index_html():
    return ui_index()


@app.get("/favicon.ico", include_in_schema=False)
def favicon_probe():
    """静默处理浏览器默认的 favicon 请求，避免 404 日志噪音。"""
    return Response(status_code=204)


@app.get("/docs", include_in_schema=False)
def docs_redirect():
    # 保留一个便捷入口指向后端文档
    return RedirectResponse(url="/api/docs")


@app.post("/api/prescription/generate", include_in_schema=False)
async def api_generate_prescription(request_data: dict):
    """兼容入口：历史 prescription 路径（非主链路）。"""
    try:
        task_meta = execute_prescription_task(request_data)
        task_id = task_meta["task_id"]
        return JSONResponse(
            content={
                "code": 200,
                "message": "success",
                "deprecated": True,
                "replacement": {
                    "submit": "/api/full-plan/pdf/save",
                    "progress": "/api/progress/{task_id}",
                },
                "data": {
                    "task_id": task_id,
                    "pdf_download_url": f"/api/prescription/download/{task_id}/pdf",
                    "json_result_url": f"/api/prescription/download/{task_id}/json",
                },
            },
            headers=_prescription_compat_headers(),
        )
    except Exception as e:
        logger.exception("compat prescription generate failed")
        return JSONResponse(
            status_code=500,
            content={
                "code": 500,
                "message": f"系统内部推演错误: {sanitize_text(e)}",
                "data": None,
            },
            headers=_prescription_compat_headers(),
        )


@app.post("/api/prescription/generate-report", include_in_schema=False)
async def api_generate_prescription_report(request_data: dict):
    """兼容旧入口：返回 PDF 文件本体。"""
    try:
        task_meta = execute_prescription_task(request_data)
        pdf_path = Path(task_meta["pdf_file"])
        return FileResponse(
            path=pdf_path,
            media_type="application/pdf",
            filename=pdf_path.name,
            headers=_prescription_compat_headers(),
        )
    except Exception as e:
        logger.exception("compat prescription generate-report failed")
        return JSONResponse(
            status_code=500,
            content={
                "code": 500,
                "message": f"报告生成链路异常: {sanitize_text(e)}",
                "data": None,
            },
            headers=_prescription_compat_headers(),
        )


@app.get("/api/prescription/download/{task_id}/{file_type}", include_in_schema=False)
async def download_prescription_file(task_id: str, file_type: str):
    """
    前端通过 task_id 获取对应的 PDF 报告或 JSON 结果
    """
    task_dir = OUTPUT_DIR / task_id
    if not task_dir.exists():
        raise HTTPException(status_code=404, detail="任务不存在", headers=_prescription_compat_headers())

    if file_type == "pdf":
        target_file = resolve_task_artifact(task_dir, "pdf")
        if target_file is None:
            raise HTTPException(status_code=404, detail="PDF文件尚未生成", headers=_prescription_compat_headers())

        return FileResponse(
            path=target_file,
            media_type="application/pdf",
            headers={"Content-Disposition": "inline", **_prescription_compat_headers()}
        )

    elif file_type == "json":
        target_file = resolve_task_artifact(task_dir, "json")
        if target_file is None:
            raise HTTPException(status_code=404, detail="JSON结果尚未生成", headers=_prescription_compat_headers())

        return FileResponse(
            path=target_file,
            media_type="application/json",
            headers=_prescription_compat_headers(),
        )

    raise HTTPException(status_code=400, detail="仅支持 pdf 或 json", headers=_prescription_compat_headers())


@app.get("/v1/last-plan-json", response_class=JSONResponse, include_in_schema=False)
@app.get("/api/v1/last-plan-json", response_class=JSONResponse, include_in_schema=False)
async def last_plan_json():
    """返回最近一次生成的方案 JSON。

    使用 resources/output/last_generated_path.txt（由生成脚本写入）。
    这是预览页的便捷接口。

    如果 sidecar 缺失（首次运行/手工拷贝/部署），会回退到扫描
    resources/output/**/rice_plan_result.json 并选择最新文件。

    注意：该路由必须定义在 proxy_v1 之前，否则会被 /v1/{path:path}
    反向代理吞掉并返回后端 404。
    """
    base = BASE_DIR
    out_dir = OUTPUT_DIR
    last_path_file = out_dir / "last_generated_path.txt"

    json_path: Path | None = None

    if last_path_file.exists():
        try:
            json_path = Path(last_path_file.read_text(encoding="utf-8").strip())
        except Exception:
            return JSONResponse({"detail": "last_generated_path.txt 内容无效"}, status_code=500)

        # 若路径为相对路径，则以项目根目录为基准解析
        if json_path and not json_path.is_absolute():
            json_path = (base / json_path).resolve()

    # 回退：扫描最新 resources/output
    if json_path is None or not json_path.exists():
        if not out_dir.exists():
            return JSONResponse({"detail": "未找到 resources/output 目录，请先生成一次方案"}, status_code=404)

        json_path = find_latest_task_artifact(out_dir, "json")
        if json_path is None:
            return JSONResponse({"detail": "未找到历史方案 JSON（resources/output/**/2_result.json | rice_plan_result.json）"}, status_code=404)

        # 按修改时间选择最新
        # candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        # json_path = candidates[0]

    if not json_path.exists():
        return JSONResponse({"detail": f"JSON 文件不存在: {json_path}"}, status_code=404)

    try:
        import json as _json

        data = _json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as e:
        return JSONResponse({"detail": f"读取 JSON 失败: {e}"}, status_code=500)

    return JSONResponse(data)


async def _reverse_proxy(request: Request, *, upstream_path: str) -> Response:
    """反向代理到挂载在 /api 的后端。

    不能用 RedirectResponse 的原因：
    - POST/PUT 的 body 可能丢失或被改写
    - PDF 下载应当一次响应完成

    代理行为：
    - 转发 method、query、headers、body
    - 返回上游的 status + headers + body
    """
    # 生成上游 URL 路径（保留 query string）
    qs = request.url.query
    path = upstream_path
    if qs:
        path = f"{path}?{qs}"

    import httpx

    # 过滤 hop-by-hop 头
    hop_by_hop = {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
    }
    headers = {k: v for k, v in request.headers.items() if k.lower() not in hop_by_hop}

    body = await request.body()

    # 通过 ASGITransport 调用同进程后端
    transport = httpx.ASGITransport(app=backend_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://backend") as asgi_client:
        upstream = await asgi_client.request(
            request.method,
            path,
            headers=headers,
            content=body,
        )

    # 组装响应
    resp_headers: dict[str, str] = {}
    for k, v in upstream.headers.items():
        lk = k.lower()
        if lk in hop_by_hop:
            continue
        if lk == "content-length":
            continue
        resp_headers[k] = v

    return Response(content=upstream.content, status_code=upstream.status_code, headers=resp_headers)


# 显式别名：部分前端直接调用 /v1/full-plan
@app.api_route("/v1/full-plan", methods=["POST", "GET", "OPTIONS"], include_in_schema=False)
async def proxy_v1_full_plan_root(request: Request):
    return await _reverse_proxy(request, upstream_path="/v1/full-plan")


# 主链路：显式透传到后端 /api/*，避免前端再走 /api/api/* 双前缀。
@app.api_route("/api/v1/full-plan", methods=["POST", "OPTIONS"], include_in_schema=False)
async def proxy_api_v1_full_plan(request: Request):
    return await _reverse_proxy(request, upstream_path="/api/v1/full-plan")


@app.api_route("/api/full-plan/pdf/save", methods=["POST", "OPTIONS"], include_in_schema=False)
async def proxy_api_full_plan_pdf_save(request: Request):
    return await _reverse_proxy(request, upstream_path="/api/full-plan/pdf/save")


@app.api_route("/api/progress/{task_id}", methods=["GET", "OPTIONS"], include_in_schema=False)
async def proxy_api_progress(request: Request, task_id: str):
    return await _reverse_proxy(request, upstream_path=f"/api/progress/{task_id}")


@app.api_route("/api/download/{kind}/{report_id}", methods=["GET", "OPTIONS"], include_in_schema=False)
async def proxy_api_download(request: Request, kind: str, report_id: str):
    return await _reverse_proxy(request, upstream_path=f"/api/download/{kind}/{report_id}")


@app.api_route("/v1/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], include_in_schema=False)
async def proxy_v1(request: Request, path: str):
    return await _reverse_proxy(request, upstream_path=f"/v1/{path}")


@app.api_route("/reports/{path:path}", methods=["GET", "POST", "OPTIONS"], include_in_schema=False)
async def proxy_reports(request: Request, path: str):
    return await _reverse_proxy(request, upstream_path=f"/reports/{path}")


@app.api_route("/calculate", methods=["POST"], include_in_schema=False)
async def proxy_calculate(request: Request):
    return await _reverse_proxy(request, upstream_path="/calculate")


@app.api_route("/full-plan/{path:path}", methods=["POST", "GET"], include_in_schema=False)
async def proxy_full_plan(request: Request, path: str):
    return await _reverse_proxy(request, upstream_path=f"/full-plan/{path}")


@app.get("/preview", response_class=HTMLResponse, include_in_schema=False)
def ui_preview():
    if not PREVIEW_HTML.exists():
        return HTMLResponse("web/preview.html not found", status_code=500)
    return HTMLResponse(PREVIEW_HTML.read_text(encoding="utf-8"))


@app.get("/.well-known/appspecific/com.chrome.devtools.json", include_in_schema=False)
def chrome_devtools_probe():
    """静默处理 Chrome 的周期性探测请求。

    部分 Chrome 版本在打开 DevTools 时会访问该路径。
    返回 204 可以减少 404 日志噪音。
    """
    return Response(status_code=204)


# 放到文件靠后位置，确保上面的 /api/prescription* 等显式路由优先生效
app.mount("/api", backend_app)


if __name__ == "__main__":
    if not _is_port_free(HOST, PORT):
        pid = _netstat_pid(PORT)
        if AUTO_PORT:
            new_port = _pick_free_port(HOST, PORT + 1)
            logger.warning("port %s is occupied, auto-switch to %s", PORT, new_port)
            PORT = new_port
        else:
            logger.error("port %s is occupied, web_app cannot start", PORT)
            if pid:
                logger.info("occupied by PID=%s", pid)
            logger.info("temporary: $env:WEB_APP_PORT=19426; python web_app.py")
            logger.info("auto-port: $env:WEB_APP_AUTO_PORT=1; python web_app.py")
            raise SystemExit(1)
    uvicorn.run(app, host=HOST, port=PORT)
