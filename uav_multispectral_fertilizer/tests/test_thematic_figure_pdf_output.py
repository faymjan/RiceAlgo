import numpy as np

from prescription_service import render_thematic_figure


def test_render_thematic_figure_force_pdf(tmp_path):
    """强制输出 PDF：既满足默认 .pdf->.png 的兼容逻辑，又允许业务侧真正得到 PDF。"""
    data = np.linspace(0, 1, 120 * 80, dtype=np.float32).reshape(120, 80)
    mask = np.isfinite(data)

    pdf_path = tmp_path / "thematic_force.pdf"

    render_thematic_figure(
        data=data,
        mask=mask,
        pix_area_m2=None,
        title="施肥处方图（示例）",
        unit="kg/ha",
        cmap="viridis",
        output_path=str(pdf_path),
        is_discrete=False,
        categories=None,
        bins=5,
        force_format="pdf",
    )

    assert pdf_path.exists(), "force_format='pdf' 时应生成真实 PDF 文件"
    # 粗略校验是 PDF：以 %PDF 开头
    with open(pdf_path, "rb") as f:
        header = f.read(4)
    assert header == b"%PDF", f"PDF 头不正确: {header!r}"
