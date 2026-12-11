from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

try:
    import scipy.ndimage as ndi  # type: ignore
except Exception:  # pragma: no cover
    ndi = None

from agronomy_config import get_agronomy_config_snapshot, normalize_crop_type
from config import APP_LOGGER_NAMESPACE

logger = logging.getLogger(APP_LOGGER_NAMESPACE).getChild('crops')


def _resolve_stage_gain_from_curve(curve_cfg: list[dict] | tuple[dict, ...] | None, dat: int) -> tuple[float | None, dict]:
    if not curve_cfg:
        return None, {"source": "none"}
    dat_safe = max(0, int(dat))
    for item in curve_cfg:
        seg = dict(item or {})
        try:
            dmin = int(seg.get("dat_min", 0))
            dmax = int(seg.get("dat_max", 10_000))
            gain = float(seg.get("gain", 1.0))
        except Exception:
            continue
        if dmin <= dat_safe < dmax:
            return float(gain), {
                "source": "curve",
                "segment": {"dat_min": int(dmin), "dat_max": int(dmax), "gain": float(gain)},
            }
    return None, {"source": "curve_no_match"}


def _resolve_policy_with_segment(policy_cfg: dict | None, dat: int, stage_name: str) -> tuple[dict, dict]:
    base = dict(policy_cfg or {})
    segments = list(base.pop("stage_segments", []) or [])
    dat_safe = max(0, int(dat))
    stage_key = str(stage_name or "").strip().lower()
    for item in segments:
        seg = dict(item or {})
        try:
            dmin = int(seg.get("dat_min", 0))
            dmax = int(seg.get("dat_max", 10_000))
        except Exception:
            continue
        if not (dmin <= dat_safe < dmax):
            continue
        stages = seg.get("stages")
        if stages:
            allow = {str(x).strip().lower() for x in (stages or [])}
            if stage_key not in allow:
                continue
        seg_meta = dict(seg)
        seg_meta["dat_min"] = int(dmin)
        seg_meta["dat_max"] = int(dmax)
        merged = dict(base)
        merged.update({k: v for k, v in seg.items() if k not in {"stages"}})
        return merged, {
            "source": "segment",
            "dat": int(dat_safe),
            "stage": stage_key,
            "selected": seg_meta,
        }
    return dict(base), {"source": "base", "dat": int(dat_safe), "stage": stage_key}


def _component_filter_mask(mask: np.ndarray, min_pixels: int, remove_border_touching: bool) -> tuple[np.ndarray, dict]:
    src = np.asarray(mask, dtype=bool)
    min_px = max(0, int(min_pixels))
    remove_border = bool(remove_border_touching)
    details: dict[str, object] = {
        "enabled": bool(min_px > 0 or remove_border),
        "min_pixels": int(min_px),
        "remove_border_touching": remove_border,
        "applied": False,
        "components_total": 0,
        "components_kept": 0,
        "removed_by_size_pixels": 0,
        "removed_by_border_pixels": 0,
    }
    if not details["enabled"]:
        return src, details
    if ndi is None:
        details["reason"] = "ndi_missing"
        return src, details

    structure = np.ones((3, 3), dtype=np.uint8)
    labels, count = ndi.label(src.astype(np.uint8), structure=structure)
    keep = np.zeros_like(src, dtype=bool)
    kept = 0
    removed_size = 0
    removed_border = 0
    for lid in range(1, int(count) + 1):
        comp = labels == lid
        comp_px = int(np.count_nonzero(comp))
        if comp_px <= 0:
            continue
        touch_border = bool(np.any(comp[0, :]) or np.any(comp[-1, :]) or np.any(comp[:, 0]) or np.any(comp[:, -1]))
        if min_px > 0 and comp_px < min_px:
            removed_size += comp_px
            continue
        if remove_border and touch_border:
            removed_border += comp_px
            continue
        keep |= comp
        kept += 1

    details.update(
        {
            "applied": True,
            "components_total": int(count),
            "components_kept": int(kept),
            "removed_by_size_pixels": int(removed_size),
            "removed_by_border_pixels": int(removed_border),
        }
    )
    return keep, details


def _smoothstep_blend(x: float) -> float:
    t = min(1.0, max(0.0, float(x)))
    return t * t * (3.0 - 2.0 * t)


def _blend_gain(g_left: float, g_right: float, dat: int, center: float, transition_days: float) -> float:
    width = max(1e-6, float(transition_days))
    x = (float(dat) - float(center)) / width
    alpha = _smoothstep_blend(0.5 + 0.5 * x)
    return float((1.0 - alpha) * float(g_left) + alpha * float(g_right))


@dataclass(frozen=True)
class CropIndexPolicy:
    primary_index: str
    ndvi_weight: float
    ndvi_guard_min: float
    notes: str
    segment: dict
    score_fusion: dict


def _normalize_to_unit_interval(arr: np.ndarray, lo: float = -1.0, hi: float = 1.0) -> np.ndarray:
    vals = np.asarray(arr, dtype=np.float32)
    denom = max(1e-6, float(hi) - float(lo))
    scaled = (vals - float(lo)) / denom
    return np.clip(scaled, 0.0, 1.0).astype(np.float32, copy=False)


def _texture_stability_from_index(idx: np.ndarray, window: int = 3) -> np.ndarray:
    vals = np.asarray(idx, dtype=np.float32)
    if ndi is None:
        return np.ones_like(vals, dtype=np.float32)
    size = max(3, int(window))
    if (size % 2) == 0:
        size += 1
    mean = ndi.uniform_filter(vals, size=size)
    mean2 = ndi.uniform_filter(vals * vals, size=size)
    var = np.maximum(0.0, mean2 - mean * mean).astype(np.float32, copy=False)
    # Lower local variance means more stable canopy; map to [0,1] as a positive confidence term.
    vmax = float(np.nanpercentile(var, 95)) if np.any(np.isfinite(var)) else 0.0
    if (not np.isfinite(vmax)) or vmax <= 1e-8:
        return np.ones_like(vals, dtype=np.float32)
    return (1.0 - np.clip(var / vmax, 0.0, 1.0)).astype(np.float32, copy=False)


def _normalize_texture_window_size(window: int | float | None) -> int:
    size = max(3, int(window or 3))
    if (size % 2) == 0:
        size += 1
    return int(size)


def build_primary_index(ndvi: np.ndarray, ndre: np.ndarray, policy: CropIndexPolicy, osavi: np.ndarray | None = None) -> np.ndarray:
    if policy.primary_index == "score_fusion":
        cfg = dict(policy.score_fusion or {})
        if not bool(cfg.get("enabled", False)):
            return np.asarray(ndre, dtype=np.float32)
        ndre_arr = np.asarray(ndre, dtype=np.float32)
        ndvi_arr = np.asarray(ndvi, dtype=np.float32)
        ndre_term = _normalize_to_unit_interval(ndre_arr, lo=-1.0, hi=1.0)
        ndvi_term = _normalize_to_unit_interval(ndvi_arr, lo=-1.0, hi=1.0)
        guard = max(0.0, float(cfg.get("ndvi_guard_min", policy.ndvi_guard_min) or policy.ndvi_guard_min))
        if guard > 1e-6:
            ndvi_term = (ndvi_term * np.clip(ndvi_arr / guard, 0.0, 1.0)).astype(np.float32, copy=False)

        texture_window = _normalize_texture_window_size(cfg.get("texture_window", 3))
        texture_term = _texture_stability_from_index(ndre_arr, window=texture_window)
        if osavi is not None:
            osavi_term = _normalize_to_unit_interval(np.asarray(osavi, dtype=np.float32), lo=-1.0, hi=1.0)
        else:
            osavi_term = ndvi_term

        ndre_w = float(cfg.get("ndre_weight", 0.7) or 0.7)
        ndvi_w = float(cfg.get("ndvi_weight", 0.2) or 0.2)
        osavi_w = float(cfg.get("osavi_weight", 0.0) or 0.0)
        texture_w = float(cfg.get("texture_weight", 0.1) or 0.1)
        bias = float(cfg.get("bias", 0.0) or 0.0)

        weight_sum = ndre_w + ndvi_w + osavi_w + texture_w
        if weight_sum <= 0.0:
            raise ValueError(
                f"score_fusion 权重之和必须大于 0，当前: "
                f"ndre={ndre_w} ndvi={ndvi_w} osavi={osavi_w} texture={texture_w}"
            )
        if abs(weight_sum - 1.0) > 1e-6:
            _raw = (ndre_w, ndvi_w, osavi_w, texture_w)
            ndre_w /= weight_sum
            ndvi_w /= weight_sum
            osavi_w /= weight_sum
            texture_w /= weight_sum
            logger.debug(
                "score_fusion 权重已归一化: raw=%s → normalized=(%.4f, %.4f, %.4f, %.4f)",
                _raw, ndre_w, ndvi_w, osavi_w, texture_w,
            )

        score = (
            np.float32(bias)
            + (np.float32(ndre_w) * ndre_term)
            + (np.float32(ndvi_w) * ndvi_term)
            + (np.float32(osavi_w) * osavi_term)
            + (np.float32(texture_w) * texture_term)
        ).astype(np.float32, copy=False)
        smin = float(cfg.get("score_min", 0.0) or 0.0)
        smax = float(cfg.get("score_max", 1.0) or 1.0)
        if smax <= smin:
            smax = smin + 1e-6
        return np.clip(score, smin, smax).astype(np.float32, copy=False)
    if policy.primary_index == "ndre_blend_ndvi":
        w = min(0.8, max(0.0, float(policy.ndvi_weight)))
        return ((1.0 - w) * np.asarray(ndre, dtype=np.float32) + w * np.asarray(ndvi, dtype=np.float32)).astype(np.float32, copy=False)
    if policy.primary_index == "ndre_with_ndvi_guard":
        guard = max(1e-6, float(policy.ndvi_guard_min))
        ndre_arr = np.asarray(ndre, dtype=np.float32)
        ndvi_arr = np.asarray(ndvi, dtype=np.float32)
        guard_ratio = np.clip(ndvi_arr / guard, 0.0, 1.0).astype(np.float32, copy=False)
        return (ndre_arr * guard_ratio).astype(np.float32, copy=False)
    return np.asarray(ndre, dtype=np.float32)


class CropStrategy:
    name: str = "base"

    def build_index_policy(self, dat: int, stage_name: str, algo_cfg: dict | None = None) -> CropIndexPolicy:
        index_cfg = dict((algo_cfg or {}).get("index_policy") or {})
        selected, segment_meta = _resolve_policy_with_segment(index_cfg, dat=dat, stage_name=stage_name)
        return CropIndexPolicy(
            primary_index=str(selected.get("primary_index", "ndre") or "ndre"),
            ndvi_weight=float(selected.get("ndvi_weight", 0.0) or 0.0),
            ndvi_guard_min=float(selected.get("ndvi_guard_min", 0.0) or 0.0),
            notes=str(selected.get("notes", "default_ndre") or "default_ndre"),
            segment=segment_meta,
            score_fusion=dict(selected.get("score_fusion") or {}),
        )

    def resolve_index_policy(self, dat: int, stage_name: str, algo_cfg: dict | None = None) -> dict:
        policy = self.build_index_policy(dat=dat, stage_name=stage_name, algo_cfg=algo_cfg)
        return {
            "crop_type": self.name,
            "strategy": self.name,
            "primary_index": policy.primary_index,
            "ndvi_weight": float(policy.ndvi_weight),
            "ndvi_guard_min": float(policy.ndvi_guard_min),
            "notes": policy.notes,
            "segment": dict(policy.segment or {}),
            "score_fusion": dict(policy.score_fusion or {}),
        }

    def build_primary_index(
        self,
        ndvi: np.ndarray,
        ndre: np.ndarray,
        dat: int,
        stage_name: str,
        algo_cfg: dict | None = None,
        osavi: np.ndarray | None = None,
    ) -> tuple[np.ndarray, dict]:
        policy = self.build_index_policy(dat=dat, stage_name=stage_name, algo_cfg=algo_cfg)
        runtime = self.resolve_index_policy(dat=dat, stage_name=stage_name, algo_cfg=algo_cfg)
        if policy.primary_index == "score_fusion":
            runtime["score_fusion_runtime"] = {
                "osavi_source": "real" if osavi is not None else "ndvi_proxy",
            }
        return build_primary_index(ndvi=ndvi, ndre=ndre, policy=policy, osavi=osavi), runtime

    def adjust_valid_thresholds(self, ndvi_min: float, ndre_min: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[float, float, dict]:
        return float(ndvi_min), float(ndre_min), {"rule": "default"}

    def refine_valid_mask(self, valid_mask: np.ndarray, ndvi: np.ndarray, ndre: np.ndarray, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[np.ndarray, dict]:
        return np.asarray(valid_mask, dtype=bool), {"rule": "default"}

    def adjust_reference_window(self, p_low_pct: float, p_high_pct: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[float, float, dict]:
        return float(p_low_pct), float(p_high_pct), {"rule": "default"}

    def refine_reference_mask(
        self,
        valid_primary: np.ndarray,
        base_ref_mask: np.ndarray,
        dat: int,
        stage_name: str,
        algo_cfg: dict | None = None,
        valid_mask_2d: np.ndarray | None = None,
    ) -> tuple[np.ndarray, dict]:
        return np.asarray(base_ref_mask, dtype=bool), {"rule": "default"}

    def compute_response(
        self,
        signal: np.ndarray,
        k_stage: float,
        dat: int,
        stage_name: str,
        mmin: float,
        mmax: float,
        mode: str,
        algo_cfg: dict | None = None,
    ) -> tuple[np.ndarray, dict]:
        vals = (1.0 + float(k_stage) * np.asarray(signal, dtype=np.float32)).astype(np.float32, copy=False)
        vals = np.clip(vals, float(mmin), float(mmax)).astype(np.float32, copy=False)
        return vals, {"rule": "default_linear", "mode": str(mode or "si")}

    def adjust_execution_zone_ratios(self, low_max_ratio: float, normal_max_ratio: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[float, float, dict]:
        return float(low_max_ratio), float(normal_max_ratio), {"rule": "default"}

    def build_execution_plan(self, low_max_ratio: float, normal_max_ratio: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[list[float], int, dict]:
        ratios = [float(low_max_ratio), float(normal_max_ratio)]
        return ratios, 3, {"rule": "default_zone_plan", "ratios": ratios}

    def _resolve_valid_thresholds(self, ndvi: np.ndarray, ndre: np.ndarray, valid_thresholds: dict, has_true_red: bool = True) -> tuple[float, float, dict]:
        ndvi_min = float(valid_thresholds.get("ndvi_min_with_true_red", 0.25))
        ndre_min = float(valid_thresholds.get("ndre_min_two_band", 0.05))
        adaptive = dict(valid_thresholds.get("adaptive") or {})
        enabled = bool(adaptive.get("enabled", False))
        details = {
            "enabled": enabled,
            "ndvi_min_base": ndvi_min,
            "ndre_min_base": ndre_min,
            "ndvi_min_used": ndvi_min,
            "ndre_min_used": ndre_min,
        }
        if not enabled:
            return ndvi_min, ndre_min, details
        min_samples = max(32, int(adaptive.get("min_samples", 400) or 400))
        ndvi_pct = float(adaptive.get("ndvi_percentile", 30) or 30)
        ndre_pct = float(adaptive.get("ndre_percentile", 25) or 25)
        ndvi_floor = float(adaptive.get("ndvi_floor", 0.12) or 0.12)
        ndre_floor = float(adaptive.get("ndre_floor", 0.03) or 0.03)
        ndre_finite = np.asarray(ndre, dtype=np.float32)
        ndre_finite = ndre_finite[np.isfinite(ndre_finite)]
        if ndre_finite.size >= min_samples:
            ndre_min = min(ndre_min, max(ndre_floor, float(np.percentile(ndre_finite, ndre_pct))))
        if has_true_red:
            ndvi_finite = np.asarray(ndvi, dtype=np.float32)
            ndvi_finite = ndvi_finite[np.isfinite(ndvi_finite)]
            if ndvi_finite.size >= min_samples:
                ndvi_min = min(ndvi_min, max(ndvi_floor, float(np.percentile(ndvi_finite, ndvi_pct))))
        details.update({"ndvi_min_used": float(ndvi_min), "ndre_min_used": float(ndre_min)})
        return float(ndvi_min), float(ndre_min), details

    def build_valid_mask(
        self,
        ndvi: np.ndarray,
        ndre: np.ndarray,
        base_mask: np.ndarray,
        dat: int,
        stage_name: str,
        algo_cfg: dict | None = None,
        crop_mask: np.ndarray | None = None,
        quality_mask: np.ndarray | None = None,
        valid_thresholds: dict | None = None,
        has_true_red: bool = True,
    ) -> tuple[np.ndarray, dict]:
        ndvi_arr = np.asarray(ndvi, dtype=np.float32)
        ndre_arr = np.asarray(ndre, dtype=np.float32)
        mask = np.asarray(base_mask, dtype=bool).copy()
        ndvi_min, ndre_min, adaptive_details = self._resolve_valid_thresholds(ndvi_arr, ndre_arr, dict(valid_thresholds or {}), has_true_red=bool(has_true_red))
        ndvi_min, ndre_min, threshold_policy = self.adjust_valid_thresholds(ndvi_min=ndvi_min, ndre_min=ndre_min, dat=dat, stage_name=stage_name, algo_cfg=algo_cfg)
        finite_ndre = np.isfinite(ndre_arr)
        finite_ndvi = np.isfinite(ndvi_arr)
        threshold_mask = finite_ndre & (ndre_arr > float(ndre_min))
        if bool(has_true_red):
            threshold_mask &= finite_ndvi & (ndvi_arr > float(ndvi_min))
        mask &= threshold_mask
        pre_crop = int(np.count_nonzero(mask))
        if crop_mask is not None:
            mask &= np.asarray(crop_mask, dtype=bool)
        post_crop = int(np.count_nonzero(mask))
        if quality_mask is not None:
            mask &= np.asarray(quality_mask, dtype=bool)
        post_quality = int(np.count_nonzero(mask))
        mask, policy_refine = self.refine_valid_mask(valid_mask=mask, ndvi=ndvi_arr, ndre=ndre_arr, dat=dat, stage_name=stage_name, algo_cfg=algo_cfg)
        total = max(1, int(mask.size))
        return mask, {
            "ndvi_min_used": float(ndvi_min),
            "ndre_min_used": float(ndre_min),
            "adaptive_thresholds": adaptive_details,
            "threshold_policy": threshold_policy,
            "mask_constraints": {
                "total_pixels": int(mask.size),
                "threshold_count": int(np.count_nonzero(threshold_mask)),
                "joint_count": int(np.count_nonzero(mask)),
                "joint_ratio": float(np.count_nonzero(mask) / total),
                "crop_mask_used": crop_mask is not None,
                "quality_mask_used": quality_mask is not None,
                "policy_refine": policy_refine,
                "pre_valid_ratio": float(pre_crop / total),
                "post_crop_ratio": float(post_crop / total),
                "post_quality_ratio": float(post_quality / total),
                "crop_rule_notes": str((policy_refine or {}).get("rule") or "default"),
            },
        }

    def _resolve_reference_window(
        self,
        *,
        p_low_base: float,
        p_high_base: float,
        ref_percentiles: dict,
        sample_count: int,
        total_valid_pixels: int,
    ) -> tuple[float, float, dict]:
        adaptive = dict((ref_percentiles or {}).get("adaptive") or {})
        enabled = bool(adaptive.get("enabled", False))
        details = {
            "enabled": enabled,
            "p_low_base": float(p_low_base),
            "p_high_base": float(p_high_base),
            "sample_count": int(sample_count),
            "total_valid_pixels": int(total_valid_pixels),
            "strategy": "base",
        }
        if not enabled:
            return float(p_low_base), float(p_high_base), details

        min_samples = max(64, int(adaptive.get("min_samples", 500) or 500))
        coverage_gate = float(adaptive.get("coverage_gate", 0.12) or 0.12)
        coverage = (float(sample_count) / max(1, int(total_valid_pixels))) if total_valid_pixels > 0 else 0.0

        if sample_count >= min_samples and coverage >= coverage_gate:
            p_low_used = float(p_low_base)
            p_high_used = float(p_high_base)
            strategy = "default_dense"
        elif sample_count >= max(128, min_samples // 2):
            p_low_used = float(adaptive.get("mid_low", 85) or 85)
            p_high_used = float(adaptive.get("mid_high", 95) or 95)
            strategy = "mid_widen"
        else:
            p_low_used = float(adaptive.get("sparse_low", 80) or 80)
            p_high_used = float(adaptive.get("sparse_high", 92) or 92)
            strategy = "sparse_widen"

        p_low_used = max(1.0, min(99.0, p_low_used))
        p_high_used = max(p_low_used + 1.0, min(99.9, p_high_used))
        details.update(
            {
                "min_samples": int(min_samples),
                "coverage_gate": float(coverage_gate),
                "coverage": float(coverage),
                "strategy": str(strategy),
                "p_low_used": float(p_low_used),
                "p_high_used": float(p_high_used),
            }
        )
        return float(p_low_used), float(p_high_used), details

    def _resolve_vi_ref(self, valid_primary: np.ndarray, ref_mask: np.ndarray, ref_details: dict, thresholds: dict) -> tuple[float, dict]:
        vals = np.asarray(valid_primary[ref_mask], dtype=np.float32) if np.any(ref_mask) else np.asarray(valid_primary, dtype=np.float32)
        vals = vals[np.isfinite(vals)]
        details = {"method": "fallback_mean", "sample_count": int(vals.size)}
        if vals.size == 0:
            return 0.0, details
        estimator_cfg = dict((thresholds or {}).get("reference_estimator") or {})
        dense_trim_ratio = float(estimator_cfg.get("dense_trim_ratio", 0.10) or 0.10)
        dense_trim_ratio = min(0.35, max(0.0, dense_trim_ratio))
        sparse_method = str(estimator_cfg.get("sparse_method", "median") or "median").strip().lower()
        strategy = str(ref_details.get("strategy") or "").strip().lower()
        ref_count = int(ref_details.get("ref_count") or vals.size)
        min_ref_samples = max(24, int(ref_details.get("min_ref_samples") or 24))
        if strategy == "default_dense" and ref_count >= min_ref_samples:
            sorted_vals = np.sort(vals)
            n = int(sorted_vals.size)
            lo = int(n * dense_trim_ratio)
            hi = max(lo + 1, int(n * (1.0 - dense_trim_ratio)))
            return float(np.mean(sorted_vals[lo:hi])), {
                "method": "trimmed_mean",
                "trim_ratio": dense_trim_ratio,
                "sample_count": int(vals.size),
                "strategy": strategy,
            }
        if sparse_method == "median":
            return float(np.median(vals)), {"method": "median", "sample_count": int(vals.size), "strategy": strategy}
        return float(np.mean(vals)), {"method": "mean", "sample_count": int(vals.size), "strategy": strategy}

    def select_reference_mask(
        self,
        ndvi: np.ndarray,
        ndre: np.ndarray,
        osavi: np.ndarray | None,
        valid_mask: np.ndarray,
        dat: int,
        stage_name: str,
        algo_cfg: dict | None = None,
        ref_percentiles: dict | None = None,
        thresholds: dict | None = None,
    ) -> tuple[np.ndarray, dict, float]:
        valid = np.asarray(valid_mask, dtype=bool)
        if not np.any(valid):
            return valid, {"empty": True, "rule": "no_valid_pixels"}, 0.0
        primary, _index_diag = self.build_primary_index(ndvi=ndvi, ndre=ndre, osavi=osavi, dat=dat, stage_name=stage_name, algo_cfg=algo_cfg)
        valid_primary = primary[valid]
        ref_cfg = dict(ref_percentiles or {})
        p_low = float(ref_cfg.get("low", 90))
        p_high = float(ref_cfg.get("high", 98))
        p_low, p_high, reference_policy = self.adjust_reference_window(p_low_pct=p_low, p_high_pct=p_high, dat=dat, stage_name=stage_name, algo_cfg=algo_cfg)
        p_low, p_high, ref_scene_details = self._resolve_reference_window(
            p_low_base=p_low,
            p_high_base=p_high,
            ref_percentiles=ref_cfg,
            sample_count=int(valid_primary.size),
            total_valid_pixels=int(np.count_nonzero(valid)),
        )
        p_low = max(1.0, min(99.0, float(p_low)))
        p_high = max(p_low + 1.0, min(99.9, float(p_high)))
        p_low_v = float(np.percentile(valid_primary, p_low))
        p_high_v = float(np.percentile(valid_primary, p_high))
        ref_mask_1d = (valid_primary >= p_low_v) & (valid_primary <= p_high_v)
        ref_mask_1d, reference_mask_policy = self.refine_reference_mask(
            valid_primary=valid_primary,
            base_ref_mask=ref_mask_1d,
            dat=dat,
            stage_name=stage_name,
            algo_cfg=algo_cfg,
            valid_mask_2d=valid,
        )
        ref_count = int(np.count_nonzero(ref_mask_1d))
        vi_ref, vi_ref_details = self._resolve_vi_ref(
            valid_primary,
            ref_mask_1d,
            {
                "strategy": str(ref_scene_details.get("strategy") or "base"),
                "ref_count": int(ref_count),
                "min_ref_samples": int(max(24, min(ref_count if ref_count > 0 else 24, int(valid_primary.size)))),
            },
            dict(thresholds or {}),
        )
        ref_mask_2d = np.zeros_like(valid, dtype=bool)
        ref_mask_2d[valid] = np.asarray(ref_mask_1d, dtype=bool)
        return ref_mask_2d, {
            "ref_method": str(vi_ref_details.get("method") or "mean"),
            "reference_window": {"p_low_used": float(p_low), "p_high_used": float(p_high)},
            "reference_window_adaptive": ref_scene_details,
            "reference_policy": reference_policy,
            "reference_mask_policy": reference_mask_policy,
            "vi_ref_details": vi_ref_details,
            "ref_pixels": int(np.count_nonzero(ref_mask_2d)),
            "ref_connectivity_filter_used": bool(((reference_mask_policy or {}).get("component_filter") or {}).get("enabled", False)),
        }, float(vi_ref)

    def build_response(
        self,
        si_diag: np.ndarray,
        dat: int,
        stage_name: str,
        stage_cfg: dict,
        algo_cfg: dict | None = None,
        valid_mask: np.ndarray | None = None,
    ) -> tuple[np.ndarray, dict]:
        k_stage = float(stage_cfg.get("k", 1.0))
        mmin = float(stage_cfg.get("mmin", 0.8))
        mmax = float(stage_cfg.get("mmax", 1.2))
        si_arr = np.asarray(si_diag, dtype=np.float32)
        valid = np.isfinite(si_arr) if valid_mask is None else np.asarray(valid_mask, dtype=bool)
        out = np.ones_like(si_arr, dtype=np.float32)
        if np.any(valid):
            signal = (1.0 - si_arr[valid]).astype(np.float32, copy=False)
            vals, details = self.compute_response(signal=signal, k_stage=k_stage, dat=dat, stage_name=stage_name, mmin=mmin, mmax=mmax, mode="si", algo_cfg=algo_cfg)
            out[valid] = np.asarray(vals, dtype=np.float32)
        else:
            details = {"rule": "no_valid"}
        out = np.clip(out, mmin, mmax).astype(np.float32, copy=False)
        vals = si_arr[valid] if np.any(valid) else np.asarray([], dtype=np.float32)
        return out, {
            **details,
            "response_curve_name": str(details.get("rule") or "default"),
            "response_gain": float(details.get("gain", 1.0) or 1.0),
            "si_min": float(np.min(vals)) if vals.size else None,
            "si_max": float(np.max(vals)) if vals.size else None,
            "si_mean": float(np.mean(vals)) if vals.size else None,
        }

    def resolve_zone_boundaries(self, base_product: float, dat: int, stage_name: str, algo_cfg: dict | None = None, execution_zone_multipliers: dict | None = None) -> tuple[list[float], int, dict]:
        mult = dict(execution_zone_multipliers or {})
        low_max_ratio = float(mult.get("low_max", 0.93))
        normal_max_ratio = float(mult.get("normal_max", 1.07))
        low_max_ratio, normal_max_ratio, execution_policy = self.adjust_execution_zone_ratios(
            low_max_ratio=low_max_ratio,
            normal_max_ratio=normal_max_ratio,
            dat=dat,
            stage_name=stage_name,
            algo_cfg=algo_cfg,
        )
        zone_ratios, zone_count, plan = self.build_execution_plan(
            low_max_ratio=low_max_ratio,
            normal_max_ratio=normal_max_ratio,
            dat=dat,
            stage_name=stage_name,
            algo_cfg=algo_cfg,
        )
        zone_ratios = sorted(float(x) for x in zone_ratios)
        boundaries_abs = [float(base_product) * float(r) for r in zone_ratios]
        details = {
            **execution_policy,
            "zone_count": int(zone_count),
            "zone_ratio_thresholds": zone_ratios,
            "zone_boundaries": boundaries_abs,
            "plan": plan,
        }
        return boundaries_abs, int(zone_count), details

    def quantize_execution(
        self,
        rx_continuous: np.ndarray,
        valid_mask: np.ndarray,
        base_product: float,
        dat: int,
        stage_name: str,
        algo_cfg: dict | None = None,
        execution_zone_multipliers: dict | None = None,
        execution_rate_mode: str = "zone_mean",
        stage_cfg: dict | None = None,
    ) -> tuple[np.ndarray, np.ndarray, dict]:
        arr = np.asarray(rx_continuous, dtype=np.float32)
        valid = np.asarray(valid_mask, dtype=bool)
        boundaries, zone_count, policy = self.resolve_zone_boundaries(
            base_product=base_product,
            dat=dat,
            stage_name=stage_name,
            algo_cfg=algo_cfg,
            execution_zone_multipliers=execution_zone_multipliers,
        )
        zone_map = np.zeros_like(arr, dtype=np.uint8)
        if len(boundaries) >= 4 and zone_count >= 5:
            t1, t2, t3, t4 = boundaries[:4]
            zone_map[valid & (arr < t1)] = 1
            zone_map[valid & (arr >= t1) & (arr < t2)] = 2
            zone_map[valid & (arr >= t2) & (arr <= t3)] = 3
            zone_map[valid & (arr > t3) & (arr <= t4)] = 4
            zone_map[valid & (arr > t4)] = 5
        elif zone_count == 3:
            t1, t2 = boundaries[:2]
            zone_map[valid & (arr < t1)] = 1
            zone_map[valid & (arr >= t1) & (arr <= t2)] = 2
            zone_map[valid & (arr > t2)] = 3
        else:
            raise ValueError(
                f"zone_count={zone_count} 不受支持，当前仅支持 3 或 5 区间。"
                f" 请在 execution_policy 中将 zone_count 设为 3 或 5。"
            )
        quantized = np.zeros_like(arr, dtype=np.float32)
        mode = str(execution_rate_mode or "zone_mean").strip().lower()
        if mode == "fixed_template":
            stage_cfg = dict(stage_cfg or {})
            l_clip = float(stage_cfg.get("L", 0.8))
            u_clip = float(stage_cfg.get("U", 1.2))
            low_rate = float(base_product * l_clip)
            normal_rate = float(base_product)
            high_rate = float(base_product * u_clip)
            if zone_count >= 5:
                zmap = {
                    1: low_rate,
                    2: float((low_rate + normal_rate) * 0.5),
                    3: normal_rate,
                    4: float((normal_rate + high_rate) * 0.5),
                    5: high_rate,
                }
                for zid, rate in zmap.items():
                    quantized[zone_map == int(zid)] = np.float32(rate)
            else:
                quantized[zone_map == 1] = np.float32(low_rate)
                quantized[zone_map == 2] = np.float32(normal_rate)
                quantized[zone_map == 3] = np.float32(high_rate)
            exec_cfg, _exec_meta = _resolve_policy_with_segment((algo_cfg or {}).get("execution_policy"), dat=dat, stage_name=stage_name)
            mean_keep_enabled = bool(exec_cfg.get("mean_conservation_enabled", True))
            max_scale_shift = max(0.0, float(exec_cfg.get("mean_conservation_max_scale_shift", 0.25) or 0.25))
            mean_mode = str(exec_cfg.get("mean_conservation_mode", "strict") or "strict").strip().lower()
            mean_tolerance = max(1e-6, float(exec_cfg.get("mean_conservation_tolerance", 0.02) or 0.02))
            mean_max_iter = max(1, int(exec_cfg.get("mean_conservation_max_iter", 5) or 5))
            mean_meta = {"enabled": mean_keep_enabled, "applied": False}
            if mean_keep_enabled and np.any(valid):
                target_mean = float(np.mean(arr[valid]))
                current_mean = float(np.mean(quantized[valid]))
                if np.isfinite(target_mean) and np.isfinite(current_mean) and abs(current_mean) > 1e-6:
                    raw_scale = float(target_mean / current_mean)
                    scale = min(1.0 + max_scale_shift, max(1.0 - max_scale_shift, raw_scale))
                    lo = float(np.min(quantized[valid]))
                    hi = float(np.max(quantized[valid]))
                    quantized[valid] = np.clip(quantized[valid] * np.float32(scale), lo, hi).astype(np.float32, copy=False)
                    if mean_mode == "strict":
                        for _ in range(int(mean_max_iter)):
                            after = float(np.mean(quantized[valid]))
                            residual = float(target_mean - after)
                            if abs(residual) <= mean_tolerance:
                                break
                            if residual > 0:
                                grow_cap = float(np.mean(np.maximum(0.0, hi - quantized[valid])))
                                if grow_cap <= 1e-8:
                                    break
                                delta = min(residual, grow_cap)
                                quantized[valid] = np.minimum(np.float32(hi), quantized[valid] + np.float32(delta)).astype(np.float32, copy=False)
                            else:
                                shrink_cap = float(np.mean(np.maximum(0.0, quantized[valid] - lo)))
                                if shrink_cap <= 1e-8:
                                    break
                                delta = min(abs(residual), shrink_cap)
                                quantized[valid] = np.maximum(np.float32(lo), quantized[valid] - np.float32(delta)).astype(np.float32, copy=False)
                    after_mean = float(np.mean(quantized[valid]))
                    mean_meta = {
                        "enabled": True,
                        "applied": True,
                        "target_mean": float(target_mean),
                        "before_mean": float(current_mean),
                        "after_mean": float(after_mean),
                        "raw_scale": float(raw_scale),
                        "scale_used": float(scale),
                        "max_scale_shift": float(max_scale_shift),
                        "mode": mean_mode,
                        "tolerance": float(mean_tolerance),
                        "max_iter": int(mean_max_iter),
                    }
            policy["mean_conservation"] = mean_meta
        else:
            for zid in range(1, int(zone_count) + 1):
                zmask = zone_map == int(zid)
                if np.any(zmask):
                    quantized[zmask] = np.float32(np.mean(arr[zmask]))
        quantized[~valid] = np.float32(-9999.0)
        zone_pixel_counts = {str(zid): int(np.count_nonzero(zone_map == zid)) for zid in range(1, int(zone_count) + 1)}
        zone_mean_rates = {
            str(zid): (float(np.mean(quantized[zone_map == zid])) if np.any(zone_map == zid) else None)
            for zid in range(1, int(zone_count) + 1)
        }
        zone_labels = {str(zid): f"zone_{zid}" for zid in range(1, int(zone_count) + 1)}
        return quantized, zone_map, {
            **policy,
            "execution_rate_mode": mode,
            "zone_pixel_counts": zone_pixel_counts,
            "zone_mean_rates": zone_mean_rates,
            "zone_labels": zone_labels,
        }


class RiceStrategy(CropStrategy):
    name = "rice"

    def build_index_policy(self, dat: int, stage_name: str, algo_cfg: dict | None = None) -> CropIndexPolicy:
        base = super().build_index_policy(dat=dat, stage_name=stage_name, algo_cfg=algo_cfg)
        primary = str(base.primary_index or "ndre_with_ndvi_guard")
        if primary == "ndre":
            primary = "ndre_with_ndvi_guard"
        return CropIndexPolicy(
            primary_index=primary,
            ndvi_weight=min(0.2, max(0.0, float(base.ndvi_weight or 0.08))),
            ndvi_guard_min=max(0.0, float(base.ndvi_guard_min or 0.16)),
            notes=str(base.notes or "rice_ndre_primary_ndvi_guard"),
            segment=dict(base.segment or {}),
            score_fusion=dict(base.score_fusion or {}),
        )

    def adjust_valid_thresholds(self, ndvi_min: float, ndre_min: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[float, float, dict]:
        policy, meta = _resolve_policy_with_segment((algo_cfg or {}).get("valid_pixel_policy"), dat=dat, stage_name=stage_name)
        relax = float(policy.get("ndvi_relax_factor", 1.0) or 1.0)
        floor = float(policy.get("ndvi_floor", 0.12) or 0.12)
        ndvi_adj = max(floor, float(ndvi_min) * relax)
        return float(ndvi_adj), float(ndre_min), {"rule": "rice_stage_valid_threshold", **meta}

    def adjust_execution_zone_ratios(self, low_max_ratio: float, normal_max_ratio: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[float, float, dict]:
        policy, meta = _resolve_policy_with_segment((algo_cfg or {}).get("execution_policy"), dat=dat, stage_name=stage_name)
        low_bias = float(policy.get("low_max_bias", 0.01) or 0.01)
        normal_bias = float(policy.get("normal_max_bias", -0.01) or -0.01)
        low_floor = float(policy.get("low_floor", 0.85) or 0.85)
        normal_ceil = float(policy.get("normal_ceil", 1.15) or 1.15)
        low_adj = max(low_floor, float(low_max_ratio) + low_bias)
        normal_adj = min(normal_ceil, float(normal_max_ratio) + normal_bias)
        if normal_adj <= low_adj:
            normal_adj = low_adj + 0.05
        return low_adj, normal_adj, {"rule": "rice_tighter_execution", **meta}

    def build_execution_plan(self, low_max_ratio: float, normal_max_ratio: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[list[float], int, dict]:
        policy, meta = _resolve_policy_with_segment((algo_cfg or {}).get("execution_policy"), dat=dat, stage_name=stage_name)
        ratios = [float(low_max_ratio), float(normal_max_ratio)]
        zone_count = int(policy.get("zone_count", 3) or 3)
        return ratios, min(5, max(3, zone_count)), {"rule": "rice_zone_plan", "ratios": ratios, **meta}

    def refine_valid_mask(self, valid_mask: np.ndarray, ndvi: np.ndarray, ndre: np.ndarray, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[np.ndarray, dict]:
        policy, meta = _resolve_policy_with_segment((algo_cfg or {}).get("valid_pixel_policy"), dat=dat, stage_name=stage_name)
        water_ndvi_max = float(policy.get("water_ndvi_max", 0.18) or 0.18)
        water_ndre_max = float(policy.get("water_ndre_max", 0.08) or 0.08)
        min_pixels = int(policy.get("connected_min_pixels", 0) or 0)
        remove_border = bool(policy.get("remove_border_touching", False))
        mask = np.asarray(valid_mask, dtype=bool)
        water_like = (np.asarray(ndvi, dtype=np.float32) < water_ndvi_max) & (np.asarray(ndre, dtype=np.float32) < water_ndre_max)
        if np.any(water_like & mask):
            mask = mask & (~water_like)
        mask, comp_details = _component_filter_mask(mask, min_pixels=min_pixels, remove_border_touching=remove_border)
        return mask, {
            "rule": "rice_water_filter",
            **meta,
            "water_ndvi_max": water_ndvi_max,
            "water_ndre_max": water_ndre_max,
            "component_filter": comp_details,
            "removed_pixels": int(np.count_nonzero(np.asarray(valid_mask, dtype=bool) & (~mask))),
        }

    def adjust_reference_window(self, p_low_pct: float, p_high_pct: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[float, float, dict]:
        ref, meta = _resolve_policy_with_segment((algo_cfg or {}).get("reference_policy"), dat=dat, stage_name=stage_name)
        low = float(ref.get("p_low", max(86.0, float(p_low_pct) - 2.0)) or max(86.0, float(p_low_pct) - 2.0))
        high = float(ref.get("p_high", min(97.0, float(p_high_pct) - 1.0)) or min(97.0, float(p_high_pct) - 1.0))
        high = max(low + 1.0, high)
        return low, high, {"rule": "rice_ref_high_uniform", **meta}

    def refine_reference_mask(
        self,
        valid_primary: np.ndarray,
        base_ref_mask: np.ndarray,
        dat: int,
        stage_name: str,
        algo_cfg: dict | None = None,
        valid_mask_2d: np.ndarray | None = None,
    ) -> tuple[np.ndarray, dict]:
        ref_cfg, meta = _resolve_policy_with_segment((algo_cfg or {}).get("reference_policy"), dat=dat, stage_name=stage_name)
        min_pixels = int(ref_cfg.get("connected_min_pixels", 0) or 0)
        remove_border = bool(ref_cfg.get("remove_border_touching", False))
        min_ref_pixels = max(1, int(ref_cfg.get("min_ref_pixels", 24) or 24))
        edge_buffer_pixels = max(0, int(ref_cfg.get("edge_buffer_pixels", 0) or 0))
        bright_cap_percentile = float(ref_cfg.get("bright_cap_percentile", 99.5) or 99.5)
        vals = np.asarray(valid_primary, dtype=np.float32)
        base = np.asarray(base_ref_mask, dtype=bool)
        if not np.any(base):
            return base, {"rule": "rice_ref_no_base"}
        ref_vals = vals[base]
        median_v = float(np.median(ref_vals))
        refined = base & (vals >= median_v)
        if np.any(refined):
            cap = float(np.percentile(vals[refined], min(99.9, max(80.0, bright_cap_percentile))))
            refined = refined & (vals <= cap)
        if np.count_nonzero(refined) < min_ref_pixels:
            refined = base
        comp_details = {"enabled": False, "applied": False}
        edge_removed = 0
        if valid_mask_2d is not None and refined.size == int(np.count_nonzero(valid_mask_2d)):
            ref2d = np.zeros_like(np.asarray(valid_mask_2d, dtype=bool), dtype=bool)
            ref2d[np.asarray(valid_mask_2d, dtype=bool)] = refined
            if edge_buffer_pixels > 0:
                h, w = ref2d.shape
                edge_mask = np.zeros_like(ref2d, dtype=bool)
                b = int(min(edge_buffer_pixels, max(1, min(h, w) // 2)))
                edge_mask[:b, :] = True
                edge_mask[-b:, :] = True
                edge_mask[:, :b] = True
                edge_mask[:, -b:] = True
                edge_removed = int(np.count_nonzero(ref2d & edge_mask))
                ref2d = ref2d & (~edge_mask)
            ref2d_f, comp_details = _component_filter_mask(ref2d, min_pixels=min_pixels, remove_border_touching=remove_border)
            refined2 = ref2d_f[np.asarray(valid_mask_2d, dtype=bool)]
            if np.any(refined2):
                refined = refined2
        return refined, {
            "rule": "rice_ref_upper_half",
            "median": median_v,
            "bright_cap_percentile": float(bright_cap_percentile),
            "edge_buffer_pixels": int(edge_buffer_pixels),
            "edge_removed_pixels": int(edge_removed),
            "min_ref_pixels": int(min_ref_pixels),
            "component_filter": comp_details,
            **meta,
        }

    def compute_response(
        self,
        signal: np.ndarray,
        k_stage: float,
        dat: int,
        stage_name: str,
        mmin: float,
        mmax: float,
        mode: str,
        algo_cfg: dict | None = None,
    ) -> tuple[np.ndarray, dict]:
        dat_safe = max(0, int(dat))
        policy, meta = _resolve_policy_with_segment((algo_cfg or {}).get("response_policy"), dat=dat, stage_name=stage_name)
        gain_curve = list(policy.get("curve") or [])
        curve_gain, curve_meta = _resolve_stage_gain_from_curve(gain_curve, dat_safe)
        early_gain = float(policy.get("early_gain", 1.08) or 1.08)
        late_gain = float(policy.get("late_gain", 0.72) or 0.72)
        normal_gain = float(policy.get("normal_gain", 1.0) or 1.0)
        if curve_gain is not None:
            gain = float(curve_gain)
            rule = "rice_curve_gain"
        else:
            transition_days = float(policy.get("transition_days", 3.0) or 3.0)
            if dat_safe < 35 + transition_days:
                gain = _blend_gain(early_gain, normal_gain, dat_safe, center=35.0, transition_days=transition_days)
            elif dat_safe < 70 - transition_days:
                gain = normal_gain
            else:
                gain = _blend_gain(normal_gain, late_gain, dat_safe, center=70.0, transition_days=transition_days)
            rule = "rice_smooth_piecewise_gain"
        s = np.asarray(signal, dtype=np.float32)
        vals = (1.0 + (float(k_stage) * gain) * s).astype(np.float32, copy=False)
        vals = np.clip(vals, float(mmin), float(mmax)).astype(np.float32, copy=False)
        details = {"rule": rule, "gain": float(gain), "mode": str(mode or "si"), **meta}
        details.update(curve_meta)
        return vals, details


class WheatStrategy(CropStrategy):
    name = "wheat"

    def build_index_policy(self, dat: int, stage_name: str, algo_cfg: dict | None = None) -> CropIndexPolicy:
        dat_safe = max(0, int(dat))
        base = super().build_index_policy(dat=dat_safe, stage_name=stage_name, algo_cfg=algo_cfg)
        stage_key = str(stage_name or "").strip().lower()
        primary = str(base.primary_index or "ndre")
        weight = float(base.ndvi_weight or 0.12)
        if stage_key in {"jointing", "booting_heading"} and dat_safe >= 35:
            primary = "ndre"
            weight = min(weight, 0.12)
        if dat_safe < 35 and primary == "ndre":
            primary = "ndre_blend_ndvi"
        return CropIndexPolicy(
            primary_index=primary,
            ndvi_weight=min(0.8, max(0.0, weight)),
            ndvi_guard_min=max(0.0, float(base.ndvi_guard_min or 0.0)),
            notes=str(base.notes or "wheat_stage_weighted_index"),
            segment=dict(base.segment or {}),
            score_fusion=dict(base.score_fusion or {}),
        )

    def adjust_valid_thresholds(self, ndvi_min: float, ndre_min: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[float, float, dict]:
        policy, meta = _resolve_policy_with_segment((algo_cfg or {}).get("valid_pixel_policy"), dat=dat, stage_name=stage_name)
        relax = float(policy.get("ndvi_relax_factor", 1.0) or 1.0)
        floor = float(policy.get("ndvi_floor", 0.12) or 0.12)
        ndvi_adj = max(floor, float(ndvi_min) * relax)
        return float(ndvi_adj), float(ndre_min), {"rule": "wheat_stage_valid_threshold", **meta}

    def adjust_execution_zone_ratios(self, low_max_ratio: float, normal_max_ratio: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[float, float, dict]:
        policy, meta = _resolve_policy_with_segment((algo_cfg or {}).get("execution_policy"), dat=dat, stage_name=stage_name)
        low_bias = float(policy.get("low_max_bias", -0.01) or -0.01)
        normal_bias = float(policy.get("normal_max_bias", 0.02) or 0.02)
        low_floor = float(policy.get("low_floor", 0.80) or 0.80)
        normal_ceil = float(policy.get("normal_ceil", 1.20) or 1.20)
        low_adj = max(low_floor, float(low_max_ratio) + low_bias)
        normal_adj = min(normal_ceil, float(normal_max_ratio) + normal_bias)
        if normal_adj <= low_adj:
            normal_adj = low_adj + 0.07
        return low_adj, normal_adj, {"rule": "wheat_elastic_execution", **meta}

    def build_execution_plan(self, low_max_ratio: float, normal_max_ratio: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[list[float], int, dict]:
        exec_cfg, meta = _resolve_policy_with_segment((algo_cfg or {}).get("execution_policy"), dat=dat, stage_name=stage_name)
        zone_count = int(exec_cfg.get("zone_count", 3) or 3)
        if zone_count >= 5:
            r1 = float(exec_cfg.get("zone1_max", max(0.82, float(low_max_ratio) - 0.04)) or max(0.82, float(low_max_ratio) - 0.04))
            r2 = float(exec_cfg.get("zone2_max", float(low_max_ratio)) or float(low_max_ratio))
            r3 = float(exec_cfg.get("zone3_max", float(normal_max_ratio)) or float(normal_max_ratio))
            r4 = float(exec_cfg.get("zone4_max", min(1.24, float(normal_max_ratio) + 0.05)) or min(1.24, float(normal_max_ratio) + 0.05))
            ratios = sorted([r1, r2, r3, r4])
            return ratios, 5, {"rule": "wheat_zone_plan_5", "ratios": ratios, **meta}
        ratios = [float(low_max_ratio), float(normal_max_ratio)]
        return ratios, 3, {"rule": "wheat_zone_plan_3", "ratios": ratios, **meta}

    def refine_valid_mask(self, valid_mask: np.ndarray, ndvi: np.ndarray, ndre: np.ndarray, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[np.ndarray, dict]:
        policy, meta = _resolve_policy_with_segment((algo_cfg or {}).get("valid_pixel_policy"), dat=dat, stage_name=stage_name)
        sparse_ndvi = float(policy.get("sparse_ndvi_max", 0.16) or 0.16)
        sparse_ndre = float(policy.get("sparse_ndre_max", 0.05) or 0.05)
        min_pixels = int(policy.get("connected_min_pixels", 0) or 0)
        remove_border = bool(policy.get("remove_border_touching", False))
        mask = np.asarray(valid_mask, dtype=bool)
        sparse = (np.asarray(ndvi, dtype=np.float32) < sparse_ndvi) & (np.asarray(ndre, dtype=np.float32) < sparse_ndre)
        if np.any(sparse & mask):
            mask = mask & (~sparse)
        mask, comp_details = _component_filter_mask(mask, min_pixels=min_pixels, remove_border_touching=remove_border)
        return mask, {
            "rule": "wheat_sparse_filter",
            **meta,
            "sparse_ndvi_max": sparse_ndvi,
            "sparse_ndre_max": sparse_ndre,
            "component_filter": comp_details,
            "removed_pixels": int(np.count_nonzero(np.asarray(valid_mask, dtype=bool) & (~mask))),
        }

    def adjust_reference_window(self, p_low_pct: float, p_high_pct: float, dat: int, stage_name: str, algo_cfg: dict | None = None) -> tuple[float, float, dict]:
        ref_cfg, meta = _resolve_policy_with_segment((algo_cfg or {}).get("reference_policy"), dat=dat, stage_name=stage_name)
        low = float(ref_cfg.get("p_low", ref_cfg.get("mid_low", p_low_pct)) or p_low_pct)
        high = float(ref_cfg.get("p_high", ref_cfg.get("mid_high", p_high_pct)) or p_high_pct)
        high = max(low + 1.0, high)
        return low, high, {"rule": "wheat_stage_reference_window", **meta}

    def refine_reference_mask(
        self,
        valid_primary: np.ndarray,
        base_ref_mask: np.ndarray,
        dat: int,
        stage_name: str,
        algo_cfg: dict | None = None,
        valid_mask_2d: np.ndarray | None = None,
    ) -> tuple[np.ndarray, dict]:
        ref_cfg, meta = _resolve_policy_with_segment((algo_cfg or {}).get("reference_policy"), dat=dat, stage_name=stage_name)
        min_pixels = int(ref_cfg.get("connected_min_pixels", 0) or 0)
        remove_border = bool(ref_cfg.get("remove_border_touching", False))
        min_ref_pixels = max(1, int(ref_cfg.get("min_ref_pixels", 24) or 24))
        vals = np.asarray(valid_primary, dtype=np.float32)
        base = np.asarray(base_ref_mask, dtype=bool)
        if not np.any(base):
            return base, {"rule": "wheat_ref_no_base"}
        ref_vals = vals[base]
        mu = float(np.mean(ref_vals))
        sigma = float(np.std(ref_vals))
        if sigma < 1e-6:
            return base, {"rule": "wheat_ref_low_variance", "mean": mu, "std": sigma}
        z_limit = float(ref_cfg.get("zscore_limit", 2.5) or 2.5)
        z = np.abs((vals - mu) / sigma)
        refined = base & (z <= z_limit)
        texture_meta = {"enabled": False, "applied": False}
        texture_percentile = float(ref_cfg.get("texture_var_percentile", 80.0) or 80.0)
        texture_window = max(3, int(ref_cfg.get("texture_window", 5) or 5))
        if texture_window % 2 == 0:
            texture_window += 1
        if ndi is not None and valid_mask_2d is not None and refined.size == int(np.count_nonzero(valid_mask_2d)):
            vals2d = np.zeros_like(np.asarray(valid_mask_2d, dtype=bool), dtype=np.float32)
            vals2d[np.asarray(valid_mask_2d, dtype=bool)] = vals
            local_mean = ndi.uniform_filter(vals2d, size=texture_window)
            local_sq_mean = ndi.uniform_filter(vals2d * vals2d, size=texture_window)
            local_var = np.clip(local_sq_mean - local_mean * local_mean, 0.0, None)
            texture_limit = float(np.percentile(local_var[np.asarray(valid_mask_2d, dtype=bool)], min(99.0, max(50.0, texture_percentile))))
            ref2d_tex = np.zeros_like(np.asarray(valid_mask_2d, dtype=bool), dtype=bool)
            ref2d_tex[np.asarray(valid_mask_2d, dtype=bool)] = refined
            before = int(np.count_nonzero(ref2d_tex))
            ref2d_tex &= local_var <= texture_limit
            after = int(np.count_nonzero(ref2d_tex))
            if after >= min_ref_pixels:
                refined = ref2d_tex[np.asarray(valid_mask_2d, dtype=bool)]
            texture_meta = {
                "enabled": True,
                "applied": True,
                "texture_window": int(texture_window),
                "texture_var_percentile": float(texture_percentile),
                "texture_limit": float(texture_limit),
                "removed_pixels": int(max(0, before - after)),
            }
        if np.count_nonzero(refined) < min_ref_pixels:
            refined = base
        comp_details = {"enabled": False, "applied": False}
        if valid_mask_2d is not None and refined.size == int(np.count_nonzero(valid_mask_2d)):
            ref2d = np.zeros_like(np.asarray(valid_mask_2d, dtype=bool), dtype=bool)
            ref2d[np.asarray(valid_mask_2d, dtype=bool)] = refined
            ref2d_f, comp_details = _component_filter_mask(ref2d, min_pixels=min_pixels, remove_border_touching=remove_border)
            refined2 = ref2d_f[np.asarray(valid_mask_2d, dtype=bool)]
            if np.any(refined2):
                refined = refined2
        return refined, {
            "rule": "wheat_ref_zscore_guard",
            "mean": mu,
            "std": sigma,
            "zscore_limit": z_limit,
            "min_ref_pixels": int(min_ref_pixels),
            "texture_filter": texture_meta,
            "component_filter": comp_details,
            **meta,
        }

    def compute_response(
        self,
        signal: np.ndarray,
        k_stage: float,
        dat: int,
        stage_name: str,
        mmin: float,
        mmax: float,
        mode: str,
        algo_cfg: dict | None = None,
    ) -> tuple[np.ndarray, dict]:
        dat_safe = max(0, int(dat))
        policy, meta = _resolve_policy_with_segment((algo_cfg or {}).get("response_policy"), dat=dat, stage_name=stage_name)
        gain_curve = list(policy.get("curve") or [])
        curve_gain, curve_meta = _resolve_stage_gain_from_curve(gain_curve, dat_safe)
        early_gain = float(policy.get("early_gain", 0.78) or 0.78)
        peak_gain = float(policy.get("peak_gain", 1.12) or 1.12)
        late_gain = float(policy.get("late_gain", 0.68) or 0.68)
        if curve_gain is not None:
            gain = float(curve_gain)
            rule = "wheat_curve_gain"
        else:
            transition_days = float(policy.get("transition_days", 3.0) or 3.0)
            if dat_safe < 35 + transition_days:
                gain = _blend_gain(early_gain, peak_gain, dat_safe, center=35.0, transition_days=transition_days)
            elif dat_safe < 70 - transition_days:
                gain = peak_gain
            else:
                gain = _blend_gain(peak_gain, late_gain, dat_safe, center=70.0, transition_days=transition_days)
            rule = "wheat_smooth_piecewise_gain"
        s = np.asarray(signal, dtype=np.float32)
        vals = (1.0 + (float(k_stage) * gain) * s).astype(np.float32, copy=False)
        vals = np.clip(vals, float(mmin), float(mmax)).astype(np.float32, copy=False)
        details = {"rule": rule, "gain": float(gain), "mode": str(mode or "si"), **meta}
        details.update(curve_meta)
        return vals, details


def get_crop_strategy(crop_type: str | None) -> CropStrategy:
    key = normalize_crop_type(crop_type)
    if key == "wheat":
        return WheatStrategy()
    return RiceStrategy()


def resolve_crop_runtime_context(
    *,
    dat: int,
    crop_type: str,
    agronomy_snapshot: dict | None = None,
) -> dict:
    """Build a normalized crop context for processing orchestration.

    This keeps crop-specific config parsing in one place (`crops.py`) while
    `processing.py` stays focused on the shared numerical flow.
    """
    dat_safe = max(0, int(dat))
    snap = dict(
        agronomy_snapshot
        or get_agronomy_config_snapshot(dat_safe, crop_type=normalize_crop_type(crop_type))
    )
    crop_schema = dict(snap.get("crop_schema") or {})
    crop_key = str(
        crop_schema.get("crop_type") or snap.get("crop_type") or crop_type or "rice"
    ).strip().lower() or "rice"
    stage_name = str(
        crop_schema.get("stage_name") or snap.get("stage_name") or ""
    ).strip().lower()

    crop_algo_cfg = dict(crop_schema.get("algo") or {})
    crop_algo_cfg.update(dict(snap.get("crop_algo") or {}))

    stage_cfg = dict(crop_schema.get("stage_config") or {})
    stage_cfg.update(dict(snap.get("stage_params") or {}))

    thresholds = dict(crop_schema.get("thresholds") or {})
    thresholds.update(dict(snap.get("thresholds") or {}))

    return {
        "agronomy_snapshot": snap,
        "crop_schema": crop_schema,
        "crop_key": crop_key,
        "stage_name": stage_name,
        "crop_algo_cfg": crop_algo_cfg,
        "stage_cfg": stage_cfg,
        "thresholds": thresholds,
        "valid_thresholds": dict(thresholds.get("valid_pixel_thresholds") or {}),
        "ref_percentiles": dict(thresholds.get("ndre_reference_percentiles") or {}),
        "zone_multipliers": dict(thresholds.get("execution_zone_multipliers") or {}),
        "allow_quant": bool(stage_cfg.get("allow_quant", True)),
    }


def resolve_stage_weak_enhance(
    k_stage: float,
    thresholds: dict,
    month_hint: int | None,
) -> tuple[float, dict]:
    cfg = dict((thresholds or {}).get("stage_weak_enhance") or {})
    enabled = bool(cfg.get("enabled", False))
    details = {
        "enabled": enabled,
        "month_hint": int(month_hint) if month_hint is not None else None,
        "k_multiplier": 1.0,
        "k_stage_base": float(k_stage),
        "k_stage_used": float(k_stage),
    }
    if not enabled or month_hint is None:
        return float(k_stage), details

    month = int(month_hint)
    if month < 1 or month > 12:
        return float(k_stage), details
    multipliers = dict(cfg.get("k_month_multipliers") or {})
    multiplier = float(multipliers.get(str(month), 1.0) or 1.0)
    k_used = float(k_stage) * multiplier
    details.update({
        "k_multiplier": float(multiplier),
        "k_stage_used": float(k_used),
    })
    return float(k_used), details


def resolve_spatial_adaptive_controls(
    thresholds: dict,
    gsd_m: float | None,
    smooth_size: int,
) -> tuple[dict, int]:
    cfg = dict((thresholds or {}).get("spatial_adaptive") or {})
    enabled = bool(cfg.get("enabled", True))
    controls = {
        "enabled": enabled,
        "gsd_m": float(gsd_m) if gsd_m is not None else None,
        "apply_erosion": False,
        "erosion_iterations": 0,
        "gaussian_sigma": None,
        "strategy": "disabled_or_unknown",
    }
    kernel_size = max(1, int(smooth_size))
    if (kernel_size % 2) == 0:
        kernel_size += 1

    if not enabled or gsd_m is None or (not np.isfinite(float(gsd_m))):
        return controls, kernel_size

    gsd = float(abs(gsd_m))
    sat_gate = float(cfg.get("satellite_gsd_threshold_m", 5.0) or 5.0)
    sat_sigma = float(cfg.get("satellite_sigma", 0.5) or 0.5)
    uav_sigma = float(cfg.get("uav_sigma", 1.5) or 1.5)
    erosion_iter_uav = max(0, int(cfg.get("uav_erosion_iterations", 1) or 1))

    if gsd > sat_gate:
        controls.update({
            "apply_erosion": False,
            "erosion_iterations": 0,
            "gaussian_sigma": sat_sigma,
            "strategy": "satellite_profile",
        })
    else:
        controls.update({
            "apply_erosion": bool(erosion_iter_uav > 0),
            "erosion_iterations": int(erosion_iter_uav),
            "gaussian_sigma": uav_sigma,
            "strategy": "uav_profile",
        })
    return controls, kernel_size


