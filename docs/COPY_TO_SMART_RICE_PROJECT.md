# COPY_TO_SMART_RICE_PROJECT

```text
SMART_RICE_API_MIGRATION_REQUIRED=NO
Canonical source remains E:\A-PL\rice-algorithms.

RGB: CODE_READY=YES; REAL_ACCEPTANCE=PASS.
M3M: CODE_READY=YES; REAL_ACCEPTANCE=PASS.
Satellite: CODE_READY=NO_BOUNDED_MEMORY; LEGACY_PATH=RETAINED; OOM_GUARD=PASS; TIE_SEMANTIC_CHANGE=NOT_AUTHORIZED.

Upgrade shared canonical algorithm services or use the existing thin canonical adapter. Do not create a second optimized scientific implementation in Smart Rice. The read-only audit confirms SMART_RICE_ALGORITHM_RUNTIME defaults to canonical and canonical task polling defaults to 900 s.

Retained code under rice-algorithms-server/src/algorithm/rgb_lib, uav, and satellite is a synchronization/drift risk even though reachability tests require canonical entrypoints. Do not merge Phase 5 changes into those copies.

Standard deployment: 16 GiB RAM, 8-12 CPU, >=100 GiB NVMe, one heavy job, per-task 6 GiB RSS cap. If JVM/PostgreSQL/Redis/MinIO/GeoServer are co-located, keep 25-35% host RAM outside algorithm admission. Use 32 GiB / >=16 CPU / >=200 GiB NVMe for two admitted heavy jobs.

Public request, response, result, artifact, and unit contracts are unchanged.
```
