# 五类水稻算法真实运行清单

审计日期：2026-08-05；代码基线：`9b0e40b0d3325049c3d0683284467f848727b11a`。状态表示已达到的最高等级；“交付判定”表示是否达到 `INTEGRATION_PACKAGE_READY`。

|业务 algorithm_key|本地服务标识|代码目录|正式入口|最高已验证状态|交付判定|主要阻断|
|---|---|---|---|---|---|---|
|`rice_cultivation_plan`|`cultivation_algorithm`|`cultivation_algorithm/`|`POST /api/full-plan/pdf/save` + progress/result 下载|`REAL_EXECUTION_VERIFIED`|`INTEGRATION_PACKAGE_READY`|当前契约回归为 0；170 项通过；科学精度未重新评估|
|`rice_phenology_prediction`|`rice-phenology`|`rice_phenology_algorithm/`|`POST /api/predict`|`EXTERNAL_PROVIDER_INTEGRATION_READY`|`EXTERNAL_PROVIDER_INTEGRATION_READY`|`engineering_blocker=NONE`；科学验证与核心维护为 `PROVIDER_OWNED / OUT_OF_PROJECT_SCOPE`|
|`rgb_fertilizer_prescription`|`rgb_fertilizer`|`rgb_fertilizer/`|`POST /api/start-prescription`|`REAL_EXECUTION_VERIFIED`|`ENGINEERING_INTEGRATION_BLOCKED`|无独立、可溯源 RGB 相机黄金影像|
|`uav_multispectral_fertilizer_prescription`|`uav_multispectral_fertilizer`|`uav_multispectral_fertilizer/`|`POST /api/start-prescription`|`INTEGRATION_PACKAGE_READY`|`INTEGRATION_PACKAGE_READY`|工程阻断清零；科学状态 `LIMITED`、来源 `UNRESOLVED`|
|`satellite_fertilizer_prescription`|`satellite_fertilizer`|`satellite_fertilizer/`|首期：`POST /api/gen-rx-from-upload`；次入口：`POST /api/gen-rx-from-auto`|`REAL_EXECUTION_VERIFIED`（本地上传）|`INTEGRATION_ADAPTER_READY_LOCAL_UPLOAD`|自动 STAC 可访问；固定审计窗口为 `not_applicable / STAC_SCENE_NOT_FOUND`|

五套服务均提供 health、version、manifest；栽培/RGB/无人机提供异步任务状态，生育期和卫星首期主入口同步返回。五套均未提供业务级 cancel，但这属于非阻断增强项。不得把本地服务标识当作新的业务算法创建重复实现；智能体登记统一使用第一列，并保留本地标识用于兼容和诊断。机器可验证基线见 `delivery_manifest.json`。

## 当前真实运行摘要

- 栽培：固定请求两次成功，整组约 1.06 秒；业务计划一致，生成 JSON、PDF 和摘要。
- 生育期：Java 核心编译成功，固定请求两次 HTTP 200；业务日期一致，单次约 0.08 秒。
- RGB：真实 6 波段影像的 RGB 三波段两次成功；处方统计和核心栅格一致，核心约 1.8–2.43 秒，生成 GeoTIFF、PNG、PDF、ZIP。
- 无人机：同一真实 6 波段 GeoTIFF 两次成功；三个等级费率和核心栅格一致，核心约 1.2–1.3 秒，伴随单特征聚类警告。
- 卫星：真实 Sentinel-2 六波段切片本地上传两次 HTTP 200，业务结果和处方栅格一致；历史 STAC 实跑 281.974 秒；当前固定窗口搜索可访问上游但无候选场景。

详细命令、输入输出、时间、失败证据和限制见各算法文档及 `environment_and_runbook.md`；逐算法工期、风险和止损点见 `delivery_schedule_and_risks.md`。
