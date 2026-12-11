# Algorithm Platform Secrets Contract

Production requires five independent secret values:

| Secret | Consumer |
|---|---|
| `SMART_RICE_PLATFORM_API_KEY` | Smart Rice to Gateway |
| `RICE_AGENT_PLATFORM_API_KEY` | Rice Agent to Gateway |
| `INTERNAL_ALGORITHM_API_KEY` | Gateway to internal algorithm services |
| `MINIO_ROOT_USER` | Gateway/MinIO object access identity |
| `MINIO_ROOT_PASSWORD` | Gateway/MinIO object access secret |

Inject these at runtime using the deployment secret manager or a root-readable environment file outside Git. `.env.algorithm-platform.production.example` contains placeholders only. Do not put a populated `.env` in the repository, image, Compose override, support ticket or log.

Rules:

- use at least 32 random bytes per API key and different values per trust boundary;
- rotate consumer keys independently; a brief dual-key window may be added through `PLATFORM_SERVICE_API_KEYS_JSON`, then remove the old key;
- never use signed URL query strings as log or durable display fields; persisted request metadata strips URL userinfo/query/fragment;
- internal service access remains on the isolated network and also requires `INTERNAL_ALGORITHM_API_KEY`;
- `/ready` fails in production when service auth/internal credential/storage/digest checks or live dependencies fail;
- legacy `/api/*` routes may remain for migration, but production middleware requires one of the consumer/legacy keys and never permits their development open mode;
- logging may contain consumer ID, request/trace/job IDs, artifact IDs and error code, never keys, signed URLs or raw sensitive input.

Rotation procedure: issue new value, update Gateway and the one consumer/service group, restart with health/readiness verification, revoke the old value, then scan logs and deployment history for accidental exposure.
