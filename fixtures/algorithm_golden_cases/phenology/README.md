# phenology 黄金样例

正式业务键 `rice_phenology_prediction`，入口 `POST /api/predict`。该算法由外部研究团队提供，本样例只用于黑盒接口接入验收，不作为预测精度或农艺正确性基准。2026-08-05 两次业务输出一致；日期 ISO-8601，tmax/tmin 为 °C 且数组等长，params 恰为 11 项。无结果文件。科学验证和核心维护统一为 `PROVIDER_OWNED / OUT_OF_PROJECT_SCOPE`。
