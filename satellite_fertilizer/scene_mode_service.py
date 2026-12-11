from __future__ import annotations

from datetime import datetime
from typing import Any


def derive_confidence(
    *,
    quantitative_score: float | None,
    execution_state: str | None,
    field_cloud_mask: dict | None,
    aoi_coverage_ratio: float | int | None,
    reasons: list[str] | None,
) -> tuple[str, float]:
    score = float(quantitative_score or 0.0)
    reasons_set = {str(x) for x in (reasons or [])}
    if 'dat_stage_disallow_quantitative' in reasons_set:
        return 'low', score

    cloud_mask = dict(field_cloud_mask or {})
    mask_ratio = float(cloud_mask.get('masked_ratio') or 0.0) if cloud_mask.get('enabled') else 0.0
    coverage = float(aoi_coverage_ratio) if aoi_coverage_ratio is not None else 1.0

    # Conservative penalty model: coverage and cloud quality strongly affect confidence.
    adjusted = score
    adjusted -= min(25.0, max(0.0, mask_ratio * 100.0 - 8.0) * 0.6)
    adjusted -= min(20.0, max(0.0, (0.85 - coverage) * 100.0) * 0.45)
    if str(execution_state or '').strip().lower() == 'qualitative_reference':
        adjusted = min(adjusted, 45.0)
    adjusted = max(0.0, min(100.0, adjusted))

    if adjusted >= 80.0:
        return 'high', adjusted
    if adjusted >= 60.0:
        return 'medium', adjusted
    return 'low', adjusted


def choose_rx_mode_from_scene(
    scene_info: dict,
    *,
    date_end: str,
    target_fertilization_date: str | None,
    max_scene_age_days: int,
    qualitative_cloud_threshold: float,
) -> tuple[str, dict]:
    """Decide quantitative vs qualitative mode from scene metadata and scorer outputs."""
    scene = dict(scene_info or {})
    scorer_state = str(scene.get('execution_state') or '').strip().lower()
    if scorer_state in ('quantitative_ready', 'quantitative_low_confidence', 'qualitative_reference'):
        requested_mode = 'quantitative'
        final_mode = 'qualitative' if scorer_state == 'qualitative_reference' else 'quantitative'
        reasons = list(scene.get('decision_reasons') or [])
        score = float(scene.get('quantitative_score') or 0.0)
        confidence, score_adjusted = derive_confidence(
            quantitative_score=score,
            execution_state=scorer_state,
            field_cloud_mask=scene.get('field_cloud_mask') or {},
            aoi_coverage_ratio=scene.get('aoi_coverage_ratio'),
            reasons=reasons,
        )
        decision = {
            'requested_mode': requested_mode,
            'final_mode': final_mode,
            'execution_state': scorer_state,
            'reason_source': 'scene_candidate_scorer',
            'reasons': reasons,
            'quantitative_score': score,
            'quantitative_score_adjusted': round(float(score_adjusted), 2),
            'confidence': confidence,
            'scene_age_days': scene.get('scene_age_days'),
            'scene_cloud_cover': scene.get('cloud_cover'),
            'field_cloud_mask': scene.get('field_cloud_mask') or {},
            'aoi_coverage_ratio': scene.get('aoi_coverage_ratio'),
            'quality_metrics': {
                'cloud_ratio': (scene.get('field_cloud_mask') or {}).get('cloud_ratio'),
                'shadow_ratio': (scene.get('field_cloud_mask') or {}).get('shadow_ratio'),
                'cirrus_ratio': (scene.get('field_cloud_mask') or {}).get('cirrus_ratio'),
                'snow_ratio': (scene.get('field_cloud_mask') or {}).get('snow_ratio'),
                'masked_ratio': (scene.get('field_cloud_mask') or {}).get('masked_ratio'),
                'quality_valid_ratio': (scene.get('field_cloud_mask') or {}).get('quality_valid_ratio'),
                'scene_cloud_cover': scene.get('cloud_cover'),
            },
            'degrade_to_qualitative': bool(final_mode == 'qualitative' and requested_mode != 'qualitative'),
            'degrade_trigger': (
                'cloud_cover_exceeded'
                if ('cloud_cover_exceeded' in reasons or 'field_cloud_mask_too_high' in reasons)
                else (str(reasons[0]) if reasons else None)
            ),
            'mode': final_mode,
        }
        return final_mode, decision

    target_text = str(target_fertilization_date or date_end or '').strip()
    if not target_text:
        target_text = datetime.now().strftime('%Y-%m-%d')

    try:
        target_dt = datetime.strptime(target_text, '%Y-%m-%d')
    except Exception:
        target_dt = datetime.strptime(str(date_end), '%Y-%m-%d')

    shoot_text = str((scene_info or {}).get('shoot_date') or '').strip()
    shot_dt = None
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            shot_dt = datetime.strptime(shoot_text, fmt)
            break
        except Exception:
            continue

    cloud_cover = float((scene_info or {}).get('cloud_cover', 0.0) or 0.0)
    age_days = None if shot_dt is None else abs((target_dt.date() - shot_dt.date()).days)

    reasons: list[str] = []
    if age_days is not None and age_days > max(0, int(max_scene_age_days)):
        reasons.append('scene_age_exceeded')
    if cloud_cover > float(qualitative_cloud_threshold):
        reasons.append('cloud_cover_exceeded')

    requested_mode = 'quantitative'
    final_mode = 'qualitative' if reasons else requested_mode
    confidence, score_adjusted = derive_confidence(
        quantitative_score=100.0 if not reasons else 55.0,
        execution_state=('qualitative_reference' if final_mode == 'qualitative' else 'quantitative_low_confidence'),
        field_cloud_mask=None,
        aoi_coverage_ratio=None,
        reasons=reasons,
    )
    return final_mode, {
        'requested_mode': requested_mode,
        'final_mode': final_mode,
        'reason_source': 'scene_policy',
        'reasons': reasons,
        'quantitative_score': round(float(score_adjusted), 2),
        'confidence': confidence,
        'mode': final_mode,
        'target_fertilization_date': target_dt.strftime('%Y-%m-%d'),
        'scene_shoot_date': shoot_text,
        'scene_age_days': age_days,
        'scene_cloud_cover': round(cloud_cover, 2),
        'max_scene_age_days': int(max_scene_age_days),
        'qualitative_cloud_threshold': float(qualitative_cloud_threshold),
        'degrade_to_qualitative': bool(final_mode == 'qualitative' and requested_mode != 'qualitative'),
        'degrade_trigger': ('cloud_cover_exceeded' if 'cloud_cover_exceeded' in reasons else (str(reasons[0]) if reasons else None)),
        'quality_metrics': {
            'cloud_ratio': None,
            'shadow_ratio': None,
            'cirrus_ratio': None,
            'snow_ratio': None,
            'masked_ratio': None,
            'quality_valid_ratio': None,
            'scene_cloud_cover': round(cloud_cover, 2),
        },
        'decision_trace': {
            'allow_quant_by_stage': None,
            'allow_quant_by_quality': bool(final_mode != 'qualitative'),
            'final_allow_quant': bool(final_mode != 'qualitative'),
            'degrade_to_qualitative': bool(final_mode == 'qualitative' and requested_mode != 'qualitative'),
            'degrade_trigger': ('cloud_cover_exceeded' if 'cloud_cover_exceeded' in reasons else (str(reasons[0]) if reasons else None)),
            'reasons': list(reasons),
        },
    }


def merge_mode_decisions(scene_decision: dict | None, engine_decision: dict | None) -> dict:
    scene_decision = dict(scene_decision or {})
    engine_decision = dict(engine_decision or {})
    requested_mode = str(scene_decision.get('requested_mode') or engine_decision.get('requested_mode') or 'quantitative')
    final_mode = str(engine_decision.get('final_mode') or scene_decision.get('final_mode') or requested_mode)
    merged_reasons = sorted(
        {
            *list(scene_decision.get('reasons') or []),
            *list(engine_decision.get('reasons') or []),
        }
    )
    reason_source = str(engine_decision.get('reason_source') or '').strip() or 'scene_policy'
    if scene_decision and engine_decision:
        reason_source = 'scene_policy+engine'

    merged = {
        'requested_mode': requested_mode,
        'final_mode': final_mode,
        'reason_source': reason_source,
        'reasons': merged_reasons,
        'execution_state': scene_decision.get('execution_state') or ('qualitative_reference' if final_mode == 'qualitative' else 'quantitative_ready'),
        'quantitative_score': scene_decision.get('quantitative_score'),
        'mode': final_mode,
    }
    for key in (
        'target_fertilization_date',
        'scene_shoot_date',
        'scene_age_days',
        'scene_cloud_cover',
        'max_scene_age_days',
        'qualitative_cloud_threshold',
        'field_cloud_mask',
        'aoi_coverage_ratio',
        'degrade_to_qualitative',
        'degrade_trigger',
        'quality_metrics',
    ):
        if key in scene_decision:
            merged[key] = scene_decision[key]

    conf, adjusted = derive_confidence(
        quantitative_score=merged.get('quantitative_score'),
        execution_state=merged.get('execution_state'),
        field_cloud_mask=merged.get('field_cloud_mask') if isinstance(merged.get('field_cloud_mask'), dict) else None,
        aoi_coverage_ratio=merged.get('aoi_coverage_ratio'),
        reasons=list(merged.get('reasons') or []),
    )
    merged['confidence'] = (
        str(scene_decision.get('confidence') or '').strip().lower()
        or str(engine_decision.get('confidence') or '').strip().lower()
        or conf
    )
    merged['quantitative_score_adjusted'] = round(float(adjusted), 2)

    scene_trace = dict(scene_decision.get('decision_trace') or {}) if isinstance(scene_decision.get('decision_trace'), dict) else {}
    engine_trace = dict(engine_decision.get('decision_trace') or {}) if isinstance(engine_decision.get('decision_trace'), dict) else {}
    merged['decision_trace'] = {
        'allow_quant_by_stage': engine_trace.get('allow_quant_by_stage'),
        'allow_quant_by_quality': scene_trace.get('allow_quant_by_quality', engine_trace.get('allow_quant_by_quality')),
        'final_allow_quant': bool(final_mode != 'qualitative'),
        'degrade_to_qualitative': bool(merged.get('degrade_to_qualitative', False)),
        'degrade_trigger': merged.get('degrade_trigger'),
        'reasons': merged_reasons,
    }
    return merged


def build_actionable_explain(mode_decision: dict | None, candidate_scenes: list[dict] | None = None) -> dict:
    decision = dict(mode_decision or {})
    score = float(decision.get('quantitative_score') or 0.0)
    reasons = list(decision.get('reasons') or [])
    reason_weights = {
        'scene_age_exceeded': 35,
        'cloud_cover_exceeded': 30,
        'field_cloud_mask_too_high': 40,
        'aoi_coverage_too_low': 34,
        'scl_missing': 16,
        'dat_stage_disallow_quantitative': 42,
    }
    reason_labels = {
        'scene_age_exceeded': '影像距目标追肥日过久',
        'cloud_cover_exceeded': '云量超过阈值',
        'field_cloud_mask_too_high': '田块内云阴影占比过高',
        'aoi_coverage_too_low': 'AOI 有效覆盖不足',
        'scl_missing': '缺少 SCL 云阴影辅助层',
        'dat_stage_disallow_quantitative': '当前 DAT 阶段不允许定量执行',
    }
    factor_ranking = sorted(
        [
            {
                'code': code,
                'label': reason_labels.get(code, code),
                'impact': int(reason_weights.get(code, 12)),
            }
            for code in reasons
        ],
        key=lambda x: x['impact'],
        reverse=True,
    )

    fixes: list[dict[str, Any]] = []
    if 'scene_age_exceeded' in reasons:
        fixes.append({'action': 'adjust_target_fertilization_date', 'label': '将目标追肥日向影像拍摄日靠近 2-4 天'})
    if 'cloud_cover_exceeded' in reasons or 'field_cloud_mask_too_high' in reasons:
        fixes.append({'action': 'switch_candidate_scene', 'label': '切换到候选景列表中的低云量场景'})
        fixes.append({'action': 'shrink_aoi', 'label': '缩小 AOI 避开云带后重试'})
    if 'scl_missing' in reasons:
        fixes.append({'action': 'use_local_upload', 'label': '改用本地上传链路并手工复核云区'})
    if 'dat_stage_disallow_quantitative' in reasons:
        fixes.append({'action': 'set_qualitative_reference', 'label': '当前阶段建议输出定性参考图'})

    if not fixes:
        fixes.append({'action': 'proceed_execute', 'label': '当前场景可执行，建议直接下载执行图'})

    return {
        'executability_score': round(float(decision.get('quantitative_score_adjusted') or score), 2),
        'execution_state': decision.get('execution_state') or ('qualitative_reference' if str(decision.get('final_mode')) == 'qualitative' else 'quantitative_ready'),
        'confidence': str(decision.get('confidence') or '').strip().lower() or ('low' if str(decision.get('final_mode')) == 'qualitative' else 'medium'),
        'factor_ranking': factor_ranking,
        'one_click_fixes': fixes,
        'candidate_count': len(candidate_scenes or []),
    }


def format_candidate_scenes_for_ui(candidate_scenes: list[dict] | None, selected_scene_id: str | None) -> list[dict]:
    reason_labels = {
        'scene_age_exceeded': '影像时效超窗',
        'cloud_cover_exceeded': '云量超阈值',
        'field_cloud_mask_too_high': '田块云阴影占比高',
        'aoi_coverage_too_low': 'AOI 覆盖不足',
        'scl_missing': '缺少 SCL 辅助层',
        'dat_stage_disallow_quantitative': '当前阶段不允许定量',
    }

    rows = list(candidate_scenes or [])
    out: list[dict] = []
    for idx, item in enumerate(rows):
        src = dict(item or {})
        reasons = [str(x) for x in (src.get('reasons') or [])]
        score = float(src.get('quantitative_score') or 0.0)
        scene_id = str(src.get('id') or '').strip()

        labels = [reason_labels.get(code, code) for code in reasons]
        main_penalty = labels[0] if labels else '无明显扣分项'
        exec_state = str(src.get('execution_state') or '').strip().lower()
        if exec_state == 'quantitative_ready':
            switch_hint = '推荐直接使用'
        elif exec_state == 'quantitative_low_confidence':
            switch_hint = '可执行但建议人工复核'
        else:
            switch_hint = '仅建议用于定性参考'

        out.append(
            {
                **src,
                'score_breakdown': {
                    'quantitative_score': round(score, 2),
                    'cloud_cover': src.get('cloud_cover'),
                    'field_cloud_ratio': src.get('field_cloud_ratio'),
                    'coverage_ratio': src.get('coverage_ratio'),
                    'age_days': src.get('age_days'),
                },
                'degrade_reasons_labels': labels,
                'main_penalty': main_penalty,
                'is_recommended': bool(scene_id and selected_scene_id and scene_id == str(selected_scene_id)),
                'switch_hint': switch_hint,
                'execution_state_label': exec_state or 'unknown',
                'rank': int(idx + 1),
            }
        )
    return out


