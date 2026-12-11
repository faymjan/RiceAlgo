from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PAGES = {
    "rgb": ROOT / "rgb_fertilizer" / "web" / "index.html",
    "m3m": ROOT / "uav_multispectral_fertilizer" / "web" / "index.html",
    "satellite": ROOT / "satellite_fertilizer" / "web" / "index.html",
}


def _page(name: str) -> str:
    return PAGES[name].read_text(encoding="utf-8")


def test_product_baseline_has_an_adjacent_explicit_unit_selector_and_dual_unit_hint():
    for name in PAGES:
        page = _page(name)
        assert 'name="viewport" content="width=device-width, initial-scale=1.0"' in page, name
        assert "基准施肥量（商品肥）" in page, name
        assert "商品肥单位" in page, name
        assert 'id="fertilizer_rate_unit"' in page, name
        assert '<option value="KG_PER_MU">公斤/亩</option>' in page, name
        assert '<option value="KG_PER_HA">公斤/公顷</option>' in page, name
        assert 'id="baseFertilizerUnitHint"' in page, name
        assert "function updateBaseFertilizerUnitHint()" in page, name
        assert "商品肥基准：${value.toFixed(2)}" in page, name
        assert "alternateValue.toFixed(2)" in page, name
        assert "fromUnit === 'KG_PER_MU' ? value * 15 : value / 15" in page, name
        view_body = page.split("function updateFertilizerControlView()", 1)[1]
        assert "updateBaseFertilizerUnitHint();" in view_body, name


def test_m3m_keeps_pure_nitrogen_distinct_from_product_baseline():
    page = _page("m3m")
    assert "基准施氮量 Ns (纯氮 kg/ha)" in page
    assert "基准施肥量（商品肥）" in page


def test_rgb_labels_ns_as_pure_nitrogen_kg_per_hectare():
    page = _page("rgb")

    assert '<label for="Ns">基准施氮量 Ns (纯氮 kg/ha)</label>' in page


def test_spatial_pages_use_one_visible_ns_unit_and_custom_range_term():
    assert "基准施氮量 Ns (纯氮 kg/ha)" in _page("rgb")
    assert "基准施氮量 Ns (纯氮 kg/ha)" in _page("m3m")
    assert "目标施氮量 Ns (纯氮 kg/ha)" in _page("satellite")
    for name in PAGES:
        assert "自定义范围" in _page(name), name


def test_auto_visibility_follows_existing_algorithm_contract():
    rgb = _page("rgb")
    m3m = _page("m3m")
    satellite = _page("satellite")

    assert "enabled ? 'block' : 'none'" in rgb
    assert "算法自动推荐最终商品肥施用量（公斤/亩）" in rgb
    assert "fields.style.display = isUserRange ? 'block' : 'none'" in m3m
    assert "最终商品肥施用范围（公斤/亩）" in m3m
    assert "customDoseRangeFieldsEl.style.display = (enabled || baselineMode === 'product_rate') ? 'block' : 'none'" in satellite
    assert "const RProductKgMu = R_product / (displayUnit === 'KG_PER_HA' ? 15 : 1)" in satellite
    assert "自动推荐最终商品肥施用量（公斤/亩）" in satellite


def test_rgb_dose_control_layout_matches_multispectral_structure():
    rgb = _page("rgb")
    m3m = _page("m3m")

    for class_name in (
        "dose-control-toggle",
        "dose-control-hint",
        "dose-range-fields",
        "dose-range-grid",
        "baseline-product-rate-row",
        "dose-range-error",
    ):
        assert class_name in rgb, class_name
        assert f".{class_name}" in rgb, class_name
        assert f".{class_name}" in m3m, class_name

    assert 'for="customDoseRangeToggle"' in rgb
    assert 'role="alert"' in rgb


def test_rgb_auto_keeps_product_baseline_and_unit_visible_without_submitting_override():
    rgb = _page("rgb")

    baseline_position = rgb.index('id="baselineDoseFields"')
    base_input_position = rgb.index('id="base_fertilizer_rate"')
    custom_fields_position = rgb.index('id="customDoseRangeFields"')
    assert baseline_position < base_input_position < custom_fields_position
    assert 'class="dose-range-baseline"' in rgb
    assert "AUTO 不提交该值" in rgb
    assert "toggleDoseRangeControl();" in rgb.split("DOMContentLoaded", 1)[1]

    auto_branch = rgb.split("if (!enabled) return true;", 1)[0].rsplit(
        "function appendDoseControl", 1
    )[-1]
    assert "fd.set('dose_control_mode', enabled ? 'USER_RANGE' : 'AUTO')" in auto_branch
    assert "fd.delete('min_rate_kg_per_mu')" in auto_branch
    assert "fd.delete('max_rate_kg_per_mu')" in auto_branch
