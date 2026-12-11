from pathlib import Path
import re
import shutil
import subprocess

import pytest


INDEX_HTML = Path(__file__).resolve().parents[1] / "web" / "index.html"
RESULT_CARD_JS = Path(__file__).resolve().parents[2] / "algorithm_runtime" / "web" / "fertilizer_result_card.js"


def _page() -> str:
    return INDEX_HTML.read_text(encoding="utf-8")


def _result_card() -> str:
    return RESULT_CARD_JS.read_text(encoding="utf-8")


def test_user_dose_range_controls_default_to_auto_stage():
    page = _page()

    assert 'id="customDoseRangeToggle"' in page
    toggle_markup = page.split('id="customDoseRangeToggle"', 1)[0].rsplit("<input", 1)[-1]
    assert "checked" not in toggle_markup
    assert "系统根据多光谱长势与当前生育期自动确定最终商品肥施用范围（公斤/亩）。" in page
    assert "toggleDoseRangeControl();" in page
    assert "DOSE_CONTROL_AUTO_STAGE = 'AUTO'" in page
    assert "DOSE_CONTROL_USER_RANGE = 'USER_RANGE'" in page
    assert "function initializeDoseControl()" in page
    assert "initializeDoseControl();" in page
    assert "localStorage" not in page
    assert "sessionStorage" not in page


def test_user_dose_range_fields_are_product_dose_and_conditionally_visible():
    page = _page()

    assert "施肥参数" in page
    assert "自定义范围" in page
    assert 'id="base_fertilizer_rate"' in page
    assert 'id="fertilizer_rate_unit"' in page
    assert '<option value="KG_PER_MU">公斤/亩</option>' in page
    assert '<option value="KG_PER_HA">公斤/公顷</option>' in page
    assert 'id="fertilizer_control_method"' in page
    assert '<option value="ABSOLUTE_RANGE">施肥量范围</option>' in page
    assert '<option value="RELATIVE_PERCENT">相对基准比例</option>' in page
    assert 'id="lower_adjustment_percent"' in page
    assert 'id="upper_adjustment_percent"' in page
    assert 'id="min_rate_kg_per_mu"' in page
    assert 'id="max_rate_kg_per_mu"' in page
    assert "最低商品肥施用量（公斤/亩）" in page
    assert "最高商品肥施用量（公斤/亩）" in page
    assert "自定义范围只归一为现有 USER_RANGE" in page
    assert "系统仍根据多光谱影像长势决定不同区域的相对高低施肥。" in page
    assert "当前自定义执行范围覆盖算法自动阶段范围。" in page
    assert "fields.style.display = isUserRange ? 'block' : 'none'" in page
    assert "minEl.disabled = !isUserRange" in page
    assert "maxEl.disabled = !isUserRange" in page


def test_user_dose_range_frontend_validation_and_payload_contract():
    page = _page()

    assert "Number.isFinite(minimum)" in page
    assert "Number.isFinite(maximum)" in page
    assert "minimum < 0 || maximum <= 0 || minimum > maximum" in page
    assert "base <= 0" in page
    assert "down < 0 || down >= 100 || up < 0" in page
    assert "unit === 'KG_PER_HA' ? 1 / 15 : 1" in page
    assert "fd.set('dose_control_mode', mode)" in page
    assert "fd.set('min_rate_kg_per_mu', validation.minRaw)" in page
    assert "fd.set('max_rate_kg_per_mu', validation.maxRaw)" in page

    # AUTO_STAGE explicitly deletes stale values instead of submitting a hidden override.
    assert "fd.delete('dose_min_jin_mu')" in page
    assert "fd.delete('dose_max_jin_mu')" in page
    auto_branch = page.split("if (mode === DOSE_CONTROL_AUTO_STAGE)", 1)[1]
    assert "return true;" in auto_branch


def test_restore_auto_clears_and_disables_user_range():
    page = _page()

    assert 'id="restoreAutoDoseRange"' in page
    assert "恢复算法自动范围" in page
    assert "function restoreAutoDoseControl()" in page
    restore_body = page.split("function restoreAutoDoseControl()", 1)[1].split(
        "function syncDoseControlFormData", 1
    )[0]
    assert "toggle.checked = false" in restore_body
    assert "minEl.value = ''" in restore_body
    assert "maxEl.value = ''" in restore_body
    assert "lastFormData.set('dose_control_mode', DOSE_CONTROL_AUTO_STAGE)" in restore_body
    assert "lastFormData.delete('min_rate_kg_per_mu')" in restore_body
    assert "lastFormData.delete('max_rate_kg_per_mu')" in restore_body


def test_result_view_displays_mode_requested_actual_average_and_rates():
    page = _page()
    shared = _result_card()

    assert 'id="doseControlResult"' in page
    assert "metadata?.dose_control" in page
    assert "FertilizerResultCard.render(container, model)" in page
    assert "doseControl?.machine_execution" in page
    assert "finalMachine.unique_valid_values_kg_mu" in page
    assert "施肥量控制" in shared
    assert "用户允许范围" in shared
    assert "实际输出范围" in shared
    assert "平均执行量" in shared
    assert "执行档位" in shared
    assert "['低施', '中施', '高施']" in shared
    assert "用户设定的施肥量范围" in shared
    assert "actual?.level_rates_kg_per_mu" in page


def test_result_and_machine_download_distinguish_internal_and_dji_units():
    page = _page()
    shared = _result_card()

    assert "internalUnitText: '纯氮农学量使用 kg N/ha，商品肥处方计算使用 kg product/ha'" in page
    assert "处方图与 DJI 农机执行：公斤/亩" in shared
    assert "isMachineExecutionPackage: true" in page
    assert "if (primary.isMachineExecutionPackage)" in page
    assert "machineUnitHint.className = 'machine-dose-unit-hint'" in page
    assert "该农机包的像元剂量单位为 kg/亩。" in page


def test_user_range_uses_canonical_kg_mu_ui_and_result_fields():
    page = _page()
    shared = _result_card()

    assert "function formatKgMu(value)" in page
    assert "'用户允许范围'" in shared
    assert "requested.min_kg_mu" in shared
    assert "actual?.min_kg_per_mu" in page
    assert "function formatRange(minKgMu, maxKgMu, displayUnit)" in shared
    assert "formatRange(model.requestedMinKgMu, model.requestedMaxKgMu" in shared
    assert "formatRange(model.actualMinKgMu, model.actualMaxKgMu" in shared
    assert "公斤/公顷" in shared


def test_default_custom_values_are_not_submitted_while_auto_is_active():
    page = _page()

    assert 'id="min_rate_kg_per_mu"' in page and 'value="9"' in page
    assert 'id="max_rate_kg_per_mu"' in page and 'value="15"' in page
    auto_branch = page.split("if (mode === DOSE_CONTROL_AUTO_STAGE)", 1)[1]
    assert "return true;" in auto_branch
    assert "fd.delete('min_rate_kg_per_mu')" in page
    assert "fd.delete('max_rate_kg_per_mu')" in page


def test_embedded_javascript_is_syntax_valid():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")

    scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", _page(), flags=re.DOTALL)
    inline_scripts = [script for script in scripts if script.strip()]
    assert inline_scripts
    for script in inline_scripts:
        completed = subprocess.run(
            [node, "--check", "-"],
            input=script.encode("utf-8"),
            capture_output=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr.decode("utf-8", errors="replace")
