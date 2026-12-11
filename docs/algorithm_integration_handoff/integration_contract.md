# 智能体接入契约

## 身份与版本

智能体请求必须使用业务键：`rice_cultivation_plan`、`rice_phenology_prediction`、`rgb_fertilizer_prescription`、`uav_multispectral_fertilizer_prescription`、`satellite_fertilizer_prescription`。响应审计记录同时保存服务 manifest 中的原生 `algorithm_id`、`version`、当前 Git HEAD、请求摘要和结果文件校验值。当前服务版本均报告 `0.1.0`；它只能与 Git HEAD 组合后唯一追溯，不能单独代表构建。

当前工作区未提交，因此构建身份使用 `algorithm_version + build_git_sha + build_source_sha256`。公共清单为 `delivery_manifest.json`，验证命令为 `python scripts/validate_algorithm_delivery.py`；关键源文件任一字节变化都会使验证失败。

## 调用边界

- 智能体后端调用算法服务；前端不得直接拼接算法 URL。
- 生育期为外部提供方维护的同步黑盒服务：`phenology_adapter` 只做字段转换、HTTP 调用、响应映射、超时/错误处理、版本记录和结果登记，不修改日期、参数或重算结果。栽培、RGB、无人机按 submit → status → result/download 调用。卫星首期主入口为本地上传 `/api/gen-rx-from-upload`；自动 STAC 为次入口，当前固定窗口返回无场景的结构化结果。
- 处方结果默认 `numeric_result=false`，必须登记 Results Registry、保留质量字段并经人工复核，不允许自动下发施肥设备。
- 影像文件优先 multipart 上传或受控对象存储引用。路径模式仅用于同机受控目录联调，不接受任意客户端绝对路径。
- 请求中 AOI、地块坐标、日期和农艺参数可能被 STAC/天气服务处理；调用外部服务前必须取得数据外发授权并记录供应方。

## 统一包络（接入方适配层）

不要求改写五套原生响应。智能体适配层应归一为：

```json
{
  "algorithm_key": "rice_phenology_prediction",
  "algorithm_version": "0.1.0",
  "native_algorithm_id": "rice-phenology",
  "status": "success",
  "task_id": null,
  "result": {},
  "artifacts": [],
  "quality": {},
  "warnings": [],
  "error": null
}
```

`status` 只允许 `success`、`input_incomplete`、`not_applicable`、`invalid_file`、`invalid_geometry`、`unsupported_crs`、`missing_band`、`poor_image_quality`、`dependency_unavailable`、`external_service_unavailable`、`execution_failed`、`cancelled`。原生错误映射见 `error_codes.md`。

生育期调用记录至少保存业务算法标识、外部提供方、服务版本或 Git SHA、输入快照、未经改写的原始响应、调用状态和错误信息。其内部科学正确性、参数来源、区域适配和精度验证统一标记为 `PROVIDER_OWNED / OUT_OF_PROJECT_SCOPE`，不构成本项目工程验收阻断。

## 文件与幂等

请求登记生成外部 `request_id`，重试复用该 ID；业务一致性比较忽略 task_id、report_id、生成时间、日志时间戳和随机输出目录。结果文件记录相对路径、媒体类型、字节数和 SHA-256。算法目前没有统一幂等键和 cancel，因此智能体必须避免无条件重复提交，并把取消标记为“停止等待/不再采用结果”，不能宣称算法进程已经终止。
