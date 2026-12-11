# Algorithm Model Governance Status — 2026-08-27

## Decision

This document records a model-governance decision, not a production algorithm change. The audited behavior is frozen at commit `f68bd7f0f2d8f33e28183f57e52d3063badfad2d`.

`ALGORITHM_MODEL_GOVERNANCE_DECISION=PASS`

The decision process is complete even though the scientific status is not uniformly positive: RGB is unsafe for scientific use in its current implementation, while M3M and Satellite remain partially sourced empirical/engineering models.

| Algorithm | Implementation correctness | Scientific provenance | Model governance | Thesis role | Production role | Revalidation requirement |
|---|---|---|---|---|---|---|
| RGB | Existing regression tests describe the frozen behavior, but the behavior conflicts with the recovered AGB source unit | AGB formula verified; active AGB unit conversion conflicts; PNC and scale unresolved; Nr general form partial | `UNSAFE_FOR_SCIENTIFIC_USE` | `EXCLUDE_FROM_FORMAL_ALGORITHM_VALIDATION`; may be shown only as an explicitly labelled engineering tool case | `LEGACY_COMPATIBILITY_ONLY_NOT_SCIENTIFICALLY_VALIDATED` | Correct unit chain in a separately approved phase; recover or recalibrate PNC; rerun all RGB quantitative results against ground truth |
| M3M | `PASS` at the frozen source commit | Partial | `PARTIALLY_SOURCED_EMPIRICAL_MODEL` | `YES_WITH_LIMITATIONS` / limited empirical method | Retain with explicit parameter provenance limits | Validate `Ns`, stage thresholds and response coefficients with local agronomic data |
| Satellite | `PASS` for the guarded implementation at the frozen source commit | Radiometry verified; prescription transform partial | `PARTIALLY_SOURCED_ENGINEERING_PRESCRIPTION_MODEL` | `ENGINEERING_TOOL_CASE` with scientific input and engineering transformation described separately | Retain with engineering-rule labels and guarded legacy behavior | Validate `R_product`, stage gains and response parameters; do not present the 0.98/tie path as agronomic theory |

## Recovery and archaeology scope

- Branch: `codex/bounded-memory-raster-runtime-20260826`.
- Source HEAD: `f68bd7f0f2d8f33e28183f57e52d3063badfad2d`.
- Earliest reachable repository commit: `d6e6caaf72d5855ba60623b8a94f7df58b24175f`, authored 2026-05-23, `Initial rice algorithms repository`.
- No repository tags and no older reachable branch containing the formula history were found.
- `git log --all -S` for `705.61`, `0.447`, `9.82` and `3.57` leads to that initial import. No deleted/renamed predecessor carrying an earlier citation was recovered.
- Cross-project read-only searches found later copies or forwarding parameters in `rice_agent_system`, `Ashanghai/smart-rice`, and `rice_master_thesis`; none predates the recoverable pre-Git design asset described below.

The decisive pre-Git asset is `rgb_fertilizer/reference.docx`. It is also present byte-for-byte in `rice-algorithms.zip` as `rgb_fertilizer/reference.docx` (SHA-256 `A5619ED8FCE1622AF080B3C0BAC1EC272C9E0F578C29CB35275B9CC9CB33D474`). The DOCX internal metadata reports creation on 2024-11-26 and modification on 2025-05-30; the package entry is timestamped 2025-06-04. This makes it the earliest recoverable project occurrence, not proof of original authorship.

`ORIGINAL_COMMENT_OR_COMMIT_CONTEXT=PRE_GIT_SMART_RICE_SYSTEM_DESIGN_DOC_EQUATIONS_2-24_TO_2-30; INITIAL_GIT_IMPORT_REMOVED_CITATION_CONTEXT_AND_ALREADY_CONTAINED_CONFLICTING_UNIT_AND_SCALE_COMMENTS`

## RGB formula archaeology

### AGB

`RGB_AGB_FIRST_KNOWN_PROJECT_OCCURRENCE=rgb_fertilizer/reference.docx, page 2, equation (2-24), pre-Git design asset created 2024-11-26 and modified 2025-05-30`

The design asset states:

`AGB = 705.61 x² - 3450.2 x + 1364.8`

It attributes the formula to Shu et al. (2022) and explicitly labels AGB as `g/m²`. The original paper has now been inspected:

- Shu Shifu, Li Yanda, Cao Zhongsheng, et al., “基于无人机图像的水稻地上部生物量估算”, *福建农业学报* 37(7), 824–832 (2022), DOI [`10.19303/j.issn.1008-0384.2022.007.002`](https://www.fjnyxb.cn/cn/article/pdf/preview/10.19303/j.issn.1008-0384.2022.007.002.pdf).
- Table 2, journal page 828, gives the whole-growth-period `r-b` quadratic with exactly `705.61`, `-3450.2`, and `1364.8`.
- The table and measured biomass values use `g/m²`; validation RMSE is `24.65 g/m²`, with `R²=0.8614` for the whole-period single-index model.
- The experiment covered two rice varieties, four nitrogen levels, and tillering, booting and full-heading observations acquired with a UAV digital camera. This is a calibrated empirical regression, not a crop/sensor/region-independent physical law.

The same coefficients first enter Git in the initial commit. That import already contains incompatible interpretations:

- Active RGB: `rgb_fertilizer/processing.py:70-95` declares the polynomial output `kg/ha` and converts it with `AGB / 1000` to `t/ha`.
- Retained, non-active M3M helper: `uav_multispectral_fertilizer/processing.py:236-263` declares `g/m²` and converts it with `AGB * 0.01` to `t/ha`.
- A retained Satellite helper carries the same `g/m²` interpretation.

The primary paper proves that the latter unit direction is the source-consistent one.

### PNC

`RGB_PNC_FIRST_KNOWN_PROJECT_OCCURRENCE=rgb_fertilizer/reference.docx, page 2, equation (2-25), pre-Git design asset`

The asset gives:

`PNC = 0.447 ExG² - 0.0954 ExG + 0.1401`

and attributes it only as “叶春（2023）”. It does not state the PNC output unit, a title, DOI, page, table, calibration population, or a reason for multiplying the output by 10. Searches located Ye et al. (2020), “基于RGB颜色空间的早稻氮素营养监测研究”, *中国农业大学学报* 25(8):25–34, but its accessible primary metadata emphasizes `INT`, regression/BP models, LNC and LNA; it does not verify the exact ExG polynomial. The 2023 Ye publication located in the same institutional repository uses an LBPHSV+ResNet50 model, not this quadratic. Therefore the polynomial remains project-attributed but not source-verified.

The exact coefficients first enter Git in the initial import. That same snapshot contains mutually incompatible scale hypotheses: production-facing functions default to `pnc_scale=10`, while `rgb_fertilizer/config.py` defaults to `1000`. No earlier commit explains either number.

### Nr / DAT

`RGB_NR_FIRST_KNOWN_PROJECT_OCCURRENCE=rgb_fertilizer/reference.docx, page 3, equations (2-29) and (2-30), pre-Git design asset`

The asset explicitly writes:

`N = (9.82 DAT - 82.39)(1 - NNI)`

`Nr = Ns + N`

and attributes the relationship to Wang et al. (2020). It defines `N` as nitrogen deficit (`kg N/ha`), `Nr` as target nitrogen rate (`kg N/ha`) and `DAT` as days after transplanting. The original paper is Yuan Wang et al., “Development of a model using the nitrogen nutrition index to estimate in-season rice nitrogen requirement”, *Field Crops Research* 245:107664, DOI [`10.1016/j.fcr.2019.107664`](https://doi.org/10.1016/j.fcr.2019.107664). Publicly inspectable primary metadata confirms rice, NNI, DAT, nitrogen recovery efficiency, six varieties in eastern China, and the model concept, but did not expose the exact coefficient equation. Consequently:

- General `9.82/82.39`: exact project transcription recovered, but primary exact-coefficient verification remains incomplete.
- `indica=10.5/85` and `japonica=8.9/75`: first recoverable occurrence is the initial Git import; no source was found.

`RGB_NR_DAT_EXACT_COEFFICIENT_PROVENANCE=PARTIALLY_VERIFIED_FORM_AND_PROJECT_TRANSCRIPTION_ONLY`

## AGB unit conflict resolution

The source chain is unambiguous:

`r-b (dimensionless) → polynomial AGB (g/m²) → ×0.01 → W (t/ha) → Nc=3.57·W^-0.31 (%)`

The active chain is:

`r-b → same numeric polynomial labelled kg/ha → ÷1000 → W (t/ha) → Nc`

Because `1 g/m² = 10 kg/ha`, active RGB passes a dry-matter value ten times too small into the critical-N curve. For the same positive polynomial value, active `Nc` becomes `10^0.31 = 2.0417379` times the source-consistent `Nc`; the resulting NNI is about `1/2.0417379` of the source-consistent value before clipping.

Illustrative audit point (not a replacement validation): `r-b=-0.1`, `ExG=0.5`, `Ns=100 kg N/ha`, `DAT=50`, `pnc_scale=10`:

| Step | Current active interpretation | Source-unit interpretation |
|---|---:|---:|
| Polynomial AGB numeric value | 1716.8761 | 1716.8761 |
| W passed to Nc | 1.7168761 t/ha | 17.168761 t/ha |
| Nc | 3.019250% | 1.478765% |
| Assumed PNC after unverified ×10 | 2.0415% | 2.0415% |
| NNI | 0.676161 | 1.380544 |
| Raw Nr before final non-negative clip | 232.3238 kg N/ha | -55.4941 kg N/ha |
| Final Nr | 232.3238 kg N/ha | 0 kg N/ha |

This demonstrates material downstream sensitivity. It is not evidence that the source regression transfers to every current scene; the paper's calibration domain still governs applicability.

`RGB_AGB_UNIT_KG_HA_PLAUSIBILITY=NUMERICALLY_POSSIBLE_IN_ISOLATION_BUT_SOURCE_CONTRADICTED`

`RGB_AGB_UNIT_G_M2_PLAUSIBILITY=PRIMARY_SOURCE_VERIFIED_WITHIN_ORIGINAL_CALIBRATION_DOMAIN`

`RGB_AGB_UNIT_CONFLICT_RESOLUTION=SOURCE_OUTPUT_IS_G_PER_M2; CURRENT_ACTIVE_KG_PER_HA_INTERPRETATION_IS_WRONG`

`RGB_AGB_UNIT_RESOLUTION_CONFIDENCE=HIGH_PRIMARY_PAPER_EXACT_FORMULA_TABLE_AND_UNIT`

## PNC ×10 decision

Recovered evidence does not support classifying `pnc_scale=10` as any standard unit conversion:

- `% → g/kg` is numerically ×10, but NNI requires numerator and denominator in the same concentration unit. The current denominator `Nc` is percent, so converting only PNC to `g/kg` would be dimensionally invalid.
- fraction → percent is ×100, not ×10.
- `g/m² ↔ kg/ha` applies to areal mass, not plant nitrogen concentration.
- The project DOCX states the PNC polynomial but does not state its output unit or any ×10 operation.
- The initial import contains both 10 and 1000 defaults, showing unresolved historical scale assumptions rather than a stable unit contract.

The least overclaiming classification is that ×10 is an unrecovered project empirical/decimal scale. It may have been intended to map a regression output around `0.14–0.20` to percent PNC around `1.4–2.0%`, but this is an inference, not source proof.

`RGB_PNC_RAW_UNIT=NOT_STATED_BY_RECOVERED_SOURCE`

`RGB_PNC_FINAL_UNIT=ASSUMED_PERCENT_AFTER_UNVERIFIED_SCALE`

`RGB_PNC_SCALE_10_MEANING=PROJECT_EMPIRICAL_DECIMAL_SCALE_INFERRED_NOT_A_PROVEN_UNIT_CONVERSION`

`RGB_PNC_SCALE_10_STATUS=NOT_VERIFIED_WITH_CONFLICTING_LEGACY_DEFAULTS_10_AND_1000`

## Governance decisions

### RGB

The AGB primary source is now located, but it proves a material active-code unit error. PNC provenance/scale remains unresolved; optional reuse of the AGB polynomial with `g-r` and of the PNC polynomial with VARI is outside the located source model; variety-specific Nr coefficients are unsourced. Therefore this is not merely a legacy model with incomplete citations.

`RGB_MODEL_GOVERNANCE=UNSAFE_FOR_SCIENTIFIC_USE`

`RGB_THESIS_ROLE=EXCLUDE_FROM_FORMAL_ALGORITHM_VALIDATION`

The UI/service may still be discussed as an engineering integration case only if the thesis explicitly labels the current RGB agronomic output as non-validated and excludes its quantitative results from scientific claims.

`RGB_PRODUCTION_ROLE=LEGACY_COMPATIBILITY_ONLY_NOT_SCIENTIFICALLY_VALIDATED`

`RGB_REQUIRES_RECALIBRATION=YES`

`RGB_REQUIRES_NEW_FIELD_DATA=YES`

The only possible way to reduce that requirement is to recover the original PNC calibration data, complete unit contract and a representative validation set of sufficient quality; no such assets were found in this audit.

Future work requires a separately approved fix decision. At minimum it must define the AGB unit correction, decide whether the source model's calibration domain fits the product, replace/recover and validate the PNC mapping, resolve the 10/1000 defaults, and invalidate/rerun affected RGB quantitative results.

### M3M

The active M3M method does not use the retained RGB AGB/PNC helpers. Its vegetation-index and sufficiency/reference concepts have literature support, while `Ns`, response coefficients and stage thresholds remain empirical/unverified. Resize, Gaussian filtering, MiniBatchKMeans and bounded-memory scheduling are engineering implementation rules.

`M3M_MODEL_GOVERNANCE=PARTIALLY_SOURCED_EMPIRICAL_MODEL`

`M3M_THESIS_ROLE=YES_WITH_LIMITATIONS`

`M3M_REMAINING_AGRONOMIC_GAPS=NS_MEANING_AND_CALIBRATION; RESPONSE_COEFFICIENTS; STAGE_THRESHOLDS; LOCAL_VALIDATION_DOMAIN`

### Satellite

Sentinel-2 radiometry is officially sourced and the VI/sufficiency-index concept is partially supported. `R_product`, stage gains and exact response rules remain project parameters. Rank transformation, reference selection implementation, conservation/reconciliation, smoothing, quantization, the 0.98 guard and NumPy tie compatibility are engineering constraints unless separately calibrated and documented.

`SATELLITE_MODEL_GOVERNANCE=PARTIALLY_SOURCED_ENGINEERING_PRESCRIPTION_MODEL`

`SATELLITE_THESIS_ROLE=ENGINEERING_TOOL_CASE_WITH_SCIENTIFIC_INPUT_AND_ENGINEERING_TRANSFORM_SEPARATED`

`SATELLITE_REMAINING_AGRONOMIC_GAPS=R_PRODUCT; STAGE_GAINS; EXACT_RESPONSE_PARAMETERS; LOCAL_REFERENCE_AND_CONSERVATION_VALIDATION`

## Downstream and change boundary

This governance pass changes documentation only. It does not alter requests, results, machine artifacts, units or algorithm behavior. Rice Agent and Smart Rice need no algorithm-code resync for this documentation-only decision. Thesis evidence must be refreshed, and formal thesis text must not promote RGB to a validated core method until a later scientific fix and validation phase succeeds.

`RICE_AGENT_RESYNC_REQUIRED=NO`

`SMART_RICE_RESYNC_REQUIRED=NO`

`THESIS_EVIDENCE_REFRESH_REQUIRED=YES`

`PRODUCTION_ALGORITHM_CHANGED=NO`

`PUBLIC_API_CHANGED=NO`

`RESULT_SCHEMA_CHANGED=NO`

## Machine-readable summary

```text
ALGORITHM_MODEL_GOVERNANCE_DECISION=PASS
SOURCE_ALGORITHM_COMMIT=f68bd7f0f2d8f33e28183f57e52d3063badfad2d
RGB_AGB_FIRST_KNOWN_PROJECT_OCCURRENCE=rgb_fertilizer/reference.docx_PAGE_2_EQ_2-24_PRE_GIT_ASSET
RGB_PNC_FIRST_KNOWN_PROJECT_OCCURRENCE=rgb_fertilizer/reference.docx_PAGE_2_EQ_2-25_PRE_GIT_ASSET
RGB_NR_FIRST_KNOWN_PROJECT_OCCURRENCE=rgb_fertilizer/reference.docx_PAGE_3_EQ_2-29_2-30_PRE_GIT_ASSET
RGB_AGB_UNIT_CONFLICT_RESOLUTION=SOURCE_OUTPUT_G_PER_M2_CURRENT_ACTIVE_KG_PER_HA_INTERPRETATION_WRONG
RGB_AGB_UNIT_RESOLUTION_CONFIDENCE=HIGH_PRIMARY_PAPER_EXACT_FORMULA_TABLE_AND_UNIT
RGB_PNC_SCALE_10_STATUS=NOT_VERIFIED_WITH_CONFLICTING_LEGACY_DEFAULTS_10_AND_1000
RGB_NR_DAT_EXACT_COEFFICIENT_PROVENANCE=PARTIALLY_VERIFIED_FORM_AND_PROJECT_TRANSCRIPTION_ONLY
RGB_MODEL_GOVERNANCE=UNSAFE_FOR_SCIENTIFIC_USE
RGB_THESIS_ROLE=EXCLUDE_FROM_FORMAL_ALGORITHM_VALIDATION
RGB_PRODUCTION_ROLE=LEGACY_COMPATIBILITY_ONLY_NOT_SCIENTIFICALLY_VALIDATED
RGB_REQUIRES_RECALIBRATION=YES
RGB_REQUIRES_NEW_FIELD_DATA=YES
M3M_MODEL_GOVERNANCE=PARTIALLY_SOURCED_EMPIRICAL_MODEL
M3M_THESIS_ROLE=YES_WITH_LIMITATIONS
M3M_REMAINING_AGRONOMIC_GAPS=NS_RESPONSE_COEFFICIENTS_STAGE_THRESHOLDS_LOCAL_VALIDATION
SATELLITE_MODEL_GOVERNANCE=PARTIALLY_SOURCED_ENGINEERING_PRESCRIPTION_MODEL
SATELLITE_THESIS_ROLE=ENGINEERING_TOOL_CASE_SCIENTIFIC_INPUT_ENGINEERING_TRANSFORM_SEPARATED
SATELLITE_REMAINING_AGRONOMIC_GAPS=R_PRODUCT_STAGE_GAINS_EXACT_RESPONSE_LOCAL_VALIDATION
RICE_AGENT_RESYNC_REQUIRED=NO
SMART_RICE_RESYNC_REQUIRED=NO
THESIS_EVIDENCE_REFRESH_REQUIRED=YES
PRODUCTION_ALGORITHM_CHANGED=NO
PUBLIC_API_CHANGED=NO
RESULT_SCHEMA_CHANGED=NO
MODEL_GOVERNANCE_DOC_READY=YES
```
