# RGB / M3M / Satellite scientific-correctness audit — 2026-08-27

> P0 remediation update: commit `ca67b79318c93200ba7d28b1b29345f908f01f21` fixes the three defects found by the original read-only audit. Historical observations and before-fix values remain below for traceability. P1 provenance gaps are unchanged and were not modified.

## 1. Recovery and decision

| Item | Frozen value |
|---|---|
| Repository | `E:\A-PL\rice-algorithms` |
| Branch | `codex/bounded-memory-raster-runtime-20260826` |
| Source HEAD | `fbe5da0f744d1ceebbbfc95a8d25e6b9911c0372` |
| Worktree at start | clean |
| Production algorithm changed | **YES — only removal of the three confirmed P0 wrong behaviors** |
| Public API/result schema changed | **NO** |

The original read-only audit found three reproducible P0 defects, one in each chain. The authorized P0 phase subsequently corrected exactly those behaviors. This still does **not** certify the empirical models for agronomic deployment: the registered P1 provenance and semantic gaps remain open.

| Algorithm | Scientific correctness | Implementation correctness | Dimensional analysis | Independent reference |
|---|---|---|---|---|
| RGB | **PASS_WITH_PROVENANCE_GAPS** | **PASS_P0_FIXED** | **UNVERIFIED — AGB model output unit is not provable** | PASS, including unusable-NNI uniform fallback |
| M3M | **PASS_WITH_PROVENANCE_GAPS** | **PASS_P0_FIXED** | PASS for the active pure-N → product chain | PASS with crop-scoped SI mean |
| Satellite | **PASS_WITH_PROVENANCE_GAPS** | **PASS_P0_FIXED** | PASS for N/product/area units | PASS for per-band STAC scale/offset |

`SCIENTIFIC_AUDIT_BLOCKED_BY_P0=NO`

`P0_BUGS_FIXED=RGB-P0-001,M3M-P0-001,SAT-P0-001`

### 1.1 P0 remediation evidence

- **Satellite:** Earth Search `sentinel-2-l2a` remains STAC 1.0 with Raster Extension 1.1.0. A live metadata-only probe on 2026-08-27 returned item `S2B_23XMC_20260826_0_L2A`; its red/NIR assets declare `scale=.0001, offset=-.1`. Production now reads each selected asset's own `raster:bands`, opens COG samples explicitly with `mask_and_scale=False`, persists per-band GDAL scale/offset on the merged raw raster, and applies `physical=raw*scale+offset` exactly once. Missing metadata retains the historical fallback. Independent NDVI/NDRE/mask fixtures pass, and the existing metadata-free 64,625-pixel cached representative remains bit-exact (`mismatched=0`, maximum error `0`). Live image download was not required.
- **M3M:** `SI_mean` is now `mean(SI[crop_mask & finite])`; an empty valid crop fails closed. The 963,404,807-byte Phase 5 raster was rerun with the frozen parameters. It completed in 18.089 s at 3466.613 MiB peak RSS, 1108.645 MiB temp peak with cleanup, and 17/17 valid artifacts. All 9,054 valid DJI pixels differ from the invalid prior result; mean absolute delta is 0.305816 kg/mu and maximum is 1.287872 kg/mu.
- **RGB:** unusable NNI now uses the existing neutral `NNI=1`, hence `Nr=Ns`, producing one spatially uniform executable baseline. No x/y/random signal is introduced. AUTO, USER_RANGE midpoint, width, x/y and geospatial translation invariance fixtures pass. Phase 5 real RGB metadata records `skip_classification=false`, `nni_for_nr=used`, and NNI span `.366766-.475455`, so the 927 MB input did not trigger the defect and was not rerun.
- Historical impact is recorded in `P0_HISTORICAL_RESULT_IMPACT_MATRIX_20260827.csv`. Downstream systems and thesis evidence must invalidate/recompute affected historical artifacts before reuse.

## 2. RGB complete computation chain

Production route:

`web_app.py request/form` → `PrescriptionConfig` → raster window/0.5 m stride preprocessing → `_rgb_compute_chain_disk_backed` → chromatic RGB/ExG/VARI → AGB/PNC/Nc/NNI → crop mask → Nr → fertilizer product kg/ha → continuous or KMeans/quantile zoning → machine kg/mu → WGS84 nearest-neighbor execution raster → area/rate/result summary.

| Step | Code | Input → output | dtype/shape | NoData policy |
|---|---|---|---|---|
| Request | `rgb_fertilizer/web_app.py:620-700, 824-884, 1190-1192` | form → normalized parameters | scalars | malformed controls rejected; RGB triplet defaults to continuous mode |
| Bands | `prescription_service.py:1918-1955` | georeferenced RGB → optional strided grid | windowed float32 H×W | source nodata becomes non-finite |
| Indices | `processing.py:8-42` | R/G/B → r/g/b, ExG, VARI | float32 H×W | non-finite VARI becomes NaN |
| Agronomic model | `processing.py:45-112` | r/g/b/index → AGB, PNC, Nc, NNI | float32 H×W | W≤epsilon gives Nc/NNI NaN; AGB/PNC/NNI clipped |
| Crop mask | `prescription_service.py:790-797` | raw G/R/B and NNI → boolean | bool H×W | requires finite NNI |
| Fallback | `prescription_service.py:800-817` | unusable NNI → uniform neutral NNI=1 | float32 H×W | no fabricated spatial signal |
| N rate | `processing.py:112-168` | Ns, DAT, NNI → Nr | kg N/ha | non-finite NNI stays NaN; lower clip 0 |
| Product | `prescription_service.py:820-858` | Nr / N fraction | kg product/ha | crop output later masked |
| Zoning | `prescription_service.py:1979-2058` | product rate → 3 classes/levels | uint8 + float32 | exact legacy quantile/KMeans behavior |
| User control | `dose_control.py:118-182` | AUTO kg/mu → requested range | kg product/mu | valid pixels only |
| Machine export | `prescription_service.py:2039-2739` | kg product/ha / 15 → kg product/mu | float32 WGS84 | nearest, `-9999` outside valid area |

### 2.1 RGB variables and equations

- `r=R/(R+G+B+1e-8)`, likewise `g,b`.
- `ExG=2g-r-b`. The primary paper supports vegetation/background discrimination, not the later rice AGB/PNC regressions.
- `VARI=(g-r)/(g+r-b+1e-8)`. Its primary paper estimates visible vegetation fraction in wheat/corn; it is not evidence for the repository's PNC polynomial.
- `x=r-b` by default. The accepted aliases `gr`, `g-r`, and `grvi` all compute `g-r`; this is not the conventional normalized GRVI.
- `AGB=clip(705.61x²-3450.2x+1364.8,0,15000)`, declared kg/ha in RGB.
- `PNC_model=clip(0.447I²-0.0954I+0.1401,0,5)`, where `I` may be ExG or VARI.
- `W=AGB/1000` t/ha; `Nc=3.57W^-0.31` percent.
- `NNI=clip(PNC_model*pnc_scale/Nc,0,2)`. Production web/service default is 10; `RGBConfig` still defaults to 1000, a semantic/configuration gap.
- `Nr=max(0,Ns+(slope*DAT-intercept)*(1-NNI))` kg N/ha. Coefficients are general `9.82/82.39`, indica `10.5/85`, japonica `8.9/75`.
- `product_kg_ha=Nr/n_fraction`; `product_kg_mu=product_kg_ha/15`.

### 2.2 RGB dimensional and hand calculation

The normal fixture `(R,G,B)=(0.2,0.5,0.3), Ns=100 kg N/ha, DAT=30, p=0.46` independently gives:

`ExG=0.5 → AGB=1716.876096 (declared kg/ha) → PNC_model=0.204149998 → Nc=3.019250454% → NNI=0.676161191 → Nr=168.721834 kg N/ha → 366.786595 kg product/ha → 24.452440 kg product/mu`.

Production matches these arithmetic steps within `2e-6`. This proves implementation/formula agreement, not agronomic validity. The AGB polynomial's source and unit were not located. A disabled M3M helper interprets the same coefficients as g/m² and applies `×0.01` to t/ha, whereas RGB applies `/1000`; this factor-of-ten ambiguity makes a positive dimensional certification impossible.

### 2.3 RGB provenance

- ExG: Woebbecke et al. (1995), DOI `10.13031/2013.27838`, primary scope weed/nonplant segmentation: [ASABE record](https://elibrary.asabe.org/abstract.asp?aid=27838&t=2&redir=&redirType=).
- VARI: Gitelson et al. (2002), DOI `10.1016/S0034-4257(01)00289-9`, visible vegetation fraction: [University of Nebraska record](https://digitalcommons.unl.edu/natrespapers/149/).
- `Nc=3.57W^-0.31`: Fu et al. (2023), DOI `10.34133/plantphenomics.0036`, a 10-year, seven-site Jiangsu **japonica** curve: [primary article](https://pmc.ncbi.nlm.nih.gov/articles/PMC10042284/). It does not by itself validate the RGB AGB/PNC predictions or application to indica/general configurations.
- AGB, PNC, pnc scaling, Nr/DAT coefficients and variety coefficients: **UNVERIFIED** after exact coefficient searches.

### 2.4 RGB findings

**RGB-P0-001 — P0_SCIENTIFIC_WRONG / P0_IMPLEMENTATION_WRONG (historical).** When NNI was constant or unusable and continuous mode was selected, production replaced observations with a left-to-right `0.98…1.02` NNI gradient. The web triplet route selects that mode by default. With `Ns=100`, `DAT=30`, `p=.46`, two otherwise identical columns produced `15.107855` and `13.877652 kg product/mu`; a neutral NNI=1 is uniformly `14.492754`. A coordinate-created prescription had no scientific observable behind it.

**BUG_STATUS=FIXED.** The paragraph above records the historical defect. Current production applies `RGB_NNI_UNAVAILABLE_POLICY=UNIFORM_BASELINE`; NNI is uniformly 1, the execution level count is one, and result statistics explicitly report no continuous spatial variation. Regression: `rgb_fertilizer/tests/test_nni_unavailable_policy.py`.

Other RGB gaps:

- **RGB-P1-001:** AGB coefficient source and output unit are missing; cross-module unit interpretation conflicts.
- **RGB-P1-002:** PNC regression, scale and use with both ExG and VARI are uncalibrated.
- **RGB-P1-003:** Nr/DAT general and variety coefficients lack exact provenance and DAT origin.
- **RGB-P1-004:** `pnc_scale` defaults 10 vs 1000 depending constructor path.
- **RGB-P1-005:** ExG crop threshold 0.05 lacks rice/camera/illumination validation.
- **RGB-P2-001:** 0.5 m preprocessing is stride sampling, not an area-average transformation.
- **RGB-P2-002:** quantile/KMeans is an execution zoning rule; it is not an agronomic demand model and need not have a crop-paper citation.

## 3. M3M complete computation chain

Production route:

`web_app.py` → request normalization (`Ns` remains kg N/ha) → R/G/B/RE/NIR bands → NDRE/RVI/CIre/OSAVI → OSAVI crop mask and erosion → crop-scoped NDRE winsor/reference → SI → response adjustment → `Ns/p` product baseline → stage clipping/mean restoration → mask-normalized Gaussian/mean restoration → MiniBatchKMeans zoning → product kg/ha / 15 → DJI raster and result summary.

| Active variable | Formula/meaning | Unit | Role |
|---|---|---|---|
| NDRE | `(NIR-RE)/(NIR+RE+eps)` | dimensionless | primary prescription index |
| RVI | `NIR/(RED+eps)` | dimensionless | diagnostic only |
| CIre | `NIR/(RE+eps)-1` | dimensionless | diagnostic only |
| OSAVI | `1.16(NIR-RED)/(NIR+RED+0.16+eps)` | dimensionless | crop mask |
| NDREref | winsor 1/99%, 95th percentile | dimensionless | reference canopy proxy |
| SI | `clip(NDRE/NDREref,0,1.2)` | dimensionless | relative status; not NNI |
| adjustment | asymmetric sensitivity on `mean(SI)-SI`, clipped ±0.4 | fraction | product-rate response |
| Ns | input nitrogen target | kg N/ha | **pure N**, never product mass |
| baseline product | `Ns/n_fraction` | kg product/ha | mean target |
| final machine | `product_kg_ha/15` | kg product/mu | execution artifact |

The AGB/PNC/NNI helpers present in `processing.py` are explicitly disabled from the active M3M prescription path because their provenance/unit contract is unverified. They must not be described as the active M3M scientific model.

### 3.1 M3M dimensional and hand calculation

For `RED=.2, RE=.3, NIR=.6, Ns=69 kg N/ha, p=.46`, independent results are NDRE `.33333333`, RVI `2.99999985`, CIre `.99999993`, OSAVI `.48333333`, and product baseline `150 kg/ha = 10 kg/mu`. Adjustments `[-.2,0,.2]` produce `[120,150,180] kg/ha = [8,10,12] kg/mu`. Production matches.

The active pure-N/product chain is dimensionally correct: `kg N/ha ÷ kgN/kgProduct = kg product/ha`, then `/15 = kg product/mu`. `Ns`, product baseline and final machine rate are not interchangeable.

### 3.2 M3M provenance

- RVI/normalized-difference lineage: Tucker (1979), DOI `10.1016/0034-4257(79)90013-0`: [NASA record](https://ntrs.nasa.gov/citations/19790049033).
- OSAVI: Rondeaux, Steven & Baret (1996), DOI `10.1016/0034-4257(95)00186-7`.
- Exact original NDRE and CIre citations remain pending; common formula recognition is not sufficient for exact thesis provenance.
- OSAVI thresholds, percentile reference, asymmetric sensitivities, ±0.4 clip, stage bounds and Gaussian sigma are repository empirical/engineering parameters without registered field calibration.

### 3.3 M3M finding

**M3M-P0-001 — P0_IMPLEMENTATION_WRONG (historical).** Quantile/reference statistics used `crop_mask`, but the original SI-mean line called `_m3m_stats(si)` without it. Therefore noncrop SI entered the mean that determined the sign and magnitude of every crop-pixel adjustment. Fixture `SI=[.8,1.2,0,0]`, crop mask `[T,T,F,F]` yielded historical mean `.5` and crop adjustments `[-.4,-.4]`; crop-scoped mean `1.0` yields `[+.4,-.3]`. The defect could reverse the rate response, not merely perturb a report statistic.

**BUG_STATUS=FIXED.** The paragraph above records the historical defect. `_m3m_crop_si_mean` now passes `crop_mask` to the windowed finite statistic and fails closed when no valid crop SI exists. Regression: `uav_multispectral_fertilizer/tests/test_si_mask_scope.py`. The prior Phase 5 real M3M result is invalidated by the measured rerun.

Additional gaps: active response coefficients and crop/reference thresholds lack crop-stage/sensor provenance; `Ns` defaults require documentation as planned total N versus remaining topdress N; resize 1/4, Gaussian sigma 1.5 and MiniBatchKMeans are engineering execution parameters.

## 4. Satellite complete computation chain

Production route:

`api_rx.py` request/baseline resolver → `rx_service.PrescriptionEngine` → Earth Search/local raster load → AOI/SCL masks and band alignment → DN/reflection normalization → NDVI/NDRE/OSAVI → rice primary index → valid mask → reference selection → SI → stage response → mean-normalized pure-N matrix → product conversion → smoothing/clipping/conservation → rank-correlation guard → zone-mean quantization → WGS84 nearest-neighbor machine raster → summary/result card.

| Variable | Meaning | Unit |
|---|---|---|
| `n_target` / `b_target` | pure nitrogen target | kg N/ha at API boundary; internally kg N/mu where response is built |
| `R_product` / `base_product` | fertilizer-product baseline | kg product/mu |
| NDVI/NDRE | reflectance indices | dimensionless |
| primary index | rice default `NDRE*clip(NDVI/guard,0,1)` | dimensionless project model |
| SI | primary index / reference index | dimensionless, not NNI |
| `m_raw` | stage response multiplier | dimensionless |
| `product_rx_*` | fertilizer product | kg product/mu |

Baseline conversion is reversible: `R_product × 15 × n_fraction = Ns kg N/ha`; conversely `Ns / n_fraction / 15 = R_product kg product/mu`.

### 4.1 Satellite response and conservation

Rice reference percentiles depend on DAT/config. The default primary index applies an NDVI guard to NDRE. `SI=primary/vi_ref`; the stage response is `m=1+k_stage*gain*(1-SI)`. It is normalized so the valid-pixel mean pure-N rate equals the target before stage clipping. Division by nutrient fraction produces kg product/mu.

Smoothing is mask-aware. The output is rescaled/clipped, then a bounded water-filling pass attempts to restore the valid-pixel mean to `R_product`. Thus the intended conserved quantity is **mean product rate and therefore total product mass on equal-area valid source pixels**. It is not conservation of NDVI, rank or pure-N independently. Conservation is conditional: the second correction can be skipped for monotonicity or reverted if legacy rank correlation falls below 0.98.

Zone-mean quantization preserves the accepted continuous mean to floating precision on the source grid. Final WGS84 nearest-neighbor reprojection only emits a drift warning; it does not reconcile residual mass after reprojection. Source-grid area may be calculated from projected pixels or geodetic geometry; no real-data area-conservation run was performed in this read-only audit.

### 4.2 Satellite hand calculation

For `R_product=10 kg/mu`, DAT 30 (`k=1.1`, gain `1.08`) and `SI=[.8,1,1.2]`, the independent multiplier is `[1.2376,1,.7624]`; its mean is one, so continuous product is `[12.376,10,7.624] kg/mu` and vigor/dose zone order is `[3,2,1]`. This validates the written downstream arithmetic, not the parameter calibration.

### 4.3 Satellite radiometric defect and fix

Before the fix, `_normalize_sentinel_dn_to_reflectance` only divided by 10000 when a maximum DN exceeded 100 and did not receive each STAC asset's scale/offset. Since Sentinel-2 processing baseline 04.00, official Level-2A conversion is `(DN+BOA_ADD_OFFSET)/QUANTIFICATION_VALUE`: [Copernicus SentiWiki](https://sentiwiki.copernicus.eu/web/s2-products). STAC Raster Extension defines the equivalent generic rule `physical=scale*DN+offset`: [official Raster Extension](https://github.com/stac-extensions/raster). Earth Search's live collection/item metadata supplies these per-band fields: [Earth Search sentinel-2-l2a collection](https://earth-search.aws.element84.com/v1/collections/sentinel-2-l2a).

For DN red/red-edge/NIR `2000/3000/5000`, scale `.0001`, offset `-.1`, historical code obtained `.2/.3/.5`, NDVI `.428571`, NDRE `.25`; metadata-correct and current values are `.1/.2/.4`, NDVI `.6`, NDRE `.333333`. These differences can propagate into mask, reference, SI, response and zones.

**SAT-P0-001 — P0_IMPLEMENTATION_WRONG (historical).** STAC scale/offset metadata was ignored, so any selected asset requiring a nonzero offset was scientifically misinterpreted. Whether a particular COG already has offset applied must be decided from its asset metadata, exactly as Earth Search documents; neither unconditional `-0.1` nor unconditional `/10000` is safe.

**BUG_STATUS=FIXED.** The paragraph above records the historical defect. Current production binds scale/offset independently to red, red-edge and NIR, preserves raw reads, applies the transform once in the NFOA core, and retains the old heuristic only for absent metadata. Regression: `satellite_fertilizer/tests/test_stac_radiometry.py`.

### 4.4 Satellite 0.98/tie classification

`SATELLITE_TIE_BEHAVIOR=IMPLEMENTATION_COMPATIBILITY_CONSTRAINT`.

The rank guard is `corr(argsort(argsort(before)), argsort(argsort(after))) >= 0.98`. The threshold has no registered agronomic source and is an engineering safety guard. Default NumPy quicksort tie permutation can change the branch. Exact legacy preservation is required for output compatibility, but the tie permutation and 0.98 are **not** scientific model formulas and must not be presented as literature-backed agronomy.

Other provenance gaps: NDRE exact original source, rice primary-index guard, reference percentile windows, stage `k/gain/L/U`, crop thresholds, smoothing/quantization settings and regional `R_product` defaults.

## 5. Cross-algorithm semantic matrix

| Dimension | RGB | M3M | Satellite |
|---|---|---|---|
| Observable | visible chromatic RGB | red/red-edge/NIR reflectance | Sentinel-2 red/red-edge/NIR reflectance |
| Status variable | modelled AGB/PNC/Nc/NNI | NDRE reference ratio `SI` | crop-specific index reference ratio `SI` |
| Pure-N variable | `Nr`, kg N/ha | `Ns` target and `Nr`, kg N/ha | `n_target`, kg N/ha API boundary |
| Product baseline | derived `Nr/p`; no independent agronomic product baseline in AUTO | `Ns/p`, kg product/ha | `R_product`, kg product/mu |
| Internal product unit | kg/ha until machine layer | kg/ha until machine layer | kg/mu |
| Final machine unit | kg product/mu | kg product/mu | kg product/mu |
| Zoning | KMeans/quantile or continuous | MiniBatchKMeans zone means | threshold zones with zone means |
| Smoothing | none in core dose | Gaussian + mean restore | Gaussian/median + scale/water-fill |
| Conservation | not guaranteed after zoning/range | mean restored in AUTO | conditional product-mean restoration |
| USER_RANGE | monotonic min/max remap | monotonic min/max remap | monotonic min/max remap |

`SI` in M3M/Satellite is not `NNI`; `Ns` is pure nitrogen while `R_product`, product baseline and final raster are fertilizer-product mass. The shared UI baseline/range is normalization-only for USER_RANGE unless the algorithm explicitly exposes an agronomic baseline. This distinction must remain visible in documentation.

`CROSS_ALGORITHM_SEMANTIC_CONSISTENCY=FAIL`: final product units are aligned, but RGB AGB/PNC units are unverified, `pnc_scale` has inconsistent defaults, and the three AUTO baselines have different scientific meanings. Those differences are not safely hidden by common UI labels.

## 6. Unit chain table

| Operation | Correct equation | Audit |
|---|---|---|
| ha ↔ mu | `kg/ha ÷15 = kg/mu`; `kg/mu ×15 = kg/ha` | PASS in all final machine conversions |
| pure N → product | `product=N/p`, where `p=percent/100` | PASS in active chains |
| product → pure N | `N=product*p` | PASS where used |
| RGB AGB → W | declared `kg/ha ÷1000=t/ha` | arithmetic PASS; source unit UNVERIFIED |
| Satellite API baseline | `R_product*15*p = Ns` | PASS |

There is no evidence that 46 is used as a fraction: request normalization turns fertilizer percentage into `.46`; active core divisions use the fraction. Deprecated jin/mu inputs are explicitly converted by `×0.5` and do not redefine machine units.

## 7. Numerical and spatial edge audit

- Zero denominators are epsilon-protected; most index outputs clip or become NaN. All-nodata paths fail closed or emit nodata instead of a finite prescription.
- RGB clips AGB, PNC and NNI, but clip limits are project/model parameters with incomplete provenance. Unusable NNI now has a position-invariant uniform baseline and explicit result semantics.
- M3M rejects too few crop pixels and near-zero NDRE reference. SI mean now uses only finite crop-mask pixels and fails closed for an empty valid crop.
- Satellite uses finite joint masks and returns nodata for no valid crop. Reference and stage bounds prevent unbounded rates. Per-band scale/offset decoding now occurs before those protections.
- RGB 0.5 m stride can select rather than average source pixels. M3M resize→Gaussian→resize is legacy-exact engineering execution, not physical conservation. Satellite B05 is aligned to B08 with `reproject_match` default behavior; machine export is explicitly nearest.
- Exact before/after WGS84 mass conservation was not redefined by this P0 phase. The real 963 MB M3M chain was rerun for artifact/unit/memory/result validation; the 927 MB RGB chain was not rerun because retained metadata proves the fallback trigger was absent.

## 8. Finding register

| Bug ID | Severity | File/function | Historical observation | Affected output | Current status/evidence |
|---|---|---|---|---|---|
| RGB-P0-001 | P0_SCIENTIFIC_WRONG + P0_IMPLEMENTATION_WRONG | `rgb_fertilizer/prescription_service.py:_rgb_compute_chain_disk_backed` | coordinate gradient replaced unusable NNI | Nr, product rate, map, summary | **FIXED** `ca67b79`; uniform NNI=1; position/AUTO/USER_RANGE tests |
| M3M-P0-001 | P0_IMPLEMENTATION_WRONG | `uav_multispectral_fertilizer/prescription_service.py:_m3m_run_bounded_chain` | SI mean included noncrop finite pixels | adjustment sign/magnitude and all rates | **FIXED** `ca67b79`; crop+finite statistic; real acceptance rerun |
| SAT-P0-001 | P0_IMPLEMENTATION_WRONG | `satellite_fertilizer/rx_service.py` + `processing.py:_normalize_sentinel_dn_to_reflectance` | STAC asset scale/offset ignored | indices, masks, references, zones, rates | **FIXED** `ca67b79`; per-band metadata, raw read, exactly-once tests |
| RGB-P1-001…005 | P1_PROVENANCE/SEMANTIC | RGB model/config | coefficient sources, units, scale and mask threshold unresolved | potentially all RGB rates | obtain calibration records before formula repair |
| M3M-P1-001…006 | P1_PROVENANCE_GAP | active M3M response | thresholds/percentiles/sensitivities/stage defaults unsupported | crop mask and rates | locate M3M rice field calibration or label project calibration |
| SAT-P1-001…008 | P1_PROVENANCE_GAP | crop strategy/config | primary-index, reference and response parameters unsupported | masks/SI/rates | source field calibration or version as project model |
| SAT-P2-001 | P2_ENGINEERING_HEURISTIC | rank guard | 0.98 and unstable tie behavior | conservation revert/keep | document as compatibility/safety behavior only |

Historical impact is now classified in `P0_HISTORICAL_RESULT_IMPACT_MATRIX_20260827.csv`. The prior M3M Phase 5 artifact is explicitly invalidated; affected Satellite STAC and RGB continuous-fallback artifacts require invalidation/recomputation. The prior real RGB Phase 5 artifact is outside the trigger condition.

`DOWNSTREAM_RESYNC_REQUIRED=YES_FOR_EMBEDDED_CODE_OR_RESULT_EVIDENCE`. No downstream repository was modified. HTTP-only consumers retain the same request/response contract, but any copied algorithm code and any thesis/acceptance evidence derived from affected historical outputs must be refreshed. In particular, the prior Phase 5 M3M result cannot remain thesis or production evidence.

## 9. Thesis-ready evidence and boundaries

The 50-row provenance CSV, nine-case hand-calculation JSON and prioritized gaps file are thesis-consumable evidence, not thesis prose. Literature formulas, official radiometric standards, unit conversions, empirical calibrations, project engineering rules and numerical implementation are separated explicitly.

Do not cite windowing, memmaps, Gaussian implementation, MiniBatchKMeans scheduling, NumPy tie order, watchdogs or 0.98 as agronomic formulas. Do not claim the RGB regressions have literature provenance until the exact crop/stage/sensor/output-unit source is recovered.

## 10. Verification status

- P0 independent reference tests: `python -m pytest scripts/tests/test_scientific_audit_reference.py -q` → **4 passed**.
- RGB complete suite including slow fixtures: **101 passed**.
- M3M suite: **175 passed, 3 existing conditional skips**; real 963 MB acceptance rerun: **PASS**.
- Satellite suite: **295 passed**; cached 64,625-pixel representative: **exact PASS**.
- Algorithm runtime: **173 passed, 20 existing backend skips**; root contracts: **3 passed**; scripts: **25 passed**.
- Cultivation: **170 passed**; phenology: **12 passed, 1 existing external-Java skip**.
- Shared fertilizer-control/result-card/UI/OOM extraction: **54 passed**; RGB/M3M/Satellite production OOM wiring: **1 passed each in isolated service processes**.
- Five-algorithm delivery manifest, `py_compile`, JSON/CSV parsing, `git diff --check`, and scoped secret/data scan: **PASS**.
- Real 927 MB RGB rerun: **NOT REQUIRED**, because its preserved metadata proves the fallback trigger was absent.
- A separate provenance phase, not another P0 code-fix phase, is required for the still-open P1 evidence gaps.

## 11. Machine-readable summary

```text
ALGORITHM_SCIENTIFIC_CORRECTNESS_AUDIT=PASS_WITH_PROVENANCE_GAPS
REPO_ROOT=E:\A-PL\rice-algorithms
SOURCE_HEAD=fbe5da0f744d1ceebbbfc95a8d25e6b9911c0372
P0_FIX_COMMIT=ca67b79318c93200ba7d28b1b29345f908f01f21

RGB_SCIENTIFIC_CORRECTNESS=PASS_WITH_PROVENANCE_GAPS
RGB_IMPLEMENTATION_CORRECTNESS=PASS_P0_FIXED
RGB_DIMENSIONAL_ANALYSIS=UNVERIFIED_MODEL_OUTPUT_UNIT
RGB_REFERENCE_IMPLEMENTATION_MATCH=PASS_FORMULA_AND_UNIFORM_FALLBACK
RGB_MODEL_PROVENANCE=UNVERIFIED
RGB_P0_BUG_COUNT=0_OPEN_1_FIXED
RGB_P1_GAP_COUNT=5

M3M_SCIENTIFIC_CORRECTNESS=PASS_WITH_PROVENANCE_GAPS
M3M_IMPLEMENTATION_CORRECTNESS=PASS_P0_FIXED
M3M_DIMENSIONAL_ANALYSIS=PASS
M3M_REFERENCE_IMPLEMENTATION_MATCH=PASS_CROP_MASK_SCOPE
M3M_MODEL_PROVENANCE=PARTIAL_WITH_EMPIRICAL_GAPS
M3M_P0_BUG_COUNT=0_OPEN_1_FIXED
M3M_P1_GAP_COUNT=6

SATELLITE_SCIENTIFIC_CORRECTNESS=PASS_WITH_PROVENANCE_GAPS
SATELLITE_IMPLEMENTATION_CORRECTNESS=PASS_P0_FIXED
SATELLITE_DIMENSIONAL_ANALYSIS=PASS
SATELLITE_REFERENCE_IMPLEMENTATION_MATCH=PASS_PER_BAND_SCALE_OFFSET
SATELLITE_MODEL_PROVENANCE=PARTIAL_WITH_EMPIRICAL_GAPS
SATELLITE_TIE_BEHAVIOR=IMPLEMENTATION_COMPATIBILITY_CONSTRAINT
SATELLITE_P0_BUG_COUNT=0_OPEN_1_FIXED
SATELLITE_P1_GAP_COUNT=8

CROSS_ALGORITHM_SEMANTIC_CONSISTENCY=FAIL
PURE_N_VS_PRODUCT_FERTILIZER_AUDIT=PASS_ACTIVE_CHAINS
KG_HA_VS_KG_MU_AUDIT=PASS
BASE_RATE_SEMANTICS_AUDIT=PASS_DISTINCT_ALGORITHM_SEMANTICS_DOCUMENTED
USER_RANGE_SEMANTICS_AUDIT=PASS_MONOTONIC_USER_OVERRIDE
DJI_FINAL_RATE_AUDIT=PASS_UNIT_CONTRACT_STATIC_AUDIT

FORMULA_PROVENANCE_MATRIX_READY=YES_50_ROWS_UPDATED_P0
HAND_CALC_FIXTURES_READY=YES_9_CASES
PROVENANCE_GAPS_FOR_GPT_READY=YES
HISTORICAL_RESULT_IMPACT_MATRIX_READY=YES_3_ALGORITHMS

PRODUCTION_ALGORITHM_CHANGED=YES_ONLY_TO_REMOVE_CONFIRMED_P0_WRONG_BEHAVIOR
PUBLIC_API_CHANGED=NO
RESULT_SCHEMA_CHANGED=NO
FULL_TEST_SUITE=PASS_RUNTIME_173_RGB_101_M3M_175_SATELLITE_295_CULTIVATION_170_PHENOLOGY_12_ROOT_3_SCRIPTS_25
```
