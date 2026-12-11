from fastapi.testclient import TestClient
import os
import pytest

import web_app
from progress_manager import progress_manager


def test_progress_endpoint_recovers_task_from_persisted_state():
    client = TestClient(web_app.app)

    task_id = progress_manager.create_task()
    progress_manager.update(task_id, progress=35, message='处理中')

    if not hasattr(progress_manager, '_tasks'):
        pytest.skip('SKIP_REASON=active progress backend is Redis;解除条件=PROGRESS_BACKEND=memory;不影响Redis正式任务状态接入')

    # 模拟开发热重载/模块重建后内存任务表丢失，但磁盘状态仍在
    progress_manager._tasks.pop(task_id, None)

    resp = client.get(f'/api/progress/{task_id}')
    assert resp.status_code == 200
    payload = resp.json()
    assert payload['code'] == 200
    assert payload['data']['task_id'] == task_id
    assert payload['data']['pct'] == 35
    assert payload['data']['status'] == 'running'
    assert payload['data']['msg'] == '处理中'


def test_progress_endpoint_returns_final_completion_copy():
    client = TestClient(web_app.app)

    task_id = progress_manager.create_task()
    progress_manager.finish(task_id, {'stats': {}})

    resp = client.get(f'/api/progress/{task_id}')
    assert resp.status_code == 200
    payload = resp.json()
    assert payload['data']['status'] == 'finished'
    assert payload['data']['msg'] == '✅ 处方生成已完成！'
    assert payload['data']['logs'][-1]['msg'] == '✅ 处方生成已完成！'


def test_progress_endpoint_returns_overlay_png_url_and_bounds_for_finished_task():
    client = TestClient(web_app.app)

    task_id = progress_manager.create_task()
    task_dir = os.path.join(web_app.OUTPUT_BASE_STR, 'task_overlay_progress')
    progress_manager.finish(task_id, {
        'output_dir': task_dir,
        'stats': {
            'bounds': [[29.9, 114.9], [30.1, 115.1]],
        },
        'download_groups': {
            'rasters': {
                'fertilizer_overlay_png_url': '/_out/task_overlay_progress/fertilizer_overlay.png',
            },
        },
        'outputs': [
            {'name': 'rice_fertilizer_prescription_tif', 'path': os.path.join(task_dir, 'rice_prescription_ms.tif')},
            {'name': 'fertilizer_overlay_png', 'path': os.path.join(task_dir, 'fertilizer_overlay.png')},
            {'name': 'rice_n_requirement_tif', 'path': os.path.join(task_dir, 'rice_n_req_ms.tif')},
        ],
    })

    resp = client.get(f'/api/progress/{task_id}')
    assert resp.status_code == 200
    payload = resp.json()['data']['result']
    assert payload['stats']['bounds'] == [[29.9, 114.9], [30.1, 115.1]]
    assert payload['rice_fertilizer_prescription_tif_abs'].replace('\\', '/').endswith('task_overlay_progress/rice_prescription_ms.tif')
    assert payload['rice_fertilizer_prescription_tif_url'].endswith('/task_overlay_progress/rice_prescription_ms.tif')
    assert payload['fertilizer_overlay_png_abs'].replace('\\', '/').endswith('task_overlay_progress/fertilizer_overlay.png')
    assert payload['fertilizer_overlay_png_url'].endswith('/task_overlay_progress/fertilizer_overlay.png')
    assert payload['rice_n_requirement_tif_abs'].replace('\\', '/').endswith('task_overlay_progress/rice_n_req_ms.tif')
    assert payload['rice_n_requirement_tif_url'].endswith('/task_overlay_progress/rice_n_req_ms.tif')
    assert payload['fertilizer_overlay_png']['url'].endswith('/task_overlay_progress/fertilizer_overlay.png')
    assert payload['download']['task_basename'] == 'task_overlay_progress'
    assert payload['download']['download_url'] == '/api/download-zip/task_overlay_progress'


def test_progress_endpoint_can_include_legacy_extensions_when_requested():
    client = TestClient(web_app.app)

    task_id = progress_manager.create_task()
    progress_manager.finish(task_id, {
        'download_groups': {'rasters': {'fertilizer_overlay_png_url': '/_out/task_x/fertilizer_overlay.png'}},
        'stats': {'bounds': [[0, 0], [1, 1]]},
    })

    resp = client.get(f'/api/progress/{task_id}?include_extensions=1')
    assert resp.status_code == 200
    payload = resp.json()['data']['result']
    assert 'extensions' in payload
    assert payload['extensions']['download_groups']['rasters']['fertilizer_overlay_png_url'].endswith('/task_x/fertilizer_overlay.png')


def test_progress_endpoint_filters_unverified_nitrogen_diagnostics_from_all_views():
    client = TestClient(web_app.app)

    task_id = progress_manager.create_task()
    task_dir = os.path.join(web_app.OUTPUT_BASE_STR, 'task_unverified_diagnostics')
    progress_manager.finish(task_id, {
        'stats': {
            'pnc': 140.1,
            'nc': 3.57,
            'nni': 39.24,
            'percent_NNI_less_1': 12.0,
            'unverified_diagnostics': {
                'scientific_validation_status': 'UNVERIFIED',
                'values_available': False,
            },
            'scientific_validation_status': 'UNVERIFIED',
        },
        'download_groups': {
            'rasters': {
                'fertilizer_overlay_png_url': '/_out/task_unverified_diagnostics/fertilizer_overlay.png',
                'pnc_tif_url': '/_out/task_unverified_diagnostics/pnc_ms.tif',
                'nni_tif_url': '/_out/task_unverified_diagnostics/nni_ms.tif',
            },
        },
        'outputs': [
            {'name': 'pnc_tif', 'path': os.path.join(task_dir, 'pnc_ms.tif')},
            {'name': 'nni_tif', 'path': os.path.join(task_dir, 'nni_ms.tif')},
            {'name': 'fertilizer_overlay_png', 'path': os.path.join(task_dir, 'fertilizer_overlay.png')},
        ],
    })

    for suffix in ('', '?include_extensions=1'):
        response = client.get(f'/api/progress/{task_id}{suffix}')
        assert response.status_code == 200
        result = response.json()['data']['result']
        serialized = str(result).lower()
        assert "'pnc':" not in serialized
        assert "'nc':" not in serialized
        assert "'nni':" not in serialized
        assert 'pnc_tif_url' not in serialized
        assert 'nni_tif_url' not in serialized
        assert result['stats']['scientific_validation_status'] == 'UNVERIFIED'
        assert result['stats']['unverified_diagnostics']['values_available'] is False


def test_progress_endpoint_preserves_overlay_diagnostic_message():
    client = TestClient(web_app.app)

    task_id = progress_manager.create_task()
    progress_manager.finish(task_id, {
        'stats': {
            'overlay_diagnostic': {
                'status': 'overlay_and_bounds_failed',
                'message': 'Overlay PNG 生成失败：matplotlib error；地理边界计算失败：crs error',
            },
        },
    })

    resp = client.get(f'/api/progress/{task_id}')
    assert resp.status_code == 200
    payload = resp.json()['data']['result']
    assert payload['stats']['overlay_diagnostic']['status'] == 'overlay_and_bounds_failed'
    assert 'matplotlib error' in payload['stats']['overlay_diagnostic']['message']
