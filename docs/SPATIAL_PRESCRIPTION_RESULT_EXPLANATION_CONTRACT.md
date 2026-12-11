# Spatial prescription result explanation contract

This contract closes the user-input to machine-output loop for RGB, M3M, and Satellite without changing their public request schemas or prescription algorithms.

## Unit and value-source audit

| Tool | Internal agronomic unit chain | Final range/mean source | Execution-level source |
|---|---|---|---|
| RGB | target nitrogen is `kg N/ha`; fertilizer-product analysis is `kg product/ha` | existing bounded statistics for the final DJI machine GeoTIFF, exposed as `actual_*_rate_kg_per_mu` | exact `prescription_unique_values`/value counts of the final machine-rate layer |
| M3M | target nitrogen is `kg N/ha`; continuous and quantized fertilizer-product layers are `kg product/ha` | `dose_control.machine_execution`, populated by the persisted final DJI GeoTIFF read-back gate after the single divide-by-15 conversion | exact `machine_execution.unique_valid_values_kg_mu` from that persisted raster when discrete; continuous results are identified as continuous rather than presented as artificial levels |
| Satellite | nitrogen agronomy is `kg N/ha`; product control and quantized execution are `kg product/mu` | bounded window scan of the final WGS84 machine GeoTIFF after nearest-neighbour reprojection | exact finite unique values collected by that same final-raster window scan |

The final machine execution unit remains fertilizer product `kg/mu`. The UI may display `kg/ha`, using exactly `kg/mu * 15`, but the GeoTIFF/DJI artifact is unchanged.

Discrete cards enumerate the exact unique values returned for the final machine artifact. A continuous execution raster is labelled as continuous and reports its unique-value count when available; sampled values are never relabelled as discrete execution levels.

## Result card

All three pages load the same repo-owned renderer from `algorithm_runtime/web/fertilizer_result_card.js`. The card is titled **最终商品肥执行量** with the subtitle **用于处方图展示与变量施肥农机执行**. It displays:

- the submitted control mode, including the UI-only distinction between absolute range and relative percentage;
- the submitted baseline, percentages, and canonical user-allowed range when applicable;
- actual min, mean, and max from final machine execution data;
- exact discrete machine execution values, preserving non-three-level and all-same outputs;
- the selected display unit plus the equivalent secondary unit;
- a dynamic explanation and an explicit machine-unit statement.

The submission-time control snapshot is UI state only. It is not added to the algorithm request. If an older result has no snapshot, `USER_RANGE` is rendered as an absolute custom range using the existing backend `requested` metadata, so historical result payloads remain readable.

For reproducible local visual acceptance, each page can reopen an existing task through the backward-compatible `?task_id=<id>` UI query. This only calls the existing progress endpoint and does not add or alter an algorithm request field.

## Mean and memory definition

`MEAN_RATE_DEFINITION` is the area-weighted mean of valid final execution cells. On the current uniform output grids this is equivalent to the ordinary valid-pixel mean. NoData, NaN, and infinity are excluded. RGB and M3M reuse their already verified bounded machine-raster statistics; Satellite performs a bounded window scan and does not add a whole-raster copy.
