# 水稻多光谱追肥处方服务接口对接文档

## 1. 服务地址

生产环境访问地址：

```text
https://remote.fert.rice.vin
```

Swagger 文档地址：

```text
https://remote.fert.rice.vin/docs
```

服务端口不对外暴露，外部系统只通过域名访问。

### 本地启动与上传容量

现有本地启动方式保持不变：

```powershell
cd E:\A-PL\rice-algorithms\uav_multispectral_fertilizer
python -m uvicorn web_app:app --host 127.0.0.1 --port 18255
```

UAV 服务的单次 HTTP request body 安全上限默认为 2 GiB（`2147483648` bytes），也可由部署环境按请求覆盖：

```text
MAX_UPLOAD_BYTES=2147483648
```

该上限统计整个 multipart 请求的累计传输字节，而不是单个 TIFF。`/api/start-prescription-multifiles` 仍接收 R/G/RE/NIR 四个单波段文件；文件按 1 MiB chunk 流式落盘后，由原有 `merge_single_bands_to_multiband(...)` 合并并进入处方任务。仓库中的 `.env.example` 只作为非私密部署模板，手动 uvicorn 启动不依赖它即可获得 2 GiB 默认值。

`file_utils.py` 中的 10 MiB 输出 GeoTIFF 体积控制属于结果栅格/浏览器交付安全限制，与输入上传容量无关，本次未修改。

---

## 2. 标准调用流程

第三方系统只需要按以下流程调用：

1. 调用 `POST /api/start-prescription` 上传影像并创建任务，获得 `task_id`。
2. 轮询 `GET /api/progress/{task_id}` 查询任务状态。
3. 当 `status=finished` 时，从返回结果中读取：
   - `result.download.download_url` 下载 ZIP 结果包；
   - 或读取单个产物 URL，例如处方图 TIF、叠加图 PNG。
4. 调用 `GET /api/health` 做服务健康检查。

---

## 3. 核心接口列表

| 方法 | 路径 | 用途 | 是否必须对接 |
|---|---|---|---|
| `POST` | `/api/start-prescription` | 上传影像并启动处方生成任务 | 是 |
| `GET` | `/api/progress/{task_id}` | 查询任务进度和结果 | 是 |
| `GET` | `/api/download-zip/{task_path}` | 下载任务 ZIP 结果包 | 建议通过 `download_url` 使用 |
| `GET` | `/api/health` | 健康检查 | 是 |
| `POST` | `/api/start-prescription-path` | 服务端路径模式，使用服务器已有文件 | 内部/可选 |
| `POST` | `/api/start-prescription-multifiles` | 多个单波段文件按文件名识别上传 | 兼容/可选 |
| `POST` | `/api/prescription-preview` | 预览施肥范围 | 可选 |

> 注意：下载接口不要手动拼旧版的 `task_basename`。现在输出目录可能是嵌套路径，应直接使用 `GET /api/progress/{task_id}` 返回的 `result.download.download_url`。

---

# 4. 启动任务接口

## 4.1 上传模式：`POST /api/start-prescription`

### 请求类型

```http
Content-Type: multipart/form-data
```

### 必填参数

上传方式二选一。

### 方式 A：上传一个多波段 GeoTIFF

| 参数名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `image` | file | 是 | 多波段 GeoTIFF 文件，建议包含 R/G/B/RE/NIR 或至少 R/G/RE/NIR |

### 方式 B：上传多个单波段 GeoTIFF

当不传 `image` 时，必须至少传以下 4 个单波段：

| 参数名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `image_r` | file | 是 | 红光波段 R |
| `image_g` | file | 是 | 绿光波段 G |
| `image_re` | file | 是 | 红边波段 RE |
| `image_nir` | file | 是 | 近红外波段 NIR |
| `image_b` | file | 否 | 蓝光波段 B，可选 |

---

## 4.2 业务参数

| 参数名 | 类型 | 必填 | 默认值 | 单位/格式 | 说明 |
|---|---|---:|---|---|---|
| `fertilizer_type` | string | 否 | `urea` | - | 肥料类型 |
| `nitrogen_percent` | string/number | 条件必填 | 空 | 百分数，例如 `46` | 自定义肥料含氮率。`fertilizer_type=custom` 时必须传 |
| `Ns` | number | 否 | `100.0` | kg/ha | 标准纯氮量基准参数 |
| `DAT` | int | 否 | `30` | 天 | 移栽后天数 |
| `levels` | int | 否 | `3` | - | 处方分级数量 |
| `classification_mode` | string | 否 | `kmeans` | `kmeans/quantile/equal` | 分级算法 |
| `level_rates` | string | 否 | 空 | 逗号分隔，如 `120,160,200` | 手动指定每一级施肥量 |
| `level_ranges` | string | 否 | 空 | 分号分隔，如 `0-100;100-150;150-200` | 手动指定分级区间 |
| `global_min` | string/number | 否 | 空 | kg肥料/ha | 最终施肥量下限 |
| `global_max` | string/number | 否 | 空 | kg肥料/ha | 最终施肥量上限 |
| `band_order` | string | 否 | `AUTO` | 如 `R,G,B,RE,NIR` | 多波段文件的波段顺序 |
| `generate_level_raster` | int | 否 | `0` | `0/1` | 是否生成分级栅格扩展产物 |
| `skip_classification` | int | 否 | `0` | `0/1` | 是否跳过分级 |

---

## 4.3 肥料类型说明

| `fertilizer_type` | 说明 | 默认含氮率 |
|---|---|---:|
| `urea` | 尿素 | 46% |
| `ammonium_sulfate` | 硫酸铵 | 21% |
| `mono_ammonium_phosphate` | 磷酸一铵 | 11% |
| `custom` | 自定义肥料 | 必须传 `nitrogen_percent` |

---

## 4.4 参数对应关系

| 前端/第三方字段 | API 字段 | 程序内部含义 | 备注 |
|---|---|---|---|
| 多波段影像 | `image` | `multi_band_path` | 主推荐方式 |
| 红光波段 | `image_r` | `R` | 单波段模式使用 |
| 绿光波段 | `image_g` | `G` | 单波段模式使用 |
| 蓝光波段 | `image_b` | `B` | 可选 |
| 红边波段 | `image_re` | `RE` | 单波段模式必填 |
| 近红外波段 | `image_nir` | `NIR` | 单波段模式必填 |
| 标准纯氮量 | `Ns` | `Ns` | kg/ha |
| 移栽后天数 | `DAT` | `DAT` | 天 |
| 肥料类型 | `fertilizer_type` | `fertilizer_type` | 默认尿素 |
| 肥料含氮率 | `nitrogen_percent` | `nitrogen_percent` | `custom` 时必填 |
| 分级数量 | `levels` | `levels` | 默认 3 |
| 分级算法 | `classification_mode` | `classification_mode` | 默认 kmeans |
| 手动每级施肥量 | `level_rates` | `level_rates` | 长度应等于 `levels` |
| 手动分级区间 | `level_ranges` | `level_ranges` | 可选 |
| 全局下限 | `global_min` | `global_min` | kg肥料/ha |
| 全局上限 | `global_max` | `global_max` | kg肥料/ha |
| 波段顺序 | `band_order` | `band_order` | 默认 AUTO |

---

## 4.5 请求示例：上传多波段影像

```bash
curl -X POST "https://remote.fert.rice.vin/api/start-prescription" \
  -F "image=@/path/to/multi_band_image.tif" \
  -F "fertilizer_type=urea" \
  -F "Ns=100" \
  -F "DAT=30" \
  -F "levels=3" \
  -F "classification_mode=kmeans" \
  -F "band_order=AUTO"
```

成功响应：

```json
{
  "code": 200,
  "data": {
    "task_id": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
  },
  "msg": "任务已创建，正在后台分析影像..."
}
```

---

## 4.6 请求示例：上传单波段影像

```bash
curl -X POST "https://remote.fert.rice.vin/api/start-prescription" \
  -F "image_r=@/path/to/red.tif" \
  -F "image_g=@/path/to/green.tif" \
  -F "image_re=@/path/to/rededge.tif" \
  -F "image_nir=@/path/to/nir.tif" \
  -F "image_b=@/path/to/blue.tif" \
  -F "fertilizer_type=urea" \
  -F "Ns=100" \
  -F "DAT=30" \
  -F "levels=3"
```

其中 `image_b` 可不传。

---

# 5. 查询进度和结果

## 5.1 接口

```http
GET /api/progress/{task_id}
```

示例：

```bash
curl "https://remote.fert.rice.vin/api/progress/xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
```

如需查看完整扩展字段：

```bash
curl "https://remote.fert.rice.vin/api/progress/xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx?include_extensions=1"
```

---

## 5.2 运行中响应

```json
{
  "code": 200,
  "data": {
    "task_id": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    "status": "running",
    "pct": 45,
    "msg": "长势反演与指数计算中...",
    "elapsed_seconds": 12.5,
    "stages": [],
    "logs": [],
    "result": null
  },
  "msg": "长势反演与指数计算中..."
}
```

---

## 5.3 完成响应

任务完成时：

```json
{
  "code": 200,
  "data": {
    "task_id": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    "status": "finished",
    "pct": 100,
    "msg": "✅ 处方生成已完成！",
    "result": {
      "rice_fertilizer_prescription_tif_url": "/_out/task_xxx/20260514_xxx/rice_fertilizer_prescription.tif",
      "fertilizer_overlay_png_url": "/_out/task_xxx/20260514_xxx/fertilizer_overlay.png",
      "rice_n_requirement_tif_url": "/_out/task_xxx/20260514_xxx/rice_n_requirement.tif",
      "fertilizer_plan": {},
      "stats": {},
      "metadata": {
        "output_dir_name": "20260514_xxx",
        "output_dir_rel": "task_xxx/20260514_xxx",
        "metadata_json_url": "/_out/task_xxx/20260514_xxx/metadata.json"
      },
      "download": {
        "task_basename": "20260514_xxx",
        "task_path": "task_xxx/20260514_xxx",
        "download_url": "/api/download-zip/task_xxx/20260514_xxx"
      }
    }
  },
  "msg": "✅ 处方生成已完成！"
}
```

---

## 5.4 状态字段说明

| 字段 | 说明 |
|---|---|
| `status=running` | 任务运行中 |
| `status=finished` | 任务已完成 |
| `status=error` | 任务失败 |
| `pct` | 进度百分比 |
| `msg` | 当前状态说明 |
| `logs` | 阶段日志 |
| `result` | 完成后才有结果 |

---

# 6. 输出在哪里

## 6.1 容器内输出目录

当前 Docker 环境中，输出根目录为：

```text
/app/resources/outputs
```

## 6.2 服务器宿主机输出目录

如果 Docker Compose 挂载的是：

```yaml
./resources:/app/resources
```

则宿主机对应目录为：

```text
/opt/rice_remote_fertilizer/resources/outputs
```

实际每个任务会生成独立目录，例如：

```text
/opt/rice_remote_fertilizer/resources/outputs/task_<task_id>/<timestamp_dir>/
```

或上传模式下：

```text
/opt/rice_remote_fertilizer/resources/outputs/<timestamp_dir>/
```

最终以 `GET /api/progress/{task_id}` 返回的：

```json
result.metadata.output_dir_rel
```

为准。

---

## 6.3 对外下载地址

单个产物通过 `/_out/` 访问，例如：

```text
https://remote.fert.rice.vin/_out/task_xxx/20260514_xxx/fertilizer_overlay.png
```

ZIP 结果包通过：

```text
https://remote.fert.rice.vin/api/download-zip/task_xxx/20260514_xxx
```

第三方系统不要自己拼目录，直接读取：

```json
result.download.download_url
```

---

# 7. 核心输出产物

任务完成后，`result` 中主要关注以下字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `result.rice_fertilizer_prescription_tif_url` | string | 施肥处方 GeoTIFF 下载 URL |
| `result.fertilizer_overlay_png_url` | string | 前端预览叠加图 PNG |
| `result.rice_n_requirement_tif_url` | string | 氮需求量 GeoTIFF，可选 |
| `result.fertilizer_plan` | object | 施肥方案/分级信息 |
| `result.stats` | object | 统计信息 |
| `result.metadata.output_dir_rel` | string | 输出目录相对路径 |
| `result.metadata.metadata_json_url` | string | 元数据 JSON |
| `result.download.download_url` | string | ZIP 总包下载 URL |

建议第三方系统最少保存：

```json
{
  "task_id": "...",
  "status": "finished",
  "prescription_tif_url": "result.rice_fertilizer_prescription_tif_url",
  "overlay_png_url": "result.fertilizer_overlay_png_url",
  "zip_url": "result.download.download_url",
  "output_dir_rel": "result.metadata.output_dir_rel"
}
```

---

# 8. 下载 ZIP

不要手动拼接下载路径，应从进度接口读取：

```json
result.download.download_url
```

然后请求：

```bash
curl -L "https://remote.fert.rice.vin/api/download-zip/task_xxx/20260514_xxx" \
  -o result.zip
```

ZIP 中通常包含：

| 文件类型 | 说明 |
|---|---|
| `.tif` / `.tiff` | GeoTIFF 结果 |
| `.tfw` | World File |
| `.prj` | 坐标系文件 |
| `.png` | 预览图/专题图 |
| `metadata.json` | 元数据 |
| `.csv` / `.txt` | 统计或辅助文件 |
| `.pdf` | 分析报告，如已生成 |

---

# 9. 错误响应格式

所有错误统一返回：

```json
{
  "code": "PARAM_INVALID",
  "message": "参数错误，请检查输入后重试。"
}
```

常见错误码：

| code | 说明 |
|---|---|
| `PARAM_INVALID` | 参数错误 |
| `FORBIDDEN` | 路径或资源不允许访问 |
| `NOT_FOUND` | 任务或文件不存在 |
| `PAYLOAD_TOO_LARGE` | 上传文件过大 |
| `INTERNAL_ERROR` | 服务内部错误 |

---

# 10. 健康检查

```bash
curl "https://remote.fert.rice.vin/api/health"
```

正常响应：

```json
{
  "code": 200,
  "data": {
    "ok": true
  },
  "msg": "服务正常"
}
```

---

# 11. 服务端路径模式，可选

该接口只适合服务端内部调用，不建议第三方公网系统直接使用。

## 接口

```http
POST /api/start-prescription-path
Content-Type: application/json
```

## 请求参数

| 参数 | 类型 | 必填 | 说明 |
|---|---|---:|---|
| `input_file_path` | string | 二选一 | 服务器上的多波段 TIFF 绝对路径 |
| `input_single_bands` | object | 二选一 | 单波段绝对路径字典 |
| `output_folder` | string | 否 | 输出根目录，必须是绝对路径，并且必须位于 `OUTPUT_BASE` 下 |

## 示例：多波段路径

```json
{
  "input_file_path": "/app/resources/input/demo.tif",
  "output_folder": "/app/resources/outputs"
}
```

## 示例：单波段路径

```json
{
  "input_single_bands": {
    "R": "/app/resources/input/red.tif",
    "G": "/app/resources/input/green.tif",
    "RE": "/app/resources/input/rededge.tif",
    "NIR": "/app/resources/input/nir.tif"
  },
  "output_folder": "/app/resources/outputs"
}
```

返回仍然是：

```json
{
  "code": 200,
  "data": {
    "task_id": "..."
  },
  "msg": "任务已创建，正在后台分析影像..."
}
```

后续仍然通过：

```http
GET /api/progress/{task_id}
```

查询结果。

---

# 12. 对接方注意事项

1. 推荐对接 `POST /api/start-prescription`，不要优先使用路径模式。
2. 上传文件建议使用 GeoTIFF。
3. 多波段文件建议传 `band_order=AUTO`；如果自动识别失败，再指定 `R,G,B,RE,NIR`。
4. `level_rates` 如果传，数量应与 `levels` 一致。
5. `fertilizer_type=custom` 时必须传 `nitrogen_percent`。
6. 下载地址以 `result.download.download_url` 为准，不要手动拼旧版目录。
7. 绝对路径字段如 `*_abs` 是服务端内部路径，第三方系统通常不要使用。
8. 外部访问统一使用 `https://remote.fert.rice.vin`，不要访问服务器端口。
