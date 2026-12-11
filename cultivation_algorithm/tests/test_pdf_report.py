from pathlib import Path

from generate_full_plan import build_full_plan, save_plan
from tests.fixtures import require_visualcrossing_credential


def test_pdf_generated_alongside_json(tmp_path, monkeypatch):
    # 使用与 test_full_plan 类似的最小输入
    raw = {
        "targetYield": 900,
        "plantingVariety": "南粳46",
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "seedPurity": 98.0,
        "germinationRate": 90.0,
        "emergenceRate": 85.0,
        # SR 公式关键输入（用于 strict PDF 补齐 播田播种量_公斤每亩）
        "varietyParams": {"SP": 98, "GR": 90, "ER": 85, "GW": 24.0},
        "cultivar": {"gw": 24.0},
        "options": {"allow_non_weather_defaults": True},
    }

    # 直接构建 plan 并保存到临时目录
    plan = build_full_plan(raw)
    out_json = save_plan(plan, tmp_path)

    assert out_json.exists()
    pdf_path = out_json.parent / "报告.pdf"
    assert pdf_path.exists(), "PDF 报告未生成"
    assert pdf_path.stat().st_size > 0, "PDF 文件为空"


def test_generate_pdf_from_existing_result(tmp_path):
    require_visualcrossing_credential()
    # 复用主流程生成一次结果 JSON
    import subprocess, sys

    # 在 tmp_path 下运行脚本，确保与现有 CLI 行为一致
    script = Path(__file__).resolve().parent.parent / "generate_full_plan.py"
    proc = subprocess.run(
        [sys.executable, str(script), "--output", str(tmp_path)],
        capture_output=True,
        text=True,
        check=True,
        cwd=script.parent,
    )
    lines = proc.stdout.strip().splitlines() if proc.stdout else []
    if lines:
        last = lines[-1]
        assert "已生成方案:" in last
        path_str = last.split("已生成方案:")[-1].strip()
    else:
        sidecar = Path(tmp_path) / "last_generated_path.txt"
        assert sidecar.exists(), "no stdout and sidecar file missing"
        path_str = sidecar.read_text(encoding="utf-8").strip()
        assert path_str, "sidecar file empty"

    out_file = Path(path_str)
    assert out_file.exists()
    pdf_path = out_file.parent / "报告.pdf"
    assert pdf_path.exists(), "CLI 模式下未生成 PDF 报告"
    assert pdf_path.stat().st_size > 0
