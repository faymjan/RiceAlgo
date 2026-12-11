from pathlib import Path


def test_index_includes_coordinate_first_locator_panel():
    index_path = Path(__file__).resolve().parents[1] / 'web' / 'index.html'
    text = index_path.read_text(encoding='utf-8')

    map_marker = "const map = L.map('map'"

    assert map_marker in text
    assert 'data-locate-mode="coord"' in text
    assert 'id="locateCoordPanel" class="locate-panel active"' in text
    assert '粘贴：117.900000,34.026000' in text
    assert 'coordInput' in text
    assert 'locateByManualCoordinate' in text
    assert "scheduleLoadDistricts('中国', selProvince, [selCity, selDistrict, selStreet]);" in text
    assert 'loadDistrictsNow' in text
    assert '@media (max-width: 640px)' in text

