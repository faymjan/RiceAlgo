# COPY_TO_RICE_AGENT_PROJECT

```text
RICE_AGENT_API_MIGRATION_REQUIRED=NO
Canonical source: E:\A-PL\rice-algorithms

RGB and M3M canonical optimized services are production-ready after real 927 MB / 963 MB acceptance. Satellite is NOT bounded-memory: keep the guarded legacy path and production watchdog; do not assume Satellite bounded execution.

Deployment settings:
- SMART_RASTER_MEMORY_MIB=6144
- SMART_RASTER_BASELINE_MIB=512
- RGB temp admission: 4096 MiB plus 8192 MiB free-space reserve
- M3M temp admission: 24576 MiB plus 8192 MiB free-space reserve
- SMART_HEAVY_CONCURRENCY=1
- isolated worker/container with 6144 MiB task RSS hard cap

Current Rice Agent adapter defaults were read-only audited: connect timeout 5 s, read timeout 120 s, polling interval 2 s, max poll 300 s; ports remain RGB 18256, UAV 18255, Satellite 24255. Keep asynchronous submit/poll behavior. The measured RGB wall time is 77.487 s and M3M is 17.779 s, excluding queue/upload overhead; 300 s polling currently covers these samples, but production timeout should include transfer, queue, retries, and slower hardware.

Do not copy algorithm code into rice_agent_system. Upgrade the canonical service/image. Public request/response/result/artifact/unit contracts did not change.
```
