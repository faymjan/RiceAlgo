from fastapi.testclient import TestClient

import web_app


MVP_PATHS = {
    '/api/start-prescription',
    '/api/progress/{task_id}',
    '/api/download-zip/{task_basename}',
    '/health',
}

NON_MVP_INTERNAL_PATHS = {
    '/api/start-prescription-multifiles',
    '/api/start-thematic',
    '/api/pixel-value',
    '/api/growth-compare',
    '/api/download-pack/{group}/{task_basename}',
    '/api/download-hd-zip/{task_basename}',
    '/api/fertilizer/plan',
    '/api/report/{task_id}',
}


def test_openapi_prioritizes_mvp_surface():
    client = TestClient(web_app.app)
    schema = client.get('/openapi.json').json()
    paths = set((schema or {}).get('paths', {}).keys())

    for p in MVP_PATHS:
        assert p in paths

    for p in NON_MVP_INTERNAL_PATHS:
        assert p not in paths


def test_openapi_mvp_routes_have_chinese_descriptions():
    client = TestClient(web_app.app)
    schema = client.get('/openapi.json').json()
    paths = (schema or {}).get('paths', {})

    start_meta = paths['/api/start-prescription']['post']
    assert start_meta.get('summary') == '启动处方任务（主入口）'
    assert '上传影像并创建后台任务' in (start_meta.get('description') or '')

    progress_meta = paths['/api/progress/{task_id}']['get']
    assert progress_meta.get('summary') == '查询任务进度与结果'
    assert 'status/progress/message/stages/result/error' in (progress_meta.get('description') or '')

    download_meta = paths['/api/download-zip/{task_basename}']['get']
    assert download_meta.get('summary') == '下载任务 ZIP 结果包'
    assert 'result.download.download_url' in (download_meta.get('description') or '')

    health_meta = paths['/health']['get']
    assert health_meta.get('summary') == '服务健康检查'
    assert '探活和状态码检查' in (health_meta.get('description') or '')


def test_openapi_mvp_routes_have_status_code_docs():
    client = TestClient(web_app.app)
    schema = client.get('/openapi.json').json()
    paths = (schema or {}).get('paths', {})

    assert '200' in paths['/api/start-prescription']['post'].get('responses', {})
    assert '400' in paths['/api/start-prescription']['post'].get('responses', {})
    assert '422' in paths['/api/start-prescription']['post'].get('responses', {})

    assert '200' in paths['/api/progress/{task_id}']['get'].get('responses', {})
    assert '404' in paths['/api/progress/{task_id}']['get'].get('responses', {})

    assert '200' in paths['/api/download-zip/{task_basename}']['get'].get('responses', {})
    assert '404' in paths['/api/download-zip/{task_basename}']['get'].get('responses', {})

    assert '200' in paths['/health']['get'].get('responses', {})


