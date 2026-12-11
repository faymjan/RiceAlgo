import os
import numpy as np
import rasterio

from tests._slow_markers import raster_io
from file_utils import crop_multi_band_by_field_boundary_rgb, warp_rgb_to_wgs84_preview


@raster_io
def test_prescription_georef_matches_boundary_crop(rgb_test_tif, tmp_output_root, monkeypatch):
    """Output georeferencing remains aligned after boundary crop and supported GSD thinning."""

    monkeypatch.delenv("FAST_MODE", raising=False)

    # Match the service's compute-resolution cap to ensure reference warp produces same shape
    monkeypatch.setenv("SMART_MAX_PIXELS_FOR_COMPUTE", "250000")
    monkeypatch.setenv("SMART_TEST_MODE", "1")

    field_shp = os.path.join(os.path.dirname(os.path.dirname(__file__)), "resources", "input", "faycn.shp")
    assert os.path.exists(field_shp)

    target_max_pixels = int(os.environ.get("SMART_MAX_PIXELS_FOR_COMPUTE", "250000"))

    bands_wgs84, wgs84_transform, wgs84_crs = warp_rgb_to_wgs84_preview(
        rgb_test_tif,
        target_max_pixels=target_max_pixels,
    )

    tmp_ref = os.path.join(tmp_output_root, "_ref_wgs84.tif")
    os.makedirs(tmp_output_root, exist_ok=True)

    arr = np.stack([bands_wgs84["red"], bands_wgs84["green"], bands_wgs84["blue"]], axis=0).astype(np.float32)
    profile = {
        "driver": "GTiff",
        "height": arr.shape[1],
        "width": arr.shape[2],
        "count": 3,
        "dtype": "float32",
        "crs": wgs84_crs,
        "transform": wgs84_transform,
        "compress": "LZW",
    }
    profile.setdefault("BIGTIFF", "IF_SAFER")
    with rasterio.open(tmp_ref, "w", **profile) as ds:
        ds.write(arr, (1, 2, 3))

    bands, expected_transform, expected_crs = crop_multi_band_by_field_boundary_rgb(tmp_ref, field_shp)
    h, w = bands["red"].shape

    import prescription_service as ps

    out = ps.generate_prescription(
        rgb_test_tif,
        output_root=tmp_output_root,
        levels=3,
        boundary_mode="shp",
        field_boundary_path=field_shp,
    )

    assert os.path.exists(out["fertilizer_f_tif"])
    with rasterio.open(out["fertilizer_f_tif"]) as ds:
        assert ds.crs is not None
        assert str(ds.crs) == str(expected_crs)
        # The service may thin sub-0.5 m imagery before analysis. Dimensions may
        # therefore shrink, while the output must still cover the same crop to
        # within one output pixel in each direction.
        assert 0 < ds.height <= h
        assert 0 < ds.width <= w

        exp_bounds = rasterio.transform.array_bounds(h, w, expected_transform)
        got_bounds = ds.bounds
        x_tolerance = abs(ds.transform.a) + 1e-9
        y_tolerance = abs(ds.transform.e) + 1e-9
        assert abs(got_bounds.left - exp_bounds[0]) <= x_tolerance
        assert abs(got_bounds.bottom - exp_bounds[1]) <= y_tolerance
        assert abs(got_bounds.right - exp_bounds[2]) <= x_tolerance
        assert abs(got_bounds.top - exp_bounds[3]) <= y_tolerance
