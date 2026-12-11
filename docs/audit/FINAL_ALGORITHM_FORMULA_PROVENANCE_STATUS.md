# Final algorithm formula/provenance status — 2026-08-27

## Decision

The functional closure is **PASS**. RGB now treats the Shu et al. AGB regression as `g/m²` and converts it with `×0.01` before the `W (t/ha)` critical-N curve. The 927 MB acceptance completed with 55 valid artifacts, 3042.105 MiB peak RSS, 70.250 MiB temporary-disk peak, cleanup PASS, and an unchanged machine-raster geometry/mask contract.

The scientific closure is **PARTIAL**, deliberately not PASS. AGB is now source- and unit-verified, but RGB PNC/`pnc_scale=10` and the composite dose chain still require replacement or field calibration. M3M and Satellite have sourced observable/index concepts but project-specific response parameters. Cultivation is an empirical rule system with a few verified unit/evapotranspiration components. Phenology remains a provider-owned external black box.

## Functional evidence

- Production fix commit: `76d80755b1f84dae64da8b6b1665cd4d02f5f8f6`.
- RGB real old→new DJI mean: `45.001560 → 22.506189 kg product/mu`; all 676,895 valid values changed as expected.
- Shape, CRS, transform, bounds, dtype, nodata and valid mask are exactly unchanged; spatial Pearson correlation is `0.999999999999`.
- New RGB NNI range: `0.748840–0.970754`; machine rate range: `19.222925–25.627321 kg product/mu`.
- M3M prior P0 real rerun: exit 0, 17 valid artifacts, 3466.613 MiB peak RSS; current regression suite passed.
- Satellite STAC scale/offset and legacy rank/tie guards passed current regression.

## Thesis-safe roles

| Algorithm | Role | Safe statement | Prohibited overclaim |
|---|---|---|---|
| RGB | `LIMITED_EMPIRICAL_METHOD` | Exact Shu AGB formula/unit plus clearly labelled project PNC/Nr chain | validated end-to-end RGB nitrogen prescription model |
| M3M | `LIMITED_EMPIRICAL_METHOD` | sourced indices/SI concept plus locally uncalibrated response | validated rice dose response |
| Satellite | `ENGINEERING_TOOL_CASE` | official radiometry + sourced indices + engineering prescription transform | literature-backed 0.98/rank/conservation agronomy |
| Cultivation | `LIMITED_EMPIRICAL_METHOD` | rule-system implementation with explicit empirical defaults | all recommendations are literature-validated |
| Phenology | `EXTERNAL_BLACK_BOX_TOOL` | provider, version, I/O and observed validation status | repository-verified internal scientific formulas |

## Formula boundaries

- Safe scientific/official components include the Shu AGB regression in its source scope, ExG/VARI/NDVI/NDRE/OSAVI definitions with their actual crop/sensor limitations, the Fu japonica critical-N curve with its domain limitation, Sentinel-2/STAC radiometry, and FAO-56 Hargreaves/Ra equations.
- `kg/ha↔kg/mu`, `g/m²↔t/ha`, nutrient mass-fraction conversion, rounding conservation and artifact resampling are conversions/engineering—not scientific innovations.
- Cluster/quantile, Gaussian, resize, legacy quicksort tie order, 0.98 rollback, conservation and quantization are engineering rules.
- RGB PNC/scale, M3M response coefficients/stage thresholds, Satellite `R_product`/stage response and most Cultivation constants need local calibration/ground truth.
- RGB PNC/composite chain and Cultivation TTMN double-exponential are marked `REPLACE_REQUIRED` if they are to serve as thesis core scientific methods.

## Evidence files

- `FINAL_ALGORITHM_FORMULA_PROVENANCE_MATRIX.csv`: complete item-level classification.
- `FINAL_ALGORITHM_PARAMETER_CLASSIFICATION.csv`: parameter-only governance view.
- `FINAL_ALGORITHM_UNRESOLVED_DECISIONS.txt`: every partial/empirical/black-box/replacement decision.
- Thesis evidence mirrors the matrix and adds a deduplicated source registry and writing boundaries.

## Machine-readable summary

```text
FINAL_ALGORITHM_SCIENTIFIC_CLOSURE_STATUS=PARTIAL
FUNCTIONAL_CLOSURE_STATUS=PASS
RGB_AGB_UNIT_FIX=PASS
RGB_REAL_ACCEPTANCE_AFTER_FIX=PASS
M3M_FUNCTIONAL_STATUS=PASS
SATELLITE_FUNCTIONAL_STATUS=PASS
TOTAL_FORMULA_ITEMS=80
VERIFIED_COUNT=7
PARTIALLY_VERIFIED_COUNT=13
EMPIRICAL_NEEDS_CALIBRATION_COUNT=21
ENGINEERING_RULE_COUNT=15
OFFICIAL_STANDARD_COUNT=3
UNIT_CONVERSION_COUNT=9
EXTERNAL_BLACK_BOX_COUNT=8
CONFLICT_COUNT=0
NOT_VERIFIED_COUNT=0
REPLACE_REQUIRED_COUNT=4
RGB_FINAL_PROVENANCE_STATUS=PARTIAL_AGB_VERIFIED_PNC_CHAIN_REPLACE_OR_RECALIBRATE
RGB_THESIS_ROLE=LIMITED_EMPIRICAL_METHOD
RGB_RECALIBRATION_REQUIRED=YES
RGB_REPLACEMENT_REQUIRED=YES_PNC_AND_COMPOSITE_CHAIN
M3M_FINAL_PROVENANCE_STATUS=PARTIALLY_SOURCED_EMPIRICAL_MODEL
M3M_THESIS_ROLE=LIMITED_EMPIRICAL_METHOD
M3M_RECALIBRATION_REQUIRED=YES
M3M_REPLACEMENT_REQUIRED=NO
SATELLITE_FINAL_PROVENANCE_STATUS=PARTIALLY_SOURCED_ENGINEERING_PRESCRIPTION_MODEL
SATELLITE_THESIS_ROLE=ENGINEERING_TOOL_CASE
SATELLITE_RECALIBRATION_REQUIRED=YES_FOR_R_PRODUCT_STAGE_RESPONSE
SATELLITE_REPLACEMENT_REQUIRED=NO
CULTIVATION_FINAL_PROVENANCE_STATUS=EMPIRICAL_RULE_SYSTEM_WITH_VERIFIED_UNIT_AND_ET_COMPONENTS
PHENOLOGY_FINAL_PROVENANCE_STATUS=EXTERNAL_BLACK_BOX
THESIS_CORE_METHOD_SAFE=PARTIAL
THESIS_ALGORITHM_METHOD_MATRIX_READY=YES
THESIS_FORMULA_SOURCE_REGISTRY_READY=YES
UNRESOLVED_MODEL_DECISIONS_READY=YES
PRODUCTION_ALGORITHM_CHANGED=YES_RGB_AGB_UNIT_ONLY
PUBLIC_API_CHANGED=NO
RESULT_SCHEMA_CHANGED=NO
FULL_TEST_SUITE=PASS_RUNTIME_173_RGB_93_M3M_177_SATELLITE_295_CULTIVATION_170_PHENOLOGY_12_ROOT_3_SCRIPTS_29
```
