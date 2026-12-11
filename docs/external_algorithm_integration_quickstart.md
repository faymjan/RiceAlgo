# 外部算法接入联调环境搭建指南

Claude-C7 · 2026-06-07

本文档面向平台运维和算法接入负责人，说明如何在测试联调环境中完成五算法外部接入闭环，包括：环境准备、服务启动、外部 client/API key 初始化、smoke 验证，以及给外部部门的最小交付包。

---

## 一、环境准备

### 1.1 前置依赖

| 组件 | 版本要求 | 说明 |
| ---- | -------- | ---- |
| Python | ≥ 3.11 | 所有脚本和 algorithm_hub |
| PostgreSQL | ≥ 14 | algorithm runtime DB |
| sqlalchemy | ≥ 2.0 | DB 操作 |
| asyncpg | ≥ 0.29 | PostgreSQL 异步驱动 |
| httpx | ≥ 0.25 | algorithm_hub HTTP 客户端 |
| fastapi + uvicorn | ≥ 0.110 | algorithm_hub |
| boto3 | ≥ 1.34（可选） | MinIO/S3 artifact backend |

```bash
# 安装基础依赖
pip install sqlalchemy asyncpg httpx fastapi uvicorn

# 可选：MinIO/S3/OSS/COS artifact storage
pip install boto3
```

### 1.2 环境变量清单

在 algorithm_hub 服务的启动环境中设置以下变量：

```bash
# ── 必须 ────────────────────────────────────────────────────────────────────
# Algorithm Runtime DB
export RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://rice_alg:PASSWORD@db-host:5432/rice_algorithms_runtime"
# 或者：
export ALGORITHM_RUNTIME_DATABASE_URL="postgresql+asyncpg://rice_alg:PASSWORD@db-host:5432/rice_algorithms_runtime"

# 外部 API 鉴权（从 init_external_client.py 输出中获取）
export RICE_EXTERNAL_API_KEY="ricekey_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"

# ── Artifact Storage（Phase 1 local，Phase 2 MinIO）────────────────────────
export ARTIFACT_STORAGE_BACKEND=local                          # local | minio | s3 | oss | cos
export ARTIFACT_STORAGE_ROOT=/opt/rice-algorithms/storage/artifacts

# ── 如果使用 MinIO / S3（Phase 2）────────────────────────────────────────
# export ARTIFACT_STORAGE_BACKEND=minio
# export ARTIFACT_STORAGE_BUCKET=rice-artifacts
# export ARTIFACT_STORAGE_ENDPOINT=http://minio.internal:9000
# export ARTIFACT_STORAGE_ACCESS_KEY=minioadmin
# export ARTIFACT_STORAGE_SECRET_KEY=minioadmin

# ── 生育期服务代理（可选）───────────────────────────────────────────────────
export RICE_PHENOLOGY_INTERNAL_BASE_URL=http://127.0.0.1:19094
# export RICE_PHENOLOGY_API_KEY=<phenology服务鉴权Key>
# export RICE_PHENOLOGY_TIMEOUT_SECONDS=30
```

---

## 二、最小端到端联调流程

按顺序执行以下步骤，每步 PASS 后再继续。

### 步骤 1：初始化 Runtime DB

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/init_algorithm_runtime_db.py
```

预期：所有表和种子数据 PASS。

### 步骤 2：检查 Runtime DB

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/check_algorithm_runtime_db.py
```

预期：11 张表存在、5 个算法服务种子行、safety 列 PASS。

**如果还需要运行 migration 002（外部接入表）：**

```bash
psql "$RICE_ALGORITHMS_DATABASE_URL" -f migrations/002_external_api.sql
```

### 步骤 3：检查 Artifact Storage

```bash
# Local 模式（默认）：
ARTIFACT_STORAGE_BACKEND=local \
ARTIFACT_STORAGE_ROOT=/opt/rice-algorithms/storage/artifacts \
    python scripts/check_artifact_storage.py

# MinIO 模式（可选）：
ARTIFACT_STORAGE_BACKEND=minio \
ARTIFACT_STORAGE_BUCKET=rice-artifacts \
ARTIFACT_STORAGE_ENDPOINT=http://minio.internal:9000 \
ARTIFACT_STORAGE_ACCESS_KEY=minioadmin \
ARTIFACT_STORAGE_SECRET_KEY=minioadmin \
    python scripts/check_artifact_storage.py
```

预期：写入/读取/删除测试文件全部 PASS。

### 步骤 4：初始化 External Client 和 API Key

```bash
RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://..." \
    python scripts/init_external_client.py \
    --client-name "外部部门测试系统" \
    --allowed-algorithms all \
    --contact-name "张三" \
    --contact-phone "138xxxxxxxx"
```

**输出示例：**

```
================================================================
  EXTERNAL CLIENT SUMMARY
================================================================
  client_name       : 外部部门测试系统
  client_id         : a1b2c3d4-e5f6-7890-abcd-ef1234567890
  status            : active
  allowed_algorithms: all (empty array = unrestricted)
  api_key_id        : f1e2d3c4-b5a6-7890-abcd-ef1234567890

  ┌─────────────────────────────────────────────────────────┐
  │  API KEY — SHOWN ONCE, COPY NOW, WILL NOT BE SHOWN AGAIN │
  ├─────────────────────────────────────────────────────────┤
  │  ricekey_a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4              │
  └─────────────────────────────────────────────────────────┘

  Set this as RICE_EXTERNAL_API_KEY on algorithm_hub:
    export RICE_EXTERNAL_API_KEY=ricekey_a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4
```

立即设置环境变量（在 algorithm_hub 的启动环境中）：

```bash
export RICE_EXTERNAL_API_KEY=ricekey_a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4
```

如需更换 Key：

```bash
RICE_ALGORITHMS_DATABASE_URL="..." \
    python scripts/init_external_client.py \
    --client-name "外部部门测试系统" \
    --rotate-key
```

### 步骤 5：启动 Algorithm Hub

**推荐方式（systemd 管理）：**

Algorithm Hub 由 systemd 服务 `rice-algorithm-hub.service` 管理。

```bash
# 检查服务状态
sudo systemctl status rice-algorithm-hub.service

# 启动（首次或重启）
sudo systemctl start rice-algorithm-hub.service

# 查看实时日志
sudo journalctl -u rice-algorithm-hub.service -f
```

环境变量文件位于 `/etc/rice-algorithm-hub.env`，包含 `RICE_ALGORITHMS_DATABASE_URL`、`RICE_EXTERNAL_API_KEY` 等。

> **重要**：不要再使用旧 Docker 容器 `rice_algorithm_hub`（如果存在），会占用 33456 端口导致冲突。
> 如有旧容器，先 `docker stop rice_algorithm_hub` 再启动 systemd 服务。

**开发/临时启动方式：**

```bash
cd algorithm_hub
python -m uvicorn main:app --host 0.0.0.0 --port 33456
```

**验证：**

```bash
curl http://127.0.0.1:33456/api/health
# → {"code": 200, "data": {"status": "ok"}, "msg": "success"}
```

### 步骤 6：启动四个异步算法服务

各服务按各自文档启动，默认端口：

| 算法 | 端口 | 最小启动命令（参考） |
| ---- | ---- | ---- |
| rice_cultivation_plan | 18001 | `python run.py` |
| rgb_fertilizer_prescription | 18256 | `python run.py` |
| uav_multispectral_fertilizer_prescription | 18255 | `python run.py` |
| satellite_fertilizer_prescription | 24255 | `python run.py` |

验证每个服务：

```bash
for port in 18001 18256 18255 24255; do
  echo "Port $port:" && curl -s http://127.0.0.1:$port/api/health | python3 -m json.tool
done
```

### 步骤 7：确认 rice-phenology 服务（可选）

生育期是 sync capability，通过 algorithm_hub 代理。

```bash
# 启动服务（默认端口 19094）
cd rice-phenology && python run.py   # 或按服务文档

# 验证
curl http://127.0.0.1:19094/api/health

# 设置代理地址（在 algorithm_hub 启动环境中）
export RICE_PHENOLOGY_INTERNAL_BASE_URL=http://127.0.0.1:19094
```

### 步骤 8：运行 Smoke 测试

#### 8a. 完整 smoke（所有服务在线）

```bash
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --cultivation-url http://127.0.0.1:18001 \
    --rgb-url http://127.0.0.1:18256 \
    --uav-url http://127.0.0.1:18255 \
    --satellite-url http://127.0.0.1:24255 \
    --phenology-url http://127.0.0.1:19094 \
    --include-phenology-live
```

#### 8b. 仅检查 hub + 能力清单（快速验证）

```bash
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --skip-submit
```

#### 8c. 验证已知 artifact 下载

```bash
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --test-artifact-id <ARTIFACT_UUID>
```

预期：**0 FAIL，允许多个 SKIP**（SKIP 表示服务未运行或功能未配置）。

---

## 三、给外部部门的交付包

运维/平台方将以下信息交付给外部部门（通过加密渠道传输 API Key）。

### 3.1 测试联调信息

| 项目 | 值 | 备注 |
| ---- | -- | ---- |
| Algorithm Hub Base URL | `https://hub.rice.vin`（测试：`http://YOUR_IP:33456`） | 外部统一入口 |
| X-API-Key | `ricekey_xxxxxxxx...` | init_external_client.py 输出，仅显示一次 |
| 算法清单接口 | `GET /api/external/algorithms` | 返回五算法描述 |
| 生育期接口 | `POST /api/external/phenology/predict` | 同步预测 |
| 任务状态查询 | `GET /api/external/algorithm-tasks/{job_id}` | Hub DB 查询 |
| 结果摘要查询 | `GET /api/external/algorithm-results/{job_id}` | 含 artifact 列表 |
| 文件下载接口 | `GET /api/external/algorithm-artifacts/{id}/download` | 受控下载 |

### 3.2 各算法任务提交接口

外部系统直接向各算法服务提交异步任务：

| 算法 | 提交方式 | 接口 | 进度查询 |
| ---- | -------- | ---- | -------- |
| rice_cultivation_plan | JSON POST | `https://cultivation.rice.vin/api/full-plan/pdf/save` | `GET /api/progress/{task_id}` |
| rgb_fertilizer_prescription | multipart/form-data POST | `https://rgb.rice.vin/api/start-prescription` | `GET /api/progress/{task_id}` |
| uav_multispectral_fertilizer_prescription | multipart/form-data POST | `https://uav.rice.vin/api/start-prescription` | `GET /api/progress/{task_id}` |
| satellite_fertilizer_prescription | JSON POST | `https://satellite.rice.vin/api/gen-rx-from-auto` | `GET /api/progress/{task_id}` |

> 生育期直接通过 Algorithm Hub 调用：`POST /api/external/phenology/predict`，无独立提交接口。

### 3.3 外部部门调用顺序

```
1. GET /api/external/algorithms
   → 确认五算法可用，获取 submit_endpoint

2. POST {service_base_url}/{submit_endpoint}  (含 X-API-Key)
   → 获得 task_id

3. GET {service_base_url}/api/progress/{task_id}  (含 X-API-Key)
   → 轮询直到 status = "succeeded"

4. GET /api/external/algorithm-results/{job_id}  (含 X-API-Key)  【Hub DB】
   → 获得 artifacts 列表（含 public_download_path）

5. GET /api/external/algorithm-artifacts/{artifact_id}/download  (含 X-API-Key)  【Hub 受控下载】
   → 下载文件

6. POST /api/external/phenology/predict  (含 X-API-Key)  【生育期，本轮可选】
   → 同步返回生育期预测结果
```

### 3.4 curl 示例

```bash
HUB="http://YOUR_IP:33456"
KEY="ricekey_your_api_key"

# 1. 获取算法清单
curl -H "X-API-Key: $KEY" "$HUB/api/external/algorithms" | python3 -m json.tool

# 2. 提交栽培方案任务（直接发到 cultivation 服务）
CULTIVATION="http://YOUR_IP:18001"
curl -X POST \
  -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" \
  -d @fixtures/external_api_examples/submit_cultivation_task_request.json \
  "$CULTIVATION/api/full-plan/pdf/save"

# 3. 查询任务状态（cultivation 服务原生接口）
curl -H "X-API-Key: $KEY" "$CULTIVATION/api/progress/TASK_ID"

# 4. 查询结果摘要（Hub DB 接口）
curl -H "X-API-Key: $KEY" "$HUB/api/external/algorithm-results/JOB_ID"

# 5. 下载 artifact（Hub 受控下载）
curl -H "X-API-Key: $KEY" \
  "$HUB/api/external/algorithm-artifacts/ARTIFACT_ID/download" \
  -o result.pdf

# 6. 生育期预测（本轮可选）
curl -X POST \
  -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" \
  -d @fixtures/external_api_examples/phenology_predict_request.json \
  "$HUB/api/external/phenology/predict"
```

### 3.5 Python requests 示例

```python
import time
import requests

HUB = "http://YOUR_IP:33456"
CULTIVATION = "http://YOUR_IP:18001"
API_KEY = "ricekey_your_api_key"

sess = requests.Session()
sess.headers["X-API-Key"] = API_KEY

# 1. 获取算法清单
caps = sess.get(f"{HUB}/api/external/algorithms").raise_for_status() \
    or sess.get(f"{HUB}/api/external/algorithms").json()["data"]["capabilities"]
print(f"算法数量: {len(caps)}")

# 2. 提交任务
payload = {
    "base_info": {"variety": "南粳46", "planting_mode": "transplanting",
                  "target_yield": 650, "field_area": 5.2},
    "fertilizer": {"base_n": 40, "tillering_n": 30, "panicle_n": 30},
    "weather": {"provider": "visual_crossing", "lat": 31.36, "lon": 119.82},
}
submit = sess.post(f"{CULTIVATION}/api/full-plan/pdf/save", json=payload)
submit.raise_for_status()
task_id = submit.json()["data"]["task_id"]
print(f"已提交 task_id={task_id}")

# 3. 轮询状态
while True:
    r = sess.get(f"{CULTIVATION}/api/progress/{task_id}").json()
    status = r["data"]["status"]
    print(f"状态: {status}")
    if status == "succeeded":
        break
    if status == "failed":
        raise RuntimeError(r["data"].get("error_message", "task failed"))
    time.sleep(5)

# 4. 查询结果（需 job_id，从 runtime DB 获取）
# job_id 来自 algorithm_hub 的 algorithm-tasks 接口（如已配置 runtime DB）
# 这里以 task_id 替代演示 — 实际使用请替换为真实 job_id
job_id = task_id  # 替换为 runtime DB job_id
result = sess.get(f"{HUB}/api/external/algorithm-results/{job_id}")
if result.status_code == 503:
    print("Hub DB 未配置，跳过结果摘要查询")
elif result.status_code == 200:
    artifacts = result.json()["data"]["artifacts"]
    print(f"Artifact 数量: {len(artifacts)}")

    # 5. 下载主 artifact
    for art in artifacts:
        if art.get("is_primary"):
            dl = sess.get(
                f"{HUB}{art['public_download_path']}",
                stream=True,
            )
            dl.raise_for_status()
            with open(art["file_name"], "wb") as f:
                for chunk in dl.iter_content(chunk_size=65536):
                    f.write(chunk)
            print(f"已下载: {art['file_name']}")
            break

# 6. 生育期预测（可选）— 使用正确的 PredictRequest schema
import json, pathlib
pheno_payload = json.loads(
    pathlib.Path("fixtures/external_api_examples/phenology_predict_request.json")
    .read_text(encoding="utf-8")
)
pheno = sess.post(f"{HUB}/api/external/phenology/predict", json=pheno_payload)
if pheno.status_code == 503:
    print("生育期服务未配置")
elif pheno.status_code == 200:
    dates = pheno.json()["data"]["result"]["phenology_dates"]
    print(f"成熟预测: {dates.get('maturity')}")
```

### 3.6 错误码说明

| HTTP | error_code | 说明 | 处理建议 |
| ---- | ---------- | ---- | -------- |
| 401 | `UNAUTHORIZED` | API Key 无效或缺失 | 检查 X-API-Key Header |
| 404 | `TASK_NOT_FOUND` | job_id 不存在 | 确认 job_id 来源正确 |
| 404 | `RESULT_NOT_FOUND` | 无结果（任务未完成） | 等待任务 succeeded 后再查 |
| 404 | `ARTIFACT_NOT_FOUND` | artifact_id 不存在 | 确认 artifact_id 来源正确 |
| 404 | `ARTIFACT_NOT_AVAILABLE` | 任务未成功 | 等待任务 succeeded |
| 503 | `DATABASE_NOT_CONFIGURED` | Hub runtime DB 未配置 | 平台配置问题，联系平台方 |
| 503 | `PHENOLOGY_SERVICE_NOT_CONFIGURED` | 生育期服务未配置 | 平台配置问题，联系平台方 |
| 503 | `PHENOLOGY_SERVICE_UNAVAILABLE` | 生育期服务连接失败 | 服务重启中，稍后重试 |

### 3.7 文件下载说明

- 所有大文件通过 `GET /api/external/algorithm-artifacts/{artifact_id}/download` 下载
- 下载需要有效 X-API-Key
- 响应头包含 `Content-Disposition: attachment; filename="..."`
- 支持流式接收（文件可能较大，建议使用 stream=True）
- **不允许**直接读取 `storage_uri` 或服务器文件路径 — API 返回的 artifact 信息中也不会包含这些字段

---

---

## 四、联调顺序建议

按阶段推进，每阶段全部 PASS 后再进入下一阶段。

### 阶段 1：只读检查

```bash
GET /api/external/algorithms      # 确认五算法清单、鉴权生效
GET /api/external/manifest        # 同上（legacy alias）
GET /api/external/docs            # 接口说明页（无需 Key）
```

运行 smoke（无需服务在线）：

```bash
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --skip-submit --skip-phenology
```

预期：hub 相关 PASS，算法服务 SKIP_EXPECTED（未运行），0 FAIL。

### 阶段 2：同步能力

```bash
POST /api/external/phenology/predict
```

```bash
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --include-phenology-live
```

预期：`phenology_hub_proxy` PASS 或 SKIP_EXPECTED（服务未配置）。

### 阶段 3：异步轻量任务（cultivation + satellite）

```bash
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --cultivation-url http://127.0.0.1:18001 \
    --satellite-url http://127.0.0.1:24255 \
    --submit-cultivation --submit-satellite \
    --wait-seconds 90
```

预期：cultivation 和 satellite `[submit]` 检查 PASS 或 SKIP_DISABLED（超时）。

### 阶段 4：影像任务（RGB + UAV）

需要外部系统提供 GeoTIFF 样例文件，参见：

- `fixtures/external_submit_inputs/rgb/README.md`
- `fixtures/external_submit_inputs/uav/README.md`

```bash
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --rgb-url http://127.0.0.1:18256 \
    --uav-url http://127.0.0.1:18255 \
    --submit-rgb --submit-uav \
    --input-dir /path/to/sample/images \
    --wait-seconds 120
```

若无样例文件，RGB/UAV submit 显示 `SKIP_MISSING_INPUT`，不计 FAIL。

### 阶段 5：artifact 下载审计

```bash
# 先从 algorithm-results 获取 artifact_id，再验证下载
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --test-artifact-id <ARTIFACT_UUID>
```

预期：Content-Disposition、Content-Type 正确，无内部路径泄露。

---

## 六、回滚策略

| 异常场景 | 回滚操作 | 影响范围 |
| -------- | -------- | -------- |
| DB 写入异常 | `unset RICE_ALGORITHMS_DATABASE_URL`，hub 进入 no-op 模式 | 仅影响 DB 相关接口（algorithm-tasks/results），算法核心不受影响 |
| Artifact storage 异常 | 切回 `ARTIFACT_STORAGE_BACKEND=local` 或暂停下载接口 | 仅影响 artifact 下载 |
| 外部 API 滥用 | 在 DB 中 `UPDATE alg.external_api_keys SET status='revoked'` | 立即生效（需重启 hub 或 hub 读 DB 校验时生效） |
| 生育期服务异常 | `unset RICE_PHENOLOGY_INTERNAL_BASE_URL`，hub 返回 503 | 只影响 `/api/external/phenology/predict` |
| 四个异步服务之一异常 | 单独重启该服务，其他服务不受影响 | 仅影响该算法 |

---

## 七、安全边界确认清单

在向外部部门开放测试环境前，逐项确认：

- [ ] `RICE_EXTERNAL_API_KEY` 已配置，hub 不在 open mode（观察 warning 日志）
- [ ] API Key 通过加密渠道交付给外部部门，不在明文文档中保存
- [ ] `RICE_ALGORITHMS_DATABASE_URL` 不暴露给外部系统
- [ ] `ARTIFACT_STORAGE_ROOT` 路径只有 rice-algorithms 服务可读写
- [ ] `smoke_external_algorithm_api.py` 运行结果 0 FAIL
- [ ] `check_artifact_storage.py` 运行结果 PASS
- [ ] Artifact 响应中不含 `storage_uri`、`localhost`、原始文件路径

---

## 附录

| 文件 | 说明 |
| ---- | ---- |
| [scripts/init_algorithm_runtime_db.py](../scripts/init_algorithm_runtime_db.py) | 初始化 runtime DB |
| [scripts/check_algorithm_runtime_db.py](../scripts/check_algorithm_runtime_db.py) | 检查 runtime DB 健康状态 |
| [scripts/check_artifact_storage.py](../scripts/check_artifact_storage.py) | 检查 artifact storage |
| [scripts/init_external_client.py](../scripts/init_external_client.py) | 初始化 external client + API key |
| [scripts/smoke_external_algorithm_api.py](../scripts/smoke_external_algorithm_api.py) | 外部 API smoke 测试 |
| [docs/external_algorithm_api_integration.md](external_algorithm_api_integration.md) | 完整 API 参考文档 |
| [migrations/001_alg_schema.sql](../migrations/001_alg_schema.sql) | Runtime DB schema |
| [migrations/002_external_api.sql](../migrations/002_external_api.sql) | 外部接入表 migration |
| [algorithm_hub/README.md](../algorithm_hub/README.md) | Hub 服务说明 |
| [fixtures/external_api_examples/](../fixtures/external_api_examples/) | 请求/响应示例 |
