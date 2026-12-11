# COPY_TO_THESIS_PROJECT

```text
Canonical source: E:\A-PL\rice-algorithms
Status: PRODUCTION_READY_RGB_M3M__SATELLITE_LEGACY_GUARDED

RGB: CODE_READY=YES; REAL_ACCEPTANCE=PASS.
Input 927,360,174 B, 26,552x27,462x4; peak RSS 3043.016 MiB; temp peak 70.250 MiB; wall 77.487 s; 55/55 artifacts valid; core fertilizer and nitrogen raster hashes exactly match the historical same-input baseline.

M3M: CODE_READY=YES; REAL_ACCEPTANCE=PASS.
Input 963,404,807 B, 4,037x11,931x5; band order R,G,B,RE,NIR; peak RSS 3467.238 MiB; temp peak 1108.645 MiB; wall 17.779 s; 17/17 artifacts valid. No historical same-input output baseline exists, so result equivalence is NA, while Phase 4 synthetic exact-equivalence gates remain PASS.

Execution mode: isolated worker, hard RSS cap 6144 MiB, heavy concurrency 1, temp budget/free-space admission, success/error/OOM cleanup, parent survival.

Satellite: CODE_READY=NO_BOUNDED_MEMORY; LEGACY_PATH=RETAINED; OOM_GUARD=PASS; TIE_SEMANTIC_CHANGE=NOT_AUTHORIZED. Corrected 256x256 fresh-process peak RSS is 241.734 MiB; the old 4209.859 MiB value is superseded and must not be used for sizing.

Scientific/agronomic semantics, API schemas, artifacts, USER_RANGE, and units changed: NO.
Describe window/tile/disk-backed execution as resource-constrained systems engineering and experimental implementation, not as a novel agricultural algorithm. Suitable thesis evidence: input size, dimensions, peak RSS, temp disk, wall time, artifact validity/equivalence, execution mode, OOM isolation, and algorithm-level status.
```
