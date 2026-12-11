import io

import pytest

import web_app


def _capture_enqueue(monkeypatch):
    captured = {}

    def fake_enqueue_generate_prescription(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(web_app, 'enqueue_generate_prescription', fake_enqueue_generate_prescription)
    return captured


def test_start_prescription_defaults_to_auto_and_ignores_residual_range(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(tmp_path / 'input'))
    captured = _capture_enqueue(monkeypatch)

    response = client.post(
        '/api/start-prescription',
        files={'image': ('field.tif', io.BytesIO(b'fake'), 'image/tiff')},
        data={
            'dose_min_jin_mu': 'not-a-number',
            'dose_max_jin_mu': '-100',
        },
    )

    assert response.status_code == 200
    params = captured['params']
    assert params['dose_control_mode'] == 'AUTO'
    assert params['dose_min_kg_per_mu'] is None
    assert params['dose_max_kg_per_mu'] is None


def test_start_prescription_user_range_is_normalized_into_task_payload(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(tmp_path / 'input'))
    captured = _capture_enqueue(monkeypatch)

    response = client.post(
        '/api/start-prescription',
        files={'image': ('field.tif', io.BytesIO(b'fake'), 'image/tiff')},
        data={
            'dose_control_mode': 'USER_RANGE',
            'min_kg_per_mu': '8.1',
            'max_kg_per_mu': '9.75',
        },
    )

    assert response.status_code == 200
    params = captured['params']
    assert params['dose_control_mode'] == 'USER_RANGE'
    assert params['dose_min_kg_per_mu'] == pytest.approx(8.1)
    assert params['dose_max_kg_per_mu'] == pytest.approx(9.75)


@pytest.mark.parametrize(
    ('minimum', 'maximum'),
    [
        ('20', '18'),
        ('-1', '18'),
        ('nan', '18'),
        ('16', 'inf'),
    ],
)
def test_start_prescription_rejects_invalid_user_range(
    client, monkeypatch, tmp_path, minimum, maximum,
):
    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(tmp_path / 'input'))
    captured = _capture_enqueue(monkeypatch)

    response = client.post(
        '/api/start-prescription',
        files={'image': ('field.tif', io.BytesIO(b'fake'), 'image/tiff')},
        data={
            'dose_control_mode': 'USER_RANGE',
            'min_kg_per_mu': minimum,
            'max_kg_per_mu': maximum,
        },
    )

    assert response.status_code == 400
    assert response.json()['code'] == 'PARAM_INVALID'
    assert captured == {}


def test_multifiles_entry_forwards_user_range(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(tmp_path / 'input'))
    captured = _capture_enqueue(monkeypatch)

    def fake_merge(_paths, output_path):
        with open(output_path, 'wb') as stream:
            stream.write(b'merged')
        return output_path, ['R', 'G', 'RE', 'NIR']

    monkeypatch.setattr('file_utils.merge_single_bands_to_multiband', fake_merge)
    files = [
        ('files', ('plot_Red.tif', io.BytesIO(b'R'), 'image/tiff')),
        ('files', ('plot_Green.tif', io.BytesIO(b'G'), 'image/tiff')),
        ('files', ('plot_RedEdge.tif', io.BytesIO(b'RE'), 'image/tiff')),
        ('files', ('plot_NIR.tif', io.BytesIO(b'NIR'), 'image/tiff')),
    ]
    response = client.post(
        '/api/start-prescription-multifiles',
        files=files,
        data={
            'dose_control_mode': 'USER_RANGE',
            'min_kg_per_mu': '8.1',
            'max_kg_per_mu': '9.75',
        },
    )

    assert response.status_code == 200
    params = captured['params']
    assert params['dose_control_mode'] == 'USER_RANGE'
    assert params['dose_min_kg_per_mu'] == pytest.approx(8.1)
    assert params['dose_max_kg_per_mu'] == pytest.approx(9.75)


def test_path_entry_forwards_algorithm_and_user_range_params(client, monkeypatch, tmp_path):
    output_base = tmp_path / 'outputs'
    output_base.mkdir()
    input_path = tmp_path / 'input.tif'
    input_path.write_bytes(b'fake')
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(output_base))
    monkeypatch.setattr(
        web_app,
        'ALLOWED_BASES',
        web_app._normalize_whitelist([str(tmp_path)]),
    )
    captured = _capture_enqueue(monkeypatch)

    response = client.post(
        '/api/start-prescription-path',
        json={
            'input_file_path': str(input_path),
            'fertilizer_type': 'urea',
            'Ns': 70,
            'DAT': 55,
            'levels': 3,
            'band_order': 'R,G,RE,NIR',
            'dose_control_mode': 'USER_RANGE',
            'min_kg_per_mu': 8.1,
            'max_kg_per_mu': 9.75,
        },
    )

    assert response.status_code == 200
    params = captured['params']
    assert params['Ns'] == pytest.approx(70.0)
    assert params['DAT'] == 55
    assert params['levels'] == 3
    assert params['band_order'] == 'R,G,RE,NIR'
    assert params['dose_control_mode'] == 'USER_RANGE'
    assert params['dose_min_kg_per_mu'] == pytest.approx(8.1)
    assert params['dose_max_kg_per_mu'] == pytest.approx(9.75)


def test_start_prescription_legacy_jin_input_is_converted_once(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(tmp_path / 'input'))
    captured = _capture_enqueue(monkeypatch)

    response = client.post(
        '/api/start-prescription',
        files={'image': ('field.tif', io.BytesIO(b'fake'), 'image/tiff')},
        data={
            'dose_control_mode': 'USER_RANGE',
            'dose_min_jin_mu': '16.2',
            'dose_max_jin_mu': '19.5',
        },
    )

    assert response.status_code == 200
    assert captured['params']['dose_min_kg_per_mu'] == pytest.approx(8.1)
    assert captured['params']['dose_max_kg_per_mu'] == pytest.approx(9.75)
    assert 'dose_min_jin_mu' not in captured['params']


def test_start_prescription_conflicting_unit_inputs_fail_closed(client, monkeypatch, tmp_path):
    monkeypatch.setattr(web_app, 'INPUT_BASE_STR', str(tmp_path / 'input'))
    captured = _capture_enqueue(monkeypatch)

    response = client.post(
        '/api/start-prescription',
        files={'image': ('field.tif', io.BytesIO(b'fake'), 'image/tiff')},
        data={
            'dose_control_mode': 'USER_RANGE',
            'min_kg_per_mu': '8.1',
            'max_kg_per_mu': '9.75',
            'dose_min_jin_mu': '20',
            'dose_max_jin_mu': '24',
        },
    )

    assert response.status_code == 400
    assert response.json()['code'] == 'PARAM_INVALID'
    assert captured == {}
