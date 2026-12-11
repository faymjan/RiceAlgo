from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[2]
SHARED_SCRIPT = ROOT / "algorithm_runtime" / "web" / "fertilizer_result_card.js"
PAGES = (
    ROOT / "rgb_fertilizer" / "web" / "index.html",
    ROOT / "uav_multispectral_fertilizer" / "web" / "index.html",
    ROOT / "satellite_fertilizer" / "web" / "index.html",
)
WEB_APPS = (
    ROOT / "rgb_fertilizer" / "web_app.py",
    ROOT / "uav_multispectral_fertilizer" / "web_app.py",
    ROOT / "satellite_fertilizer" / "web_app.py",
)


def _run_shared_script(expressions: str) -> dict:
    node = shutil.which("node")
    assert node, "Node.js is required to verify the shared browser result-card contract"
    harness = f"""
global.window = global;
require({json.dumps(str(SHARED_SCRIPT))});
const C = global.FertilizerResultCard;
{expressions}
"""
    completed = subprocess.run(
        [node, "-e", harness],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return json.loads(completed.stdout)


def test_all_three_pages_use_one_shared_result_card_renderer() -> None:
    assert SHARED_SCRIPT.is_file()
    for page in PAGES:
        source = page.read_text(encoding="utf-8")
        assert '<script src="/shared/fertilizer-result-card.js"></script>' in source
        assert 'id="fertilizerResultCard"' in source or 'id="doseControlResult"' in source
        assert "FertilizerResultCard.buildModel" in source
        assert "FertilizerResultCard.render" in source
        assert "lastFertilizerControlSnapshot" in source
        assert "resumeTaskFromQuery" in source
        assert "new URLSearchParams(window.location.search).get('task_id')" in source
    for web_app in WEB_APPS:
        source = web_app.read_text(encoding="utf-8")
        assert "@app.get('/shared/fertilizer-result-card.js'" in source
        assert "algorithm_runtime', 'web', 'fertilizer_result_card.js" in source


def test_result_model_modes_units_ranges_levels_and_backward_compatibility() -> None:
    result = _run_shared_script(
        """
const actual = {minKgMu: 9.62, meanKgMu: 12.25, maxKgMu: 14.87};
const absolute = C.buildModel({
  actual, levels: [9.62, 12.25, 14.87],
  backendControl: {mode: 'USER_RANGE'},
  controlSnapshot: C.createControlSnapshot({
    enabled: true, inputMode: 'ABSOLUTE_RANGE', displayUnit: 'KG_PER_MU',
    baseRateKgMu: 12, minRateKgMu: 9, maxRateKgMu: 15
  })
});
const relative = C.buildModel({
  actual, levels: [9.62, 12.25, 14.87],
  backendControl: {mode: 'USER_RANGE'},
  controlSnapshot: C.createControlSnapshot({
    enabled: true, inputMode: 'RELATIVE_PERCENT', displayUnit: 'KG_PER_HA',
    baseRateKgMu: 12, minRateKgMu: 9.6, maxRateKgMu: 15,
    lowerAdjustmentPercent: 20, upperAdjustmentPercent: 25
  })
});
const automatic = C.buildModel({actual, levels: [9, 12, 15], backendControl: {mode: 'AUTO'}});
const nonThree = C.buildModel({actual, levels: [8, 9, 10, 11], backendControl: {mode: 'AUTO'}});
const allSame = C.buildModel({actual: {minKgMu: 10, meanKgMu: 10, maxKgMu: 10}, levels: [10, 10, 10]});
const filtered = C.buildModel({actual: {minKgMu: NaN, meanKgMu: Infinity, maxKgMu: null}, levels: [9, NaN, Infinity, null, 11]});
const continuous = C.buildModel({actual, levels: [9, 10, 11], continuousExecution: true, executionLevelCount: 2317});
const legacy = C.buildModel({
  actual, levels: [9, 12, 15],
  backendControl: {mode: 'USER_RANGE', requested: {min_rate_kg_per_mu: 8, max_rate_kg_per_mu: 16}},
  displayUnit: 'KG_PER_MU'
});
console.log(JSON.stringify({
  absolute, relative, automatic, nonThree, allSame, filtered, continuous, legacy,
  haRange: C.formatRange(9, 15, 'KG_PER_HA'),
  muRange: C.formatRange(9, 15, 'KG_PER_MU')
}));
"""
    )

    assert result["absolute"]["inputMode"] == "ABSOLUTE_RANGE"
    assert result["absolute"]["controlLabel"] == "自定义范围"
    assert result["absolute"]["requestedMinKgMu"] == 9
    assert result["absolute"]["actualMinKgMu"] == 9.62
    assert result["relative"]["inputMode"] == "RELATIVE_PERCENT"
    assert result["relative"]["controlLabel"] == "相对基准比例"
    assert result["relative"]["lowerAdjustmentPercent"] == 20
    assert result["relative"]["upperAdjustmentPercent"] == 25
    assert result["automatic"]["controlLabel"] == "算法自动"
    assert [item["label"] for item in result["automatic"]["levels"]] == ["低施", "中施", "高施"]
    assert len(result["nonThree"]["levels"]) == 4
    assert result["nonThree"]["levels"][3]["label"] == "档位 4"
    assert [item["valueKgMu"] for item in result["allSame"]["levels"]] == [10]
    assert result["filtered"]["actualMinKgMu"] is None
    assert [item["valueKgMu"] for item in result["filtered"]["levels"]] == [9, 11]
    assert result["continuous"]["continuousExecution"] is True
    assert result["continuous"]["executionLevelCount"] == 2317
    assert result["legacy"]["inputMode"] == "ABSOLUTE_RANGE"
    assert result["legacy"]["requestedMinKgMu"] == 8
    assert result["legacy"]["baseRateKgMu"] is None
    assert result["haRange"]["primary"] == "135.00～225.00 公斤/公顷"
    assert result["haRange"]["equivalent"] == "等价 9.00～15.00 公斤/亩"
    assert result["muRange"]["primary"] == "9.00～15.00 公斤/亩"


def test_result_card_labels_actual_values_separately_from_user_limits() -> None:
    source = SHARED_SCRIPT.read_text(encoding="utf-8")
    assert "用户允许范围" in source
    assert "实际输出范围" in source
    assert "requestedMinKgMu" in source
    assert "actualMinKgMu" in source
    assert "用于处方图展示与变量施肥农机执行" in source
    assert "有效像元排除 NoData、NaN 与 Inf" in source
    assert "处方图与 DJI 农机执行：公斤/亩" in source
