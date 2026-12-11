# CRS / Reproject Semantics (Unified)

This note defines the canonical behavior for similarly named raster export functions.

## Scope

- `file_utils.reproject_to_wgs84`
- `file_utils.save_machine_prescription_geotiff`
- `file_utils.save_preview_geotiff`
- `file_utils.save_float32_geotiff_for_dji`
- `rx_service.PrescriptionEngine` final export flow

## Canonical Rules

1. **Execution raster keeps agronomic values**
   - For machine execution, resampling must be `nearest`.
   - No smoothing in value domain.

2. **Preview raster is visualization-only**
   - Preview allows `bilinear` resampling.
   - Preview must never replace execution raster in task payload semantics.

3. **Reprojection is explicit, not implicit**
   - Only `reproject_to_wgs84` is responsible for CRS conversion to `EPSG:4326`.
   - Save/export helpers should preserve input CRS unless explicitly documented otherwise.

4. **Sidecar semantics are shared**
   - `.tfw` and `.prj` generation must use shared helpers (`save_tfw`, `save_prj`) to avoid drift.
   - `.prj` CRS must match GeoTIFF CRS metadata.

## Function Semantic Matrix

| Function | Reproject? | Target CRS | Resampling | Sidecar behavior |
|---|---|---|---|---|
| `file_utils.reproject_to_wgs84(..., is_discrete=False)` | Yes (explicit) | `EPSG:4326` | `bilinear` for continuous, `nearest` for discrete | Always writes `.tfw`; `.prj` from target CRS |
| `file_utils.save_machine_prescription_geotiff(...)` | No (preserve input CRS) | Same as input | `nearest` | Writes `.tfw`; `.prj` from effective output CRS |
| `file_utils.save_preview_geotiff(...)` | No (preserve input CRS) | Same as input | `bilinear` | Writes `.tfw`; `.prj` from effective output CRS |
| `file_utils.save_float32_geotiff_for_dji(...)` | No (alias behavior) | Same as input | `nearest` | Same as `save_machine_prescription_geotiff` |
| `rx_service.PrescriptionEngine` execution export (`prescription_tif_path`) | Yes (engine-level explicit reprojection) | `EPSG:4326` | `nearest` (execution-safe) | Uses shared `save_tfw` + `save_prj` |
| `rx_service.PrescriptionEngine` preview export (`preview_tif_path`) | No extra reprojection after execution layer | Inherits execution layer CRS (`EPSG:4326`) | `bilinear` via `save_preview_geotiff` | Uses `save_preview_geotiff` sidecar semantics |

## Naming and Behavior Unification

- Use `execution` terminology for machine-applied rasters (nearest + value-preserving).
- Use `preview` terminology for visualization rasters (bilinear + display-oriented).
- Use `reproject_*` naming only for functions that actually change CRS.
- Sidecar generation must always reuse `save_tfw` and `save_prj`; handwritten sidecars are forbidden.

## Rx Service Alignment

`rx_service` execution export now uses `save_tfw` + `save_prj` for sidecars, matching `file_utils` behavior and avoiding duplicated handwritten TFW/PRJ logic.

