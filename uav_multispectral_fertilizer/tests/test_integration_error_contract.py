import json
import time
from pathlib import Path

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

import web_app
from tests.real_data import REAL_MULTISPECTRAL_AOI, REAL_MULTISPECTRAL_TIF, has_real_multispectral_tif


def _write_geojson(path: Path, coordinates) -> None:
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {"type": "Polygon", "coordinates": [coordinates]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def _write_zero_raster(path: Path, band_count: int) -> None:
    profile = {
        "driver": "GTiff",
        "height": 32,
        "width": 32,
        "count": band_count,
        "dtype": "uint16",
        "crs": "EPSG:4326",
        "transform": from_origin(121.0, 31.1, 0.0001, 0.0001),
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(np.zeros((band_count, 32, 32), dtype=np.uint16))
        names = ["Red", "Green", "Blue", "NIR", "Rededge"]
        for index, name in enumerate(names[:band_count], start=1):
            dst.set_band_description(index, name)


def _poll(client: TestClient, task_id: str) -> dict:
    payload = {}
    for _ in range(200):
        payload = client.get(f"/api/progress/{task_id}").json()
        if (payload.get("data") or {}).get("status") in {"finished", "error"}:
            return payload
        time.sleep(0.02)
    return payload


@pytest.mark.skipif(
    not has_real_multispectral_tif() or not REAL_MULTISPECTRAL_AOI.is_file(),
    reason="SKIP_REASON=canonical real multispectral asset or AOI missing",
)
def test_canonical_aoi_intersects_real_raster():
    ok, code, message, metadata = web_app._validate_boundary_for_raster(
        str(REAL_MULTISPECTRAL_AOI), str(REAL_MULTISPECTRAL_TIF)
    )
    assert ok is True
    assert code == ""
    assert message == ""
    assert metadata["intersection_area_raster_crs"] > 0


@pytest.mark.skipif(
    not has_real_multispectral_tif(),
    reason="SKIP_REASON=canonical real multispectral asset missing",
)
def test_path_entry_rejects_invalid_and_non_intersecting_aoi(tmp_path, monkeypatch):
    invalid = tmp_path / "invalid.geojson"
    invalid.write_text("not-json", encoding="utf-8")
    outside = tmp_path / "outside.geojson"
    _write_geojson(
        outside,
        [[0.0, 0.0], [0.01, 0.0], [0.01, 0.01], [0.0, 0.01], [0.0, 0.0]],
    )
    output = tmp_path / "outputs"
    output.mkdir()
    monkeypatch.setattr(web_app, "OUTPUT_BASE_STR", str(output))
    monkeypatch.setattr(
        web_app,
        "ALLOWED_BASES",
        web_app._normalize_whitelist([str(tmp_path), str(REAL_MULTISPECTRAL_TIF.parent)]),
    )

    with TestClient(web_app.app) as client:
        invalid_response = client.post(
            "/api/start-prescription-path",
            json={
                "input_file_path": str(REAL_MULTISPECTRAL_TIF),
                "field_boundary_path": str(invalid),
            },
        )
        outside_response = client.post(
            "/api/start-prescription-path",
            json={
                "input_file_path": str(REAL_MULTISPECTRAL_TIF),
                "field_boundary_path": str(outside),
            },
        )

    assert invalid_response.status_code == 400
    assert invalid_response.json()["code"] == "INVALID_GEOMETRY"
    assert outside_response.status_code == 400
    assert outside_response.json()["code"] == "AOI_OUTSIDE_RASTER"


def test_async_errors_map_missing_band_and_no_valid_pixels(tmp_path, monkeypatch):
    missing_band = tmp_path / "missing_band.tif"
    no_valid_pixels = tmp_path / "no_valid_pixels.tif"
    _write_zero_raster(missing_band, 3)
    _write_zero_raster(no_valid_pixels, 5)
    output = tmp_path / "outputs"
    output.mkdir()
    monkeypatch.setattr(web_app, "OUTPUT_BASE_STR", str(output))
    monkeypatch.setattr(web_app, "ALLOWED_BASES", web_app._normalize_whitelist([str(tmp_path)]))

    statuses = []
    with TestClient(web_app.app) as client:
        for raster_path in (missing_band, no_valid_pixels):
            submit = client.post(
                "/api/start-prescription-path",
                json={"input_file_path": str(raster_path)},
            )
            assert submit.status_code == 200
            task_id = submit.json()["data"]["task_id"]
            statuses.append((_poll(client, task_id).get("data") or {}).get("error_info"))

    assert statuses[0]["status"] == "missing_band"
    assert statuses[1]["status"] == "poor_image_quality"
