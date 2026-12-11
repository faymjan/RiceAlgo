# 卫星遥感施肥黄金样例

正式业务键 `satellite_fertilizer_prescription`。智能体生产约定为自动 STAC `/api/gen-rx-from-auto`；本轮可重复离线验收用 multipart `/api/gen-rx-from-upload`。稳定唯一真实源文件引用 `satellite_fertilizer/resources/outputs/e2e_3e30acc0/algorithm_input_source_clip.tif`，SHA-256 `47f1890cde2bb2f3377fca6910582dae7833beeec418798c17c1ffec6dfa3e68`，Sentinel-2 六波段 blue/green/red/rededge/nir/scl，99×124，EPSG:32650，边界 `[582140,3764160,584120,3766640]`。历史 STAC 报告在 `satellite_fertilizer/resources/tmp/real_stac_e2e_report.json`；外部文件存储/LFS 本轮未迁移。
