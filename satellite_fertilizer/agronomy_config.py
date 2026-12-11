"""Pure agronomy configuration helpers used by algorithm modules.

This module intentionally avoids importing app/runtime objects to prevent
cross-layer coupling and circular imports.
"""

from __future__ import annotations

import os
from copy import deepcopy
from datetime import UTC, datetime


RICE_STAGE_CONFIG = {
    "early_recovery": {"dat_min": 0, "dat_max": 7, "k": 0.0, "mmin": 1.0, "mmax": 1.0, "L": 1.0, "U": 1.0, "allow_quant": False},
    "tillering_1": {"dat_min": 7, "dat_max": 20, "k": 1.2, "mmin": 0.85, "mmax": 1.20, "L": 0.85, "U": 1.20, "allow_quant": True},
    "tillering_2": {"dat_min": 20, "dat_max": 35, "k": 1.1, "mmin": 0.80, "mmax": 1.25, "L": 0.80, "U": 1.25, "allow_quant": True},
    "panicle_init": {"dat_min": 35, "dat_max": 50, "k": 1.0, "mmin": 0.85, "mmax": 1.20, "L": 0.85, "U": 1.20, "allow_quant": True},
    "stem_elongation": {"dat_min": 50, "dat_max": 65, "k": 0.9, "mmin": 0.85, "mmax": 1.15, "L": 0.85, "U": 1.15, "allow_quant": True},
    "booting": {"dat_min": 65, "dat_max": 80, "k": 0.6, "mmin": 0.90, "mmax": 1.10, "L": 0.90, "U": 1.10, "allow_quant": True},
    "late_stage": {"dat_min": 80, "dat_max": 999, "k": 0.0, "mmin": 1.0, "mmax": 1.0, "L": 1.0, "U": 1.0, "allow_quant": False},
}

# Wheat uses an independent stage table so tuning can evolve without touching rice.
# NOTE: thresholds here are engineering defaults and must be finalized by agronomy review.
WHEAT_STAGE_CONFIG = {
    "seedling_recovery": {"dat_min": 0, "dat_max": 20, "k": 0.2, "mmin": 0.95, "mmax": 1.05, "L": 0.95, "U": 1.05, "allow_quant": False},
    "tillering": {"dat_min": 20, "dat_max": 45, "k": 1.0, "mmin": 0.85, "mmax": 1.20, "L": 0.85, "U": 1.20, "allow_quant": True},
    "jointing": {"dat_min": 45, "dat_max": 70, "k": 1.1, "mmin": 0.82, "mmax": 1.24, "L": 0.82, "U": 1.24, "allow_quant": True},
    "booting_heading": {"dat_min": 70, "dat_max": 95, "k": 0.9, "mmin": 0.85, "mmax": 1.18, "L": 0.85, "U": 1.18, "allow_quant": True},
    "grain_fill": {"dat_min": 95, "dat_max": 120, "k": 0.5, "mmin": 0.90, "mmax": 1.10, "L": 0.90, "U": 1.10, "allow_quant": True},
    "mature_late": {"dat_min": 120, "dat_max": 999, "k": 0.0, "mmin": 1.0, "mmax": 1.0, "L": 1.0, "U": 1.0, "allow_quant": False},
}

CROP_STAGE_CONFIG_MAP = {
    "rice": RICE_STAGE_CONFIG,
    "wheat": WHEAT_STAGE_CONFIG,
}

CROP_ALGO_CONFIG = {
    "rice": {
        "index_policy": {
            "primary_index": "ndre_with_ndvi_guard",
            "ndvi_weight": 0.08,
            "ndvi_guard_min": 0.16,
            "score_fusion": {
                "enabled": False,
                "ndre_weight": 0.78,
                "ndvi_weight": 0.22,
                "osavi_weight": 0.0,
                "texture_weight": 0.0,
                "bias": 0.0,
                "texture_window": 3,
                "score_min": 0.0,
                "score_max": 1.0,
            },
            "notes": "rice_ndre_primary_ndvi_guard",
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "primary_index": "ndre_with_ndvi_guard", "ndvi_weight": 0.10, "ndvi_guard_min": 0.18, "notes": "rice_early_sensitive"},
                {"dat_min": 35, "dat_max": 70, "primary_index": "ndre_with_ndvi_guard", "ndvi_weight": 0.08, "ndvi_guard_min": 0.16, "notes": "rice_mid_balanced"},
                {"dat_min": 70, "dat_max": 1000, "primary_index": "ndre_with_ndvi_guard", "ndvi_weight": 0.05, "ndvi_guard_min": 0.14, "notes": "rice_late_stable"},
            ],
        },
        "valid_pixel_policy": {
            "water_ndvi_max": 0.18,
            "water_ndre_max": 0.08,
            "ndvi_relax_factor": 1.0,
            "ndvi_floor": 0.12,
            "connected_min_pixels": int(os.environ.get("AGRO_RICE_VALID_MIN_PIXELS", "0") or "0"),
            "remove_border_touching": os.environ.get("AGRO_RICE_VALID_DROP_BORDER", "0").strip() == "1",
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "ndvi_relax_factor": 0.90, "ndvi_floor": 0.10, "water_ndvi_max": 0.20, "notes": "rice_early_relax_ndvi"},
                {"dat_min": 35, "dat_max": 1000, "ndvi_relax_factor": 1.00, "ndvi_floor": 0.12, "water_ndvi_max": 0.18, "notes": "rice_mid_late_default"},
            ],
        },
        "reference_policy": {
            "p_low": 88.0,
            "p_high": 97.0,
            "edge_buffer_pixels": int(os.environ.get("AGRO_RICE_REF_EDGE_BUFFER_PIXELS", "0") or "0"),
            "bright_cap_percentile": float(os.environ.get("AGRO_RICE_REF_BRIGHT_CAP_PERCENTILE", "99.5") or "99.5"),
            "min_ref_pixels": int(os.environ.get("AGRO_RICE_REF_MIN_REF_PIXELS", "24") or "24"),
            "connected_min_pixels": int(os.environ.get("AGRO_RICE_REF_MIN_PIXELS", "0") or "0"),
            "remove_border_touching": os.environ.get("AGRO_RICE_REF_DROP_BORDER", "0").strip() == "1",
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "p_low": 86.0, "p_high": 96.0, "notes": "rice_early_ref_window"},
                {"dat_min": 35, "dat_max": 1000, "p_low": 88.0, "p_high": 97.0, "notes": "rice_mid_late_ref_window"},
            ],
        },
        "response_policy": {
            "early_gain": 1.08,
            "normal_gain": 1.00,
            "late_gain": 0.72,
            "transition_days": float(os.environ.get("AGRO_RICE_RESPONSE_TRANSITION_DAYS", "3.0") or "3.0"),
            "curve": [
                {"dat_min": 0, "dat_max": 35, "gain": 1.08},
                {"dat_min": 35, "dat_max": 70, "gain": 1.00},
                {"dat_min": 70, "dat_max": 1000, "gain": 0.72},
            ],
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "normal_gain": 1.08, "notes": "rice_early_sensitive"},
                {"dat_min": 35, "dat_max": 70, "normal_gain": 1.00, "notes": "rice_mid_balanced"},
                {"dat_min": 70, "dat_max": 1000, "normal_gain": 0.72, "notes": "rice_late_converge"},
            ],
        },
        "execution_policy": {
            "low_max_bias": 0.01,
            "normal_max_bias": -0.01,
            "low_floor": 0.85,
            "normal_ceil": 1.15,
            "mean_conservation_enabled": os.environ.get("AGRO_RICE_MEAN_CONSERVATION", "1").strip() != "0",
            "mean_conservation_max_scale_shift": float(os.environ.get("AGRO_RICE_MEAN_CONSERVATION_MAX_SHIFT", "0.25") or "0.25"),
            "mean_conservation_mode": str(os.environ.get("AGRO_RICE_MEAN_CONSERVATION_MODE", "strict") or "strict").strip().lower(),
            "mean_conservation_tolerance": float(os.environ.get("AGRO_RICE_MEAN_CONSERVATION_TOL", "0.02") or "0.02"),
            "mean_conservation_max_iter": int(os.environ.get("AGRO_RICE_MEAN_CONSERVATION_MAX_ITER", "5") or "5"),
            "zone_count": 3,
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "low_max_bias": 0.01, "normal_max_bias": -0.01, "notes": "rice_early_stable"},
                {"dat_min": 35, "dat_max": 1000, "low_max_bias": 0.02, "normal_max_bias": -0.02, "notes": "rice_late_tighter"},
            ],
        },
        "scene_policy": {
            "score_base": 100.0,
            "age_weight": 2.2,
            "age_penalty_cap": 60.0,
            "cloud_weight": 0.9,
            "cloud_penalty_cap": 45.0,
            "coverage_weight": 80.0,
            "coverage_penalty_cap": 40.0,
            "scl_missing_penalty": 8.0,
            "ready_score_threshold": 70.0,
            "hard_cloud_ratio_pct": 45.0,
            "hard_coverage_ratio_min": 0.35,
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "age_weight": 2.0, "cloud_weight": 0.95, "notes": "rice_early_scene"},
                {"dat_min": 35, "dat_max": 1000, "age_weight": 2.2, "cloud_weight": 0.9, "notes": "rice_mid_late_scene"},
            ],
        },
    },
    "wheat": {
        "index_policy": {
            "primary_index": "ndre",
            "ndvi_weight": 0.12,
            "ndvi_guard_min": 0.0,
            "score_fusion": {
                "enabled": False,
                "ndre_weight": 0.80,
                "ndvi_weight": 0.20,
                "osavi_weight": 0.0,
                "texture_weight": 0.0,
                "bias": 0.0,
                "texture_window": 3,
                "score_min": 0.0,
                "score_max": 1.0,
            },
            "notes": "wheat_rededge_primary",
            "stage_segments": [
                {
                    "dat_min": 0,
                    "dat_max": 35,
                    "primary_index": "score_fusion",
                    "ndvi_weight": 0.35,
                    "score_fusion": {
                        "enabled": True,
                        "ndre_weight": 0.65,
                        "ndvi_weight": 0.30,
                        "osavi_weight": 0.0,
                        "texture_weight": 0.05,
                        "bias": 0.0,
                        "texture_window": 3,
                        "score_min": 0.0,
                        "score_max": 1.0,
                    },
                    "notes": "wheat_sparse_canopy_score_fusion"
                },
                {"dat_min": 35, "dat_max": 70, "primary_index": "ndre", "ndvi_weight": 0.12, "notes": "wheat_jointing_rededge_primary"},
                {"dat_min": 70, "dat_max": 1000, "primary_index": "ndre", "ndvi_weight": 0.08, "notes": "wheat_late_stable"},
            ],
        },
        "valid_pixel_policy": {
            "sparse_ndvi_max": 0.16,
            "sparse_ndre_max": 0.05,
            "ndvi_relax_factor": 1.0,
            "ndvi_floor": 0.12,
            "connected_min_pixels": int(os.environ.get("AGRO_WHEAT_VALID_MIN_PIXELS", "0") or "0"),
            "remove_border_touching": os.environ.get("AGRO_WHEAT_VALID_DROP_BORDER", "0").strip() == "1",
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "ndvi_relax_factor": 0.82, "ndvi_floor": 0.12, "sparse_ndvi_max": 0.18, "notes": "wheat_sparse_canopy"},
                {"dat_min": 35, "dat_max": 1000, "ndvi_relax_factor": 1.00, "ndvi_floor": 0.12, "sparse_ndvi_max": 0.16, "notes": "wheat_default_canopy"},
            ],
        },
        "reference_policy": {
            "early_low": 82.0,
            "early_high": 96.0,
            "mid_low": 86.0,
            "mid_high": 97.0,
            "p_low": 86.0,
            "p_high": 97.0,
            "zscore_limit": 2.5,
            "texture_var_percentile": float(os.environ.get("AGRO_WHEAT_REF_TEXTURE_VAR_PERCENTILE", "80.0") or "80.0"),
            "texture_window": int(os.environ.get("AGRO_WHEAT_REF_TEXTURE_WINDOW", "5") or "5"),
            "min_ref_pixels": int(os.environ.get("AGRO_WHEAT_REF_MIN_REF_PIXELS", "24") or "24"),
            "connected_min_pixels": int(os.environ.get("AGRO_WHEAT_REF_MIN_PIXELS", "0") or "0"),
            "remove_border_touching": os.environ.get("AGRO_WHEAT_REF_DROP_BORDER", "0").strip() == "1",
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "p_low": 82.0, "p_high": 96.0, "zscore_limit": 2.8, "notes": "wheat_early_ref"},
                {"dat_min": 35, "dat_max": 70, "p_low": 86.0, "p_high": 97.0, "zscore_limit": 2.5, "notes": "wheat_mid_ref"},
                {"dat_min": 70, "dat_max": 1000, "p_low": 88.0, "p_high": 98.0, "zscore_limit": 2.3, "notes": "wheat_late_ref"},
            ],
        },
        "response_policy": {
            "early_gain": 0.78,
            "peak_gain": 1.12,
            "late_gain": 0.68,
            "transition_days": float(os.environ.get("AGRO_WHEAT_RESPONSE_TRANSITION_DAYS", "3.0") or "3.0"),
            "curve": [
                {"dat_min": 0, "dat_max": 35, "gain": 0.78},
                {"dat_min": 35, "dat_max": 70, "gain": 1.12},
                {"dat_min": 70, "dat_max": 1000, "gain": 0.68},
            ],
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "early_gain": 0.78, "notes": "wheat_early_conservative"},
                {"dat_min": 35, "dat_max": 70, "peak_gain": 1.12, "notes": "wheat_jointing_sensitive"},
                {"dat_min": 70, "dat_max": 1000, "late_gain": 0.68, "notes": "wheat_late_converge"},
            ],
        },
        "execution_policy": {
            "low_max_bias": -0.01,
            "normal_max_bias": 0.02,
            "low_floor": 0.80,
            "normal_ceil": 1.20,
            "mean_conservation_enabled": os.environ.get("AGRO_WHEAT_MEAN_CONSERVATION", "1").strip() != "0",
            "mean_conservation_max_scale_shift": float(os.environ.get("AGRO_WHEAT_MEAN_CONSERVATION_MAX_SHIFT", "0.25") or "0.25"),
            "mean_conservation_mode": str(os.environ.get("AGRO_WHEAT_MEAN_CONSERVATION_MODE", "strict") or "strict").strip().lower(),
            "mean_conservation_tolerance": float(os.environ.get("AGRO_WHEAT_MEAN_CONSERVATION_TOL", "0.02") or "0.02"),
            "mean_conservation_max_iter": int(os.environ.get("AGRO_WHEAT_MEAN_CONSERVATION_MAX_ITER", "5") or "5"),
            "zone_count": int(os.environ.get("AGRO_WHEAT_ZONE_COUNT", "3") or "3"),
            "zone1_max": float(os.environ.get("AGRO_WHEAT_ZONE1_MAX", "0.88") or "0.88"),
            "zone2_max": float(os.environ.get("AGRO_WHEAT_ZONE2_MAX", "0.93") or "0.93"),
            "zone3_max": float(os.environ.get("AGRO_WHEAT_ZONE3_MAX", "1.07") or "1.07"),
            "zone4_max": float(os.environ.get("AGRO_WHEAT_ZONE4_MAX", "1.14") or "1.14"),
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "low_max_bias": -0.01, "normal_max_bias": 0.02, "notes": "wheat_early_elastic"},
                {"dat_min": 35, "dat_max": 70, "low_max_bias": -0.02, "normal_max_bias": 0.03, "zone_count": 5, "notes": "wheat_jointing_high_demand"},
                {"dat_min": 70, "dat_max": 1000, "low_max_bias": -0.01, "normal_max_bias": 0.02, "notes": "wheat_late_default"},
            ],
        },
        "scene_policy": {
            "score_base": 100.0,
            "age_weight": 2.6,
            "age_penalty_cap": 65.0,
            "cloud_weight": 0.85,
            "cloud_penalty_cap": 45.0,
            "coverage_weight": 85.0,
            "coverage_penalty_cap": 42.0,
            "scl_missing_penalty": 10.0,
            "ready_score_threshold": 72.0,
            "hard_cloud_ratio_pct": 45.0,
            "hard_coverage_ratio_min": 0.35,
            "stage_segments": [
                {"dat_min": 0, "dat_max": 35, "age_weight": 2.4, "coverage_weight": 90.0, "notes": "wheat_early_scene"},
                {"dat_min": 35, "dat_max": 70, "age_weight": 3.0, "coverage_weight": 95.0, "ready_score_threshold": 75.0, "notes": "wheat_jointing_scene"},
                {"dat_min": 70, "dat_max": 1000, "age_weight": 2.2, "coverage_weight": 80.0, "notes": "wheat_late_scene"},
            ],
        },
    },
}

_CROP_LABELS = {
    "rice": "水稻",
    "wheat": "小麦",
}

CROP_CALIBRATION_STATUS = {
    "rice": {"status": "baseline_ready"},
    "wheat": {"status": "engineering_default_pending_review"},
}

AGRONOMY_CONFIG_VERSION = os.environ.get("AGRONOMY_CONFIG_VERSION", "jiangzhehu-v1.0")

# Backward-compatible baseline thresholds.
# config.py / crops.py / processing.py 仍会读取这个变量，所以不能删除。
AGRONOMY_THRESHOLDS = {
    "valid_pixel_thresholds": {
        "ndvi_min_with_true_red": float(os.environ.get("AGRO_NDVI_MIN_TRUE_RED", "0.25") or "0.25"),
        "ndre_min_two_band": float(os.environ.get("AGRO_NDRE_MIN_TWO_BAND", "0.05") or "0.05"),
        "adaptive": {
            "enabled": os.environ.get("AGRO_ADAPTIVE_VALID_THRESHOLDS", "0").strip() == "1",
            "min_samples": int(os.environ.get("AGRO_ADAPTIVE_MIN_SAMPLES", "400") or "400"),
            "ndvi_percentile": float(os.environ.get("AGRO_ADAPTIVE_NDVI_PERCENTILE", "30") or "30"),
            "ndre_percentile": float(os.environ.get("AGRO_ADAPTIVE_NDRE_PERCENTILE", "25") or "25"),
            "ndvi_floor": float(os.environ.get("AGRO_ADAPTIVE_NDVI_FLOOR", "0.12") or "0.12"),
            "ndre_floor": float(os.environ.get("AGRO_ADAPTIVE_NDRE_FLOOR", "0.03") or "0.03"),
        },
    },
    "ndre_reference_percentiles": {
        "low": float(os.environ.get("AGRO_NDRE_REF_LOW", "90") or "90"),
        "high": float(os.environ.get("AGRO_NDRE_REF_HIGH", "98") or "98"),
        "adaptive": {
            "enabled": os.environ.get("AGRO_ADAPTIVE_REF_WINDOW", "0").strip() == "1",
            "min_samples": int(os.environ.get("AGRO_ADAPTIVE_REF_MIN_SAMPLES", "500") or "500"),
            "coverage_gate": float(os.environ.get("AGRO_ADAPTIVE_REF_COVERAGE_GATE", "0.12") or "0.12"),
            "mid_low": float(os.environ.get("AGRO_ADAPTIVE_REF_MID_LOW", "85") or "85"),
            "mid_high": float(os.environ.get("AGRO_ADAPTIVE_REF_MID_HIGH", "95") or "95"),
        },
    },
    "reference_estimator": {
        "sparse_method": str(os.environ.get("AGRO_REFERENCE_SPARSE_METHOD", "percentile") or "percentile").strip().lower(),
    },
    "smoothing": {},
    "execution_zone_multipliers": {
        "low_max": float(os.environ.get("AGRO_ZONE_LOW_MAX", "0.93") or "0.93"),
        "normal_max": float(os.environ.get("AGRO_ZONE_NORMAL_MAX", "1.07") or "1.07"),
    },
    "spatial_adaptive": {
        "enabled": os.environ.get("AGRO_SPATIAL_ADAPTIVE", "1").strip() != "0",
        "satellite_gsd_threshold_m": float(os.environ.get("AGRO_SATELLITE_GSD_THRESHOLD_M", "5.0") or "5.0"),
        "satellite_sigma": float(os.environ.get("AGRO_SATELLITE_SIGMA", "0.5") or "0.5"),
        "uav_sigma": float(os.environ.get("AGRO_UAV_SIGMA", "1.5") or "1.5"),
        "uav_erosion_iterations": int(os.environ.get("AGRO_UAV_EROSION_ITERATIONS", "1") or "1"),
    },
    "stage_weak_enhance": {
        "enabled": os.environ.get("AGRO_STAGE_WEAK_ENHANCE", "0").strip() == "1",
        "k_month_multipliers": {
            "1": float(os.environ.get("AGRO_STAGE_K_M01", "0.95") or "0.95"),
            "2": float(os.environ.get("AGRO_STAGE_K_M02", "0.95") or "0.95"),
            "3": float(os.environ.get("AGRO_STAGE_K_M03", "0.98") or "0.98"),
            "4": float(os.environ.get("AGRO_STAGE_K_M04", "1.00") or "1.00"),
            "5": float(os.environ.get("AGRO_STAGE_K_M05", "1.02") or "1.02"),
            "6": float(os.environ.get("AGRO_STAGE_K_M06", "1.03") or "1.03"),
            "7": float(os.environ.get("AGRO_STAGE_K_M07", "1.02") or "1.02"),
            "8": float(os.environ.get("AGRO_STAGE_K_M08", "1.00") or "1.00"),
            "9": float(os.environ.get("AGRO_STAGE_K_M09", "0.98") or "0.98"),
            "10": float(os.environ.get("AGRO_STAGE_K_M10", "0.97") or "0.97"),
            "11": float(os.environ.get("AGRO_STAGE_K_M11", "0.96") or "0.96"),
            "12": float(os.environ.get("AGRO_STAGE_K_M12", "0.95") or "0.95"),
        },
    },
}

REGION_ALIASES = {
    "js": "jiangsu",
    "江苏": "jiangsu",
    "江苏省": "jiangsu",
    "sh": "shanghai",
    "上海": "shanghai",
    "上海市": "shanghai",
}

REGION_AGRONOMY_CONFIG = {
    "default": {
        "label": "默认区域",
        "status": "baseline",
        "crops": {},
    },
    "jiangsu": {
        "label": "江苏",
        "status": "regional_pending_field_validation",
        "notes": "江苏稻麦区区域校准；建议后续按苏南/苏中/苏北继续细分。",
        "crops": {
            "rice": {
                "stage_scale": {
                    "tillering_1": {"k": 1.03, "mmin": 0.84, "mmax": 1.22},
                    "tillering_2": {"k": 1.03, "mmin": 0.79, "mmax": 1.27},
                    "panicle_init": {"k": 1.05, "mmin": 0.84, "mmax": 1.22},
                    "stem_elongation": {"k": 1.02, "mmin": 0.84, "mmax": 1.17},
                    "booting": {"k": 0.95, "mmin": 0.90, "mmax": 1.10},
                },
                "algo_overrides": {
                    "valid_pixel_policy": {
                        "ndvi_floor": 0.13,
                    },
                    "reference_policy": {
                        "p_low": 87.0,
                        "p_high": 97.0,
                    },
                    "zone_policy": {
                        "low_max_bias": -0.01,
                        "normal_max_bias": 0.02,
                    },
                },
            },
            "wheat": {
                "stage_scale": {
                    "tillering": {"k": 1.02},
                    "jointing": {"k": 1.06, "mmin": 0.81, "mmax": 1.25},
                    "booting_heading": {"k": 1.03},
                },
                "algo_overrides": {
                    "valid_pixel_policy": {
                        "ndvi_floor": 0.14,
                    },
                    "zone_policy": {
                        "zone_count": 5,
                    },
                },
            },
        },
    },
    "shanghai": {
        "label": "上海",
        "status": "regional_reference_ready",
        "notes": "上海以稻茬麦、单季晚粳稻为主，偏重抗湿、防倒和氮肥后移约束。",
        "crops": {
            "rice": {
                "stage_scale": {
                    "tillering_1": {"k": 0.98, "mmin": 0.87, "mmax": 1.18},
                    "tillering_2": {"k": 1.00, "mmin": 0.84, "mmax": 1.22},
                    "panicle_init": {"k": 1.03, "mmin": 0.86, "mmax": 1.20},
                    "stem_elongation": {"k": 1.02, "mmin": 0.86, "mmax": 1.16},
                    "booting": {"k": 0.90, "mmin": 0.92, "mmax": 1.08},
                },
                "algo_overrides": {
                    "valid_pixel_policy": {
                        "ndvi_floor": 0.14,
                        "water_ndvi_max": 0.17,
                    },
                    "reference_policy": {
                        "p_low": 89.0,
                        "p_high": 97.5,
                    },
                    "zone_policy": {
                        "low_max_bias": -0.015,
                        "normal_max_bias": 0.015,
                    },
                },
                "local_n_reference": {
                    "season_total_n_kg_mu_range": [16.0, 18.0],
                    "notes": "上海浦东部分主导粳稻品种栽培要点多为每亩纯氮16–18kg；不同品种有16–18、18–20、13–16等差异，应优先按品种/土测结果覆盖。",
                },
            },
            "wheat": {
                "stage_scale": {
                    "tillering": {"k": 0.98, "mmin": 0.87, "mmax": 1.18},
                    "jointing": {"k": 1.05, "mmin": 0.83, "mmax": 1.23},
                    "booting_heading": {"k": 1.03, "mmin": 0.86, "mmax": 1.18},
                },
                "algo_overrides": {
                    "valid_pixel_policy": {
                        "ndvi_floor": 0.15,
                    },
                    "zone_policy": {
                        "zone_count": 5,
                        "low_max_bias": -0.01,
                        "normal_max_bias": 0.02,
                    },
                },
                "local_n_reference": {
                    "season_total_n_kg_mu": 16.0,
                    "base_seedling_share": 0.60,
                    "jointing_booting_share": 0.40,
                },
            },
        },
    },
}


def normalize_crop_type(crop_type: str | None) -> str:
    key = str(crop_type or "rice").strip().lower() or "rice"
    return key if key in CROP_STAGE_CONFIG_MAP else "rice"


def get_crop_stage_params(crop_type: str, dat: int) -> tuple[str, dict]:
    dat_val = max(0, int(dat))
    stage_config = CROP_STAGE_CONFIG_MAP[normalize_crop_type(crop_type)]
    for stage_name, cfg in stage_config.items():
        if int(cfg["dat_min"]) <= dat_val < int(cfg["dat_max"]):
            return stage_name, dict(cfg)
    fallback_stage_name = max(stage_config.items(), key=lambda kv: int(kv[1].get("dat_max", 0)))[0]
    return fallback_stage_name, dict(stage_config[fallback_stage_name])


def get_rice_stage_params(dat: int) -> tuple[str, dict]:
    return get_crop_stage_params("rice", dat)


def get_wheat_stage_params(dat: int) -> tuple[str, dict]:
    return get_crop_stage_params("wheat", dat)


def _build_crop_schema_package(crop_key: str, stage_name: str, stage_cfg: dict) -> dict:
    return {
        "crop_type": str(crop_key),
        "stage_name": str(stage_name),
        "stage_config": dict(stage_cfg),
        "thresholds": deepcopy(AGRONOMY_THRESHOLDS),
        "algo": deepcopy(CROP_ALGO_CONFIG.get(crop_key, CROP_ALGO_CONFIG["rice"])),
    }


def normalize_region_code(region_code: str | None) -> str:
    key = str(region_code or "default").strip().lower()
    mapped = REGION_ALIASES.get(key, key)
    return mapped if mapped in REGION_AGRONOMY_CONFIG else "default"


def _deep_merge(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = deepcopy(v)
    return out


def _apply_region_stage_scale(stage: dict, stage_name: str, region_crop_cfg: dict) -> dict:
    out = dict(stage)
    scale = dict((region_crop_cfg.get("stage_scale") or {}).get(stage_name) or {})
    for key in ("k", "mmin", "mmax", "L", "U"):
        if key in scale:
            out[key] = float(scale[key])
    return out


def get_agronomy_config_snapshot(dat: int, crop_type: str = "rice", region_code: str | None = None) -> dict:
    crop_key = normalize_crop_type(crop_type)
    region_key = normalize_region_code(region_code)
    region_cfg = deepcopy(REGION_AGRONOMY_CONFIG.get(region_key) or REGION_AGRONOMY_CONFIG["default"])
    region_crop_cfg = deepcopy((region_cfg.get("crops") or {}).get(crop_key) or {})
    stage_name, stage_cfg = get_crop_stage_params(crop_key, dat)
    stage = _apply_region_stage_scale(dict(stage_cfg), stage_name, region_crop_cfg)
    crop_schema = _build_crop_schema_package(crop_key=crop_key, stage_name=stage_name, stage_cfg=stage)
    if region_crop_cfg.get("algo_overrides"):
        crop_schema["algo"] = _deep_merge(
            crop_schema.get("algo") or {},
            region_crop_cfg.get("algo_overrides") or {},
        )
    crop_calibration = deepcopy(CROP_CALIBRATION_STATUS.get(crop_key, {"status": "unknown"}))
    crop_calibration.update({
        "region_code": region_key,
        "region_label": region_cfg.get("label"),
        "region_status": region_cfg.get("status"),
    })
    return {
        "version": str(AGRONOMY_CONFIG_VERSION),
        "snapshot_time": datetime.now(UTC).isoformat(),
        "dat": int(max(0, int(dat))),
        "growth_days": int(max(0, int(dat))),
        "crop_type": crop_key,
        "crop_label": _CROP_LABELS.get(crop_key, crop_key),
        "region_code": region_key,
        "region_label": region_cfg.get("label"),
        "region_calibration": {
            "region_code": region_key,
            "region_label": region_cfg.get("label"),
            "status": region_cfg.get("status"),
            "notes": region_cfg.get("notes"),
            "crop_local_reference": region_crop_cfg.get("local_n_reference") or {},
        },
        "crop_calibration": crop_calibration,
        "stage_name": stage_name,
        "allow_quant": bool(stage.get("allow_quant", False)),
        "crop_schema": crop_schema,
        # Backward-compatible mirrors (deprecated): keep for callers not yet migrated to crop_schema.
        "stage_params": dict(crop_schema.get("stage_config") or {}),
        "thresholds": deepcopy(crop_schema.get("thresholds") or {}),
        "effective_thresholds": deepcopy(crop_schema.get("thresholds") or {}),
        "crop_algo": deepcopy(crop_schema.get("algo") or {}),
        "effective": {**stage, "allow_quant": bool(stage.get("allow_quant", False))},
    }

