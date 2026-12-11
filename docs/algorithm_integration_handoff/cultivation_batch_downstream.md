# Cultivation batch downstream migration handoff

Canonical endpoint: `POST /api/v1/tools/cultivation/batches`; consume through `algorithm_runtime.tool_sdk_v1.UnifiedToolClient` rather than direct N-child loops. The full request, limits and error semantics are in `docs/CULTIVATION_BATCH_INVOCATION_CONTRACT_V1.md`.

## Smart Rice

Keep: farm/field authorization, `sampling_datasets` and soil-record ownership, user dataset choice, authoritative business preflight, business batch/history persistence and UI.

Migrate only after a separate downstream task: generic child scheduling, bounded canonical concurrency, cancel fan-out and generic result aggregation. Submit one frozen item per field, then retain `batch_id`, `task_id`, `result_id`, dataset checksum and field provenance in the existing Smart Rice records. Do not remove existing persistence before an idempotent replay/rollback plan is tested.

## Rice Agent

Keep: UI field selection, explicit selected dataset record, field-level business validation and Existing Result indexing.

Replace its future direct per-field canonical submit loop with `submit_batch`, poll with `get_batch`, render selected `field_results[]`, and forward cancel using `cancel_batch`. Existing Result reuse must match field id, season, sampling binding checksum, parameter hash and algorithm version; neither farm identity nor proximity is sufficient.

## Shared safety gate

Never send an incomplete item. If either business preflight or canonical preflight reports `BATCH_PREFLIGHT_FAILED`, do not silently submit the ready subset. Prompt the user to bind/fix a sample record or remove the explicit blocked field, then submit a new batch. Canonical does not query either downstream database and does not make sample selection decisions.
