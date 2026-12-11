import os
import numpy as np
import rasterio
from rasterio.transform import from_origin


def _make_auto_boundary_test_tif(tmp_path):
    tif_path = tmp_path / 'auto_boundary_rgb.tif'
    transform = from_origin(120.0, 30.0, 0.0001, 0.0001)
    profile = {
        'driver': 'GTiff',
        'height': 64,
        'width': 64,
        'count': 3,
        'dtype': 'float32',
        'crs': 'EPSG:4326',
        'transform': transform,
    }
    red = np.full((64, 64), 0.2, dtype=np.float32)
    green = np.full((64, 64), 0.6, dtype=np.float32)
    blue = np.full((64, 64), 0.1, dtype=np.float32)
    with rasterio.open(tif_path, 'w', **profile) as dst:
        dst.write(red, 1)
        dst.write(green, 2)
        dst.write(blue, 3)
    return str(tif_path)


def test_generate_prescription_auto_boundary_without_shp(tmp_path, tmp_output_root, monkeypatch):
    """When user uploads only an image (or the provided shp is huge), we should auto-crop ROI.

    This test uses a synthetic RGB raster and ensures:
    - pipeline completes
    - output CRS is EPSG:4326 (service normalization)
    - output raster is not empty
    """

    monkeypatch.delenv("FAST_MODE", raising=False)
    monkeypatch.setenv("SMART_TEST_MODE", "1")
    monkeypatch.setenv("SMART_MAX_PIXELS_FOR_COMPUTE", "250000")

    import prescription_service as ps

    src_tif = _make_auto_boundary_test_tif(tmp_path)
    out = ps.generate_prescription(
        src_tif,
        output_root=tmp_output_root,
        levels=3,
        boundary_mode="auto",
        field_boundary_path=None,
    )

    assert os.path.exists(out["fertilizer_f_tif"])
    with rasterio.open(out["fertilizer_f_tif"]) as ds:
        assert ds.crs is not None
        assert str(ds.crs) == "EPSG:4326"
        assert ds.width > 10 and ds.height > 10
