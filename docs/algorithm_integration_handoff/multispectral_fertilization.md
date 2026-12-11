# 无人机多光谱施肥处方算法

## 身份、用途与入口

- 业务键：`uav_multispectral_fertilizer_prescription`；原生标识：`uav_multispectral_fertilizer`；版本：`0.1.0`；构建身份见 `delivery_manifest.json`。
- 用途：由无人机多光谱影像、显式 AOI、需氮基线和生育期参数生成处方栅格及报告。
- 正式上传入口：`POST /api/start-prescription`；状态 `/api/progress/{task_id}`；受控同机 Runner `/api/start-prescription-path`。智能体优先 multipart 上传，路径入口仅供同机调度器。
- 启动：`python -m uvicorn web_app:app --host 0.0.0.0 --port 18255`。无需数据库、外网或 CUDA；模型权重 `models/rf_model.pkl`、`and_rf.pkl`、`rf_ga_pso.pkl` 已存在。

## 输入

multipart 使用一个多波段 `image`，或分别上传 R/G/B/RE/NIR；最低必要波段为 R、G、RE、NIR。黄金请求同时上传 GeoJSON `boundary_file`。可选 `band_order`、`fertilizer_type`、`nitrogen_percent`、`global_min/max`、`levels`、`level_rates/ranges`、`classification_mode`、`Ns`(kg N/ha)、`DAT`(天)和分级开关。

路径 Runner 使用 `input_file_path` 或 `input_single_bands`，可选 `field_boundary_path` 和绝对 `output_folder`。所有路径必须位于 `ALLOWED_PATH_BASES`；错误字段 `image_path` 继续返回缺参，不做静默兼容。

## 固定资产和 AOI

- 影像：`resources/input/task_89873f516ade47ff8af162eccf45a11d/one.tif`，10,926,578 B，SHA-256 `c0315f41108b6ea3a0736e86a12e2a5684d78334ced0369993fc318c55855fe1`。
- 栅格：1517×1493，EPSG:32651，6×uint16，Red/Green/Blue/NIR/Rededge/alpha；NoData 未声明；alpha 与光谱联合有效像元 1,116,479，占 49.2953%。完整仿射、范围和逐波段记录见黄金目录 `input_asset_manifest.json`。
- AOI：`resources/input/golden_cases/one_raster_footprint.geojson`，`aoi_source=raster_footprint`，不是人工田块边界；重投影后与栅格相交面积大于零。
- 来源：只确认它来自仓库既有任务目录。设备、采集时间、农场、原任务所有者、拼接历史和授权未知，保持 `provenance_status=UNRESOLVED`。

## 输出与错误

异步 task_id、状态、进度、统计和下载信息。产物包括 `rice_prescription_ms.tif`、`rice_n_req_ms.tif`、AGB/PNC/NNI/聚类栅格与 PNG、overlay、保留的 `input_aoi.geojson`、metadata、PDF、project/rasters ZIP。

缺影像返回 `PARAM_INVALID → input_incomplete`；越权路径 `FORBIDDEN`；不存在文件 `NOT_FOUND → invalid_file`；无效/不相交 AOI 返回 `INVALID_GEOMETRY/AOI_OUTSIDE_RASTER → invalid_geometry`；异步缺波段与无有效像元在 progress 的 `error_info.status` 分别为 `missing_band` 和 `poor_image_quality`。无 cancel，属于非阻断增强项。

## 两次真实执行

- 正式 multipart，两次均 HTTP 200、退出码 0、finished。
- 2026-08-05 10:41:28Z–10:41:29Z：1.111840 秒；10:41:29Z–10:41:31Z：1.254631 秒。
- 三档施肥量均为 90.121012、139.216033、188.311054 kg/ha。
- 处方 min/mean/max 均为 90.121010/132.965286/188.311050 kg/ha。
- 有效作物面积 0.096701 ha；栅格足迹面积 0.581193 ha；结果范围在输入覆盖内。
- 两次核心 GeoTIFF SHA-256、统计、产物类型、范围和警告代码完全一致。报告：`fixtures/algorithm_golden_cases/multispectral_fertilization/execution_consistency_report.json`。
- 输出目录：`resources/outputs/20260805_184128_8b12036f/`、`resources/outputs/20260805_184129_3798be4d/`。

## DJI M3M 外部候选资产登记

- 候选案例：`m3m_case_002`；智能体资产 ID：`img_multispectral_camera_UNKNOWN_7c1711e6`；角色为非默认候选资产。
- 原始文件：`m3m_multispectral_orthomosaic.tif`；逻辑外部引用 `multispectral/m3m_case_001/m3m_multispectral_orthomosaic.tif`；963,404,807 B；SHA-256 `7c1711e653ff9078363979011e81860cd8d825cdee259d614c323ab22ecfaf1a`。
- 技术信息：GTiff，4037×11931，5×float32，EPSG:32651，范围 `[363182.76328, 3503747.4821900004, 363336.4115, 3504201.5760500003]`，分辨率 0.03806 m，NoData -10000，无压缩；全五样本有效像元比例 71.6276%。
- 来源口径：`UAV_MULTISPECTRAL_ORTHOMOSAIC`、`UAV`、`MULTISPECTRAL_CAMERA`、`DJI_M3M`、`ORTHOMOSAIC`、`modality_confirmed=true`、`provenance_status=PARTIALLY_CONFIRMED`、`source_origin_status=UNRESOLVED`、`usage_rights=USER_PROVIDED_FOR_RESEARCH`、`scientific_validation_status=LIMITED`。
- 来源说明 `asset_source.json` 已找到并校验，SHA-256 为 `ac28838f5ad1a58e6a4e63c3977aec00b32a6b9a7cc1432bd153cb060d5b26ba`，文件内 `source_case_id=m3m_case_001`。它确认数据来自 DJI M3M，是无人机多光谱拼接影像且不是普通 RGB，并授权工程集成测试、算法运行验证、智能体集成测试和毕业论文研究；论文用途限定为系统集成与工程评估，不用于直接证明增产、节肥或农艺精度。
- 采集日期、导出日期、地点/农场/地块、操作人员或提供方、飞行任务、处理软件、辐射校正和反射率校正仍为 `UNKNOWN`。五个 band description 和逐波段标签均为空，color interpretation 不能确认光谱含义，也没有标识 alpha。来源说明中的 `band_layout=AUTO_DETECT_FROM_FILE` 不是实际映射证据；为避免算法 AUTO 路径按常见顺序猜测，正式 `band_mapping` 保持 `null`，`band_mapping_status=UNRESOLVED`。该候选资产当前为 `NOT_ELIGIBLE_BAND_MAPPING_UNRESOLVED`，未运行算法 smoke。
- 它与正式黄金资产 SHA、大小、宽高、范围、分辨率和波段数均不同；原黄金资产、两次真实执行一致性证据及默认黄金引用保持不变。完整候选清单见 `fixtures/algorithm_golden_cases/multispectral_fertilization/candidate_asset_manifest.json`。

## 测试、SKIP 与科学限制

`python -m pytest tests -q -rs`：退出码 0，83 PASS、1 SKIP、0 FAIL，143.57 秒。

- 原唯一失败测试：测试允许自定义 output_folder 却没有同步设置 `OUTPUT_BASE`。仅修正测试环境；输出必须位于统一根目录和白名单的安全规则保持不变。
- 原 9 个 `Test image missing` SKIP：全部改为引用现有真实影像并执行通过。
- 原 2 个 boundary comparison SKIP：改用现有真实影像后，仓库中的 `faycn.shp` 可用，两项均执行通过。
- 唯一保留 SKIP：`test_progress_endpoint_recovers_task_from_persisted_state`；`SKIP_REASON=active progress backend is Redis`，解除条件为 `PROGRESS_BACKEND=memory`，不影响 Redis 正式状态接口。

PNC 诊断聚类只有一个唯一特征值，现返回 `PNC_CLUSTER_FEATURE_DEGENERATE`，标记 `affects_primary_prescription=false`、`scientific_validation_status=LIMITED`。主处方使用后续 NDRE/SI 链，未修改聚类或施肥公式；此告警不阻断工程接入，但在论文有效性结论前需要算法作者确认。

工程状态：`INTEGRATION_PACKAGE_READY`。科学验证状态：`LIMITED`。
