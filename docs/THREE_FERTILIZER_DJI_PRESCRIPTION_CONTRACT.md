# Three Fertilizer DJI Prescription Contract

Status date: 2026-08-11

This contract applies only to `rgb_fertilizer`, `uav_multispectral_fertilizer`, and
`satellite_fertilizer`. It standardizes the machine-output boundary without changing the
algorithms' agronomic kernels.

## Canonical rate contract

- `CANONICAL_PRESCRIPTION_OUTPUT_UNIT = "kg/mu"` (`公斤/亩` for human-facing labels).
- `PRESCRIPTION_MACHINE_RATE_SEMANTICS = "fertilizer_product"`.
- Pure nitrogen (`kg N/ha`) remains a diagnostic/agronomic quantity and is never written
  directly as a product-fertilizer machine rate.
- Direct conversions are `kg/mu = kg/ha / 15`, `kg/ha = kg/mu * 15`,
  `kg/mu = jin/mu * 0.5`, and `jin/mu = kg/mu * 2`.
- Conversion uses floating-point values at one output boundary. Machine values are not
  rounded, colorized, normalized to 0–255, or converted through an intermediate unit.
- Satellite's native execution result is already product `kg/mu`; its machine conversion is
  identity and must not divide by 15 again.

The three service-local `dji_prescription_contract.py` files are intentionally byte-identical.
They are mirrored locally because each algorithm is deployed as an independent service. A
contract test detects drift between the copies.

## Current unit matrix

| Algorithm | Agronomic/internal unit | Main user input | Main API/report output | Machine TIFF/package | Conversion boundary |
|---|---|---|---|---|---|
| RGB | pure N in `kg N/ha`; product fertilizer in `kg product/ha` | `Ns` in `kg N/ha`; existing product overrides remain `kg/ha` | product prescription in `kg/mu`; deprecated compatibility fields retain `kg/ha` | product fertilizer `kg/mu` | product `kg/ha` to `kg/mu`, exactly once immediately before machine export |
| UAV multispectral | pure N in `kg N/ha`; product execution rate in `kg product/ha` | USER_RANGE uses `min_kg_per_mu` / `max_kg_per_mu`; deprecated `*_jin_per_mu` accepted at the API boundary | product prescription in `kg/mu`; explicitly named compatibility fields retain `kg/ha` or `jin/mu` | product fertilizer `kg/mu` | product `kg/ha` to `kg/mu`, exactly once immediately before machine export |
| Satellite | N target in `kg N/ha`; product baseline and execution layers in `kg product/mu` | product baseline in `kg/mu` or N target in `kg N/ha` according to the existing mode | product prescription in `kg/mu`; compatibility product `kg/ha` is derived from canonical output | product fertilizer `kg/mu` | identity (`kg/mu` remains `kg/mu`) |

For UAV USER_RANGE, deprecated jin/mu inputs are converted to canonical kg/mu immediately.
Supplying canonical and deprecated inputs together is permitted only when the two ranges are
numerically equivalent; a conflict is rejected as `PARAM_INVALID`/HTTP 400.

## Machine GeoTIFF

Every quantitative machine prescription is:

- one band, `float32`;
- pixel value equal to the actual product-fertilizer rate in `kg/mu`;
- `NODATA = -9999.0` outside the valid prescription mask;
- finite and nonnegative for every valid pixel;
- georeferenced with a real CRS and non-identity affine transform;
- tagged with unit, `fertilizer_product` rate semantics, NODATA, and
  `NORMALIZED=false` (the pixel values are self-contained and do not depend on tags);
- accompanied by a same-basename `.tfw` using pixel-center world-file coordinates and a
  same-basename `.prj` equivalent to the TIFF CRS.

RGB and UAV retain their existing kg/ha analysis rasters as non-machine compatibility
artifacts and create a separate canonical machine TIFF. Satellite qualitative zone output is
tagged `HUMAN_PREVIEW`/`zone_id` and never receives a machine package.

## Georeference and resampling

- A CRS change is performed with Rasterio/GDAL `calculate_default_transform` and `reproject`;
  changing only the CRS label is forbidden.
- Nearest-neighbour resampling is used for the execution prescription so discrete agronomic
  rates do not acquire artificial intermediate values.
- Same-CRS pixel-count reduction derives the destination affine from the original width and
  height, preserving the complete source footprint.
- Synthetic EPSG:32650 tests verify same-CRS bounds and valid-mask centroid alignment, real
  EPSG:32650-to-EPSG:4326 transformed bounds and centroid alignment, and reject missing CRS or
  identity transforms. TFW checks explicitly include the half-pixel center convention.

## DJI package and fail-closed validation

Supported import mode: `AGRAS_MICROSD_THIRD_PARTY_PRESCRIPTION`.

The downloaded ZIP expands directly to:

```text
DJI/
  RX/
    <safe_ascii_basename>.tif
    <safe_ascii_basename>.tfw
    <safe_ascii_basename>.prj
```

The package contains exactly these three members. The validator rejects path traversal,
absolute/drive paths, CRC failures, extra or ambiguous TIFFs, unsafe basenames, missing or
mismatched sidecars, absent CRS, identity transforms, wrong band count/dtype/NODATA/unit/rate
semantics, non-finite or negative values, and empty prescriptions. PNG/JPG previews, source
imagery, kg/ha analysis rasters, and proprietary guessed mission files are excluded.

## Total fertilizer

Total product fertilizer is accumulated only over the valid prescription mask. It follows
`sum(rate_kg_per_mu(pixel) * pixel_area_mu)` (or the existing mathematically equivalent
equal-area form), never the raster bounding-box area unless that complete footprint is valid.

## Compatibility and limitations

- Legacy fields are compatibility-only and are derived from the canonical result; they are
  not independent machine inputs.
- `kg/667m²` text is not normalized by string inference.
- No proprietary DJI mission format is generated.
- Model/firmware-specific acceptance of this documented `DJI/RX` third-party prescription
  mode remains subject to the user's physical Agras import test.
- The 927 MB RGB task, 963 MB M3M task, external Satellite task, unresolved M3M band mapping,
  and physical DJI import were not run or changed in this work.
