"""
端到端接口验证：覆盖 gen-rx-from-upload、start-prescription、
start-prescription-path、gen-rx-from-auto 四条链路，
每条链路分别测试 default / jiangsu / shanghai 三种 region_code。

验证项：
  - region_code 正确回显
  - crop_calibration 存在且非空
  - agronomy_threshold_snapshot 存在且非空
  - execution_layer 存在且包含 zone_count
  - prescription_zip_url / prescription_zip_file 存在
  - download_assets 存在且包含 prescription_tif
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import web_app

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

AOI_POLYGON = {
    "type": "Polygon",
    "coordinates": [[[120.001, 31.009], [120.006, 31.009],
                     [120.006, 31.004], [120.001, 31.004],
                     [120.001, 31.009]]],
}

REGION_CODES = [None, "jiangsu", "shanghai"]  # None → default


def _make_5band_tif(path: str) -> None:
    """Synthetic 5-band (R,G,B,RE,NIR) GeoTIFF with valid NDRE signal."""
    h, w = 120, 120
    transform = from_origin(120.0000, 31.0100, 0.0001, 0.0001)
    profile = dict(driver="GTiff", height=h, width=w, count=5,
                   dtype="float32", crs="EPSG:4326", transform=transform)
    red = np.full((h, w), 0.12, dtype=np.float32)
    green = np.full((h, w), 0.18, dtype=np.float32)
    blue = np.full((h, w), 0.08, dtype=np.float32)
    rededge = np.full((h, w), 0.28, dtype=np.float32)
    nir = np.full((h, w), 0.45, dtype=np.float32)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(red, 1);      dst.set_band_description(1, "red")
        dst.write(green, 2);    dst.set_band_description(2, "green")
        dst.write(blue, 3);     dst.set_band_description(3, "blue")
        dst.write(rededge, 4);  dst.set_band_description(4, "rededge")
        dst.write(nir, 5);      dst.set_band_description(5, "nir")


def _make_fake_stac_tif(path: str) -> None:
    """Minimal 3-band (R,RE,NIR) tif that mimics a STAC clip result.

    Covers the AOI_POLYGON (120.001-120.006, 31.004-31.009) with margin.
    """
    h, w = 128, 128
    # origin at (120.000, 31.010) with 0.0001° pixels → covers 120.000-120.0128, 31.0000-31.010
    transform = from_origin(120.000, 31.010, 0.0001, 0.0001)
    profile = dict(driver="GTiff", height=h, width=w, count=3,
                   dtype="float32", crs="EPSG:4326", transform=transform)
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(np.full((h, w), 0.15, dtype=np.float32), 1)
        dst.set_band_description(1, "red")
        dst.write(np.full((h, w), 0.28, dtype=np.float32), 2)
        dst.set_band_description(2, "rededge")
        dst.write(np.full((h, w), 0.45, dtype=np.float32), 3)
        dst.set_band_description(3, "nir")


@pytest.fixture(scope="module")
def client():
    return TestClient(web_app.app)


@pytest.fixture(scope="module")
def upload_tif_bytes(tmp_path_factory):
    p = str(tmp_path_factory.mktemp("e2e") / "upload.tif")
    _make_5band_tif(p)
    return Path(p).read_bytes()


@pytest.fixture(scope="module")
def fake_stac_tif_path(tmp_path_factory):
    p = str(tmp_path_factory.mktemp("e2e_stac") / "stac_clip.tif")
    _make_fake_stac_tif(p)
    return p


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _assert_core_fields(data: dict, region_code: str | None, label: str) -> None:
    """Assert the fields required by the E2E checklist."""
    expected_region = region_code or "default"

    # region_code
    actual_region = data.get("region_code") or (data.get("agronomy_threshold_snapshot") or {}).get("region_code")
    assert actual_region == expected_region, (
        f"[{label}] region_code mismatch: expected={expected_region!r} got={actual_region!r}"
    )

    # crop_calibration
    cal = data.get("crop_calibration")
    assert isinstance(cal, dict) and cal, f"[{label}] crop_calibration missing or empty: {cal!r}"

    # agronomy_threshold_snapshot
    snap = data.get("agronomy_threshold_snapshot")
    assert isinstance(snap, dict) and snap, f"[{label}] agronomy_threshold_snapshot missing or empty: {snap!r}"

    # execution_layer
    el = data.get("execution_layer")
    assert isinstance(el, dict), f"[{label}] execution_layer missing: {el!r}"
    assert "zone_count" in el, f"[{label}] execution_layer.zone_count missing: {el!r}"

    # ZIP
    zip_url = data.get("prescription_zip_url") or data.get("prescription_zip_file")
    assert zip_url, f"[{label}] prescription_zip_url/file missing"

    # download_assets
    assets = data.get("download_assets")
    assert isinstance(assets, dict), f"[{label}] download_assets missing: {assets!r}"
    # The execution tif is under 'execution' key (role=machine_execution)
    assert "execution" in assets, f"[{label}] download_assets.execution missing: {assets!r}"


# ---------------------------------------------------------------------------
# 1. /api/gen-rx-from-upload
# ---------------------------------------------------------------------------

class TestGenRxFromUpload:
    @pytest.mark.parametrize("region_code", REGION_CODES)
    def test_upload_region(self, client, upload_tif_bytes, region_code):
        data_fields = {"clip_aoi_geojson": json.dumps(AOI_POLYGON)}
        if region_code:
            data_fields["region_code"] = region_code

        resp = client.post(
            "/api/gen-rx-from-upload",
            files={"file": ("upload.tif", io.BytesIO(upload_tif_bytes), "image/tiff")},
            data=data_fields,
        )
        assert resp.status_code == 200, f"HTTP {resp.status_code}: {resp.text[:400]}"
        data = resp.json()
        _assert_core_fields(data, region_code, f"gen-rx-from-upload region={region_code!r}")

        # download_url must be reachable
        dl_url = data.get("prescription_download_url") or ""
        assert dl_url, "prescription_download_url missing"
        dl_resp = client.get(dl_url)
        assert dl_resp.status_code == 200, f"Download failed: {dl_resp.status_code}"


# ---------------------------------------------------------------------------
# 2. /api/start-prescription  (compat, async task)
# ---------------------------------------------------------------------------

class TestStartPrescription:
    @pytest.mark.parametrize("region_code", REGION_CODES)
    def test_start_prescription_enqueues(self, client, upload_tif_bytes, monkeypatch, region_code):
        """Compat route must accept the upload and return a task_id."""
        enqueued = {}

        def _fake_enqueue(**kwargs):
            enqueued["task_id"] = str(kwargs.get("task_id") or "")
            # region_code is nested inside the params dict
            enqueued["region_code"] = (kwargs.get("params") or {}).get("region_code")

        monkeypatch.setattr(web_app, "enqueue_generate_prescription", _fake_enqueue)

        data_fields = {"fertilizer_type": "urea", "Ns": "100", "DAT": "30", "crop_type": "rice"}
        if region_code:
            data_fields["region_code"] = region_code

        resp = client.post(
            "/api/start-prescription",
            files={"image": ("upload.tif", io.BytesIO(upload_tif_bytes), "image/tiff")},
            data=data_fields,
        )
        assert resp.status_code == 200, f"HTTP {resp.status_code}: {resp.text[:400]}"
        payload = resp.json()
        assert payload.get("code") == 200, f"Business error: {payload}"
        assert enqueued.get("task_id"), "task_id not enqueued"
        assert enqueued.get("region_code") == region_code, (
            f"region_code not forwarded: expected={region_code!r} got={enqueued.get('region_code')!r}"
        )


# ---------------------------------------------------------------------------
# 3. /api/start-prescription-path  (compat, path-based async task)
# ---------------------------------------------------------------------------

class TestStartPrescriptionPath:
    @pytest.mark.parametrize("region_code", REGION_CODES)
    def test_start_prescription_path_enqueues(self, client, tmp_path, monkeypatch, region_code):
        input_tif = tmp_path / f"input_{region_code or 'default'}.tif"
        _make_5band_tif(str(input_tif))
        output_dir = tmp_path / "out"
        output_dir.mkdir(parents=True, exist_ok=True)

        monkeypatch.setattr(web_app, "_is_path_allowed", lambda _p: True)
        monkeypatch.setattr(web_app, "_is_output_root_allowed", lambda _p: True)

        enqueued = {}

        def _fake_enqueue(**kwargs):
            enqueued["task_id"] = str(kwargs.get("task_id") or "")
            # region_code is nested inside the params dict
            enqueued["region_code"] = (kwargs.get("params") or {}).get("region_code")

        monkeypatch.setattr(web_app, "enqueue_generate_prescription", _fake_enqueue)

        payload = {
            "input_file_path": str(input_tif),
            "output_folder": str(output_dir),
            "crop_type": "rice",
            "DAT": 40,
        }
        if region_code:
            payload["region_code"] = region_code

        resp = client.post("/api/start-prescription-path", json=payload)
        assert resp.status_code == 200, f"HTTP {resp.status_code}: {resp.text[:400]}"
        result = resp.json()
        assert result.get("code") == 200, f"Business error: {result}"
        assert enqueued.get("task_id"), "task_id not enqueued"
        assert enqueued.get("region_code") == region_code, (
            f"region_code not forwarded: expected={region_code!r} got={enqueued.get('region_code')!r}"
        )


# ---------------------------------------------------------------------------
# 4. /api/gen-rx-from-auto  (STAC mocked)
# ---------------------------------------------------------------------------

class TestGenRxFromAuto:
    @pytest.mark.parametrize("region_code", REGION_CODES)
    def test_auto_region(self, client, fake_stac_tif_path, monkeypatch, region_code):
        def _fake_stac(geojson_aoi, date_start, date_end, output_tif_path,
                       max_cloud_cover=15, *args, **kwargs):
            return {
                "local_tif_path": fake_stac_tif_path,
                "scene_info": {
                    "id": "mock_scene_e2e",
                    "shoot_date": "2026-04-10 10:00:00",
                    "cloud_cover": 3.0,
                    "stac_url": "mock://stac/mock_scene_e2e",
                    "scene_policy_segment": {"dat_min": 35, "dat_max": 70},
                    "scene_policy_notes": "rice_tillering_scene",
                },
            }

        monkeypatch.setattr(web_app, "fetch_and_clip_sentinel2_stac", _fake_stac)

        payload = {
            "aoi_geojson": AOI_POLYGON,
            "date_start": "2026-04-01",
            "date_end": "2026-04-15",
            "max_cloud_cover": 20,
            "DAT": 40,
            "crop_type": "rice",
        }
        if region_code:
            payload["region_code"] = region_code

        resp = client.post("/api/gen-rx-from-auto", json=payload)
        assert resp.status_code == 200, f"HTTP {resp.status_code}: {resp.text[:400]}"
        outer = resp.json()
        # gen-rx-from-auto wraps its payload in api_ok: {code, data, msg}
        data = outer.get("data") if isinstance(outer.get("data"), dict) else outer
        _assert_core_fields(data, region_code, f"gen-rx-from-auto region={region_code!r}")

        # download_url must be reachable
        dl_url = data.get("prescription_download_url") or data.get("prescription_url") or ""
        assert dl_url, "prescription_download_url missing"
        dl_resp = client.get(dl_url)
        assert dl_resp.status_code == 200, f"Download failed: {dl_resp.status_code}"

        # scene_info must be echoed
        scene = data.get("scene_info") or data.get("scene_metadata") or {}
        assert scene.get("id") == "mock_scene_e2e", f"scene_info.id missing: {scene!r}"
