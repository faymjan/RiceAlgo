# Canonical Algorithm Platform Architecture

## Ownership boundary

`rice-algorithms` is the only algorithm fact source. Smart Rice owns farms, fields, seasons, sampling data, authority, GIS, UI and business persistence. Rice Agent owns intent, orchestration, authority-context retrieval, result explanation and evidence presentation. Neither consumer owns formulas or copies an algorithm implementation.

```text
Smart Rice ---- service credential ----\
                                      Gateway (single public endpoint)
Rice Agent ---- service credential ----/       |
                                              durable job metadata
                                                   |
                         +------------+-------------+-------------+
                         |            |             |             |
                    Cultivation      RGB           M3M        Satellite
                         |            |             |             |
                       Redis     bounded worker   Redis/RQ      Redis/RQ
                                                                 |
                                      Phenology adapter -> external Java black box

Object input -> validate/SSRF gate -> dedicated materialization -> existing upload adapter
Service output -> staging -> checksum -> object artifact promotion -> stable artifact ref
```

## Contract composition

The Platform is an additive envelope over Unified Tool Contract V1:

- `tool_contract_version` and `algorithm_version` remain separate.
- `algorithm_key` maps to the existing canonical `tool_id`.
- lifecycle maps to `PENDING/QUEUED/RUNNING/SUCCEEDED/FAILED/CANCELLED`;
- result, artifact, warning and error semantics remain V1;
- the Platform adds consumer/request/trace identity, durable routing state, release identity and object asset routing.

No Platform Contract V1B or second scientific result model exists.

The production Gateway also closes every legacy `/api/*` compatibility surface (except liveness) with the configured consumer/legacy keys. Those routes remain additive migration aids, not an unauthenticated bypass or the target consumer API.

## Execution and restart

`PlatformCoordinator` stores metadata in a mounted SQLite WAL database before dispatch. The supported production topology has exactly one Gateway replica. It atomically enforces `(consumer_id, algorithm_key, kind, idempotency_key)` uniqueness and rejects a key reused for different computation identity.

After Gateway restart:

1. terminal rows and results remain queryable;
2. an active row with a downstream task ID is resumed by polling that service;
3. an active row not yet accepted downstream is honestly marked `FAILED/GATEWAY_RESTART_BEFORE_DISPATCH` and is safely retryable with the same computation;
4. if a downstream service lost its own registry, polling fails and the Platform records failure; it never invents success or cancellation.

Scaling Gateway above one is prohibited while SQLite and the in-process global-heavy semaphore are selected. A future multi-Gateway release must provide a distributed store/lock/queue implementation and pass the same conformance tests.

## Resource coordination

The supported topology sets `PLATFORM_GLOBAL_HEAVY_CONCURRENCY=1` on the sole Gateway, so it submits only one RGB/M3M/Satellite job at a time. The services additionally enforce their existing memory/temp estimation and shared `SMART_RASTER_TEMP_ROOT` lease gate. Containers have memory/CPU limits, and M3M/Satellite have one RQ worker each. This is topology coordination, not a claim that process-local semaphores become distributed.

## Asset trust boundary

Production requests accept only:

- `asset://provider/key` for a server-controlled asset root;
- `s3://bucket/key` for an allowlisted object provider;
- `https://...` signed URL through host/resolver controls.

All file assets require declared SHA-256. The gateway rejects `file://`, Windows/UNC/local paths, HTTP signed URLs, disallowed schemes/buckets/MIME, excessive size, excessive redirects and any HTTPS DNS result in private, loopback, link-local, multicast, reserved or metadata-address space. A configured S3 endpoint may be a private MinIO hostname only when deployment explicitly marks that exact provider as controlled.

Materialization streams once into `PLATFORM_ASSET_STAGING_ROOT`, verifies size/checksum/MIME, preserves CRS/bounds/bands/acquisition/provenance metadata, passes the file through the existing V1 service adapter and always removes staging. Raster computation therefore does not issue random reads against an unstable public URL.

## Artifact publication

Only `SUCCEEDED` output is promoted. A valid service-relative artifact is streamed from the configured internal service, checksummed and copied to S3-compatible artifact storage. The public result contains `/artifacts/{artifact_id}` and `artifact:{artifact_id}`, never the internal URI. Every successful job also receives a durable JSON evidence artifact. Partial/cancelled/failed outputs are not registered.

Retention classes are `TEMP`, `CACHE`, `RESULT`, `EVIDENCE`. Promoted service output uses `RESULT`; the canonical result JSON uses `EVIDENCE`. Both carry `expires_at`. `scripts/purge_expired_artifacts.py` deletes an expired object first and its metadata second, retaining a failed row for retry. If artifact promotion fails partway, the Gateway removes every registered partial artifact before publishing `FAILED`.

## Source identity

Every Platform result provenance includes algorithm/tool/service IDs, repository, git commit, manifest fingerprint, V1 version, algorithm version, platform release, redacted input provenance, parameter snapshot/hash, output artifact identity and image digest when supplied by deployment. Paths and worktree names are never version identifiers.
