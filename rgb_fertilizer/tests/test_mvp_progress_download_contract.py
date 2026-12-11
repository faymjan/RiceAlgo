from fastapi.testclient import TestClient

import web_app
from algorithm_runtime.result_manifest import public_local_absolute_path_count


class _DummyProgress:
    def __init__(self, task):
        self._task = task

    def get(self, tid):
        if tid == 'task-ok':
            return self._task
        return None

    def cleanup(self, *args, **kwargs):
        return None


def test_progress_includes_mvp_download_contract(monkeypatch):
    task = {
        'progress': 100,
        'status': 'success',
        'message': 'done',
        'logs': [],
        'stages': [],
        'start_time': 0,
        'result': {
            'task_dir': 'nyygfx_demo_rgb',
            'output_dir': 'E:/tmp/nyygfx_demo_rgb',
        },
        'error': None,
    }
    dummy = _DummyProgress(task)
    monkeypatch.setattr(web_app, 'progress_manager', dummy)
    web_app.app.state.progress_manager = dummy
    monkeypatch.setattr(web_app, '_sync_progress_from_tmp_dir', lambda _task_id: None)

    client = TestClient(web_app.app)
    resp = client.get('/api/progress/task-ok')
    assert resp.status_code == 200
    payload = resp.json().get('data', {})

    result = payload.get('result') or {}
    download = result.get('download') or {}
    assert result.get('task_dir') == 'nyygfx_demo_rgb'
    assert download.get('task_basename') == 'nyygfx_demo_rgb'
    assert download.get('download_url') == '/api/download-zip/nyygfx_demo_rgb'
    assert download.get('download_ready') is True
    assert 'output_dir' not in result
    assert public_local_absolute_path_count(result) == 0

