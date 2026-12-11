# Algorithm Platform Production Topology

Canonical Compose: `docker-compose.algorithm-platform.production.yml`.

## Supported topology for this release

- exactly one Gateway replica;
- one API container per algorithm;
- one M3M RQ worker and one Satellite RQ worker;
- one artifact-retention singleton;
- Redis AOF for service task/progress and queue state;
- SQLite WAL on `platform-metadata` for Gateway job/idempotency/result metadata;
- MinIO on `artifact-data` for canonical input objects and promoted result artifacts;
- one dedicated `raster-temp` volume shared by all heavy service/worker containers;
- only Gateway binds a host port, and it binds to `127.0.0.1` for an infrastructure ingress/reverse proxy;
- the Compose `internal` network is isolated from host/public ingress.
- Satellite API/worker alone join `provider-egress` for governed STAC acquisition; cached/object computation remains available when that provider path fails. Gateway joins the non-internal `edge` network so its provider-health probe can report acquisition status independently.

The single Gateway enforces `PLATFORM_GLOBAL_HEAVY_CONCURRENCY=1`; downstream heavy workers retain their memory/temp gates. Do not run `docker compose up --scale gateway=2` in this release. SQLite plus an in-process admission semaphore is not a multi-Gateway design.

## Capacity envelope

Each heavy worker has a 7 GiB container memory limit and uses the existing production profile: 6144 MiB algorithm memory, 512 MiB baseline, 8192 MiB per-task temp, 8192 MiB host reserve and concurrency one. The host must still reserve memory for Gateway, Redis, MinIO and the OS. Because the shared temp volume and single Gateway serialize heavy submissions, memory/temp policies cannot be bypassed by the normal topology.

## Persistent state

| Volume | Class | Content |
|---|---|---|
| `platform-metadata` | durable | jobs, idempotency, terminal result and artifact metadata, release records |
| `artifact-data` | durable | MinIO input/result objects |
| `redis-data` | durable/recoverable queue state | service task state and RQ jobs |
| `*-results` | working result | legacy service output until artifact promotion/cleanup |
| `raster-temp` | TEMP | materialization and heavy working sets; never backup as a result source |
| `platform-staging` | TEMP | gateway input/output transfer; stale cleanup allowed |

Heavy raster temp never uses the container writable overlay.

The `artifact-retention` service runs `python -m algorithm_runtime.artifact_retention` as a singleton. Its object-first/metadata-second ordering makes failed deletion retryable and prevents metadata from claiming a deleted object still exists. RQ worker healthchecks probe Redis instead of inheriting their API image HTTP probe.

## Scale-out gate

Before any multi-Gateway or additional heavy-worker rollout, replace the Gateway store/semaphore with a distributed atomic implementation, prove fencing/lease expiry, repeat restart/cancel/idempotency tests and size aggregate memory/temp. Until then `MULTI_INSTANCE_RESOURCE_COORDINATION_GATE=PASS_FOR_DECLARED_SINGLE_GATEWAY_TOPOLOGY` only.
