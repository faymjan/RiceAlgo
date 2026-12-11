# Algorithm Platform Deployment Runbook

This runbook prepares a deployment; this change does not deploy or SSH to a server.

## 1. Freeze a release

Use a merged `origin/main` commit, assign an immutable `PLATFORM_RELEASE`, generate secrets outside Git and copy `.env.algorithm-platform.production.example` to a protected deployment location. Resolve `ALGORITHM_PLATFORM_PYTHON_IMAGE` to an approved `name@sha256:digest`; production Compose refuses an omitted value. Record the exact base image and built image digests. A moving `main` is not a release.

## 2. Preflight

```bash
git rev-parse HEAD
docker version
docker compose --env-file /secure/rice-platform.env -f docker-compose.algorithm-platform.production.yml config --quiet
python scripts/generate_platform_openapi.py --check
python -m pytest -q algorithm_hub/tests algorithm_runtime/tests
```

Verify at least 16 GiB RAM and 100 GiB free dedicated SSD/NVMe for the standard single-heavy-job profile. Verify the persistent volume backup target, DNS/TLS for the ingress, object bucket policy, and optional STAC provider without a personal VPN. Do not proceed if `/ready` will be bypassed.

## 3. Build and identify images

```bash
docker compose --env-file /secure/rice-platform.env -f docker-compose.algorithm-platform.production.yml build --pull
docker image inspect rice-algorithm-platform-gateway:${PLATFORM_RELEASE} --format '{{json .RepoDigests}}'
```

Set `PLATFORM_GATEWAY_IMAGE_DIGEST`, `CULTIVATION_IMAGE_DIGEST`, `RGB_IMAGE_DIGEST`, `M3M_IMAGE_DIGEST`, `SATELLITE_IMAGE_DIGEST` and `PHENOLOGY_ADAPTER_IMAGE_DIGEST` to their immutable digests before the final rollout. `/ready` remains closed if any is absent. CI builds all six images; a local machine without Docker records `CONTAINER_BUILD_ENV_UNAVAILABLE` rather than a false pass.

## 4. Start dependencies and platform

```bash
docker compose --env-file /secure/rice-platform.env -f docker-compose.algorithm-platform.production.yml up -d redis minio minio-init
docker compose --env-file /secure/rice-platform.env -f docker-compose.algorithm-platform.production.yml up -d cultivation rgb m3m m3m-worker satellite satellite-worker phenology
docker compose --env-file /secure/rice-platform.env -f docker-compose.algorithm-platform.production.yml up -d gateway
```

Keep the Gateway host binding on loopback and terminate public TLS/authenticated network access at the infrastructure ingress. Never publish internal service, Redis or MinIO ports.

## 5. Smoke gates

Check `/health`, `/ready`, `/version`, authenticated `/algorithms`, an unauthorized request, one light Cultivation task, contract submissions for RGB/M3M/Satellite, batch preflight, real cancellation, invalid input and artifact download. Restart Gateway during an accepted mock/representative job and verify recovery. Stop the STAC provider path and run a Satellite job with a pre-acquired `SATELLITE_SCENE` object; it must compute without internet. Run `satellite_fertilizer/tests/test_stac_radiometry.py` to guard scale/offset.

Inspect structured logs by request/trace/job ID and confirm no secret or signed URL appears. Confirm object metadata SHA-256 and expiry. Do not use giant real datasets unless execution core changed or targeted regression indicates risk.

## 6. Retention maintenance

Compose runs one `artifact-retention` process daily by default, using the same metadata mount and object-storage credentials as Gateway. Before first activation or after a restore, run its dry-run form and alert on any nonzero exit.

```bash
python -m algorithm_runtime.artifact_retention --dry-run
python -m algorithm_runtime.artifact_retention
```

The executor deletes the object before deleting its metadata and leaves failed rows eligible for retry. `RESULT` defaults to 30 days and `EVIDENCE` to 90 days; changes require an approved retention policy and downstream review.

## 7. Rollout order

1. deploy Platform alongside old service-local routes;
2. migrate Rice Agent read/discovery and one noncritical job path;
3. migrate Smart Rice through its thin adapter;
4. observe error/cancel/artifact/provenance metrics;
5. disable downstream algorithm copies only in their own repositories;
6. retire direct routes after both consumers complete their compatibility windows.

No simultaneous consumer outage is required.

## Rollback

Stop new Platform submissions at ingress, allow or explicitly cancel in-flight work, restore the prior immutable Gateway/service image set and keep the same metadata/object volumes. Consumers may switch to their still-supported direct V1 adapter during the migration window. Never roll the metadata database backward by deleting new rows. If schema incompatibility is suspected, restore a copied volume into an isolated environment and verify before switching traffic.
