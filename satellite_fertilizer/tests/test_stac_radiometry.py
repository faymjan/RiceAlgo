"""P0 regression tests for metadata-driven Sentinel-2 radiometry."""

from __future__ import annotations

import numpy as np
import pytest

from processing import _normalize_sentinel_dn_to_reflectance, calculate_index, generate_nfoa_prescription
from rx_service import _asset_radiometry, _dataset_band_radiometry, _write_dataset_radiometry


class _Asset:
    def __init__(self, raster_bands):
        self.extra_fields = {"raster:bands": raster_bands}


def test_scale_offset_single_band_is_applied_to_that_band_only() -> None:
    red, nir, rededge = _normalize_sentinel_dn_to_reflectance(
        np.array([[2000.0]], dtype=np.float32),
        np.array([[5000.0]], dtype=np.float32),
        np.array([[3000.0]], dtype=np.float32),
        band_radiometry={"red": {"scale": 0.0001, "offset": -0.1}},
    )

    assert red[0, 0] == pytest.approx(0.1)
    # Missing metadata retains the legacy fallback for each remaining band.
    assert nir[0, 0] == pytest.approx(0.5)
    assert rededge[0, 0] == pytest.approx(0.3)


def test_scale_offset_is_bound_independently_for_all_bands() -> None:
    transforms = {
        "red": {"scale": 0.0001, "offset": -0.1},
        "nir": {"scale": 0.0002, "offset": -0.2},
        "rededge": {"scale": 0.00005, "offset": -0.05},
    }
    red, nir, rededge = _normalize_sentinel_dn_to_reflectance(
        np.array([[2000.0]], dtype=np.float32),
        np.array([[3000.0]], dtype=np.float32),
        np.array([[6000.0]], dtype=np.float32),
        band_radiometry=transforms,
    )

    assert red[0, 0] == pytest.approx(0.1)
    assert nir[0, 0] == pytest.approx(0.4)
    assert rededge[0, 0] == pytest.approx(0.25)


def test_missing_metadata_keeps_legacy_fixed_divisor_fallback() -> None:
    red, nir, rededge = _normalize_sentinel_dn_to_reflectance(
        np.array([[2000.0]], dtype=np.float32),
        np.array([[5000.0]], dtype=np.float32),
        np.array([[3000.0]], dtype=np.float32),
    )
    assert [float(red[0, 0]), float(nir[0, 0]), float(rededge[0, 0])] == pytest.approx([0.2, 0.5, 0.3])


def test_explicit_identity_metadata_prevents_double_or_heuristic_scaling() -> None:
    red, nir, rededge = _normalize_sentinel_dn_to_reflectance(
        np.array([[2000.0]], dtype=np.float32),
        np.array([[5000.0]], dtype=np.float32),
        np.array([[3000.0]], dtype=np.float32),
        band_radiometry={
            "red": {"scale": 1.0, "offset": 0.0},
            "nir": {"scale": 1.0, "offset": 0.0},
            "rededge": {"scale": 1.0, "offset": 0.0},
        },
    )
    assert [float(red[0, 0]), float(nir[0, 0]), float(rededge[0, 0])] == pytest.approx([2000.0, 5000.0, 3000.0])


def test_ndvi_and_ndre_match_independent_scale_offset_hand_calculation() -> None:
    transforms = {name: {"scale": 0.0001, "offset": -0.1} for name in ("red", "nir", "rededge")}
    red, nir, rededge = _normalize_sentinel_dn_to_reflectance(
        np.array([[2000.0]], dtype=np.float32),
        np.array([[5000.0]], dtype=np.float32),
        np.array([[3000.0]], dtype=np.float32),
        band_radiometry=transforms,
    )
    ndvi = calculate_index(red, nir)
    ndre = calculate_index(rededge, nir)

    assert ndvi[0, 0] == pytest.approx((0.4 - 0.1) / (0.4 + 0.1), rel=2e-6)
    assert ndre[0, 0] == pytest.approx((0.4 - 0.2) / (0.4 + 0.2), rel=2e-6)
    # The configured rice mask's NDVI floor is crossed only after correct decoding.
    assert bool(ndvi[0, 0] > 0.5)
    assert not bool(((0.5 - 0.2) / (0.5 + 0.2)) > 0.5)


def test_valid_mask_matches_independently_decoded_reflectance() -> None:
    shape = (9, 9)
    raw_red = np.full(shape, 2000.0, dtype=np.float32)
    raw_rededge = np.full(shape, 3000.0, dtype=np.float32)
    raw_nir = np.full(shape, 5000.0, dtype=np.float32)
    transforms = {name: {"scale": 0.0001, "offset": -0.1} for name in ("red", "nir", "rededge")}

    raw_result = generate_nfoa_prescription(
        red=raw_red,
        nir=raw_nir,
        rededge=raw_rededge,
        dat=30,
        base_product_kg_mu=10.0,
        n_content_ratio=0.46,
        smooth_size=3,
        band_radiometry=transforms,
    )
    reference_result = generate_nfoa_prescription(
        red=raw_red * 0.0001 - 0.1,
        nir=raw_nir * 0.0001 - 0.1,
        rededge=raw_rededge * 0.0001 - 0.1,
        dat=30,
        base_product_kg_mu=10.0,
        n_content_ratio=0.46,
        smooth_size=3,
    )

    assert np.array_equal(raw_result[3], reference_result[3])
    assert int(np.count_nonzero(raw_result[3])) == 81
    assert raw_result[5]["vi_ref"] == pytest.approx(1.0 / 3.0, rel=2e-6)


def test_asset_raster_extension_metadata_is_parsed_per_band() -> None:
    assert _asset_radiometry(_Asset([{"scale": 0.0001, "offset": -0.1}])) == {
        "scale": 0.0001,
        "offset": -0.1,
        "source": "stac:raster:bands",
    }
    assert _asset_radiometry(_Asset([{"nodata": 0}])) is None


def test_dataset_metadata_probe_uses_explicit_identity_without_guessing(tmp_path) -> None:
    import rasterio
    from rasterio.transform import from_origin

    path = tmp_path / "radiometry.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=1,
        height=1,
        count=3,
        dtype="float32",
        crs="EPSG:32650",
        transform=from_origin(500000, 3500000, 10, 10),
    ) as dst:
        dst.write(np.array([[[2000.0]], [[3000.0]], [[5000.0]]], dtype=np.float32))
    _write_dataset_radiometry(
        str(path),
        ["red", "rededge", "nir"],
        {
            "red": {"scale": 1.0, "offset": 0.0, "source": "stac:raster:bands"},
            "rededge": {"scale": 0.0001, "offset": -0.1, "source": "stac:raster:bands"},
            "nir": {"scale": 0.0002, "offset": -0.2, "source": "stac:raster:bands"},
        },
    )

    with rasterio.open(path) as src:
        mapping = {"red": 1, "rededge": 2, "nir": 3}
        metadata = _dataset_band_radiometry(src, mapping)

    assert metadata == {
        "red": {"scale": 1.0, "offset": 0.0, "source": "dataset_band_metadata"},
        "rededge": {"scale": 0.0001, "offset": -0.1, "source": "dataset_band_metadata"},
        "nir": {"scale": 0.0002, "offset": -0.2, "source": "dataset_band_metadata"},
    }
