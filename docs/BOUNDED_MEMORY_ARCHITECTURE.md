# Bounded-Memory Raster Architecture

> 状态日期：2026-08-28
> 适用仓库：canonical `rice-algorithms`
> 当前状态：`PRODUCTION_READY_RGB_M3M__SATELLITE_LEGACY_GUARDED`——RGB 与 M3M 已完成 bounded-memory 主链和用户授权真实大图验收；Satellite 的 NumPy 2.4.6 float32 legacy tie permutation blocker 仍在，保留 watchdog 保护的 legacy path。Phase 4 代码证据见 `BOUNDED_MEMORY_PHASE4_REPORT_20260826.md`，Phase 5 真实验收见 `BOUNDED_MEMORY_PHASE5_REAL_ACCEPTANCE_REPORT_20260826.md`。

## 1. 目标与不变量

本架构只改变工程执行方式，不改变农艺公式、阈值、波段定义、空间分辨率、nodata、USER_RANGE、单位、公开请求/响应结构或产物业务含义。

当前契约：

```text
PUBLIC_REQUEST_CONTRACT_CHANGED=NO
PUBLIC_RESPONSE_CONTRACT_CHANGED=NO
RESULT_SCHEMA_CHANGED=NO
ARTIFACT_SEMANTICS_CHANGED=NO
UNIT_CONTRACT_CHANGED=NO
HEAVY_TASK_DEFAULT_CONCURRENCY=1
```

`algorithm_runtime/bounded_raster.py` 是唯一共享内存执行层。三个服务不得再创建平行的 `memory_utils_v2`、`streaming_utils_new` 等副本。

## 2. 五算法现场 inventory

| 算法 | 入口与公开 API | 核心实现 | Raster I/O / 全局运算 | 模型依赖 | 内存类 | 下游 |
|---|---|---|---|---|---|---|
| cultivation | `cultivation_algorithm/web_app.py`; `POST /api/full-plan/pdf/save` | `generate_full_plan.py`、`report_pdf.py` | JSON/PDF，无重型 raster | 可选天气服务 | `LIGHT` | Rice Agent、Smart Rice canonical adapter |
| RGB | `rgb_fertilizer/web_app.py`; `POST /api/start-prescription` | `prescription_service.generate_prescription`、`processing.compute_rgb_chain` | RGB 全图、全图平滑、KMeans/quantile、多个全图输出 | sklearn KMeans；无 DL 模型 | `HEAVY_RASTER` | Rice Agent HTTP adapter、Smart Rice canonical adapter |
| UAV M3M | `uav_multispectral_fertilizer/web_app.py`; `POST /api/start-prescription` / path / multifiles | `prescription_service.generate_prescription`、`processing.py` | 多波段全图、指数、mask-aware smoothing、分级与产物 | sklearn MiniBatchKMeans（现存语义） | `HEAVY_RASTER` | Rice Agent HTTP adapter、Smart Rice canonical adapter |
| satellite | `satellite_fertilizer/web_app.py`; `POST /api/gen-rx-from-auto`、local upload | `rx_service.PrescriptionEngine`、`processing.generate_nfoa_prescription` | AOI clip 后仍整块 materialize，邻域平滑、全局统计、重投影目标数组 | 可选 SAM/torch 用于矢量提取路径 | `HEAVY_RASTER` | Rice Agent HTTP adapter、Smart Rice canonical adapter |
| phenology | `rice_phenology_algorithm/main.py`; `POST /api/predict` | 外部提供的 Java `RiceDeve` | 无 raster | Java 黑盒 | `EXTERNAL_OR_ISOLATED` | Rice Agent；Smart Rice 当前不消费 |

Cultivation 与 phenology 本轮未改，符合 `NO_UNNECESSARY_CHURN` 和外部黑盒边界。

## 3. Memory Execution Contract

共享 planner 根据以下参数推导窗口，不使用拍脑袋的固定 2048/4096：

- `SMART_RASTER_MEMORY_MIB`：共享 raster 工作预算，默认 2048 MiB；
- `SMART_RASTER_BASELINE_MIB`：模型/Python/GDAL 等不可用于 tile 的基线 RSS；
- `SMART_RASTER_TEMP_MIB`：单任务临时空间预算，默认是内存预算的 4 倍；
- `SMART_RASTER_TEMP_RESERVE_MIB`：任务启动后必须保留的宿主机可用空间，默认等于内存预算；
- `SMART_RASTER_TEMP_ROOT`：heavy task 的唯一工作区根；production 必须显式设置，且应是专用 SSD/NVMe volume，不能是 Docker writable overlay；
- 同时存活的输入 band 数与输入 dtype；
- compute/output 临时数组数及 dtype；
- halo；
- safety factor（默认 1.35）；
- GeoTIFF native block；若整行 strip 大于预算，则不强制错误对齐；
- minimum viable edge。

预算低于 64 MiB或扣除 baseline 后无法容纳最小窗口时，在分配 raster 数组前抛出：

```text
INSUFFICIENT_MEMORY_BUDGET
INSUFFICIENT_TEMP_STORAGE
```

### 建议目标（不是本次已完成的算法级实测上限）

| 内存类 | 建议单任务总 RSS 目标 | 默认并发 |
|---|---:|---:|
| LIGHT | <= 1 GiB | 由服务自行配置 |
| RGB | <= 6 GiB | 1 |
| M3M | <= 6 GiB | 1 |
| satellite | <= 4–6 GiB | 1 |
| phenology | 独立进程/服务；按 Java heap 配置 | 1 或独立池 |

这些数字只能在真实验收完成后升级为生产保证。目前只有共享 raster I/O 在 128 MiB 工作预算下完成 synthetic 验证。

## 4. 已实现的共享能力

- budget-derived window planning；
- native block alignment 与 striped raster 安全回退；
- `READ WINDOW + HALO -> VALID CENTER WRITE` 映射；
- 无 gap、无 overlap 的完整窗口覆盖；
- float64 合并精度的有限值 count/min/max/mean/std 流式统计；
- 多单波段合并的窗口读取/写入；
- 已有数组到 GeoTIFF 的窗口写入；
- 成功/异常均清理的 task-scoped temporary workspace；
- 临时目录创建前同时校验单任务预算和宿主机 free-space reserve；
- shell command 与 pickle-safe Python callable 两种子进程树 RSS 监督；超预算 terminate/kill、结构化结果、受控 96 MiB callable OOM 测试均证明父进程与下一任务存活；
- 正式 DJI GeoTIFF 的窗口校验；
- 默认不再把正式 DJI 农机执行栅格隐式压到 100 万像元；显式 `max_pixels` 仍仅用于已明确请求的缩放场景；
- RGB 重任务后台执行器默认 `SMART_HEAVY_CONCURRENCY=1`，仍保持进程隔离；
- M3M/Satellite 在 `SMART_ENV=production` 且无 Redis/RQ 时默认拒绝进程内线程回退，显式开发环境仍兼容原行为；
- RGB/M3M/Satellite 的 production runner 均调用同一 `run_callable_with_memory_watchdog`；读取 `SMART_RASTER_MEMORY_MIB` 和既有 RQ timeout，超限映射为 `MEMORY_BUDGET_EXCEEDED`，异常退出映射为 `HEAVY_JOB_TERMINATED`；
- Satellite 最终 WGS84 重投影直接写 raster band，最终均值复核按 window 扫描，preview 使用 band-to-band bounded export。

## 5. MEMORY_HOTSPOT_INVENTORY

| 文件/函数 | 算法 | 当前对象生命周期 | 风险 | 数学等价策略 | 状态 |
|---|---|---|---|---|---|
| `rgb_fertilizer/file_utils.py:auto_crop_rgb_by_valid_mask` | RGB | fixed ROI surface | 历史 auto 语义要求最大 100 万像元 ROI finder | 保留固定 cap；BBOX/SHP source 全程 windowed | RESOLVED_PHASE4_BOUNDED_CAP |
| `rgb_fertilizer/prescription_service.py:generate_prescription` | RGB | task memmaps + fixed tiles/previews | 无 input-sized ndarray live set | disk-backed intermediates；局部公式窗口化；7×7 halo；exact global passes | RESOLVED_PHASE4 |
| `rgb_fertilizer/prescription_service.py:_classify_prescription` | RGB | disk valid store + bounded sample + disk labels | exact legacy RandomState/KMeans/quantile | external exact sort + window digitize | RESOLVED_PHASE4 |
| `uav_multispectral_fertilizer/file_utils.py:crop_multi_band_by_field_boundary` | M3M | AOI window task memmaps | production 不再调用 full `rasterio.mask.mask` | AOI bounding window + per-window rasterized geometry mask | RESOLVED_PHASE4 |
| `uav_multispectral_fertilizer/prescription_service.py:generate_prescription` | M3M | disk bands/indices/masks/smoothed/zones | full grids 均为 task memmap | exact global resize/Gaussian/resize + streaming consumers | RESOLVED_PHASE4 |
| `uav_multispectral_fertilizer/prescription_service.py:_classify_prescription` | M3M | disk ordered values + bounded fit sample + disk labels | >200k sequence exact | preserved Generator/MiniBatch schedule | RESOLVED_PHASE4 |
| `satellite_fertilizer/rx_service.py:process_and_generate_prescription` | satellite | AOI mask output + red/re/nir/QA + index/masks + continuous/quantized/zone arrays | AOI 较大时仍随像元线性增长 | STAC/AOI-first 已存在；裁剪结果继续窗口化和两阶段统计 | BLOCKED |
| `satellite_fertilizer/processing.py:generate_nfoa_prescription` | satellite | 多个全图统计/排序/平滑/守恒修正数组 | 全局 mean/reference/rank 与邻域运算交织 | disk-backed passes；精确 global reductions；halo smoothing；守恒修正独立 pass | BLOCKED_BY_GLOBAL_ALGORITHM |
| `satellite_fertilizer/rx_service.py` final reprojection | satellite | source prescription；目标直接写 band；复核按 window | 已移除 `dst_matrix`、full destination values 与 full export readback | GDAL/rasterio band-to-band reproject，预算化 warp cache，窗口统计 | RESOLVED_PHASE2 |
| `satellite_fertilizer/vector_extraction.py` | satellite optional vector | all bands + SR stack + multiple masks + polygonize | 全图 vectorization 与 SAM tensor 峰值 | 独立进程；disk-backed raster；边界安全 polygon merge；模型单例 | BLOCKED |

明确 blocker：

```text
BOUNDED_MEMORY_BLOCKED_BY_GLOBAL_ALGORITHM=RGB NONE（Phase 4 production main path closed）
BOUNDED_MEMORY_BLOCKED_BY_GLOBAL_ALGORITHM=M3M NONE（Phase 4 production main path closed）
BOUNDED_MEMORY_BLOCKED_BY_GLOBAL_ALGORITHM=SATELLITE default-quicksort double-argsort 的 tie 顺序会改变 0.98 rank guard 业务分支，且当前没有经证明可精确复现 NumPy 全局 partition tie 次序的 bounded external sort；其余 NFOA 全图层也尚未迁移
```

### Legacy Compatibility Contract（Phase 3）

`LEGACY_BEHAVIOR_SOURCE=current production code + historical baseline 81ffc7cc1f6e1d283bd439ad2d84bddd638963f3`。LEVEL 1（request/response/schema/artifact/unit/API）必须完全不变；LEVEL 2（最终处方、zone、rate、area、raster 与业务统计）必须在既有 tolerance 内等价；只有历史实现未定义稳定跨版本行为且已证明不影响 LEVEL 2 时，LEVEL 3 才允许 deterministic formalization。

- RGB：`RGB_LEGACY_RANDOM_API=np.random legacy global RandomState singleton`；生产代码不设置 seed，状态来自调用进程现有 singleton；有效像元按 C-order/row-major 遍历；阈值 `>20000`，样本数 20000，无放回；KMeans 为 `random_state=0, n_init='auto', init='k-means++'`；中心升序后以相邻中点 `digitize` 映射。Phase 3 用 disk-backed int64 Fisher-Yates permutation 逐次调用同一 legacy `randint`，精确复制 `choice` 的 selected indices 与调用后 RNG state；>20k fixture 已同时验证 sampled feature、centroid 和最终 level map。该修复只关闭 sampling permutation RAM，不代表 RGB full main path 已 bounded。
- RGB 0.5 m：当前与 historical production path 都在原像元更细时执行同一 bilinear 物理抽稀，API 无新增开关；本轮冻结为 `RGB_0_5M_PREPROCESSING_CONTRACT=PRESERVED_EXISTING_BEHAVIOR`，未取消、扩大或改变 transform/bounds/resampling。
- M3M：大图 schedule 固定为 `(H//4,W//4)`、stage 1 `resize(order=0, anti_aliasing=False, preserve_range=True)`、mask 同规则后 `>0.5`、`small_sigma=max(0.5,sigma/4)`、SciPy Gaussian 默认 `mode='reflect', truncate=4.0`、stage 2 `resize(order=1, anti_aliasing=False, preserve_range=True)`、mask 外 NaN、最终 float32。MiniBatch 固定为 row-major finite values、超过 200000 时 `default_rng(0).choice(..., replace=False)`、`random_state=42, batch_size=10000, n_init='auto', max_iter=100`。1001×1003 Gaussian fixture 与 >200k MiniBatch fixture 已精确通过；disk-backed global grid 尚未完成。
- Satellite：legacy 是当前 NumPy 默认 `np.argsort(np.argsort(x))`，即本环境 `kind='quicksort'` 的非稳定 tie 次序。专门 fixture 得到 legacy rank corr `0.9794117647058824`，而 `(value, source_flat_index)` 得到 `0.9911764705882352`，跨越 0.98 guard，分别选择 revert/keep 两个不同 prescription array。因此 tie 会影响业务结果，不允许 stable formalization，`SATELLITE_TIE_COMPATIBILITY_BLOCKED=YES`。

## 6. WHOLE_RASTER_MATERIALIZATION_AUDIT

### A. REMOVED

- RGB/M3M/satellite 分波段合并时的 `src.read(1) -> dst.write(full band)`；
- 三套 DJI 输出校验时的 `dataset.read(1)`；
- 三套 DJI 重投影时与源数组并存的完整 `destination` 矩阵，改为 GDAL band-to-band 流式写入；
- Satellite 最终导出守恒检查的 full destination boolean/value copy 与 full-file readback；
- 正式 DJI 输出默认 100 万像元隐式降采样；
- RGB 默认按 CPU 自动创建 2–4 个重任务进程。

### B. ALLOWED_SMALL_DATA_ONLY

- preview、PNG、PDF、debug/diagnosis 路径中的已明确像素上限可继续整图读取；这些不是正式执行 raster。

### C. REQUIRED_BY_GLOBAL_ALGORITHM_AND_DISK_BACKED

- RGB 与 M3M 的 source、feature/index、mask、label、prescription 与 resized grid 已形成 task-scoped production disk-backed 实现；全局统计使用 exact external/two-pass reductions。

### D. REMAINING_BLOCKER

- Satellite legacy rank/NFOA 主内核、satellite vector extraction 和其余全图层。

因此 `WINDOWED_RASTER_EXECUTION` 与完整主路径 gate 对 RGB/M3M 为 PASS；Satellite 仍为 FAIL。Phase 4 三档 synthetic 受控于 1 GiB hard cap，但不替代真实数据性能验收。

## 7. Lightweight benchmark

命令：

```powershell
python scripts/benchmark_bounded_raster.py --sizes 512,1536,3072,4608 --report docs/bounded_memory_benchmark_20260826.json
```

128 MiB window budget、4 band synthetic GeoTIFF：

| 尺寸 | baseline peak delta | bounded peak delta | wall ratio | SHA256 等价 |
|---:|---:|---:|---:|---|
| 512² | 20.81 MiB | 20.57 MiB | 0.901 | PASS |
| 1536² | 84.59 MiB | 56.80 MiB | 1.368 | PASS |
| 3072² | 256.52 MiB | 94.80 MiB | 1.065 | PASS |
| 4608² | 477.12 MiB | 93.88 MiB | 0.952 | PASS |

较大两组 bounded peak delta 差 0.92 MiB，低于 19.2 MiB 平台门槛，显示 I/O working set 已平台化。最大样例 wall ratio 为 0.952，低于 1.20 性能门槛；1536² 的单点比值为 1.368，属于短任务启动与压缩噪声，未用它掩盖最大样例 gate。结果文件逐窗口 SHA256 全部一致。范围严格标记为：`raster_io_foundation_only_not_full_algorithm`。

## 7.1 Historical BEFORE vs current E2E gate

历史源以 detached worktree `81ffc7cc1f6e1d283bd439ad2d84bddd638963f3` 运行；当前源保持 feature branch，不 checkout、不污染。输入为本轮生成的 256×256 synthetic georeferenced raster，不是用户真实资产。比较使用正式农机 raster 的 dimensions/CRS/transform/nodata/dtype/band count 和逐 window 像元；tolerance 保持 `atol=rtol=1e-6`。

| 路径 | BEFORE wall / RSS | current wall / RSS | 像元比较 | 最大误差 | 结果 |
|---|---:|---:|---:|---:|---|
| RGB KMeans 小样例（harness 外部固定 legacy RNG seed=20260826；未触发 >20k sampling branch） | 8.117 s / 350.254 MiB | 4.637 s / 348.316 MiB | 3,640 | 0 | PASS |
| RGB exact quantile/equal | 3.541 s / 300.039 MiB | 3.234 s / 284.941 MiB | 3,640 | 0 | PASS |
| M3M MiniBatchKMeans + existing approximate Gaussian | 2.979 s / 257.305 MiB | 2.388 s / 271.840 MiB | 143 | 0 | PASS |
| Satellite reference/rank/smoothing/conservation/quantization + final export（Phase 2 旧测量，已 superseded） | 10.643 s / 4209.816 MiB | 10.792 s / 4209.859 MiB | 64,625 | 0；SHA256 相同 | `SUPERSEDED_MEASUREMENT` |

这把三个小型 E2E `RESULT_EQUIVALENCE` 从 NA 提升为 PASS，但 RGB 的 >20k legacy random sampling 分支没有被该小样例覆盖，也不能单独反推主链 bounded。Phase 5 以相同 256×256 UTM fixture identity（WGS84 输出仍为 275×235=64,625 像元）重新测量：fresh isolated production worker/process tree peak RSS 为 241.734 MiB、USS 171.625 MiB、Windows private commit 1728.668 MiB，parent runner peak RSS 75.383 MiB；无 descendant、无 torch/SAM/model load。Phase 2 没有保留可执行 harness 或 metric-scope 记录，4209.859 MiB 在当前源及 Phase 2 源的分量对照中均不能复现，因此旧值为 `SUPERSEDED_MEASUREMENT`，不得用于 sizing。

## 8. 真实资产 metadata 与验收命令

只读 metadata 候选：

```text
RGB_REAL_CANDIDATE=E:\A-PL\RemoteTIFF\20230802 RGB_transparent_mosaic_group1.tif
size=927360174 width=26552 height=27462 bands=4 dtype=uint8 nodata=None block=1x26552 CRS=EPSG:32650

M3M_REAL_CANDIDATE=E:\A-PL\RemoteTIFF\real_multi_band.tif
size=963404807 width=4037 height=11931 bands=5 dtype=float32 nodata=-10000 block=1x4037 CRS=EPSG:32651
```

Phase 5 已在用户授权下通过现有隔离 runner 运行两项真实验收；原始 TIFF 保持只读且原位：

| 算法 | 输入 | peak RSS | temp peak | wall | 产物/地理参考 | 结果证据 |
|---|---|---:|---:|---:|---|---|
| RGB | 927,360,174 B；26,552×27,462×4 uint8 | 3043.016 MiB | 70.250 MiB | 77.487 s | 55/55 artifacts valid；DJI 1054×896 EPSG:4326 | fertilizer 与 nitrogen core raster SHA256 均精确匹配历史同输入基线 |
| M3M | 963,404,807 B；4,037×11,931×5 float32 | 3467.238 MiB | 1108.645 MiB | 17.779 s | 17/17 artifacts valid；DJI 86×211 EPSG:4326 | `NA_NO_HISTORICAL_SAME_INPUT_BASELINE`；Phase 4 synthetic equivalence 继续有效 |

两项均在 6144 MiB hard cap 下正常退出，temp workspace 在成功后清理。M3M band mapping 由生成脚本冻结为 `R,G,B,RE,NIR`；legacy physical thinning 后工作网格为 904×370、有效像元 166,577，因此这份真实资产没有触发 >1000 resize–Gaussian–resize 或 >200,000 sampling 分支；这些分支只由 Phase 4 大 fixture 证明，不能冒充真实资产覆盖。

以下为 repo-local ignored workspace 的复跑命令：

```powershell
cd E:\A-PL\rice-algorithms

$env:SMART_RASTER_MEMORY_MIB='6144'
$env:SMART_RASTER_BASELINE_MIB='512'
$env:SMART_RASTER_TEMP_MIB='8192'
$env:SMART_RASTER_TEMP_RESERVE_MIB='8192'
$env:SMART_HEAVY_CONCURRENCY='1'
python scripts\real_data_acceptance.py rgb `
  --input 'E:\A-PL\RemoteTIFF\20230802 RGB_transparent_mosaic_group1.tif' `
  --params-json 'fixtures\algorithm_golden_cases\rgb_fertilization\valid_request.json' `
  --output-root '.runtime\acceptance\phase5\20260826\rgb' `
  --memory-limit-mib 6144 `
  --report '.runtime\acceptance\phase5\20260826\reports\RGB_REAL_ACCEPTANCE.txt'

python scripts\real_data_acceptance.py m3m `
  --input 'E:\A-PL\RemoteTIFF\real_multi_band.tif' `
  --params-json '.runtime\acceptance\phase5\20260826\m3m\M3M_PARAMS.json' `
  --output-root '.runtime\acceptance\phase5\20260826\m3m' `
  --memory-limit-mib 6144 `
  --report '.runtime\acceptance\phase5\20260826\reports\M3M_REAL_ACCEPTANCE.txt'
```

Satellite local upload 可用同一工具的 `satellite` 子命令，并提供 `band_mapping_json` 或 `band_mapping` 参数 JSON。若有旧 baseline raster，增加 `--baseline-raster <path>`；比较会窗口化校验尺寸、CRS、transform、nodata、dtype、band count 和像元 tolerance。

监控器采集 `WALL_TIME`、worker/parent/进程树 `PEAK_RSS`、USS、Windows private commit、descendant identity、temp peak/cleanup、可用时 `PEAK_VRAM`、`PROCESS_EXIT`、完整 artifact set validity 与可选 `RESULT_EQUIVALENCE`。算法在隔离子进程运行，失败不会杀死监控器。

```text
REAL_LARGE_RGB_RUN=PASS
REAL_LARGE_M3M_RUN=PASS
REAL_LARGE_DATA_ACCEPTANCE=PASS_RGB_M3M
FULL_PRODUCTION_PERFORMANCE_VALIDATED=PARTIAL_RGB_M3M_SINGLE_RUN__NO_STRICT_RUNTIME_BASELINE
```

## 9. Temp、并发与部署

- Phase 5 acceptance 的参数、报告、输出和 task temp 必须位于 repo-local、gitignored `.runtime/acceptance/`；生产服务临时目录继续使用其批准的 `TMP_ROOT`；
- 共享 `TemporaryRasterWorkspace` 在创建前执行 `SMART_RASTER_TEMP_MIB`/free-space reserve 准入，在正常退出、异常和受监督 child 终止后均清理；
- 正式部署应使用 RQ/独立 worker；M3M/satellite 在 production 默认无 Redis fail-closed，不再静默回退进程内线程；
- `SMART_HEAVY_CONCURRENCY=1`；一个 worker 同时只跑一个 heavy raster task；
- 容器 memory limit 应大于“算法目标 RSS + 25% 安全余量”；temp disk 应按输入解压体积和 2–4 份 disk-backed 中间层预留；
- 建议显式限制 GDAL cache 到单任务预算的一小部分（benchmark 使用不超过 32 MiB）；
- 通用 callable child watchdog 已接入 RGB、M3M 与 Satellite production runner；受控超预算进程终止后 parent/next-job 存活，watchdog workspace 自动清理。M3M/Satellite 仍保留 production 无 Redis/RQ fail-closed，development 行为不变。现有公开 schema 未新增字段，内部 reason 通过原 error message/envelope 传递。因此 production runner 层 `OOM_CONTAINMENT=PASS`；这不能掩盖算法本身尚未 bounded 的事实。

### Phase 5 sizing（由真实验收修正）

| 等级 | 建议 | 适用 |
|---|---|---|
| MINIMUM_LOW_CONCURRENCY | 8 GiB RAM，>=8 CPU，>=32 GiB 可用 SSD/NVMe，heavy concurrency=1，单独算法节点 | 单个真实 heavy job；至少保留约 2 GiB host RAM，不与 JVM/DB/GeoServer 重度共置 |
| RECOMMENDED_STANDARD | 16 GiB RAM，>=8–12 CPU，>=100 GiB NVMe，heavy concurrency=1 | 单任务长期稳定且不依赖 swap；保留 >=4 GiB host RAM，并覆盖 24 GiB temp admission budget + 8 GiB reserve 的空间门槛 |
| HIGHER_CONCURRENCY | 32 GiB RAM，>=16 CPU，>=200 GiB NVMe，heavy concurrency=2 + per-task admission control | 提升并发；不是单任务最低需求。两个最坏实测 RSS 之和约 6.77 GiB，仍须为 API/JVM/DB/缓存留足空间 |

RAM sizing 使用实测 RSS/USS，不把 Windows private/VMS 当作 resident RAM；容器/worker hard limit 建议保持每任务 6 GiB。若 Smart Rice JVM、PostgreSQL、Redis、MinIO、GeoServer 同机，仍保留 25–35% host RAM，16 GiB 是更合理的起点。

## 10. 自动化验证

各服务按仓库既有方式独立运行 pytest，避免同名测试模块的 collection collision。Phase 5 最终结果：algorithm runtime `148 passed, 20 skipped`；RGB `87 passed, 8 skipped`；M3M `171 passed, 1 skipped`；Satellite `285 passed`；cultivation `170 passed`；phenology `12 passed, 1 skipped`；根级 `3 passed`；scripts `21 passed`；delivery manifest 五算法 PASS；controlled child OOM regression `2 passed`；RGB/M3M/Satellite production OOM wiring 各 `1 passed`。compile、JSON、whitespace、path/reference、gitignore、secret/data 和 staged-file 审计均 PASS。

cultivation 首次运行继承了失效的本机代理 `127.0.0.1:7688`，导致一个 Open-Meteo live request 失败；清除代理变量并启用仓库已有的 local development task store 后，完整 `170 passed`。没有修改 cultivation。仓库既有条件 skip 保持原规则，没有删除测试、skip 新失败或放宽 tolerance。

## 11. 后续完成门槛

RGB 与 M3M 已达到代码和真实验收门槛。剩余 blocker 仅属于 Satellite：在 bounded RAM 下必须逐索引精确复现安装版 NumPy legacy indirect quicksort 的 equal-value permutation，才可替换 legacy rank path。未经用户明确批准，不得改 tie semantic 或 0.98 guard。当前安全策略继续是 legacy path + 6 GiB watchdog + fail-closed + heavy concurrency 1。

完整性能结论仍需同输入、同参数、同机器、旧代码 baseline；当前真实 wall time 只能作为容量/timeout 证据，不能宣称优化后更快。
