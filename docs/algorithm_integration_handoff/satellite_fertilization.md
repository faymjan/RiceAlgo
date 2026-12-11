# 卫星遥感施肥处方算法

## 身份、用途与入口

- 业务键：`satellite_fertilizer_prescription`；原生标识：`satellite_fertilizer`；版本：`0.1.0` + Git SHA。
- 用途：按 AOI/日期从 STAC 选择卫星景或接收本地多波段影像，评估云/覆盖质量并生成定量或定性施肥处方。
- 核心：`satellite_fertilizer/rx_service.py:1514,1718`，STAC 获取 `:823`；智能体首期正式入口 `POST /api/gen-rx-from-upload`（`api_rx.py:894`）；自动 STAC `POST /api/gen-rx-from-auto`（`:1113`）保留为次入口并单独记录外部依赖状态。
- 启动：`python -m uvicorn web_app:app --host 0.0.0.0 --port 24255`。依赖 Rasterio/GDAL、GeoPandas/Shapely/PyProj、xarray/rioxarray、Torch/SAM、pystac-client，自动检索依赖外网/STAC；本地上传不依赖外网。无需数据库，RQ/Redis可选。

## 输入

自动入口 JSON：`aoi_geojson`（WGS84 Polygon/MultiPolygon）、`date_start/date_end`（YYYY-MM-DD）；可选 `max_cloud_cover`、`fertilizer_type`、`nitrogen_percent`、`DAT`、`crop_type`（rice/wheat）、`Ns`、`baseline_mode`（nitrogen_target/product_rate）、`R_product`、目标日期/最大景龄、定性阈值、scene 偏好、`region_code`（jiangsu/shanghai）、DJI 推送参数。AOI 必须有效、非空、在支持区域并与影像覆盖。

本地上传 multipart：`file` 或受控 `file_id`，必填 `clip_aoi_geojson`；可选 cloud mask/QA band、`band_mapping_json`（至少 red/rededge/nir）、肥料/氮含量、DAT、crop、Ns、基线/产品率、`region_code` 和推送参数。样例 Sentinel-2 为 blue/green/red/rededge/nir/scl 六波段、EPSG:32650。

## 输出

同步响应包含 execution_mode、scene/source、覆盖与云质量、quantitative eligibility、置信度/降级原因、N 和肥料总量/均值/范围、面积、recommendation、warnings，以及 Prescription GeoTIFF/ZIP/预览位置。差质量场景可成功但降级定性，接入必须映射为 `poor_image_quality` 警告而非定量处方。错误覆盖 STAC 上游/超时/无景、AOI、CRS、波段、mask、文件和内部异常。主入口没有 status/result/cancel；另有兼容后台任务入口但不是当前智能体约定。

## 实测与样例

- 当前本地真实 Sentinel-2 上传两次：2026-08-05 06:19:07Z，退出码 0，HTTP 200，0.064/0.041 秒，业务结果一致。总面积 1608 亩，肥料 16080 kg、均值 10 kg/亩；N 均值 69 kg/ha；quality=high、定量可用。
- 输入：`resources/tmp/auto_stac_raw_fcdcd6813c874765a9fac64a1c5c902f_source_clip.tif`，50,846 B，SHA-256 `205dd77a...301b2`，EPSG:32650，84×91，6 波段。稳定引用样例使用 `resources/outputs/e2e_3e30acc0/algorithm_input_source_clip.tif`，91,624 B，SHA-256 `47f1890c...a3e68`，EPSG:32650，99×124。
- 稳定引用样例随后按黄金请求再次执行两次，HTTP 200、0.076 秒级；面积 66.6 亩、肥料 666 kg、均值 10 kg/亩。原生成功响应是顶层业务对象，不带通用 `code/data/msg` 包络，Schema 已按真实响应记录。
- 历史真实 STAC：场景 `S2C_50SNC_20260714_0_L2A`，耗时 281.974 秒；场景云量 29.84%，田块云/阴影 94.583%，有效像元 5.417%，正确降级为低置信定性结果。严格云量 15% 请求 6.238 秒后 `STAC_SCENE_NOT_FOUND`。
- 当前自动 STAC 固定窗口实跑：2026-08-05 18:39:10.257+08:00–18:39:20.810+08:00，退出码 0；上游搜索可访问，约 6.41 秒返回 0 个候选，总计约 8.139 秒，HTTP 400 `STAC_SCENE_NOT_FOUND`。这属于当前窗口无可用场景，不是网络不可达；它不阻止本地上传入口接入。
- 本地缺参返回 HTTP 400 `PARAM_INVALID`。黄金样例：`fixtures/algorithm_golden_cases/satellite_fertilization/`。

## 测试与限制

当前含用户未提交改动的工作区上，`python -m pytest tests -q`：退出码 0，256 PASS。运行日志出现预览 GeoTIFF“输出文件越界”，随后降级使用执行栅格渲染；本地结果写入 `resources/tmp`，并非稳定生产存储。外部 STAC 的网络、供应方、场景时效和云量均是不确定因素。本地上传链路为 `INTEGRATION_ADAPTER_READY_LOCAL_UPLOAD`；自动入口已证明可到达上游，本次无场景映射为 `not_applicable`，只有超时、鉴权或上游故障才映射 `external_service_unavailable`。

Checkpoint 复验使用 `python -m pytest tests/test_e2e_api_validation.py::TestGenRxFromUpload -q -rs`，3 PASS、退出码 0，覆盖 default/jiangsu/shanghai 和产物下载。历史脚本 `tests/smoke_test_dual_channel_api.py` 的首个请求使用无标签 4 波段影像且未传 `band_mapping_json`，现行安全契约会按设计返回 HTTP 400；该脚本属于过期 smoke 请求，不作为本地上传接口失败，也未在本 checkpoint 修改。
