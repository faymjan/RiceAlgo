# algorithm_hub

水稻算法平台统一入口，端口 33456。

提供五个算法服务（cultivation / rgb / uav / satellite / rice-phenology）的状态面板和统一导航。自 Claude-C6 起新增外部系统接入能力：统一算法能力清单、任务状态查询、结果摘要查询、受控 artifact 下载。

## 启动

当前本地 Windows 开发环境直接在 PowerShell 中执行：

```powershell
Set-Location E:\A-PL\rice-algorithms\algorithm_hub
python run.py
```

本地入口固定监听 `http://127.0.0.1:33456`；部署、Docker 与反向代理配置后续单独说明。

## 可选算法运行库

Hub 默认不需要数据库。未配置 `ALGORITHM_RUNTIME_DATABASE_URL` 时，`/api/services` 只返回实时聚合结果，不写入任何数据库。

如果配置：

```bash
ALGORITHM_RUNTIME_DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/rice_algorithm_runtime
```

Hub 会在聚合 `/api/services` 时，旁路写入 `rice_algorithm_runtime.algorithm_services`，记录各算法服务的 `algorithm_id`、`service_name`、`service_type`、`base_url`、`version`、`manifest_json`、`health_status` 和检查时间。写入失败只记录 warning，不影响 `/api/services` 返回。

Hub 不连接、不写入 `rice_agent_platform`，也不保存用户、组织、农场、田块等业务主数据。

## 接口

| 方法 | 路径 | 说明 | 需要 DB |
| ---- | ---- | ---- | ------- |
| GET | `/` | 统一算法平台首页（服务状态卡片） | 否 |
| GET | `/api/health` | Hub 自身健康检查 | 否 |
| GET | `/api/services` | 实时检查五个算法服务状态 | 否 |
| GET | `/docs` | Swagger 文档 | 否 |
| GET | `/api/external/algorithms` | 五算法统一能力清单（需 X-API-Key） | 否 |
| GET | `/api/external/manifest` | 同上（旧别名，保留兼容） | 否 |
| GET | `/api/external/algorithm-tasks/{job_id}` | 任务状态查询（需 X-API-Key） | 是 |
| GET | `/api/external/algorithm-results/{job_id}` | 结果摘要 + artifact 列表（需 X-API-Key） | 是 |
| GET | `/api/external/algorithm-artifacts/{artifact_id}/download` | 受控 artifact 下载（需 X-API-Key） | 是 |
| POST | `/api/external/phenology/predict` | 生育期预测（gateway proxy → 内部 rice-phenology 服务） | 否 |

## /api/services 返回示例

```json
{
  "code": 200,
  "data": {
    "services": [
      {"id": "cultivation", "name": "水稻栽培方案", "status": "online", "latency_ms": 12.3, "internal_base_url": "http://127.0.0.1:18001", "public_url": "https://cultivation.rice.vin"},
      {"id": "rgb",         "name": "RGB 施肥处方",  "status": "offline", "latency_ms": null, ...},
      ...
    ],
    "summary": {"total": 5, "online": 1, "offline": 4}
  },
  "msg": "success"
}
```

## 环境变量

| 变量 | 说明 | 默认值 |
| ---- | ---- | ------ |
| `ALGORITHM_RUNTIME_DATABASE_URL` | algorithm runtime PostgreSQL 连接串 | 不配置则 DB 功能 no-op |
| `RICE_EXTERNAL_API_KEY` | 外部系统 X-API-Key 验证值 | 不配置则开放模式（记录 warning） |
| `ARTIFACT_STORAGE_BACKEND` | Artifact 存储后端 `local\|minio\|s3\|oss\|cos` | `local` |
| `ARTIFACT_STORAGE_ROOT` | local 后端存储根目录 | `/opt/rice-algorithms/storage/artifacts` |
| `ARTIFACT_STORAGE_BUCKET` | 对象存储桶名 | `rice-artifacts` |
| `ARTIFACT_STORAGE_ENDPOINT` | MinIO/OSS/COS endpoint URL | 空（AWS S3 不需要） |
| `ARTIFACT_STORAGE_ACCESS_KEY` | 对象存储 access key | 空 |
| `ARTIFACT_STORAGE_SECRET_KEY` | 对象存储 secret key | 空 |
| `RICE_PHENOLOGY_INTERNAL_BASE_URL` | 内部生育期服务地址（如 `http://127.0.0.1:19094`）；未设置时 `/api/external/phenology/predict` 返回 503 | 空 |
| `RICE_PHENOLOGY_API_KEY` | 转发给内部生育期服务的 API Key | 空 |
| `RICE_PHENOLOGY_TIMEOUT_SECONDS` | 生育期代理请求超时（秒） | `30` |

## 依赖

基础依赖为 `fastapi` + `uvicorn` + `httpx`。`sqlalchemy` + `asyncpg` 仅用于可选的 Algorithm Runtime Database 写入；未配置数据库时保持 no-op。对象存储后端需要额外安装 `boto3`。

## 与五个算法服务的关系

- 不修改任何算法服务代码
- 不占用算法服务端口（18001 / 18256 / 18255 / 24255 / 19094）
- 仅通过 HTTP GET `/api/health` 检测各服务存活状态
- 某个算法服务不在线时，hub 显示 offline，自身不受影响
