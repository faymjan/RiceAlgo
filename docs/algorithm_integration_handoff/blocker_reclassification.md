# 五算法阻断重新分类

分类口径：只有入口、Schema、真实执行、结果读取、结构化错误、重复性、构建追溯或安全路径问题属于 `ENGINEERING_INTEGRATION_BLOCKER`。科学精度、校准和来源限制通过 `scientific_validation_status` 暴露；可替代的外部服务只阻断对应入口。

## cultivation：基线 31 项失败的裁决与处置

2026-08-06 工程修复结论：`CURRENT_CONTRACT_REGRESSION=0`、`UNEXPLAINED_ENGINEERING_FAILURE=0`。基线 18 项当前契约回归已按 `cultivation_contract_regression_matrix.md` 修复或裁决；11 项历史预期与 2 项测试缺陷已在不改变农艺公式的前提下更新。仓库根目录执行 `python -m pytest cultivation_algorithm/tests -q` 为 **170 passed**。工程状态更新为 `INTEGRATION_PACKAGE_READY`，`engineering_blocker=NONE`；科学状态保留 `LIMITED_OR_NOT_REASSESSED`。

### CURRENT_CONTRACT_REGRESSION（18）

1. `test_agronomic_forward_derivation_reality_constrained_outputs`：当前结果缺 `predicted_yield`。
2. `test_openapi_marks_legacy_routes_deprecated`：兼容路由 `/v1/full-plan` 未进入 OpenAPI。
3. `test_normalize_for_pdf_adds_warning_when_fertilizer_total_split_mismatch`：warnings 列表缺失。
4. `test_normalize_for_pdf_applies_p205_k20_synonyms_in_tables`：P2O5/K2O 标准字段缺失。
5. `test_diagnostics_high_stress_enabled`：诊断结果缺 `stress_breakdown/yield_risk`。
6. `test_diagnostics_low_stress_enabled`：诊断结果缺 `yield_risk`。
7. `test_fertilizer_micro_adjust_high_stress`：缺 `stress_loss_percent`。
8. `test_fertilizer_micro_adjust_low_stress`：缺 `stress_loss_percent`。
9. `test_fertilizer_ratio_override_affects_totals_and_split_sums`：已接受的比例覆盖未反映到阶段合计。
10. `test_fertilizer_ratio_override_accepts_weights_and_normalizes`：权重归一结果未反映到阶段合计。
11. `test_generate_full_plan_fields_complete`：当前 tables 缺植物保护表。
12. `test_no_placeholders_in_normalized_plan[None]`：当前标准化响应仍有 10 个 None 占位。
13. `test_execute_task_result_pdf_all_sections_contract_is_placeholder_free`：PDF 结果泄漏 `—` 占位。
14. `test_pdf_population_fields_merge_from_population_indicators_table`：PDF 严格归一仍检测到置顶占位符。
15. `test_normalize_for_pdf_backfills_available_n_from_alkali_hydrolyzable_n`：速效氮回填缺失。
16. `test_water_management_total_irrigation_exposed_in_summary_and_tables`：灌溉需水未进入 summary/tables。
17. `test_weather_digest_exposed_in_response_and_strict_flag_reflected`：天气摘要缺 `require_daily`。
18. `test_yield_derivation_fields_present`：缺应激调整后预测产量字段。

以上 18 项现已全部有证据闭环，完整裁决和实现依据见 `cultivation_contract_regression_matrix.md`。

### LEGACY_EXPECTATION_MISMATCH（11）

1. `test_base_info_has_lat_lon_location`：旧测试未提供现在明确必填的 SP/GR/ER/GW。
2. `test_frontend_report_v2_exists_and_contains_location_and_fertilizer_fields`：测试期待未舍入值，当前展示值固定三位小数。
3. `test_plan_original_input_is_raw_payload`：旧最小请求缺新的必填品种参数。
4. `test_pdf_reads_environment_and_fertilizer_detail_fields_from_actual_plan_paths`：旧断言期待字典，当前 PDF 展示契约为格式化字符串。
5. `test_pdf_endpoint_requires_latlon`：旧断言期待 422，当前统一业务校验返回 400。
6. `test_v2_backfill_overwrites_placeholder_dash`：旧请求缺新的必填品种参数。
7. `test_normalize_for_pdf_backfills_summary_tables_from_frontend_report_v2`：旧请求缺新的必填品种参数。
8. `test_build_full_plan_raises_when_sr_inputs_missing`：异常行为存在，仅旧断言绑定历史提示语。
9. `test_strict_weather_requires_lat_lon_returns_400_when_missing`：请求先触发新必填品种参数校验。
10. `test_strict_weather_requires_lat_lon_numeric_returns_400[bad-121.47]`：同上。
11. `test_strict_weather_requires_lat_lon_numeric_returns_400[31.23-bad]`：同上。

### TEST_DEFECT（2）

1. `test_no_mu_ha_conversion_in_calc_layers`：字符串扫描把注释/弃用说明中的 `/15` 当作计算代码。
2. `test_pdf_strict_accepts_n_applied_final_aliases`：测试使用不存在的相对路径 `data/request_demo.json`。

### 其余分类

- `EXTERNAL_DEPENDENCY`：0。
- `SCIENTIFIC_VALIDATION`：0；本轮失败均不是精度对照实验失败。科学验证限制仍独立存在。
- `UNKNOWN`：0。

## phenology

- `ENGINEERING_INTEGRATION_BLOCKER`：无。同步 Java 调用、请求/响应 Schema、缺参和数组错误均稳定。
- `SCIENTIFIC_VALIDATION`：`PROVIDER_OWNED / OUT_OF_PROJECT_SCOPE`。宜兴天气 CSV、11 项品种参数来源与校准、区域适配、精度、公式正确性、Java 核心维护和跨区域验证均不属于本项目工程门禁。
- `EXTERNAL_DEPENDENCY_BLOCKER`：调用者已经提供天气数组时无；实时天气获取属于上游职责。
- `maintenance_owner`：`EXTERNAL_PROVIDER`。

结论：`integration_status=EXTERNAL_PROVIDER_INTEGRATION_READY`、`engineering_blocker=NONE`、`scientific_validation_status=PROVIDER_OWNED`。适配层保存提供方、版本/Git SHA、输入快照、原始响应、调用状态和错误，不修改日期、参数或算法结果。仅出现服务无法启动、接口不可调用、响应不可解析、破坏性契约变化、持续空结果或报错时，才改标 `EXTERNAL_SERVICE_UNAVAILABLE` 并反馈提供方。

## RGB

- `ENGINEERING_INTEGRATION_BLOCKER`：缺少独立、可追溯的 RGB 相机黄金影像，当前不能形成正式 RGB 黄金闭环。
- `SCIENTIFIC_VALIDATION_BLOCKER`：PNC scale 回退测试失败；缺少设备/区域/标注精度对照。
- `EXTERNAL_DEPENDENCY_BLOCKER`：本地上传无。
- `NON_BLOCKING_ENHANCEMENT`：批量、监控、任意格式。

三项失败分类：`test_compute_rgb_chain_pnc_scale_sanity_fallback_to_default` 为 `SCIENTIFIC_VALIDATION`；静态 overlay 用例引用不存在的历史任务目录、vendor README 文件不存在，均为 `TEST_DEFECT`。需要用户补充的正式 RGB 数据字段：原始 RGB 照片或正射影像、来源、拍摄日期、设备、地块/场景、是否拼接、分辨率、SHA-256、AOI/覆盖说明和使用授权。

## multispectral

- `ENGINEERING_INTEGRATION_BLOCKER`：无。
- `SCIENTIFIC_VALIDATION_BLOCKER`：`provenance_status=UNRESOLVED`；AOI 是栅格足迹而非人工田块；PNC 诊断特征退化。它们不改变主处方链的工程可调用性。
- `EXTERNAL_DEPENDENCY_BLOCKER`：本地上传无；Redis 可由进程内 Runner 替代用于开发，本轮正式验证同时覆盖 Redis 状态接口。
- `NON_BLOCKING_ENHANCEMENT`：统一 cancel、生产监控、高并发、对象存储。

结论：`INTEGRATION_PACKAGE_READY`，同时强制 `scientific_validation_status=LIMITED`。

## satellite

- `ENGINEERING_INTEGRATION_BLOCKER`：本地上传入口无；真实 GeoTIFF、响应、处方/ZIP读取已验证。
- `SCIENTIFIC_VALIDATION_BLOCKER`：云/阴影、高质量场景和跨区域精度仍需论文验证。
- `EXTERNAL_DEPENDENCY`：仅 `POST /api/gen-rx-from-auto`，依赖 STAC 和场景可得性；2026-08-05 固定窗口实跑已到达上游但无候选场景。
- `NON_BLOCKING_ENHANCEMENT`：自动场景检索、对象存储生命周期、统一任务化、DJI 自动下发。

结论：首期主入口固定为 `POST /api/gen-rx-from-upload`；自动 STAC 是 `secondary_entrypoint`，其阻断不再阻止本地卫星处方接入。
