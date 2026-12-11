from fastapi.testclient import TestClient

import web_app
from progress_manager import ProgressManager


def test_progress_api_exposes_log_history():
    pm = ProgressManager()
    task_id = pm.create_task()
    pm.update(task_id, progress=10, message='正在裁剪田块边界')
    pm.update(task_id, progress=20, message='正在裁剪田块边界')
    pm.finish(task_id, {'ok': True})

    original_state_pm = getattr(web_app.app.state, 'progress_manager', None)
    web_app.app.state.progress_manager = pm
    try:
        with TestClient(web_app.app) as client:
            resp = client.get(f'/api/progress/{task_id}')
        assert resp.status_code == 200
        data = resp.json().get('data') or {}
        logs = data.get('logs') or []
        elapsed = data.get('elapsed_seconds')
        assert len(logs) >= 3
        assert isinstance(elapsed, (int, float))
        assert elapsed >= 0
        assert logs[0]['msg'].startswith('任务已创建')
        assert any('正在裁剪田块边界' in log['msg'] for log in logs)
        assert any('圆满完成' in log['msg'] for log in logs)
    finally:
        if original_state_pm is not None:
            web_app.app.state.progress_manager = original_state_pm


def test_progress_api_elapsed_seconds_grows_with_time(monkeypatch):
    pm = ProgressManager()
    task_id = pm.create_task()
    pm.update(task_id, progress=10, message='开始处理')

    original_state_pm = getattr(web_app.app.state, 'progress_manager', None)
    web_app.app.state.progress_manager = pm
    try:
        fake_now = [1000.0]
        monkeypatch.setattr(web_app.time, 'time', lambda: fake_now[0])
        pm.get(task_id)['start_time'] = 995.0

        with TestClient(web_app.app) as client:
            first = client.get(f'/api/progress/{task_id}')
            assert first.status_code == 200
            first_elapsed = (first.json().get('data') or {}).get('elapsed_seconds')

            fake_now[0] = 1002.4
            second = client.get(f'/api/progress/{task_id}')
            assert second.status_code == 200
            second_elapsed = (second.json().get('data') or {}).get('elapsed_seconds')

        assert isinstance(first_elapsed, (int, float))
        assert isinstance(second_elapsed, (int, float))
        assert second_elapsed > first_elapsed
        assert first_elapsed == 5.0
        assert second_elapsed == 7.4
    finally:
        if original_state_pm is not None:
            web_app.app.state.progress_manager = original_state_pm


def test_progress_api_elapsed_seconds_falls_back_to_zero_for_bad_start_time():
    pm = ProgressManager()
    task_id = pm.create_task()
    pm.get(task_id)['start_time'] = 'bad-start-time'

    original_state_pm = getattr(web_app.app.state, 'progress_manager', None)
    web_app.app.state.progress_manager = pm
    try:
        with TestClient(web_app.app) as client:
            resp = client.get(f'/api/progress/{task_id}')
            assert resp.status_code == 200
            data = resp.json().get('data') or {}
            assert data.get('elapsed_seconds') == 0.0

            # Use a recent start_time so the task won't be treated as stale by any cleanup logic.
            now = web_app.time.time() - 5.0
            with pm._lock:
                task = pm._tasks.get(task_id)
                assert task is not None
                task['start_time'] = now
                pm.update(task_id, progress=100, message='处理完成')
                pm.finish(task_id, {'ok': True})

            resp = client.get(f'/api/progress/{task_id}')
            assert resp.status_code == 200
            data = resp.json().get('data') or {}
            logs = data.get('logs') or []
            assert len(logs) >= 3
            assert any(log.get('msg') == '处理完成' for log in logs)
            assert data.get('elapsed_seconds') > 0
    finally:
        if original_state_pm is not None:
            web_app.app.state.progress_manager = original_state_pm
