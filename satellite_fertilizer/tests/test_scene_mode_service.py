from scene_mode_service import format_candidate_scenes_for_ui


def test_format_candidate_scenes_for_ui_adds_breakdown_and_labels():
    rows = [
        {
            'id': 'scene_a',
            'shoot_date': '2026-03-20 00:00:00',
            'quantitative_score': 82.3,
            'execution_state': 'quantitative_ready',
            'reasons': [],
            'cloud_cover': 6.0,
            'field_cloud_ratio': 0.03,
            'coverage_ratio': 0.96,
            'age_days': 2,
        },
        {
            'id': 'scene_b',
            'shoot_date': '2026-03-15 00:00:00',
            'quantitative_score': 61.1,
            'execution_state': 'quantitative_low_confidence',
            'reasons': ['cloud_cover_exceeded', 'scene_age_exceeded'],
            'cloud_cover': 28.0,
            'field_cloud_ratio': 0.20,
            'coverage_ratio': 0.88,
            'age_days': 7,
        },
    ]

    out = format_candidate_scenes_for_ui(rows, selected_scene_id='scene_a')

    assert len(out) == 2
    assert out[0]['is_recommended'] is True
    assert out[0]['score_breakdown']['quantitative_score'] == 82.3
    assert out[1]['is_recommended'] is False
    assert out[1]['main_penalty'] == '云量超阈值'
    assert '影像时效超窗' in out[1]['degrade_reasons_labels']
    assert out[1]['switch_hint'] == '可执行但建议人工复核'

