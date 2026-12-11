# Rice Algorithms Unified Tool Contract V1

状态：工程基线（加法兼容）

契约版本：`tool_contract_version=1`
适用工具：Cultivation、Phenology、RGB、M3M/UAV Multispectral、Satellite

## 1. 边界

本契约统一工具身份、调用 envelope、任务状态、结果、artifact、error/warning、版本/健康、资源分类和科学治理元数据。算法公式、已验证结果、算法专属参数、bounded-memory 执行和科学 provenance 不在本次变更范围。

V1 是现有服务之上的 additive adapter：旧 route、旧字段和旧响应继续有效；服务 `/api/manifest`、`/api/version`、`/api/health` 增加 canonical 字段，Hub 额外提供 V1 registry。不存在 public breaking rename。

## 2. TOOL_CONTRACT_INVENTORY

| ALGORITHM | CURRENT_ROUTE | CURRENT_REQUEST | CURRENT_STATUS | CURRENT_RESULT | CURRENT_ARTIFACT | CURRENT_ERROR | CURRENT_UNIT | CURRENT_VERSION | CURRENT_UI | CURRENT_RESOURCE_CLASS | CURRENT_SCIENTIFIC_STATUS |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Cultivation | `POST /api/full-plan/pdf/save`; `GET /api/progress/{task_id}` | JSON，栽培专业字段分组 | async；历史值含 running/succeeded/failed | progress 内结果 + JSON 下载 | JSON、PDF、metadata | `code/error_code/error_message/detail` 与 FastAPI detail 并存 | 由栽培字段定义；非空间处方机器单位 | `/api/version` + runtime source identity | Input/Parameters/Run/Progress/Result/Artifacts | LIGHT | EMPIRICAL_RULE_SYSTEM |
| Phenology | legacy `POST /api/predict`；V1 `POST /api/tasks` | JSON weather/dates/variety_params/metadata | legacy sync + V1 async poll/cancel | `phenology_dates/raw_stage_values/warnings` | 无伪造文件 artifact | HTTP code + `msg`；V1 canonical error | °C、DAY、DEGREE_C_DAY；参数数组保持黑盒顺序 | `/api/version`，含 Java/source/validation | 独立产品页：Input/Parameters/Run/Progress/Result/Artifacts/Limitations | LIGHT_EXTERNAL_PROCESS | EXTERNAL_BLACK_BOX_TOOL |
| RGB | `POST /api/start-prescription`; `GET /api/progress/{task_id}` | multipart + RGB TIFF | async；历史值 running/queued/finished/error | progress result + ZIP/download | GeoTIFF、JSON、preview、ZIP/DJI | `_map_execution_error` + API error | Ns=`kg N/ha`；商品肥显示 kg/亩或 kg/ha；执行 kg/亩 | `/api/version` + runtime source identity | 数据/专业参数/施肥控制/执行/结果卡 | HEAVY_RASTER | LIMITED_EMPIRICAL_METHOD |
| M3M | `POST /api/start-prescription`; `GET /api/progress/{task_id}` | multipart，多波段或组合 | async；历史值 running/queued/finished/error | progress + report | GeoTIFF、DJI、JSON、preview/ZIP | `_map_execution_error` + API error | Ns=`kg N/ha`；分析 TIFF kg product/ha；DJI kg product/亩 | `/api/version` + runtime source identity | 数据/专业参数/施肥控制/执行/结果卡 | HEAVY_RASTER | LIMITED_EMPIRICAL_METHOD；PNC/Nc/NNI UNVERIFIED 隔离 |
| Satellite | `POST /api/gen-rx-from-upload`; auto/path/background routes | multipart 或 JSON/STAC | 主要入口含 sync long request；部分入口 async | 同步结果或 progress/report | GeoTIFF、TFW/PRJ、DJI ZIP、preview/report | HTTP/detail 与业务 code 并存 | Ns=`kg N/ha`；商品肥执行 kg/亩；派生产品可 kg/ha | `/api/version` + runtime source identity | 数据/AOI/参数/施肥控制/执行/结果 | HEAVY_RASTER | ENGINEERING_TOOL_CASE；legacy guarded |

原来主要不一致：同一工具存在多个 ID；Phenology 是同步而空间算法主要异步；Satellite 同时有同步长请求与后台路径；success/finished/succeeded、error/failed 等状态不同；artifact 使用 `type/file_name/public_download_path`、平铺下载 URL 或 manifest；error 混用 FastAPI `detail` 与业务字段；M3M 分析栅格和机器栅格单位不同；五个 manifest 的字段深度不同。

## 3. Canonical tool identity

| canonical `tool_id` | legacy aliases |
|---|---|
| `cultivation` | `cultivation_algorithm`, `rice_cultivation_plan` |
| `phenology` | `rice-phenology`, `rice_phenology_prediction` |
| `rgb_fertilization` | `rgb`, `rgb_fertilizer`, `rgb_fertilizer_prescription` |
| `multispectral_fertilization` | `m3m`, `uav`, `uav_multispectral_fertilizer_prescription` |
| `satellite_fertilization` | `satellite`, `satellite_fertilizer_prescription` |

每个 manifest 必须包含：`tool_id/tool_name/tool_version/algorithm_version/algorithm_commit/tool_type/capabilities/input_types/output_types/resource/execution/scientific_governance/owner_source`。`tool_contract_version` 与算法版本独立。

获取方式：

- Python：`algorithm_runtime.tool_contract_v1.list_tools()` / `get_manifest()`
- Hub：`GET /api/tool-contract/v1/tools`
- 单工具：`GET /api/tool-contract/v1/tools/{tool_id}/manifest`
- 各服务原 `/api/manifest`：保留 legacy 字段，同时增加完整 V1 manifest 和 `legacy_contract`

## 4. Unified request envelope

```json
{
  "tool_contract_version": "1",
  "request_id": "req-20260828-001",
  "tool_id": "rgb_fertilization",
  "context": {
    "farm_id": "farm-1",
    "field_id": "field-8",
    "season_id": "2026-rice",
    "observation_date": "2026-08-28",
    "growth_stage": "jointing",
    "location": {"longitude": 119.82, "latitude": 31.36}
  },
  "inputs": [
    {
      "asset_id": "asset-rgb-1",
      "asset_type": "UAV_RGB_ORTHOMOSAIC",
      "reference": "asset://rgb/asset-rgb-1",
      "crs": "EPSG:32650",
      "checksum": "sha256:..."
    }
  ],
  "parameters": {
    "soil_n_supply_kg_n_ha": 100,
    "days_after_transplanting": 30,
    "fertilizer_control": {"control_mode": "AUTO"}
  },
  "execution": {
    "mode": "ASYNC",
    "priority": "NORMAL",
    "resource_profile": "DEFAULT",
    "idempotency_key": "sha256..."
  },
  "client_metadata": {"caller": "rice-agent"}
}
```

`context` 的旧 `plot_id/parcel_id/aoi_id` 统一映射为 `field_id`。空间输入只接受受控 asset reference；不得把用户字符串直接拼成任意服务器路径。`parameters` 保留算法专属结构，V1 不把五套科学字段强制拉平。

旧请求继续走原 route。`normalize_request()` 可将 legacy payload 包进 V1；`build_legacy_invocation()` 再映射回原服务调用，形成：Legacy API → normalizer/adapter → Unified Tool Request → existing algorithm。

## 5. Parameter and unit contract

公共字段使用 `snake_case` 和 unit suffix。科学符号允许在 legacy/内部保留，但公共说明必须给业务名和单位：

| scientific/legacy | canonical business field | scientific internal | canonical/display | machine execution |
|---|---|---|---|---|
| `Ns` | `soil_n_supply_kg_n_ha` | kg N/ha | `KG_N_PER_HA` | 不直接作为机器商品肥量 |
| 商品肥 baseline | `baseline_product_rate` | kg product/亩 | `KG_PRODUCT_PER_MU` 或 `KG_PRODUCT_PER_HA` | kg product/亩 |
| `DAT` | `days_after_transplanting` | day | `DAY` | N/A |
| 百分比 | `lower/upper_adjustment_percent` | ratio/percent（按具体 API） | `PERCENT` | 归一为 min/max kg product/亩 |

unit enum：`KG_N_PER_HA`、`KG_PRODUCT_PER_HA`、`KG_PRODUCT_PER_MU`、`PERCENT`、`DIMENSIONLESS`、`DAY`、`DEGREE_C_DAY`。

所有 kg/ha 与 kg/亩换算继续复用 `algorithm_runtime.fertilizer_control`，固定 `1 ha = 15 mu`。不得在五个页面或服务复制 ×15/÷15 helper。

## 6. Spatial Fertilizer Control

RGB/M3M/Satellite 复用既有 contract 和 `fertilizer_result_card.js`：

- `control_mode=AUTO|ABSOLUTE_RANGE|RELATIVE_PERCENT`
- `baseline_product_rate`
- `display_unit=KG_PER_MU|KG_PER_HA`
- absolute `min/max`
- relative `down/up percentage`
- backend canonical：既有 `USER_RANGE min/max kg product/亩`

AUTO 不得提交 stale USER_RANGE。页面可以显示商品肥基准作为自定义预设，但必须明确 AUTO 不使用该值。

## 7. Task lifecycle

Canonical status：`PENDING/QUEUED/RUNNING/SUCCEEDED/FAILED/CANCELLED`。

| legacy | canonical |
|---|---|
| created/wait/pending | PENDING |
| queue/queued | QUEUED |
| process/processing/running | RUNNING |
| success/succeeded/finished/completed/done | SUCCEEDED |
| error/failure/failed | FAILED |
| canceled/cancelled | CANCELLED |

Progress：`progress_percent/current_stage/algorithm_stage/message/started_at/updated_at/finished_at`。公共 stage 为 `VALIDATING_INPUT/PREPROCESSING/COMPUTING/GENERATING_ARTIFACTS/VALIDATING_OUTPUT/FINALIZING`，专业阶段放 `algorithm_stage`。

五工具 manifest 均声明真实 cancel route。`POST /api/tasks/{task_id}/cancel` 接收请求后进入 `CANCEL_REQUESTED`，worker 在安全边界协作退出，最终公开状态为 `CANCELLED`。重复取消幂等；成功或失败后的取消返回未接受且绝不回滚终态。RGB/M3M/Satellite 的运行中 heavy child 由父进程 watchdog 终止进程树；栅格 window 边界也检查取消。Cultivation 和空间算法的结果先写 task staging、验证后原子 promote，取消清理 staging，不能发布 partial artifact。Phenology 的 async route 会终止运行中的 Java 子进程；原 `POST /api/predict` 同步接口继续兼容。

## 8. Unified result envelope

```json
{
  "tool_contract_version": "1",
  "result_id": "...",
  "task_id": "...",
  "tool_id": "multispectral_fertilization",
  "status": "SUCCEEDED",
  "summary": {
    "title": "无人机多光谱施肥处方",
    "short_summary": "...",
    "key_metrics": {"mean_execution_rate": 12.3, "unit": "KG_PRODUCT_PER_MU"},
    "recommended_action": "人工复核后导入农机",
    "limitations": ["..."]
  },
  "metrics": {},
  "artifacts": [],
  "provenance": {
    "tool_version": "1.0.0",
    "algorithm_commit": "...",
    "parameter_snapshot": {},
    "input_checksum": "...",
    "generated_at": "..."
  },
  "warnings": [],
  "scientific_context": {},
  "created_at": "...",
  "domain_result": {}
}
```

只有 `SUCCEEDED` 任务能生成 valid result。Cultivation 的建议、Phenology 的日期、三空间算法的专业诊断都留在 `domain_result`。Phenology `confidence` 为空，除非黑盒未来真实提供统计置信度。

Hub 旧 `/api/external/algorithm-results/{job_id}` 保持原数据，并新增 `canonical_result`；Phenology gateway 同样新增 `canonical_result`，不破坏旧解析。

## 9. Artifact contract

公共字段：`artifact_id/artifact_type/name/mime_type/reference/checksum/size_bytes/crs/bounds/unit/role/created_at/validity`。

类型：`PRESCRIPTION_GEOTIFF/DJI_PRESCRIPTION/VECTOR_GEOJSON/REPORT_JSON/REPORT_PDF/PREVIEW_IMAGE/TABLE/TRACE`。角色：`PRIMARY_RESULT/MACHINE_EXECUTION/PREVIEW/EVIDENCE/DIAGNOSTIC/REPORT`。

`reference` 只允许受控 API path、artifact ID 或对象存储 reference；不能泄露 `C:\...`、`/data/...` 等服务器本地路径。partial/staging 只能为 `PARTIAL/QUARANTINED`，不能进入 valid result。

## 10. Error and warning

Error category：`INVALID_INPUT/UNSUPPORTED_INPUT/MISSING_REQUIRED_PARAMETER/SCIENTIFIC_PRECONDITION_FAILED/RESOURCE_LIMIT/TEMP_STORAGE_INSUFFICIENT/MEMORY_LIMIT/WORKER_UNAVAILABLE/TIMEOUT/CANCELLED/INTERNAL_ERROR`。

具体旧错误码保留在 `error.code`；category 供 Agent/Smart Rice 稳定分支。资源配置错误为 non-retryable 或 `retry_after_resource_change=true`，不得普通自动重试。

Warning：`warning_code/severity/message/affected_output/user_action`。治理 warning 可用：`SCIENTIFIC_VALIDATION_LIMITED/EMPIRICAL_PARAMETER_USED/SATELLITE_LEGACY_GUARDED/LOCAL_CALIBRATION_RECOMMENDED`。

## 11. Health, version, logging and resource

Health data 公共字段：`status/tool_id/tool_contract_version/version/algorithm_commit/resource_ready/dependencies`。旧 `ok/service/msg` 保留。

Version data 公共字段：`tool_id/tool_contract_version/tool_version/algorithm_version/algorithm_commit`，并保留 runtime source identity。

资源分类：RGB/M3M/Satellite=`HEAVY_RASTER`；Cultivation=`LIGHT`；Phenology=`LIGHT_EXTERNAL_PROCESS`。Heavy manifest 指向既有 `SMART_RASTER_MEMORY_MIB/SMART_RASTER_TEMP_MIB/SMART_RASTER_TEMP_RESERVE_MIB/SMART_HEAVY_CONCURRENCY`，不建立第二套资源配置。

统一任务日志键：`task_id/request_id/tool_id/algorithm_commit/input_summary/parameter_hash/status/wall_time/artifacts/error/warnings`；heavy 额外记录 `peak_rss/temp_peak`。不得记录 secret、API key 或原始敏感 payload。

## 12. Scientific governance preserved differences

- Cultivation：经验规则系统；保留全部栽培、土壤、天气、品种字段。
- Phenology：外部 Java 黑盒；保留长度 11 参数数组及其顺序；不改公式、不伪造 confidence。
- RGB：有限经验方法；保留 RGB 指数/PNC 与已验证处方公式。
- M3M：有限经验方法；保留 NDRE/NDVI 和多波段输入；PNC/Nc/NNI 未验证诊断继续隔离。
- Satellite：工程工具案例；保留 STAC/AOI/云量/影像选择和 legacy guarded 语义。

## 13. UI common semantics

空间页面按“数据输入 → 算法专业参数 → 施肥控制 → 执行 → 进度 → 处方图 → 最终商品肥执行量 → artifact/download → 限制”表达；Cultivation 与 Phenology 使用 Input → Parameters → Run → Progress → Result → Artifacts → Limitations。Phenology 产品页直接调用 V1 async submit/poll/result/cancel，保留 Java 黑盒输入顺序，不显示或推断 confidence。

统一文案：基准施肥量（商品肥）、商品肥单位、算法自动、自定义范围、相对基准比例、实际输出、平均执行量、执行档位、最终商品肥执行量。`Ns` 必须显示为“土壤/系统氮供应量（纯氮，kg N/ha）”或至少“基准施氮量 Ns（纯氮 kg/ha）”。

高级科学参数可以折叠但不得改名或伪造解释。实际页面保持现有视觉，不要求像素一致。RGB/M3M/Satellite 的 desktop/mobile 共性语义已经对齐；Cultivation mobile 固定宽度已修复；Phenology 产品页同时提供桌面和移动布局、可见版本/健康状态、进度与取消反馈。

## 14. LEGACY_TO_CANONICAL_MAPPING_MATRIX

| TOOL | LEGACY_FIELD | CANONICAL_FIELD | UNIT_CONVERSION | ENUM_MAPPING | BACKWARD_COMPATIBILITY |
|---|---|---|---|---|---|
| all | `algorithm_key/id/algorithm_id` | `tool_id` | none | alias table | legacy retained |
| all | `plot_id/parcel_id/aoi_id` | `context.field_id` | none | none | adapter only |
| RGB/M3M/Satellite | `Ns` | `parameters.soil_n_supply_kg_n_ha` | none; already kg N/ha | none | legacy `Ns` retained at service boundary |
| RGB/M3M | `DAT` | `parameters.days_after_transplanting` | none | none | retained |
| spatial | `AUTO` | `fertilizer_control.control_mode=AUTO` | none | AUTO | retained |
| spatial | `USER_RANGE` | canonical `ABSOLUTE_RANGE` or derived `RELATIVE_PERCENT` | normalize to kg product/亩 min/max | both become existing USER_RANGE internally | retained |
| spatial | `KG_PER_HA` display | `display_unit` | ÷15 to machine kg/亩 | enum stable | shared helper |
| task | success/finished | SUCCEEDED | none | status map | response can expose both |
| task | error/failed | FAILED | none | status map | response can expose both |
| artifact | `type/file_name/public_download_path` | `artifact_type/name/reference` | artifact-specific | alias table | old fields retained outside canonical_result |
| error | `error_code/detail/msg` | `error.category/code/message/detail` | none | error alias table | old HTTP body retained |

## 15. Python adapter

`algorithm_runtime.tool_sdk_v1.UnifiedToolClient` 提供：

1. `list_tools()`
2. `get_manifest(tool_id)`
3. `submit_task(request)`
4. `get_task(tool_id, task_id)`
5. `cancel_task(tool_id, task_id)`
6. `get_result(tool_id, task_id)`
7. `list_artifacts(tool_id, task_id)`
8. `submit_batch(request)` / `get_batch(tool_id, batch_id)` / `get_batch_result(tool_id, batch_id)` / `cancel_batch(tool_id, batch_id)`（仅当 manifest 声明 `batch.supported=true`）

SDK 内部集中保存 legacy route、multipart field 和 status mapping。Rice Agent/Smart Rice 不再各自硬编码五套 route。SDK 优先读取 manifest 声明的 canonical route，并在旧 provider 未升级时保留 legacy fallback；取消只在 manifest 明确声明能力时调用。

### 15.1 Generic batch invocation (additive)

V1 batch 是已有单任务生命周期上的通用协调能力，不是 V1B，也不是第二套 child task、artifact 或 cancel 系统。当前只由 Cultivation 宣告支持；其他工具没有因该能力而改变输入或科学行为。

批次 envelope 为 `batch_request_id/tool_id/context/items[]/execution/client_metadata`。每项都有稳定 `item_id`、`field_context.field_id`、自包含 `inputs` 与 `parameters`。Cultivation 额外要求 `inputs.sampling_binding`（外部 dataset reference/checksum/date/points）和已经由 consumer 冻结的 `inputs.algorithm_input`。Canonical 不查询 `sampling_datasets` 或业务土壤表，不选择 dataset/最近点/邻田点，也不合并点池、平均或插值；dataset reference 只用于 provenance。

任何 item 在 schema、field identity、采样值、参数或资源 preflight 失败时，返回 `BATCH_PREFLIGHT_FAILED` 及全部 invalid items，`child_task_started_count=0`。通过后，每项独立调用既有 single-task primitive。顶层仍只使用六个 V1 状态；结果域可使用 `batch_status=PARTIAL_FAILED`，顶层任务状态保持 `SUCCEEDED`，避免新增公共 lifecycle 状态。

Cultivation batch 资源策略：`max_items=100`、`default_concurrency=1`、`max_concurrency=1`。当前资源 profile 未证明更高并发安全，因此明确串行；未来只能在 canonical resource policy 与回归通过后上调。batch cancel 使用每个 child 已有 `POST /api/tasks/{task_id}/cancel` 的同一 cancellation state；未启动 item 不启动、已完成 item 保持完成、staging artifact 不发布。完整细则见 `CULTIVATION_BATCH_INVOCATION_CONTRACT_V1.md`。

## 16. Downstream handoff

Rice Agent：现有 `BaseAlgorithmAdapter` 已升级为 V1 common parser，优先消费 manifest、canonical status/result/artifact/error/warning/provenance，旧字段只作兼容 fallback；统一 adapter cancel 写回现有任务生命周期，不新建 task/result store。Phenology 优先调用 V1 async route，旧 provider 才回退同步接口，且不伪造 confidence。

Smart Rice：现有 thin canonical client 已按 V1 manifest 校验 tool identity/resource/scientific governance/cancel route，统一解析六态、result/artifact/error，并在本地取消时向算法服务转发 cancel。发布仅接受 `VALID + PRESCRIPTION_GEOTIFF + PRIMARY_RESULT`；旧结果仍有一周期 fallback。继续共享 canonical algorithm service，不另造 temp budget 或结果表。

本次最终收口已在两个下游仓各自完成最小 adapter 修改并独立测试/提交；算法仓不包含或复制下游代码。旧接口仍可用，`PUBLIC_BREAKING_CHANGE=NO`。

逐文件现状、迁移步骤和下游验收门禁见 `UNIFIED_TOOL_CONTRACT_V1_DOWNSTREAM_HANDOFF.md`。

## 17. NEW_TOOL_ONBOARDING_CHECKLIST

新算法必须完成：

1. canonical `tool_id` 和 manifest
2. canonical request normalizer/legacy adapter
3. 专属 parameter schema（含业务名、科学符号与单位）
4. submit/task lifecycle 和真实 cancel 能力声明
5. result envelope 与 `domain_result`
6. artifact schema、validity 和安全 reference
7. error/warning mapping
8. version/health + algorithm commit
9. resource class、timeout、concurrency
10. scientific governance metadata 和 limitations
11. minimal/representative/invalid/result/error fixtures 与 contract tests

禁止复制公共 helper、另建 task/result/artifact 体系或为接入修改科学公式。

## 18. Schema files

- `UNIFIED_TOOL_REQUEST_SCHEMA_V1.json`
- `UNIFIED_TOOL_RESULT_SCHEMA_V1.json`
- `UNIFIED_TOOL_ARTIFACT_SCHEMA_V1.json`
- `UNIFIED_TOOL_ERROR_SCHEMA_V1.json`
- `UNIFIED_TOOL_BATCH_REQUEST_SCHEMA_V1.json`（已声明 batch capability 的工具使用；当前为 Cultivation）

这些 schema 是 canonical common layer；算法专属 parameter/domain_result schema 由各 manifest 扩展。
