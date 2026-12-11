# Rice Algorithms Bounded-Memory Downstream Impact — 2026-08-26

## Current algorithm-level state

```text
RICE_ALGORITHMS_BOUNDED_MEMORY_OPTIMIZATION_STATUS=PRODUCTION_READY_RGB_M3M__SATELLITE_LEGACY_GUARDED
RGB_CODE_READY=YES
RGB_REAL_ACCEPTANCE=PASS
M3M_CODE_READY=YES
M3M_REAL_ACCEPTANCE=PASS
SATELLITE_CODE_READY=NO_BOUNDED_MEMORY
SATELLITE_LEGACY_PATH=RETAINED
SATELLITE_OOM_GUARD=PASS
SATELLITE_TIE_SEMANTIC_CHANGE=NOT_AUTHORIZED
```

RGB and M3M production main paths use the canonical disk-backed/windowed implementation established in Phase 4. Phase 5 completed the user-authorized 927 MB RGB and 963 MB M3M acceptance through the existing isolated production entrypoints. Scientific formulas, thresholds, RNG/KMeans/MiniBatch schedules, resize/Gaussian semantics, band mapping, nodata, CRS rules, USER_RANGE, kg/亩 units, request/response/result schemas, and artifact semantics did not change.

Satellite remains an algorithm-specific exception. Exact bounded reproduction of the installed NumPy legacy tie permutation is unproved, so rank semantics and the 0.98 guard remain untouched. The guarded legacy path is retained with production watchdog, fail-closed behavior, and heavy concurrency 1.

## Real acceptance evidence

| Algorithm | Input | Peak RSS | Temp peak | Wall | Artifacts | Equivalence/status |
|---|---|---:|---:|---:|---|---|
| RGB | 927,360,174 B; 26,552×27,462×4 uint8 | 3043.016 MiB | 70.250 MiB | 77.487 s | 55/55 valid | exact fertilizer + nitrogen core-raster SHA256 match |
| M3M | 963,404,807 B; 4,037×11,931×5 float32 | 3467.238 MiB | 1108.645 MiB | 17.779 s | 17/17 valid | no historical same-input baseline; Phase 4 fixture equivalence retained |

Both runs stayed below the 6144 MiB hard cap, preserved parent health, and cleaned their task temp workspace. RGB/M3M units are `kg/mu` with fertilizer-product rate semantics. Both real requests used AUTO mode, so real USER_RANGE is `NOT_EXERCISED_AUTO_MODE`; regression contracts remain PASS.

M3M provenance freezes the real asset as `R,G,B,RE,NIR`. Its legacy-thinned working grid was 904×370 with 166,577 valid pixels, so >1000 resize–Gaussian–resize and >200,000 sampling branches were not applicable to this real input; they remain covered by Phase 4 exact fixtures.

## Satellite measurement correction

The Phase 2 256×256 fixture identity was recreated from the existing Satellite contract formula and again produced 275×235 = 64,625 output pixels. Fresh isolated current production measurement is:

```text
WORKER_AND_PROCESS_TREE_PEAK_RSS=241.734375_MiB
PROCESS_TREE_PEAK_USS=171.625000_MiB
WINDOWS_PRIVATE_COMMIT=1728.667969_MiB_NOT_RSS
PARENT_RUNNER_PEAK_RSS=75.382813_MiB
DESCENDANT_SUMMED_RSS=0_MiB
TORCH_SAM_MODEL_LOADED=NO
```

The Phase 2 4209.816/4209.859 MiB values cannot be reproduced by the same clean production entrypoint or by the Phase 2 source's old eager optional-vector/torch import. The executable Phase 2 harness and metric scope were not persisted, so exact causal attribution is unavailable. Both old values are `SUPERSEDED_MEASUREMENT` and must not be used for server sizing. Confidence is high for current RSS and medium for attribution of the old value.

## Deployment sizing

| Tier | Recommendation |
|---|---|
| minimum low concurrency | 8 GiB RAM, >=8 CPU, >=32 GiB free NVMe, heavy concurrency 1, dedicated algorithm node |
| recommended standard | 16 GiB RAM, 8–12 CPU, >=100 GiB NVMe, heavy concurrency 1 |
| higher concurrency | 32 GiB RAM, >=16 CPU, >=200 GiB NVMe, heavy concurrency 2 with per-task admission control |

Keep a 6 GiB per-task hard RSS cap and at least 25% host RAM reserve. Standard M3M temp admission remains 24 GiB plus an 8 GiB free-space reserve. Do not size resident RAM from Windows private/VMS. When Smart Rice JVM, PostgreSQL, Redis, MinIO, or GeoServer share the host, retain 25–35% outside algorithm admission.

## Thesis handoff

Thesis may report RGB/M3M bounded-memory engineering completion and real acceptance, including input size/dimensions, peak RSS, temp disk, wall time, artifact validity, equivalence limits, and OOM isolation. Windowing/tiling is mature systems engineering, not an original agronomic algorithm. Satellite must be described as a guarded legacy exception, not bounded-memory completion.

Standalone copy text: `COPY_TO_THESIS_PROJECT.md`.

## Rice Agent handoff

Read-only audit confirms Rice Agent calls independent canonical HTTP services at RGB 18256, UAV 18255, and Satellite 24255. Current defaults are connect/read 5/120 seconds, polling interval 2 seconds, and max poll 300 seconds. The measured runs fit within 300 seconds, but production budgets must include upload, queueing, retry, and slower hardware. Keep asynchronous polling and isolated heavy workers.

```text
RICE_AGENT_API_MIGRATION_REQUIRED=NO
```

Do not copy algorithm code into Rice Agent. Standalone copy text: `COPY_TO_RICE_AGENT_PROJECT.md`. Its existing user worktree content was not modified.

## Smart Rice handoff

Read-only audit confirms `SMART_RICE_ALGORITHM_RUNTIME` defaults to canonical and the canonical client uses a 900-second task deadline. Upgrade shared services or use the thin adapter. Retained scientific-code directories under `rice-algorithms-server/src/algorithm/{rgb_lib,uav,satellite}` remain drift risks and must not receive a second Phase 5 implementation.

```text
SMART_RICE_API_MIGRATION_REQUIRED=NO
```

Standalone copy text: `COPY_TO_SMART_RICE_PROJECT.md`. The Smart Rice worktree was clean and was not modified.

## Repository/runtime boundary

Generated parameters, reports, temporary files, and real outputs live only under gitignored `.runtime/acceptance/phase5/20260826`. Original inputs remain in `E:\A-PL\RemoteTIFF`. No real TIFF/output/log/secret is committed. The former sibling acceptance workspace was fully audited, migrated, de-referenced, and removed.
