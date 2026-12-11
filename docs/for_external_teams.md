# 水稻算法平台 · 外部系统接入指南

**版本**：1.0 &nbsp;|&nbsp; **适用对象**：对接外部业务系统的研发团队

> 本文档由平台方提供，包含联调所需的全部接口信息、示例代码和注意事项。  
> **API Key 和正式 Base URL 通过加密渠道单独交付，不在本文档中。**

---

## 一、接入概览

平台对外提供 **五个算法能力**，统一通过 Algorithm Hub 鉴权和转发：

| # | 算法 Key | 名称 | 执行模式 |
| - | -------- | ---- | -------- |
| 1 | `rice_cultivation_plan` | 水稻栽培方案 | 异步 |
| 2 | `rgb_fertilizer_prescription` | RGB 影像施肥处方 | 异步 |
| 3 | `uav_multispectral_fertilizer_prescription` | 无人机多光谱施肥处方 | 异步 |
| 4 | `satellite_fertilizer_prescription` | 卫星遥感施肥处方 | 异步 |
| 5 | `rice_phenology_prediction` | 水稻生育期预测 | 同步（可选） |

**本轮对接优先级**：四个异步算法（编号 1–4）为必须接入能力；生育期预测（编号 5）已开放，本轮可暂不接入。

---

## 二、鉴权

所有接口（除 `/api/health`、`/api/external/docs`）均需在 HTTP Header 中携带：

```http
X-API-Key: YOUR_API_KEY
```

- API Key 由平台方通过加密渠道单独提供
- Key 格式：`ricekey_` + 32位十六进制字符
- Key 泄露或需更换，请立即联系平台方

**鉴权失败响应：**

```json
{
  "detail": {
    "code": 401,
    "error_code": "UNAUTHORIZED",
    "error_message": "Invalid or missing X-API-Key"
  }
}
```

---

## 三、快速接入流程

```
第一步：GET /api/external/algorithms
        获取五算法能力清单，获取各算法服务的 base_url 和 submit_endpoint

第二步：POST {algorithm_base_url}/{submit_endpoint}   (附 X-API-Key)
        向对应算法服务提交任务
        → 返回 task_id

第三步：GET {algorithm_base_url}/api/progress/{task_id}   (附 X-API-Key)
        轮询任务状态，直到 status = "succeeded"

第四步：GET {hub_base_url}/api/external/algorithm-results/{job_id}   (附 X-API-Key)
        获取结果摘要和 artifact 文件列表

第五步：GET {hub_base_url}/api/external/algorithm-artifacts/{artifact_id}/download   (附 X-API-Key)
        下载结果文件（PDF、ZIP、GeoTIFF 等）
```

> **生育期（可选）**：`POST {hub_base_url}/api/external/phenology/predict` 同步返回，无需轮询。

---

## 四、Hub 接口详情

**Base URL**：`https://hub.rice.vin`（测试环境由平台方另行提供）

### 4.1 获取算法清单

```http
GET /api/external/algorithms
X-API-Key: YOUR_API_KEY
```

**响应示例（节选）：**

```json
{
  "code": 200,
  "data": {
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
      }
    ]
  }
}
```

### 4.2 查询 Hub DB 任务状态

```http
GET /api/external/algorithm-tasks/{job_id}
X-API-Key: YOUR_API_KEY
```

> `job_id` 由平台 runtime DB 生成，从 `/api/external/algorithm-tasks` 列表获取。

### 4.3 获取结果摘要 + artifact 列表

```http
GET /api/external/algorithm-results/{job_id}
X-API-Key: YOUR_API_KEY
```

**响应示例：**

```json
{
  "code": 200,
  "data": {
    "job_id": "3f7a2b1c-...",
    "status": "succeeded",
    "artifacts": [
      {
        "artifact_id": "a1b2c3d4-...",
        "artifact_type": "pdf_report",
        "file_name": "cultivation_plan.pdf",
        "mime_type": "application/pdf",
        "size_bytes": 245760,
        "is_primary": true,
        "public_download_path": "/api/external/algorithm-artifacts/a1b2c3d4-.../download"
      }
    ]
  }
}
```

### 4.4 下载 Artifact 文件

```http
GET /api/external/algorithm-artifacts/{artifact_id}/download
X-API-Key: YOUR_API_KEY
```

- 响应为二进制文件流，Content-Type 与文件类型一致
- 响应头包含 `Content-Disposition: attachment; filename="..."`
- 建议使用流式接收（大文件）

### 4.5 生育期预测（同步，可选）

```http
POST /api/external/phenology/predict
Content-Type: application/json
X-API-Key: YOUR_API_KEY
```

**请求体：**

```json
{
  "weather": {
    "dates": ["2026-06-01", "2026-06-02", "...（逐日，与 tmax/tmin 等长）"],
    "tmax": [29, 30, 31, "...（日最高温 ℃）"],
    "tmin": [21, 22, 22, "...（日最低温 ℃）"]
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

> `variety_params.params` 为 11 个浮点数，顺序固定：播种深度/纬度/OT/TS/PS/IE/FDF/伸长节间数/花期热胁迫系数/移栽GDD/移栽PDT。  
> 直播稻：最后两项填 0.0，`transplanting_date` 填 null。

**响应示例：**

```json
{
  "code": 200,
  "data": {
    "algorithm_key": "rice_phenology_prediction",
    "execution_mode": "sync",
    "status": "succeeded",
    "result": {
      "phenology_dates": {
        "sowing": "2026-06-01",
        "emergence": "2026-06-09",
        "tillering": "2026-07-03",
        "jointing": "2026-07-25",
        "heading": "2026-08-15",
        "maturity": "2026-10-01"
      },
      "warnings": ["品种参数来源未经专家确认，结果仅供参考"]
    },
    "numeric_result_allowed": false,
    "review_required": true
  }
}
```

---

## 五、各算法任务提交接口

### 5.1 水稻栽培方案（rice_cultivation_plan）

**Base URL**：`https://cultivation.rice.vin`

```http
POST /api/full-plan/pdf/save
Content-Type: application/json
X-API-Key: YOUR_API_KEY
```

**请求体示例：**

```json
{
  "base_info": {
    "variety": "南粳46",
    "planting_mode": "transplanting",
    "target_yield": 650,
    "field_area": 5.0
  },
  "fertilizer": {
    "base_n": 40,
    "tillering_n": 30,
    "panicle_n": 30
  },
  "weather": {
    "provider": "visual_crossing",
    "lat": 31.36,
    "lon": 119.82
  }
}
```

**响应：**

```json
{"code": 200, "data": {"task_id": "abc123...", "status": "pending"}}
```

**进度查询：** `GET /api/progress/{task_id}`

### 5.2 卫星遥感施肥处方（satellite_fertilizer_prescription）

**Base URL**：`https://satellite.rice.vin`

```http
POST /api/gen-rx-from-auto
Content-Type: application/json
X-API-Key: YOUR_API_KEY
```

**请求体示例：**

```json
{
  "aoi": {
    "type": "Polygon",
    "coordinates": [[[119.82, 31.36], [119.84, 31.36],
                     [119.84, 31.38], [119.82, 31.38],
                     [119.82, 31.36]]]
  },
  "date_range": {"start": "2026-06-01", "end": "2026-06-15"},
  "output_mode": "qualitative"
}
```

**进度查询：** `GET /api/progress/{task_id}`

### 5.3 RGB 施肥处方（rgb_fertilizer_prescription）

**Base URL**：`https://rgb.rice.vin`

```http
POST /api/start-prescription
Content-Type: multipart/form-data
X-API-Key: YOUR_API_KEY
```

上传 RGB 正射影像（GeoTIFF），字段名 `file`。  
**进度查询：** `GET /api/progress/{task_id}`

### 5.4 无人机多光谱处方（uav_multispectral_fertilizer_prescription）

**Base URL**：`https://uav.rice.vin`

```http
POST /api/start-prescription
Content-Type: multipart/form-data
X-API-Key: YOUR_API_KEY
```

上传多光谱影像（R/G/RE/NIR 四波段 GeoTIFF），字段名 `file`。  
**进度查询：** `GET /api/progress/{task_id}`

---

## 六、curl 完整示例

```bash
HUB="https://hub.rice.vin"
CULT="https://cultivation.rice.vin"
KEY="YOUR_API_KEY"

# 1. 获取能力清单
curl -H "X-API-Key: $KEY" "$HUB/api/external/algorithms"

# 2. 提交栽培方案任务
curl -X POST \
  -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" \
  -d '{"base_info":{"variety":"南粳46","planting_mode":"transplanting","target_yield":650,"field_area":5.0},"fertilizer":{"base_n":40,"tillering_n":30,"panicle_n":30},"weather":{"provider":"visual_crossing","lat":31.36,"lon":119.82}}' \
  "$CULT/api/full-plan/pdf/save"

# 3. 查询任务状态
curl -H "X-API-Key: $KEY" "$CULT/api/progress/TASK_ID"

# 4. 获取结果摘要
curl -H "X-API-Key: $KEY" "$HUB/api/external/algorithm-results/JOB_ID"

# 5. 下载 PDF
curl -H "X-API-Key: $KEY" \
  -o cultivation_plan.pdf \
  "$HUB/api/external/algorithm-artifacts/ARTIFACT_ID/download"

# 6. 生育期预测（同步）
curl -X POST \
  -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" \
  -d @fixtures/external_api_examples/phenology_predict_request.json \
  "$HUB/api/external/phenology/predict"
```

---

## 七、Python 完整示例

```python
import time
import requests

HUB = "https://hub.rice.vin"          # 替换为实际 Base URL
CULTIVATION = "https://cultivation.rice.vin"
KEY = "YOUR_API_KEY"

sess = requests.Session()
sess.headers["X-API-Key"] = KEY

# 1. 获取能力清单
caps = sess.get(f"{HUB}/api/external/algorithms").raise_for_status() \
       or sess.get(f"{HUB}/api/external/algorithms").json()["data"]["capabilities"]

# 2. 提交栽培方案任务
payload = {
    "base_info": {
        "variety": "南粳46",
        "planting_mode": "transplanting",
        "target_yield": 650,
        "field_area": 5.0,
    },
    "fertilizer": {"base_n": 40, "tillering_n": 30, "panicle_n": 30},
    "weather": {"provider": "visual_crossing", "lat": 31.36, "lon": 119.82},
}
r = sess.post(f"{CULTIVATION}/api/full-plan/pdf/save", json=payload)
r.raise_for_status()
task_id = r.json()["data"]["task_id"]
print(f"任务已提交: task_id={task_id}")

# 3. 轮询进度（等待完成）
while True:
    prog = sess.get(f"{CULTIVATION}/api/progress/{task_id}").json()
    status = prog["data"]["status"]
    print(f"当前状态: {status}")
    if status == "succeeded":
        break
    if status == "failed":
        raise RuntimeError(prog["data"].get("error_message", "task failed"))
    time.sleep(5)

# 4. 查询 Hub 结果摘要（需 job_id，从 runtime DB 获取）
# job_id 通过 GET /api/external/algorithm-tasks 查询平台 runtime DB 获取
# 以下 JOB_ID 替换为真实值
result = sess.get(f"{HUB}/api/external/algorithm-results/JOB_ID")
if result.status_code == 200:
    for art in result.json()["data"]["artifacts"]:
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

# 5. 生育期预测（可选，同步）
import json
from pathlib import Path

pheno_payload = json.loads(
    Path("fixtures/external_api_examples/phenology_predict_request.json")
    .read_text(encoding="utf-8")
)
pheno = sess.post(f"{HUB}/api/external/phenology/predict", json=pheno_payload)
if pheno.status_code == 200:
    dates = pheno.json()["data"]["result"]["phenology_dates"]
    print(f"预测成熟日期: {dates.get('maturity')}")
elif pheno.status_code == 503:
    print("生育期服务未配置（联系平台方）")
```

---

## 八、错误码速查

| HTTP | error_code | 说明 | 处理建议 |
| ---- | ---------- | ---- | -------- |
| 401 | `UNAUTHORIZED` | X-API-Key 无效或缺失 | 检查 Header，确认 Key 未过期 |
| 404 | `TASK_NOT_FOUND` | job_id 不存在 | 确认 job_id 来源正确 |
| 404 | `RESULT_NOT_FOUND` | 任务未完成或无结果 | 等待任务 succeeded 后再查 |
| 404 | `ARTIFACT_NOT_FOUND` | artifact_id 不存在 | 确认 artifact_id 来源正确 |
| 404 | `ARTIFACT_NOT_AVAILABLE` | 任务未成功，文件不可用 | 等待任务 succeeded |
| 503 | `DATABASE_NOT_CONFIGURED` | Hub runtime DB 未配置 | 联系平台方 |
| 503 | `PHENOLOGY_SERVICE_NOT_CONFIGURED` | 生育期服务未配置 | 联系平台方 |
| 503 | `PHENOLOGY_SERVICE_UNAVAILABLE` | 生育期服务不可用 | 稍后重试 |
| 503 | `PHENOLOGY_SERVICE_TIMEOUT` | 生育期服务超时 | 稍后重试 |

---

## 九、安全边界与使用限制

外部系统在接入过程中**必须遵守**以下约定：

1. **不得直接连接平台内部 PostgreSQL 数据库**
2. **不得尝试获取文件在服务器的原始路径**，下载只能通过 `artifact_id`
3. **不得将算法结果自动写入施肥记录、农事记录或产量记录**，须经人工审核
4. **`numeric_result_allowed=false` 的结果**（全部五个算法均为 false）不能直接用于数值决策
5. **`failed` 状态任务**平台不会包装成 success，外部系统应正确处理失败状态
6. **生育期同步结果**不视为平台业务系统（rice_agent_system）的可信 result_id，不能冒充业务结果
7. **API Key 不得在代码仓库中明文存储**，建议通过环境变量或密钥管理服务注入

---

## 十、文件下载注意事项

- 文件通过 Hub 受控下载接口提供，响应头含 `Content-Disposition: attachment; filename="..."`
- 支持大文件流式下载，建议使用 `stream=True`（Python requests）或分块接收
- 下载链接通过 `public_download_path` 字段获得，格式为 `/api/external/algorithm-artifacts/{id}/download`
- 文件大小可从 `size_bytes` 字段预估（可能为 null）

---

## 十一、联调环境信息

| 项目 | 值 |
| ---- | -- |
| Hub Base URL | 由平台方单独提供 |
| X-API-Key | 由平台方通过加密渠道提供 |
| 接入文档页面 | `{hub_base_url}/api/external/docs` |
| Swagger 文档 | `{hub_base_url}/docs` |
| 联系方式 | 由平台方单独提供 |

---

## 十二、真实任务联调准备

### 12.1 建议的联调推进阶段

**不要跳步骤**——每阶段验证通过后再进入下一阶段。

#### 阶段 1：只读检查（无需提交任何任务）

```bash
# 获取算法清单（验证鉴权 + 服务可达）
curl -H "X-API-Key: $KEY" "$HUB/api/external/algorithms"

# 获取接口说明页
curl "$HUB/api/external/docs"
```

预期：返回 5 个算法能力，`numeric_result_allowed=false`，`review_required=true`。

#### 阶段 2：同步能力验证

```bash
curl -X POST \
  -H "X-API-Key: $KEY" \
  -H "Content-Type: application/json" \
  -d @fixtures/external_api_examples/phenology_predict_request.json \
  "$HUB/api/external/phenology/predict"
```

预期：同步返回 `phenology_dates`，无需轮询。

#### 阶段 3：异步轻量任务

```bash
# 栽培方案（JSON 请求，无需影像文件）
CULTIVATION="http://YOUR_IP:18001"
curl -X POST \
  -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d @fixtures/external_submit_inputs/cultivation_minimal_request.json \
  "$CULTIVATION/api/full-plan/pdf/save"
# → 返回 task_id，然后轮询：
curl -H "X-API-Key: $KEY" "$CULTIVATION/api/progress/TASK_ID"

# 卫星遥感（JSON 请求，会触发真实 Sentinel-2 检索）
SATELLITE="http://YOUR_IP:24255"
curl -X POST \
  -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d @fixtures/external_submit_inputs/satellite_minimal_request.json \
  "$SATELLITE/api/gen-rx-from-auto"
```

#### 阶段 4：影像任务（需外部提供样例文件）

RGB 和 UAV 任务需要外部系统提供样例影像文件，具体要求见：

- `fixtures/external_submit_inputs/rgb/README.md`
- `fixtures/external_submit_inputs/uav/README.md`

```bash
# RGB 上传
curl -X POST \
  -H "X-API-Key: $KEY" \
  -F "file=@your_rgb_field.tif" \
  -F "mode=single_upload" -F "zone_count=4" \
  "http://YOUR_IP:18256/api/start-prescription"

# UAV 多光谱上传
curl -X POST \
  -H "X-API-Key: $KEY" \
  -F "file=@your_multispectral.tif" \
  -F "index_type=NDRE" -F "zone_count=4" \
  "http://YOUR_IP:18255/api/start-prescription"
```

#### 阶段 5：artifact 下载验证

```bash
# 查询 Hub 结果摘要（需 job_id，从 runtime DB 获取）
curl -H "X-API-Key: $KEY" "$HUB/api/external/algorithm-results/JOB_ID"

# 获取 artifact public_download_path 后下载
curl -H "X-API-Key: $KEY" \
  "$HUB/api/external/algorithm-artifacts/ARTIFACT_ID/download" \
  -o result.pdf
```

### 12.2 外部系统提供样例文件清单

| 算法 | 需要外部提供 | 格式要求 |
| ---- | ------------ | -------- |
| 栽培方案 | 品种、区域、播栽方式、目标产量 | JSON（见 cultivation_minimal_request.json） |
| 卫星处方 | AOI Polygon、日期范围 | JSON（见 satellite_minimal_request.json） |
| RGB 处方 | RGB 正射影像 | GeoTIFF，EPSG:4326 或 32650 |
| UAV 多光谱 | 多光谱影像（含 RedEdge/NIR） | GeoTIFF，5 波段 |
| 生育期预测 | 逐日气象数据、品种参数 | JSON（见 phenology_predict_request.json） |

### 12.3 常见联调问题

**Q：任务状态一直是 `pending`，没有进入 `running`？**

A：检查算法服务是否正常运行（curl /api/health），检查 Redis 连接（cultivation 服务需要 Redis 或开启 ALLOW_LOCAL_TASK_STORE）。

**Q：卫星任务提交后长时间无响应？**

A：Sentinel-2 检索依赖外部 STAC API；网络不可达时任务会超时失败。建议在 `--wait-seconds` 内等待至少 90 秒。

**Q：RGB/UAV 任务返回 422 错误？**

A：检查 GeoTIFF 文件坐标系（需 EPSG:4326 或 EPSG:32650）和波段数（RGB=3，UAV=5）。

**Q：下载接口返回 503 DATABASE_NOT_CONFIGURED？**

A：Hub runtime DB 未配置。任务虽已执行，但 Hub 无法查到 artifact 记录。联系平台方配置 RICE_ALGORITHMS_DATABASE_URL。

### 12.4 安全边界再次提示

- **数据库不对外开放**：所有查询通过 HTTP API 完成
- **storage_uri 不对外返回**：artifact 下载只通过 `artifact_id` 受控提供
- **大文件不进 PostgreSQL**：所有 artifact 文件存储在 artifact storage（本地/MinIO）
- **job_id 不是 rice_agent_system 业务 result_id**：不能将算法结果 job_id 当作业务系统的可信结果 ID 直接使用
- **结果必须经人工审核**：`numeric_result_allowed=false`，`review_required=true` 适用于全部五个算法

---

*本文档由水稻算法平台自动生成 · algorithm_hub v0.2.0*
