# RGB 影像施肥处方算法交付

## 冻结身份与状态

- 业务键：`rgb_fertilizer_prescription`；原生标识：`rgb_fertilizer`；版本：`0.1.0`。
- 黄金资产 checkpoint：`0a9bd39f9b74b27c9b97100ecf2e58e810e41196`。
- 交付状态：`INTEGRATION_PACKAGE_READY`；`engineering_blocker=NONE`。
- 来源状态：`PARTIALLY_CONFIRMED`；来源原点：`UNRESOLVED`；模态确认：`true`；科学验证：`LIMITED`。
- 关键源码：`web_app.py`、`prescription_service.py`、`processing.py`、`requirements.txt`；规范源码 SHA-256 为 `d3b87472eb9dfbc9f36c189565849c0252aeddef9bea80201ee3e9a50c09210b`。
- 算法仓库在运行时因卫星/UAV 无关并发修改保持 dirty；RGB 相关文件已由上述 checkpoint 冻结，不能描述为整个仓库 clean release。

## 可追溯真实资产

用户提供的 `rgb_orthomosaic.tif` 是独立无人机 RGB 相机形成的正射拼接影像，不是 DJI M3M 波段组合。原始文件保存在仓库外部且不提交 Git。

- SHA-256：`9cd887ae181e8fa9d7238bc2b89a5fb0e1cf2f5505a59518ef7a284b59708be6`；大小 927,360,174 bytes。
- GeoTIFF，26,552×27,462，4×uint8，波段为 red/green/blue/alpha，LZW，无 overview。
- CRS `EPSG:32650`；分辨率 0.02991m；范围 `[768884.00661, 3663767.61772, 769678.17693, 3664589.00614]`。
- 有效像元率 0.7966533884；`usage_rights=USER_PROVIDED_FOR_RESEARCH`。
- 相机/无人机型号、采集日期、地块、操作人员/提供方、拼接软件、原始飞行任务与完整处理流程保持 `UNKNOWN` 或 `UNRESOLVED`。
- manifest：`fixtures/algorithm_golden_cases/rgb_fertilization/asset_manifest.json`。

## 正式输入和异步契约

正式入口 `POST /api/start-prescription`，`multipart/form-data`。单幅影像字段为 `image`，只接受 `.tif/.tiff`；也支持 `files` 三个命名为 Red/Green/Blue 的单波段文件。黄金请求参数见 `valid_request.json`，显式使用确定性 `classification_mode=equal`。

算法不强制要求 AOI，黄金运行没有提交 AOI，使用 `boundary_mode=auto` 按 RGB 有效像元及 ExG 作物掩膜处理。manifest 中的 `raster_footprint` 仅是栅格覆盖范围，不是人工田块边界。若上传 `boundary_file`，边界必须可解析并与栅格相交。

提交成功返回 `task_id`；轮询 `GET /api/progress/{task_id}`。错误包络为 `{code, message}`，常见代码包括 `PARAM_INVALID`、`IMAGE_DATA_INVALID`、`NOT_FOUND` 和 `INTERNAL_ERROR`，不向调用方返回 Python traceback。

## 双次真实黄金运行

请求 SHA-256 `dc9e2152577cb5b265bbeedc47be46dae3e09146384514d8b44413e8b87c375c`。任务 `8c669f5d8adb418fbc9e299e70e8fa6d` 与 `29fc8c7f353f4f00b73093b67808c2ca` 分别耗时 65.527s、69.884s，均为 `success`。

- 三档施肥量：650.9023915、674.4279281、697.9534647 kg 商品肥料/ha；这些数值是 46% 氮含量尿素的产品质量，不是纯氮质量。
- 阈值：666.5860799、682.2697550；平均施肥量 674.9890137 kg 商品肥料/ha，只读换算为 44.9992676 kg 商品肥料/亩；内部平均纯氮需求为 310.4949646 kg N/ha。
- 历史工程输出面积 0.1618114688 ha 已确认是 `auto_5cm_per_pixel_fallback` 的工程换算错误，不是 AOI 或有效处方区，状态为 `CALCULATION_ERROR`，不得进入论文定量结论。
- 处方栅格 SHA-256 `a5fd03c7…8a486`；需氮栅格 SHA-256 `739416de…483f`。
- 两次核心结果 SHA-256 同为 `dc7defd399497d4003e7e81d7b329a4a20cc2aad6249dc0bd4576a910b4b89f2`。
- 实际验证产物：`fertilizer_rgb.tif`、`rice_n_req_rgb.tif`、preview PNG、`metadata.json`、`result_metadata.json`、`analysis_report_rgb.pdf` 和结果 ZIP。

默认 `kmeans` 的两次审计运行出现分类阈值与像元分布差异，因为现实现未固定随机种子。黄金样例改用正式支持的确定性 `equal` 模式；没有修改 KMeans、核心公式、模型或施肥计算逻辑。

## 面积专项复核与修复后复跑

- 原始栅格 footprint：65.2322304356 ha；alpha 非零有效像元：51.9674774100 ha。
- 实际提交 AOI：无；`requested_aoi_area_ha=null`，`aoi_raster_intersection_area_ha=null`。
- 自动处理输出网格 footprint：64.9861270846 ha；ExG 有效处理/处方像元均为 676,895 个，对应 46.5793411292 ha。
- 兼容字段 `area` 映射到 `algorithm_reported_area_ha=prescription_area_ha=46.5793411292 ha`；定义为 `AUTO_RGB_EXG_VALID_PRESCRIPTION_PIXELS_ON_OUTPUT_GRID_NO_SUBMITTED_AOI`，状态为 `EXPLAINED_SUBSET`。
- 修复只移除了重复的虚构 5 cm/px 面积缩放，并补充 CRS/alpha/AOI/处方区分项；处方栅格和氮需求栅格 SHA 与修复前完全相同，核心施肥公式、模型、阈值及数值未改。
- 修复后真实任务 `41107062ac3247468aca4b925539b3ff` 与 `6fa72e54313a4666a7dee76eafc2b52b` 分别耗时 108.180s、114.003s，核心结果 SHA-256 均为 `fcdc187ab588e5b72c144c3073524131f18c16c4e9dbdbace171d0db7e2831c9`。

## 测试和限制

RGB 完整测试从基线 51 pass / 3 fail / 8 skip 收敛为 54 pass / 0 fail / 8 skip。三个既有失败分别归类为一个 `LEGACY_EXPECTATION_MISMATCH` 和两个 `TEST_DEFECT`；`CURRENT_CONTRACT_REGRESSION=0`，`UNEXPLAINED_ENGINEERING_FAILURE=0`。

本交付只证明真实来源、真实执行、工程可重复性和可接入性。没有验证真实增产、节肥效果或田间精度；默认 KMeans 重复性与面积自动校准行为是已知限制。
