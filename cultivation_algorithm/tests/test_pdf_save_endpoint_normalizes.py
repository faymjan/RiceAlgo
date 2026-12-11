def test_pdf_save_endpoint_applies_strict_normalize_and_blocks_when_invalid(monkeypatch):
    """Regression for interface layer:

    /v1/full-plan/pdf/save must call normalize_for_pdf_strict before rendering.

    We monkeypatch normalize_for_pdf_strict to raise, and assert the endpoint returns 422,
    proving the interface layer is enforcing normalization.
    """

    from fastapi.testclient import TestClient
    import main as api_main
    import plan_normalization

    def boom(*args, **kwargs):
        raise ValueError("normalize boom")

    monkeypatch.setattr(plan_normalization, "normalize_for_pdf_strict", boom)

    client = TestClient(api_main.app)
    r = client.post(
        "/v1/full-plan/pdf/save",
        json={
            "targetYield": 900,
            "latitude": 31.2,
            "longitude": 121.4,
            "seedPurity": 98.0,
            "germinationRate": 90.0,
            "emergenceRate": 85.0,
            "cultivar": {"gw": 24.0},
        },
    )

    assert r.status_code == 422
    assert "normalize boom" in r.text


def test_pdf_save_endpoint_persists_directory_artifacts_and_report_endpoints_read_them(monkeypatch):
    from pathlib import Path
    import json
    from fastapi.testclient import TestClient
    import main as api_main
    import plan_normalization

    project_base = Path(api_main.__file__).resolve().parent
    output_root = project_base / "resources" / "output"
    report_id = "deadbeefcafebabe"
    report_dir = output_root / report_id
    pdf_path = report_dir / "result_plan.pdf"
    meta_path = report_dir / "result.json"

    monkeypatch.setattr(api_main, "_wrap_build_full_plan", lambda payload: {"summary": {"ok": True}, "payload": payload})
    monkeypatch.setattr(api_main.uuid, "uuid4", lambda: type("_U", (), {"hex": report_id})())
    monkeypatch.setattr(plan_normalization, "normalize_for_pdf", lambda plan: None)
    monkeypatch.setattr(plan_normalization, "normalize_for_pdf_strict", lambda plan, payload=None: None)

    def fake_pdf(plan, path, strict=False):
        Path(path).write_bytes(b"%PDF-1.4\n%fake\n")

    monkeypatch.setattr(api_main, "generate_pdf_report", fake_pdf)

    client = TestClient(api_main.app)
    payload = {
        "targetYield": 900,
        "latitude": 31.2,
        "longitude": 121.4,
        "seedPurity": 98.0,
        "germinationRate": 90.0,
        "emergenceRate": 85.0,
        "cultivar": {"gw": 24.0},
    }

    try:
        response = client.post("/v1/full-plan/pdf/save", json=payload)
        assert response.status_code == 200
        body = response.json()
        assert body["report_id"] == report_id
        assert body["download_url"] == f"/v1/reports/{report_id}"

        assert report_dir.is_dir()
        assert pdf_path.exists()
        assert meta_path.exists()

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["report_id"] == report_id
        assert meta["plan"]["summary"]["ok"] is True

        download = client.get(f"/v1/reports/{report_id}")
        assert download.status_code == 200
        assert download.headers["content-type"].startswith("application/pdf")
        assert download.content.startswith(b"%PDF-1.4")

        meta_response = client.get(f"/v1/reports/{report_id}/meta")
        assert meta_response.status_code == 200
        assert meta_response.json()["report_id"] == report_id
    finally:
        try:
            if pdf_path.exists():
                pdf_path.unlink()
            if meta_path.exists():
                meta_path.unlink()
            if report_dir.exists():
                report_dir.rmdir()
        except Exception:
            pass


def test_pdf_save_endpoint_accepts_client_plan_json_and_persists_directory_artifacts(monkeypatch):
    from pathlib import Path
    from fastapi.testclient import TestClient
    import main as api_main

    project_base = Path(api_main.__file__).resolve().parent
    output_root = project_base / "resources" / "output"
    report_id = "feedfacec0ffee12"
    report_dir = output_root / report_id
    pdf_path = report_dir / "result_plan.pdf"
    meta_path = report_dir / "result.json"

    monkeypatch.setattr(api_main.uuid, "uuid4", lambda: type("_U", (), {"hex": report_id})())

    def fake_pdf(plan, path, strict=False):
        Path(path).write_bytes(b"%PDF-1.4\n%fake\n")

    monkeypatch.setattr(api_main, "generate_pdf_report", fake_pdf)

    client = TestClient(api_main.app)
    plan = {
        'summary': {
            '栽培品种': '测试品种',
            '目标产量_kg每亩': 900,
            '预测产量_kg每亩': 800,
            '播种期': '2026-03-01',
            '移栽期': '2026-03-15',
            'recommended_N_final_kg_ha': 150,
        },
        'tables': {
            '基准信息': {},
            '播种信息': {},
            '气象数据': {'digest': {'rain_total_mm': 123.4}},
            '肥料施用': {'totals_kg_mu': {'N': 10, 'P2O5': 5, 'K2O': 5}},
            '生育进程': {},
            '群体特征': {},
            '植物保护': {},
            '扩展计算': {},
            '水分管理': {'growth_stage_water': {'total_irrigation_mm': 5}},
            '产量与构成': {
                '有效穗数_穗每平方米': 280,
                '每穗粒数_粒每穗': 120,
                '结实率': 0.9,
                '千粒重_g每1000粒': 25,
                '亩穗数_万每亩': 18.6666676,
                '组成法预测产量_kg每亩': 504.0000252,
                '预测产量_kg每亩': 800,
                '应激调整后预测产量_kg每亩': 760,
                '基本苗数_株每平方米': 25,
                '结实率_%': 90,
            },
        },
        'weather': {'daily': [{'rain_mm': 1.0}, {'rain_mm': 2.0}]},
        'recommendations': {},
        'diagnostics': {},
        'original_input': {'targetYield': 900, 'plantingVariety': '测试品种', 'location': '31.2,121.4'},
    }
    payload = {
        'location': '31.2,121.4',
        'latitude': '31.2',
        'longitude': '121.4',
        'targetYield': 900,
        'plantingVariety': '测试品种',
        'actualSowingDate': '2026-03-01',
    }

    try:
        response = client.post('/v1/full-plan/pdf/save', json={'plan_json': plan, 'payload': payload})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body['report_id'] == report_id
        assert body['download_url'] == f'/v1/reports/{report_id}'

        assert report_dir.is_dir()
        assert pdf_path.exists()
        assert meta_path.exists()

        meta = api_main.json.loads(meta_path.read_text(encoding='utf-8'))
        assert meta['report_id'] == report_id
        assert meta['plan']['summary']['目标产量_kg每亩'] == 900
        assert meta['plan']['summary']['栽培品种'] == '测试品种'
        assert meta['plan']['summary']['播种期'] == '2026-03-01'
        assert meta['plan']['tables']['基准信息']['地点'] == '31.2,121.4'
        assert meta['plan']['tables']['基准信息']['纬度'] == '31.2'
        assert meta['plan']['tables']['基准信息']['经度'] == '121.4'

        download = client.get(f'/v1/reports/{report_id}')
        assert download.status_code == 200
        meta_response = client.get(f'/v1/reports/{report_id}/meta')
        assert meta_response.status_code == 200
    finally:
        try:
            if pdf_path.exists():
                pdf_path.unlink()
            if meta_path.exists():
                meta_path.unlink()
            if report_dir.exists():
                report_dir.rmdir()
        except Exception:
            pass


def test_async_pdf_save_task_accepts_client_plan_json_and_persists_directory_artifacts(monkeypatch):
    from pathlib import Path
    import main as api_main

    task_state = {}
    task_id = 'async_task_case'
    report_uuid = 'abc123'
    report_prefix = '20260316_225500'
    report_id = f'{report_prefix}_{report_uuid}'
    project_base = Path(api_main.__file__).resolve().parent
    report_dir = project_base / 'resources' / 'output' / report_id
    pdf_path = report_dir / 'result_plan.pdf'
    meta_path = report_dir / 'result.json'

    monkeypatch.setattr(api_main, 'redis_client', object())
    monkeypatch.setattr(api_main, '_new_task_id', lambda: task_id)

    def fake_task_set(tid, patch):
        cur = task_state.get(tid, {}).copy()
        cur.update(patch)
        task_state[tid] = cur

    monkeypatch.setattr(api_main, '_task_set', fake_task_set)
    monkeypatch.setattr(api_main, '_task_get', lambda tid: task_state.get(tid))

    class _ImmediateThread:
        def __init__(self, *args, target=None, daemon=None, **kwargs):
            self._target = target if callable(target) else None
        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(api_main.threading, 'Thread', _ImmediateThread)

    class _FrozenNow:
        @staticmethod
        def now():
            class _Stamp:
                @staticmethod
                def strftime(fmt: str):
                    return report_prefix
                @staticmethod
                def isoformat(timespec: str = 'seconds'):
                    return f'{report_prefix[:4]}-{report_prefix[4:6]}-{report_prefix[6:8]}T22:55:00'
            return _Stamp()

    monkeypatch.setattr(api_main, 'datetime', _FrozenNow)
    monkeypatch.setattr(api_main.uuid, 'uuid4', lambda: type('_U', (), {'hex': report_uuid})())

    def fake_pdf(plan, path, strict=False):
        Path(path).write_bytes(b'%PDF-1.4\n%fake\n')

    monkeypatch.setattr(api_main, 'generate_pdf_report', fake_pdf)

    payload = {
        'plan_json': {
            'summary': {
                '栽培品种': '异步测试品种',
                '目标产量_kg每亩': 900,
                '预测产量_kg每亩': 800,
                '播种期': '2026-03-01',
                '移栽期': '2026-03-15',
                'recommended_N_final_kg_ha': 150,
            },
            'tables': {
                '基准信息': {},
                '播种信息': {},
                '气象数据': {'digest': {'rain_total_mm': 123.4}},
                '肥料施用': {'totals_kg_mu': {'N': 10, 'P2O5': 5, 'K2O': 5}},
                '生育进程': {},
                '群体特征': {},
                '植物保护': {},
                '扩展计算': {},
                '水分管理': {'growth_stage_water': {'total_irrigation_mm': 5}},
                '产量与构成': {
                    '有效穗数_穗每平方米': 280,
                    '每穗粒数_粒每穗': 120,
                    '结实率': 0.9,
                    '千粒重_g每1000粒': 25,
                    '亩穗数_万每亩': 18.6666676,
                    '组成法预测产量_kg每亩': 504.0000252,
                    '预测产量_kg每亩': 800,
                    '应激调整后预测产量_kg每亩': 760,
                    '基本苗数_株每平方米': 25,
                    '结实率_%': 90,
                },
            },
            'weather': {'daily': [{'rain_mm': 1.0}, {'rain_mm': 2.0}]},
            'recommendations': {},
            'diagnostics': {},
            'original_input': {'targetYield': 900, 'plantingVariety': '异步测试品种', 'location': '31.2,121.4'},
        },
        'payload': {
            'location': '31.2,121.4',
            'latitude': '31.2',
            'longitude': '121.4',
            'targetYield': 900,
            'plantingVariety': '异步测试品种',
            'actualSowingDate': '2026-03-01',
        },
    }

    try:
        response = api_main.start_pdf_save_task(payload)
        assert response.status_code == 200
        body = api_main.json.loads(response.body.decode('utf-8'))
        assert body['data']['task_id'] == task_id

        state = task_state[task_id]
        assert state['status'] == 'SUCCESS'
        assert state['result']['report_id'] == report_id
        assert state['result']['pdf_download_url'] == f'/api/download/pdf/{report_id}'
        assert state['result']['json_result_url'] == f'/api/download/json/{report_id}'

        assert report_dir.is_dir()
        assert pdf_path.exists()
        assert meta_path.exists()

        meta = api_main.json.loads(meta_path.read_text(encoding='utf-8'))
        assert meta['report_id'] == report_id
        assert meta['plan']['summary']['栽培品种'] == '异步测试品种'
        assert meta['plan']['tables']['基准信息']['纬度'] == '31.2'
        assert meta['plan']['tables']['基准信息']['经度'] == '121.4'
    finally:
        try:
            if pdf_path.exists():
                pdf_path.unlink()
            if meta_path.exists():
                meta_path.unlink()
            if report_dir.exists():
                report_dir.rmdir()
        except Exception:
            pass


def test_async_pdf_save_task_records_failed_status_when_plan_resolution_raises_http_exception(monkeypatch):
    from fastapi import HTTPException
    import main as api_main

    task_state = {}
    task_id = 'async_task_resolution_fail'

    monkeypatch.setattr(api_main, 'redis_client', object())
    monkeypatch.setattr(api_main, '_new_task_id', lambda: task_id)

    def fake_task_set(tid, patch):
        cur = task_state.get(tid, {}).copy()
        cur.update(patch)
        task_state[tid] = cur

    monkeypatch.setattr(api_main, '_task_set', fake_task_set)
    monkeypatch.setattr(api_main, '_task_get', lambda tid: task_state.get(tid))
    monkeypatch.setattr(api_main, '_resolve_pdf_plan_input', lambda *_args, **_kwargs: (_ for _ in ()).throw(HTTPException(status_code=422, detail='async resolve boom')))

    class _ImmediateThread:
        def __init__(self, *args, target=None, daemon=None, **kwargs):
            self._target = target if callable(target) else None
        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(api_main.threading, 'Thread', _ImmediateThread)

    class _FrozenNow:
        @staticmethod
        def now():
            class _Stamp:
                @staticmethod
                def isoformat(timespec: str = 'seconds'):
                    return '2026-03-16T22:56:00'
            return _Stamp()

    monkeypatch.setattr(api_main, 'datetime', _FrozenNow)

    response = api_main.start_pdf_save_task({'payload': {'targetYield': 900}})
    assert response.status_code == 200

    state = task_state[task_id]
    assert state['status'] == 'FAILED'
    assert state['progress'] == 100
    assert state['message'] == '任务失败'
    assert state['error'] == 'async resolve boom'
    assert state['end_time'] == '2026-03-16T22:56:00'



def test_async_pdf_save_task_records_failed_status_when_normalize_raises_generic_exception(monkeypatch):
    import main as api_main
    import plan_normalization

    task_state = {}
    task_id = 'async_task_normalize_fail'

    monkeypatch.setattr(api_main, 'redis_client', object())
    monkeypatch.setattr(api_main, '_new_task_id', lambda: task_id)

    def fake_task_set(tid, patch):
        cur = task_state.get(tid, {}).copy()
        cur.update(patch)
        task_state[tid] = cur

    monkeypatch.setattr(api_main, '_task_set', fake_task_set)
    monkeypatch.setattr(api_main, '_task_get', lambda tid: task_state.get(tid))
    monkeypatch.setattr(api_main, '_resolve_pdf_plan_input', lambda *_args, **_kwargs: ({'summary': {}, 'tables': {}, 'original_input': {}}, {}))
    monkeypatch.setattr(plan_normalization, 'normalize_for_pdf', lambda plan: None)
    monkeypatch.setattr(plan_normalization, 'normalize_for_pdf_strict', lambda plan, payload=None: (_ for _ in ()).throw(ValueError('async normalize boom')))

    class _ImmediateThread:
        def __init__(self, *args, target=None, daemon=None, **kwargs):
            self._target = target if callable(target) else None
        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(api_main.threading, 'Thread', _ImmediateThread)

    class _FrozenNow:
        @staticmethod
        def now():
            class _Stamp:
                @staticmethod
                def isoformat(timespec: str = 'seconds'):
                    return '2026-03-16T22:57:00'
            return _Stamp()

    monkeypatch.setattr(api_main, 'datetime', _FrozenNow)

    response = api_main.start_pdf_save_task({'payload': {'targetYield': 900}})
    assert response.status_code == 200

    state = task_state[task_id]
    assert state['status'] == 'FAILED'
    assert state['progress'] == 100
    assert state['message'] == '任务失败'
    assert state['error'] == 'async normalize boom'
    assert state['end_time'] == '2026-03-16T22:57:00'


def test_async_pdf_save_task_marks_failed_when_pdf_renderer_raises(monkeypatch):
    import main as api_main
    import plan_normalization

    task_state = {}
    task_id = 'async_task_pdf_render_fail'

    monkeypatch.setattr(api_main, 'redis_client', object())
    monkeypatch.setattr(api_main, '_new_task_id', lambda: task_id)

    def fake_task_set(tid, patch):
        cur = task_state.get(tid, {}).copy()
        cur.update(patch)
        task_state[tid] = cur

    monkeypatch.setattr(api_main, '_task_set', fake_task_set)
    monkeypatch.setattr(api_main, '_task_get', lambda tid: task_state.get(tid))
    monkeypatch.setattr(api_main, '_resolve_pdf_plan_input', lambda *_args, **_kwargs: ({'summary': {}, 'tables': {}, 'original_input': {}}, {}))
    monkeypatch.setattr(plan_normalization, 'normalize_for_pdf', lambda plan: None)
    monkeypatch.setattr(plan_normalization, 'normalize_for_pdf_strict', lambda plan, payload=None: None)
    monkeypatch.setattr(api_main, 'generate_pdf_report', lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError('pdf engine boom')))

    class _ImmediateThread:
        def __init__(self, *args, target=None, daemon=None, **kwargs):
            self._target = target if callable(target) else None
        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(api_main.threading, 'Thread', _ImmediateThread)

    class _FrozenNow:
        @staticmethod
        def now():
            class _Stamp:
                @staticmethod
                def isoformat(timespec: str = 'seconds'):
                    return '2026-03-16T22:58:00'
                @staticmethod
                def strftime(fmt: str):
                    return '20260316_225800'
            return _Stamp()

    monkeypatch.setattr(api_main, 'datetime', _FrozenNow)

    response = api_main.start_pdf_save_task({'payload': {'targetYield': 900}})
    assert response.status_code == 200

    state = task_state[task_id]
    assert state['status'] == 'FAILED'
    assert state['progress'] == 100
    assert state['message'] == '任务失败'
    assert state['error'] == 'pdf engine boom'
    assert state['end_time'] == '2026-03-16T22:58:00'
    assert state.get('result') is None


def test_reports_list_filters_directory_artifacts_sorts_desc_and_supports_aliases():
    import os
    import time
    from pathlib import Path
    from fastapi.testclient import TestClient
    import main as api_main

    client = TestClient(api_main.app)
    base = Path(api_main.__file__).resolve().parent
    output_root = base / 'resources' / 'output'

    older_id = 'report_older_case'
    newer_id = 'report_newer_case'
    invalid_id = 'report_invalid_case'

    older_dir = output_root / older_id
    newer_dir = output_root / newer_id
    invalid_dir = output_root / invalid_id

    older_pdf = older_dir / 'result_plan.pdf'
    newer_pdf = newer_dir / 'result_plan.pdf'
    older_meta = older_dir / 'result.json'
    newer_meta = newer_dir / 'result.json'

    try:
        older_dir.mkdir(parents=True, exist_ok=True)
        newer_dir.mkdir(parents=True, exist_ok=True)
        invalid_dir.mkdir(parents=True, exist_ok=True)

        older_pdf.write_bytes(b'%PDF-1.4\n%older\n')
        newer_pdf.write_bytes(b'%PDF-1.4\n%newer\n')
        older_meta.write_text(api_main.json.dumps({'report_id': older_id}), encoding='utf-8')
        newer_meta.write_text(api_main.json.dumps({'report_id': newer_id}), encoding='utf-8')
        (invalid_dir / 'result.json').write_text(api_main.json.dumps({'report_id': invalid_id}), encoding='utf-8')

        now = time.time()
        os.utime(older_pdf, (now - 100, now - 100))
        os.utime(newer_pdf, (now, now))

        resp = client.get('/v1/reports')
        assert resp.status_code == 200, resp.text
        items = resp.json()
        report_ids = [item['report_id'] for item in items]

        assert newer_id in report_ids
        assert older_id in report_ids
        assert invalid_id not in report_ids
        assert report_ids.index(newer_id) < report_ids.index(older_id)

        newer_item = next(item for item in items if item['report_id'] == newer_id)
        assert newer_item == {
            'report_id': newer_id,
            'pdf': f'/api/v1/reports/{newer_id}',
            'meta': f'/api/v1/reports/{newer_id}/meta',
            'pdf_compat': f'/api/api/v1/reports/{newer_id}',
            'meta_compat': f'/api/api/v1/reports/{newer_id}/meta',
            'pdf_legacy': f'/v1/reports/{newer_id}',
            'meta_legacy': f'/v1/reports/{newer_id}/meta',
        }

        limited = client.get('/v1/reports?limit=1')
        assert limited.status_code == 200
        limited_items = limited.json()
        assert len(limited_items) == 1
        assert limited_items[0]['report_id'] == newer_id

        api_alias = client.get('/api/v1/reports?limit=1')
        assert api_alias.status_code == 200
        assert api_alias.json()[0]['report_id'] == newer_id

        legacy_alias = client.get('/reports?limit=1')
        assert legacy_alias.status_code == 200
        assert legacy_alias.json()[0]['report_id'] == newer_id
    finally:
        for path in [older_pdf, newer_pdf, older_meta, newer_meta, invalid_dir / 'result.json']:
            try:
                if path.exists():
                    path.unlink()
            except Exception:
                pass
        for path in [older_dir, newer_dir, invalid_dir]:
            try:
                if path.exists():
                    path.rmdir()
            except Exception:
                pass


def test_direct_download_endpoints_return_memory_read_responses_and_404_json():
    from pathlib import Path
    from fastapi.testclient import TestClient
    import main as api_main

    client = TestClient(api_main.app)
    base = Path(api_main.__file__).resolve().parent
    report_id = 'direct_download_case'
    report_dir = base / 'resources' / 'output' / report_id
    pdf_path = report_dir / 'result_plan.pdf'
    meta_path = report_dir / 'result.json'

    try:
        report_dir.mkdir(parents=True, exist_ok=True)
        pdf_path.write_bytes(b'%PDF-1.4\n%direct\n')
        meta_path.write_text('{"report_id":"direct_download_case"}', encoding='utf-8')

        pdf_resp = client.get(f'/api/download/pdf/{report_id}')
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers['content-type'].startswith('application/pdf')
        assert 'inline; filename=prescription_direct_download_case.pdf' == pdf_resp.headers['content-disposition']
        assert pdf_resp.headers['access-control-allow-origin'] == '*'
        assert pdf_resp.content.startswith(b'%PDF-1.4')

        json_resp = client.get(f'/api/download/json/{report_id}')
        assert json_resp.status_code == 200
        assert json_resp.headers['content-type'].startswith('application/json')
        assert json_resp.headers['content-disposition'] == 'inline; filename=prescription_direct_download_case.json'
        assert json_resp.headers['access-control-allow-origin'] == '*'
        assert json_resp.json()['report_id'] == report_id

        missing_pdf = client.get('/api/download/pdf/not_exists_case')
        assert missing_pdf.status_code == 404
        assert missing_pdf.json()['detail'] == 'PDF 文件未找到，请检查后台生成情况。'

        missing_json = client.get('/api/download/json/not_exists_case')
        assert missing_json.status_code == 404
        assert missing_json.json()['detail'] == 'JSON 文件未找到。'
    finally:
        for path in [pdf_path, meta_path]:
            try:
                if path.exists():
                    path.unlink()
            except Exception:
                pass
        try:
            if report_dir.exists():
                report_dir.rmdir()
        except Exception:
            pass


def test_async_pdf_save_task_injects_config_driven_pdf_metadata_from_payload(monkeypatch):
    from pathlib import Path
    import main as api_main

    task_state = {}
    task_id = 'async_task_pdf_metadata_mapping'
    report_uuid = 'c0ffee'
    report_prefix = '20260317_101500'
    report_id = f'{report_prefix}_{report_uuid}'
    project_base = Path(api_main.__file__).resolve().parent
    report_dir = project_base / 'resources' / 'output' / report_id
    pdf_path = report_dir / 'result_plan.pdf'
    meta_path = report_dir / 'result.json'

    monkeypatch.setattr(api_main, 'redis_client', object())
    monkeypatch.setattr(api_main, '_new_task_id', lambda: task_id)

    def fake_task_set(tid, patch):
        cur = task_state.get(tid, {}).copy()
        cur.update(patch)
        task_state[tid] = cur

    monkeypatch.setattr(api_main, '_task_set', fake_task_set)
    monkeypatch.setattr(api_main, '_task_get', lambda tid: task_state.get(tid))

    class _ImmediateThread:
        def __init__(self, *args, target=None, daemon=None, **kwargs):
            self._target = target if callable(target) else None
        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(api_main.threading, 'Thread', _ImmediateThread)

    class _FrozenNow:
        @staticmethod
        def now():
            class _Stamp:
                @staticmethod
                def strftime(fmt: str):
                    return report_prefix
                @staticmethod
                def isoformat(timespec: str = 'seconds'):
                    return f'{report_prefix[:4]}-{report_prefix[4:6]}-{report_prefix[6:8]}T10:15:00'
            return _Stamp()

    monkeypatch.setattr(api_main, 'datetime', _FrozenNow)
    monkeypatch.setattr(api_main.uuid, 'uuid4', lambda: type('_U', (), {'hex': report_uuid})())
    monkeypatch.setattr(api_main, 'generate_pdf_report', lambda plan, path, strict=False: Path(path).write_bytes(b'%PDF-1.4\n%fake\n'))

    payload = {
        'plan_json': {
            'summary': {
                '栽培品种': '映射测试品种',
                '目标产量_kg每亩': 900,
                '预测产量_kg每亩': 820,
                '播种期': '2026-03-01',
                'recommended_N_final_kg_ha': 150,
            },
            'tables': {
                '基准信息': {},
                '播种信息': {},
                '气象数据': {'digest': {'rain_total_mm': 88.8}},
                '肥料施用': {
                    'totals_kg_mu': {'N': 10, 'P2O5': 5, 'K2O': 5},
                    'phase_split_kg_mu': {
                        'N': {'基施': 4, '分蘖肥': 3.5, '穗肥': 2.5},
                        'P2O5': {'基施': 2, '分蘖肥': 1.75, '穗肥': 1.25},
                        'K2O': {'基施': 2, '分蘖肥': 1.75, '穗肥': 1.25},
                    },
                },
                '水分管理': {'growth_stage_water': {'total_irrigation_mm': 5}},
                '产量与构成': {
                    '有效穗数_穗每平方米': 280,
                    '每穗粒数_粒每穗': 120,
                    '结实率': 0.9,
                    '千粒重_g每1000粒': 25,
                    '亩穗数_万每亩': 18.6,
                    '组成法预测产量_kg每亩': 500,
                    '预测产量_kg每亩': 820,
                    '应激调整后预测产量_kg每亩': 780,
                    '基本苗数_株每平方米': 25,
                    '结实率_%': 90,
                },
            },
            'weather': {'daily': [{'rain_mm': 1.0}, {'rain_mm': 2.0}]},
            'recommendations': {},
            'diagnostics': {},
            'original_input': {'targetYield': 900},
        },
        'payload': {
            'location': '上海崇明',
            'decisionField': '一号田',
            'weatherStartYear': '常年',
            'prevCrop': '小麦',
            'prevHarvestPeriod': '05/28',
            'soilOrganicMatter': 28.5,
            'soilTotalN': 1.8,
            'soilAlkaliN': 145,
            'soilAvailableP': 32,
            'soilAvailableK': 118,
            'plantingMethod': '机插',
            'breedingMethod': '机插穴盘育秧',
            'transplantLeafAge': 3.5,
            'sowingDepth': 2.2,
            'strawReturn': '2/3还田',
            'organicFertilizerType': '商品有机肥',
            'latitude': '31.2',
            'longitude': '121.4',
            'targetYield': 900,
            'plantingVariety': '映射测试品种',
            'actualSowingDate': '2026-03-01',
        },
    }

    try:
        response = api_main.start_pdf_save_task(payload)
        assert response.status_code == 200
        state = task_state[task_id]
        assert state['status'] == 'SUCCESS'

        meta = api_main.json.loads(meta_path.read_text(encoding='utf-8'))
        base = meta['plan']['tables']['基准信息']
        sow = meta['plan']['tables']['播种信息']

        assert base['地块/田块名称'] == '一号田'
        assert base['地点(区县/乡镇)'] == '上海崇明'
        assert base['年型'] == '常年'
        assert base['前茬作物'] == '小麦'
        assert base['前茬收获期(月/日)'] == '05/28'
        assert base['有效磷含量(mg/kg)'] == 32
        assert sow['种植方式'] == '机插'
        assert sow['移栽叶龄'] == 3.5
    finally:
        try:
            if pdf_path.exists():
                pdf_path.unlink()
            if meta_path.exists():
                meta_path.unlink()
            if report_dir.exists():
                report_dir.rmdir()
        except Exception:
            pass

