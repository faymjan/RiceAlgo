import pytest
from fastapi.testclient import TestClient

import web_app


@pytest.fixture()
def client():
    return TestClient(web_app.app)


def test_start_prescription_path_requires_input_source_returns_400_param_invalid(client: TestClient):
    resp = client.post('/api/start-prescription-path', json={"input_file_path": ""})
    assert resp.status_code == 400
    payload = resp.json()
    assert payload.get('code') == 'PARAM_INVALID'
    assert 'message' in payload


def test_start_prescription_path_rejects_non_abs_paths(client: TestClient, tmp_path, monkeypatch):
    # 绝对路径校验在业务逻辑中 => 400
    allowed = tmp_path / 'allowed'
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, 'ALLOWED_BASES', web_app._normalize_whitelist([str(allowed)]))

    resp = client.post(
        '/api/start-prescription-path',
        json={"input_file_path": "relative.tif", "output_folder": "out"},
    )
    assert resp.status_code == 400
    payload = resp.json()
    assert payload.get('code') == 'PARAM_INVALID'


def test_start_prescription_path_forbidden_when_outside_whitelist(client: TestClient, tmp_path, monkeypatch):
    allowed = tmp_path / 'allowed'
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, 'ALLOWED_BASES', web_app._normalize_whitelist([str(allowed)]))

    # 选一个明显不在 allowed 下的绝对路径
    outside = tmp_path / 'outside'
    outside.mkdir(parents=True, exist_ok=True)
    input_abs = outside / 'a.tif'
    input_abs.write_bytes(b'FAKE')

    resp = client.post(
        '/api/start-prescription-path',
        json={"input_file_path": str(input_abs), "output_folder": str(outside)},
    )
    assert resp.status_code == 403
    payload = resp.json()
    assert payload.get('code') == 'FORBIDDEN'


def test_start_prescription_path_returns_404_when_input_missing(client: TestClient, tmp_path, monkeypatch):
    allowed = tmp_path / 'allowed'
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, 'ALLOWED_BASES', web_app._normalize_whitelist([str(allowed)]))

    missing = allowed / 'missing.tif'
    out_dir = allowed / 'out'

    resp = client.post(
        '/api/start-prescription-path',
        json={"input_file_path": str(missing), "output_folder": str(out_dir)},
    )
    assert resp.status_code == 404
    payload = resp.json()
    assert payload.get('code') == 'NOT_FOUND'


def test_start_prescription_path_creates_output_dir_and_returns_task_id(client: TestClient, tmp_path, monkeypatch):
    allowed = tmp_path / 'allowed'
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(allowed))
    monkeypatch.setattr(web_app, 'ALLOWED_BASES', web_app._normalize_whitelist([str(allowed)]))

    input_abs = allowed / 'in.tif'
    input_abs.write_bytes(b'FAKE')

    # output_folder 可以不存在，服务端负责创建
    out_dir = allowed / 'out_not_exist'
    assert not out_dir.exists()

    resp = client.post(
        '/api/start-prescription-path',
        json={"input_file_path": str(input_abs), "output_folder": str(out_dir)},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get('code') == 200
    assert payload.get('msg')

    data = payload.get('data') or {}
    assert data.get('task_id')

    assert out_dir.is_dir()
    assert any(out_dir.iterdir())

    prog = client.get(f"/api/progress/{data['task_id']}")
    assert prog.status_code == 200
    prog_payload = prog.json()
    assert prog_payload.get('code') == 200
    prog_data = prog_payload.get('data') or {}
    assert prog_data.get('task_id') == data['task_id']


def test_start_prescription_path_defaults_output_folder_to_system_rule(client: TestClient, tmp_path, monkeypatch):
    allowed = tmp_path / 'allowed'
    allowed.mkdir(parents=True, exist_ok=True)
    output_base = allowed / 'system_outputs'
    output_base.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_base))
    monkeypatch.setattr(web_app, 'ALLOWED_BASES', web_app._normalize_whitelist([str(allowed)]))

    input_abs = allowed / 'in.tif'
    input_abs.write_bytes(b'FAKE')

    resp = client.post(
        '/api/start-prescription-path',
        json={"input_file_path": str(input_abs)},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get('code') == 200

    task_id = (payload.get('data') or {}).get('task_id')
    assert task_id
    expected_output_root = output_base / f'task_{task_id}'
    assert expected_output_root.is_dir()

    prog = client.get(f'/api/progress/{task_id}')
    assert prog.status_code == 200
    prog_payload = prog.json()
    assert prog_payload.get('code') == 200
    prog_data = prog_payload.get('data') or {}
    assert prog_data.get('task_id') == task_id
