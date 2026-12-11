# Production Resource Contract

> Date: 2026-08-28
> Scope: RGB, UAV M3M, Satellite canonical services. This document does not
> change agronomic formulas, units, USER_RANGE semantics, or artifact formats.

## Admission policy and configuration

`algorithm_runtime/bounded_raster.py` is the resource source of truth. A heavy
task is admitted only when both checks hold:

```text
estimated_peak <= SMART_RASTER_TEMP_MIB
estimated_peak + live_reservations + SMART_RASTER_TEMP_RESERVE_MIB
    <= filesystem_free_bytes(SMART_RASTER_TEMP_ROOT)
```

Leases under `.rice_raster_reservations/` serialize admission across workers
and replicas sharing one temp volume. Leases are released by normal cleanup and
recovered only after the owner PID is absent and
`SMART_RASTER_STALE_TEMP_TTL_SECONDS` (default 24 h) has elapsed.

In `SMART_ENV=production`, a heavy worker now rejects missing explicit
`SMART_RASTER_MEMORY_MIB`, `SMART_RASTER_BASELINE_MIB`,
`SMART_RASTER_TEMP_MIB`, `SMART_RASTER_TEMP_RESERVE_MIB`,
`SMART_RASTER_TEMP_ROOT`, or `SMART_HEAVY_CONCURRENCY`. Development may use
repository-local defaults.

Resource rejections remain fail-closed and distinguish:

```text
INSUFFICIENT_TEMP_STORAGE[TEMP_TASK_BUDGET_TOO_LOW]
INSUFFICIENT_TEMP_STORAGE[HOST_TEMP_STORAGE_INSUFFICIENT]
```

The detail includes required bytes, configured budget, host free bytes, reserve,
aggregate reservations, effective available bytes, and a suggested minimum.
The task is rejected before algorithm allocation; inputs are not modified and
no valid result is published.

## M3M estimate correction

| fact | value |
|---|---:|
| source geometry | 4,037 x 11,931 x 5 float32 |
| source file | 963,404,807 B |
| old required value | 10,403,736,552 B (9.689 GiB) |
| old model | `pixels * 45 * 4 * 1.20` |
| current VRT geometry | 4,807 x 11,747 |
| established thinning step | 13 |
| M3M working geometry | 904 x 370 |
| corrected estimate | 1,596,879,063 B (1.487 GiB) |
| measured workspace peak | 1,108.645 MiB |
| estimate / actual | 1.34 |

The rejected request used a stale model that charged forty-five full-resolution
surfaces. The production path has five full crop-band memmaps; resize,
Gaussian, classification, labels, and prescription stores live on the
established reduced grid. The corrected estimator uses the peak live-set plus a
1.35 safety factor and remains conservative if thinning is unavailable.

Thus the 8 GiB per-task cap was not widened for this job: the estimator was
fixed. The same real input passes at 8 GiB. This does not promise that every
future input fits; metadata-based admission and host free-space gating remain
mandatory.

## Representative evidence

All runs used memory 6144 MiB, baseline 512 MiB, temp cap 8192 MiB, temp
reserve 8192 MiB, and concurrency one.

| algorithm | input | estimated temp | actual temp peak | peak RSS | wall | cleanup / output |
|---|---|---:|---:|---:|---:|---|
| RGB | 927 MB real RGB mosaic | bounded service path | 70.250 MiB | 3043.293 MiB | 89.203 s | PASS / 55 artifacts valid |
| M3M | 963 MB real five-band TIFF | 1.487 GiB | 1108.645 MiB | 3466.645 MiB | 19.662 s | PASS / 17 artifacts valid |
| Satellite | cached local 256x256 representative | legacy guarded path | 0 MiB observed | 239.973 MiB | 2.239 s | PASS / 7 artifacts valid |

Satellite evidence is not a large-AOI bounded-rank claim. The existing
legacy-rank/watchdog guard remains unchanged.

## Temp live sets

```text
RGB: source windows -> bounded feature/sample stores -> labels -> final raster
M3M: five full crop bands + reduced index/mask/resize/Gaussian/zone/rate stores
     -> final artifacts -> workspace cleanup
Satellite: guarded legacy arrays + reprojection/output -> workspace cleanup
```

The planner models peak simultaneous lifetime, not the sum of all stages.
Final GeoTIFFs, sidecars, reports, ZIPs, validation, and promotion use the
output filesystem and need separate deployment capacity; admission never trusts
historical compression ratios.

## Deployment profile

Every production heavy worker must set, consistently in service and worker:

```text
SMART_ENV=production
SMART_RASTER_MEMORY_MIB=6144
SMART_RASTER_BASELINE_MIB=512
SMART_RASTER_TEMP_MIB=8192
SMART_RASTER_TEMP_RESERVE_MIB=8192
SMART_HEAVY_CONCURRENCY=1
SMART_RASTER_TEMP_ROOT=/srv/rice-algorithms/temp
RQ_JOB_TIMEOUT=600
```

On Windows choose a dedicated writable volume such as
`D:\rice-algorithms\temp`. On Linux/Docker bind-mount the root to dedicated
SSD/NVMe storage; do not use a container writable overlay or a user-controlled
upload path. Startup operations must create/delete a probe file and check free
bytes, quota, write permissions, and Linux inodes.

Concurrency above one is supported only where all workers share the same temp
volume and lease directory, with capacity sized for aggregate reservations.
Resource errors are non-retryable until configuration or free space changes.
Do not rely on swap/pagefile for normal heavy work.

| profile | RAM | CPU | free dedicated temp SSD/NVMe | heavy concurrency |
|---|---:|---:|---:|---:|
| minimum low-concurrency | 8 GiB | 8 | 32 GiB | 1 |
| recommended standard | 16 GiB | 8–12 | 100 GiB | 1 |
| higher concurrency | 32 GiB | 16 | 200 GiB | 2 with shared-volume leases |

For co-hosted Smart Rice JVM, PostgreSQL, Redis, MinIO, GeoServer, and workers,
reserve 25–35% host RAM and keep persistent artifact capacity outside temp.

## Explicit remaining deployment gates

The canonical worker default RQ timeout is 3600 s; this profile recommends
600 s. Rice Agent's documented 120 s read / 300 s polling budget and Smart
Rice's deployment wiring still require a coordinated deployment review. Their
worktrees contain unrelated active work, so this task makes no downstream edit.

Normal exception/watchdog cleanup and conservative stale recovery are covered.
User cancellation, hard host crash recovery, Docker volume readiness, proxy
timeout alignment, and atomic artifact promotion must be exercised in the
actual RQ/container topology before claiming a multi-user end-to-end hardening
PASS.
