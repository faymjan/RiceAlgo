from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import io
import logging
import mimetypes
import os
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from algorithm_runtime.runtime_identity import runtime_source_identity
from algorithm_runtime.tool_contract_v1 import (
    ToolContractError,
    build_result_envelope,
    get_manifest as get_tool_manifest,
    list_tools as list_tool_manifests,
    normalize_batch_request as normalize_tool_batch_request,
    normalize_request as normalize_tool_request,
)

# ---------------------------------------------------------------------------
# Service registry  (fallback config — overridden at runtime by /api/manifest)
# ---------------------------------------------------------------------------

SERVICES: list[dict[str, Any]] = [
    {
        "id": "cultivation",
        "name": "水稻栽培方案",
        "icon": "fa-seedling",
        "color": "emerald",
        "description": "根据品种、气象、土壤生成完整栽培施肥方案，输出 PDF 报告",
        "internal_base_url": "http://127.0.0.1:18001",
        "public_url": "https://cultivation.rice.vin",
        "key_apis": [
            {"method": "POST", "path": "/api/full-plan/pdf/save", "desc": "提交栽培方案任务（异步）"},
            {"method": "GET",  "path": "/api/progress/{task_id}", "desc": "查询任务进度"},
            {"method": "GET",  "path": "/api/download/pdf/{report_id}", "desc": "下载 PDF 报告"},
        ],
    },
    {
        "id": "rgb",
        "name": "RGB 施肥处方",
        "icon": "fa-camera",
        "color": "sky",
        "description": "基于无人机 RGB 影像，通过 VARI/PNC 指数反演长势，生成分区施肥处方图",
        "internal_base_url": "http://127.0.0.1:18256",
        "public_url": "https://rgb.rice.vin",
        "key_apis": [
            {"method": "POST", "path": "/api/start-prescription", "desc": "上传 RGB TIFF，提交处方任务"},
            {"method": "GET",  "path": "/api/progress/{task_id}", "desc": "查询任务进度"},
            {"method": "GET",  "path": "/api/download-zip/{task_basename}", "desc": "下载全部产物 ZIP"},
        ],
    },
    {
        "id": "uav",
        "name": "无人机多光谱施肥",
        "icon": "fa-helicopter",
        "color": "violet",
        "description": "基于无人机多光谱影像（R/G/RE/NIR），通过 NDRE/NDVI 反演，生成精准处方图",
        "internal_base_url": "http://127.0.0.1:18255",
        "public_url": "https://uav.rice.vin",
        "key_apis": [
            {"method": "POST", "path": "/api/start-prescription", "desc": "上传多光谱 TIFF，提交处方任务"},
            {"method": "GET",  "path": "/api/progress/{task_id}", "desc": "查询任务进度"},
            {"method": "GET",  "path": "/download/{rel_path}", "desc": "下载结果文件"},
        ],
    },
    {
        "id": "satellite",
        "name": "卫星施肥处方",
        "icon": "fa-satellite",
        "color": "amber",
        "description": "自动拉取 Sentinel-2 卫星影像，结合 AOI 区域生成处方图，支持定性/定量双模式",
        "internal_base_url": "http://127.0.0.1:24255",
        "public_url": "https://satellite.rice.vin",
        "key_apis": [
            {"method": "POST", "path": "/api/gen-rx-from-auto", "desc": "AOI + 日期范围，自动拉取卫星影像生成处方"},
            {"method": "GET",  "path": "/api/progress/{task_id}", "desc": "查询任务进度"},
            {"method": "GET",  "path": "/api/report/{task_id}", "desc": "获取任务报告"},
        ],
    },
    {
        "id": "rice-phenology",
        "name": "水稻生育期预测",
        "icon": "fa-calendar-days",
        "color": "teal",
        "description": "水稻生育期预测与关键发育节点推算，支持直播和移栽场景，输出出苗、分蘖、拔节、孕穗、抽穗、开花、灌浆、成熟等日期结果。",
        "internal_base_url": "http://127.0.0.1:19094",
        "public_url": "https://phenology.rice.vin",
        "key_apis": [
            {"method": "GET",  "path": "/api/health",   "desc": "健康检查，含 Java 就绪状态"},
            {"method": "GET",  "path": "/api/manifest", "desc": "算法描述、输入输出 schema、限制说明"},
            {"method": "POST", "path": "/api/predict",  "desc": "逐日气象 + 播种期 + 品种参数 → 10 个生育期日期"},
        ],
    },
]

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

logger = logging.getLogger(__name__)


@asynccontextmanager
async def platform_lifespan(_app: FastAPI):
    from algorithm_hub.platform_api import shutdown, startup

    await startup()
    try:
        yield
    finally:
        await shutdown()


app = FastAPI(
    title="Rice Canonical Algorithm Platform",
    version="1.0.0",
    docs_url="/docs",
    redoc_url=None,
    lifespan=platform_lifespan,
)

# The platform router is additive: existing /api/external and
# /api/tool-contract/v1 routes remain available during consumer migration.
from algorithm_hub.platform_api import router as platform_router  # noqa: E402

app.include_router(platform_router)


# ---------------------------------------------------------------------------
# Health + manifest check helpers
# ---------------------------------------------------------------------------

async def _fetch_json(client: httpx.AsyncClient, url: str, timeout: float = 3.0) -> tuple[int, Any, float]:
    """Return (status_code, parsed_body_or_None, latency_ms)."""
    t0 = time.monotonic()
    try:
        resp = await client.get(url, timeout=timeout)
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        try:
            body = resp.json()
        except Exception:
            body = None
        return resp.status_code, body, latency_ms
    except Exception:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        return 0, None, latency_ms


async def _check_one(client: httpx.AsyncClient, svc: dict[str, Any]) -> dict[str, Any]:
    base = svc["internal_base_url"].rstrip("/")

    # Fetch health, version, manifest concurrently
    (h_code, h_body, h_lat), (v_code, v_body, _), (m_code, m_body, _) = await asyncio.gather(
        _fetch_json(client, f"{base}/api/health"),
        _fetch_json(client, f"{base}/api/version"),
        _fetch_json(client, f"{base}/api/manifest"),
    )

    status = "online" if h_code == 200 else "offline"

    # Parse version
    version_data: dict[str, Any] | None = None
    if v_code == 200 and isinstance(v_body, dict):
        version_data = v_body.get("data") or v_body

    # Parse manifest
    manifest_data: dict[str, Any] | None = None
    manifest_status = "failed"
    manifest_error: str | None = None
    if m_code == 200 and isinstance(m_body, dict):
        manifest_data = m_body.get("data") or m_body
        manifest_status = "ok"
    elif m_code == 0:
        manifest_error = "connection refused"
        manifest_status = "fallback"
    else:
        manifest_error = f"HTTP {m_code}"
        manifest_status = "fallback"

    # Build display info: manifest wins over static registry fallback
    fb = svc  # fallback
    name = (manifest_data or {}).get("name") or fb["name"]
    description = fb["description"]
    service_type = (manifest_data or {}).get("service_type") or fb["id"]
    capabilities: list[str] = (manifest_data or {}).get("capabilities") or []
    input_mode: str = (manifest_data or {}).get("input_mode") or "unknown"
    start_endpoint: str = (manifest_data or {}).get("start_endpoint") or ""
    progress_endpoint: str = (manifest_data or {}).get("progress_endpoint") or ""
    result_endpoints: list[str] = (manifest_data or {}).get("result_endpoints") or []
    download_endpoints: list[str] = (manifest_data or {}).get("download_endpoints") or []
    output_files: list[str] = (manifest_data or {}).get("output_files") or []
    safety_notes: list[str] = (manifest_data or {}).get("safety_notes") or []

    # Build key_apis from manifest endpoints (for display), fall back to static
    if manifest_data and start_endpoint:
        key_apis = _manifest_to_key_apis(manifest_data, fb["key_apis"])
    else:
        key_apis = fb["key_apis"]

    return {
        "id": svc["id"],
        "name": name,
        "status": status,
        "latency_ms": h_lat if h_code == 200 else None,
        "internal_base_url": svc["internal_base_url"],
        "public_url": svc["public_url"],
        # version
        "version": version_data,
        # manifest
        "manifest": manifest_data,
        "manifest_status": manifest_status,
        "manifest_error": manifest_error,
        # display fields derived from manifest
        "service_type": service_type,
        "capabilities": capabilities,
        "input_mode": input_mode,
        "start_endpoint": start_endpoint,
        "progress_endpoint": progress_endpoint,
        "result_endpoints": result_endpoints,
        "download_endpoints": download_endpoints,
        "output_files": output_files,
        "safety_notes": safety_notes,
        "description": description,
        "key_apis": key_apis,
        # keep static fields for HTML builder
        "icon": svc["icon"],
        "color": svc["color"],
    }


def _manifest_to_key_apis(manifest: dict[str, Any], fallback: list[dict]) -> list[dict]:
    """Convert manifest endpoint strings to key_apis list format."""
    apis: list[dict] = []

    def _parse(raw: str) -> dict | None:
        parts = raw.strip().split(" ", 1)
        if len(parts) == 2:
            return {"method": parts[0].upper(), "path": parts[1], "desc": ""}
        return None

    start = manifest.get("start_endpoint") or ""
    progress = manifest.get("progress_endpoint") or ""
    results = manifest.get("result_endpoints") or []
    downloads = manifest.get("download_endpoints") or []

    descs = {
        "start": "启动任务",
        "progress": "查询任务进度",
        "result": "获取结果",
        "download": "下载产物",
    }

    for raw, desc_key in [(start, "start"), (progress, "progress")]:
        if raw:
            a = _parse(raw)
            if a:
                a["desc"] = descs[desc_key]
                apis.append(a)

    for raw in (results + downloads)[:2]:
        a = _parse(raw)
        if a:
            a["desc"] = descs["download"] if "download" in raw.lower() else descs["result"]
            if a not in apis:
                apis.append(a)

    return apis or fallback


def _version_to_string(version_data: Any) -> str | None:
    if isinstance(version_data, dict):
        value = version_data.get("version") or version_data.get("service_version")
        return str(value) if value is not None else None
    if version_data is None:
        return None
    return str(version_data)


def _get_runtime_store():
    from algorithm_runtime import get_runtime_store

    return get_runtime_store()


async def _persist_algorithm_services(services: list[dict[str, Any]]) -> None:
    """Best-effort side write to rice_algorithm_runtime.algorithm_services."""
    if not os.getenv("ALGORITHM_RUNTIME_DATABASE_URL", "").strip():
        return

    try:
        from algorithm_runtime import sanitize_runtime_json

        store = _get_runtime_store()
        if not store.enabled:
            return

        for svc in services:
            try:
                manifest = svc.get("manifest")
                if not isinstance(manifest, dict):
                    manifest = None
                await asyncio.wait_for(
                    store.upsert_service(
                        algorithm_id=str(svc["id"]),
                        service_name=str(svc["name"]),
                        service_type=svc.get("service_type"),
                        base_url=svc.get("internal_base_url"),
                        version=_version_to_string(svc.get("version")),
                        manifest_json=sanitize_runtime_json(manifest),
                        health_status=svc.get("status") or "unknown",
                    ),
                    timeout=2.0,
                )
            except Exception as exc:
                logger.warning(
                    "Algorithm runtime DB service write failed for %s: %s",
                    svc.get("id"),
                    exc,
                )
    except Exception as exc:
        logger.warning("Algorithm runtime DB service registry disabled: %s", exc)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def hub_health():
    return JSONResponse({"code": 200, "data": {"ok": True}, "msg": "algorithm_hub 运行正常"})


@app.get("/api/services")
async def services_status():
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(*[_check_one(client, s) for s in SERVICES])
    await _persist_algorithm_services(list(results))
    online = sum(1 for r in results if r["status"] == "online")
    return JSONResponse({
        "code": 200,
        "data": {
            "services": list(results),
            "summary": {"total": len(SERVICES), "online": online, "offline": len(SERVICES) - online},
        },
        "msg": "success",
    })


# ---------------------------------------------------------------------------
# External API — authentication
# ---------------------------------------------------------------------------

def _configured_legacy_keys() -> set[str]:
    return {
        value
        for name in (
            "RICE_EXTERNAL_API_KEY",
            "SMART_RICE_PLATFORM_API_KEY",
            "RICE_AGENT_PLATFORM_API_KEY",
        )
        if (value := os.environ.get(name, "").strip())
    }


@app.middleware("http")
async def production_legacy_surface_auth(request: Request, call_next):
    """Prevent legacy Hub routes from bypassing the production auth boundary."""
    production = os.environ.get("SMART_ENV", "development").strip().lower() == "production"
    path = request.url.path
    legacy_surface = path == "/" or (path.startswith("/api/") and path != "/api/health")
    if production and legacy_surface:
        configured = _configured_legacy_keys()
        if not configured:
            return JSONResponse(
                status_code=503,
                content={
                    "code": 503,
                    "error_code": "SERVICE_AUTH_NOT_CONFIGURED",
                    "error_message": "Service authentication unavailable",
                },
            )
        if (request.headers.get("x-api-key") or "") not in configured:
            return JSONResponse(
                status_code=401,
                content={
                    "code": 401,
                    "error_code": "UNAUTHORIZED",
                    "error_message": "Invalid or missing X-API-Key",
                },
            )
    return await call_next(request)


def _require_external_api_key(x_api_key: str | None = Header(default=None, alias="x-api-key")) -> str:
    """Validate legacy routes with explicit or consumer Platform keys.

    Development keeps the historical open mode when no key exists. Production
    always fails closed and reuses the consumer keys during migration.
    """
    configured = _configured_legacy_keys()
    production = os.environ.get("SMART_ENV", "development").strip().lower() == "production"
    if production and not configured:
        raise HTTPException(
            status_code=503,
            detail={
                "code": 503,
                "error_code": "SERVICE_AUTH_NOT_CONFIGURED",
                "error_message": "Service authentication unavailable",
            },
        )
    if configured and x_api_key not in configured:
        raise HTTPException(
            status_code=401,
            detail={
                "code": 401,
                "error_code": "UNAUTHORIZED",
                "error_message": "Invalid or missing X-API-Key",
            },
        )
    if not configured:
        logger.warning("RICE_EXTERNAL_API_KEY not set — external API running in open mode")
    return x_api_key or ""


# ---------------------------------------------------------------------------
# External API — capability manifest
# ---------------------------------------------------------------------------

_EXTERNAL_CAPABILITIES: list[dict[str, Any]] = [
    {
        "algorithm_key": "rice_cultivation_plan",
        "canonical_tool_id": "cultivation",
        "display_name": "水稻栽培方案",
        "description": "根据品种、气象、土壤生成完整栽培施肥方案，输出 PDF 报告",
        "execution_mode": "async",
        "base_url": next(s["public_url"] for s in SERVICES if s["id"] == "cultivation"),
        "submit_endpoint": "POST /api/full-plan/pdf/save",
        "status_endpoint": "GET /api/progress/{task_id}",
        "result_endpoint": "GET /api/download/pdf/{report_id}",
        "numeric_result_allowed": False,
        "review_required": True,
        "recommended_for_current_round": True,
        "note": "四个核心异步任务能力之一；本轮外部对接优先覆盖",
    },
    {
        "algorithm_key": "rgb_fertilizer_prescription",
        "canonical_tool_id": "rgb_fertilization",
        "display_name": "RGB 影像施肥处方",
        "description": "基于无人机 RGB 影像，通过 VARI/PNC 指数反演长势，生成分区施肥处方图",
        "execution_mode": "async",
        "base_url": next(s["public_url"] for s in SERVICES if s["id"] == "rgb"),
        "submit_endpoint": "POST /api/start-prescription",
        "status_endpoint": "GET /api/progress/{task_id}",
        "result_endpoint": "GET /api/download-zip/{task_id}",
        "numeric_result_allowed": False,
        "review_required": True,
        "recommended_for_current_round": True,
        "note": "四个核心异步任务能力之一；本轮外部对接优先覆盖",
    },
    {
        "algorithm_key": "uav_multispectral_fertilizer_prescription",
        "canonical_tool_id": "multispectral_fertilization",
        "display_name": "无人机多光谱施肥处方",
        "description": "基于无人机多光谱影像（R/G/RE/NIR），通过 NDRE/NDVI 反演，生成精准处方图",
        "execution_mode": "async",
        "base_url": next(s["public_url"] for s in SERVICES if s["id"] == "uav"),
        "submit_endpoint": "POST /api/start-prescription",
        "status_endpoint": "GET /api/progress/{task_id}",
        "result_endpoint": "GET /download/{rel_path}",
        "numeric_result_allowed": False,
        "review_required": True,
        "recommended_for_current_round": True,
        "note": "四个核心异步任务能力之一；本轮外部对接优先覆盖",
    },
    {
        "algorithm_key": "satellite_fertilizer_prescription",
        "canonical_tool_id": "satellite_fertilization",
        "display_name": "卫星遥感施肥处方",
        "description": "自动拉取 Sentinel-2 卫星影像，结合 AOI 区域生成处方图，支持定性/定量双模式",
        "execution_mode": "async",
        "base_url": next(s["public_url"] for s in SERVICES if s["id"] == "satellite"),
        "submit_endpoint": "POST /api/gen-rx-from-auto",
        "status_endpoint": "GET /api/progress/{task_id}",
        "result_endpoint": "GET /api/report/{task_id}",
        "numeric_result_allowed": False,
        "review_required": True,
        "recommended_for_current_round": True,
        "note": "四个核心异步任务能力之一；本轮外部对接优先覆盖",
    },
    {
        "algorithm_key": "rice_phenology_prediction",
        "canonical_tool_id": "phenology",
        "display_name": "水稻生育期预测",
        "description": "水稻生育期预测与关键发育节点推算，支持直播/移栽场景，输出 10 个生育期日期",
        "execution_mode": "sync",
        "base_url": None,  # Hub is the gateway; internal service URL is not exposed
        "hub_endpoint": "POST /api/external/phenology/predict",
        "submit_endpoint": "POST /api/external/phenology/predict",
        "status_endpoint": None,
        "result_endpoint": None,
        "numeric_result_allowed": False,
        "review_required": True,
        "recommended_for_current_round": False,
        "note": (
            "同步轻量能力；统一通过 algorithm_hub 代理调用（POST /api/external/phenology/predict）。"
            "第一阶段不强制写入 algorithm runtime DB，结果不视为 rice_agent_system 业务侧可信 result_id。"
            "本轮外部系统可暂不接入。"
        ),
    },
]


def _canonical_tool_manifests() -> list[dict[str, Any]]:
    identity = runtime_source_identity(__file__)
    return list_tool_manifests(algorithm_commit=str(identity["source_commit"]))


def _canonical_registry_payload() -> dict[str, Any]:
    tools = _canonical_tool_manifests()
    return {
        "tool_contract_version": "1",
        "total": len(tools),
        "tools": tools,
        "legacy_capabilities": _EXTERNAL_CAPABILITIES,
    }


# ---------------------------------------------------------------------------
# External API — human-readable documentation page
# ---------------------------------------------------------------------------

def _build_external_docs_html(base_url: str) -> str:
    cultivation_base = next(
        (c["base_url"] for c in _EXTERNAL_CAPABILITIES if c["algorithm_key"] == "rice_cultivation_plan"),
        "https://cultivation.rice.vin",
    )
    satellite_base = next(
        (c["base_url"] for c in _EXTERNAL_CAPABILITIES if c["algorithm_key"] == "satellite_fertilizer_prescription"),
        "https://satellite.rice.vin",
    )

    cultivation_payload = """{
  "base_info": {
    "variety": "南粳46",
    "planting_mode": "transplanting",
    "target_yield": 650,
    "field_area": 5.0
  },
  "fertilizer": {"base_n": 40, "tillering_n": 30, "panicle_n": 30},
  "weather": {"provider": "visual_crossing", "lat": 31.36, "lon": 119.82}
}"""

    phenology_payload = """{
  "weather": {
    "dates": ["2026-06-01", "2026-06-02", "..."],
    "tmax": [29, 30, 31, "..."],
    "tmin": [21, 22, 22, "..."]
  },
  "dates": {"sowing_date": "2026-06-01", "transplanting_date": null},
  "variety_params": {
    "params": [2.0, 31.3, 30.0, 15.0, 0.5, 60.0, 35.0, 5.0, 1.0, 0.0, 0.0]
  },
  "metadata": {
    "region": "江苏", "year": 2026,
    "rice_type": "direct_seeded",
    "parameter_status": "needs_parameter_confirmation"
  }
}"""

    python_example = '''import time, requests

HUB = "{base_url}"
CULTIVATION = "{cultivation_base}"
KEY = "YOUR_API_KEY"          # 替换为平台方提供的 X-API-Key

sess = requests.Session()
sess.headers["X-API-Key"] = KEY

# 1. 获取能力清单
caps = sess.get(f"{{HUB}}/api/external/algorithms").json()["data"]["capabilities"]

# 2. 提交栽培任务（异步）
payload = {{
    "base_info": {{"variety": "南粳46", "planting_mode": "transplanting",
                  "target_yield": 650, "field_area": 5.0}},
    "fertilizer": {{"base_n": 40, "tillering_n": 30, "panicle_n": 30}},
    "weather": {{"provider": "visual_crossing", "lat": 31.36, "lon": 119.82}},
}}
r = sess.post(f"{{CULTIVATION}}/api/full-plan/pdf/save", json=payload)
task_id = r.json()["data"]["task_id"]

# 3. 轮询进度
while True:
    prog = sess.get(f"{{CULTIVATION}}/api/progress/{{task_id}}").json()
    status = prog["data"]["status"]
    if status == "succeeded":
        break
    if status == "failed":
        raise RuntimeError(prog["data"].get("error_message"))
    time.sleep(5)

# 4. 结果摘要 + artifact 列表（job_id 通过 algorithm-tasks 接口获取）
result = sess.get(f"{{HUB}}/api/external/algorithm-results/JOB_ID").json()
for art in result["data"]["artifacts"]:
    if art.get("is_primary"):
        dl = sess.get(f"{{HUB}}{{art['public_download_path']}}", stream=True)
        with open(art["file_name"], "wb") as f:
            for chunk in dl.iter_content(65536):
                f.write(chunk)

# 5. 生育期预测（同步，可选）
pheno = sess.post(f"{{HUB}}/api/external/phenology/predict", json={{
    "weather": {{"dates": ["2026-06-01", ...], "tmax": [29.0, ...], "tmin": [21.0, ...]}},
    "dates": {{"sowing_date": "2026-06-01", "transplanting_date": None}},
    "variety_params": {{"params": [2.0, 31.3, 30.0, 15.0, 0.5, 60.0, 35.0, 5.0, 1.0, 0.0, 0.0]}},
    "metadata": {{"region": "江苏", "rice_type": "direct_seeded",
                  "parameter_status": "needs_parameter_confirmation"}},
}})
print(pheno.json()["data"]["result"]["phenology_dates"])'''.format(
        base_url=base_url, cultivation_base=cultivation_base,
    )

    return """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>水稻算法平台 · 外部接入文档</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;max-width:960px;margin:0 auto;padding:2rem 1.5rem;color:#1a1a2e;background:#fafafa;line-height:1.65}}
h1{{color:#14532d;border-bottom:3px solid #22c55e;padding-bottom:.5rem;margin-bottom:.25rem}}
h2{{color:#15803d;margin-top:2.5rem;border-left:4px solid #4ade80;padding-left:.75rem}}
h3{{color:#166534;margin-top:1.25rem}}
.sub{{color:#6b7280;font-size:1rem;margin-bottom:2rem}}
table{{border-collapse:collapse;width:100%;margin:1rem 0;font-size:.92em}}
th,td{{border:1px solid #bbf7d0;padding:.5rem .75rem;text-align:left;vertical-align:top}}
th{{background:#dcfce7;font-weight:600}}
tr:nth-child(even) td{{background:#f0fdf4}}
code{{background:#ecfdf5;color:#065f46;padding:.15rem .35rem;border-radius:3px;font-family:'Fira Code',Consolas,monospace;font-size:.88em}}
pre{{background:#0f1a0f;color:#86efac;padding:1rem 1.25rem;border-radius:8px;overflow-x:auto;font-size:.83em;font-family:'Fira Code',Consolas,monospace;line-height:1.5;margin:.75rem 0}}
.steps{{list-style:none;padding:0;margin:1rem 0}}
.steps li{{display:flex;gap:1rem;align-items:flex-start;margin-bottom:.75rem}}
.n{{background:#16a34a;color:#fff;border-radius:50%;min-width:1.75rem;height:1.75rem;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:.85rem;flex-shrink:0}}
.note{{background:#fefce8;border-left:4px solid #eab308;padding:.75rem 1rem;border-radius:0 6px 6px 0;margin:1rem 0;font-size:.92em}}
.warn{{background:#fff7ed;border-left:4px solid #f97316;padding:.75rem 1rem;border-radius:0 6px 6px 0;margin:1rem 0;font-size:.92em}}
.get{{display:inline-block;background:#dbeafe;color:#1e40af;padding:.15rem .45rem;border-radius:3px;font-size:.8em;font-weight:700;font-family:monospace}}
.post{{display:inline-block;background:#fef9c3;color:#92400e;padding:.15rem .45rem;border-radius:3px;font-size:.8em;font-weight:700;font-family:monospace}}
footer{{margin-top:3rem;padding-top:1rem;border-top:1px solid #d1fae5;color:#6b7280;font-size:.85em}}
</style>
</head>
<body>
<h1>🌾 水稻算法平台 &middot; 外部接入文档</h1>
<p class="sub">统一算法能力外部 HTTP API &nbsp;&mdash;&nbsp; Base URL: <code>{base_url}</code></p>

<h2>1. 快速接入流程</h2>
<ul class="steps">
  <li><span class="n">1</span><div>联系平台方获取 <code>X-API-Key</code> 和正式 Base URL</div></li>
  <li><span class="n">2</span><div>调用 <code>GET /api/external/algorithms</code> 获取五算法能力清单，获取各算法服务地址</div></li>
  <li><span class="n">3</span><div>向对应算法服务提交任务（JSON 或 multipart），获得 <code>task_id</code></div></li>
  <li><span class="n">4</span><div>轮询 <code>GET /api/progress/{{task_id}}</code>，等待 <code>status=succeeded</code></div></li>
  <li><span class="n">5</span><div>调用 Hub 接口查询结果摘要、下载文件；生育期可直接 POST Hub 获得同步结果</div></li>
</ul>
<div class="note">&#9432;&nbsp; 生育期预测（rice_phenology_prediction）为同步接口，POST 即返回结果，无需轮询。</div>

<h2>2. Hub 接口清单</h2>
<table>
<tr><th>方法</th><th>路径</th><th>说明</th><th>需要 Key</th></tr>
<tr><td><span class="get">GET</span></td><td><code>/api/external/algorithms</code></td><td>五算法统一能力清单</td><td>是</td></tr>
<tr><td><span class="get">GET</span></td><td><code>/api/external/algorithm-tasks/{{job_id}}</code></td><td>Hub DB 任务状态查询</td><td>是</td></tr>
<tr><td><span class="get">GET</span></td><td><code>/api/external/algorithm-results/{{job_id}}</code></td><td>结果摘要 + artifact 列表</td><td>是</td></tr>
<tr><td><span class="get">GET</span></td><td><code>/api/external/algorithm-artifacts/{{artifact_id}}/download</code></td><td>受控文件下载（流式）</td><td>是</td></tr>
<tr><td><span class="post">POST</span></td><td><code>/api/external/phenology/predict</code></td><td>生育期预测（同步，Hub 代理）</td><td>是</td></tr>
<tr><td><span class="get">GET</span></td><td><code>/api/health</code></td><td>Hub 健康检查</td><td>否</td></tr>
<tr><td><span class="get">GET</span></td><td><code>/api/external/docs</code></td><td>本文档页</td><td>否</td></tr>
</table>

<h3>各算法服务接口（任务提交与进度）</h3>
<table>
<tr><th>算法</th><th>提交接口</th><th>进度查询</th><th>提交方式</th></tr>
<tr><td>水稻栽培方案</td><td><code>POST /api/full-plan/pdf/save</code></td><td><code>GET /api/progress/{{task_id}}</code></td><td>JSON</td></tr>
<tr><td>RGB 施肥处方</td><td><code>POST /api/start-prescription</code></td><td><code>GET /api/progress/{{task_id}}</code></td><td>multipart/form-data</td></tr>
<tr><td>无人机多光谱</td><td><code>POST /api/start-prescription</code></td><td><code>GET /api/progress/{{task_id}}</code></td><td>multipart/form-data</td></tr>
<tr><td>卫星遥感处方</td><td><code>POST /api/gen-rx-from-auto</code></td><td><code>GET /api/progress/{{task_id}}</code></td><td>JSON</td></tr>
</table>

<h2>3. curl 示例</h2>

<h3>获取算法清单</h3>
<pre>curl -H "X-API-Key: YOUR_API_KEY" \\
     {base_url}/api/external/algorithms</pre>

<h3>提交栽培方案任务（JSON）</h3>
<pre>curl -X POST \\
     -H "X-API-Key: YOUR_API_KEY" \\
     -H "Content-Type: application/json" \\
     -d '{cultivation_payload}' \\
     {cultivation_base}/api/full-plan/pdf/save</pre>

<h3>查询任务进度</h3>
<pre>curl -H "X-API-Key: YOUR_API_KEY" \\
     {cultivation_base}/api/progress/TASK_ID</pre>

<h3>结果摘要 + artifact 列表</h3>
<pre>curl -H "X-API-Key: YOUR_API_KEY" \\
     {base_url}/api/external/algorithm-results/JOB_ID</pre>

<h3>下载 artifact 文件</h3>
<pre>curl -H "X-API-Key: YOUR_API_KEY" \\
     -o report.pdf \\
     {base_url}/api/external/algorithm-artifacts/ARTIFACT_ID/download</pre>

<h3>生育期预测（同步）</h3>
<pre>curl -X POST \\
     -H "X-API-Key: YOUR_API_KEY" \\
     -H "Content-Type: application/json" \\
     -d '{phenology_payload}' \\
     {base_url}/api/external/phenology/predict</pre>

<h2>4. Python 示例</h2>
<pre>{python_example}</pre>

<h2>5. 错误码</h2>
<table>
<tr><th>HTTP</th><th>error_code</th><th>说明</th></tr>
<tr><td>401</td><td><code>UNAUTHORIZED</code></td><td>X-API-Key 无效或缺失</td></tr>
<tr><td>404</td><td><code>TASK_NOT_FOUND</code></td><td>job_id 不存在</td></tr>
<tr><td>404</td><td><code>RESULT_NOT_FOUND</code></td><td>任务未完成或无结果记录</td></tr>
<tr><td>404</td><td><code>ARTIFACT_NOT_FOUND</code></td><td>artifact_id 不存在</td></tr>
<tr><td>503</td><td><code>DATABASE_NOT_CONFIGURED</code></td><td>Hub runtime DB 未配置（联系平台方）</td></tr>
<tr><td>503</td><td><code>PHENOLOGY_SERVICE_NOT_CONFIGURED</code></td><td>生育期服务未配置（联系平台方）</td></tr>
<tr><td>503</td><td><code>PHENOLOGY_SERVICE_UNAVAILABLE</code></td><td>生育期服务暂不可用，稍后重试</td></tr>
<tr><td>503</td><td><code>PHENOLOGY_SERVICE_TIMEOUT</code></td><td>生育期服务响应超时</td></tr>
</table>

<h2>6. 安全边界</h2>
<div class="warn">
<strong>外部系统须遵守以下约定：</strong>
<ul style="margin:.5rem 0 0 0">
<li>不得直接连接平台内部 PostgreSQL 数据库</li>
<li>API 响应中不含内部存储地址或服务器原始文件路径</li>
<li>文件下载只能通过 <code>artifact_id</code>，不能指定文件路径</li>
<li>failed 状态的任务不会被包装成 success 返回</li>
<li><code>numeric_result_allowed=false</code> 的结果需人工审核后使用</li>
<li>生育期同步结果不视为业务系统（rice_agent_system）的可信 result_id</li>
</ul>
</div>

<footer>水稻算法平台 &middot; algorithm_hub v0.2.0 &middot; 本页面不含真实密钥或内部地址 &middot; <a href="/docs">Swagger 文档</a></footer>
</body>
</html>""".format(
        base_url=base_url,
        cultivation_base=cultivation_base,
        cultivation_payload=cultivation_payload.replace("'", "&#39;"),
        phenology_payload=phenology_payload.replace("'", "&#39;"),
        python_example=python_example,
    )


@app.get("/api/external/docs", tags=["external"], response_class=HTMLResponse)
async def external_docs(request: Request):
    """Human-readable integration documentation page.

    No API key required — suitable for sharing with external teams.
    Page content contains placeholder keys only; no real credentials or
    internal addresses are included.
    """
    base = str(request.base_url).rstrip("/")
    return HTMLResponse(_build_external_docs_html(base), media_type="text/html; charset=utf-8")


@app.get("/api/external/manifest", tags=["external"])
async def external_manifest(_key: str = Depends(_require_external_api_key)):
    """Return the unified algorithm capability manifest for external systems.

    All five algorithm capabilities are listed.  External departments integrating
    this round should implement the four async capabilities marked
    recommended_for_current_round=true.  The phenology sync capability is
    available but optional for this round.
    """
    return JSONResponse({
        "code": 200,
        "data": {
            "manifest_version": "1.0",
            "tool_contract_version": "1",
            "tools": _canonical_tool_manifests(),
            "total": len(_EXTERNAL_CAPABILITIES),
            "async_count": sum(1 for c in _EXTERNAL_CAPABILITIES if c["execution_mode"] == "async"),
            "sync_count": sum(1 for c in _EXTERNAL_CAPABILITIES if c["execution_mode"] == "sync"),
            "capabilities": _EXTERNAL_CAPABILITIES,
            "artifact_download_base": "/api/external/algorithm-artifacts/{artifact_id}/download",
            "security_boundaries": [
                "External systems must not connect to PostgreSQL directly",
                "响应不会包含内部存储地址或服务器原始文件路径",
                "artifact_id-based download only; no direct file path access",
                "failed jobs are never wrapped as success",
                "numeric_result_allowed=false results require human review before use",
            ],
        },
        "msg": "success",
    })


@app.get("/api/tool-contract/v1/tools", tags=["tool-contract-v1"])
async def list_unified_tools(_key: str = Depends(_require_external_api_key)):
    """List all five canonical tool manifests."""
    return JSONResponse({"code": 200, "data": _canonical_registry_payload(), "msg": "success"})


@app.get("/api/tool-contract/v1/tools/{tool_id}/manifest", tags=["tool-contract-v1"])
async def get_unified_tool_manifest(tool_id: str, _key: str = Depends(_require_external_api_key)):
    """Resolve canonical or legacy tool IDs to one V1 manifest."""
    try:
        identity = runtime_source_identity(__file__)
        manifest = get_tool_manifest(tool_id, algorithm_commit=str(identity["source_commit"]))
    except ToolContractError as exc:
        raise HTTPException(status_code=404, detail=exc.as_error()["error"])
    return JSONResponse({"code": 200, "data": manifest, "msg": "success"})


@app.post("/api/tool-contract/v1/tools/{tool_id}/normalize-request", tags=["tool-contract-v1"])
async def normalize_unified_tool_request(
    tool_id: str,
    request_payload: dict[str, Any],
    _key: str = Depends(_require_external_api_key),
):
    """Validate/normalize an envelope only; this endpoint does not start a task."""
    try:
        normalized = normalize_tool_request(request_payload, tool_id=tool_id)
    except ToolContractError as exc:
        raise HTTPException(status_code=422, detail=exc.as_error()["error"])
    return JSONResponse({"code": 200, "data": normalized, "msg": "validated; task not submitted"})


@app.post("/api/tool-contract/v1/tools/{tool_id}/normalize-batch", tags=["tool-contract-v1"])
async def normalize_unified_tool_batch_request(
    tool_id: str,
    request_payload: dict[str, Any],
    _key: str = Depends(_require_external_api_key),
):
    """Validate canonical batch input only; child tasks are never started here."""
    try:
        normalized = normalize_tool_batch_request(request_payload, tool_id=tool_id)
    except ToolContractError as exc:
        error = exc.as_error()["error"]
        if isinstance(exc.detail, dict) and exc.detail.get("code"):
            error["code"] = exc.detail["code"]
            error["detail"] = {**error.get("detail", {}), **exc.detail}
        raise HTTPException(status_code=422, detail=error)
    return JSONResponse({"code": 200, "data": normalized, "msg": "validated; batch not submitted"})


# ---------------------------------------------------------------------------
# External API — artifact download
# ---------------------------------------------------------------------------

async def _query_artifact_from_db(artifact_id: str) -> dict[str, Any] | None:
    """Query artifact metadata from algorithm_runtime DB.

    Returns a dict with internal fields (including storage_uri).
    Callers must never expose storage_uri or raw paths to external clients.
    """
    try:
        import algorithm_runtime.db as _db
        if not _db._db_available or not _db._async_session_factory:
            return None
        from sqlalchemy import text
        async with _db._async_session_factory() as session:
            result = await session.execute(
                text("""
                    SELECT a.artifact_id, a.job_id, a.algorithm_key,
                           a.artifact_type, a.file_name, a.mime_type,
                           a.size_bytes, a.storage_uri, a.public_download_path,
                           j.status AS job_status
                    FROM alg.algorithm_artifacts a
                    JOIN alg.algorithm_jobs j ON j.job_id = a.job_id
                    WHERE a.artifact_id = :aid
                """),
                {"aid": artifact_id},
            )
            row = result.fetchone()
            if row is None:
                return None
            return {
                "artifact_id": str(row[0]),
                "job_id": str(row[1]),
                "algorithm_key": str(row[2]),
                "artifact_type": str(row[3]) if row[3] else None,
                "file_name": str(row[4]) if row[4] else None,
                "mime_type": str(row[5]) if row[5] else None,
                "size_bytes": row[6],
                "storage_uri": str(row[7]) if row[7] else None,   # INTERNAL — never expose
                "public_download_path": str(row[8]) if row[8] else None,
                "job_status": str(row[9]) if row[9] else None,
            }
    except Exception as exc:
        logger.warning("Artifact DB query failed for artifact_id=%s: %s", artifact_id, exc)
        return None


@app.get("/api/external/algorithm-artifacts/{artifact_id}/download", tags=["external"])
async def download_artifact(
    artifact_id: str,
    _key: str = Depends(_require_external_api_key),
):
    """Stream an algorithm output artifact by artifact_id.

    The artifact_id must correspond to a succeeded job in the algorithm runtime
    database.  The response streams the file bytes with the correct MIME type.

    Security guarantees:
    - storage_uri (internal filesystem path) is never included in any response
      header or body
    - Only artifacts from succeeded jobs are served; failed or running jobs
      return 404
    - Requires valid X-API-Key header
    """
    # Check DB availability
    db_url = (
        os.environ.get("RICE_ALGORITHMS_DATABASE_URL", "").strip()
        or os.environ.get("ALGORITHM_RUNTIME_DATABASE_URL", "").strip()
    )
    if not db_url:
        raise HTTPException(
            status_code=503,
            detail={
                "code": 503,
                "error_code": "DATABASE_NOT_CONFIGURED",
                "error_message": "Algorithm runtime database is not configured on this server",
            },
        )

    artifact = await _query_artifact_from_db(artifact_id)
    if artifact is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": 404,
                "error_code": "ARTIFACT_NOT_FOUND",
                "error_message": f"Artifact {artifact_id} not found",
            },
        )

    if artifact["job_status"] != "succeeded":
        raise HTTPException(
            status_code=404,
            detail={
                "code": 404,
                "error_code": "ARTIFACT_NOT_AVAILABLE",
                "error_message": "Artifact is not available: associated job has not succeeded",
            },
        )

    storage_uri = artifact.get("storage_uri")
    if not storage_uri:
        raise HTTPException(
            status_code=404,
            detail={
                "code": 404,
                "error_code": "ARTIFACT_STORAGE_MISSING",
                "error_message": "Artifact storage location is not recorded",
            },
        )

    mime_type = artifact.get("mime_type") or "application/octet-stream"
    file_name = artifact.get("file_name") or storage_uri.rsplit("/", 1)[-1] or "download"

    try:
        from algorithm_runtime.artifact_storage import open_artifact_stream
        stream = open_artifact_stream(storage_uri)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404,
            detail={
                "code": 404,
                "error_code": "ARTIFACT_FILE_MISSING",
                "error_message": "Artifact file not found on server storage",
            },
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=501,
            detail={
                "code": 501,
                "error_code": "OBJECT_STORAGE_NOT_CONFIGURED",
                "error_message": str(exc),
            },
        )
    except Exception as exc:
        logger.warning("Failed to open artifact stream artifact_id=%s: %s", artifact_id, exc)
        raise HTTPException(
            status_code=503,
            detail={
                "code": 503,
                "error_code": "ARTIFACT_STREAM_ERROR",
                "error_message": "Failed to open artifact for download",
            },
        )

    # Best-effort: log download event
    asyncio.ensure_future(_log_download_event(artifact_id=artifact_id, job_id=artifact["job_id"]))

    headers = {
        "Content-Disposition": f'attachment; filename="{file_name}"',
        "X-Artifact-Id": artifact_id,
        "X-Algorithm-Key": artifact["algorithm_key"],
        # storage_uri intentionally absent from all response headers
    }
    if artifact.get("size_bytes"):
        headers["Content-Length"] = str(artifact["size_bytes"])

    return StreamingResponse(stream, media_type=mime_type, headers=headers)


async def _log_download_event(*, artifact_id: str, job_id: str) -> None:
    """Best-effort write to alg.artifact_download_events. Never raises."""
    try:
        import algorithm_runtime.db as _db
        if not _db._db_available or not _db._async_session_factory:
            return
        from sqlalchemy import text
        async with _db._async_session_factory() as session:
            async with session.begin():
                await session.execute(
                    text("""
                        INSERT INTO alg.artifact_download_events
                            (artifact_id, job_id, download_status)
                        VALUES (:aid, :jid, 'success')
                    """),
                    {"aid": artifact_id, "jid": job_id},
                )
    except Exception as exc:
        logger.debug("Download event log failed: %s", exc)


# ---------------------------------------------------------------------------
# External API — algorithm task / result query (DB-backed)
# ---------------------------------------------------------------------------

async def _query_job_from_db(job_id: str) -> dict[str, Any] | None:
    """Query job lifecycle fields. Never exposes internal storage paths."""
    try:
        import algorithm_runtime.db as _db
        if not _db._db_available or not _db._async_session_factory:
            return None
        from sqlalchemy import text
        async with _db._async_session_factory() as session:
            r = await session.execute(
                text("""
                    SELECT job_id, algorithm_key, status, progress_percent,
                           external_task_id, external_report_id,
                           started_at, completed_at, failed_at,
                           error_code, error_message,
                           created_at, updated_at
                    FROM alg.algorithm_jobs WHERE job_id = :jid
                """),
                {"jid": job_id},
            )
            row = r.fetchone()
            if row is None:
                return None
            return {
                "job_id": str(row[0]),
                "algorithm_key": str(row[1]),
                "status": str(row[2]),
                "progress_percent": row[3],
                "external_task_id": row[4],
                "external_report_id": row[5],
                "started_at": row[6].isoformat() if row[6] else None,
                "completed_at": row[7].isoformat() if row[7] else None,
                "failed_at": row[8].isoformat() if row[8] else None,
                "error_code": row[9],
                "error_message": row[10],
                "submitted_at": row[11].isoformat() if row[11] else None,
                "updated_at": row[12].isoformat() if row[12] else None,
            }
    except Exception as exc:
        logger.warning("Job DB query failed for job_id=%s: %s", job_id, exc)
        return None


async def _query_result_from_db(job_id: str) -> dict[str, Any] | None:
    """Query result summary + artifact list. Strips all storage_uri fields."""
    try:
        import algorithm_runtime.db as _db
        if not _db._db_available or not _db._async_session_factory:
            return None
        from sqlalchemy import text
        async with _db._async_session_factory() as session:
            rr = await session.execute(
                text("""
                    SELECT algorithm_result_id, algorithm_key, result_type,
                           result_summary_json, numeric_result_allowed, review_required,
                           confidence_level, blocked_actions, limitations, created_at
                    FROM alg.algorithm_results WHERE job_id = :jid LIMIT 1
                """),
                {"jid": job_id},
            )
            result_row = rr.fetchone()
            if result_row is None:
                return None

            result_id = str(result_row[0])

            # Artifacts: select only external-safe columns; never include storage_uri
            ar = await session.execute(
                text("""
                    SELECT artifact_id, artifact_type, file_name, mime_type,
                           size_bytes, checksum_sha256, is_primary
                    FROM alg.algorithm_artifacts
                    WHERE job_id = :jid
                    ORDER BY is_primary DESC, created_at
                """),
                {"jid": job_id},
            )
            artifacts = [
                {
                    "artifact_id": str(a[0]),
                    "artifact_type": a[1],
                    "file_name": a[2],
                    "mime_type": a[3],
                    "size_bytes": a[4],
                    "checksum_sha256": a[5],
                    "is_primary": a[6],
                    "public_download_path": f"/api/external/algorithm-artifacts/{a[0]}/download",
                    # storage_uri intentionally absent
                }
                for a in ar.fetchall()
            ]

            blocked = result_row[7]
            limits = result_row[8]
            return {
                "algorithm_result_id": result_id,
                "algorithm_key": str(result_row[1]),
                "result_type": result_row[2],
                "result_summary": result_row[3] if isinstance(result_row[3], dict) else {},
                "numeric_result_allowed": result_row[4],
                "review_required": result_row[5],
                "confidence_level": result_row[6],
                "blocked_actions": blocked if isinstance(blocked, list) else [],
                "limitations": limits if isinstance(limits, list) else [],
                "artifacts": artifacts,
                "created_at": result_row[9].isoformat() if result_row[9] else None,
            }
    except Exception as exc:
        logger.warning("Result DB query failed for job_id=%s: %s", job_id, exc)
        return None


def _db_required_or_503():
    db_url = (
        os.environ.get("RICE_ALGORITHMS_DATABASE_URL", "").strip()
        or os.environ.get("ALGORITHM_RUNTIME_DATABASE_URL", "").strip()
    )
    if not db_url:
        raise HTTPException(
            status_code=503,
            detail={
                "code": 503,
                "error_code": "DATABASE_NOT_CONFIGURED",
                "error_message": "Algorithm runtime database is not configured on this server",
            },
        )


@app.get("/api/external/algorithms", tags=["external"])
async def external_algorithms(_key: str = Depends(_require_external_api_key)):
    """Alias for /api/external/manifest — preferred endpoint name from Claude-C6."""
    return JSONResponse({
        "code": 200,
        "data": {
            "manifest_version": "1.0",
            "tool_contract_version": "1",
            "tools": _canonical_tool_manifests(),
            "total": len(_EXTERNAL_CAPABILITIES),
            "async_count": sum(1 for c in _EXTERNAL_CAPABILITIES if c["execution_mode"] == "async"),
            "sync_count": sum(1 for c in _EXTERNAL_CAPABILITIES if c["execution_mode"] == "sync"),
            "capabilities": _EXTERNAL_CAPABILITIES,
            "artifact_download_base": "/api/external/algorithm-artifacts/{artifact_id}/download",
            "security_boundaries": [
                "External systems must not connect to PostgreSQL directly",
                "响应不会包含内部存储地址或服务器原始文件路径",
                "artifact_id-based download only; no direct file path access",
                "failed jobs are never wrapped as success",
                "numeric_result_allowed=false results require human review before use",
            ],
        },
        "msg": "success",
    })


@app.get("/api/external/algorithm-tasks/{job_id}", tags=["external"])
async def get_external_task(job_id: str, _key: str = Depends(_require_external_api_key)):
    """Query algorithm task lifecycle (status, progress, error).

    Returns only external-safe fields.  Internal IDs (job_id) are distinct
    from any business-side result_id in rice_agent_system.
    """
    _db_required_or_503()
    job = await _query_job_from_db(job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": 404,
                "error_code": "TASK_NOT_FOUND",
                "error_message": f"Task {job_id} not found",
            },
        )
    return JSONResponse({"code": 200, "data": job, "msg": "success"})


@app.get("/api/external/algorithm-results/{job_id}", tags=["external"])
async def get_external_result(job_id: str, _key: str = Depends(_require_external_api_key)):
    """Query algorithm result summary and artifact list for a succeeded job.

    Artifact list contains public_download_path for each output file.
    storage_uri is never included in the response.
    """
    _db_required_or_503()
    result = await _query_result_from_db(job_id)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail={
                "code": 404,
                "error_code": "RESULT_NOT_FOUND",
                "error_message": f"No result found for task {job_id}",
            },
        )
    identity = runtime_source_identity(__file__)
    canonical_result = build_result_envelope(
        tool_id=result["algorithm_key"],
        task_id=job_id,
        result_id=result.get("algorithm_result_id"),
        domain_result=result.get("result_summary") or {},
        artifacts=result.get("artifacts") or [],
        summary={
            "short_summary": str((result.get("result_summary") or {}).get("short_summary") or ""),
            "limitations": result.get("limitations") or [],
        },
        scientific_context={
            "review_required": result.get("review_required", True),
            "numeric_result_allowed": result.get("numeric_result_allowed", False),
        },
        provenance={"algorithm_commit": str(identity["source_commit"])},
    )
    legacy_result = dict(result)
    legacy_result["canonical_result"] = canonical_result
    return JSONResponse({"code": 200, "data": legacy_result, "msg": "success"})


_PHENOLOGY_INTERNAL_BASE_URL = os.environ.get("RICE_PHENOLOGY_INTERNAL_BASE_URL", "").rstrip("/")
_PHENOLOGY_TIMEOUT = float(os.environ.get("RICE_PHENOLOGY_TIMEOUT_SECONDS", "30"))

# Fields that must never be forwarded from internal phenology service to external callers.
_PHENOLOGY_STRIP_FIELDS = frozenset({"internal_base_url", "storage_uri", "service_host", "db_url"})


@app.post("/api/external/phenology/predict", tags=["external"])
async def external_phenology_predict(
    request: Request,
    _key: str = Depends(_require_external_api_key),
):
    """Synchronous phenology prediction — gateway proxy to internal rice-phenology service.

    Accepts the same request body as the internal /api/predict endpoint and returns
    a unified external API response.  The internal service URL is never exposed.

    Phase 1: does not write to algorithm runtime DB.
    Result must not be treated as a rice_agent_system business-side result_id.

    Config:
      RICE_PHENOLOGY_INTERNAL_BASE_URL   — internal base URL (required)
      RICE_PHENOLOGY_API_KEY             — forwarded as X-API-Key if set
      RICE_PHENOLOGY_TIMEOUT_SECONDS     — request timeout (default 30)
    """
    internal_url = os.environ.get("RICE_PHENOLOGY_INTERNAL_BASE_URL", "").rstrip("/")
    if not internal_url:
        raise HTTPException(
            status_code=503,
            detail={
                "code": 503,
                "error_code": "PHENOLOGY_SERVICE_NOT_CONFIGURED",
                "error_message": (
                    "生育期预测服务未配置（RICE_PHENOLOGY_INTERNAL_BASE_URL 未设置），"
                    "请联系平台管理员"
                ),
            },
        )

    # Read request body from external caller
    try:
        body = await request.json()
    except Exception:
        body = {}

    timeout = float(os.environ.get("RICE_PHENOLOGY_TIMEOUT_SECONDS", "30"))

    # Build forward headers — never pass external caller's API key to internal service
    fwd_headers: dict[str, str] = {"Content-Type": "application/json"}
    pheno_key = os.environ.get("RICE_PHENOLOGY_API_KEY", "")
    if pheno_key:
        fwd_headers["X-API-Key"] = pheno_key

    # Call internal phenology service
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{internal_url}/api/predict",
                json=body,
                headers=fwd_headers,
                timeout=timeout,
            )
    except httpx.TimeoutException:
        logger.warning("Phenology service timeout after %.1fs at %s", timeout, internal_url)
        raise HTTPException(
            status_code=503,
            detail={
                "code": 503,
                "error_code": "PHENOLOGY_SERVICE_TIMEOUT",
                "error_message": f"生育期预测服务超时（{int(timeout)}s），请稍后重试",
            },
        )
    except Exception as exc:
        logger.warning("Phenology service connection error at %s: %s", internal_url, exc)
        raise HTTPException(
            status_code=503,
            detail={
                "code": 503,
                "error_code": "PHENOLOGY_SERVICE_UNAVAILABLE",
                "error_message": "生育期预测服务暂不可用，请稍后重试",
            },
        )

    # Parse internal service response
    try:
        svc_body: Any = resp.json()
    except Exception:
        svc_body = {}

    if resp.status_code != 200:
        svc_msg = ""
        if isinstance(svc_body, dict):
            svc_msg = (
                svc_body.get("error_message")
                or svc_body.get("message")
                or svc_body.get("msg")
                or ""
            )
        logger.warning(
            "Phenology service returned HTTP %d from %s: %s",
            resp.status_code, internal_url, svc_msg[:200],
        )
        raise HTTPException(
            status_code=503,
            detail={
                "code": 503,
                "error_code": "PHENOLOGY_SERVICE_ERROR",
                "error_message": svc_msg or f"生育期预测服务返回错误（HTTP {resp.status_code}）",
            },
        )

    # Extract data and strip any internal fields that must not reach external callers
    svc_data: dict[str, Any] = {}
    if isinstance(svc_body, dict):
        raw = svc_body.get("data") or svc_body
        if isinstance(raw, dict):
            svc_data = {k: v for k, v in raw.items() if k not in _PHENOLOGY_STRIP_FIELDS}

    task_id = f"sync-{uuid.uuid4()}"
    identity = runtime_source_identity(__file__)
    canonical_result = build_result_envelope(
        tool_id="phenology",
        task_id=task_id,
        domain_result=svc_data,
        summary={
            "title": "水稻生育期预测",
            "short_summary": "生育期黑盒工具预测已完成，结果需结合参数来源和本地条件复核。",
            "limitations": [
                "本结果应结合品种、播栽方式、气象和本地农技经验复核。",
                "当前算法不提供统计 confidence，契约不会伪造该字段。",
            ],
        },
        scientific_context={
            "implementation_status": "EXTERNAL_BLACK_BOX_TOOL",
            "confidence": None,
        },
        provenance={"algorithm_commit": str(identity["source_commit"])},
    )
    return JSONResponse({
        "code": 200,
        "data": {
            "algorithm_key": "rice_phenology_prediction",
            "canonical_tool_id": "phenology",
            "task_id": task_id,
            "execution_mode": "sync",
            "status": "succeeded",
            "result": svc_data,
            "numeric_result_allowed": False,
            "review_required": True,
            "blocked_actions": [
                "直接写入生产计划",
                "自动触发农事作业",
                "替代专家农艺判断",
            ],
            "limitations": [
                "本结果为生育期预测结果，应结合品种、播栽方式、气象和本地农技经验复核。",
                "第一阶段不写入 algorithm runtime DB，结果不视为 rice_agent_system 业务侧可信 result_id。",
            ],
            "canonical_result": canonical_result,
        },
        "msg": "success",
    })


@app.get("/", include_in_schema=False)
async def index():
    # Fetch live service data to build the page with manifest info
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(*[_check_one(client, s) for s in SERVICES])
    return HTMLResponse(_build_index_html(list(results)))


# ---------------------------------------------------------------------------
# HTML builder
# ---------------------------------------------------------------------------

def _api_rows(apis: list[dict]) -> str:
    rows = ""
    for api in apis:
        method_color = "bg-emerald-100 text-emerald-700" if api["method"] == "GET" else "bg-blue-100 text-blue-700"
        rows += f"""
        <tr class="border-t border-gray-100">
          <td class="py-1.5 pr-3 whitespace-nowrap">
            <span class="text-xs font-mono font-bold px-1.5 py-0.5 rounded {method_color}">{api['method']}</span>
          </td>
          <td class="py-1.5 pr-3 font-mono text-xs text-gray-700 whitespace-nowrap">{api['path']}</td>
          <td class="py-1.5 text-xs text-gray-500">{api['desc']}</td>
        </tr>"""
    return rows


def _capability_tags(capabilities: list[str]) -> str:
    if not capabilities:
        return ""
    tags = ""
    for cap in capabilities[:5]:
        tags += f'<span class="text-xs bg-gray-100 text-gray-500 px-1.5 py-0.5 rounded font-mono">{cap}</span>'
    return f'<div class="flex flex-wrap gap-1 mt-2">{tags}</div>'


def _card(svc: dict[str, Any]) -> str:
    svc_id = svc["id"]
    color = svc["color"]
    icon = svc["icon"]
    public = svc["public_url"]
    health_url = f"{public}/api/health"
    docs_url = f"{public}/docs"

    color_map = {
        "emerald": ("bg-emerald-50", "border-emerald-200", "bg-emerald-500", "text-emerald-600"),
        "sky":     ("bg-sky-50",     "border-sky-200",     "bg-sky-500",     "text-sky-600"),
        "violet":  ("bg-violet-50",  "border-violet-200",  "bg-violet-500",  "text-violet-600"),
        "amber":   ("bg-amber-50",   "border-amber-200",   "bg-amber-500",   "text-amber-600"),
        "teal":    ("bg-teal-50",    "border-teal-200",    "bg-teal-500",    "text-teal-600"),
    }
    bg, border, icon_bg, text_color = color_map.get(color, color_map["emerald"])

    # Version badge
    version_str = ""
    if isinstance(svc.get("version"), dict):
        v = svc["version"].get("version") or ""
        if v:
            version_str = f'<span class="text-xs text-gray-400 font-mono ml-1">v{v}</span>'

    # Manifest status indicator
    ms = svc.get("manifest_status", "")
    if ms == "ok":
        manifest_badge = '<span class="text-xs text-emerald-500 font-mono ml-1" title="manifest 已加载">manifest✓</span>'
    elif ms == "fallback":
        manifest_badge = '<span class="text-xs text-amber-400 font-mono ml-1" title="manifest 读取失败，使用本地配置">manifest~</span>'
    else:
        manifest_badge = ""

    # Input mode
    input_mode = svc.get("input_mode") or ""
    input_mode_badge = f'<span class="text-xs bg-gray-100 text-gray-500 px-1.5 py-0.5 rounded font-mono">{input_mode}</span>' if input_mode and input_mode != "unknown" else ""

    # Capabilities
    cap_tags = _capability_tags(svc.get("capabilities") or [])

    # Description
    description = svc.get("description") or ""

    return f"""
    <div class="bg-white rounded-xl border border-gray-200 shadow-sm flex flex-col overflow-hidden hover:shadow-md transition-shadow">
      <div class="p-5 border-b border-gray-100">
        <div class="flex items-start justify-between mb-3">
          <div class="flex items-center gap-3">
            <div class="{icon_bg} text-white p-2.5 rounded-lg shadow-sm shrink-0">
              <i class="fa-solid {icon} text-sm"></i>
            </div>
            <div>
              <h3 class="font-bold text-gray-800 text-base leading-tight">
                {svc['name']}{version_str}{manifest_badge}
              </h3>
              <p class="text-xs text-gray-400 font-mono mt-0.5">{public}</p>
            </div>
          </div>
          <span id="badge-{svc_id}" class="inline-flex items-center gap-1.5 text-xs font-semibold px-2.5 py-1 rounded-full bg-gray-100 text-gray-400 border border-gray-200 shrink-0 ml-2">
            <i class="fa-solid fa-spinner fa-spin text-[10px]"></i> 检测中
          </span>
        </div>
        <p class="text-sm text-gray-600 leading-relaxed">{description}</p>
        {f'<div class="flex items-center gap-2 mt-2">{input_mode_badge}{cap_tags}</div>' if input_mode_badge or cap_tags else ''}
      </div>

      <div class="px-5 py-3 bg-gray-50/60 border-b border-gray-100 flex flex-wrap gap-x-4 gap-y-1.5 text-xs">
        <a href="{public}" target="_blank" class="flex items-center gap-1 text-gray-500 hover:text-emerald-600 transition-colors">
          <i class="fa-solid fa-globe text-[10px]"></i> {public.replace('https://', '')}
        </a>
        <a href="{health_url}" target="_blank" class="flex items-center gap-1 text-gray-500 hover:text-emerald-600 transition-colors">
          <i class="fa-solid fa-heart-pulse text-[10px]"></i> /api/health
        </a>
        <a href="{docs_url}" target="_blank" class="flex items-center gap-1 text-gray-500 hover:text-emerald-600 transition-colors">
          <i class="fa-solid fa-book text-[10px]"></i> /docs
        </a>
      </div>

      <div class="p-5 flex-1">
        <p class="text-xs font-bold text-gray-400 uppercase tracking-widest mb-2">核心接口</p>
        <table class="w-full">
          <tbody>
            {_api_rows(svc['key_apis'])}
          </tbody>
        </table>
      </div>
    </div>"""


def _build_index_html(services: list[dict[str, Any]]) -> str:
    cards_html = "\n".join(_card(s) for s in services)
    service_ids = [s["id"] for s in services]
    ids_json = str(service_ids).replace("'", '"')

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>水稻算法平台 — Algorithm Hub</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <link rel="stylesheet" href="https://cdn.staticfile.net/font-awesome/6.4.0/css/all.min.css">
  <script>
    tailwind.config = {{
      theme: {{ extend: {{ colors: {{ primary: '#10b981', 'primary-dark': '#059669' }} }} }}
    }}
  </script>
  <style>
    body {{ font-family: Inter, "PingFang SC", "Microsoft YaHei", sans-serif; }}
    .grid {{ display: grid !important; }}
    .grid-cols-2 {{ grid-template-columns: repeat(2, minmax(0, 1fr)) !important; }}
    .gap-5 {{ gap: 1.25rem !important; }}
    .flex {{ display: flex !important; }}
    .items-center {{ align-items: center !important; }}
    .justify-between {{ justify-content: space-between !important; }}
  </style>
</head>
<body class="bg-gray-50 min-h-screen text-gray-800 antialiased">

  <header class="bg-white border-b border-gray-200 shadow-sm sticky top-0 z-20">
    <div class="max-w-7xl mx-auto px-6 h-16 flex items-center justify-between">
      <div class="flex items-center gap-3">
        <div class="bg-emerald-500 text-white p-2.5 rounded-lg shadow-sm">
          <i class="fa-solid fa-leaf"></i>
        </div>
        <div>
          <h1 class="text-lg font-extrabold text-gray-800 tracking-tight leading-tight">水稻算法平台</h1>
          <p class="text-xs text-gray-400 font-mono">Algorithm Hub v0.2 · Port 33456</p>
        </div>
      </div>
      <div class="flex items-center gap-3 text-sm">
        <span id="hub-summary" class="text-xs text-gray-400 font-mono">检测中...</span>
        <span class="inline-flex items-center gap-2 px-3 py-1.5 rounded-md bg-emerald-50 border border-emerald-200 text-emerald-700 text-xs font-semibold">
          <i class="fa-solid fa-circle-check"></i> Hub Online
        </span>
      </div>
    </div>
  </header>

  <main class="max-w-7xl mx-auto px-6 py-8">
    <div class="mb-6">
      <h2 class="text-xl font-bold text-gray-700 mb-1">算法服务总览</h2>
      <p class="text-sm text-gray-400">五个独立算法服务的统一状态面板。卡片信息优先从各服务 /api/manifest 实时读取。</p>
    </div>

    <div class="grid grid-cols-2 gap-5">
      {cards_html}
    </div>

    <footer class="mt-10 pt-6 border-t border-gray-200 text-center text-xs text-gray-400">
      <p>rice-algorithms · Algorithm Hub v0.2 · 仅展示服务状态，不代理任何算法请求</p>
    </footer>
  </main>

  <script>
    const SERVICE_IDS = {ids_json};

    async function refreshStatus() {{
      try {{
        const res = await fetch('/api/services', {{ cache: 'no-store' }});
        const json = await res.json();
        const services = json?.data?.services || [];
        const summary = json?.data?.summary || {{}};

        services.forEach(svc => {{
          const badge = document.getElementById('badge-' + svc.id);
          if (!badge) return;
          if (svc.status === 'online') {{
            const latency = svc.latency_ms !== null ? ` ${{svc.latency_ms}}ms` : '';
            badge.className = 'inline-flex items-center gap-1.5 text-xs font-semibold px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 shrink-0 ml-2';
            badge.innerHTML = '<i class="fa-solid fa-circle-check text-[10px]"></i> Online' + latency;
          }} else {{
            badge.className = 'inline-flex items-center gap-1.5 text-xs font-semibold px-2.5 py-1 rounded-full bg-red-50 text-red-600 border border-red-200 shrink-0 ml-2';
            badge.innerHTML = '<i class="fa-solid fa-circle-xmark text-[10px]"></i> Offline';
          }}
        }});

        const summaryEl = document.getElementById('hub-summary');
        if (summaryEl && summary.total) {{
          summaryEl.textContent = `${{summary.online}}/${{summary.total}} 服务在线`;
        }}
      }} catch (e) {{
        console.warn('Failed to fetch /api/services', e);
      }}
    }}

    refreshStatus();
    setInterval(refreshStatus, 30000);
  </script>
</body>
</html>"""
