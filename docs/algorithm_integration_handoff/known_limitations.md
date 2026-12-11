# 已知限制与阻断类型

## ENGINEERING_INTEGRATION_BLOCKER

- 栽培：31 项失败中 18 项属于当前输出/OpenAPI/产物契约回归；适配前需逐项确认恢复或正式废弃。
- RGB：没有独立、可溯源的 RGB 相机黄金影像；多光谱文件的 R/G/B 只能证明运行链，不能充当正式 RGB 黄金数据。
- 生育期、无人机、本地上传卫星链路当前无工程接入阻断。

## SCIENTIFIC_VALIDATION（不等同于工程阻断）

- 生育期：不在本项目门禁内。宜兴天气 CSV、11 项品种参数来源与校准、区域适配、精度、公式正确性和跨区域泛化统一为 `PROVIDER_OWNED / OUT_OF_PROJECT_SCOPE`。
- RGB：PNC scale 回退用例失败，缺设备/区域/标注精度对照。
- 无人机：真实影像来源未解决，AOI 是栅格足迹而非人工田块，PNC 诊断特征退化；主处方工程链可用但科学状态为 `LIMITED`。
- 卫星：高云量、场景质量和跨区域精度仍需论文验证。

## EXTERNAL_DEPENDENCY_BLOCKER

- 栽培严格天气模式依赖外部天气服务；使用明确提供的天气或允许兜底时不阻断本地接入。
- 卫星自动 STAC 次入口依赖第三方服务和场景可得性；2026-08-05 固定窗口实跑已到达上游但无候选场景，不阻断 `/api/gen-rx-from-upload`。
- 地图、DJI 推送、外部数据库和外部凭证只阻断相应可选能力。

## NON_BLOCKING_ENHANCEMENT

统一 cancel、高并发、批处理、生产队列、自动恢复、统一监控、任意格式、对象存储生命周期、自动设备下发和跨区域扩展均不进入本轮接入门禁。

五套原生 algorithm_id 与智能体业务键不同，且版本均为 `0.1.0`。当前通过 Git HEAD 加关键源文件复合 SHA-256 追溯，详见 `delivery_manifest.json`。

## 生育期外部提供方责任边界

`rice_phenology_algorithm` 当前为 `EXTERNAL_PROVIDER_INTEGRATION_READY`，`engineering_blocker=NONE`、`scientific_validation_status=PROVIDER_OWNED`、`maintenance_owner=EXTERNAL_PROVIDER`。上述提供方责任不列入本项目 P0、整改工期或毕业关键路径。仅当服务无法启动、正式接口无法调用、响应不可解析、契约发生破坏性变化、结果持续为空或报错时，才标记 `EXTERNAL_SERVICE_UNAVAILABLE` 并反馈外部提供方。
