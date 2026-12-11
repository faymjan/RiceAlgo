# Current Platform Inventory

Audit basis: `origin/main` at `714caae4ff603b594bb685ada88fdacc16ac1187`, audited on 2026-09-12 before platform changes. Scientific implementation files were inspected, not rewritten.

## Canonical services and entrypoints

| Tool | Canonical tool ID | Entrypoint | Default internal port | Scientific role | Existing execution |
|---|---|---|---:|---|---|
| Cultivation | `cultivation` | `cultivation_algorithm/main.py` | 18001 | `EMPIRICAL_RULE_SYSTEM` | async task, Redis preferred, V1 batch, cooperative cancel |
| RGB | `rgb_fertilization` | `rgb_fertilizer/web_app.py` | 18256 | `LIMITED_EMPIRICAL_METHOD` | async process/thread executor, process watchdog, in-memory progress |
| UAV M3M | `multispectral_fertilization` | `uav_multispectral_fertilizer/web_app.py` | 18255 | `LIMITED_EMPIRICAL_METHOD` | Redis/RQ in production, Redis progress, process watchdog |
| Satellite | `satellite_fertilization` | `satellite_fertilizer/web_app.py` | 24255 | `ENGINEERING_TOOL_CASE` | local upload or STAC, Redis/RQ in production, Redis progress, process watchdog |
| Phenology | `phenology` | `rice_phenology_algorithm/main.py` | 19094 | `EXTERNAL_BLACKBOX_TOOL` | Java subprocess wrapper, sync and async routes, subprocess termination on cancel |
| Hub | N/A | `algorithm_hub/main.py` | 33456 | routing/registry only | health, service discovery, V1 normalization, legacy DB queries and Phenology proxy |

Tool aliases and manifests already have a single source in `algorithm_runtime/tool_contract_v1.py`. V1 defines six lifecycle states, stages, result/error/artifact envelopes, resource classes, aliases and legacy routes. `algorithm_runtime/tool_sdk_v1.py` is the shared thin adapter. Cultivation batch uses `algorithm_runtime/batch_runtime_v1.py`; it coordinates existing child tasks and does not create another child lifecycle.

## Persistence and restart behavior before this change

| Area | Baseline |
|---|---|
| Hub task registry | No unified execution registry. Optional `algorithm_runtime` DB reads/writes; unavailable DB deliberately degrades to no-op. |
| Cultivation | Redis with TTL when reachable; local-memory fallback otherwise. Batch record/fingerprint follows the same policy. |
| RGB | Process-local `ProgressManager`; terminal state is TTL-bounded and lost on service restart. |
| M3M/Satellite | Redis progress and production-required Redis/RQ dispatch; development can fall back to a thread. |
| Phenology | Process-local task map; Java child is terminable, but metadata is lost on wrapper restart. |
| Idempotency | Cultivation batch fingerprint only; no common gateway idempotency key. |
| Artifact metadata | Optional PostgreSQL `alg.algorithm_artifacts`; storage abstraction supports local/S3-compatible storage. Legacy services also return service-relative download paths and sometimes internal paths in domain payloads. |

The baseline therefore was not a production-ready unified platform: a caller needed five base URLs, job durability was inconsistent, service auth was optional, and heavy file inputs commonly arrived as multipart/local paths.

## Resource and file behavior

- `algorithm_runtime/bounded_raster.py` is the existing heavy resource source of truth.
- Heavy temp admission uses capacity estimates, reserve, dedicated temp root, cleanup, stale recovery and filesystem lease records. Shared-volume leases coordinate temp reservations across processes.
- `SMART_HEAVY_CONCURRENCY` is process-local. A multi-service/multi-replica deployment could still overlap CPU/RAM work without a gateway-level global admission topology.
- RGB/M3M/Satellite algorithms use bounded staging and process watchdogs. Existing real acceptance evidence is in `docs/PRODUCTION_RESOURCE_CONTRACT_20260828.md`.
- Service-local outputs include GeoTIFF, ZIP, JSON, PDF and previews. The existing V1 artifact normalizer rejects Windows drive paths and `/data/...` references in canonical results.

## Satellite acquisition baseline

The Satellite service can call an external STAC API and remote raster assets. It already applies independent `raster:bands` scale/offset metadata and has regression tests against missing metadata and double scaling. STAC retry/timeout errors map to explicit provider errors. Computation can also use a caller-provided local scene, so computation is not scientifically coupled to acquisition, but the baseline lacks a platform object-asset boundary and governed cache contract. Proxy variables are deploy-time inputs; no personal VPN implementation is in canonical source.

## Security and production assumptions

- RGB/M3M/Satellite have optional `API_KEY(S)` middleware; Cultivation has `ENABLE_AUTH`; baseline Phenology had no equivalent middleware.
- Legacy Hub `RICE_EXTERNAL_API_KEY` deliberately ran open when absent, so it is retained only as a compatibility route and is not the production Platform auth boundary.
- Existing Hub Docker Compose exposed only Hub but did not run algorithm services, durable metadata, object storage or queue workers.
- Existing source contains localhost and Windows paths in development/compatibility code and documentation. These are not accepted by the new Platform production input/output contract.

## Scientific invariants

No platform work may change formulas, thresholds, units, fertilizer-control semantics or scientific role. Phenology remains an external Java black box. Satellite radiometry behavior remains covered by `satellite_fertilizer/tests/test_stac_radiometry.py`.
