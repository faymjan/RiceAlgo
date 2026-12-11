# Final disposition of the four `REPLACE_REQUIRED` items - 2026-08-27

## 1. Recovery and decision boundary

- Repository: `E:\A-PL\rice-algorithms`
- Source branch: `codex/bounded-memory-raster-runtime-20260826`
- Source HEAD: `6b746df2058a6e7349abebda37c3d951f4e3f9d4`
- Start worktree: clean
- Functional closure inherited from the frozen baseline: PASS
- Scope: only `RGB-P04`, `RGB-P11`, `RGB-P13`, and `CUL-P12`
- Production algorithm, public API, result schema, bounded-memory path, and downstream applications: unchanged

The requested `docs/audit/RGB_SCIENTIFIC_REPAIR_REPORT_20260827.md` is not present in the current tree or any reachable Git history. The AGB repair was therefore checked against commit `76d80755b1f84dae64da8b6b1665cd4d02f5f8f6`, `rgb_fertilizer/processing.py`, the hand-calculation fixture, and `.runtime/acceptance/final-scientific-closure/20260827/reports/RGB_REAL_ACCEPTANCE_AFTER_AGB_FIX.txt`. This missing filename is an evidence-packaging gap, not an algorithm uncertainty.

## 2. Final dispositions

| Algorithm / item | Main disposition | Thesis treatment | Production treatment |
|---|---|---|---|
| RGB PNC polynomial | `KEEP_EMPIRICAL_WITH_LIMITATIONS` | `EXCLUDE_FROM_FORMAL_VALIDATION` | retain frozen legacy behavior |
| RGB `pnc_scale=10` | `KEEP_EMPIRICAL_WITH_LIMITATIONS` | `REMOVE_FROM_THESIS_METHOD` | retain with old PNC chain; never call it a unit conversion |
| RGB composite prescription chain | `EXCLUDE_FROM_FORMAL_VALIDATION` | `LIMITED_EMPIRICAL_METHOD` | engineering tool with an empirical agronomic bridge |
| Cultivation TTMN double exponential | `KEEP_EMPIRICAL_WITH_LIMITATIONS` | `REMOVE_FROM_FORMAL_SCIENTIFIC_FORMULA` | optional soil-N-supply heuristic |

These dispositions close model governance, not scientific provenance. `FINAL_ALGORITHM_SCIENTIFIC_CLOSURE_STATUS` remains `PARTIAL`; `FINAL_ALGORITHM_MODEL_GOVERNANCE_STATUS` is `PASS` because every unresolved item now has one unambiguous production role, thesis boundary, and validation route.

## 3. RGB PNC original-model recovery

### 3.1 Current calculation and downstream effect

Production code at `rgb_fertilizer/processing.py::compute_rgb_chain` computes:

```text
ExG = 2g - r - b                         (default index)
PNC_raw = clip(0.447 I^2 - 0.0954 I + 0.1401, 0, 5)
PNC_for_NNI = PNC_raw * pnc_scale        (default 10)
NNI = clip(PNC_for_NNI / Nc, 0, 2)
Nr = max(0, Ns + (a*DAT-b)*(1-NNI))
```

`I` can also be VARI in production, although no located source validates reusing the same coefficients for VARI. A larger `pnc_scale` raises NNI, which lowers the positive deficiency term when `a*DAT-b > 0`; clipping at NNI 0..2 and Nr >= 0 can make the effect branch-sensitive.

### 3.2 What was recovered

`rgb_fertilizer/reference.docx`, a pre-Git design asset, contains equation (2-25):

```text
PNC = 0.447 ExG^2 - 0.0954 ExG + 0.1401
```

It attributes the equation only to "叶春（2023）" and reports R2=0.71. It does not provide the title, journal, DOI, page/table, output unit, calibration sample, cultivar, growth stage, or the later factor 10. The exact coefficients first appear in the initial repository commit `d6e6caaf72d5855ba60623b8a94f7df58b24175f` and no commit explains their origin.

External verification located Ye Chun et al. (2023), *基于LBPHSV+ResNet50融合的水稻冠层氮素营养监测方法*, *中国农业大学学报* 28(1):39-47. That paper uses an LBPHSV/ResNet50 method, not the current quadratic. A related 2020 RGB rice-N paper likewise does not expose or verify the exact polynomial. The original model is therefore not recovered.

`RGB_PNC_ORIGINAL_MODEL_RECOVERY=NOT_RECOVERED_BEYOND_PRE_GIT_PROJECT_TRANSCRIPTION`

## 4. Direct-NNI and nitrogen-status candidates

### 4.1 Qiu et al. 2021

Primary source: Qiu et al., "Estimation of nitrogen nutrition index in rice from UAV RGB images coupled with machine learning algorithms", *Computers and Electronics in Agriculture* 189:106421, DOI [10.1016/j.compag.2021.106421](https://doi.org/10.1016/j.compag.2021.106421).

The paper is relevant but not a drop-in formula:

- Inputs are plot-level values of 11 RGB vegetation indices: GLA, GLI, GRVI, MGRVI, ExGR, ExR, ExB, ExG, VARI, RGBVI, and RGRI, derived after reflectance-plate correction.
- Six models were trained separately over rice growth periods: AB, ANN, KNN, PLSR, RF, and SVM.
- The paper used a 70% training / 30% testing split. RF performed best, with reported stage-wise R2 about 0.88-0.97 and RMSE about 0.03-0.07.
- It does not supply a serialized RF model, a single published coefficient equation, or a validation-ready model artifact for the current scenes.
- The experiment used japonica rice cultivar Nanjing 5055 at two Nanjing sites in 2019, and the authors explicitly identify cultivar and regional transfer as limitations.

```text
CANDIDATE_MODEL=STAGE_SPECIFIC_RANDOM_FOREST_RGB_VI_TO_NNI
REQUIRED_FEATURES=11_RGB_VEGETATION_INDICES_PLUS_RADIOMETRIC_CALIBRATION_AND_GROWTH_STAGE
MODEL_TYPE=SUPERVISED_RANDOM_FOREST_SELECTED_FROM_SIX_ML_ALGORITHMS
PUBLISHED_VALIDATION=YES_WITHIN_TWO_2019_NANJING_SITES
TRAINING_REQUIRED=YES
CALIBRATION_REQUIRED=YES_FOR_CURRENT_SENSOR_REGION_VARIETY
CAN_USE_PUBLISHED_COEFFICIENTS_DIRECTLY=NO
CURRENT_DATA_SUFFICIENT=NO
GROUND_TRUTH_REQUIRED=YES
```

The current raster supplies RGB bands, so feature acquisition is partly compatible. It does not supply the paper's trained estimator, plot-ground-truth NNI, guaranteed reflectance-plate calibration, or a validated stage/variety transfer. Qiu 2021 is a replacement research route, not an authorized production replacement.

### 4.2 Xu 2023 and Zheng 2018

- Xu et al. 2023, DOI [10.1007/s11119-023-10042-8](https://doi.org/10.1007/s11119-023-10042-8), predicts rice leaf nitrogen content using fused UAV RGB and multispectral imagery, bands, vegetation indices, textures, feature selection, and LR/GPR models. It requires multisensor inputs and training; it cannot replace the RGB-only PNC polynomial directly.
- Zheng et al. 2018, DOI [10.3390/rs10060824](https://doi.org/10.3390/rs10060824), evaluates RGB, CIR, and multispectral indices for leaf and plant nitrogen accumulation, not the current PNC variable. It supports a future nitrogen-accumulation route, not a drop-in PNC or NNI contract.
- The locally named Xu and Zheng PDF files have the identical SHA-256 `634914D8A8226019DB9610FC2B3EC71CBEB9D974E497E2061DEBAD9B2CA06F68`; both contain Xu 2023. The current local `M3M_N_Accumulation_Zheng_2018...pdf` is therefore misfiled and must not be treated as an independently downloaded Zheng full text.

No candidate meets all replacement gates without new field data and model validation.

## 5. `pnc_scale=10`

No recovered source defines the raw PNC polynomial's unit or instructs multiplication by 10. The factor is not established as:

- fraction to percent, which would be x100;
- percent to g/kg, because the current `Nc` denominator is percent and NNI requires equal numerator/denominator units;
- g/m2 to kg/ha, which is an areal-mass conversion unrelated to concentration.

The initial import also had defaults of both 10 and 1000 in different locations. The defensible interpretation is a legacy empirical decimal scaling chosen to bring values near a plausible PNC percentage range, but this remains inference.

```text
RGB_PNC_SCALE_10_MEANING=LEGACY_EMPIRICAL_DECIMAL_SCALE
RGB_PNC_SCALE_10_IS_UNIT_CONVERSION=NO
REMOVE_WITH_OLD_PNC_CHAIN=YES
```

Changing 10 alone would be scientifically unjustified and would materially alter NNI and dose. It remains frozen until the entire PNC/NNI bridge is replaced or recalibrated.

## 6. RGB composite-chain role

| Segment | Classification | Boundary |
|---|---|---|
| normalized RGB and documented vegetation-index definitions | verified/partially verified scientific observable | preserve sensor and index scope |
| Shu AGB quadratic and AGB g/m2 -> W t/ha | verified empirical regression plus unit conversion | limited to source crop/stages/sensor/calibration domain |
| `Nc=3.57 W^-0.31` | partially verified scientific formula | japonica rice / Yangtze-region evidence; local transfer needs validation |
| `NNI=actual PNC/Nc` | verified concept, current input only partial | current numerator is not a verified actual-PNC estimate |
| PNC polynomial and x10 | empirical/unverified | excluded from formal validation |
| exact general and variety Nr/DAT coefficients | partially sourced or empirical | Wang model concept is sourced; current exact/variety coefficients are not all source-verified |
| pure-N/product-fertilizer and kg/ha-to-kg/mu conversions | unit/product contract | may be described as conversions, not agronomic validation |
| crop mask, quantile, KMeans, fallback, `USER_RANGE`, clipping, output quantization/export | engineering rules | implementation section only |

`RGB_COMPOSITE_CHAIN_DISPOSITION=EXCLUDE_FROM_FORMAL_VALIDATION`

`RGB_THESIS_ROLE=LIMITED_EMPIRICAL_METHOD`

### Thesis-safe minimum chain

```text
SCIENTIFICALLY_SUPPORTED:
  RGB observables/index definitions
  Shu AGB regression within its calibration scope
  AGB g/m2 -> W t/ha conversion
  critical-N dilution and NNI concepts within their stated rice scope

EMPIRICAL_AND_LIMITED:
  RGB -> PNC bridge
  pnc_scale=10
  exact Nr/DAT and variety coefficients
  cross-component composition into a dose

ENGINEERING:
  crop mask, quantile, clustering, fallback, USER_RANGE,
  smoothing/rounding as applicable, product/unit normalization,
  bounded-memory execution, DJI raster/export and reporting
```

The thesis may describe the working system and show functional outputs, but must not use the end-to-end RGB prescription as validated agronomic evidence.

## 7. RGB field-data requirement

`RGB_NEW_FIELD_DATA_REQUIRED=YES`

Mandatory for recalibration or a direct-NNI replacement:

1. destructive AGB ground truth with dry-matter unit and sampling protocol;
2. plant nitrogen concentration (PNC) from laboratory analysis with explicit unit;
3. growth stage and days after transplanting (DAT);
4. stable plot ID linking imagery, sampling, treatment, and dates;
5. variety/cultivar;
6. applied N history and timing;
7. UAV RGB imagery with camera, flight, illumination and radiometric-calibration metadata;
8. plot boundaries and sampling geometry.

Optional for external validation and agronomic-value analysis:

- grain yield and quality;
- soil mineral/available/total N and organic matter;
- untreated/reference and fertilizer-response observations.

At minimum, training/validation must be separated by plot and preferably by site/year; random pixel splitting is not acceptable evidence of spatial transfer.

## 8. Cultivation TTMN role and disposition

### 8.1 Actual production use

`cultivation_algorithm/calculations.py::compute_TTMN_double_exponential` computes:

```text
TTMN = 0.3*Na*exp(-k_na*t_days) + 0.7*Ns*(1-exp(-n_ns*t_days))
```

When `Na` and `t_days` are supplied, `calculate_all` calls the double-exponential function directly and subtracts positive TTMN from target N demand before division by NUE. It is exposed through `/v1/calculate` and is also reachable from full-plan assembly. An unused selector can choose a simple or double model based on `Na/Ns > 0.5`, but the active call bypasses that selector.

The full-plan generator also uses a separate heuristic `organic_matter * (0.1 + mean_temperature/300) * 10` for its displayed mineralization and soil-supply estimate. This coexistence is additional evidence that TTMN is a project support rule, not one uniquely defined scientific core model.

TTMN is a soil nitrogen mineralization/supply adjustment. `t_days` is merely elapsed time in that expression. It does not calculate growth stage, GDD, or phenological dates.

### 8.2 Source finding

The exact function and comments first enter the initial commit `d6e6caaf...`. Its only citation is the non-identifiable phrase "施氮效应与水稻产量关系的研究（文献编号略）" plus a claim of local adjustment without a retained experiment record.

Stanford and Smith (1972), DOI [10.2136/sssaj1972.03615995003600030029x](https://doi.org/10.2136/sssaj1972.03615995003600030029x), supports first-order potentially mineralizable-N kinetics. Paddy-soil literature, including DOI [10.1016/S0016-7061(02)00358-0](https://doi.org/10.1016/S0016-7061(02)00358-0), compares one- and two-pool mineralization models and shows that parameters depend on incubation and environmental conditions. Neither source verifies the current mixed decay/growth expression, 0.3/0.7 weights, `Na`/`Ns` meanings, default rates, or direct kg N/ha field interpretation.

```text
TTMN_ROLE=LOCAL_EMPIRICAL_RULE
CULTIVATION_TTMN_DISPOSITION=KEEP_EMPIRICAL_WITH_LIMITATIONS
CULTIVATION_TTMN_THESIS_USAGE=REMOVE_FROM_FORMAL_SCIENTIFIC_FORMULA
CULTIVATION_TTMN_REPLACEMENT_REQUIRED=NO_FOR_CURRENT_PRODUCTION;YES_IF_PROMOTED_TO_CORE_METHOD
```

The lowest-risk current behavior is to preserve compatibility while describing TTMN as optional user/project soil-N-supply input. If it is ever promoted to a scientific method, it must be replaced or fitted using explicit soil incubation/field N-balance data; generic first-order literature is not sufficient to assign local parameters.

### 8.3 Boundary with Phenology

Phenology remains a provider-owned `EXTERNAL_BLACK_BOX_TOOL` with its own input/output/version governance. Cultivation TTMN is not a second phenology model. The thesis must not use the TTMN elapsed-time argument as evidence that the rule predicts rice stages.

## 9. Five-algorithm thesis roles

| Algorithm | Final thesis role | What may be claimed |
|---|---|---|
| RGB | `LIMITED_EMPIRICAL_METHOD` | sourced RGB/AGB/Nc concepts plus an explicitly unvalidated empirical prescription bridge |
| M3M | `LIMITED_EMPIRICAL_METHOD` | sourced indices/reference concepts; project response parameters require local calibration |
| Satellite | `ENGINEERING_TOOL_CASE` | official radiometry and scientific indices separated from engineering prescription transform |
| Cultivation | `EMPIRICAL_RULE_SYSTEM` | sourced components and a project rule composition; no claim that all regional coefficients are validated |
| Phenology | `EXTERNAL_BLACK_BOX_TOOL` | provider ownership, version, inputs, outputs, and observed validation only |

## 10. Thesis writing boundaries

### `CAN_WRITE_AS_SCIENTIFIC_FORMULA`

- Shu AGB regression, with exact source domain and g/m2 output.
- Critical-N dilution and NNI definitions, with crop/region/stage and measured-variable limitations.
- Individual vegetation-index definitions whose primary sources are already registered.

### `CAN_WRITE_AS_EMPIRICAL_RULE`

- RGB PNC polynomial and `pnc_scale=10`, explicitly as unrecovered legacy project calibration.
- RGB exact Nr/variety coefficients where primary coefficient proof is incomplete.
- Cultivation TTMN only as an optional local soil-N-supply heuristic.

### `CAN_WRITE_AS_ENGINEERING_RULE`

- classification, clustering, quantile, masks, clipping, fallback, `USER_RANGE`, product/unit normalization, machine-raster export, and bounded-memory execution.

### `MUST_NOT_WRITE_AS_VALIDATED_MODEL`

- the complete RGB feature-to-machine-rate chain;
- the current PNC polynomial or x10 as a sourced PNC model/unit conversion;
- Qiu's RF as if its trained model were bundled or directly reusable;
- TTMN as a validated rice mineralization or phenology model.

### `REQUIRES_LIMITATION_STATEMENT`

- all five algorithm roles listed above;
- every transfer across cultivar, region, year, stage, sensor, or radiometric workflow;
- real-image acceptance results, which prove execution rather than agronomic accuracy.

### `REQUIRES_FUTURE_CALIBRATION`

- RGB PNC/direct NNI and end-to-end dose response;
- M3M and Satellite project response parameters;
- Cultivation TTMN if retained as a quantitative soil-N estimate.

## 11. Production decision and future work

No newly discovered evidence proves that an immediate production behavior change is safer than frozen compatibility. The unresolved models are therefore governed and labelled rather than silently replaced.

```text
PRODUCTION_MODEL_CHANGE_REQUIRED=NO
PRODUCTION_ALGORITHM_CHANGED=NO
PUBLIC_API_CHANGED=NO
RESULT_SCHEMA_CHANGED=NO
```

Future scientific promotion requires the separately documented implementation plan. Rice Agent and Smart Rice do not require resynchronization because no algorithm or contract changed. Thesis evidence does require refresh.

## 12. Machine-readable summary

```text
FINAL_REPLACE_REQUIRED_DISPOSITION_STATUS=PASS
SOURCE_HEAD=6b746df2058a6e7349abebda37c3d951f4e3f9d4

RGB_PNC_DISPOSITION=KEEP_EMPIRICAL_WITH_LIMITATIONS
RGB_PNC_SCALE_DISPOSITION=KEEP_EMPIRICAL_WITH_LIMITATIONS
RGB_COMPOSITE_CHAIN_DISPOSITION=EXCLUDE_FROM_FORMAL_VALIDATION
CULTIVATION_TTMN_DISPOSITION=KEEP_EMPIRICAL_WITH_LIMITATIONS

RGB_THESIS_ROLE=LIMITED_EMPIRICAL_METHOD
RGB_PRODUCTION_ROLE=ENGINEERING_TOOL_WITH_EMPIRICAL_AGRONOMIC_BRIDGE
RGB_NEW_FIELD_DATA_REQUIRED=YES
RGB_RECALIBRATION_REQUIRED=YES
RGB_REPLACEMENT_REQUIRED=YES_BEFORE_CORE_SCIENTIFIC_VALIDATION

CULTIVATION_THESIS_ROLE=EMPIRICAL_RULE_SYSTEM
CULTIVATION_TTMN_REPLACEMENT_REQUIRED=NO_FOR_CURRENT_PRODUCTION;YES_IF_PROMOTED_TO_CORE_METHOD

M3M_THESIS_ROLE=LIMITED_EMPIRICAL_METHOD
SATELLITE_THESIS_ROLE=ENGINEERING_TOOL_CASE
PHENOLOGY_THESIS_ROLE=EXTERNAL_BLACK_BOX_TOOL

PRODUCTION_MODEL_CHANGE_REQUIRED=NO
PRODUCTION_ALGORITHM_CHANGED=NO

FINAL_ALGORITHM_MODEL_GOVERNANCE_STATUS=PASS
THESIS_WRITING_BOUNDARIES_READY=YES
FINAL_DISPOSITION_MATRIX_READY=YES
REPLACEMENT_IMPLEMENTATION_PLAN_READY=YES

RICE_AGENT_RESYNC_REQUIRED=NO
SMART_RICE_RESYNC_REQUIRED=NO
THESIS_EVIDENCE_REFRESH_REQUIRED=YES_COMPLETED_IN_EVIDENCE_DIRECTORY
```
