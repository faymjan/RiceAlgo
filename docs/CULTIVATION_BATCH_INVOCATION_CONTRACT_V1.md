# Cultivation Canonical Batch Invocation Contract V1

状态：`IMPLEMENTED`（canonical contract）；真实多田块业务数据验收仍由 consumer 完成。

## Boundary

Canonical batch 属于 `rice-algorithms`，因为它协调的是已有 Cultivation child task 的提交、限流、状态、结果、artifact、provenance 和 V1 cancel。它不拥有 farm/field 授权、`sampling_datasets`、soil-sample 业务表或 UI 历史。

Smart Rice / Rice Agent 必须先完成权威业务 preflight，明确选择 dataset，并把每个 field 的实际算法输入冻结在 request 中。Canonical **不会**查询业务数据库、判断 point 的真实归属、自动选择最近/邻田 point、用默认 soil value 补齐、合并 sample pool、平均或做 IDW。当前单田块 primitive 没有新的 batch math；任何需要将多个原始点解析为 explicit algorithm input 的业务规则仍由 consumer 以可追溯方式完成。

## API and manifest

Cultivation manifest declares `capabilities=[single_task,cancel,batch]` and:

```json
{
  "batch": {
    "supported": true,
    "max_items": 100,
    "default_concurrency": 1,
    "max_concurrency": 1,
    "per_item_result": true,
    "per_item_cancel_semantics": true
  }
}
```

Routes are additive:

- `POST /api/v1/tools/cultivation/batches`
- `GET /api/v1/batches/{batch_id}`
- `GET /api/v1/batches/{batch_id}/result`
- `POST /api/v1/batches/{batch_id}/cancel`

Hub provides the non-executing V1 validation companion `POST /api/tool-contract/v1/tools/cultivation/normalize-batch`; it validates/normalizes only and never starts a child task.

Legacy `POST /api/full-plan/pdf/save`, progress, download and child cancel routes remain unchanged.

## Request

```json
{
  "batch_request_id": "consumer-request-id",
  "tool_id": "cultivation",
  "context": {"farm_id": "farm-1", "season_id": "2026-rice"},
  "execution": {"batch_item_concurrency": 1, "idempotency_key": "optional"},
  "client_metadata": {"caller": "smart-rice"},
  "items": [{
    "item_id": "field-a",
    "field_context": {"field_id": "field-a", "season_id": "2026-rice"},
    "inputs": {
      "sampling_binding": {
        "external_dataset_id": "dataset-a",
        "dataset_checksum": "sha256:...",
        "sampling_date": "2026-05-01",
        "points": [{
          "point_id": "point-a1",
          "field_id": "field-a",
          "values": {
            "organic_matter_g_per_kg": 28.5,
            "total_n_g_per_kg": 1.8,
            "alkali_hydrolyzable_n_mg_per_kg": 121,
            "available_p_mg_per_kg": 24,
            "available_k_mg_per_kg": 110
          }
        }]
      },
      "algorithm_input": {
        "externalSoil": {"organic_matter_g_per_kg": 28.5, "total_n_g_per_kg": 1.8},
        "soilTest": {"alkali_hydrolyzable_n_mg_per_kg": 121, "available_p_mg_per_kg": 24, "available_k_mg_per_kg": 110}
      }
    },
    "parameters": {"legacy_payload": {"targetYield": 900}}
  }]
}
```

`algorithm_input` is the only child calculation payload. It must contain explicit `externalSoil` and `soilTest` values required by the existing primitive. `sampling_binding.points` is independently validated and preserved in provenance; it is not silently transformed into a field average or substitute input.

## Preflight, execution and idempotency

Preflight verifies tool capability, `1..100` items, bounded concurrency, unique item IDs, field identity, complete binding, finite required point values, explicit frozen algorithm input, and no point reuse across distinct items. It rejects a point whose explicit `field_id` conflicts with its item. Any failure returns all reasons with `BATCH_PREFLIGHT_FAILED`; zero child tasks are started.

Fingerprint identity includes tool version, batch context, each item field identity, frozen input checksum, dataset checksum, parameters and execution concurrency. It never reuses a different field/dataset checksum/parameter result. A repeated accepted fingerprint returns the original batch id.

After preflight, the generic bounded executor calls the original Cultivation single-field async submit once per item. Default and hard concurrency are one because this LIGHT service has no accepted multi-process resource profile. There is no merged prescription or aggregate output in place of field results; any later increase must be a canonical resource-policy change with regression evidence.

## Lifecycle, result, artifacts and cancel

Top-level and item states remain V1: `PENDING`, `QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED`. The result's domain `batch_status` may be `SUCCEEDED`, `PARTIAL_FAILED`, `FAILED` or `CANCELLED`; `PARTIAL_FAILED` is not a new V1 top-level state.

Every `field_results[]` entry returns `item_id`, `field_id`, `status`, `task_id`, `result_id`, `summary`, `metrics`, `artifacts`, `warnings`, `error`, and provenance containing field/season, external dataset ID/checksum/date, sampling point IDs, frozen input checksum, parameter snapshot/hash, algorithm commit, V1 version and timestamp. Successful Cultivation children retain independent JSON and PDF artifacts.

Batch cancel sets the existing child cancellation state: not-started items become cancelled without submission; queued/running children are forwarded through the existing child cancel function; completed/failed children remain terminal; staging artifacts are not published. Repeated cancel is idempotent.

## Consumer responsibilities and handoff

Smart Rice retains authoritative dataset selection, business persistence, authorization, UI/history and its business preflight. It should migrate generic child scheduling, cancel fan-out and result aggregation to `UnifiedToolClient.submit_batch()` / `get_batch*()` / `cancel_batch()`, while retaining its existing history records as references to canonical batch/child IDs.

Rice Agent must prepare authoritative, per-field frozen inputs and call the same SDK methods. It must store canonical per-item provenance in Existing Result matching and must not loop over direct child task calls itself.

`REAL_MULTI_FIELD_BUSINESS_ACCEPTANCE=PENDING_DOWNSTREAM_REAL_DATA`: current business data facts report zero valid field datasets, so canonical tests use deterministic contract fixtures and do not claim a real farm acceptance.
