import os
from types import SimpleNamespace
from pathlib import Path

import numpy as np
import pytest
import rasterio
import geopandas as gpd
from fastapi.testclient import TestClient
from rasterio.crs import CRS
from rasterio.transform import from_origin
from shapely.geometry import box

from file_utils import (
    build_zip_from_files,
    mask_raster_outside_vector_to_zero,
    reproject_to_wgs84,
    rasterize_to_tiff,
    save_colored_tiff,
    save_float32_geotiff_full_res,
    save_float32_geotiff_size_capped,
    save_geotiff,
    save_analysis_metadata,
    save_shapefile,
    save_uint8_geotiff_for_dji,
)
import web_app


def _write_dummy_tif(path: Path) -> None:
    data = np.arange(16, dtype=np.uint8).reshape(4, 4)
    profile = {
        "driver": "GTiff",
        "height": 4,
        "width": 4,
        "count": 1,
        "dtype": rasterio.uint8,
        "crs": "EPSG:4326",
        "transform": from_origin(120.0, 30.0, 0.0001, 0.0001),
    }
    with rasterio.open(str(path), "w", **profile) as dst:
        dst.write(data, 1)


def test_reproject_to_wgs84_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    in_tif = tmp_path / "in.tif"
    _write_dummy_tif(in_tif)

    outside_out = tmp_path / "outside.tif"
    with pytest.raises(ValueError, match="越界"):
        reproject_to_wgs84(str(in_tif), str(outside_out))


def test_save_uint8_geotiff_for_dji_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    arr = np.random.rand(32, 32).astype(np.float32)
    profile = {
        "transform": from_origin(120.0, 30.0, 0.0001, 0.0001),
        "crs": "EPSG:4326",
    }

    outside_out = tmp_path / "outside_uint8.tif"
    with pytest.raises(ValueError, match="越界"):
        save_uint8_geotiff_for_dji(arr, profile, str(outside_out))


def test_save_geotiff_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    arr = np.random.rand(16, 16).astype(np.float32)
    profile = {
        "driver": "GTiff",
        "height": 16,
        "width": 16,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": from_origin(120.0, 30.0, 0.0001, 0.0001),
    }
    outside_out = tmp_path / "outside_generic.tif"
    with pytest.raises(ValueError, match="越界"):
        save_geotiff(arr, profile, str(outside_out))


def test_save_colored_tiff_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    rgb = np.zeros((8, 8, 3), dtype=np.uint8)
    profile = {
        "driver": "GTiff",
        "height": 8,
        "width": 8,
        "count": 1,
        "dtype": "uint8",
        "crs": "EPSG:4326",
        "transform": from_origin(120.0, 30.0, 0.0001, 0.0001),
    }
    outside_out = tmp_path / "outside_colored.tif"
    with pytest.raises(ValueError, match="越界"):
        save_colored_tiff(rgb, profile, str(outside_out))


def test_save_float32_geotiff_full_res_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    arr = np.random.rand(8, 8).astype(np.float32)
    outside_out = tmp_path / "outside_full_res.tif"
    with pytest.raises(ValueError, match="越界"):
        save_float32_geotiff_full_res(
            arr,
            from_origin(120.0, 30.0, 0.0001, 0.0001),
            "EPSG:4326",
            str(outside_out),
        )


def test_save_float32_geotiff_full_res_prj_matches_input_crs(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    arr = np.random.rand(8, 8).astype(np.float32)
    out_path = allowed / "full_res_utm.tif"
    save_float32_geotiff_full_res(
        arr,
        from_origin(500000, 4000000, 10, 10),
        "EPSG:32650",
        str(out_path),
    )

    prj_path = out_path.with_suffix('.prj')
    assert prj_path.exists()
    prj_text = prj_path.read_text(encoding='utf-8')
    assert CRS.from_wkt(prj_text) == CRS.from_epsg(32650)


def test_rasterize_to_tiff_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    gdf = gpd.GeoDataFrame(
        {"fn_kg": [1.0]},
        geometry=[box(120.0, 30.0, 120.001, 30.001)],
        crs="EPSG:4326",
    )
    outside_out = tmp_path / "outside_rasterized.tif"
    with pytest.raises(ValueError, match="越界"):
        rasterize_to_tiff(gdf, str(outside_out), width=32, height=32)


def test_save_shapefile_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    nr = np.ones((8, 8), dtype=np.float32)
    cluster_map = np.zeros((8, 8), dtype=np.int32)
    outside_out = tmp_path / "outside_points.shp"
    with pytest.raises(ValueError, match="越界"):
        save_shapefile(
            nr,
            cluster_map,
            from_origin(120.0, 30.0, 0.0001, 0.0001),
            "EPSG:4326",
            str(outside_out),
            step=4,
        )


def test_mask_raster_outside_vector_to_zero_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    in_tif = tmp_path / "mask_in.tif"
    _write_dummy_tif(in_tif)
    outside_out = tmp_path / "outside_masked.tif"
    with pytest.raises(ValueError, match="越界"):
        mask_raster_outside_vector_to_zero(str(in_tif), str(outside_out), vector_path=None)


def test_save_float32_geotiff_size_capped_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    arr = np.random.rand(64, 64).astype(np.float32)
    outside_out = tmp_path / "outside_capped.tif"
    with pytest.raises(ValueError, match="越界"):
        save_float32_geotiff_size_capped(
            arr,
            from_origin(120.0, 30.0, 0.0001, 0.0001),
            "EPSG:4326",
            str(outside_out),
            max_iters=1,
        )


def test_build_zip_from_files_rejects_traversal_arcname(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    base_dir = allowed / "zip_base"
    base_dir.mkdir(parents=True, exist_ok=True)

    # Create a real file outside base_dir so os.path.isfile(join(base, rel)) is true for ../ traversal.
    outside_file = allowed / "outside.txt"
    outside_file.write_text("outside", encoding="utf-8")

    zip_path = base_dir / "out.zip"
    with pytest.raises(ValueError, match="ZIP 路径非法"):
        build_zip_from_files(str(base_dir), ["../outside.txt"], str(zip_path))


def test_build_zip_from_files_normal_paths_ok(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    base_dir = allowed / "zip_base"
    base_dir.mkdir(parents=True, exist_ok=True)

    f = base_dir / "ok.txt"
    f.write_text("ok", encoding="utf-8")
    zip_path = base_dir / "ok.zip"

    out = build_zip_from_files(str(base_dir), ["ok.txt"], str(zip_path))
    assert os.path.isfile(out)


def test_build_zip_from_files_rejects_zip_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    base_dir = allowed / "zip_base"
    base_dir.mkdir(parents=True, exist_ok=True)
    f = base_dir / "ok.txt"
    f.write_text("ok", encoding="utf-8")

    outside_zip = tmp_path / "outside.zip"
    with pytest.raises(ValueError, match="越界"):
        build_zip_from_files(str(base_dir), ["ok.txt"], str(outside_zip))


def test_save_analysis_metadata_rejects_outside_output_base(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed_outputs"
    allowed.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OUTPUT_BASE", str(allowed))

    cfg = SimpleNamespace(
        field_boundary_path="dummy.shp",
        multi_band_path="dummy.tif",
        Ns=100,
        DAT=30,
        shapefile_step=10,
        raster_width=1000,
    )
    outside_dir = tmp_path / "outside_meta"
    with pytest.raises(ValueError, match="越界"):
        save_analysis_metadata(cfg, str(outside_dir), {"duration_seconds": 1.0})


def test_download_endpoint_blocks_path_traversal(tmp_path, monkeypatch):
    out_base = tmp_path / "out_base"
    out_base.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, "OUTPUT_BASE_STR", str(out_base))

    client = TestClient(web_app.app)
    resp = client.get("/download/..%2Fsecret.txt")
    assert resp.status_code == 403


def test_rx_download_endpoint_blocks_path_traversal(tmp_path, monkeypatch):
    tmp_root = tmp_path / "tmp_root"
    tmp_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(web_app, "TMP_ROOT_STR", str(tmp_root))

    client = TestClient(web_app.app)
    resp = client.get("/api/rx-download/C%3Aevil.tif")
    assert resp.status_code == 400


