# Rice Agent → Canonical Algorithm Platform Handoff

## Discovery and connection

Configure one Gateway URL with `X-Consumer-ID: RICE_AGENT`, a dedicated key, and request/trace IDs. Use `/algorithms` for tool discovery and the returned manifests for scientific role, schemas, limitations and routes. Phenology has `origin_type=EXTERNAL_BLACKBOX`; never describe its formulas as Canonical-owned or invent confidence.

## Orchestration

- submit one tool through `POST /algorithms/{algorithm_key}/jobs`;
- submit the governed Cultivation batch through `/batches` routes;
- poll one common lifecycle, forward user cancel to the common cancel route, and wait for a real terminal state;
- use retry flags/error category instead of tool-specific HTTP guesses;
- fetch artifacts only through authenticated stable refs and show source/provenance evidence.

The Agent must obtain user/business authority and farm/field/season context from its existing authorized sources. It may organize parameters but must not query Platform storage directly, select business sampling rows in the algorithm layer, or reproduce a formula/rule locally.

## Existing Result behavior

Preserve current `AdapterResult`/Existing Result ingestion, task history, visibility and evidence behavior. Map:

- Platform `job_id` → existing external task identifier;
- V1 `status/error/warnings` → existing status and retry UX;
- V1 `summary/metrics/domain_result` → existing sanitized result fields;
- governed artifacts → Existing Result artifact/evidence references;
- full Platform provenance → source identity shown to users and stored with the result.

Do not create a second Agent result model. Legacy parser fallback may remain for old results, but new results should prefer the Platform V1 envelope.

## Migration and rollback

1. switch discovery/readiness to Gateway;
2. implement the common client under the existing adapter registry;
3. canary Cultivation and Phenology, then spatial tools with object assets;
4. compare result ingestion and cancellation history;
5. retire per-tool base URLs only after the compatibility window.

Rollback by restoring the prior per-tool network adapter while leaving Existing Result records intact. Do not replay a non-idempotent submit; use the same Platform idempotency key to retrieve the original job.

`RICE_AGENT_HANDOFF_GATE=PASS`, `BREAKING_CHANGE_REQUIRED=NO`.
