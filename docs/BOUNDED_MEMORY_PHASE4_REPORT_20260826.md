# Bounded-Memory Phase 4 Report — RGB/M3M Closure and Satellite Rank Spike

## 1. Recovery

```text
REPO_ROOT=E:\A-PL\rice-algorithms
BRANCH=codex/bounded-memory-raster-runtime-20260826
START_HEAD=0da122ba24c95caa7a0a4d6559c37efba8da3242
RECOVERY_WORKTREE=CLEAN
RECOVERY_ACTION=continued from Phase 3; no reset/stash/second runtime
```

Cultivation, phenology, `rice_agent_system`, `smart-rice`, and
`rice_master_thesis` were not modified. No real 927/963 MiB or GB-scale user
raster was executed.

## 2. RGB full-array live set before/after

| Object | Function | Shape/dtype | Before | After/lifetime |
|---|---|---|---|---|
| source R/G/B | `generate_prescription` | H×W float32 ×3 | RAM, request | window read to three task memmaps; request scope |
| AGB/PNC/NNI/ExG/VARI | `_rgb_compute_chain_disk_backed` | H×W float32 | RAM, overlapping | task memmaps, tile formula passes |
| crop masks | same | H×W bool | RAM | task memmaps, tile writes |
| Nr/fertilizer/median result | same | H×W float32 | RAM plus filter copies | task memmaps; exact halo median |
| valid classifier values | `_classify_prescription_disk_backed` | N float32 | RAM copy | compact row-major memmap |
| labels/prescription | classifier/final mapping | H×W int32/float32 | RAM | direct memmap writes |
| stats/report input | output consumers | H×W masks/copies | RAM rereads | tiled stats/counts/raster compare; preview capped at 1500 px |

The legacy auto-ROI finder retains its historical `SMART_MAX_PIXELS_FOR_COMPUTE`
ceiling (default one million pixels); it is a fixed bounded preprocessing
surface, not an input-sized allocation. BBOX and Shapefile production routes
never materialize the source raster.

## 3. RGB exact quantile

```text
RGB_QUANTILE_FUNCTION=numpy.quantile
RGB_QUANTILE_Q=numpy.linspace(0,1,levels+1)
RGB_QUANTILE_METHOD_OR_INTERPOLATION=method='linear' (NumPy default)
RGB_QUANTILE_DTYPE=input float32; interpolation/result float64
RGB_QUANTILE_VALID_MASK=legacy non-NaN classifier population; production chain guarantees finite fertilizer values or NaN
RGB_QUANTILE_NODATA_POLICY=NaN/background excluded before classification
```

The replacement compacts values in C order, creates bounded sorted runs, does
fan-in external merges, reads the two exact order statistics for every q, and
uses NumPy's linear interpolation arithmetic. It is exact, not sampled or
approximate. A 30,011-value fixture covers ties, NaN/nodata, extremes, multiple
runs, and every threshold; labels use the historical `digitize(..., right=True)`.

## 4. RGB final bounded pipeline

`source window → disk bands → tiled formulas → exact global quantile or exact
legacy KMeans sample → disk label → disk prescription → streaming stats →
window-written machine/internal rasters → capped previews/reports`.

The >20,000 path still uses the Phase 3 disk Fisher-Yates reproduction of the
global legacy `RandomState.choice`; RNG state, selected values, centers, and
labels remain frozen. Temp admission estimates 22 float layers × 1.15 before
creating the workspace. Success and exception cleanup are deterministic.

## 5. M3M exact resize coordinate semantics

```text
M3M_RESIZE_LIBRARY=scikit-image 0.26 / SciPy ndimage
M3M_RESIZE_FUNCTION=skimage.transform.resize -> scipy.ndimage.zoom
M3M_GRID_MODE=True
M3M_COORDINATE_MAPPING=(output_index+0.5)*input_size/output_size-0.5
M3M_STAGE1_OUTPUT_SHAPE=(H//4,W//4)
M3M_STAGE2_OUTPUT_SHAPE=(H,W)
M3M_ORDER0_EDGE_SEMANTICS=nearest sample on the global grid; skimage reflect maps to SciPy mirror boundary handling
M3M_ORDER1_EDGE_SEMANTICS=linear interpolation on the same global coordinate grid; same outer-boundary mapping
```

Both stripe implementations calculate global source coordinates. They do not
substitute GDAL/rasterio resampling and do not restart coordinates at stripe
boundaries.

## 6. M3M disk-backed resize/Gaussian/resize

Stage 1 reads only the source support needed for each global output stripe and
writes `(H//4,W//4)` memmaps. Gaussian uses
`radius=int(truncate*sigma+0.5)`, `truncate=4`, real neighboring data at
internal tile edges, and legacy reflect/mirror behavior only at the global
edge. Stage 2 performs exact global order-1 stripe interpolation directly into
the destination memmap. The 1001×1003 fixture crosses several stripes/tiles and
is bit-exact for both resize stages and the full normalized Gaussian grid.

## 7. M3M final bounded pipeline

`AOI bounding window + geometry mask → disk bands → disk indices/masks → exact
global quantiles → disk resize/Gaussian/resize → exact Phase 3 MiniBatch
schedule → disk labels/prescription → streaming summaries/histogram/samples →
window-written artifacts`.

The >200,000 sequence remains `default_rng(0).choice(replace=False)`, with the
same final Generator state, row-major population, MiniBatch parameters, and
fit order. Temp admission estimates 45 float layers × 1.20. No M3M reduced
grid is held as a full ndarray.

## 8. Satellite installed NumPy compatibility facts

```text
PYTHON_VERSION=3.12.3 conda-forge, MSC v.1938 AMD64
NUMPY_VERSION=2.4.6
NUMPY_BUILD=Windows AMD64 wheel; MSVC 19.44; scipy-openblas 0.3.31; X86_V2 baseline/X86_V3 found
NUMPY_DTYPE_USED_BY_RANK=float32
PLATFORM=Windows 11 10.0.26200
ARCH=AMD64
NUMPY_EXACT_VERSION_PINNED=YES (satellite requirements only)
```

The prior `numpy>=1.26,<3` was a reproducibility risk and is now
`numpy==2.4.6`. This is necessary but not sufficient: CPU dispatch/build also
affects the unstable tie permutation.

## 9. Satellite exact indirect-sort prototype

Inspected sources are NumPy 2.4.6 `quicksort.cpp` and
`x86_simd_argsort.dispatch.cpp`. The scalar fallback is an introsort:
threshold 15, median-of-three pivot, two-sided partition using strict `less`,
insertion tails, explicit bounded stack (larger partition pushed), and heap
fallback after `2*msb(N)` depth. Equal comparisons are false both directions,
so swaps/partitions define their order; float NaNs sort last.

The installed float32 path first invokes `aquicksort_dispatch` and, on this
X86_V3 host, calls x86-simd-sort `ArgQSort(..., hasnan=true)`. Therefore
`kind='quicksort'` is a requirement name, not a portable fixed tie-order ABI.

`satellite_fertilizer/legacy_rank_spike.py` implements the inspected scalar
schedule with disk-backed float32 values, disk-backed int64 indices, scalar
pivot state, and O(log N) metadata. It is intentionally not imported by
production.

## 10. Exact argsort fixture evidence

29 comparisons cover ascending, descending, random unique, two-value ties,
repeated bins, all equal, edge ties, filtered NaN/nodata, the guard fixture,
and 20 randomized fuzz cases. Unique cases and filtered unique values match.
The first non-equivalent required fixture is:

```text
FIRST_NON_EQUIVALENT_FIXTURE=two_value_massive_ties (N=4097,float32)
EXPECTED_INDEX_PREFIX=18,20,22,24,26,28,30,4080,4082,4084,4086,4088,4090,4092,4094,0
ACTUAL_INDEX_PREFIX=0,2268,2270,2272,2274,2276,2278,2280,2282,2284,2286,2288,2290,2292,2294,2296
SMALLEST_OBSERVED_COUNTEREXAMPLE=N=17,two values
```

For the Phase 3 guard fixture, installed NumPy gives exactly
`0.9794117647058824` and reverts. The scalar disk prototype gives
`0.9911764705882352` and keeps. Thus both exact permutation and exact business
branch gates fail; no Satellite rank change was integrated.

## 11. Satellite 4.21 GiB RSS component decomposition

Fresh-process synthetic audit (MiB):

| Component | RSS |
|---|---:|
| process baseline | 19.949 |
| after NumPy | 32.438 |
| after processing/SciPy | 161.578 |
| after geospatial service import | 203.574 |
| before 256×256 NFOA | 203.574 |
| NFOA peak | 209.023 |
| optional vector import | 212.961 |
| after SAM model load | NOT AVAILABLE — checkpoint absent |

The Phase 2 4209.859 MiB process peak cannot be honestly attributed further
without the missing checkpoint/run environment. The NFOA rank/reprojection
kernel itself does not reproduce it. `sam_runtime` now lazily imports torch and
segment-anything; importing the optional vector module leaves torch unloaded.
Actual model loading remains lazy and is unchanged when SAM output is requested.

## 12. OOM regression

The Phase 3 production runner wiring was retained. Existing controlled-child
tests still cover RGB/M3M/Satellite runner budgets, process-tree termination,
parent survival, a succeeding next job, and temp cleanup. No runner was rebuilt.

## 13. Temp disk

At 2048² synthetic input, RGB estimated 424.6 MiB and observed 313.35 MiB;
M3M estimated 864.0 MiB and observed 518.12 MiB. Both were admitted under a
4096 MiB temp budget with a 512 MiB free-space reserve, and their task
workspaces were absent after success. Exception/OOM cleanup remains covered by
runtime tests.

## 14. Scaling

Full public production entrypoints, synthetic only, 1024 MiB hard RSS cap:

| Algorithm/size | pixels/bands | peak RSS MiB | baseline MiB | temp MiB | wall s | valid/equivalent |
|---|---:|---:|---:|---:|---:|---|
| RGB 256² | 65,536/3 | 335.117 | 166.121 | 6.224 | 3.589 | PASS/PASS |
| RGB 1024² | 1,048,576/3 | 514.570 | 165.918 | 79.349 | 7.221 | PASS/PASS |
| RGB 2048² | 4,194,304/3 | 667.785 | 165.871 | 313.349 | 15.690 | PASS/PASS |
| M3M 256² | 65,536/5 | 263.809 | 228.281 | 7.494 | 0.742 | PASS/PASS |
| M3M 1024² | 1,048,576/5 | 360.867 | 228.242 | 129.530 | 21.404 | PASS/PASS |
| M3M 2048² | 4,194,304/5 | 639.719 | 228.449 | 518.118 | 92.250 | PASS/PASS |

No task crossed the hard cap. These sizes are still below/near fixed preview
and mapped-file working-set ceilings, so measured RSS is not described as a
perfect plateau. The code-level live set has no input-sized ndarray; O(N)
state is file-backed. This is synthetic code readiness, not real production
performance validation.

## 15. Runtime and performance

Phase 3 historical small E2E values were RGB 8.117 s and M3M 2.979 s. Current
256² values above are 3.589 s and 0.742 s, but fixture/artifact differences
make a strict before/after ratio invalid. No tolerance, sample size, algorithm,
or memory budget was relaxed. Full-scale production performance remains for
the user acceptance run.

## 16. E2E equivalence

Phase 3 exact small E2E results remain unchanged. Phase 4 adds exact helper
fixtures plus six complete production-entrypoint synthetic jobs whose internal
DJI relationship/readback validation and output validity all pass. Public
request/response/result/artifact/unit contracts are unchanged.

## 17. Tests

Added gates cover RGB >20k exact quantile, legacy sample state, M3M exact
Generator sequence, both resize stages, tiled normalized Gaussian, crop,
median, static production dispatch/report consumers, Satellite exact-index
fixtures, the exact 17-element counterexample, and guard-branch divergence.
Final independent suite results are runtime `148 passed, 20 skipped`; RGB
`87 passed, 8 skipped`; M3M `171 passed, 1 skipped`; Satellite `285 passed`;
cultivation `170 passed`; phenology `12 passed, 1 skipped`; root+scripts
`21 passed`: total `894 passed, 30 existing/environment skips`. The three
production OOM wiring tests also pass when rerun directly. Delivery validation
is 5/5, JSON validation passes, and the changeset has zero secret-pattern hits
and zero forbidden raster/model/data files. No test was deleted, skipped anew,
or loosened.

## 18. Remaining blocker

```text
SATELLITE_EXACT_LEGACY_RANK_SPIKE=BLOCKED
EXACT_NUMPY_VERSION=2.4.6
EXACT_DTYPE=float32
SOURCE_IMPLEMENTATION_INSPECTED=YES
ATTEMPTED_APPROACH=disk-backed NumPy 2.4.6 scalar aquicksort schedule
WHY_EXTERNAL_SORT_CANNOT_MATCH=ordinary merge/stable/source-index policies cannot reproduce CPU-dispatched SIMD swap/partition tie permutations
WHY_BUSINESS_RESULT_CAN_CHANGE=rank correlation crosses unchanged 0.98 revert/keep guard
```

Safe next options only:

A. Retain the legacy Satellite high-memory rank path with production watchdog/fail-closed.

B. In a future explicitly approved version, introduce a deterministic tie-semantic change.

Option B was not selected.

## 19. Real-data commands

Use `scripts/real_data_acceptance.py rgb ...` and
`scripts/real_data_acceptance.py m3m ...` with the Phase 3 commands in
`BOUNDED_MEMORY_ARCHITECTURE.md`; use memory limit 7168 MiB, temp budget 24576
MiB, reserve 8192 MiB, and heavy concurrency 1. The real 927/963 MiB inputs
remain intentionally unexecuted.

## 20. Downstream status

```text
RGB_CODE_READY=YES
M3M_CODE_READY=YES
SATELLITE_CODE_READY=NO
THESIS_HANDOFF_READY=NO_PENDING_REAL_ACCEPTANCE
RICE_AGENT_HANDOFF_READY=NO_PENDING_REAL_ACCEPTANCE
SMART_RICE_HANDOFF_READY=NO_PENDING_REAL_ACCEPTANCE
```

No downstream synchronization was performed.

## 21. Git

Work remains on the Phase 3 feature branch. Phase 4 is committed locally only;
no push or squash of prior Phase commits is permitted. The final handoff
records the resulting commit and clean-worktree check.
