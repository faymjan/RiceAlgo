import os

from rx_service import publish_outputs


def test_publish_outputs_local_backend_returns_empty_urls(tmp_path, monkeypatch):
    monkeypatch.setenv('RX_STORAGE_BACKEND', 'local')
    sample = tmp_path / 'rx.tif'
    sample.write_bytes(b'abc')

    out = publish_outputs({'prescription_tif': str(sample)})
    assert out.get('backend') == 'local'
    assert out.get('urls') == {}
    assert os.path.exists(sample)

