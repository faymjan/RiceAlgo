# Algorithm Services Inventory

> 生成时间：2026-05-23
> 用途：大模型系统接入前的服务清单，记录各算法服务的入口、端口、接口和改造状态。

---

## 总览

| 算法 | 目录 | 入口文件 | 默认端口 | 框架 |
|------|------|----------|----------|------|
| 水稻栽培方案 | `cultivation_algorithm/` | `main.py` | **18001** | FastAPI |
| RGB 施肥处方 | `rgb_fertilizer/` | `web_app.py` | **18256** | FastAPI |
| 无人机多光谱施肥 | `uav_multispectral_fertilizer/` | `web_app.py` | **18255** | FastAPI |
| 卫星施肥处方 | `satellite_fertilizer/` | `web_app.py` | **24255** | FastAPI |
| 水稻生育期预测 | `rice_phenology_algorithm/` | `main.py` | **19094** | FastAPI + Java |

---

## 1. cultivation_algorithm（水稻栽培方案）

### 启动命令

```bash
# 方式一（推荐）
cd cultivation_algorithm
SMART_PORT=18001 python -m uvicorn main:app --host 127.0.0.1 --port 18001

# 方式二（直接运行）
cd cultivation_algorithm
python main.py
# 默认读取 SMART_PORT 环境变量，未设置则使用 18001

# 方式三（开发模式，PowerShell）
cd cultivation_algorithm
$env:SMART_PORT=18001; python -m uvicorn main:app --host 127.0.0.1 --port 18001 --reload
```

### 核心接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查（新增） |
| GET | `/api/v1/health` | 健康检查（原有） |
| POST | `/api/full-plan/pdf/save` | **主入口**：提交栽培方案任务，返回 task_id |
| GET | `/api/progress/{task_id}` | 查询任务进度 |
| GET | `/api/download/pdf/{report_id}` | 下载 PDF 报告 |
| GET | `/api/download/json/{report_id}` | 下载 JSON 结果 |
| POST | `/api/v1/full-plan` | 同步获取方案 JSON（联调用） |

### 主任务请求字段（POST /api/full-plan/pdf/save）

```json
{
  "plantingVariety": "南粳46",
  "actualSowingDate": "2024-05-15",
  "targetYield": 650,
  "latitude": 31.5,
  "longitude": 121.3,
  "location": "上海崇明",
  "seedPurity": 0.95,
  "germinationRate": 0.90,
  "emergenceRate": 0.85,
  "cultivar": { "gw": 25.0 },
  "options": {
    "strict_weather": true,
    "allow_non_weather_defaults": false
  }
}
```

### 进度接口返回字段（GET /api/progress/{task_id}）

```json
{
  "code": 200,
  "data": {
    "task_id": "abc123",
    "status": "RUNNING",
    "normalized_status": "running",
    "progress": 70,
    "pct": 70,
    "message": "渲染 PDF 并写入文件",
    "report_id": null,
    "pdf_download_url": "/api/download/pdf/{report_id}",
    "json_result_url": "/api/download/json/{report_id}",
    "error": null,
    "start_time": "2024-06-01T10:00:00",
    "end_time": null,
    "elapsed_seconds": 12.3
  },
  "msg": "渲染 PDF 并写入文件"
}
```

> `status` 原始值：`RUNNING / SUCCESS / FAILED`
> `normalized_status` 统一值：`running / finished / error`
> `pct` 与 `progress` 相同，供统一调度层使用

---

## 2. rgb_fertilizer（RGB 施肥处方）

### 启动命令

```bash
cd rgb_fertilizer
SMART_PORT=18256 python -m uvicorn web_app:app --host 127.0.0.1 --port 18256

# 或直接（默认端口已是 18256）
python -m uvicorn web_app:app --host 127.0.0.1 --port 18256
```

### 核心接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查（新增） |
| GET | `/health` | 健康检查（原有） |
| POST | `/api/start-prescription` | **主入口**：上传 RGB TIFF，提交处方任务 |
| GET | `/api/progress/{task_id}` | 查询任务进度 |
| GET | `/api/download-zip/{task_basename}` | 下载结果 ZIP |
| GET | `/download/{rel_path}` | 按相对路径下载单个文件 |

### 主任务请求字段（POST /api/start-prescription，multipart/form-data）

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `image` | File | 是 | RGB 多波段 TIFF |
| `fertilizer_type` | string | 否 | `urea`（默认）/ `ammonium_sulfate` / `custom` |
| `nitrogen_percent` | float | 条件 | `custom` 时必填，含氮量(%) |
| `Ns` | float | 否 | 标准施氮量 kg/ha，默认 100 |
| `DAT` | int | 否 | 移栽后天数，默认 30 |
| `crop_type` | string | 否 | `rice`（默认）/ `wheat` |
| `boundary` | File | 否 | 田块边界 Shapefile（.zip） |

### 进度接口返回字段

```json
{
  "code": 200,
  "data": {
    "task_id": "xyz789",
    "status": "running",
    "pct": 65,
    "msg": "处方计算中 (65%)",
    "elapsed_seconds": 8.2,
    "stages": [
      {"name": "影像读取与预处理", "status": "finish"},
      {"name": "长势反演与指数计算", "status": "process"},
      {"name": "智能决策与处方生成", "status": "wait"},
      {"name": "专题图与报告渲染", "status": "wait"}
    ],
    "result": null
  }
}
```

---

## 3. uav_multispectral_fertilizer（无人机多光谱施肥）

### 启动命令

```bash
cd uav_multispectral_fertilizer
python -m uvicorn web_app:app --host 127.0.0.1 --port 18255
```

### 核心接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查（原有） |
| POST | `/api/start-prescription` | **主入口**：上传多光谱 TIFF，提交处方任务 |
| POST | `/api/start-prescription-multifiles` | 分波段上传（R/G/RE/NIR 四个文件） |
| POST | `/api/start-prescription-path` | 路径模式（服务器本地文件） |
| GET | `/api/progress/{task_id}` | 查询任务进度 |
| GET | `/download/{rel_path}` | 下载结果文件 |
| POST | `/api/multispectral-diagnosis` | 同步诊断（不走异步） |

### 主任务请求字段（POST /api/start-prescription，multipart/form-data）

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `image` | File | 是 | 多波段 TIFF（需含 R/G/RE/NIR） |
| `fertilizer_type` | string | 否 | `urea`（默认）/ `ammonium_sulfate` / `custom` |
| `nitrogen_percent` | float | 条件 | `custom` 时必填 |
| `Ns` | float | 否 | 标准施氮量 kg/ha，默认 100 |
| `DAT` | int | 否 | 移栽后天数，默认 30 |
| `crop_type` | string | 否 | `rice` / `wheat` |
| `region_code` | string | 否 | `jiangsu` / `shanghai` |

### 进度接口返回字段

与 rgb_fertilizer 相同结构（`status: running/finished/error`，`pct`，`stages`）

---

## 4. satellite_fertilizer（卫星施肥处方）

### 启动命令

```bash
cd satellite_fertilizer
python scripts/run.py
# 或
SMART_PORT=24255 python -m uvicorn web_app:app --host 127.0.0.1 --port 24255
```

### 核心接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查（原有） |
| POST | `/api/gen-rx-from-auto` | **主入口**：AOI + 日期范围，自动拉取卫星影像生成处方 |
| POST | `/api/start-prescription` | 上传本地影像模式 |
| GET | `/api/progress/{task_id}` | 查询任务进度 |
| GET | `/api/report/{task_id}` | 获取任务报告（任务完成后） |
| GET | `/download/{rel_path}` | 下载结果文件 |

### 主任务请求字段（POST /api/gen-rx-from-auto，JSON）

```json
{
  "aoi_geojson": {
    "type": "FeatureCollection",
    "features": [{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [...]}}]
  },
  "date_start": "2024-06-01",
  "date_end": "2024-06-30",
  "max_cloud_cover": 20,
  "fertilizer_type": "urea",
  "Ns": 100.0,
  "DAT": 30,
  "crop_type": "rice",
  "R_product": 15.0,
  "target_fertilization_date": "2024-06-25",
  "max_scene_age_days": 10,
  "qualitative_cloud_threshold": 25.0,
  "push_mode": "local_qr",
  "region_code": "jiangsu"
}
```

### 进度接口返回字段

与 uav_multispectral_fertilizer 相同结构（`status: running/finished/error`，`pct`，`stages`）

---

## 改造状态汇总

| 项目 | /api/health | API_KEY 中间件 | normalized_status/pct | 端口固定 | 核心算法改动 | alg bypass 写入 |
|------|-------------|----------------|----------------------|----------|-------------|-----------------|
| cultivation_algorithm | ✅ 新增 | ✅ 原有（ENABLE_AUTH + API_KEYS） | ✅ 新增 | ✅ 18001（__main__） | ❌ 无 | ✅ 已接入 |
| rgb_fertilizer | ✅ 新增 | ✅ 新增中间件 | — 原有 pct/status | ✅ 18256（原有） | ❌ 无 | ✅ 已接入 |
| uav_multispectral_fertilizer | ✅ 原有 | ✅ 新增中间件 | — 原有 pct/status | ✅ 18255（原有） | ❌ 无 | ✅ 已接入 |
| satellite_fertilizer | ✅ 原有 | ✅ 新增中间件 | — 原有 pct/status | ✅ 24255（原有） | ❌ 无 | ✅ 已接入 |
| rice_phenology_algorithm | ✅ 原有 | ❌ 无（内网服务） | — 同步返回 | ✅ 19094 | ❌ 无（Java 原样） | — 同步，无需 |

---

## Algorithm Runtime 旁路写入（alg schema）

> 关联文件：`algorithm_runtime/alg_bypass.py`
> 数据库：`rice_algorithms_runtime`，schema `alg`
> 迁移：`migrations/001_alg_schema.sql`
> 启用：设置 `RICE_ALGORITHMS_DATABASE_URL` 环境变量；未配置时所有写入为 no-op。

### 旁路写入流程

每个异步算法服务在任务生命周期的四个节点调用旁路函数：

| 节点 | 调用函数 | 写入表 |
| --- | --- | --- |
| 任务创建 | `bypass_create_job()` | `alg.algorithm_jobs` |
| 任务开始 | `bypass_start_job()` | `alg.algorithm_jobs` |
| 进度更新 | `bypass_progress()` | `alg.algorithm_jobs` + `alg.algorithm_events` |
| 任务完成 | `bypass_complete_job()` | `alg.algorithm_results` + `alg.algorithm_artifacts` + `alg.result_bundles` |
| 任务失败 | `bypass_fail_job()` | `alg.algorithm_jobs` + `alg.algorithm_events` |

### 安全约束（SAFETY_POLICIES）

所有五个算法的结果记录强制设置：

```python
numeric_result_allowed = False   # 禁止直接用于数值决策
review_required        = True    # 必须人工审核后方可执行
```

被阻断的直接操作（`blocked_actions`）：

- `apply_fertilizer_directly`
- `create_fertilizer_record_directly`（rgb / uav / satellite）
- `create_farm_operation_record_directly`（cultivation）

### 产出文件

任务完成后，在任务输出目录中写入两个文件：

| 文件 | 说明 |
| --- | --- |
| `result_metadata.json` | 原有统一接入协议文件（未改动） |
| `summary.json` | 新增：含安全元数据的标准摘要，由 `make_summary_json()` 生成 |

### 启用方式

```bash
export RICE_ALGORITHMS_DATABASE_URL="postgresql+asyncpg://user:pass@host:5432/rice_algorithms_runtime"
# 首次建表（服务启动时自动执行，或手动执行迁移）
psql rice_algorithms_runtime < migrations/001_alg_schema.sql
```

---

## API_KEY 使用说明

所有异步服务统一支持可选 API_KEY 鉴权（rice_phenology_algorithm 为内网服务，不启用 API_KEY）：

```bash
# 启动时设置（逗号分隔多个 key）
export API_KEYS="your-secret-key-1,your-secret-key-2"

# 请求时携带
curl -H "X-API-Key: your-secret-key-1" http://127.0.0.1:18001/api/health

# 不设置 API_KEYS 时，所有请求不校验（开发模式）
```

> cultivation_algorithm 额外支持 `ENABLE_AUTH=1` 开关，需同时设置才生效。
> 其他三个服务只要 `API_KEYS` 非空即自动开启校验。

---

## Smoke 测试最小数据

### cultivation_algorithm 测试 JSON

```json
{
  "plantingVariety": "南粳46",
  "actualSowingDate": "2024-05-15",
  "targetYield": 650,
  "latitude": 31.5,
  "longitude": 121.3,
  "location": "上海崇明",
  "seedPurity": 0.95,
  "germinationRate": 0.90,
  "emergenceRate": 0.85,
  "cultivar": { "gw": 25.0 },
  "options": { "allow_non_weather_defaults": true }
}
```

### satellite_fertilizer 测试 AOI GeoJSON

```json
{
  "aoi_geojson": {
    "type": "FeatureCollection",
    "features": [{
      "type": "Feature",
      "geometry": {
        "type": "Polygon",
        "coordinates": [[
          [121.3, 31.5], [121.31, 31.5], [121.31, 31.51], [121.3, 31.51], [121.3, 31.5]
        ]]
      },
      "properties": {}
    }]
  },
  "date_start": "2024-06-01",
  "date_end": "2024-06-30",
  "max_cloud_cover": 30,
  "fertilizer_type": "urea",
  "Ns": 100.0,
  "DAT": 30,
  "crop_type": "rice",
  "R_product": 15.0,
  "options": { "allow_non_weather_defaults": true }
}
```

> RGB 和 UAV 多光谱测试 TIFF 需要真实影像文件，可使用 `tools/generate_mock_data.py`（uav 目录下有）或从 ODM 输出中取样。

---

## 5. rice_phenology_algorithm（水稻生育期预测）

### 启动命令

```bash
cd rice_phenology_algorithm

# 安装依赖（需要 Python 3.10+，JDK 8+）
pip install -r requirements.txt

# 启动服务（默认端口 19094）
python main.py

# 或指定端口
SMART_PORT=19094 python main.py
```

**前置要求：** JDK 8+（已在 Java 26 验证通过）。首次启动自动编译 Java。

### 核心接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查，含 Java 就绪状态 |
| GET | `/api/version` | 服务版本、算法版本、Java 版本 |
| GET | `/api/manifest` | 完整算法描述、输入输出 schema、限制说明 |
| POST | `/api/predict` | **主入口**：逐日气象 + 播种期 + 品种参数 → 10 个生育期日期 |

### 主任务请求字段（POST /api/predict，JSON）

```json
{
  "weather": {
    "dates": ["2000-01-01", "..."],
    "tmax":  [8.9, "..."],
    "tmin":  [3.5, "..."]
  },
  "dates": {
    "sowing_date": "2000-06-06",
    "transplanting_date": null
  },
  "variety_params": {
    "params": [2.5, 31.35, 30.6, 2.36, 8.09330709, 0.751, 0.905, 5.0, 0.42, 0.0, 0.0]
  },
  "metadata": {
    "region": "江苏宜兴",
    "year": 2000,
    "rice_type": "direct_seeded",
    "parameter_status": "needs_parameter_confirmation"
  }
}
```

品种参数 `params` 顺序（double[11]）：播种深度/纬度/OT/TS/PS/IE/FDF/伸长节间数/花期热胁迫系数/移栽GDD/移栽PDT

### 响应字段（POST /api/predict）

```json
{
  "code": 200,
  "data": {
    "phenology_dates": {
      "sowing": "2000-06-06", "emergence": "2000-06-10",
      "transplanting": null, "tillering": "2000-07-16",
      "jointing": "2000-08-13", "booting": "2000-08-29",
      "heading": "2000-09-02", "flowering": "2000-09-05",
      "filling": "2000-09-15", "maturity": "2000-10-20"
    },
    "raw_stage_values": [2000158, 2000162, 0, 2000198, 2000226, 2000242, 2000246, 2000249, 2000259, 2000294],
    "elapsed_ms": 3,
    "warnings": ["直播稻无移栽期，transplanting 为 null，符合预期", "品种参数来源未经专家确认..."],
    "validation_status": "ready_for_service_wrapper",
    "parameter_status": "needs_parameter_confirmation"
  },
  "msg": "预测成功"
}
```

### 验证状态

- 算法来源：`RiceDeve.java`，老师提供，2020 年编写，核心逻辑未修改
- 验证数据：江苏宜兴站 2000-2011 年（12 年），5234 天逐日气象
- 验证结果：12 年全部触发，8 个阶段 100% 在 ±1 天以内，成熟期最大差 4 天
- 验证报告：`E:\A-PL\RiceDeve\docs\rice_deve_java_yixing_validation.md`
- 当前状态：**已注册到 algorithm_hub（第四阶段完成）**

### 当前限制

- 仅完成江苏宜兴单站点 12 年验证，不代表全国通用
- 仅完成直播稻路径验证，移栽稻路径需补充验证
- 品种参数来源不明时必须标记 `needs_parameter_confirmation`
- 大模型不能伪造生育期日期，必须调用本服务获取结果

---

## 健康检查验证命令

```bash
curl http://127.0.0.1:18001/api/health
curl http://127.0.0.1:18256/api/health
curl http://127.0.0.1:18255/api/health
curl http://127.0.0.1:24255/api/health
```

期望返回：
```json
{"code": 200, "data": {"ok": true}, "msg": "服务正常"}
```
