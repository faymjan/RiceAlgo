from reportlab.lib.styles import getSampleStyleSheet

import prescription_service as svc
import web_app


def _paragraph_text(story):
    return '\n'.join(str(getattr(item, 'text', '')) for item in story)


def test_unverified_diagnostic_contract_is_value_free_and_non_driving():
    status = svc.UNVERIFIED_N_DIAGNOSTIC_STATUS

    assert status['scientific_unit_status'] == 'UNVERIFIED'
    assert status['scientific_validation_status'] == 'UNVERIFIED'
    assert status['diagnostic_trust_level'] == 'UNVERIFIED'
    assert status['usage_classification'] == 'DIAGNOSTIC_ONLY'
    assert status['prescription_driver'] is False
    assert status['zone_map_driver'] is False
    assert status['values_available'] is False
    assert status['artifacts_available'] is False
    assert not {'pnc', 'nc', 'nni'}.intersection(status)


def test_recursive_filter_rejects_unverified_values_and_artifacts_but_keeps_status():
    raw = {
        'stats': {
            'pnc': 140.1,
            'nc': 3.57,
            'nni': 39.24,
            'index_stats': {'nni': {'mean': 39.24}, 'ndre': {'mean': 0.4}},
            'unverified_diagnostics': {
                'scientific_validation_status': 'UNVERIFIED',
                'values_available': False,
            },
        },
        'outputs': [
            {'name': 'pnc_tif', 'path': 'pnc_ms.tif'},
            {'name': 'nni_visualization_png', 'path': 'nni_vis_ms.png'},
            {'name': 'rice_fertilizer_prescription_tif', 'path': 'prescription.tif'},
        ],
    }

    filtered = web_app._sanitize_unverified_diagnostics(raw)

    assert filtered['stats']['index_stats'] == {'ndre': {'mean': 0.4}}
    assert filtered['stats']['unverified_diagnostics']['values_available'] is False
    assert filtered['outputs'] == [
        {'name': 'rice_fertilizer_prescription_tif', 'path': 'prescription.tif'}
    ]


def test_report_sections_expose_boundary_not_unverified_values_or_deficiency_claims():
    styles = getSampleStyleSheet()
    styles.add(styles['Heading1'].clone('H1'))
    styles.add(styles['Heading2'].clone('H2'))
    styles.add(styles['BodyText'].clone('Body'))
    story = []
    ctx = {
        'ndre_min': 0.1,
        'ndre_max': 0.7,
        'ndre_mean': 0.4,
        'nni_min': 0.25,
        'nni_max': 1.75,
        'nni_mean': 39.24,
        'path_agb_thematic': None,
    }

    svc._build_section_nitrogen(story, styles, ctx)
    svc._build_section_pnc(story, styles, ctx)
    rendered = _paragraph_text(story)

    assert '未完成可靠核验' in rendered
    assert '不参与正式处方量计算' in rendered
    assert 'NDRE p95' in rendered
    assert '39.24' not in rendered
    assert '0.25' not in rendered
    assert '1.75' not in rendered
    assert '亟需补氮' not in rendered
    assert '缺处多施' not in rendered
    assert '低 PNC 区' not in rendered


def test_ndre_diagnosis_labels_do_not_claim_deterministic_nitrogen_deficiency():
    assert svc._standard_health_status(0.10) == '相对响应低'
    assert svc._standard_health_status(0.20) == '相对响应中等'
    assert svc._standard_health_status(0.30) == '相对响应高'
