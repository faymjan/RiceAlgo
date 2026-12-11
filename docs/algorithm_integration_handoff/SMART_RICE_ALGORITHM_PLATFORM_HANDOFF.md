# Smart Rice → Canonical Algorithm Platform Handoff

## Target connection

Configure one Gateway base URL, `X-Consumer-ID: SMART_RICE`, its dedicated API key, and stable request/trace IDs. Discover release/tools from `/version` and `/algorithms`; do not pin a worktree path or infer production from `main`.

## Adapter mapping

| Current adapter action | Target |
|---|---|
| per-service health/version/manifest | `/ready`, `/version`, `/algorithms/{algorithm_key}` |
| direct JSON/multipart submit | `POST /algorithms/{algorithm_key}/jobs` |
| direct `/api/progress/{task_id}` | `GET /jobs/{job_id}` |
| direct cancel | `POST /jobs/{job_id}/cancel` |
| local/service download path | authenticated `/artifacts/{artifact_id}` |
| Cultivation batch | `POST /algorithms/cultivation/batches` and common batch routes |

Keep all existing field/farm/season/sampling authorization and data preparation in Smart Rice. For file algorithms, Smart Rice uploads/registers the object and submits the Asset Contract (`asset_id`, object reference, SHA-256, size, MIME, CRS, bounds, bands, acquisition time and provenance). It must not send `E:\...`, `/srv/...` or another client/server local path.

Use a deterministic idempotency key for the same business operation. Store the returned Platform job ID alongside the Smart Rice task record. Continue persisting the business result and GIS publication state in Smart Rice; do not query or write the Platform metadata database directly.

## Result and errors

Consume the six existing V1 states. Treat HTTP 202 from the result route as nonterminal. On success, accept only `VALID` artifacts of the expected role/type, verify checksum during materialization, and retain the full provenance. Resource errors require configuration/free-space change and are not ordinary retries. A cancellation is final only after Platform status is `CANCELLED`; a late cancel may correctly return an already terminal success.

## Rollout

1. add a Platform client behind a Smart Rice feature flag;
2. validate discovery and one Cultivation task;
3. switch RGB/M3M/Satellite to object input and stable artifacts;
4. compare business results against the existing adapter without duplicating formulas;
5. stop embedding/directly exposing algorithm services;
6. in a separate Smart Rice change, disable/delete historical algorithm copies after acceptance.

Rollback the flag to the still-supported direct V1 adapter during the compatibility window. Keep Platform-created jobs queryable and do not delete them during rollback. No coordinated Rice Agent outage is required.

`SMART_RICE_HANDOFF_GATE=PASS`, `BREAKING_CHANGE_REQUIRED=NO`.
