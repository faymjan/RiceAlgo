import os

import web_app


def test_collect_download_payload_exposes_zip_bundle_keys():
    result = {"output_dir": os.path.join(web_app.OUTPUT_BASE_STR, "task_1")}
    extra, groups, zip_bundles = web_app._collect_download_payload(result)
    assert isinstance(zip_bundles, dict)
    for k in ("project_all", "rasters_all", "meta_bundle", "prescription_bundle"):
        assert k in zip_bundles
    assert 'thematic_all' not in zip_bundles


def test_outputs_manifest_is_exposed_in_progress_response_shape():
    r = {"stats": {"outputs": [{"name": "x", "path": os.path.join(web_app.OUTPUT_BASE_STR, "task_1", "x.txt")}]}}
    extra, groups, zip_bundles = web_app._collect_download_payload(r)
    assert isinstance(extra, dict)
    assert isinstance(groups, dict)


def test_collect_download_payload_exposes_prescription_tif_urls_without_display_groups():
    task_dir = os.path.join(web_app.OUTPUT_BASE_STR, 'task_tif')
    result = {
        'output_dir': task_dir,
        'outputs': [
            {'name': 'rice_fertilizer_prescription_tif', 'path': os.path.join(task_dir, 'rice_prescription_ms.tif')},
        ],
    }
    _, groups, _ = web_app._collect_download_payload(result)
    rasters = groups.get('rasters') or {}
    assert 'thematic' not in groups
    assert rasters.get('rice_fertilizer_prescription_tif_url', '').endswith('/task_tif/rice_prescription_ms.tif')


def test_collect_download_payload_rejects_unverified_nitrogen_diagnostic_artifacts():
    task_dir = os.path.join(web_app.OUTPUT_BASE_STR, 'task_analysis')
    result = {
        'output_dir': task_dir,
        'outputs': [
            {'name': 'agb_tif', 'path': os.path.join(task_dir, 'agb_ms.tif')},
            {'name': 'pnc_tif', 'path': os.path.join(task_dir, 'pnc_ms.tif')},
            {'name': 'nni_tif', 'path': os.path.join(task_dir, 'nni_ms.tif')},
            {'name': 'cluster_labels_tif', 'path': os.path.join(task_dir, 'cluster_labels_ms.tif')},
        ],
    }
    _, groups, _ = web_app._collect_download_payload(result)
    rasters = groups.get('rasters') or {}
    assert 'agb_tif_url' not in rasters
    assert 'pnc_tif_url' not in rasters
    assert 'nni_tif_url' not in rasters
    assert 'cluster_labels_tif_url' not in rasters


def test_collect_download_payload_does_not_fabricate_10mb_link_when_missing():
    task_dir = os.path.join(web_app.OUTPUT_BASE_STR, 'task_no_10mb')
    result = {
        'output_dir': task_dir,
        'outputs': [
            {'name': 'rice_fertilizer_prescription_tif', 'path': os.path.join(task_dir, 'rice_prescription_ms.tif')},
        ],
    }
    _, groups, _ = web_app._collect_download_payload(result)
    rasters = groups.get('rasters') or {}
    assert rasters.get('rice_fertilizer_prescription_tif_10mb_url') == ''


def test_collect_download_payload_supports_overlay_png_url_with_stats_bounds_for_frontend_map():
    task_dir = os.path.join(web_app.OUTPUT_BASE_STR, 'task_overlay')
    result = {
        'output_dir': task_dir,
        'stats': {
            'bounds': [[29.9, 114.9], [30.1, 115.1]],
        },
        'outputs': [
            {'name': 'fertilizer_overlay_png', 'path': os.path.join(task_dir, 'fertilizer_overlay.png')},
            {'name': 'rice_fertilizer_prescription_tif', 'path': os.path.join(task_dir, 'rice_prescription_ms.tif')},
        ],
    }
    _, groups, _ = web_app._collect_download_payload(result)
    rasters = groups.get('rasters') or {}
    assert result['stats']['bounds'] == [[29.9, 114.9], [30.1, 115.1]]
    assert rasters.get('fertilizer_overlay_png_url', '').endswith('/task_overlay/fertilizer_overlay.png')
    assert rasters.get('rice_fertilizer_prescription_tif_url', '').endswith('/task_overlay/rice_prescription_ms.tif')


def test_ensure_progress_stats_contract_populates_frontend_required_fields():
    stats = web_app._ensure_progress_stats_contract(
        {},
        output_dir_rel='input/task_contract',
        output_dir_abs=os.path.join(web_app.OUTPUT_BASE_STR, 'task_contract'),
        params={'skip_classification': False, 'level_rates': None},
    )
    assert stats['bounds'] == []
    assert stats['prescription_min'] is None
    assert stats['prescription_max'] is None
    assert stats['level_rates'] == []
    assert stats['skip_classification'] is False
    assert stats['output_dir_name'] == 'task_contract'

