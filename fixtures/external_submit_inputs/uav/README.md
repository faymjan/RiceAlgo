# UAV 多光谱施肥处方 — 测试输入文件说明

**接口**：`POST /api/start-prescription` (multipart/form-data)  
**算法 Key**：`uav_multispectral_fertilizer_prescription`  
**需要外部提供**：无人机多光谱 GeoTIFF

---

## 文件要求

| 字段 | 要求 |
| ---- | ---- |
| 文件格式 | GeoTIFF (.tif / .tiff) |
| 波段 | 5 波段：Blue / Green / Red / RedEdge / NIR（顺序不限，可通过 `band_mapping_json` 自定义） |
| 坐标系 | EPSG:4326（WGS84）或 EPSG:32650（UTM 50N） |
| 建议分辨率 | ≤ 5 cm（GSD）；>10 cm 分辨率时部分指数精度下降 |
| 建议覆盖面积 | 联调阶段建议 1–5 亩 |

## 表单字段

| 字段名 | 类型 | 示例值 | 说明 |
| ------ | ---- | ------ | ---- |
| `file` | 文件 | field_multispectral.tif | 多光谱 GeoTIFF |
| `index_type` | 字符串 | `NDRE` | 推荐 `NDRE`（RedEdge 敏感）或 `NDVI`（通用） |
| `zone_count` | 整数 | `4` | 分区数（建议 3–6） |
| `min_area_ha` | 浮点 | `0.1` | 最小分区面积（公顷） |

> **NDRE vs NDVI**：水稻拔节–孕穗期使用 NDRE 精度更高；NDVI 适用于无 RedEdge 波段的设备。

## curl 示例

```bash
curl -X POST \
  -H "X-API-Key: YOUR_API_KEY" \
  -F "file=@fixtures/external_submit_inputs/uav/uav_sample.tif" \
  -F "index_type=NDRE" \
  -F "zone_count=4" \
  -F "min_area_ha=0.1" \
  "http://YOUR_IP:18255/api/start-prescription"
```

## smoke 测试命令

```bash
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --uav-url http://127.0.0.1:18255 \
    --submit-uav \
    --input-dir fixtures/external_submit_inputs/uav \
    --wait-seconds 120
```

将样例文件命名为 `uav_sample.tif` 并放到本目录，smoke 脚本会自动找到并上传。

## 注意事项

- 多光谱影像文件通常较大，**不要提交到 Git**
- 如影像波段顺序不标准（非 B/G/R/RE/NIR），可通过 `band_mapping_json` 字段自定义映射
- 服务会根据植被指数分区，出现全黑/全白区域说明影像质量问题
- 下载链接通过 `GET /api/external/algorithm-results/{job_id}` 查询后获得
