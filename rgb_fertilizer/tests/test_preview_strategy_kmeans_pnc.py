import numpy as np

from prescription_service import preview_prescription


def test_preview_prescription_kmeans_pnc_fallback_when_constant_pnc(tmp_path, monkeypatch):
    """kmeans_pnc 在 PNC 退化场景应自动回退为 linear，并返回 warnings。"""

    # 用 monkeypatch 替换 crop 函数，避免依赖实际大影像/矢量裁剪
    def fake_crop(*args, **kwargs):
        h, w = 32, 32
        red = np.full((h, w), 100, dtype=np.float32)
        green = np.full((h, w), 100, dtype=np.float32)
        blue = np.full((h, w), 100, dtype=np.float32)
        return {"red": red, "green": green, "blue": blue}, None, "EPSG:4326"

    # 避免 reproject
    monkeypatch.setattr("prescription_service.crop_multi_band_by_field_boundary_rgb", fake_crop)
    monkeypatch.setattr("prescription_service.reproject_to_wgs84", lambda a, b: b)
    monkeypatch.setattr("prescription_service._generate_boundary_shp", lambda p: str(tmp_path / "dummy.shp"))
    monkeypatch.setattr("prescription_service.os.path.exists", lambda p: True)

    # 依赖 rasterio.open 读取元信息：用一个最小的 dummy context manager
    class DummySrc:
        height = 32
        width = 32
        crs = type("C", (), {"to_string": lambda self: "EPSG:4326"})()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr("prescription_service.rasterio.open", lambda *a, **k: DummySrc())

    preview = preview_prescription(
        multi_band_path=str(tmp_path / "dummy.tif"),
        fertilizer_type="urea",
        Ns=100.0,
        DAT=30,
        suggest_levels=(3,),
        level_strategy="kmeans_pnc",
        preview_strategy="kmeans_pnc",  # 兼容字段（可留）
    )

    assert preview["level_strategy"] in ("linear", "kmeans_pnc")
    assert preview["preview_strategy"] == preview["level_strategy"]
    assert "warnings" in preview
    assert "diagnostics" in preview
    assert isinstance(preview["diagnostics"], dict)
    assert "nni" in preview["diagnostics"]
    # 常量 PNC 会回退
    assert preview["level_strategy"] == "linear"
    assert any("回退" in w or "fallback" in w.lower() for w in preview["warnings"])
    assert 3 in preview["recommended"]
    assert "rates" in preview["recommended"][3]
    assert len(preview["recommended"][3]["rates"]) == 3

