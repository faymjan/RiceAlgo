# 水稻生育期预测算法

## 身份、用途与入口

- 业务键：`rice_phenology_prediction`；原生标识：`rice-phenology`；版本：`0.1.0` + Git SHA。
- 用途：把外部研究团队提供的 Java 物候算法作为独立黑盒专业工具接入。本项目只验证服务与契约，不验证预测日期的农艺准确性。
- 核心调用：`rice_phenology_algorithm/main.py:105`，Java 源码 `java_core/RiceDeve.java`；请求模型 `main.py:189`；正式同步入口 `POST /api/predict`（`:323`）。
- 启动：设置 `SMART_PORT=19094` 后 `python main.py`，或用 uvicorn。Dockerfile/compose 已存在。无需数据库、GIS、GDAL、CUDA或模型权重；需要 JDK/JRE 和可写编译缓存。

## 输入

JSON 必填：`weather.dates`（`YYYY-MM-DD[]`）、`weather.tmax`、`weather.tmin`（°C 数组，三者等长）；`dates.sowing_date`，可选 `transplanting_date`；`variety_params.params` 必须恰为 11 个浮点数，顺序由 Java 模型约定，不得由智能体猜测；`metadata` 可选并原样用于追溯。天气应连续且覆盖预期生育期。缺字段由 Pydantic 返回 422；数组不等长返回 HTTP 400。

适用条件由外部提供方声明。本项目只校验请求结构、数组等长和接口可解析性；参数科学来源、区域校准和适用性判断为 `PROVIDER_OWNED / OUT_OF_PROJECT_SCOPE`，适配器不得自行补充隐藏规则。

## 输出

HTTP 200 原生包络为 `code/data/msg`；`data` 包含 `phenology_dates`、`raw_stage_values`、`elapsed_ms`、`warnings`、`validation_status`、`parameter_status`。阶段为播种、出苗、移栽、分蘖、拔节、孕穗、抽穗、开花、灌浆、成熟；日期为 ISO 日期，直播时移栽可为 null。没有产物文件、独立 submit/status/result/cancel；同步响应即结果。版本和 manifest 可读取。

## 实测与样例

- 命令：TestClient 两次提交 `fixtures/external_api_examples/phenology_predict_request.json`。
- 2026-08-05 18:28:07.535+08:00 至 18:28:08.158+08:00，两次总计 0.622 秒（含应用生命周期和 Java 编译检查），退出码 0，HTTP 200；Java compilation OK。
- 结果：播种 2026-06-01，出苗/分蘖/拔节/孕穗 06-04，抽穗 06-13，开花/灌浆 06-14，成熟 06-15；业务日期重复一致，只有 `elapsed_ms` 波动。
- 缺参返回 422 detail；长度不一致返回 `{"code":400,"data":null,"msg":"...长度不一致"}`。
- 黄金样例：`fixtures/algorithm_golden_cases/phenology/`。

## 测试、依赖与限制

`python -m pytest tests/test_service.py -q`：退出码 0，12 PASS、1 SKIP。该 SKIP 涉及提供方科学数据，不属于本项目接入验收，也不构成阻断。当前判定：`integration_status=EXTERNAL_PROVIDER_INTEGRATION_READY`、`engineering_blocker=NONE`、`scientific_validation_status=PROVIDER_OWNED`、`maintenance_owner=EXTERNAL_PROVIDER`。典型核心耗时约 0.08 秒；首次启动还含 Java 编译。

智能体链路固定为：农业智能体 → `phenology_adapter` → `POST /api/predict` → 保存原始结果 → 转换统一结果。适配器仅做字段转换、调用、响应映射、超时/错误处理、版本记录和结果登记；必须保存算法标识、外部提供方、版本或 Git SHA、输入快照、原始响应、调用状态与错误信息，不得修改预测日期、参数或重算结果。

论文和系统文档统一表述：水稻生育期预测模块由外部研究团队提供，本研究将其作为独立专业算法工具接入农业智能体。本文重点评价智能体的工具识别、参数组织、接口调用、结果传递和多工具协同能力，不对该外部算法的模型构建与预测精度进行重复验证。
