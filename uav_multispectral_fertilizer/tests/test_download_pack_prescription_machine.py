import io
import os
import zipfile

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.crs import CRS
from rasterio.io import MemoryFile
from rasterio.transform import Affine

import file_utils
import web_app
from dji_prescription_contract import affine_to_tfw, write_machine_geotiff


def _write_dummy(path: str, data: bytes = b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def test_download_pack_prescription_machine_excludes_overlay(tmp_path, monkeypatch):
    """Machine bundle should contain the fertilizer prescription group, not overlays."""

    task = "20260102_075743_c7d38471"
    out_dir = tmp_path / task
    out_dir.mkdir(parents=True)

    # Keep an internal kg/ha TIFF beside the dedicated DJI kg/mu export.  The
    # machine package must select only the latter, while exposing the canonical
    # DJI import basename inside the ZIP.
    _write_dummy(str(out_dir / "prescription_tif" / "rice_prescription_ms.tif"), b"INTERNAL_KG_HA")
    dji_path = out_dir / "prescription_tif" / "rice_prescription_ms_dji.tif"
    write_machine_geotiff(
        str(dji_path),
        np.array(
            [[8.318214, 8.785347], [-9999.0, 9.444774]],
            dtype=np.float32,
        ),
        Affine.translation(120.3039, 33.9130) * Affine.scale(0.0001, -0.0001),
        'EPSG:4326',
        extra_tags={
            'raster_role': 'MACHINE_EXECUTION_RASTER',
            'dose_unit': 'kg_product_per_mu',
            'unit': 'kg/mu',
            'fertilizer_quantity_type': 'product',
            'source_internal_unit': 'kg_product_per_ha',
            'unit_conversion': 'kg_ha_div_15_to_kg_mu',
        },
    )
    _write_dummy(str(out_dir / "prescription_tif" / "rice_n_req_ms.tif"), b"TIFF")

    # Sidecars
    _write_dummy(str(out_dir / "prescription_tif" / "rice_prescription_ms.tfw"), b"0")
    _write_dummy(str(out_dir / "prescription_tif" / "rice_n_req_ms.tfw"), b"0")

    # Overlay present but must not be included
    _write_dummy(str(out_dir / "fertilizer_overlay.png"), b"PNG")

    # Ensure endpoint looks under this OUTPUT_BASE_STR
    monkeypatch.setattr(web_app, "OUTPUT_BASE_STR", str(tmp_path))

    c = TestClient(web_app.app)
    r = c.get(f"/api/download-pack/prescription_machine/{task}")
    assert r.status_code == 200

    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())

    # The disk-only _dji suffix is hidden behind DJI's canonical basename.
    assert names == {
        "DJI/RX/rice_prescription_ms.tif",
        "DJI/RX/rice_prescription_ms.tfw",
        "DJI/RX/rice_prescription_ms.prj",
    }
    with MemoryFile(z.read("DJI/RX/rice_prescription_ms.tif")) as memory_file:
        with memory_file.open() as dataset:
            assert dataset.tags()['raster_role'] == 'MACHINE_EXECUTION_RASTER'
            assert dataset.tags()['dose_unit'] == 'kg_product_per_mu'
            assert dataset.tags()['unit'] == 'kg/mu'
            assert dataset.nodata == -9999.0
    assert not any("_dji" in n for n in names)
    assert not any(n.endswith("rice_n_req_ms.tif") for n in names)

    # Should include only same-named tfw
    assert any(n.endswith("rice_prescription_ms.tfw") for n in names)
    assert not any(n.endswith("rice_n_req_ms.tfw") for n in names)

    # Must not include overlay
    assert not any(n.endswith("fertilizer_overlay.png") for n in names)


def test_prescription_machine_zip_keeps_tif_tfw_prj_consistent(tmp_path, monkeypatch):
    task = '20260810_georeference_regression'
    out_dir = tmp_path / task
    prescription_dir = out_dir / 'prescription_tif'
    prescription_dir.mkdir(parents=True)
    tif = prescription_dir / 'rice_prescription_ms_dji.tif'
    source_transform = Affine.translation(120.3039, 33.9130) * Affine.scale(5e-7, -5e-7)

    write_machine_geotiff(
        str(tif),
        np.arange(400 * 200, dtype=np.float32).reshape(400, 200),
        source_transform,
        'EPSG:4326',
        max_pixels=5_000,
        extra_tags={
            'raster_role': 'MACHINE_EXECUTION_RASTER',
            'dose_unit': 'kg_product_per_mu',
            'unit': 'kg/mu',
            'fertilizer_quantity_type': 'product',
            'source_internal_unit': 'kg_product_per_ha',
            'unit_conversion': 'kg_ha_div_15_to_kg_mu',
        },
    )
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(tmp_path))

    response = TestClient(web_app.app).get(f'/api/download-pack/prescription_machine/{task}')
    assert response.status_code == 200

    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        names = bundle.namelist()
        assert set(names) == {
            'DJI/RX/rice_prescription_ms.tif',
            'DJI/RX/rice_prescription_ms.tfw',
            'DJI/RX/rice_prescription_ms.prj',
        }
        tif_name = next(name for name in names if name.endswith('rice_prescription_ms.tif'))
        tfw_name = next(name for name in names if name.endswith('rice_prescription_ms.tfw'))
        prj_name = next(name for name in names if name.endswith('rice_prescription_ms.prj'))
        tfw = tuple(float(line) for line in bundle.read(tfw_name).decode('utf-8').splitlines())
        prj_crs = CRS.from_wkt(bundle.read(prj_name).decode('utf-8'))
        with MemoryFile(bundle.read(tif_name)) as memory_file:
            with memory_file.open() as dataset:
                assert np.allclose(tfw, affine_to_tfw(dataset.transform), rtol=0.0, atol=1e-12)
                assert prj_crs == dataset.crs
                assert dataset.tags()['raster_role'] == 'MACHINE_EXECUTION_RASTER'
                assert dataset.tags()['dose_unit'] == 'kg_product_per_mu'
                assert dataset.tags()['unit'] == 'kg/mu'


@pytest.mark.parametrize(
    ('dose_unit', 'unit', 'unit_conversion'),
    [
        (
            'jin_product_per_mu',
            'jin/mu',
            'kg_ha_div_7.5_to_jin_mu',
        ),
        ('kg_product_per_ha', 'kg/ha', 'identity'),
    ],
)
def test_prescription_machine_zip_rejects_wrong_or_legacy_unit_dji_filename(
    tmp_path,
    monkeypatch,
    dose_unit,
    unit,
    unit_conversion,
):
    task = '20260811_wrong_machine_unit'
    out_dir = tmp_path / task
    out_dir.mkdir(parents=True)
    tif = out_dir / 'rice_prescription_ms_dji.tif'
    write_machine_geotiff(
        str(tif),
        np.full((2, 2), 131.780197, dtype=np.float32),
        Affine.translation(120.0, 30.0) * Affine.scale(0.0001, -0.0001),
        'EPSG:4326',
        extra_tags={
            'raster_role': 'MACHINE_EXECUTION_RASTER',
            'dose_unit': 'kg_product_per_mu',
            'unit': 'kg/mu',
            'fertilizer_quantity_type': 'product',
            'source_internal_unit': 'kg_product_per_ha',
            'unit_conversion': 'kg_ha_div_15_to_kg_mu',
        },
    )
    with rasterio.open(tif, 'r+') as dataset:
        dataset.update_tags(
            UNIT=unit,
            unit=unit,
            dose_unit=dose_unit,
            unit_conversion=unit_conversion,
        )
    monkeypatch.setattr(web_app, 'OUTPUT_BASE_STR', str(tmp_path))

    response = TestClient(web_app.app).get(
        f'/api/download-pack/prescription_machine/{task}'
    )

    assert response.status_code == 409
    assert response.json()['code'] == 'CONFLICT'

