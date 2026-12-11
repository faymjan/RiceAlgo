# 外部系统接入 — 算法能力 HTTP API 集成指南

版本 v2.0.0 · Claude-C6 · 2026-06-07

---

## 1. 总体架构

```text
外部业务系统 / 稷元·知稻智能体
        │  X-API-Key
        │  HTTP only（不直连 DB，不读文件路径）
        ▼
Algorithm Hub  (port 33456)
├── GET  /api/external/algorithms            能力清单
├── POST /api/external/algorithm-tasks       提交任务（规划中）
├── GET  /api/external/algorithm-tasks/{id}  任务状态 (DB)
├── GET  /api/external/algorithm-results/{id}结果摘要 + artifact 列表 (DB)
├── GET  /api/external/algorithm-artifacts/{id}/download  受控文件下载
└── POST /api/external/phenology/predict     生育期预测（直连服务或代理）
        │                   ▲
        │ 内网 HTTP          │ bypass write
        ▼                   │
各算法服务（port 18001/18256/18255/24255/19094）
        │
        ▼
algorithm_runtime DB (PostgreSQL rice_algorithms_runtime)
  alg.algorithm_jobs        任务生命周期
  alg.algorithm_events      事件审计日志
  alg.algorithm_results     结果摘要 + safety metadata
  alg.algorithm_artifacts   输出文件 metadata（不存文件本体）
  alg.result_bundles        结果包 manifest
  alg.external_clients      外部系统注册表
  alg.external_api_keys     API Key 管理
  alg.artifact_download_events 下载审计日志

Artifact Storage (独立文件存储层)
  Phase 1: local filesystem
  Phase 2: MinIO / S3 / OSS / COS
```

**核心原则：**

| 原则 | 说明 |
| ---- | ---- |
| PostgreSQL 存 metadata | 只存任务状态、结果摘要、事件、artifact 元数据、下载日志 |
| 大文件不进 PostgreSQL | GeoTIFF / PDF / ZIP 存 Artifact Storage |
| 外部系统不直连 DB | 只通过 HTTP API |
| 外部系统不读文件路径 | 只通过受控下载接口 |
| `storage_uri` 永远不出现在 API 响应中 | 内部路径对外不可见 |
| 失败任务不包装成成功 | `status=failed` 时明确返回 `error_code` |

---

## 2. 统一开放算法能力

| # | algorithm_key | 名称 | 执行模式 | 本轮推荐 |
| --- | --- | --- | --- | --- |
| 1 | `rice_cultivation_plan` | 水稻栽培方案 | **async** | ✅ |
| 2 | `rgb_fertilizer_prescription` | RGB 影像施肥处方 | **async** | ✅ |
| 3 | `uav_multispectral_fertilizer_prescription` | 无人机多光谱施肥处方 | **async** | ✅ |
| 4 | `satellite_fertilizer_prescription` | 卫星遥感施肥处方 | **async** | ✅ |
| 5 | `rice_phenology_prediction` | 水稻生育期预测 | **sync** | ⚪ 已开放，本轮可不接 |

> **生育期说明**：本轮外部系统可不实现 `rice_phenology_prediction`，但能力清单中必须包含它，
> 以便后续稷元·知稻智能体统一调度。

---

## 3. External Client / API Key 鉴权

### 3.1 HTTP Header

```http
X-API-Key: ricekey_<32位随机字符>
```

缺失或错误时返回：

```json
{
  "detail": {
    "code": 401,
    "error_code": "UNAUTHORIZED",
    "error_message": "Invalid or missing X-API-Key"
  }
}
```

### 3.2 External Client 注册

外部系统在 `alg.external_clients` 表中注册（由平台管理员操作）：

```sql
INSERT INTO alg.external_clients (client_name, contact_name, contact_phone, allowed_algorithms)
VALUES ('第三方农业平台', '张三', '138xxxxxxxx', '["rice_cultivation_plan","rgb_fertilizer_prescription"]');
```

`allowed_algorithms` 为空数组时允许调用全部算法。

### 3.3 API Key 发放

API Key 仅在发放时明文展示一次，之后只保存 prefix + hash：

```text
Full key (shown once):  ricekey_a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4
Prefix (safe to log):   ricekey_
Hash stored in DB:      bcrypt/argon2id hash of full key
```

---

## 4. 接口清单

**Base URL（Algorithm Hub）：** `https://hub.rice.vin`

| 方法 | 路径 | 说明 | 需要 DB |
| ---- | ---- | ---- | ------- |
| GET | `/api/external/algorithms` | 五算法能力清单 | 否 |
| GET | `/api/external/manifest` | 同上（旧别名，保留兼容） | 否 |
| GET | `/api/external/algorithm-tasks/{job_id}` | 任务状态查询 | 是 |
| GET | `/api/external/algorithm-results/{job_id}` | 结果摘要 + artifact 列表 | 是 |
| GET | `/api/external/algorithm-artifacts/{artifact_id}/download` | 受控文件下载 | 是 |
| POST | `/api/external/phenology/predict` | 生育期同步预测（代理） | 否 |

各算法服务自有 Base URL（从能力清单中获取，或参见下方）：

| 算法 | 公网 Base URL | 内网地址 |
| ---- | ------------- | -------- |
| cultivation | `https://cultivation.rice.vin` | `http://127.0.0.1:18001` |
| rgb | `https://rgb.rice.vin` | `http://127.0.0.1:18256` |
| uav | `https://uav.rice.vin` | `http://127.0.0.1:18255` |
| satellite | `https://satellite.rice.vin` | `http://127.0.0.1:24255` |
| phenology | `https://phenology.rice.vin` | `http://127.0.0.1:19094` |

---

## 5. 获取算法能力清单

```http
GET /api/external/algorithms
X-API-Key: YOUR_KEY
```

**响应示例**（完整见 [fixtures/external_api_examples/algorithms_response.json](../fixtures/external_api_examples/algorithms_response.json)）：

```json
{
  "code": 200,
  "data": {
    "manifest_version": "1.0",
    "total": 5,
    "async_count": 4,
    "sync_count": 1,
    "capabilities": [
      {
        "algorithm_key": "rice_cultivation_plan",
        "execution_mode": "async",
        "base_url": "https://cultivation.rice.vin",
        "submit_endpoint": "POST /api/full-plan/pdf/save",
        "status_endpoint": "GET /api/progress/{task_id}",
        "numeric_result_allowed": false,
        "review_required": true,
        "recommended_for_current_round": true
      },
      {
        "algorithm_key": "rice_phenology_prediction",
        "execution_mode": "sync",
        "base_url": null,
        "hub_endpoint": "POST /api/external/phenology/predict",
        "submit_endpoint": "POST /api/external/phenology/predict",
        "numeric_result_allowed": false,
        "review_required": true,
        "recommended_for_current_round": false,
        "note": "已开放，本轮外部系统可暂不接入；统一通过 Hub 调用，不直连内部服务"
      }
    ]
  }
}
```

**curl：**

```bash
curl -H "X-API-Key: YOUR_KEY" https://hub.rice.vin/api/external/algorithms
```

---

## 6. 任务提交（各算法服务直接调用）

异步算法任务直接提交到对应算法服务。

### 6.1 水稻栽培方案

```http
POST https://cultivation.rice.vin/api/full-plan/pdf/save
Content-Type: application/json
X-API-Key: YOUR_KEY
```

请求体见 [fixtures/external_api_examples/submit_cultivation_task_request.json](../fixtures/external_api_examples/submit_cultivation_task_request.json)。

响应：

```json
{
  "code": 200,
  "data": {
    "task_id": "20260607_a3f9b2",
    "status": "pending",
    "submitted_at": "2026-06-07T08:30:00Z"
  }
}
```

### 6.2 RGB 影像施肥处方

```http
POST https://rgb.rice.vin/api/start-prescription
Content-Type: multipart/form-data
X-API-Key: YOUR_KEY

Fields:
  file      — 无人机 RGB GeoTIFF
  mode      — single_upload（默认）
  zone_count — 分区数，默认 4
```

请求示例见 [fixtures/external_api_examples/submit_rgb_task_request.json](../fixtures/external_api_examples/submit_rgb_task_request.json)。

### 6.3 无人机多光谱施肥处方

```http
POST https://uav.rice.vin/api/start-prescription
Content-Type: multipart/form-data
X-API-Key: YOUR_KEY

Fields:
  file        — 多光谱 GeoTIFF（5 波段：B/G/R/RE/NIR）
  index_type  — NDRE（默认）或 NDVI
  zone_count  — 分区数，默认 4
```

请求示例见 [fixtures/external_api_examples/submit_uav_task_request.json](../fixtures/external_api_examples/submit_uav_task_request.json)。

### 6.4 卫星遥感施肥处方

```http
POST https://satellite.rice.vin/api/gen-rx-from-auto
Content-Type: application/json
X-API-Key: YOUR_KEY
```

请求体见 [fixtures/external_api_examples/submit_satellite_task_request.json](../fixtures/external_api_examples/submit_satellite_task_request.json)。

---

## 7. 任务状态查询

### 7.1 各服务原生进度接口

```http
GET {service_base_url}/api/progress/{task_id}
X-API-Key: YOUR_KEY
```

状态值：

| status | 含义 |
| ------ | ---- |
| `pending` | 已提交，等待执行 |
| `running` | 执行中 |
| `succeeded` | 完成，可下载 |
| `failed` | 失败，见 `error_code` / `error_message` |

### 7.2 通过 Hub 查询（需 runtime DB）

```http
GET /api/external/algorithm-tasks/{job_id}
X-API-Key: YOUR_KEY
```

响应（外部安全字段）：

```json
{
  "code": 200,
  "data": {
    "job_id": "3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c",
    "algorithm_key": "rice_cultivation_plan",
    "status": "succeeded",
    "progress_percent": 100,
    "external_task_id": "20260607_a3f9b2",
    "submitted_at": "2026-06-07T08:30:00Z",
    "completed_at": "2026-06-07T08:31:22Z"
  }
}
```

> **注意**：`job_id` 是 algorithm runtime 侧的 UUID，与 rice_agent_system 业务侧的 `result_id` **不等价**，禁止混用。

---

## 8. 结果摘要查询

```http
GET /api/external/algorithm-results/{job_id}
X-API-Key: YOUR_KEY
```

响应示例见 [fixtures/external_api_examples/result_summary_response.json](../fixtures/external_api_examples/result_summary_response.json)：

```json
{
  "code": 200,
  "data": {
    "algorithm_result_id": "...",
    "algorithm_key": "rice_cultivation_plan",
    "result_type": "cultivation_plan",
    "numeric_result_allowed": false,
    "review_required": true,
    "blocked_actions": ["直接下达施肥指令", "自动写入施肥记录"],
    "limitations": ["品种参数来源未经专家确认"],
    "artifacts": [
      {
        "artifact_id": "3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c",
        "artifact_type": "report_pdf",
        "file_name": "cultivation_plan_20260607.pdf",
        "mime_type": "application/pdf",
        "size_bytes": 524288,
        "is_primary": true,
        "public_download_path": "/api/external/algorithm-artifacts/3f7a2b1c.../download"
      }
    ]
  }
}
```

**重要**：`artifacts` 列表中只有 `public_download_path`，没有 `storage_uri`。

---

## 9. 受控 Artifact 下载

### 9.1 下载接口

```http
GET /api/external/algorithm-artifacts/{artifact_id}/download
X-API-Key: YOUR_KEY
```

**处理流程：**

1. 验证 X-API-Key
2. 查询 `alg.algorithm_artifacts`（获取 `storage_uri`，内部使用）
3. 验证关联任务状态为 `succeeded`
4. 调用 `artifact_storage.open_artifact_stream(storage_uri)` 获取字节流
5. 流式返回文件，响应头包含 `Content-Disposition`、`X-Artifact-Id`
6. 写入 `alg.artifact_download_events` 下载审计日志
7. `storage_uri` **不出现在任何响应头或响应体中**

**成功响应头：**

```http
HTTP/1.1 200 OK
Content-Type: application/pdf
Content-Disposition: attachment; filename="cultivation_plan_20260607.pdf"
Content-Length: 524288
X-Artifact-Id: 3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c
X-Algorithm-Key: rice_cultivation_plan
```

**curl 下载：**

```bash
curl -H "X-API-Key: YOUR_KEY" \
  "https://hub.rice.vin/api/external/algorithm-artifacts/3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c/download" \
  -o cultivation_plan.pdf
```

---

## 10. 大文件存储策略

### 10.1 PostgreSQL 存什么 / 不存什么

| 存什么 | 不存什么 |
| ------ | -------- |
| artifact metadata（路径、大小、校验和、MIME） | 文件本体（二进制） |
| `storage_uri`（内部路径，不对外暴露） | `bytea` / `blob` 列 |
| `public_download_path`（外部 API 路径） | — |
| 下载审计事件 | — |

### 10.2 Artifact Storage 分层

```text
algorithm_runtime/artifact_storage.py
├── local backend    → /opt/rice-algorithms/storage/artifacts/{key}/{yyyy}/{mm}/{job_id}/{file}
├── minio backend    → s3://{bucket}/{key}/{yyyy}/{mm}/{job_id}/{file}
├── s3 backend       → s3://{bucket}/{key}/{yyyy}/{mm}/{job_id}/{file}
├── oss backend      → oss://{bucket}/{key}/{yyyy}/{mm}/{job_id}/{file}
└── cos backend      → cos://{bucket}/{key}/{yyyy}/{mm}/{job_id}/{file}
```

### 10.3 storage_uri vs public_download_path

| 字段 | 用途 | 可见性 |
| ---- | ---- | ------ |
| `storage_uri` | 内部存储路径（本地路径或对象存储 URI） | 仅服务端内部 |
| `public_download_path` | 外部 API 路径 `/api/external/algorithm-artifacts/{id}/download` | 外部系统可见 |

### 10.4 Artifact metadata 示例（完整字段，内部视图）

```json
{
  "artifact_id": "3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c",
  "job_id": "...",
  "algorithm_key": "rice_cultivation_plan",
  "artifact_type": "report_pdf",
  "file_name": "cultivation_plan_20260607.pdf",
  "mime_type": "application/pdf",
  "size_bytes": 524288,
  "checksum_sha256": "abc123...",
  "storage_backend": "local",
  "storage_bucket": null,
  "storage_key": "rice_cultivation_plan/2026/06/3f7a.../cultivation_plan_20260607.pdf",
  "storage_uri": "/opt/rice-algorithms/storage/artifacts/rice_cultivation_plan/2026/06/3f7a.../cultivation_plan_20260607.pdf",
  "public_download_path": "/api/external/algorithm-artifacts/3f7a2b1c-.../download",
  "is_primary": true,
  "visibility": "client"
}
```

**外部系统收到的 artifact（`storage_uri` 已移除）**见 [fixtures/external_api_examples/artifact_download_metadata.json](../fixtures/external_api_examples/artifact_download_metadata.json)。

### 10.5 为什么不允许直接读数据库 / 本地路径

| 风险 | 说明 |
| ---- | ---- |
| 数据库暴露 | 直连 DB 绕过所有应用层安全控制，任意表可读 |
| 路径泄露 | 内部路径暴露服务器目录结构，便于攻击者定位其他文件 |
| 无审计 | 绕过 API 的直接访问不记录下载日志 |
| 多实例问题 | 本地路径在多实例部署时不可移植 |
| 未来兼容性 | 迁移到对象存储后直接访问路径的代码需全部改动 |

### 10.6 local → MinIO/S3 升级路径

1. 部署 MinIO 或对接 S3/OSS/COS
2. 设置环境变量：

   ```bash
   ARTIFACT_STORAGE_BACKEND=minio
   ARTIFACT_STORAGE_BUCKET=rice-artifacts
   ARTIFACT_STORAGE_ENDPOINT=http://minio.internal:9000
   ARTIFACT_STORAGE_ACCESS_KEY=minioadmin
   ARTIFACT_STORAGE_SECRET_KEY=minioadmin
   ```

3. 重启各算法服务（无需改动算法核心代码）
4. 新任务的 artifact 自动存入 MinIO；历史 artifact 保留在原 local 路径
5. 如需迁移历史文件，运行迁移脚本（另行提供）

---

## 11. 生育期同步预测（rice_phenology_prediction）

> 本轮可暂不接入，已开放。**统一通过 algorithm_hub 代理调用，不建议外部系统直连内部生育期服务。**

### 11.1 调用方式

```http
POST https://hub.rice.vin/api/external/phenology/predict
Content-Type: application/json
X-API-Key: YOUR_KEY
```

请求体（`/api/predict` 真实 schema，外部系统通过 Hub 转发，格式相同）：

```json
{
  "weather": {
    "dates": ["2026-06-01", "2026-06-02", "...（逐日，与 tmax/tmin 等长）"],
    "tmax": [29, 30, 31, "...（日最高温 ℃，浮点数列表）"],
    "tmin": [21, 22, 22, "...（日最低温 ℃，浮点数列表）"]
  },
  "dates": {
    "sowing_date": "2026-06-01",
    "transplanting_date": null
  },
  "variety_params": {
    "params": [2.0, 31.3, 30.0, 15.0, 0.5, 60.0, 35.0, 5.0, 1.0, 0.0, 0.0]
  },
  "metadata": {
    "region": "江苏",
    "year": 2026,
    "rice_type": "direct_seeded",
    "parameter_status": "needs_parameter_confirmation"
  }
}
```

> **注意**：外部系统统一调用 `POST /api/external/phenology/predict`（Hub 代理），不建议直连内部 `rice-phenology` 服务。

完整示例见 [fixtures/external_api_examples/phenology_predict_request.json](../fixtures/external_api_examples/phenology_predict_request.json)。

响应格式（unified external response）：

```json
{
  "code": 200,
  "data": {
    "algorithm_key": "rice_phenology_prediction",
    "execution_mode": "sync",
    "status": "succeeded",
    "result": {
      "phenology_dates": {
        "sowing": "2026-06-10",
        "emergence": "2026-06-17",
        "tillering": "2026-07-05",
        "jointing": "2026-07-28",
        "heading": "2026-08-18",
        "maturity": "2026-10-03"
      },
      "elapsed_ms": 38,
      "warnings": []
    },
    "numeric_result_allowed": false,
    "review_required": true,
    "blocked_actions": ["直接写入生产计划", "自动触发农事作业"],
    "limitations": [
      "本结果为生育期预测结果，应结合品种、播栽方式、气象和本地农技经验复核。",
      "第一阶段不写入 algorithm runtime DB，结果不视为 rice_agent_system 业务侧可信 result_id。"
    ]
  },
  "msg": "success"
}
```

完整示例见 [fixtures/external_api_examples/phenology_predict_response.json](../fixtures/external_api_examples/phenology_predict_response.json)。

### 11.2 服务未配置时的 503

```json
{
  "detail": {
    "code": 503,
    "error_code": "PHENOLOGY_SERVICE_NOT_CONFIGURED",
    "error_message": "生育期预测服务未配置（RICE_PHENOLOGY_INTERNAL_BASE_URL 未设置），请联系平台管理员"
  }
}
```

示例见 [fixtures/external_api_examples/phenology_predict_error_service_unavailable.json](../fixtures/external_api_examples/phenology_predict_error_service_unavailable.json)。

### 11.3 第一阶段特性

- 同步返回（无 task_id / job_id）
- 不强制写入 algorithm runtime DB
- 结果不视为 rice_agent_system 业务侧可信 `result_id`
- `numeric_result_allowed=false`, `review_required=true` 始终保持
- Hub 代理自动剥离内部字段（`internal_base_url`, `storage_uri`）

### 11.4 Hub 代理配置

| 环境变量 | 说明 | 是否必须 |
| -------- | ---- | -------- |
| `RICE_PHENOLOGY_INTERNAL_BASE_URL` | 内部生育期服务地址（如 `http://127.0.0.1:19094`） | 必须（否则返回 503） |
| `RICE_PHENOLOGY_API_KEY` | 转发给内部服务的 API Key | 可选 |
| `RICE_PHENOLOGY_TIMEOUT_SECONDS` | 请求超时（默认 30s） | 可选 |

### 11.5 后续升级路径

第一阶段生育期预测结果不写 runtime DB。后续如需可信结果入 rice_agent_system，通过以下方式处理：

1. 生育期服务写入 algorithm_jobs / algorithm_results（bypass_write 模式）
2. rice_agent_system 通过 ingestion API 订阅已写入的生育期结果
3. 不直接以外部 sync 响应作为业务侧可信 result_id

---

## 12. 错误码

| HTTP | error_code | 说明 |
| ---- | ---------- | ---- |
| 401 | `UNAUTHORIZED` | X-API-Key 无效或缺失 |
| 404 | `TASK_NOT_FOUND` | job_id 不存在 |
| 404 | `RESULT_NOT_FOUND` | 该 job 无结果记录（可能未完成） |
| 404 | `ARTIFACT_NOT_FOUND` | artifact_id 不存在 |
| 404 | `ARTIFACT_NOT_AVAILABLE` | 关联任务未成功（状态非 succeeded） |
| 404 | `ARTIFACT_FILE_MISSING` | 文件已被清理或存储异常 |
| 422 | `VALIDATION_ERROR` | 请求参数校验失败 |
| 501 | `OBJECT_STORAGE_NOT_CONFIGURED` | 对象存储依赖未安装（需要 boto3） |
| 503 | `DATABASE_NOT_CONFIGURED` | 服务端 runtime DB 未配置 |
| 503 | `ARTIFACT_STREAM_ERROR` | 文件流读取失败 |
| 503 | `PHENOLOGY_SERVICE_NOT_CONFIGURED` | `RICE_PHENOLOGY_INTERNAL_BASE_URL` 未设置 |
| 503 | `PHENOLOGY_SERVICE_UNAVAILABLE` | 内部生育期服务连接失败 |
| 503 | `PHENOLOGY_SERVICE_TIMEOUT` | 内部生育期服务响应超时 |
| 503 | `PHENOLOGY_SERVICE_ERROR` | 内部生育期服务返回非 200 响应 |

---

## 13. curl 示例

```bash
HUB="https://hub.rice.vin"
CULTIVATION="https://cultivation.rice.vin"
KEY="ricekey_YOUR_KEY"

# 获取能力清单
curl -H "X-API-Key: $KEY" "$HUB/api/external/algorithms" | python3 -m json.tool

# 提交栽培方案任务
curl -X POST -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d @fixtures/external_api_examples/submit_cultivation_task_request.json \
  "$CULTIVATION/api/full-plan/pdf/save"

# 查询任务状态（原生）
curl -H "X-API-Key: $KEY" "$CULTIVATION/api/progress/20260607_a3f9b2"

# 查询任务状态（Hub DB）
curl -H "X-API-Key: $KEY" "$HUB/api/external/algorithm-tasks/3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c"

# 查询结果摘要（Hub DB）
curl -H "X-API-Key: $KEY" "$HUB/api/external/algorithm-results/3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c"

# 下载 artifact（Hub 受控下载）
curl -H "X-API-Key: $KEY" \
  "$HUB/api/external/algorithm-artifacts/3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c/download" \
  -o cultivation_plan.pdf

# 测试错误 Key
curl -H "X-API-Key: wrong_key" "$HUB/api/external/algorithms"
# → HTTP 401 UNAUTHORIZED

# 生育期预测（通过 Hub 代理，503 表示服务未配置）
curl -X POST -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d @fixtures/external_api_examples/phenology_predict_request.json \
  "$HUB/api/external/phenology/predict"
```

---

## 14. Python requests 示例

```python
import time
import requests

HUB = "https://hub.rice.vin"
CULTIVATION = "https://cultivation.rice.vin"
API_KEY = "ricekey_YOUR_KEY"

sess = requests.Session()
sess.headers["X-API-Key"] = API_KEY

# 1. 获取能力清单
resp = sess.get(f"{HUB}/api/external/algorithms")
resp.raise_for_status()
capabilities = resp.json()["data"]["capabilities"]
print(f"总共 {len(capabilities)} 个算法能力")
for cap in capabilities:
    print(f"  {cap['algorithm_key']}  ({cap['execution_mode']})")

# 2. 提交栽培方案任务
payload = {
    "base_info": {
        "variety": "南粳46",
        "planting_mode": "transplanting",
        "target_yield": 650,
        "field_area": 5.2,
    },
    "fertilizer": {"base_n": 40, "tillering_n": 30, "panicle_n": 30},
    "weather": {"provider": "visual_crossing", "lat": 31.36, "lon": 119.82},
}
submit = sess.post(f"{CULTIVATION}/api/full-plan/pdf/save", json=payload)
submit.raise_for_status()
task_id = submit.json()["data"]["task_id"]
print(f"任务已提交: task_id={task_id}")

# 3. 轮询状态（原生接口）
while True:
    r = sess.get(f"{CULTIVATION}/api/progress/{task_id}")
    r.raise_for_status()
    data = r.json()["data"]
    status = data["status"]
    print(f"状态: {status} ({data.get('progress_percent', 0)}%)")
    if status == "succeeded":
        break
    if status == "failed":
        raise RuntimeError(f"任务失败: {data.get('error_message')}")
    time.sleep(5)

# 4. 查询结果（需 runtime DB + job_id）
# job_id 来自 runtime DB，可通过 Hub 的 algorithm-tasks 接口查询
# 这里用占位 job_id 演示
job_id = "3f7a2b1c-4e5d-6f7a-8b9c-0d1e2f3a4b5c"  # 替换为实际 job_id

result = sess.get(f"{HUB}/api/external/algorithm-results/{job_id}")
if result.status_code == 200:
    data = result.json()["data"]
    print(f"结果类型: {data['result_type']}")
    print(f"Artifact 数量: {len(data['artifacts'])}")

    # 5. 下载主要 artifact
    for art in data["artifacts"]:
        if art.get("is_primary"):
            artifact_id = art["artifact_id"]
            dl = sess.get(
                f"{HUB}/api/external/algorithm-artifacts/{artifact_id}/download",
                stream=True,
            )
            dl.raise_for_status()
            fname = art.get("file_name", "output.pdf")
            with open(fname, "wb") as f:
                for chunk in dl.iter_content(chunk_size=65536):
                    f.write(chunk)
            print(f"已下载: {fname} ({art.get('size_bytes', '?')} bytes)")
            break

# 6. 生育期预测（通过 Hub 代理，本轮可不接）
pheno_payload = {
    "sowing_date": "2026-06-10",
    "region": "江苏宜兴",
    "rice_type": "direct_seeded",
    "weather": [
        {"date": f"2026-06-{10+i:02d}", "tmax": 30.0, "tmin": 22.0, "tmean": 26.0}
        for i in range(30)
    ],
}
pheno = sess.post(f"{HUB}/api/external/phenology/predict", json=pheno_payload)
if pheno.status_code == 503:
    ec = pheno.json().get("detail", {}).get("error_code", "")
    print(f"生育期服务未配置: {ec}")
else:
    pheno.raise_for_status()
    data = pheno.json()["data"]
    dates = data["result"]["phenology_dates"]
    print(f"生育期预测 — 成熟日期: {dates.get('maturity')}")
```

---

## 15. 安全边界

### 响应中可以返回

- `task_id` / `job_id`（algorithm 侧 ID，≠ 业务侧 result_id）
- `algorithm_key`
- `status` / `progress_percent`
- `submitted_at` / `updated_at` / `completed_at`
- `result_summary`（不含大文件内容）
- `artifact_id` / `artifact_type` / `file_name` / `mime_type` / `size_bytes` / `checksum_sha256`
- `public_download_path`（相对路径 `/api/external/...`）
- 生育期预测 `phenology_dates`（直接返回）

### 响应中禁止出现

| 字段 | 风险 |
| ---- | ---- |
| `storage_uri` | 暴露内部存储路径 |
| 本地路径（`/opt/`、`/data/`、`C:\`） | 暴露服务器目录结构 |
| `localhost` / `127.0.0.1` | 暴露内网地址 |
| `internal_base_url` | 暴露内网服务地址 |
| 数据库连接串 | 严重安全漏洞 |
| 二进制大文件（base64 编码） | 通过下载接口传输 |

### 业务边界

- algorithm 侧 `job_id` ≠ rice_agent_system 业务侧 `result_id`，禁止混用
- 失败任务不包装为成功结果
- `numeric_result_allowed=false` 结果须人工复核，不得直接驱动施肥
- 算法结果不自动变成施肥记录、农事记录或产量记录

---

## 附录

- [algorithm_hub/README.md](../algorithm_hub/README.md) — Hub 服务说明
- [docs/deploy_algorithm_runtime_database.md](deploy_algorithm_runtime_database.md) — 部署指南（含外部系统接入顺序）
- [scripts/smoke_external_algorithm_api.py](../scripts/smoke_external_algorithm_api.py) — 外部 API smoke 测试
- [fixtures/external_api_examples/](../fixtures/external_api_examples/) — 请求/响应示例
- [algorithm_runtime/artifact_storage.py](../algorithm_runtime/artifact_storage.py) — Artifact 存储模块
- [migrations/002_external_api.sql](../migrations/002_external_api.sql) — 外部接入数据库 schema
