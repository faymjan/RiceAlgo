# Smart Rice Grow 接口对接说明

## 1. 项目说明

本项目用于根据水稻种植参数、品种参数、天气数据、肥料利用率等输入，生成水稻栽培管理方案。

系统输出内容包括：

- PDF 报告
- JSON 计算结果
- 任务状态
- PDF / JSON 下载链接

主业务流程采用异步任务模式：

```text
提交任务 -> 轮询进度 -> 下载 PDF / JSON
```

---

## 2. 接口调用流程

### 2.1 提交任务

```http
POST /api/full-plan/pdf/save
Content-Type: application/json
```

接口作用：提交一次方案生成任务。

成功返回：

```json
{
  "code": 200,
  "msg": "任务已提交",
  "data": {
    "task_id": "任务ID"
  }
}
```

说明：

- 该接口不会直接返回 PDF 或完整 JSON。
- 前端拿到 `task_id` 后，需要继续调用进度接口查询任务状态。

---

### 2.2 查询任务进度

```http
GET /api/progress/{task_id}
```

返回示例：

```json
{
  "code": 200,
  "msg": "生成完成",
  "data": {
    "task_id": "任务ID",
    "status": "SUCCESS",
    "progress": 100,
    "message": "生成完成",
    "report_id": "20260514_120000_ab12cd",
    "pdf_download_url": "/api/download/pdf/20260514_120000_ab12cd",
    "json_result_url": "/api/download/json/20260514_120000_ab12cd",
    "error": null,
    "start_time": "2026-05-14T12:00:00",
    "end_time": "2026-05-14T12:00:05",
    "elapsed_seconds": 5.0
  }
}
```

`status` 字段说明：

| 状态 | 含义 |
|---|---|
| `RUNNING` | 正在生成 |
| `SUCCESS` | 生成成功 |
| `FAILED` | 生成失败 |

前端逻辑建议：

- `RUNNING`：继续轮询。
- `SUCCESS`：展示下载按钮。
- `FAILED`：展示 `error` 或 `message` 中的错误信息。

---

### 2.3 下载 PDF

```http
GET /api/download/pdf/{report_id}
```

---

### 2.4 下载 JSON

```http
GET /api/download/json/{report_id}
```

---

## 3. 输出文件位置

后台生成结果后，服务端文件一般位于：

```text
resources/output/{report_id}/result_plan.pdf
resources/output/{report_id}/result.json
```

前端不要直接拼服务器文件路径，应使用接口返回的下载链接：

```text
/api/download/pdf/{report_id}
/api/download/json/{report_id}
```

---

## 4. 请求参数总览

### 4.1 最小可用请求示例

机插场景推荐最小请求：

```json
{
  "targetYield": 900,
  "plantingVariety": "南粳46",
  "actualSowingDate": "2026-05-15",
  "actualTransplantDate": "2026-06-15",
  "latitude": 31.23,
  "longitude": 121.47,

  "seedPurity": 98,
  "germinationRate": 90,
  "emergenceRate": 85,

  "cultivar": {
    "gw": 25
  },

  "growthDays": 160,

  "options": {
    "strict_weather": false
  }
}
```

---

## 5. 必填参数

| 参数名 | 类型 | 单位 / 格式 | 是否必填 | 说明 |
|---|---:|---|---|---|
| `targetYield` | number | kg/亩 | 是 | 目标产量 |
| `plantingVariety` | string | - | 是 | 水稻品种名称，例如 `南粳46` |
| `actualSowingDate` | string | `YYYY-MM-DD` | 是 | 实际播种日期 |
| `actualTransplantDate` | string | `YYYY-MM-DD` | 机插必填 | 实际移栽日期 |
| `seedPurity` | number | `%` 或 `0-1` | 是 | 种子纯净度，例如 `98` 或 `0.98` |
| `germinationRate` | number | `%` 或 `0-1` | 是 | 发芽率，例如 `90` 或 `0.9` |
| `emergenceRate` | number | `%` 或 `0-1` | 是 | 出苗率，例如 `85` 或 `0.85` |
| `cultivar.gw` | number | g/1000粒 | 是 | 千粒重 |
| `latitude` | number | 纬度 | 严格天气模式必填 | 地块纬度 |
| `longitude` | number | 经度 | 严格天气模式必填 | 地块经度 |
| `growthDays` | number | 天 | 建议必填 | 生育期天数，用于天气覆盖范围判断 |

说明：

- `seedPurity`、`germinationRate`、`emergenceRate` 支持两种写法：
  - 百分数：`98`
  - 小数：`0.98`
- 程序内部会自动统一换算成 `0-1` 的概率值。
- `targetYield` 输入单位为 `kg/亩`，程序内部会换算为 `t/ha`。

---

## 6. 选填参数

| 参数名 | 类型 | 单位 / 格式 | 说明 |
|---|---:|---|---|
| `location` | string | - | 地点名称，例如 `上海市崇明区` |
| `decisionField` | string | - | 决策田块名称 |
| `plantingSystem` | string | `direct` / `transplant` / 中文 | 种植制度 |
| `plantingMethod` | string | - | 种植方式，例如 `机插`、`直播` |
| `avgYield3Years` | number | kg/亩 | 近三年平均产量 |
| `localMaxYield` | number | kg/亩 | 本地最高产量 |
| `prevCrop` | string | - | 前茬作物 |
| `prevHarvestPeriod` | string | `YYYY-MM-DD` | 前茬收获日期 |
| `weatherStartYear` | number/string | 年份 | 气象资料开始年份 |
| `breedingMethod` | string | - | 育秧方式 |
| `seedlingRate` | number | `%` 或 `0-1` | 成秧率 |
| `transplantLeafAge` | number | 叶龄 / 天 | 移栽秧龄 |
| `sowingDepth` | number | mm | 播种深度 |
| `strawReturn` | string | - | 秸秆还田方式 |
| `organicFertilizerType` | string | - | 有机肥方案 |
| `chlorineUtilization` | number | `%` 或 `0-1` | 当前程序中作为氮肥利用率使用 |
| `phosphorusUtilization` | number | `%` 或 `0-1` | 磷肥利用率 |
| `potassiumUtilization` | number | `%` 或 `0-1` | 钾肥利用率 |
| `externalWeather` | object | - | 外部传入天气数据 |
| `varietyParams` | object | - | 品种参数块 |
| `options` | object | - | 运行选项 |

---

## 7. 参数映射关系

### 7.1 产量字段映射

| 调用字段 | 程序内部含义 | 输入单位 | 内部换算 |
|---|---|---|---|
| `targetYield` | 目标产量 | kg/亩 | `targetYield * 0.015 = t/ha` |
| `avgYield3Years` | 近三年平均产量 | kg/亩 | `avgYield3Years * 0.015 = t/ha` |
| `localMaxYield` | 本地最高产量 | kg/亩 | `localMaxYield * 0.015 = t/ha` |

---

### 7.2 播栽方式映射

| 输入情况 | 程序处理 |
|---|---|
| `plantingMethod` 包含 `插` | 按移栽 / 机插处理 |
| `plantingMethod` 包含 `直播` | 按直播处理 |
| `plantingSystem = "direct"` | 按直播处理 |
| `plantingSystem = "transplant"` | 按移栽处理 |
| 有 `actualTransplantDate`，但没有 `plantingMethod` | 自动补 `plantingMethod = "机插"` |
| 有 `actualTransplantDate`，但没有 `plantingSystem` | 自动补 `plantingSystem = "transplant"` |

---

### 7.3 品种参数映射

系统支持两种传参方式。

#### 方式 A：业务前端推荐写法

```json
{
  "seedPurity": 98,
  "germinationRate": 90,
  "emergenceRate": 85,
  "cultivar": {
    "gw": 25
  }
}
```

#### 方式 B：品种库 / 算法库推荐写法

```json
{
  "varietyParams": {
    "SP": 98,
    "GR": 90,
    "ER": 85,
    "GW": 25,
    "OPD": 12.5
  }
}
```

字段对应关系：

| `varietyParams` 字段 | 对应字段 | 含义 |
|---|---|---|
| `SP` | `seedPurity` / `cultivar.SP` | 种子纯净度 |
| `GR` | `germinationRate` / `cultivar.GR` | 发芽率 |
| `ER` | `emergenceRate` / `cultivar.ER` | 出苗率 |
| `GW` | `cultivar.gw` | 千粒重 |
| `OPD` | `cultivar.OPD` | 基本苗 / 密度相关参数 |

建议前后端统一使用一种方式，避免重复传参导致维护混乱。

---

### 7.4 肥料利用率字段映射

| 调用字段 | 程序内部含义 | 说明 |
|---|---|---|
| `nitrogenUtilization` | 氮肥利用率 N | **推荐字段**，优先级最高 |
| `nutrientUseEfficiencyN` | 氮肥利用率 N | 次优先级 |
| `chlorineUtilization` | 氮肥利用率 N | **历史兼容字段**，实际含义同 `nitrogenUtilization`，不推荐新前端继续使用 |
| `phosphorusUtilization` | 磷肥利用率 P | 支持 `25` 或 `0.25` |
| `potassiumUtilization` | 钾肥利用率 K | 支持 `45` 或 `0.45` |

优先级说明：`nitrogenUtilization` > `nutrientUseEfficiencyN` > `chlorineUtilization`。

三个字段同时存在时，取优先级最高的值。

---

### 7.5 江苏/上海区域施肥安全约束

系统默认开启江苏/上海区域施肥安全上限，防止因参数组合导致施肥量异常放大。

**默认上限（kg/ha）：**

| 养分 | 上限 (kg/ha) | 折算 (kg/亩) |
|---|---|---|
| N | 330 | 22 |
| P₂O₅ | 150 | 10 |
| K₂O | 270 | 18 |

**控制选项：**

```json
{
  "options": {
    "enable_regional_guardrails": true
  }
}
```

默认为 `true`（开启）。设为 `false` 可关闭约束。

**自定义上限：**

```json
{
  "options": {
    "enable_regional_guardrails": true,
    "regional_fertilizer_caps_kg_ha": {
      "N": 300,
      "P2O5": 135,
      "K2O": 240
    }
  }
}
```

**施肥量口径说明：**

| 口径 | 含义 |
|---|---|
| 原始推荐N | 模型按目标产量法计算的原始推荐值 |
| 净需补充N | 扣除土壤供氮后的值 |
| 应激调整后N | 考虑天气/环境应激后的值 |
| **最终施N** | 经过江苏/上海区域上限约束后的最终处方值 |

最终生成施肥计划、分期施肥表和 N₂O 排放时，均以**最终施N**为准。

---

## 8. 天气数据规则

### 8.1 生产环境推荐配置

生产环境建议使用严格天气模式：

```json
{
  "options": {
    "strict_weather": true
  },
  "latitude": 31.23,
  "longitude": 121.47,
  "actualSowingDate": "2026-05-15",
  "growthDays": 160
}
```

严格天气模式要求：

- 必须有真实天气数据源；
- 必须提供经纬度；
- 天气数据必须覆盖播种日至成熟期；
- 不允许使用自动生成的占位天气数据。

---

### 8.2 本地开发配置

如果本地开发环境没有真实天气源，可以临时开启开发占位天气：

```bash
ALLOW_DEV_PLACEHOLDER_DAILY=1
```

注意：

```text
ALLOW_DEV_PLACEHOLDER_DAILY=1 只能用于本地开发或演示，不能用于生产。
```

---

## 9. 运行环境变量

建议 `.env` 或部署环境中配置以下变量。

### 9.1 Redis 配置

生产环境建议配置 Redis：

```bash
REDIS_URL=redis://127.0.0.1:6379/0
TASK_REDIS_PREFIX=rice_task
TASK_REDIS_TTL_SECONDS=86400
```

如果本地开发没有 Redis，可以临时开启本地任务存储：

```bash
ALLOW_LOCAL_TASK_STORE=1
```

注意：

```text
ALLOW_LOCAL_TASK_STORE=1 只适合单进程本地开发，不适合生产环境。
```

---

### 9.2 天气配置

```bash
VISUAL_CROSSING_API_KEY=your_key_here
```

注意：

```text
不要把真实 API Key 提交到代码仓库。
不要把真实 API Key 写进 README。
```

---

### 9.3 PDF 字体配置

如果生成 PDF 时中文乱码，需要配置中文字体：

```bash
PDF_FONT_FILE=/path/to/chinese-font.ttf
PDF_FONT_NAME=RicePDFCN
```

---

## 10. 完整请求示例

```json
{
  "location": "上海市崇明区",
  "decisionField": "示范田1号",

  "latitude": 31.62,
  "longitude": 121.40,

  "targetYield": 900,
  "avgYield3Years": 700,
  "localMaxYield": 950,
  "growthDays": 160,

  "plantingSystem": "transplant",
  "plantingMethod": "机插",
  "plantingVariety": "南粳46",

  "actualSowingDate": "2026-05-15",
  "actualTransplantDate": "2026-06-15",

  "seedPurity": 98,
  "germinationRate": 90,
  "emergenceRate": 85,

  "cultivar": {
    "gw": 25,
    "panicle_grain_number": 120
  },

  "chlorineUtilization": 40,
  "phosphorusUtilization": 25,
  "potassiumUtilization": 45,

  "options": {
    "strict_weather": true,
    "enable_diagnostics": true,
    "fertilizer_ratios": {
      "strict": false,
      "npk_ratio": {
        "N": 1,
        "P2O5": 0.45,
        "K2O": 0.8
      },
      "phase_ratio": {
        "基施": 0.4,
        "分蘖肥": 0.35,
        "穗肥": 0.25
      }
    }
  }
}
```

---

## 11. 返回结果 JSON 结构说明

下载 JSON 后，结果大致结构如下：

```json
{
  "report_id": "20260514_120000_ab12cd",
  "plan": {
    "summary": {},
    "tables": {},
    "recommendations": {},
    "diagnostics": {},
    "logs": [],
    "original_input": {},
    "computed_core": {},
    "computed": {
      "frontend_report_v2": {}
    },
    "environment_metrics": {},
    "weather": {
      "daily": [],
      "digest": {}
    }
  }
}
```

字段说明：

| 字段 | 说明 |
|---|---|
| `report_id` | 报告 ID，用于下载 PDF / JSON |
| `plan.summary` | 总览摘要 |
| `plan.tables` | 表格数据，主要用于 PDF 和前端展示 |
| `plan.recommendations` | 推荐方案，例如施肥、水分管理等 |
| `plan.diagnostics` | 诊断信息、天气源信息、异常原因等 |
| `plan.logs` | 运行日志 |
| `plan.original_input` | 原始输入参数 |
| `plan.computed_core` | 核心计算结果 |
| `plan.computed.frontend_report_v2` | 前端稳定展示字段 |
| `plan.environment_metrics` | 环境指标 |
| `plan.weather.daily` | 逐日天气数据 |
| `plan.weather.digest` | 天气摘要 |

---

## 12. 错误说明

### 12.1 缺少任务存储

```json
{
  "code": "TASK_STORE_UNAVAILABLE",
  "message": "Task store unavailable"
}
```

原因：

- 未配置 Redis；
- 且未开启 `ALLOW_LOCAL_TASK_STORE=1`。

解决：

本地开发：

```bash
ALLOW_LOCAL_TASK_STORE=1
```

生产环境：

```bash
REDIS_URL=redis://xxx:6379/0
```

---

### 12.2 天气数据不可用

可能错误：

```text
WEATHER_ERROR: 真实逐日天气不可用，且未开启 ALLOW_DEV_PLACEHOLDER_DAILY
```

原因：

- 启用了天气计算；
- 没有真实天气源；
- 没有传入完整 `weather.daily`；
- 没有开启开发占位天气。

解决：

生产环境：配置真实天气源。

本地开发：

```bash
ALLOW_DEV_PLACEHOLDER_DAILY=1
```

---

### 12.3 缺少播种量计算参数

可能错误：

```text
缺少 SR 计算必需输入
```

需要检查以下字段：

```text
seedPurity
germinationRate
emergenceRate
cultivar.gw
```

或者使用：

```json
{
  "varietyParams": {
    "SP": 98,
    "GR": 90,
    "ER": 85,
    "GW": 25
  }
}
```

---

## 13. 前后端对接约定

前端建议只依赖以下接口：

```text
POST /api/full-plan/pdf/save
GET  /api/progress/{task_id}
GET  /api/download/pdf/{report_id}
GET  /api/download/json/{report_id}
```

前端不要直接依赖服务端本地文件路径。

前端请求参数建议统一采用：

```json
{
  "seedPurity": 98,
  "germinationRate": 90,
  "emergenceRate": 85,
  "cultivar": {
    "gw": 25
  }
}
```

如果前端来自品种库，也可以采用：

```json
{
  "varietyParams": {
    "SP": 98,
    "GR": 90,
    "ER": 85,
    "GW": 25,
    "OPD": 12.5
  }
}
```

但建议前后端最终只固定一种主传参方式。

---

## 14. 需要程序员确认的事项

请后端 / 前端程序员确认以下内容：

1. 前端最终采用哪套品种参数字段：
   - `seedPurity / germinationRate / emergenceRate + cultivar.gw`
   - 还是 `varietyParams.SP / GR / ER / GW / OPD`

2. 是否支持直播场景：
   - 如果支持，需要单独补充直播请求示例；
   - 直播时 `actualTransplantDate` 是否允许为空。

3. 生产环境是否配置 Redis：
   - 生产建议必须配置 Redis；
   - 本地开发才允许 `ALLOW_LOCAL_TASK_STORE=1`。

4. 生产环境天气源使用什么：
   - Visual Crossing；
   - 调用方传入 `externalWeather.daily`；
   - 或其他真实天气服务。

5. `chlorineUtilization` 是否需要改名：
   - 当前程序实际作为氮肥利用率使用；
   - 建议后续改为 `nitrogenUtilization`。

6. PDF 中文字体是否随部署包一起提供：
   - 如果没有，需要配置 `PDF_FONT_FILE`。

---

## 15. 本地开发建议配置

本地开发 `.env` 示例：

```bash
WEB_APP_HOST=127.0.0.1
WEB_APP_PORT=19425

ALLOW_LOCAL_TASK_STORE=1
ALLOW_DEV_PLACEHOLDER_DAILY=1

REDIS_URL=redis://127.0.0.1:6379/0

VISUAL_CROSSING_API_KEY=your_key_here

PDF_FONT_FILE=resources/fonts/your-font.ttf
PDF_FONT_NAME=RicePDFCN
```

注意：

```text
ALLOW_LOCAL_TASK_STORE=1 和 ALLOW_DEV_PLACEHOLDER_DAILY=1 只建议本地开发使用。
生产环境不要开启这两个开发开关。
```

## 本地一键启动说明

如果使用 `python web_app.py` 启动，程序在 `APP_ENV=dev` 时会默认开启本地开发开关：

- `ALLOW_LOCAL_TASK_STORE=1`
- `ALLOW_DEV_PLACEHOLDER_DAILY=1`

该模式仅用于本地演示和联调。

生产环境不要使用开发占位天气，不要使用本地内存任务存储。生产部署应显式设置：

```bash
APP_ENV=prod
ALLOW_LOCAL_TASK_STORE=0
ALLOW_DEV_PLACEHOLDER_DAILY=0
REDIS_URL=redis://xxx:6379/0
VISUAL_CROSSING_API_KEY=your_key_here
```

---
