# Bounded-Memory Phase 5 Real Acceptance Report — 2026-08-26

## 1. Outcome

```text
RICE_ALGORITHMS_REAL_ACCEPTANCE_STATUS=PASS_RGB_M3M
RICE_ALGORITHMS_BOUNDED_MEMORY_OPTIMIZATION_STATUS=PRODUCTION_READY_RGB_M3M__SATELLITE_LEGACY_GUARDED
RGB_PRODUCTION_READY=YES
M3M_PRODUCTION_READY=YES
SATELLITE_CODE_READY=NO
```

The existing isolated production entrypoints completed both user-authorized real inputs below a 6144 MiB hard RSS cap. No public request, response, result, artifact, USER_RANGE, band mapping, STAC, or unit semantics changed. Cultivation, phenology, Rice Agent, Smart Rice, and the thesis repository were not modified.

## 2. Recovery and path governance

Recovery began on branch `codex/bounded-memory-raster-runtime-20260826` at `7d445e9bbb939217152d2f6e91411aa7d2d1b21f` with a clean worktree. The initially created sibling workspace was audited before migration: 590 files, 66 directories, 80,859,487 bytes, all created during this Phase 5 run and grouped under RGB, M3M, or Satellite measurement. No process held an open Phase 5 job and no unknown content was found.

All generated content was moved without rerunning RGB/M3M to the existing repo-local runtime convention:

```text
FINAL_ACCEPTANCE_WORK_ROOT=E:\A-PL\rice-algorithms\.runtime\acceptance\phase5\20260826
GITIGNORE_STATUS=PASS
OLD_EXTERNAL_WORKSPACE_REMOVED=YES
OLD_PATH_REFERENCES_REMAINING=0
```

The runtime workspace is ignored and is not part of the delivery commit. Original TIFFs remain read-only in `E:\A-PL\RemoteTIFF`.

## 3. RGB real acceptance

Input: `20230802 RGB_transparent_mosaic_group1.tif`, 927,360,174 bytes, 26,552×27,462×4 uint8, EPSG:32650.

| Measurement | Result |
|---|---:|
| process-tree peak RSS / USS | 3043.016 / 2986.168 MiB |
| Windows private commit | 4488.762 MiB (not RSS) |
| parent runner baseline / peak RSS | 73.992 / 74.762 MiB |
| worker Python baseline / after service import | 73.719 / 167.309 MiB |
| task temp peak | 70.250 MiB |
| wall time | 77.487 s |
| artifacts | 55/55 valid |
| temp cleanup / parent health | PASS / PASS |

The machine raster is 1054×896 float32, nodata -9999, EPSG:4326 with valid transform and bounds. The fertilizer raster SHA256 is `a5fd03c7...9248a486`; the nitrogen raster is `739416de...cfa483f`. Both exactly match the historical same-input core-raster hashes. Unit/rate semantics are `kg/mu` / fertilizer product. This real request used AUTO mode, so USER_RANGE is explicitly `NOT_EXERCISED_AUTO_MODE`; existing regression coverage remains authoritative.

## 4. M3M real acceptance

Input: `real_multi_band.tif`, 963,404,807 bytes, 4,037×11,931×5 float32, nodata -10000, EPSG:32651. Repository provenance in `tools/merge_bands.py` freezes this asset as `R,G,B,RE,NIR`.

| Measurement | Result |
|---|---:|
| process-tree peak RSS / USS | 3467.238 / 3397.578 MiB |
| Windows private commit | 3978.691 MiB (not RSS) |
| parent runner baseline / peak RSS | 73.977 / 74.809 MiB |
| worker Python baseline / after service import | 74.230 / 229.348 MiB |
| task temp peak | 1108.645 MiB |
| wall time | 17.779 s |
| artifacts | 17/17 valid |
| temp cleanup / parent health | PASS / PASS |

The machine raster is 86×211 float32, nodata -9999, EPSG:4326 with valid transform and bounds. Unit/rate semantics are `kg/mu` / fertilizer product. AUTO mode was used; USER_RANGE was not exercised.

Legacy physical thinning reduced the processing grid to 904×370 with 166,577 crop-valid pixels. Therefore the real asset correctly used the direct global Gaussian and full-population MiniBatch path; it did not exercise the >1000 resize–Gaussian–resize or >200,000 sampling branches. Those exact schedules remain covered by Phase 4 fixtures. There is no historical same-input M3M output baseline, so result equivalence is `NA_NO_HISTORICAL_SAME_INPUT_BASELINE`, not a fabricated PASS. Artifact, georeference, unit, mapping, and bounded execution gates pass independently.

## 5. Satellite memory reconciliation

The Phase 2 fixture identity was recovered from the existing Satellite contract formula: 256×256×3 uint16, EPSG:32650, 10 m pixels at UTM origin (500000, 3500000). Its WGS84 machine raster is again exactly 275×235 = 64,625 pixels, matching the Phase 2 comparison count.

Fresh isolated current-production measurement:

| Metric | MiB |
|---|---:|
| worker/process-tree peak RSS | 241.734 |
| process-tree peak USS | 171.625 |
| Windows private commit | 1728.668 |
| parent runner peak RSS | 75.383 |
| descendant summed RSS | 0.000 |

The worker loaded neither torch, `sam_runtime`, nor a SAM model; no child process or VRAM use was observed. Current component audit measured 20.328 MiB baseline, 203.504 MiB after geospatial import, 208.914 MiB NFOA peak, and 210.832 MiB after optional vector import. Against the Phase 2 source snapshot, the old eager optional-vector/torch import reached 415.543 MiB RSS and 1905.844 MiB private commit—still nowhere near 4209.859 MiB.

The Phase 2 executable harness and metric-scope record were not committed, so the exact origin of 4209.859 MiB cannot be proved. Both its historical/current values are now `SUPERSEDED_MEASUREMENT`; they are consistent with an unclean or incorrectly scoped harness peak, but that is an inference, not a fact. Confidence is HIGH for the corrected current RSS and MEDIUM for causal attribution of the old number.

Satellite scientific behavior remains frozen: legacy rank path retained, tie compatibility blocked, 0.98 guard unchanged, watchdog/fail-closed enabled, heavy concurrency 1. No deterministic tie semantic change was authorized.

## 6. Server sizing

Sizing uses resident RSS/USS, not Windows private/VMS. At least 25% host RAM remains reserved.

| Tier | Specification | Scope |
|---|---|---|
| minimum low concurrency | 8 GiB RAM, >=8 CPU, >=32 GiB free NVMe, concurrency 1 | dedicated algorithm node, one heavy job, no JVM/DB/GeoServer co-location |
| recommended standard | 16 GiB RAM, 8–12 CPU, >=100 GiB NVMe, concurrency 1 | stable single-job production without swap; >=4 GiB host reserve |
| higher concurrency | 32 GiB RAM, >=16 CPU, >=200 GiB NVMe, concurrency 2 with admission control | parallel capacity, not a larger single-job minimum |

Keep the per-task hard RSS limit at 6 GiB, `SMART_HEAVY_CONCURRENCY=1` for standard deployment, and M3M temp admission at 24 GiB plus 8 GiB free-space reserve. Co-located Smart Rice infrastructure should keep 25–35% host RAM outside algorithm admission.

## 7. Performance statement

Only actual wall times are reported. No strict same-input, same-parameter, same-machine, old-code controlled M3M baseline exists. Historical RGB records are provenance/equivalence evidence but were not produced by the same acceptance harness. Therefore no “optimization made it faster” claim and no production runtime ratio is made.

## 8. Downstream status

Rice Agent read-only audit confirms independent HTTP adapters at RGB 18256, UAV 18255, and Satellite 24255. Defaults remain connect/read 5/120 seconds and max polling 300 seconds; API migration is not required, but polling must tolerate at least the measured RGB 77.5 s plus queue and transfer time.

Smart Rice read-only audit confirms canonical runtime is required and the canonical client defaults to a 900 s task deadline. Retained scientific-code directories under `rice-algorithms-server/src/algorithm/{rgb_lib,uav,satellite}` remain drift risk; do not copy this optimization into them. Upgrade the canonical services or use thin adapters.

Standalone copy handoffs are provided in `COPY_TO_THESIS_PROJECT.md`, `COPY_TO_RICE_AGENT_PROJECT.md`, and `COPY_TO_SMART_RICE_PROJECT.md`. No downstream repository was written.

## 9. Runtime evidence and exclusions

The real acceptance reports and large artifacts are retained only under ignored `.runtime/acceptance/phase5/20260826`. The delivery commit contains small JSON/Markdown summaries and measurement tooling only. No real TIFF, output raster, log, secret, or private data is staged. Cultivation and phenology remain regression-only.

## 10. Regression and delivery verification

Repository suites passed without deleting tests, skipping new failures, or changing tolerances:

- algorithm runtime: 148 passed, 20 skipped;
- RGB: 87 passed, 8 skipped;
- M3M: 171 passed, 1 skipped;
- Satellite: 285 passed;
- cultivation: 170 passed;
- phenology: 12 passed, 1 skipped;
- root: 3 passed;
- scripts: 21 passed;
- delivery manifest: PASS for all five algorithms;
- controlled child OOM regression: 2 passed; RGB/M3M/Satellite production OOM wiring: 1 passed each.

The first cultivation invocation inherited an invalid local proxy endpoint and failed one live Open-Meteo request. The complete suite passed after removing those proxy variables and enabling the repository's documented local development task store; no cultivation source was changed. Compile checks, JSON parsing, whitespace checks, ignored-runtime verification, old-path reference scan, secret/data scan, and staged-file audit all pass.
