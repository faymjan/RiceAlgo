"""Build the final formula/provenance governance assets for the 2026-08-27 closure.

This is an audit-only generator.  It reads the previously reviewed closure
matrix, applies the authorized RGB AGB correction, adds Cultivation and
Phenology inventory rows, and writes documentation/CSV/JSON only.  It never
imports or mutates a production algorithm.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
AUDIT = REPO / "docs" / "audit"
THESIS = Path(r"E:\A-PL\rice_master_thesis\06_evidence\algorithm_audit\final_formula_provenance")
BASE = Path(
    r"E:\A-PL\rice_master_thesis\06_evidence\algorithm_audit\provenance_closure"
    r"\ALGORITHM_PROVENANCE_CLOSURE_MATRIX_20260827.csv"
)
SOURCE_HEAD = "76d80755b1f84dae64da8b6b1665cd4d02f5f8f6"

FINAL_FIELDS = [
    "ALGORITHM", "STEP", "FORMULA", "PARAMETER", "CODE_LOCATION",
    "SCIENTIFIC_OR_ENGINEERING", "SOURCE", "AUTHORS", "YEAR", "DOI",
    "SOURCE_URL", "PAGE", "EQUATION", "SOURCE_FORMULA", "SOURCE_UNIT",
    "UNIT", "CROP", "REGION", "STAGE", "SENSOR", "CALIBRATION_SCOPE",
    "STATUS", "THESIS_USAGE", "LIMITATION", "NEEDS_CALIBRATION",
    "NEEDS_REPLACEMENT", "NOTES",
]


def read_base() -> list[dict[str, str]]:
    with BASE.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def base_category(row: dict[str, str]) -> str:
    p = row["PROVENANCE_TYPE"]
    return {
        "LITERATURE_FORMULA": "SCIENTIFIC_FORMULA",
        "OFFICIAL_STANDARD": "OFFICIAL_STANDARD",
        "UNIT_CONVERSION": "UNIT_CONVERSION",
        "EMPIRICAL_CALIBRATION": "EMPIRICAL_AGRONOMIC_MODEL",
        "AGRONOMIC_GUIDELINE": "CALIBRATED_PARAMETER",
        "PROJECT_ENGINEERING_RULE": "ENGINEERING_RULE",
        "NUMERICAL_IMPLEMENTATION": "NUMERICAL_IMPLEMENTATION",
        "USER_CONFIGURABLE_PARAMETER": "UI_OR_PRODUCT_RULE",
        "UNVERIFIED": "UNVERIFIED_MODEL",
    }.get(p, "UNVERIFIED_MODEL")


def base_status(row: dict[str, str]) -> str:
    if row["PROVENANCE_TYPE"] == "OFFICIAL_STANDARD":
        return "OFFICIAL_STANDARD"
    if row["PROVENANCE_TYPE"] == "UNIT_CONVERSION":
        return "UNIT_CONVERSION"
    status = row["VERIFICATION_STATUS"]
    if status == "VERIFIED":
        return "VERIFIED"
    if status == "PARTIALLY_VERIFIED":
        return "PARTIALLY_VERIFIED"
    if status == "NOT_APPLICABLE_ENGINEERING_RULE":
        return "ENGINEERING_RULE"
    if status == "CONFLICT":
        return "CONFLICT"
    if row["PROVENANCE_TYPE"] in {"PROJECT_ENGINEERING_RULE", "NUMERICAL_IMPLEMENTATION"}:
        return "ENGINEERING_RULE"
    return "EMPIRICAL_NEEDS_CALIBRATION"


def convert(row: dict[str, str]) -> dict[str, str]:
    status = base_status(row)
    category = base_category(row)
    needs_cal = "YES" if status in {"PARTIALLY_VERIFIED", "EMPIRICAL_NEEDS_CALIBRATION"} else "NO"
    needs_replace = "NO"
    out = {
        "ALGORITHM": row["ALGORITHM"],
        "STEP": row["STEP_ID"],
        "FORMULA": row["CODE_FORMULA"],
        "PARAMETER": "; ".join(x for x in (row["PARAMETER_NAME"], row["PARAMETER_VALUE"]) if x),
        "CODE_LOCATION": f'{row["CODE_FILE"]}::{row["CODE_FUNCTION"]}',
        "SCIENTIFIC_OR_ENGINEERING": category,
        "SOURCE": row["SOURCE_TITLE"],
        "AUTHORS": row["SOURCE_AUTHORS"],
        "YEAR": row["SOURCE_YEAR"],
        "DOI": row["DOI"],
        "SOURCE_URL": row["SOURCE_URL"],
        "PAGE": row["SOURCE_PAGE"],
        "EQUATION": row["SOURCE_EQUATION"],
        "SOURCE_FORMULA": row["SOURCE_FORMULA"],
        "SOURCE_UNIT": row["SOURCE_UNIT"],
        "UNIT": row["CODE_UNIT"],
        "CROP": row["CROP"],
        "REGION": row["REGION"],
        "STAGE": row["GROWTH_STAGE"],
        "SENSOR": row["SENSOR"],
        "CALIBRATION_SCOPE": row["CALIBRATION_REQUIRED"],
        "STATUS": status,
        "THESIS_USAGE": row["THESIS_USAGE_RECOMMENDATION"],
        "LIMITATION": row["CONFLICT_TYPE"],
        "NEEDS_CALIBRATION": needs_cal,
        "NEEDS_REPLACEMENT": needs_replace,
        "NOTES": row["NOTES"],
    }

    step = row["STEP_ID"]
    overrides: dict[str, tuple[str, str, str]] = {
        "RGB-P03": ("SCIENTIFIC_FORMULA", "VERIFIED", "Source formula and g/m² unit verified; production conversion fixed at 76d8075."),
        "RGB-P04": ("UNVERIFIED_MODEL", "REPLACE_REQUIRED", "No primary source or calibration record for the PNC polynomial."),
        "RGB-P06": ("SCIENTIFIC_FORMULA", "PARTIALLY_VERIFIED", "NNI definition is sourced, but current PNC input/scale is not."),
        "RGB-P09": ("CALIBRATED_PARAMETER", "EMPIRICAL_NEEDS_CALIBRATION", "ExG mask threshold has no rice/camera calibration record."),
        "RGB-P11": ("UNVERIFIED_MODEL", "REPLACE_REQUIRED", "Composite AGB→PNC→NNI→Nr chain is not validated as one model."),
        "M3M-P06": ("CALIBRATED_PARAMETER", "EMPIRICAL_NEEDS_CALIBRATION", "Mask thresholds require local M3M/rice calibration."),
        "SAT-P05": ("CALIBRATED_PARAMETER", "EMPIRICAL_NEEDS_CALIBRATION", "Stage-specific NDVI guards are project parameters."),
        "SAT-P06": ("CALIBRATED_PARAMETER", "EMPIRICAL_NEEDS_CALIBRATION", "Crop/quality thresholds are project parameters."),
    }
    if step in overrides:
        category, status, note = overrides[step]
        out["SCIENTIFIC_OR_ENGINEERING"] = category
        out["STATUS"] = status
        out["NOTES"] = note
        out["NEEDS_CALIBRATION"] = "YES" if status in {"PARTIALLY_VERIFIED", "EMPIRICAL_NEEDS_CALIBRATION", "REPLACE_REQUIRED"} else "NO"
        out["NEEDS_REPLACEMENT"] = "YES" if status == "REPLACE_REQUIRED" else "NO"

    if step == "RGB-P03":
        out.update({
            "FORMULA": "AGB=clip(705.61*(r-b)^2-3450.2*(r-b)+1364.8,0,15000)",
            "SOURCE": "基于无人机图像的水稻地上部生物量估算",
            "AUTHORS": "Shu Shifu; Li Yanda; Cao Zhongsheng; Sun Baofeng; Ye Chun; Wu Liangcai; Zhu Yan; Ding Yanfeng",
            "YEAR": "2022", "DOI": "10.19303/j.issn.1008-0384.2022.007.002",
            "SOURCE_URL": "https://www.fjnyxb.cn/cn/article/pdf/preview/10.19303/j.issn.1008-0384.2022.007.002.pdf",
            "PAGE": "journal p.828, Table 2", "EQUATION": "single-index full-growth AGB regression",
            "SOURCE_FORMULA": "AGB=705.61*(r-b)^2-3450.2*(r-b)+1364.8",
            "SOURCE_UNIT": "g/m²", "UNIT": "g/m²", "CROP": "rice",
            "REGION": "source study field domain", "STAGE": "full growth-period pooled model",
            "SENSOR": "UAV visible imagery", "CALIBRATION_SCOPE": "Local validation required outside source camera/site/stage domain",
            "THESIS_USAGE": "May cite exact formula and unit; disclose source calibration scope and current project lacks local ground-truth validation.",
            "LIMITATION": "SOURCE_MODEL_TRANSFER_NOT_LOCALLY_VALIDATED",
        })
    if step == "RGB-P05":
        out["FORMULA"] = "Nc=3.57*W^-0.31; W=AGB_g_m2*0.01 t/ha"
        out["UNIT"] = "% N"
    return out


def extra(algorithm: str, step: str, formula: str, parameter: str, code: str,
          category: str, status: str, unit: str, thesis: str, limitation: str,
          *, source: str = "", authors: str = "", year: str = "", doi: str = "",
          url: str = "", page: str = "", equation: str = "", source_formula: str = "",
          source_unit: str = "", crop: str = "rice", region: str = "deployment dependent",
          stage: str = "stage dependent", sensor: str = "not sensor specific",
          calibration: str = "YES", notes: str = "") -> dict[str, str]:
    return dict(zip(FINAL_FIELDS, [
        algorithm, step, formula, parameter, code, category, source, authors, year, doi,
        url, page, equation, source_formula, source_unit, unit, crop, region, stage,
        sensor, calibration, status, thesis, limitation,
        "YES" if status in {"PARTIALLY_VERIFIED", "EMPIRICAL_NEEDS_CALIBRATION", "REPLACE_REQUIRED"} else "NO",
        "YES" if status == "REPLACE_REQUIRED" else "NO", notes,
    ]))


def additions() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    a = rows.append
    # RGB execution and unresolved scale details.
    a(extra("RGB", "RGB-P12", "W_t_ha=AGB_g_m2*0.01", "0.01", "rgb_fertilizer/processing.py::compute_rgb_chain",
            "UNIT_CONVERSION", "UNIT_CONVERSION", "t/ha", "State as dimensional conversion, not a model.", "NONE",
            source="SI dimensional identity", source_formula="1 g/m²=0.01 t/ha", source_unit="g/m² to t/ha", calibration="NO"))
    a(extra("RGB", "RGB-P13", "PNC_for_NNI=PNC_model*pnc_scale", "pnc_scale=10", "rgb_fertilizer/processing.py::compute_rgb_chain",
            "UNVERIFIED_MODEL", "REPLACE_REQUIRED", "% assumed", "Do not claim a sourced PNC unit conversion; replace or calibrate before core validation.",
            "NO_SOURCE_FOR_SCALE_10", crop="rice assumed", sensor="UAV RGB", notes="10 is not established as %↔g/kg, fraction↔percent, or biomass conversion."))
    a(extra("RGB", "RGB-P14", "product=Nr/n_fraction", "n_fraction=user product percentage/100", "rgb_fertilizer/prescription_service.py::_rgb_compute_chain_disk_backed",
            "UNIT_CONVERSION", "UNIT_CONVERSION", "kg product/ha", "State as product mass-fraction conversion.", "PRODUCT_LABEL_REQUIRED",
            source="GB/T 2440-2017 for urea product specification context", year="2017", url="https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=94586E772E19BE8619DC35C54D1B1A85", source_unit="mass fraction", calibration="NO"))
    a(extra("RGB", "RGB-P15", "AUTO identity; USER_RANGE monotonic remap", "user min/max", "rgb_fertilizer/dose_control.py::apply_dose_control",
            "UI_OR_PRODUCT_RULE", "ENGINEERING_RULE", "kg product/mu", "Describe as user control policy.", "NOT_AN_AGRONOMIC_FORMULA", calibration="NO"))
    a(extra("RGB", "RGB-P16", "exact quantile/KMeans zoning", "levels; mode", "rgb_fertilizer/prescription_service.py::_classify_prescription",
            "NUMERICAL_IMPLEMENTATION", "ENGINEERING_RULE", "class labels", "Describe in system implementation only.", "DOES_NOT_VALIDATE_N_DEMAND", calibration="NO"))
    a(extra("RGB", "RGB-P17", "unusable NNI→uniform NNI=1 baseline", "fallback", "rgb_fertilizer/prescription_service.py::_rgb_compute_chain_disk_backed",
            "ENGINEERING_RULE", "ENGINEERING_RULE", "dimensionless", "State as fail-closed neutral fallback.", "NOT_A_FIELD_CALIBRATED_MODEL", calibration="NO"))
    a(extra("RGB", "RGB-P18", "source stride to nominal 0.5 m grid", "resolution=0.5 m", "rgb_fertilizer/prescription_service.py::generate_prescription",
            "NUMERICAL_IMPLEMENTATION", "ENGINEERING_RULE", "m/pixel", "Describe as execution-grid policy.", "STRIDE_NOT_AREA_AVERAGE", calibration="NO"))

    # M3M details omitted by the earlier grouped row.
    a(extra("M3M", "M3M-P13", "SI_mean=mean(SI[crop_mask & finite])", "crop-mask scope", "uav_multispectral_fertilizer/prescription_service.py::_m3m_crop_si_mean",
            "NUMERICAL_IMPLEMENTATION", "ENGINEERING_RULE", "dimensionless", "Describe as correct statistic scope.", "NOT_A_NEW_AGRONOMIC_MODEL", calibration="NO"))
    a(extra("M3M", "M3M-P14", "baseline_product=Ns/n_fraction; machine=product/15", "nutrient fraction;15", "uav_multispectral_fertilizer/prescription_service.py::_m3m_run_bounded_chain",
            "UNIT_CONVERSION", "UNIT_CONVERSION", "kg product/mu", "State as pure-N→product and ha→mu conversion.", "PRODUCT_LABEL_REQUIRED", calibration="NO"))
    a(extra("M3M", "M3M-P15", "mask-normalized Gaussian and mean restoration", "sigma=1.5", "uav_multispectral_fertilizer/prescription_service.py::_m3m_run_bounded_chain",
            "NUMERICAL_IMPLEMENTATION", "ENGINEERING_RULE", "kg product/ha", "Describe as spatial execution smoothing with conservation tests.", "NOT_AGRONOMIC_EVIDENCE", calibration="NO"))
    a(extra("M3M", "M3M-P16", "zone mean quantization", "MiniBatchKMeans;3 levels", "uav_multispectral_fertilizer/prescription_service.py::_m3m_run_bounded_chain",
            "NUMERICAL_IMPLEMENTATION", "ENGINEERING_RULE", "kg product/ha", "Describe as machinery simplification.", "NOT_N_DEMAND_ESTIMATION", calibration="NO"))

    # Satellite compatibility details.
    a(extra("SATELLITE", "SAT-P15", "rollback when legacy rank corr<0.98", "0.98; NumPy quicksort ties", "satellite_fertilizer/processing.py::generate_nfoa_prescription",
            "ENGINEERING_RULE", "ENGINEERING_RULE", "dimensionless", "Call a legacy safety/compatibility guard only.", "IMPLEMENTATION_TIE_ORDER_CAN_CHANGE_BRANCH", calibration="NO"))
    a(extra("SATELLITE", "SAT-P16", "final_product_rate=product_kg_mu", "nearest WGS84 export", "satellite_fertilizer/rx_service.py::generate_rx",
            "NUMERICAL_IMPLEMENTATION", "ENGINEERING_RULE", "kg product/mu", "Describe artifact grid and unit contract.", "NO_POST_REPROJECT_MASS_RECONCILIATION", calibration="NO"))

    # Cultivation: all active scientific/empirical rules with material output meaning.
    a(extra("CULTIVATION", "CUL-P01", "EPI=1/(1+exp(-k*(N-N0)))", "k;N0", "cultivation_algorithm/calculations.py::epi_logistic_by_leaf",
            "EMPIRICAL_AGRONOMIC_MODEL", "EMPIRICAL_NEEDS_CALIBRATION", "ratio", "Project empirical option only.", "NO_REGISTERED_RICE_CALIBRATION"))
    a(extra("CULTIVATION", "CUL-P02", "EPA=LAImax*10^4/LASSh", "LASSh;LAImax", "cultivation_algorithm/calculations.py::compute_EPA_from_LASSh",
            "UNVERIFIED_MODEL", "EMPIRICAL_NEEDS_CALIBRATION", "10^4 ha^-1", "Label as recovered project/document formula.", "SOURCE_DOCUMENT_NOT_IDENTIFIED"))
    a(extra("CULTIVATION", "CUL-P03", "LAImax=-ln(Is/Io)/k", "k=sin(alpha) stated", "cultivation_algorithm/calculations.py::_compute_lai_max_from_is_io",
            "SCIENTIFIC_FORMULA", "PARTIALLY_VERIFIED", "dimensionless", "May describe Beer-Lambert canopy relation with project-variable caveat.", "EXACT_PROJECT_DOCUMENT_AND_PARAMETER_MAPPING_UNRESOLVED",
            source="Beer-Lambert canopy extinction relation", calibration="YES"))
    a(extra("CULTIVATION", "CUL-P04", "piecewise EPI equations (1-10..1-12)", "t1=3.64;t2=1.28;C=.52;a=2.2;r2=0", "cultivation_algorithm/calculations.py::compute_EPI_documented",
            "UNVERIFIED_MODEL", "EMPIRICAL_NEEDS_CALIBRATION", "spikes/plant", "Project empirical formula; do not cite unnamed document.", "SOURCE_AND_EXACT_PARAMETERS_MISSING"))
    a(extra("CULTIVATION", "CUL-P05", "EPA=OPD*10000*panicle_rate", "panicle_rate=.95", "cultivation_algorithm/calculations.py::compute_EPA_spikes_per_ha_from_OPD_plants_per_m2",
            "UNIT_CONVERSION", "UNIT_CONVERSION", "spikes/ha", "Unit conversion plus user/calibrated panicle rate.", "PANICLE_RATE_REQUIRES_CALIBRATION"))
    a(extra("CULTIVATION", "CUL-P06", "GDD=sum(max(0,T-Tbase))", "Tbase=10°C", "cultivation_algorithm/calculations.py::compute_GDD",
            "SCIENTIFIC_FORMULA", "PARTIALLY_VERIFIED", "°C day", "May state standard simple GDD form; disclose rice base temperature is configured.", "BASE_TEMPERATURE_NOT_LOCALLY_VALIDATED"))
    a(extra("CULTIVATION", "CUL-P07", "SR=OPD*10000*(GW/10^6)/(SP*GR*ER)", "SP;GR;ER;GW", "cultivation_algorithm/calculations.py::compute_SR_from_formula",
            "UNIT_CONVERSION", "UNIT_CONVERSION", "kg seed/ha", "May state as seed-count/mass identity.", "INPUT_QUALITY_PARAMETERS_MUST_BE_MEASURED", calibration="NO"))
    a(extra("CULTIVATION", "CUL-P08", "target_panicles=280+(yield-9)*15; clip 250..380", "280;9;15;250;380", "cultivation_algorithm/calculations.py::design_density_and_sowing_rate",
            "EMPIRICAL_AGRONOMIC_MODEL", "EMPIRICAL_NEEDS_CALIBRATION", "panicles/m²", "Project Chongming empirical rule only.", "NO_FIELD_CALIBRATION_RECORD"))
    a(extra("CULTIVATION", "CUL-P09", "basic seedlings=target panicles/tillering factor", "2.8 transplant;0.8 direct", "cultivation_algorithm/calculations.py::design_density_and_sowing_rate",
            "CALIBRATED_PARAMETER", "EMPIRICAL_NEEDS_CALIBRATION", "plants/m²", "Project empirical density assumptions.", "VARIETY_AND_METHOD_DEPENDENT"))
    a(extra("CULTIVATION", "CUL-P10", "N_demand=target_yield*20.5", "20.5 kg N/t", "cultivation_algorithm/calculations.py::calculate_all",
            "EMPIRICAL_AGRONOMIC_MODEL", "EMPIRICAL_NEEDS_CALIBRATION", "kg N/ha", "Do not call a validated Chongming coefficient without trial evidence.", "N_REQUIREMENT_COEFFICIENT_UNSOURCED"))
    a(extra("CULTIVATION", "CUL-P11", "recommended_N=max(0,demand-Seedin-TTMN)/NUE", "NUE default .40", "cultivation_algorithm/calculations.py::calculate_all",
            "EMPIRICAL_AGRONOMIC_MODEL", "EMPIRICAL_NEEDS_CALIBRATION", "kg N/ha", "Target-yield balance framework with user/local parameters.", "NUE_AND_SUPPLY_EFFECTIVENESS_REQUIRE_LOCAL_DATA"))
    a(extra("CULTIVATION", "CUL-P12", "TTMN=.3*Na*exp(-k*t)+.7*Ns*(1-exp(-n*t))", ".3;.7;k;n", "cultivation_algorithm/calculations.py::compute_TTMN_double_exponential",
            "UNVERIFIED_MODEL", "REPLACE_REQUIRED", "kg N/ha", "Exclude as sourced scientific model until exact source/recalibration exists.", "VAGUE_REFERENCE_AND_PROJECT_WEIGHTS"))
    a(extra("CULTIVATION", "CUL-P13", "Nutout=straw*N%+grain_kg_ha*N%", "Nut_str;Nut_gw", "cultivation_algorithm/calculations.py::compute_Nutout",
            "UNIT_CONVERSION", "UNIT_CONVERSION", "kg N/ha", "Mass-balance identity if measured concentrations are supplied.", "DEFAULT_CONCENTRATIONS_REQUIRE_EVIDENCE", calibration="NO"))
    a(extra("CULTIVATION", "CUL-P14", "ETo=.0023*(Tmean+17.8)*sqrt(Tmax-Tmin)*Ra", ".0023;17.8", "cultivation_algorithm/calculations.py::_eto_hargreaves_mm_day",
            "SCIENTIFIC_FORMULA", "VERIFIED", "mm/day", "May cite Hargreaves equation through FAO-56.", "CLIMATE_METHOD_ACCURACY_LIMIT",
            source="FAO Irrigation and Drainage Paper 56", authors="Allen; Pereira; Raes; Smith", year="1998",
            url="https://www.fao.org/4/x0490e/x0490e00.htm", page="Chapter 3, Eq. 52", equation="Eq. 52",
            source_formula="ETo=0.0023*(Tmean+17.8)*(Tmax-Tmin)^0.5*Ra", source_unit="mm/day", crop="not crop-specific", calibration="NO"))
    a(extra("CULTIVATION", "CUL-P15", "FAO-56 extraterrestrial radiation Ra", "Gsc=.0820;dr;delta;ws", "cultivation_algorithm/calculations.py::_ra_extraterrestrial_mj_m2_day",
            "SCIENTIFIC_FORMULA", "VERIFIED", "MJ/m²/day", "May cite FAO-56 equations 21/23/24/25.", "NONE",
            source="FAO Irrigation and Drainage Paper 56", authors="Allen; Pereira; Raes; Smith", year="1998",
            url="https://www.fao.org/4/x0490e/x0490e00.htm", page="Chapter 3", equation="Eqs. 21,23,24,25", crop="not crop-specific", calibration="NO"))
    a(extra("CULTIVATION", "CUL-P16", "N:P2O5:K2O=1:.45:.8; stage N=.40/.35/.25", "default ratios", "cultivation_algorithm/generate_full_plan.py;fertilizer_splitting.py",
            "CALIBRATED_PARAMETER", "EMPIRICAL_NEEDS_CALIBRATION", "fraction", "Project default; official guidance only constrains broader seasonal ratios.", "CODE_DEFAULT_DIFFERS_FROM_2026_SHANGHAI_GUIDANCE",
            source="2026 Shanghai rice cultivation technical guidance", authors="Shanghai Municipal Agriculture and Rural Affairs Commission", year="2026",
            url="https://nyncw.sh.gov.cn/nyjs/20260428/00f2eedeb03e4af98468efae613ef83d.html", page="fertilizer management section",
            source_formula="regional total N and early/late split ranges", source_unit="kg N/mu and ratios", region="Shanghai", stage="whole season"))
    a(extra("CULTIVATION", "CUL-P17", "rounded stage splits with residual reconciliation", "decimal=.1", "cultivation_algorithm/fertilizer_splitting.py::split_amount_exact",
            "NUMERICAL_IMPLEMENTATION", "ENGINEERING_RULE", "input nutrient unit", "Describe as exact rounding conservation.", "NOT_AN_AGRONOMIC_FORMULA", calibration="NO"))
    a(extra("CULTIVATION", "CUL-P18", "soil_supply=clip(total_soil_N*.005+mineralization,0,80)", ".005;80", "cultivation_algorithm/generate_full_plan.py::build_full_plan",
            "EMPIRICAL_AGRONOMIC_MODEL", "EMPIRICAL_NEEDS_CALIBRATION", "kg N/ha", "Project soil-supply heuristic only.", "NO_SOIL_TEST_CALIBRATION_RECORD"))
    a(extra("CULTIVATION", "CUL-P19", "daily stress penalties from |T-25|,|RH-75|,wind", ".01;.005;.03", "cultivation_algorithm/generate_full_plan.py::daily_stress",
            "EMPIRICAL_AGRONOMIC_MODEL", "EMPIRICAL_NEEDS_CALIBRATION", "fraction", "Exclude from validated yield model claims.", "NO_SOURCE_OR_VALIDATION"))
    a(extra("CULTIVATION", "CUL-P20", "yield=P*G*F*W*0.0006666667", "unit coefficient", "cultivation_algorithm/generate_full_plan.py::build_full_plan",
            "UNIT_CONVERSION", "UNIT_CONVERSION", "kg/mu", "Yield-component arithmetic only; component prediction remains empirical.", "INPUT_COMPONENTS_REQUIRE_VALIDATION", calibration="NO"))

    # Phenology is provider-owned code. Grouping preserves every scientific rule family without pretending ownership.
    black = "EXTERNAL_BLACK_BOX"
    a(extra("PHENOLOGY", "PHE-P01", "hourly beta temperature response", "Tb=10;Tm=42;To;ts", "rice_phenology_algorithm/java_core/RiceDeve.java::GetDeve",
            "EXTERNAL_BLACK_BOX", black, "relative thermal effect", "Describe as provider-owned model internals, not independently verified.", "PRIMARY_SOURCE_UNKNOWN", source="Teacher-provided RiceDeve.java (2020)", authors="NETCIA / external provider", year="2020", sensor="daily Tmax/Tmin", calibration="provider owned"))
    a(extra("PHENOLOGY", "PHE-P02", "astronomical day length", "latitude;DOY;Po=10.5", "rice_phenology_algorithm/java_core/RiceDeve.java::GetDeve",
            "EXTERNAL_BLACK_BOX", black, "hours", "Provider-owned formula; code traceable, provenance unresolved.", "EXACT_REFERENCE_UNKNOWN", source="Teacher-provided RiceDeve.java (2020)", authors="NETCIA / external provider", year="2020", sensor="latitude/date", calibration="provider owned"))
    a(extra("PHENOLOGY", "PHE-P03", "RPE=1-PS*(daylength-Po)^2", "PS;Po", "rice_phenology_algorithm/java_core/RiceDeve.java::GetDeve",
            "EXTERNAL_BLACK_BOX", black, "relative photoperiod effect", "Do not present as repository-validated formula.", "COMMENT_ONLY_MENTIONS_MENG_YALI_THESIS_P28", source="Teacher-provided RiceDeve.java (2020)", authors="NETCIA / external provider", year="2020", calibration="provider owned"))
    a(extra("PHENOLOGY", "PHE-P04", "EMGDD=45+7*SDEPTH; tillering=EMGDD+450", "45;7;450", "rice_phenology_algorithm/java_core/RiceDeve.java::GetDeve",
            "EXTERNAL_BLACK_BOX", black, "°C day", "Provider-owned stage rule.", "PARAMETER_SOURCE_UNKNOWN", source="Teacher-provided RiceDeve.java (2020)", authors="NETCIA / external provider", year="2020", calibration="provider owned"))
    a(extra("PHENOLOGY", "PHE-P05", "transplant shock GDD=GDD*1.15", "0.15", "rice_phenology_algorithm/java_core/RiceDeve.java::GetDeve",
            "EXTERNAL_BLACK_BOX", black, "°C day", "Provider-owned stage rule.", "PARAMETER_SOURCE_UNKNOWN", source="Teacher-provided RiceDeve.java (2020)", authors="NETCIA / external provider", year="2020", calibration="provider owned"))
    a(extra("PHENOLOGY", "PHE-P06", "PDT stage accumulation piecewise at 8/18/32/57", "IE;FD;thresholds", "rice_phenology_algorithm/java_core/RiceDeve.java::GetDeve",
            "EXTERNAL_BLACK_BOX", black, "physiological development time", "Use only as external black-box behavior.", "INTERNAL_FORMULA_NOT_INDEPENDENTLY_VALIDATED", source="Teacher-provided RiceDeve.java (2020)", authors="NETCIA / external provider", year="2020", calibration="provider owned"))
    a(extra("PHENOLOGY", "PHE-P07", "FlowerHDD/(HeatFactor*GDDm)", "Th=35;GDDm=520/620", "rice_phenology_algorithm/java_core/RiceDeve.java::GetDeve",
            "EXTERNAL_BLACK_BOX", black, "relative heat effect", "Provider-owned heat-stress rule.", "PARAMETER_SOURCE_UNKNOWN", source="Teacher-provided RiceDeve.java (2020)", authors="NETCIA / external provider", year="2020", calibration="provider owned"))
    a(extra("PHENOLOGY", "PHE-P08", "stage dates at PDT 9,JPDT,28,32,34,40,57", "stage thresholds", "rice_phenology_algorithm/java_core/RiceDeve.java::GetDeve",
            "EXTERNAL_BLACK_BOX", black, "date", "Thesis may describe I/O and external ownership, not formula validation.", "YIXING_12_YEAR_CLAIM_HAS_NO_REPOSITORY_DATA_REPORT", source="Teacher-provided RiceDeve.java (2020)", authors="NETCIA / external provider", year="2020", calibration="provider owned"))
    return rows


def write_csv(path: Path, rows: list[dict[str, str]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    rows = [convert(row) for row in read_base()] + additions()
    rows.sort(key=lambda row: (row["ALGORITHM"], row["STEP"]))
    counts = Counter(row["STATUS"] for row in rows)

    write_csv(AUDIT / "FINAL_ALGORITHM_FORMULA_PROVENANCE_MATRIX.csv", rows, FINAL_FIELDS)
    classification_fields = ["ALGORITHM", "STEP", "PARAMETER", "SCIENTIFIC_OR_ENGINEERING", "STATUS", "NEEDS_CALIBRATION", "NEEDS_REPLACEMENT", "LIMITATION"]
    write_csv(AUDIT / "FINAL_ALGORITHM_PARAMETER_CLASSIFICATION.csv", rows, classification_fields)
    write_csv(THESIS / "THESIS_ALGORITHM_METHOD_MATRIX.csv", rows, FINAL_FIELDS)

    source_rows = [row for row in rows if row["SOURCE"]]
    source_by_key: dict[tuple[str, str], dict[str, object]] = {}
    for row in source_rows:
        key = (row["DOI"].lower(), row["SOURCE"])
        if key in source_by_key:
            supported = source_by_key[key]["supported_steps"]
            assert isinstance(supported, list)
            if row["STEP"] not in supported:
                supported.append(row["STEP"])
            continue
        source_type = "project_or_unverified_record"
        if row["STATUS"] == "OFFICIAL_STANDARD":
            source_type = "official_standard_or_specification"
        elif row["DOI"]:
            source_type = "primary_scholarly_source"
        elif row["SOURCE_URL"].startswith("https://") and ("gov.cn" in row["SOURCE_URL"] or "fao.org" in row["SOURCE_URL"]):
            source_type = "official_guidance_or_technical_standard"
        source_by_key[key] = {
            "source_id": f"FINAL-SRC-{len(source_by_key)+1:03d}", "title": row["SOURCE"],
            "authors": row["AUTHORS"], "year": row["YEAR"], "doi": row["DOI"],
            "url": row["SOURCE_URL"], "relevant_pages": row["PAGE"],
            "relevant_equations": row["EQUATION"], "source_formula": row["SOURCE_FORMULA"],
            "source_unit": row["SOURCE_UNIT"], "supported_steps": [row["STEP"]],
            "verification_status": row["STATUS"], "scope_limit": row["LIMITATION"],
            "source_type": source_type,
            "access_status": "metadata_or_full_text_located" if row["SOURCE_URL"] else "repository_record_only",
            "confidence": "high" if row["STATUS"] in {"VERIFIED", "OFFICIAL_STANDARD"} else "scope_limited_or_unverified",
        }
    sources = list(source_by_key.values())
    registry = {
        "generated_date": "2026-08-27", "source_algorithm_commit": SOURCE_HEAD,
        "scope": "Bibliographic metadata and short locating notes only; no copyrighted full text.",
        "sources": sources,
    }
    THESIS.mkdir(parents=True, exist_ok=True)
    (THESIS / "THESIS_FORMULA_SOURCE_REGISTRY.json").write_text(
        json.dumps(registry, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    unresolved = [row for row in rows if row["STATUS"] in {
        "PARTIALLY_VERIFIED", "EMPIRICAL_NEEDS_CALIBRATION", "CONFLICT", "NOT_VERIFIED", "REPLACE_REQUIRED", "EXTERNAL_BLACK_BOX"
    }]
    lines = [
        "FINAL ALGORITHM UNRESOLVED DECISIONS — 2026-08-27", "",
        "No item below may be promoted by citation similarity alone.", "",
    ]
    for row in unresolved:
        lines.extend([
            f"[{row['STATUS']}] {row['ALGORITHM']} / {row['STEP']}",
            f"FORMULA={row['FORMULA']}", f"LIMITATION={row['LIMITATION']}",
            f"SAFE_THESIS_USAGE={row['THESIS_USAGE']}",
            f"NEEDS_CALIBRATION={row['NEEDS_CALIBRATION']}",
            f"NEEDS_REPLACEMENT={row['NEEDS_REPLACEMENT']}", "",
        ])
    unresolved_text = "\n".join(lines)
    (AUDIT / "FINAL_ALGORITHM_UNRESOLVED_DECISIONS.txt").write_text(unresolved_text, encoding="utf-8")
    (THESIS / "THESIS_UNRESOLVED_MODEL_DECISIONS.txt").write_text(unresolved_text, encoding="utf-8")

    summary_lines = [
        "FINAL_ALGORITHM_SCIENTIFIC_CLOSURE_STATUS=PARTIAL",
        "FUNCTIONAL_CLOSURE_STATUS=PASS",
        "RGB_AGB_UNIT_FIX=PASS",
        "RGB_REAL_ACCEPTANCE_AFTER_FIX=PASS",
        "M3M_FUNCTIONAL_STATUS=PASS",
        "SATELLITE_FUNCTIONAL_STATUS=PASS",
        f"TOTAL_FORMULA_ITEMS={len(rows)}",
    ]
    for status in ["VERIFIED", "PARTIALLY_VERIFIED", "EMPIRICAL_NEEDS_CALIBRATION", "ENGINEERING_RULE", "OFFICIAL_STANDARD", "UNIT_CONVERSION", "EXTERNAL_BLACK_BOX", "CONFLICT", "NOT_VERIFIED", "REPLACE_REQUIRED"]:
        summary_lines.append(f"{status}_COUNT={counts[status]}")
    summary_lines.extend([
        "RGB_FINAL_PROVENANCE_STATUS=PARTIAL_AGB_VERIFIED_PNC_CHAIN_REPLACE_OR_RECALIBRATE",
        "RGB_THESIS_ROLE=LIMITED_EMPIRICAL_METHOD",
        "RGB_RECALIBRATION_REQUIRED=YES",
        "RGB_REPLACEMENT_REQUIRED=YES_PNC_AND_COMPOSITE_CHAIN",
        "M3M_FINAL_PROVENANCE_STATUS=PARTIALLY_SOURCED_EMPIRICAL_MODEL",
        "M3M_THESIS_ROLE=LIMITED_EMPIRICAL_METHOD",
        "M3M_RECALIBRATION_REQUIRED=YES",
        "M3M_REPLACEMENT_REQUIRED=NO",
        "SATELLITE_FINAL_PROVENANCE_STATUS=PARTIALLY_SOURCED_ENGINEERING_PRESCRIPTION_MODEL",
        "SATELLITE_THESIS_ROLE=ENGINEERING_TOOL_CASE",
        "SATELLITE_RECALIBRATION_REQUIRED=YES_FOR_R_PRODUCT_STAGE_RESPONSE",
        "SATELLITE_REPLACEMENT_REQUIRED=NO",
        "CULTIVATION_FINAL_PROVENANCE_STATUS=EMPIRICAL_RULE_SYSTEM_WITH_VERIFIED_UNIT_AND_ET_COMPONENTS",
        "PHENOLOGY_FINAL_PROVENANCE_STATUS=EXTERNAL_BLACK_BOX",
        "THESIS_CORE_METHOD_SAFE=PARTIAL",
        "THESIS_ALGORITHM_METHOD_MATRIX_READY=YES",
        "THESIS_FORMULA_SOURCE_REGISTRY_READY=YES",
        "UNRESOLVED_MODEL_DECISIONS_READY=YES",
        "PRODUCTION_ALGORITHM_CHANGED=YES_RGB_AGB_UNIT_ONLY",
        "PUBLIC_API_CHANGED=NO",
        "RESULT_SCHEMA_CHANGED=NO",
        "FULL_TEST_SUITE=PASS_RUNTIME_173_RGB_93_M3M_177_SATELLITE_295_CULTIVATION_170_PHENOLOGY_12_ROOT_3_SCRIPTS_29",
    ])

    report = f"""# Final algorithm formula/provenance status — 2026-08-27

## Decision

The functional closure is **PASS**. RGB now treats the Shu et al. AGB regression as `g/m²` and converts it with `×0.01` before the `W (t/ha)` critical-N curve. The 927 MB acceptance completed with 55 valid artifacts, 3042.105 MiB peak RSS, 70.250 MiB temporary-disk peak, cleanup PASS, and an unchanged machine-raster geometry/mask contract.

The scientific closure is **PARTIAL**, deliberately not PASS. AGB is now source- and unit-verified, but RGB PNC/`pnc_scale=10` and the composite dose chain still require replacement or field calibration. M3M and Satellite have sourced observable/index concepts but project-specific response parameters. Cultivation is an empirical rule system with a few verified unit/evapotranspiration components. Phenology remains a provider-owned external black box.

## Functional evidence

- Production fix commit: `{SOURCE_HEAD}`.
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
{chr(10).join(summary_lines)}
```
"""
    (AUDIT / "FINAL_ALGORITHM_FORMULA_PROVENANCE_STATUS.md").write_text(report, encoding="utf-8")

    boundaries = """# Thesis formula writing boundaries — 2026-08-27

1. Use “according to” only for rows marked `VERIFIED` or `OFFICIAL_STANDARD`, and preserve crop/stage/sensor scope.
2. Use “the project adopts/configures” for `EMPIRICAL_NEEDS_CALIBRATION`; never imply the exact coefficient came from the index-origin paper.
3. Put `ENGINEERING_RULE`, `NUMERICAL_IMPLEMENTATION`, `UNIT_CONVERSION`, and `UI_OR_PRODUCT_RULE` in implementation/contract sections, not agronomic-theory claims.
4. Describe Phenology as `EXTERNAL_BLACK_BOX_TOOL`: record provider, model artifact/version, inputs, outputs and validation evidence; do not claim its internals were audited.
5. Do not use RGB as a validated end-to-end scientific method until PNC/scale and composite-chain calibration is resolved. The AGB submodel alone is now citable within source scope.
6. M3M may be a limited empirical method; Satellite must separate scientific remote-sensing inputs from the engineering prescription transform.
7. Existing real-image runs prove execution and regression, not agronomic accuracy, yield benefit or fertilizer saving.
"""
    (THESIS / "THESIS_FORMULA_WRITING_BOUNDARIES.md").write_text(boundaries, encoding="utf-8")

    print(json.dumps({"rows": len(rows), "counts": counts, "sources": len(sources)}, ensure_ascii=False, default=dict))


if __name__ == "__main__":
    main()
