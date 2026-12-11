# Algorithm Platform API Contract

Base URL is deployment-specific, for example `https://algorithms.example.internal`. Consumers use only this Gateway URL.

## Authentication and correlation

Every catalog, job, batch, result, cancel, artifact and metrics request requires:

```http
X-Consumer-ID: SMART_RICE | RICE_AGENT
X-API-Key: <consumer-specific secret>
X-Request-ID: <caller-generated UUID or stable request ID>
X-Trace-ID: <distributed trace ID>
```

The Gateway fails closed when service keys are absent. `/health`, `/ready` and `/version` do not require a secret so infrastructure can probe them. In production, readiness is `503` until authentication, durable paths, verifiable commit plus all six image digests, live artifact storage and all five internal algorithm health probes pass.

## Discovery and execution routes

| Method | Route | Meaning |
|---|---|---|
| GET | `/health` | process liveness |
| GET | `/ready` | dependency/config readiness |
| GET | `/version` | platform release and per-tool source identity |
| GET | `/algorithms` | five-tool catalog |
| GET | `/algorithms/{algorithm_key}` | one V1 manifest plus Platform routes |
| GET | `/algorithms/satellite_fertilization/provider-health` | STAC acquisition health; independent of cached computation readiness |
| POST | `/algorithms/{algorithm_key}/jobs` | submit one job |
| GET | `/jobs/{job_id}` | lifecycle/progress |
| GET | `/jobs/{job_id}/result` | terminal result/error |
| POST | `/jobs/{job_id}/cancel` | true cancellation request |
| POST | `/algorithms/{algorithm_key}/batches` | V1 batch; currently Cultivation only |
| GET | `/batches/{batch_id}` | batch lifecycle |
| GET | `/batches/{batch_id}/result` | terminal batch result/error |
| POST | `/batches/{batch_id}/cancel` | child-aware cancellation |
| GET | `/artifacts/{artifact_id}` | authenticated artifact stream |
| GET | `/metrics` | authenticated Prometheus text |

## Submit request

The request is Unified Tool Contract V1. A spatial input uses the extended V1 Asset Contract:

```json
{
  "tool_id": "satellite_fertilization",
  "context": {"field_id": "field-42", "season_id": "2026"},
  "inputs": [{
    "asset_id": "sentinel-scene-20260901",
    "asset_type": "SATELLITE_SCENE",
    "reference": "s3://canonical-inputs/field-42/scene.tif",
    "sha256": "<64 lowercase hex>",
    "size_bytes": 123456789,
    "content_type": "image/tiff",
    "crs": "EPSG:32650",
    "bounds": [0, 0, 1, 1],
    "bands": {"red": {"scale": 0.0001, "offset": 0.0}},
    "acquired_at": "2026-09-01T02:00:00Z",
    "provenance": {"provider": "earth-search", "collection": "sentinel-2-l2a"}
  }],
  "parameters": {"legacy_payload": {"crop_type": "rice"}},
  "execution": {"mode": "ASYNC", "idempotency_key": "smart-rice-field-42-20260901"}
}
```

An explicit Satellite provider request has no scene input and sets `parameters.legacy_payload.acquisition.mode=STAC`; it uses the existing acquisition route. A pre-acquired scene always uses the offline upload/computation route, so provider outage does not block cached computation.

Production does not accept local paths. Consumers upload or register the object first, calculate SHA-256, then submit its governed reference.

## Job response

```json
{
  "job_id": "uuid",
  "algorithm_key": "cultivation",
  "status": "QUEUED",
  "stage": "VALIDATING",
  "created_at": "2026-09-12T00:00:00Z",
  "started_at": null,
  "finished_at": null,
  "progress": 0,
  "error": null,
  "result_ref": "/jobs/uuid/result",
  "provenance": {},
  "consumer_id": "SMART_RICE",
  "request_id": "request-1",
  "trace_id": "trace-1",
  "cancel_requested": false
}
```

Submit returns `202`; an identical idempotent replay returns `200` and the original ID. Reusing the key with a different fingerprint returns `409 IDEMPOTENCY_CONFLICT`.

## Result, artifact and error

The result is the V1 result envelope with full Platform provenance. Artifact fields are:

`artifact_id`, `artifact_type`, `role`, `validity`, `size_bytes`, `checksum`, `content_type`, `object_ref`, `reference`, `created_at`, `expires_at`, `retention_class`, `provenance`.

Only `VALID` artifacts from a successful job are downloadable. Consumer isolation is enforced on status, result, cancel and artifact reads. Nonterminal result reads return HTTP 202. Failed/cancelled terminal reads return the stored V1 error body without converting it to success.

Stable error categories remain V1: `INVALID_INPUT`, `UNSUPPORTED_INPUT`, `MISSING_REQUIRED_PARAMETER`, `SCIENTIFIC_PRECONDITION_FAILED`, `RESOURCE_LIMIT`, `TEMP_STORAGE_INSUFFICIENT`, `MEMORY_LIMIT`, `WORKER_UNAVAILABLE`, `TIMEOUT`, `CANCELLED`, `INTERNAL_ERROR`.

`/version` exposes the Gateway digest and a per-tool `service_image_digests` map. Each production result records the algorithm service digest as `provenance.runtime_image_digest`; the Gateway digest remains separately visible as `provenance.gateway_image_digest`.

## Compatibility

Legacy `/api/external/*`, `/api/tool-contract/v1/*` and five service-local routes remain in place for staged migration. They are not the target production consumer surface.
