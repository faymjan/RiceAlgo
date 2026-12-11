# 无人机多光谱施肥黄金样例

正式业务键 `uav_multispectral_fertilizer_prescription`。智能体用 multipart `/api/start-prescription`；本机可用 `/api/start-prescription-path`。真实文件 `uav_multispectral_fertilizer/resources/input/task_89873f516ade47ff8af162eccf45a11d/one.tif`，SHA-256 `c0315f...55fe1`，GTiff 6 波段 Red/Green/Blue/NIR/Rededge/alpha，1517×1493，EPSG:32651。固定 AOI 为 `uav_multispectral_fertilizer/resources/input/golden_cases/one_raster_footprint.geojson`，`aoi_source=raster_footprint`，不是人工田块边界。完整栅格元数据见 `input_asset_manifest.json`。采集设备、时间、农场、原任务所有者和拼接过程均未确认，必须保持 `provenance_status=UNRESOLVED`。

## M3M 外部候选资产

`m3m_case_002` 登记了另一份用户提供的 DJI M3M 多光谱正射拼接影像。外部文件逻辑引用为 `multispectral/m3m_case_001/m3m_multispectral_orthomosaic.tif`，SHA-256 为 `7c1711e653ff9078363979011e81860cd8d825cdee259d614c323ab22ecfaf1a`，与上述正式黄金资产不同，未替换默认黄金案例，也未复制到仓库。

候选影像为 GTiff、4037×11931、5×float32、EPSG:32651，NoData 为 -10000，五个存储样本均有效的像元比例为 71.6276%。来源说明 `asset_source.json` 已找到并校验，文件内 `source_case_id=m3m_case_001`；它确认 M3M/UAV/多光谱正射拼接及研究用途，但采集、地点、任务、提供方、处理软件和校正状态仍为 `UNKNOWN`。来源说明中的 `band_layout=AUTO_DETECT_FROM_FILE` 不是实际波段顺序证据；影像仍没有 band description、逐波段 TIFF 标签或其他权威映射。因此 `band_mapping=null`、`band_mapping_status=UNRESOLVED`，不能确认 red/green/blue/red_edge/nir/alpha 的位置。算法的 AUTO 路径会按常见顺序补全，属于本批次禁止的猜测，所以未运行真实算法 smoke，候选资产在获得权威波段映射前标记为不可用于当前算法。完整记录见 `candidate_asset_manifest.json`。
