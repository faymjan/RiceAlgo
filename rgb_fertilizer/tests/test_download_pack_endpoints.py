import os
import zipfile

from fastapi.testclient import TestClient


def _make_dummy_task_dir(base_out: str, name: str) -> str:
    out_dir = os.path.join(base_out, name)
    os.makedirs(out_dir, exist_ok=True)
    # minimal files needed by group collections
    for fn in [
        'metadata.json',
        'analysis_report_rgb.pdf',
        'fertilizer_rgb.tif',
        'fertilizer_rgb.tfw',
        'fertilizer_rgb.prj',
        'rice_n_req_rgb.tif',
        'rice_n_req_rgb.tfw',
        'rice_n_req_rgb.prj',
        'rice_prescription_rgb.tif',
        'rice_prescription_rgb.tfw',
        'rice_prescription_rgb.prj',
        'rice_prescription_nitrogen_rgb.tif',
        'rice_prescription_nitrogen_rgb.tfw',
        'rice_prescription_nitrogen_rgb.prj',
        'agb_thematic_rgb.png',
    ]:
        p = os.path.join(out_dir, fn)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        # create a small placeholder file
        with open(p, 'wb') as f:
            f.write(b'0')

    return out_dir


def test_download_pack_endpoints_return_zip(tmp_path, monkeypatch):
    # Prepare an isolated output root
    base_out = tmp_path / 'resources' / 'output'
    base_out.mkdir(parents=True, exist_ok=True)

    # Patch web_app.DEFAULT_OUTPUT_ROOT to our tmp dir
    import web_app

    monkeypatch.setattr(web_app, 'DEFAULT_OUTPUT_ROOT', str(base_out))

    task = 'nyygfx_20260102000000'
    out_dir = _make_dummy_task_dir(str(base_out), task)

    client = TestClient(web_app.app)

    # 1) prescription_bundle
    r = client.get(f'/api/download-pack/prescription_bundle/{task}')
    assert r.status_code == 200
    ctype = (r.headers.get('content-type', '') or '').lower()
    assert ('zip' in ctype)
    zpath = tmp_path / 'a.zip'
    zpath.write_bytes(r.content)
    with zipfile.ZipFile(zpath) as z:
        names = set(z.namelist())
    assert 'metadata.json' in names
    assert 'fertilizer_rgb.tif' in names

    # 2) prescription_map_bundle
    r2 = client.get(f'/api/download-pack/prescription_map_bundle/{task}')
    assert r2.status_code == 200
    ctype2 = (r2.headers.get('content-type', '') or '').lower()
    assert ('zip' in ctype2)

    # 2.1) fertilizer_map bundle (focused fertilizer tif+tfw+prj)
    r2b = client.get(f'/api/download-pack/fertilizer_map/{task}')
    assert r2b.status_code == 200
    zpath2b = tmp_path / 'fertilizer_map.zip'
    zpath2b.write_bytes(r2b.content)
    with zipfile.ZipFile(zpath2b) as z:
        names2b = set(z.namelist())
    assert ('fertilizer_rgb.tif' in names2b) or ('rice_fertilizer_rgb.tif' in names2b)
    assert ('fertilizer_rgb.tfw' in names2b) or ('rice_fertilizer_rgb.tfw' in names2b)
    assert ('fertilizer_rgb.prj' in names2b) or ('rice_fertilizer_rgb.prj' in names2b)

    # 3) thematic_all
    r3 = client.get(f'/api/download-pack/thematic_all/{task}')
    assert r3.status_code == 200
    ctype3 = (r3.headers.get('content-type', '') or '').lower()
    assert ('zip' in ctype3)

    # 4) meta_bundle
    r4 = client.get(f'/api/download-pack/meta_bundle/{task}')
    assert r4.status_code == 200
    ctype4 = (r4.headers.get('content-type', '') or '').lower()
    assert ('zip' in ctype4)


def test_download_pack_empty_group_404(tmp_path, monkeypatch):
    base_out = tmp_path / 'resources' / 'output'
    base_out.mkdir(parents=True, exist_ok=True)

    import web_app

    monkeypatch.setattr(web_app, 'DEFAULT_OUTPUT_ROOT', str(base_out))

    task = 'nyygfx_20260102000001'
    out_dir = os.path.join(str(base_out), task)
    os.makedirs(out_dir, exist_ok=True)

    client = TestClient(web_app.app)

    # thematic_all should be empty -> 404 (instead of producing an empty/broken zip)
    r = client.get(f'/api/download-pack/thematic_all/{task}')
    assert r.status_code == 404


def test_zip_bundle_links_use_api_routes_and_are_downloadable(tmp_path, monkeypatch):
    base_out = tmp_path / 'resources' / 'output'
    base_out.mkdir(parents=True, exist_ok=True)

    import web_app
    import prescription_service

    monkeypatch.setattr(web_app, 'DEFAULT_OUTPUT_ROOT', str(base_out))

    task = 'nyygfx_20260307000147_rgb'
    _make_dummy_task_dir(str(base_out), task)

    def _fake_generate_prescription(*args, **kwargs):
        return {
            'output_dir': str(base_out / task),
            'fertilizer_n_tif': str(base_out / task / 'rice_n_req_rgb.tif'),
            'fertilizer_f_tif': str(base_out / task / 'fertilizer_rgb.tif'),
            'metadata': str(base_out / task / 'metadata.json'),
            'metadata_rel': f'resources/output/{task}/metadata.json',
            'level_raster_uint8': None,
            'stats': {},
            'fertilizer_plan': {},
            'thresholds': [],
            'task_dir': task,
            'zip_urls': {},
            'zip_bundles': {
                'project_all': f'api/download-zip/{task}',
                'thematic_all': f'api/download-pack/thematic_all/{task}',
                'rasters_all': f'api/download-hd-zip/{task}',
            },
            'download_groups': {},
            'download_readiness': {'strict': True, 'ok': True, 'missing': {}},
        }

    monkeypatch.setattr(prescription_service, 'generate_prescription', _fake_generate_prescription)

    payload = prescription_service.generate_prescription('dummy.tif')
    zips = payload['zip_bundles']
    assert zips['project_all'] == f'api/download-zip/{task}'
    assert zips['thematic_all'] == f'api/download-pack/thematic_all/{task}'
    assert zips['rasters_all'] == f'api/download-hd-zip/{task}'
    assert not zips['project_all'].startswith('resources/output/')

    client = TestClient(web_app.app)
    download_resp = client.get('/' + zips['project_all'])
    assert download_resp.status_code == 200
    assert 'zip' in (download_resp.headers.get('content-type', '') or '').lower()

    zpath = tmp_path / 'project_all.zip'
    zpath.write_bytes(download_resp.content)
    with zipfile.ZipFile(zpath) as z:
        names = set(z.namelist())
    assert 'metadata.json' in names
    assert 'fertilizer_rgb.tif' in names

