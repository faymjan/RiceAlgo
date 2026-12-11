# RGB 施肥处方 — 测试输入文件说明

**接口**：`POST /api/start-prescription` (multipart/form-data)  
**算法 Key**：`rgb_fertilizer_prescription`  
**需要外部提供**：RGB 正射影像 GeoTIFF

---

## 文件要求

| 字段 | 要求 |
| ---- | ---- |
| 文件格式 | GeoTIFF (.tif / .tiff) |
| 波段 | RGB 三波段（Red / Green / Blue） |
| 坐标系 | EPSG:4326（WGS84）或 EPSG:32650（UTM 50N） |
| 建议分辨率 | ≤ 10 cm（GSD），过大文件会显著增加处理时间 |
| 建议覆盖面积 | 联调阶段建议 1–5 亩（面积过小可能导致分区数不足） |

## 表单字段

| 字段名 | 类型 | 示例值 | 说明 |
| ------ | ---- | ------ | ---- |
| `file` | 文件 | field_rgb.tif | RGB 正射影像 GeoTIFF |
| `mode` | 字符串 | `single_upload` | 固定值 |
| `zone_count` | 整数 | `4` | 分区数（建议 3–6） |
| `min_area_ha` | 浮点 | `0.1` | 最小分区面积（公顷） |

## curl 示例

```bash
curl -X POST \
  -H "X-API-Key: YOUR_API_KEY" \
  -F "file=@fixtures/external_submit_inputs/rgb/rgb_sample.tif" \
  -F "mode=single_upload" \
  -F "zone_count=4" \
  -F "min_area_ha=0.1" \
  "http://YOUR_IP:18256/api/start-prescription"
```

## smoke 测试命令

```bash
python scripts/smoke_external_algorithm_api.py \
    --base-url http://127.0.0.1:33456 \
    --api-key "$RICE_EXTERNAL_API_KEY" \
    --rgb-url http://127.0.0.1:18256 \
    --submit-rgb \
    --input-dir fixtures/external_submit_inputs/rgb \
    --wait-seconds 120
```

将样例文件命名为 `rgb_sample.tif` 并放到本目录，smoke 脚本会自动找到并上传。

## 注意事项

- RGB 影像文件通常较大（数十 MB 至几百 MB），**不要提交到 Git**
- 联调时请使用真实田块影像，避免使用合成图像
- 服务会根据 NDVI 分区；云/阴影较多的影像会导致结果质量下降
- 下载链接通过 `GET /api/external/algorithm-results/{job_id}` 查询后获得
