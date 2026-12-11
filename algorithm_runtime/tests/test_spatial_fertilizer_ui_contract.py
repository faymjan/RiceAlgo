from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
PAGES = {
    "rgb": REPO_ROOT / "rgb_fertilizer" / "web" / "index.html",
    "m3m": REPO_ROOT / "uav_multispectral_fertilizer" / "web" / "index.html",
    "satellite": REPO_ROOT / "satellite_fertilizer" / "web" / "index.html",
}


@pytest.mark.parametrize("algorithm", tuple(PAGES))
def test_three_pages_expose_the_same_user_fertilizer_control(algorithm):
    page = PAGES[algorithm].read_text(encoding="utf-8")
    baseline_id = "R_product" if algorithm == "satellite" else "base_fertilizer_rate"
    for expected in (
        "施肥参数",
        "自定义范围",
        f'id="{baseline_id}"',
        'id="fertilizer_rate_unit"',
        'value="KG_PER_MU">公斤/亩',
        'value="KG_PER_HA">公斤/公顷',
        'id="fertilizer_control_method"',
        'value="ABSOLUTE_RANGE">施肥量范围',
        'value="RELATIVE_PERCENT">相对基准比例',
        'id="min_rate_kg_per_mu"',
        'id="max_rate_kg_per_mu"',
        'id="lower_adjustment_percent"',
        'id="upper_adjustment_percent"',
        'id="fertilizerControlSummary"',
        "function normalizeFertilizerControlInput()",
        "function handleFertilizerUnitChange()",
    ):
        assert expected in page


@pytest.mark.parametrize("algorithm", tuple(PAGES))
def test_ui_normalizes_only_to_the_existing_public_user_range(algorithm):
    page = PAGES[algorithm].read_text(encoding="utf-8")
    assert "dose_control_mode" in page
    assert "USER_RANGE" in page
    assert "min_rate_kg_per_mu" in page
    assert "max_rate_kg_per_mu" in page
    if algorithm == "satellite":
        assert "min_rate_kg_per_mu: normalized.minimumKgMu" in page
        assert "max_rate_kg_per_mu: normalized.maximumKgMu" in page
    else:
        assert "fd.set('min_rate_kg_per_mu'" in page
        assert "fd.set('max_rate_kg_per_mu'" in page
    assert "KG_PER_HA" in page
    assert "/ 15" in page or "1 / 15" in page


@pytest.mark.parametrize("algorithm", tuple(PAGES))
def test_embedded_javascript_is_syntax_valid(algorithm):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    page = PAGES[algorithm].read_text(encoding="utf-8")
    scripts = [
        script
        for script in re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", page, flags=re.DOTALL)
        if script.strip()
    ]
    assert scripts
    for script in scripts:
        completed = subprocess.run(
            [node, "--check", "-"],
            input=script.encode("utf-8"),
            capture_output=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr.decode("utf-8", errors="replace")
