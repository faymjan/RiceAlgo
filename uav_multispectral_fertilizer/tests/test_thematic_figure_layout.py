import numpy as np
from PIL import Image

from prescription_service import render_thematic_figure


def test_render_thematic_figure_hd_png(tmp_path):
    """渲染一张简单专题图，检查是否能生成高清 A4 竖版 PNG。"""
    data = np.linspace(0, 1, 200 * 100, dtype=np.float32).reshape(200, 100)
    mask = np.isfinite(data)
    out_path = tmp_path / "thematic_test.pdf"

    render_thematic_figure(
        data=data,
        mask=mask,
        pix_area_m2=None,
        title="施肥处方图（示例）",
        unit="kg/ha",
        cmap="viridis",
        output_path=str(out_path),
        is_discrete=False,
        categories=None,
        bins=5,
    )

    png_path = tmp_path / "thematic_test.png"
    assert png_path.exists(), "专题图 PNG 未生成"

    img = Image.open(png_path)
    w, h = img.size
    assert w > 500 and h > 500, f"PNG 分辨率过低: {w}x{h}"


def test_render_thematic_figure_discrete_dynamic_labels_png(tmp_path):
    data = np.array([[0.0, 1.0, 2.0], [0.0, 1.0, 2.0]], dtype=np.float32)
    mask = np.isfinite(data)
    out_path = tmp_path / "thematic_discrete.png"

    render_thematic_figure(
        data=data,
        mask=mask,
        pix_area_m2=None,
        title="施肥处方图（离散）",
        unit="kg/ha",
        cmap="RdYlGn_r",
        output_path=str(out_path),
        is_discrete=True,
        categories={0: '低', 1: '正常', 2: '高'},
        bins=3,
    )

    assert out_path.exists(), "离散专题图 PNG 未生成"
    img = Image.open(out_path)
    w, h = img.size
    assert w > 500 and h > 500
