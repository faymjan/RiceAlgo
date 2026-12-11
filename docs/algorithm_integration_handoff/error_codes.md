# 错误状态映射

|统一状态|典型原生表现|接入处理|
|---|---|---|
|`success`|HTTP 200；异步任务 `SUCCESS`/`finished`|登记结果与产物；仍读取 warnings/quality|
|`input_incomplete`|FastAPI 422、`PARAM_INVALID`、栽培缺 SP/GR/ER/GW|提示补齐字段；不得重试同一请求|
|`not_applicable`|生育期/作物/区域不适用，或算法明确适用性 false|保留原因，转人工或其他算法|
|`invalid_file`|`IMAGE_DATA_INVALID`、文件打不开、格式不支持|要求重新上传|
|`invalid_geometry`|AOI/GeoJSON 无效、无交集、面积为零|修复 AOI 后重试|
|`unsupported_crs`|输入 CRS 缺失或不支持|重投影并保留原 CRS 记录|
|`missing_band`|多光谱缺 R/G/RE/NIR；卫星缺 red/rededge/nir|补波段或显式 band_mapping|
|`poor_image_quality`|云/阴影、有效像元不足；定量降级为定性|禁止当作定量处方，提示换景|
|`dependency_unavailable`|Java/GDAL/模型/Redis/RQ 缺失|运维处理；不要把依赖异常返回为业务不适用|
|`external_service_unavailable`|天气/STAC/地图/DJI 超时、鉴权或上游失败|有限退避重试，并记录供应方|
|`execution_failed`|任务 `FAILED`、`INTERNAL_ERROR`、未分类 500|返回安全说明；原始堆栈只进日志|
|`cancelled`|当前五服务均无业务 cancel|现状不得返回“已取消执行”；只可标记智能体停止采用结果|

原生 `code=200` 不等于业务成功，异步入口必须继续轮询任务状态。栽培失败当前常把说明放在 `error` 自由文本；生育期验证错误可能是 FastAPI `detail` 或 `{code,data,msg}`；RGB/无人机/卫星多使用 `{code,message,detail?}`。接入适配器需要保留 `native_code` 和原始安全消息，同时输出上表统一状态。
