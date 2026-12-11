# RGB 施肥黄金样例

本目录描述用户提供的真实无人机 RGB 正射拼接影像 `rgb_case_001`。影像保存在仓库外部，只以 `asset_manifest.json` 中的 SHA-256、技术元数据和相对资产提示建立可追溯关系；原始 GeoTIFF 和运行产物不得提交到 Git。

来源证据只足以确认该影像是独立无人机 RGB 相机拼接影像，不是 DJI M3M 多光谱波段组合，因此 `modality_confirmed=true`；它不足以确认采集地点、日期、相机或无人机型号、操作人员/数据提供方、拼接软件、原始飞行任务及完整处理流程。因此 `provenance_status=PARTIALLY_CONFIRMED`、`source_origin_status=UNRESOLVED`，未知字段保持 `UNKNOWN`。授权范围为用户提供的研究与工程接入验证，`scientific_validation_status=LIMITED`，不代表田间精度、增产或节肥效果已验证。

正式业务键为 `rgb_fertilizer_prescription`，multipart 入口为 `POST /api/start-prescription`，单影像字段必须为 `image`。算法不强制要求 AOI；本样例没有提交 AOI，使用 RGB 有效像元自动裁剪及 ExG 作物掩膜。manifest 中的 footprint 仅表示栅格覆盖范围，不是人工田块边界。源栅格 footprint 为 `65.23223043556945 ha`，alpha 非零有效像元面积为 `51.96747741003928 ha`。

历史黄金结果曾报告 `0.16181146884235173 ha`。专项复核证明它是将已具地理参考的约 `64.72458753694067 ha` 工作栅格面积错误乘以 `0.05 × 0.05` 的自动缩放结果，不对应 AOI、源影像有效面积或有效处方区。该旧值标记为 `CALCULATION_ERROR`，不得进入论文定量结论。修复后兼容字段 `area` 明确映射到 `algorithm_reported_area_ha`，其业务定义是输出网格中 ExG 有效处方像元的面积；完整分项见审计证据和每次运行 metadata。

施肥等级 `650.9024 / 674.4279 / 697.9535 kg/ha` 及平均值表示尿素商品肥料产品质量，不是纯氮质量。算法内部氮需求使用 `kg N/ha`，API、metadata、PDF 和智能体必须通过 `rate_basis`、`nutrient_or_product`、`unit` 与 `conversion_source` 明示口径。`kg/亩` 仅按 `1 ha = 15 亩` 提供只读换算，不修改算法原始数值。

本地运行时通过 `RGB_GOLDEN_ASSET_ROOT` 或脚本 `--asset` 参数解析仓库外影像，生产业务不得依赖本机绝对路径。执行两次相同请求：

```text
python scripts/run_rgb_golden_smoke.py --asset <external-rgb-orthomosaic.tif> --runs 2
```

黄金请求显式使用正式支持的确定性 `classification_mode=equal`。默认 `kmeans` 在当前实现中不固定随机种子，重复运行的分类阈值可能变化，因此不作为可重复性基准；这不修改核心公式或模型。

成功门禁要求两次核心结果摘要一致，并真实验证 `fertilizer_rgb.tif`、`rice_n_req_rgb.tif`、预览 PNG、`metadata.json`、`result_metadata.json`、`analysis_report_rgb.pdf` 与结果 ZIP 下载。
