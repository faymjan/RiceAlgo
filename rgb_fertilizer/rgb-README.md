# 智慧水稻处方图生成系统（RGB-only）接口对接说明

> 本文用于前后端/第三方系统对接。  
> 本项目基于无人机或遥感 **RGB 三波段影像** 自动生成水稻施肥处方图、专题图、统计结果、PDF 报告和 ZIP 成果包。

---

## 1. 对接结论

标准接入只需要 3 个接口：

1. 启动任务

```http
POST /api/start-prescription
```

2. 查询进度

```http
GET /api/progress/{task_id}
```

3. 下载结果

```http
GET /api/download-zip/{task_basename}
```

重要说明：

- 调用方不要自己拼下载地址。
- 必须从进度接口返回的 `data.result.download.download_url` 读取下载地址。
- 第一次联调建议只传 `image`、`Ns`、`DAT`。
- 影像文件必须是 `.tif` 或 `.tiff`。

---

## 2. 调用顺序

完整流程如下：

1. 调用 `POST /api/start-prescription` 上传影像，拿到 `task_id`
2. 调用 `GET /api/progress/{task_id}` 轮询任务状态
3. 当 `data.status = success` 时，读取：

```text
data.result.download.download_url
```

4. 调用该下载地址，下载 ZIP 文件

---

## 3. 基础地址

本地开发默认地址：

```text
http://127.0.0.1:18256
```

线上部署地址请按实际环境替换，例如：

```text
https://rgb.fert.rice.vin
```

如果使用 Docker 或服务器部署，请确认：

```text
SMART_HOST=0.0.0.0
SMART_PORT=18256
```

---

## 4. 接口一：启动任务

### 4.1 接口

```http
POST /api/start-prescription
```

### 4.2 用途

上传 RGB 影像，创建一个后台处方计算任务。

### 4.3 请求格式

```http
multipart/form-data
```

---

## 5. 必填参数

影像参数必填，上传方式二选一。

### 方式 A：单文件上传，推荐新接入使用

| 参数名 | 类型 | 是否必填 | 说明 |
|---|---|---|---|
| `image` | file | 是 | 上传 1 个 RGB GeoTIFF 影像，格式必须是 `.tif` 或 `.tiff` |

### 方式 B：三波段上传

| 参数名 | 类型 | 是否必填 | 说明 |
|---|---|---|---|
| `files` | file[] | 是 | 上传 RGB 三个单波段 GeoTIFF 文件 |

三波段文件名需要能识别红、绿、蓝波段，建议命名：

```text
field_Red.tif
field_Green.tif
field_Blue.tif
```

说明：

- `image` 和 `files` 二选一。
- 新接入优先使用 `image`。
- 如果上传 `files`，必须同时包含 Red、Green、Blue 三个波段。
- 文件格式必须是 `.tif` 或 `.tiff`。

---

## 6. 常用业务参数

严格来说，除影像文件外，很多参数后端都有默认值。  
但为了业务可控，建议前端至少传 `Ns` 和 `DAT`。

| 参数名 | 类型 | 建议是否传 | 默认值 | 说明 |
|---|---|---|---|---|
| `Ns` | number/string | 建议传 | `100` | 标准施氮量，单位 kg/ha |
| `DAT` | number/string | 建议传 | `30` | 移栽后天数 |
| `actual_area_mu` | number/string | 可选但推荐 | 空 | 实际田块面积，单位亩；用于面积校准 |
| `fertilizer_type` | string | 可选 | `urea` | 肥料类型，默认尿素 |
| `levels` | int/string | 可选 | `3` | 施肥分级数量 |
| `classification_mode` | string | 可选 | `kmeans` | 分级方式：`kmeans` / `quantile` / `equal` |
| `veg_index_mode` | string | 可选 | `exg` | 植被指数模式：`exg` / `vari` |
| `crop_variety` | string | 可选 | `general` | 水稻品种/区域模型：`general` / `indica` / `japonica` |

---

## 7. 完整选填参数

| 参数名 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `fertilizer_type` | string | `urea` | 肥料类型 |
| `nitrogen_percent` | number/string | 空 | 自定义肥料含氮率；当 `fertilizer_type=custom` 时使用 |
| `levels` | int/string | `3` | 施肥分级数 |
| `level_rates` | string | 空 | 自定义每级施肥量，逗号分隔，如 `80,100,120`；数量必须等于 `levels` |
| `level_ranges` | string | 空 | 自定义分级区间，如 `80-100,100-120,120-140` |
| `classification_mode` | string | `kmeans` | 分级方式：`kmeans` / `quantile` / `equal` |
| `Ns` | number/string | `100` | 标准施氮量，单位 kg/ha |
| `DAT` | int/string | `30` | 移栽后天数 |
| `actual_area_mu` | number/string | 空 | 实际面积，单位亩 |
| `global_min` | number/string | 空 | 全局最小施肥量 |
| `global_max` | number/string | 空 | 全局最大施肥量 |
| `skip_classification` | `1/0` | `0` | 是否跳过分级 |
| `generate_level_raster` | `1/0` | `0` | 是否生成等级栅格 |
| `x_mode` | string | `rb` | RGB 公式模式 |
| `pnc_scale` | number/string | `10.0` | PNC 缩放参数 |
| `veg_index_mode` | string | `exg` | 植被指数模式 |
| `crop_variety` | string | `general` | 品种：`general` / `indica` / `japonica` |
| `boundary_file` | file | 空 | 上传田块边界文件，建议 Shapefile zip |
| `boundary_mode` | string | 空 | 边界模式，如 `auto` / `shp` / `bbox` |
| `field_boundary_path` | string | 空 | 边界路径；一般不建议前端直接传 |

---

## 8. 参数对应关系

前端传入的表单参数会被后端解析成 `params`，再传给核心算法 `generate_prescription()`。

| 表单参数 | 后端变量 | 核心算法参数 |
|---|---|---|
| `image` / `files` | `tif_path` | `multi_band_path` |
| `fertilizer_type` | `params["fertilizer_type"]` | `fertilizer_type` |
| `nitrogen_percent` | `params["nitrogen_percent"]` | `nitrogen_percent` |
| `levels` | `params["levels"]` | `levels` |
| `level_rates` | `params["level_rates"]` | `level_rates` |
| `classification_mode` | `params["classification_mode"]` | `classification_mode` |
| `Ns` | `params["Ns"]` | `Ns` |
| `DAT` | `params["DAT"]` | `DAT` |
| `actual_area_mu` | `params["actual_area_mu"]` | `actual_area_mu` |
| `global_min` | `params["global_min"]` | `global_min` |
| `global_max` | `params["global_max"]` | `global_max` |
| `level_ranges` | `params["level_ranges"]` | `level_ranges` |
| `skip_classification` | `params["skip_classification"]` | `skip_classification` |
| `boundary_mode` | `params["boundary_mode"]` | `boundary_mode` |
| `field_boundary_path` | `params["field_boundary_path"]` | `field_boundary_path` |
| `x_mode` | `params["x_mode"]` | `x_mode` |
| `pnc_scale` | `params["pnc_scale"]` | `pnc_scale` |
| `veg_index_mode` | `params["veg_index_mode"]` | `veg_index_mode` |
| `crop_variety` | `params["crop_variety"]` | `crop_variety` |

---

## 9. 最小请求示例

### 9.1 单个 RGB GeoTIFF

```bash
curl -X POST "http://127.0.0.1:18256/api/start-prescription" \
  -F "image=@E:/data/field_rgb.tif" \
  -F "Ns=100" \
  -F "DAT=30"
```

### 9.2 带常用业务参数

```bash
curl -X POST "http://127.0.0.1:18256/api/start-prescription" \
  -F "image=@E:/data/field_rgb.tif" \
  -F "Ns=100" \
  -F "DAT=30" \
  -F "actual_area_mu=15" \
  -F "fertilizer_type=urea" \
  -F "levels=3" \
  -F "classification_mode=kmeans" \
  -F "veg_index_mode=exg" \
  -F "crop_variety=general"
```

### 9.3 三波段上传

```bash
curl -X POST "http://127.0.0.1:18256/api/start-prescription" \
  -F "files=@E:/data/field_Red.tif" \
  -F "files=@E:/data/field_Green.tif" \
  -F "files=@E:/data/field_Blue.tif" \
  -F "Ns=100" \
  -F "DAT=30"
```

### 9.4 上传田块边界

```bash
curl -X POST "http://127.0.0.1:18256/api/start-prescription" \
  -F "image=@E:/data/field_rgb.tif" \
  -F "boundary_file=@E:/data/boundary.zip" \
  -F "Ns=100" \
  -F "DAT=30"
```

边界文件说明：

- 建议上传 Shapefile 压缩包 `.zip`
- ZIP 内建议包含 `.shp`、`.shx`、`.dbf`
- 可选包含 `.prj`、`.cpg`
- 上传后，后端会自动解析边界文件并设置裁剪参数

---

## 10. 启动接口返回

成功示例：

```json
{
  "code": 200,
  "task_id": "8a7f123456",
  "data": {
    "task_id": "8a7f123456"
  },
  "msg": "任务已创建，正在后台分析影像..."
}
```

字段说明：

| 字段名 | 类型 | 说明 |
|---|---|---|
| `code` | number | `200` 表示创建成功 |
| `task_id` | string | 任务唯一 ID |
| `data.task_id` | string | 与顶层 `task_id` 相同，兼容前端 |
| `msg` | string | 提示信息 |

---

## 11. 接口二：查询进度

### 11.1 接口

```http
GET /api/progress/{task_id}
```

### 11.2 请求示例

```bash
curl "http://127.0.0.1:18256/api/progress/8a7f123456"
```

### 11.3 完成时返回示例

```json
{
  "code": 200,
  "data": {
    "task_id": "8a7f123456",
    "progress": 100,
    "status": "success",
    "message": "生成完成",
    "stages": [
      {"name": "影像预处理", "status": "finish"},
      {"name": "长势反演", "status": "finish"},
      {"name": "智能决策", "status": "finish"},
      {"name": "成果渲染", "status": "finish"}
    ],
    "logs": [],
    "result": {
      "output_dir": "resources/output/nyygfx_20260514123000_rgb",
      "task_dir": "nyygfx_20260514123000_rgb",
      "download": {
        "task_basename": "nyygfx_20260514123000_rgb",
        "download_url": "/api/download-zip/nyygfx_20260514123000_rgb",
        "download_ready": true
      }
    },
    "error": null
  },
  "msg": "处方生成已完成！"
}
```

### 11.4 进度字段说明

| 字段名 | 类型 | 说明 |
|---|---|---|
| `data.task_id` | string | 当前任务 ID |
| `data.progress` | number | 进度，0-100 |
| `data.status` | string | `running` / `success` / `error` |
| `data.message` | string | 当前任务说明 |
| `data.stages` | array | 四个阶段状态 |
| `data.logs` | array | 运行日志 |
| `data.result` | object/null | 成功后返回结果对象 |
| `data.error` | string/null | 失败时返回错误信息 |

### 11.5 前端最少读取字段

```text
data.status
data.progress
data.message
data.result.download.download_url
data.result.download.download_ready
```

### 11.6 状态判断规则

```text
running：任务执行中，继续轮询
success：任务成功，读取 download_url 下载
error：任务失败，读取 error 显示错误信息
```

推荐前端判断：

```javascript
if (data.status === "success" || data.progress >= 100) {
  const downloadUrl = data.result.download.download_url;
}

if (data.status === "error") {
  console.error(data.error);
}
```

---

## 12. 接口三：下载结果

### 12.1 接口

```http
GET /api/download-zip/{task_basename}
```

### 12.2 重要说明

不要自行拼接下载地址。

必须从进度接口读取：

```text
data.result.download.download_url
```

### 12.3 调用示例

```bash
curl -L "http://127.0.0.1:18256/api/download-zip/nyygfx_20260514123000_rgb" -o project_all.zip
```

### 12.4 返回格式

该接口返回 ZIP 文件流，不是 JSON。

---

## 13. 输出位置

默认输出根目录：

```text
resources/output/
```

每个任务会生成一个独立目录，格式类似：

```text
resources/output/nyygfx_20260514123000_rgb/
```

进度接口返回：

```json
{
  "result": {
    "output_dir": "resources/output/nyygfx_20260514123000_rgb",
    "task_dir": "nyygfx_20260514123000_rgb"
  }
}
```

说明：

- `output_dir`：服务器实际输出目录
- `task_dir`：任务目录名
- 下载接口使用 `task_dir`

---

## 14. 主要输出文件

任务目录下常见文件如下：

| 文件名 | 说明 |
|---|---|
| `fertilizer_rgb.tif` | 商品肥施肥量 GeoTIFF，单位 kg/ha |
| `rice_n_req_rgb.tif` | 氮需求量 GeoTIFF，单位 kg N/ha |
| `rice_prescription_nitrogen_rgb.tif` | 兼容旧客户端的氮处方文件 |
| `rice_prescription_rgb.tif` | 兼容旧客户端的处方文件 |
| `rice_fertilizer_rgb.tif` | 兼容旧客户端的肥料处方别名 |
| `level_rgb.tif` | 分级栅格，未跳过分级时生成 |
| `fertilizer_rgb_gq.tif` | 高清施肥处方图 |
| `agb_rgb.tif` / `agb_vis_rgb.png` | AGB 栅格与预览图 |
| `pnc_rgb.tif` / `pnc_vis_rgb.png` | PNC 栅格与预览图 |
| `nni_rgb.tif` / `nni_vis_rgb.png` | NNI 栅格与预览图 |
| `cluster_labels_rgb.tif` / `cluster_vis_rgb.png` | 聚类分区栅格与预览图 |
| `fertilizer_thematic_rgb.png` | 施肥专题图 |
| `metadata.json` | 元数据与统计结果 |
| `analysis_report_rgb.pdf` | PDF 分析报告 |
| `project_all_bundle.zip` | 全部成果压缩包 |

---

## 15. 按分组下载，可选

除完整 ZIP 外，也支持按成果类型下载：

```http
GET /api/download-pack/{group}/{task_basename}
```

常见 `group`：

| group | 说明 |
|---|---|
| `prescription_map_bundle` | 处方图相关文件 |
| `prescription_bundle` | 处方核心栅格 |
| `fertilizer_map` | 肥料处方图 |
| `agb` | AGB 专题 |
| `pnc` | PNC 专题 |
| `nni` | NNI 专题 |
| `cluster` | 聚类分区 |
| `thematic_all` | 全部专题图 |
| `meta_bundle` | 元数据和报告 |
| `project_all` | 全部成果 |

---

## 16. 统一返回格式

大多数接口成功格式：

```json
{
  "code": 200,
  "data": {},
  "msg": "ok"
}
```

异常格式：

```json
{
  "code": "PARAM_INVALID",
  "message": "错误信息"
}
```

常见错误码：

| 错误码 | 说明 |
|---|---|
| `PARAM_INVALID` | 参数错误 |
| `IMAGE_DATA_INVALID` | 影像数据错误 |
| `CROP_MASK_FAILED` | 作物掩膜失败 |
| `CALCULATION_FAILED` | 计算失败 |
| `INTERNAL_ERROR` | 服务内部异常 |
| `NOT_FOUND` | 任务或资源不存在 |

---

## 17. 第一次联调建议

第一次联调只传最小参数：

```bash
curl -X POST "http://127.0.0.1:18256/api/start-prescription" \
  -F "image=@E:/data/field_rgb.tif" \
  -F "Ns=100" \
  -F "DAT=30"
```

然后：

```bash
curl "http://127.0.0.1:18256/api/progress/{task_id}"
```

成功后下载：

```bash
curl -L "http://127.0.0.1:18256{download_url}" -o project_all.zip
```

---

## 18. 对接确认清单

请前后端或第三方调用方确认：

```text
1. 是否只接入 POST /api/start-prescription？
2. 上传方式是单个 RGB GeoTIFF，还是 Red/Green/Blue 三个单波段文件？
3. 是否需要上传田块边界 boundary_file？
4. actual_area_mu 是否由用户填写？单位是否确认是“亩”？
5. Ns、DAT 是否由用户填写？默认值是否使用 100 和 30？
6. classification_mode 前端是否开放 kmeans / quantile / equal？
7. 下载是否只使用 result.download.download_url？
8. 是否需要展示 fertilizer_plan、stats、bounds、专题图预览？
9. 部署后的 base_url 是什么？
10. 文件最大上传大小限制是多少？Nginx / FastAPI 是否都已配置？
```

---

## 19. 一句话版本

前端调用 `POST /api/start-prescription` 上传 `image` 或 `files`，拿到 `task_id` 后轮询 `GET /api/progress/{task_id}`。  
任务完成后，从 `data.result.download.download_url` 下载全部成果 ZIP。  
第一次联调只传 `image`、`Ns`、`DAT` 即可。

---

## 20. 部署提醒

如果使用 Docker 或服务器部署，请确保影像输入目录和输出目录正确挂载，例如：

```yaml
environment:
  SMART_HOST: 0.0.0.0
  SMART_PORT: 18256
volumes:
  - /data/mosaic_jobs:/data/mosaic_jobs:ro
  - ./resources/output:/app/resources/output
```

请确保宿主机 `/data/mosaic_jobs` 与容器内路径一致，并以只读方式挂载，避免处方服务修改原始影像。

---

## 21. 常见问题

### 21.1 上传后没有结果怎么办？

检查：

```text
1. 是否上传的是 .tif/.tiff
2. RGB 影像是否至少有 3 个波段
3. 三波段文件名是否包含 _Red / _Green / _Blue
4. 进度接口 data.status 是否为 error
5. data.error 中的错误信息
```

### 21.2 下载地址怎么取？

不要自己拼地址，直接读取：

```text
data.result.download.download_url
```

### 21.3 输出文件在哪？

服务器本地输出目录一般是：

```text
resources/output/nyygfx_xxx_rgb/
```

接口返回的 `result.output_dir` 就是实际目录。

### 21.4 GDAL_DATA 报错怎么办？

如果 Windows 环境看到类似：

```text
Could not detect GDAL data files. Set GDAL_DATA environment variable ...
```

请按实际 GDAL 安装路径设置：

```powershell
$env:GDAL_DATA="<你的GDAL_DATA路径>"
```

