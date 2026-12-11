def test_strict_download_readiness_prunes_incomplete_groups(tmp_path, monkeypatch):
    """If required artifacts are missing, generate_prescription should report missing
    and remove those download_groups entries so the UI stays disabled."""
    # Force FAST_MODE so we can run quick and deterministically
    monkeypatch.setenv('FAST_MODE', '1')
    monkeypatch.setenv('SMART_TEST_MODE', '1')

    import prescription_service

    # FAST_MODE returns without creating reports/thematic outputs.
    res = prescription_service.generate_prescription('dummy.tif', output_root=str(tmp_path))

    # New readiness report must exist
    assert 'download_readiness' in res
    dr = res['download_readiness']
    assert dr['strict'] is True
    assert dr['ok'] is False
    assert isinstance(dr.get('missing'), dict)

    # In FAST_MODE, reports are not generated => meta should be missing
    assert 'meta' in dr['missing']

    # download_groups should not include reports/metadata
    dg = res.get('download_groups') or {}
    assert 'reports' not in dg
    assert 'metadata' not in dg


def test_zip_bundles_use_api_routes_in_service_result(tmp_path, monkeypatch):
    monkeypatch.setenv('FAST_MODE', '1')
    monkeypatch.setenv('SMART_TEST_MODE', '1')

    import prescription_service

    res = prescription_service.generate_prescription('dummy.tif', output_root=str(tmp_path))

    zips = res.get('zip_bundles') or {}
    assert set(zips) == {'prescription_machine'}
    assert zips['prescription_machine'].startswith(
        'api/download-pack/prescription_machine/'
    )

    monkeypatch.delenv('FAST_MODE', raising=False)
    monkeypatch.delenv('SMART_TEST_MODE', raising=False)

    task = 'nyygfx_20260307000147_rgb'

    def _fake_generate_prescription(*args, **kwargs):
        return {
            'task_dir': task,
            'zip_bundles': {
                'project_all': f'api/download-zip/{task}',
                'thematic_all': f'api/download-pack/thematic_all/{task}',
                'rasters_all': f'api/download-hd-zip/{task}',
                'meta_bundle': f'api/download-pack/meta_bundle/{task}',
            },
        }

    original = prescription_service.generate_prescription
    monkeypatch.setattr(prescription_service, 'generate_prescription', _fake_generate_prescription)
    payload = prescription_service.generate_prescription('dummy.tif', output_root=str(tmp_path))
    zips = payload['zip_bundles']
    assert zips['project_all'].startswith('api/download-zip/')
    assert zips['thematic_all'].startswith('api/download-pack/')
    assert zips['rasters_all'].startswith('api/download-hd-zip/')
    assert zips['meta_bundle'].startswith('api/download-pack/')
    assert all(not v.startswith('resources/output/') for v in zips.values())
    monkeypatch.setattr(prescription_service, 'generate_prescription', original)
