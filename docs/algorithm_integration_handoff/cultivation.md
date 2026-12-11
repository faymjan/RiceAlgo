# 水稻栽培方案算法

## 身份、用途与入口

- 业务键：`rice_cultivation_plan`；原生 manifest：`cultivation_algorithm`；版本：`0.1.0` + Git SHA。
- 用途：根据地点、种植方式、品种参数、目标产量、日期与可选天气/肥料约束生成栽培全量方案、诊断和 PDF。
- 核心：`cultivation_algorithm/generate_full_plan.py:1352`；任务执行：`:2041`。
- 正式入口：`POST /api/full-plan/pdf/save`（`main.py:1161`）；状态 `GET /api/progress/{task_id}`（`:1058`）；JSON/PDF 下载（`:1350`/`:1325`）。另有同步和兼容入口，但智能体应固定使用上述异步入口。
- 启动：`python -m uvicorn main:app --host 0.0.0.0 --port 18001`。无 Redis 时仅在明确设置 `ALLOW_LOCAL_TASK_STORE=1` 后用于本机验收。

## 输入

JSON。成功样例字段：`location` 字符串，`latitude/longitude` 十进制度；`plantingMethod`、`plantingVariety`、`plantingSystem`；`targetYield` kg/亩；`actualSowingDate` 和机插时的 `actualTransplantDate` 为 `YYYY-MM-DD`；`varietyParams.SP/GR/ER` 为百分比、`GW` 为 g/千粒、`OPD` 为建议密度。可选田块面积、前茬、土壤、抗性、利用率、育秧参数和 `options`。`options.strict_weather=true` 要求外部天气成功；false 允许确定性兜底。缺 SP/GR/ER/GW 时任务明确失败。

适用水稻季节栽培方案；目标产量、日期顺序、坐标和百分比应在农业合理范围，由接入层在提交前校验。该服务没有 AOI、CRS、波段或影像输入。

## 输出

提交返回 task_id；完成状态包含 `SUCCESS`、report_id 和下载位置。结果 JSON 核心为 `plan`，含播种育秧、移栽、肥水、植保、诊断、天气与警告；单位随字段保留 kg/ha、kg/亩、mm、日期等。产物：`result.json`、`summary.json`、`result_metadata.json`、`result_plan.pdf`。失败任务为 `FAILED`、`normalized_status=error`、`error` 文本；尚未统一到 `input_incomplete` 等业务码。无 cancel。

## 实测与样例

- 命令：TestClient 提交 `cultivation_algorithm/resources/data/request_demo.json` 到正式入口并轮询。
- 2026-08-06 从源码 checkpoint `a2027d62a994bab5c5199102cf3508ced6ba38ca` 在 `127.0.0.1:18001` 通过正式 HTTP 入口执行两次黄金任务，task `cecef2cb13814aa88fb47be8c1bf4d8f` 与 `7469ffd826d04feb95fcfa84bf80e151` 均为 `SUCCESS`。
- 两次请求 SHA-256 均为 `111612b571f474803d7a4ff85e41a7e25e873781a12fd1239c9e3a1939321489`；剔除 task/report/时间/日志/PDF 生成元数据后的业务结果 SHA-256 均为 `57afc63239c5d10e48f8c16d94a55aebe5108d0e122496c4d5b58a3a723b3069`。
- JSON、metadata 与 PDF 均实际生成并读取；完整哈希在 `cultivation_runtime_identity.json`，运行产物不进入 Git。
- 空请求、缺 SP/GR/ER/GW、非法比例、负目标产量均转 `FAILED + PARAM_INVALID`；严格天气提供方不可用转 `FAILED + WEATHER_ERROR`。
- 黄金样例：`fixtures/algorithm_golden_cases/cultivation/`。

## 测试、依赖与限制

`python -m pytest cultivation_algorithm/tests -q`：退出码 0，170 PASS、0 FAIL、0 SKIP。18 项当前契约回归、11 项历史预期和 2 项测试缺陷均已闭环，完整裁决见 `cultivation_contract_regression_matrix.md` 与 `blocker_reclassification.md`。严格天气仍属于独立外部依赖。依赖 Python、FastAPI、ReportLab，异步状态推荐 Redis。当前能脱离前端运行；没有模型权重/GIS/CUDA要求。典型时间 0.1–13 秒，取决于天气路径和输入完整度。

智能体必须轮询业务状态而非只看提交 HTTP 200，保留 warnings，下载并登记 JSON/PDF。当前状态为 `INTEGRATION_PACKAGE_READY`、`engineering_blocker=NONE`、`scientific_validation_status=LIMITED_OR_NOT_REASSESSED`。工程接入通过不代表科学精度重新验证。
