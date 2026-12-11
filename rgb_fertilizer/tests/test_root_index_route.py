from fastapi.testclient import TestClient

import web_app


def test_root_serves_index_html():
    client = TestClient(web_app.app)
    resp = client.get('/')
    assert resp.status_code == 200
    assert 'text/html' in (resp.headers.get('content-type') or '').lower()
    assert '水稻智能 RGB 施肥诊断系统' in resp.text
    assert '施肥处方地理映射图' in resp.text
    assert 'BASEMAP_PROVIDERS' in resp.text
    assert 'L.imageOverlay' in resp.text
    assert 'fertilizer_overlay.png' in resp.text
    assert '高德混合路网层' in resp.text
    assert 'RGB 智能处方引擎' in resp.text
    assert 'cursorInfo' in resp.text
    assert '植被指数模式' in resp.text
    assert '点查像元值' in resp.text
    assert '双期长势对比' in resp.text
    assert 'runGrowthCompare' in resp.text


def test_favicon_returns_204():
    client = TestClient(web_app.app)
    resp = client.get('/favicon.ico')
    assert resp.status_code == 204
