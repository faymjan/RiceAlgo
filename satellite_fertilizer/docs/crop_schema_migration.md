# Crop Schema Migration

This project now exposes a unified crop algorithm package in agronomy snapshots via `crop_schema`.

## Goal

- Keep the outer service shell unchanged.
- Move crop-specific logic to one schema package.
- Preserve compatibility for existing callers using legacy fields.

## New Snapshot Field

`get_agronomy_config_snapshot(...)` now returns:

- `crop_schema.crop_type`
- `crop_schema.stage_name`
- `crop_schema.stage_config`
- `crop_schema.thresholds`
- `crop_schema.algo`

`crop_schema.algo.*_policy` supports stage segments via `stage_segments`.

Example (`response_policy`):

```json
{
  "stage_segments": [
	{"dat_min": 0, "dat_max": 35, "early_gain": 0.78},
	{"dat_min": 35, "dat_max": 70, "peak_gain": 1.12}
  ],
  "curve": [
	{"dat_min": 0, "dat_max": 35, "gain": 0.78},
	{"dat_min": 35, "dat_max": 70, "gain": 1.12}
  ]
}
```

Policy resolution order in strategy layer:

1. Match `stage_segments` by `dat` (and optional `stages`) and merge into base policy.
2. For response calculation, use `curve` first.
3. If no curve segment matches, fall back to scalar gains (`early/peak/late` or `early/normal/late`).

In diagnostics, `response_policy.source` represents the final response source (`curve` or fallback), while `dat/stage/selected` still preserve stage-segment context.

## Compatibility Mirrors (still returned)

- `stage_params` mirrors `crop_schema.stage_config`
- `thresholds` mirrors `crop_schema.thresholds`
- `effective_thresholds` mirrors `crop_schema.thresholds`
- `crop_algo` mirrors `crop_schema.algo`

These fields remain for backward compatibility.

## Processing Read Priority

`processing.generate_nfoa_prescription(...)` reads in this order:

1. `crop_schema.*`
2. Legacy mirrors (`stage_params`, `thresholds`, `crop_algo`)

So old payloads still run.

## Suggested Migration Order

1. New code reads `crop_schema` only.
2. Existing code can stay on legacy mirrors temporarily.
3. After one or two release cycles, remove legacy mirrors.

## Quick Mapping

- old `stage_params` -> `crop_schema.stage_config`
- old `thresholds` -> `crop_schema.thresholds`
- old `crop_algo` -> `crop_schema.algo`

## Notes

- Strategy split (valid-mask/reference/response/execution) is already wired in processing.
- Wheat can use 3-zone or 5-zone execution through `crop_schema.algo.execution_policy`.

