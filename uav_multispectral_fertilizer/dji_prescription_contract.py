"""Canonical fertilizer-machine prescription contract shared by this service.

The agronomic kernels may keep their native units.  Only this boundary writes
machine execution rasters and DJI Agras microSD packages.
"""

from __future__ import annotations

import math
import os
import re
import sys
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.io import MemoryFile
from rasterio.transform import Affine, array_bounds
from rasterio.warp import calculate_default_transform, reproject

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
from algorithm_runtime.bounded_raster import (
    MemoryExecutionContract,
    StreamingStatistics,
    gdal_warp_memory_mib,
    iter_windows,
    plan_for_dataset,
    write_array_windowed,
)


CANONICAL_PRESCRIPTION_OUTPUT_UNIT = "kg/mu"
CANONICAL_PRESCRIPTION_DISPLAY_UNIT = "公斤/亩"
PRESCRIPTION_MACHINE_RATE_SEMANTICS = "fertilizer_product"
MACHINE_TIFF_DTYPE = "float32"
MACHINE_TIFF_BANDS = 1
MACHINE_TIFF_NODATA = -9999.0
DJI_IMPORT_MODE = "AGRAS_MICROSD_THIRD_PARTY_PRESCRIPTION"
DJI_PACKAGE_ROOT = "DJI/RX"

_KG_HA_PER_KG_MU = 15.0
_KG_PER_JIN = 0.5
_SAFE_BASENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")


class PrescriptionContractError(ValueError):
    """The machine prescription cannot be exported safely."""


def _finite_float(value: Any, name: str) -> float:
    if value is None or isinstance(value, (bool, np.bool_)):
        raise PrescriptionContractError(f"{name} must be a finite number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise PrescriptionContractError(f"{name} must be a finite number") from exc
    if not math.isfinite(parsed):
        raise PrescriptionContractError(f"{name} must be a finite number")
    return parsed


def kg_per_ha_to_kg_per_mu(value: Any) -> float:
    return _finite_float(value, "kg_per_ha") / _KG_HA_PER_KG_MU


def kg_per_mu_to_kg_per_ha(value: Any) -> float:
    return _finite_float(value, "kg_per_mu") * _KG_HA_PER_KG_MU


def jin_per_mu_to_kg_per_mu(value: Any) -> float:
    return _finite_float(value, "jin_per_mu") * _KG_PER_JIN


def kg_per_mu_to_jin_per_mu(value: Any) -> float:
    return _finite_float(value, "kg_per_mu") / _KG_PER_JIN


def normalize_prescription_rate(
    values: np.ndarray,
    *,
    source_unit: str,
    valid_mask: np.ndarray | None = None,
    source_nodata: float | None = None,
) -> np.ndarray:
    """Normalize product-fertilizer rates directly to float32 kg/mu once."""
    source = np.asarray(values)
    if source.ndim != 2:
        raise PrescriptionContractError("prescription rate array must be 2-D")
    numeric = source.astype(np.float64, copy=False)
    valid = np.isfinite(numeric)
    if source_nodata is not None:
        valid &= numeric != _finite_float(source_nodata, "source_nodata")
    if valid_mask is not None:
        mask = np.asarray(valid_mask, dtype=bool)
        if mask.shape != source.shape:
            raise PrescriptionContractError("valid_mask shape does not match rate array")
        valid &= mask
    if not np.any(valid):
        raise PrescriptionContractError("machine prescription has no valid pixels")
    if np.any(numeric[valid] < 0.0):
        raise PrescriptionContractError("machine prescription contains negative rates")

    unit = str(source_unit or "").strip().lower().replace(" ", "")
    if unit in {"kg/mu", "kg_per_mu", "kgproduct/mu", "kg_product_per_mu"}:
        factor = 1.0
    elif unit in {"kg/ha", "kg_per_ha", "kgproduct/ha", "kg_product_per_ha"}:
        factor = kg_per_ha_to_kg_per_mu(1.0)
    elif unit in {"jin/mu", "jin_per_mu", "jinproduct/mu", "jin_product_per_mu"}:
        factor = jin_per_mu_to_kg_per_mu(1.0)
    else:
        raise PrescriptionContractError(f"unsupported prescription source unit: {source_unit}")

    output = np.full(source.shape, np.float32(MACHINE_TIFF_NODATA), dtype=np.float32)
    output[valid] = (numeric[valid] * factor).astype(np.float32)
    return output


def safe_ascii_basename(value: str) -> str:
    name = os.path.splitext(os.path.basename(str(value or "")))[0]
    if not _SAFE_BASENAME.fullmatch(name):
        raise PrescriptionContractError(f"unsafe machine prescription basename: {value!r}")
    return name


def _tfw_values(transform: Affine) -> tuple[float, float, float, float, float, float]:
    return (
        float(transform.a),
        float(transform.d),
        float(transform.b),
        float(transform.e),
        float(transform.c + (transform.a + transform.b) / 2.0),
        float(transform.f + (transform.d + transform.e) / 2.0),
    )


def affine_to_tfw(transform: Affine) -> tuple[float, float, float, float, float, float]:
    """Return the standard pixel-center world-file tuple for an affine transform."""
    return _tfw_values(transform)


def sync_machine_sidecars(tif_path: str) -> tuple[str, str]:
    path = os.path.realpath(tif_path)
    with rasterio.open(path) as dataset:
        transform = dataset.transform
        crs = dataset.crs
    if crs is None:
        raise PrescriptionContractError("machine GeoTIFF is missing CRS")
    base = os.path.splitext(path)[0]
    tfw_path = base + ".tfw"
    prj_path = base + ".prj"
    with open(tfw_path, "w", encoding="ascii", newline="\n") as stream:
        stream.write("\n".join(f"{value:.15g}" for value in _tfw_values(transform)) + "\n")
    with open(prj_path, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(crs.to_wkt())
    return tfw_path, prj_path


def _scaled_shape_transform(
    width: int,
    height: int,
    transform: Affine,
    *,
    max_pixels: int | None,
) -> tuple[int, int, Affine]:
    if not max_pixels or width * height <= int(max_pixels):
        return width, height, transform
    scale = math.sqrt((width * height) / float(max_pixels))
    new_width = max(1, int(math.floor(width / scale)))
    new_height = max(1, int(math.floor(height / scale)))
    return (
        new_width,
        new_height,
        transform * Affine.scale(width / float(new_width), height / float(new_height)),
    )


def write_machine_geotiff(
    path: str,
    rates_kg_per_mu: np.ndarray,
    transform: Affine,
    crs: Any,
    *,
    target_crs: Any | None = None,
    max_pixels: int | None = None,
    compress: str | None = None,
    extra_tags: dict[str, Any] | None = None,
) -> str:
    """Write a single-band float32 kg/mu machine raster with true reprojection."""
    safe_ascii_basename(path)
    src_crs = CRS.from_user_input(crs) if crs is not None else None
    if src_crs is None:
        raise PrescriptionContractError("source CRS is required")
    dst_crs = CRS.from_user_input(target_crs) if target_crs is not None else src_crs
    src_transform = Affine(*transform[:6])
    disk_backed_source = isinstance(rates_kg_per_mu, np.memmap)
    if disk_backed_source:
        source = rates_kg_per_mu
        found_valid = False
        for row0 in range(0, source.shape[0], 512):
            for col0 in range(0, source.shape[1], 512):
                block = np.asarray(source[row0 : row0 + 512, col0 : col0 + 512], dtype=np.float32)
                valid = np.isfinite(block) & (block != np.float32(MACHINE_TIFF_NODATA))
                if np.any(block[valid] < 0.0):
                    raise PrescriptionContractError("machine prescription contains negative rates")
                found_valid = found_valid or bool(np.any(valid))
        if not found_valid:
            raise PrescriptionContractError("machine prescription has no valid pixels")
    else:
        source = normalize_prescription_rate(
            rates_kg_per_mu,
            source_unit=CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
            source_nodata=MACHINE_TIFF_NODATA,
        )
    src_height, src_width = source.shape

    if src_crs == dst_crs:
        dst_width, dst_height, dst_transform = _scaled_shape_transform(
            src_width, src_height, src_transform, max_pixels=max_pixels
        )
    else:
        bounds = array_bounds(src_height, src_width, src_transform)
        dst_transform, dst_width, dst_height = calculate_default_transform(
            src_crs, dst_crs, src_width, src_height, *bounds
        )
        dst_width, dst_height, dst_transform = _scaled_shape_transform(
            dst_width, dst_height, dst_transform, max_pixels=max_pixels
        )

    direct_write = (
        src_crs == dst_crs
        and src_width == dst_width
        and src_height == dst_height
        and src_transform == dst_transform
    )

    profile: dict[str, Any] = {
        "driver": "GTiff",
        "width": int(dst_width),
        "height": int(dst_height),
        "count": MACHINE_TIFF_BANDS,
        "dtype": MACHINE_TIFF_DTYPE,
        "crs": dst_crs,
        "transform": dst_transform,
        "nodata": MACHINE_TIFF_NODATA,
    }
    if compress:
        profile["compress"] = compress
    tags = {
        "UNIT": CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
        "RATE_SEMANTICS": PRESCRIPTION_MACHINE_RATE_SEMANTICS,
        "NODATA": str(MACHINE_TIFF_NODATA),
        "NORMALIZED": "false",
        "raster_role": "MACHINE_PRESCRIPTION",
        "unit": CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
        "rate_semantics": PRESCRIPTION_MACHINE_RATE_SEMANTICS,
        "fertilizer_quantity_type": "product",
        "resampling": "nearest",
    }
    tags.update({str(k): str(v) for k, v in (extra_tags or {}).items() if v is not None})
    os.makedirs(os.path.dirname(os.path.realpath(path)) or ".", exist_ok=True)
    with rasterio.open(path, "w", **profile) as dataset:
        contract = MemoryExecutionContract.from_environment(
            live_input_bands=1,
            input_itemsize=np.dtype(source.dtype).itemsize,
            live_compute_arrays=1 if not direct_write else 0,
            compute_itemsize=4,
            live_output_arrays=1,
            output_itemsize=4,
        )
        plan = plan_for_dataset(dataset, contract=contract)
        if direct_write:
            if disk_backed_source:
                for window in iter_windows(dataset.width, dataset.height, plan):
                    rows = slice(int(window.row_off), int(window.row_off + window.height))
                    cols = slice(int(window.col_off), int(window.col_off + window.width))
                    block = np.asarray(source[rows, cols], dtype=np.float32)
                    dataset.write(
                        np.where(np.isfinite(block), block, np.float32(MACHINE_TIFF_NODATA)).astype(
                            np.float32, copy=False
                        ),
                        1,
                        window=window,
                    )
            else:
                write_array_windowed(dataset, source, band_index=1, plan=plan)
        else:
            # A rasterio band destination lets GDAL stream directly into the
            # output dataset instead of allocating a second full-scene array.
            reproject(
                source=source,
                destination=rasterio.band(dataset, 1),
                src_transform=src_transform,
                src_crs=src_crs,
                dst_transform=dst_transform,
                dst_crs=dst_crs,
                src_nodata=(np.nan if disk_backed_source else MACHINE_TIFF_NODATA),
                dst_nodata=MACHINE_TIFF_NODATA,
                resampling=Resampling.nearest,
                warp_mem_limit=gdal_warp_memory_mib(contract),
            )
        dataset.set_band_description(1, "Fertilizer product rate (kg/mu)")
        dataset.update_tags(**tags)
        dataset.update_tags(1, UNIT=CANONICAL_PRESCRIPTION_OUTPUT_UNIT, RATE_SEMANTICS=PRESCRIPTION_MACHINE_RATE_SEMANTICS)
    sync_machine_sidecars(path)
    validate_machine_geotiff(path, require_sidecars=True)
    return path


def _validate_dataset(dataset: rasterio.io.DatasetReader) -> dict[str, Any]:
    errors: list[str] = []
    if dataset.count != MACHINE_TIFF_BANDS:
        errors.append("bands")
    if dataset.dtypes[0] != MACHINE_TIFF_DTYPE:
        errors.append("dtype")
    if dataset.nodata is None or not np.isclose(dataset.nodata, MACHINE_TIFF_NODATA):
        errors.append("nodata")
    if dataset.crs is None:
        errors.append("crs")
    transform = dataset.transform
    if transform == Affine.identity() or abs(transform.a * transform.e - transform.b * transform.d) <= 0.0:
        errors.append("transform")
    tags = dataset.tags()
    band_tags = dataset.tags(1)
    if (tags.get("UNIT") or tags.get("unit") or band_tags.get("UNIT")) != CANONICAL_PRESCRIPTION_OUTPUT_UNIT:
        errors.append("UNIT")
    if (
        tags.get("RATE_SEMANTICS")
        or tags.get("rate_semantics")
        or band_tags.get("RATE_SEMANTICS")
    ) != PRESCRIPTION_MACHINE_RATE_SEMANTICS:
        errors.append("RATE_SEMANTICS")
    if str(tags.get("NORMALIZED", "")).lower() != "false":
        errors.append("NORMALIZED")
    contract = MemoryExecutionContract.from_environment(
        live_input_bands=1,
        input_itemsize=np.dtype(dataset.dtypes[0]).itemsize,
        live_compute_arrays=1,
        compute_itemsize=1,
        live_output_arrays=0,
    )
    plan = plan_for_dataset(dataset, contract=contract)
    stats = StreamingStatistics()
    has_nonfinite = False
    has_negative = False
    for window in iter_windows(dataset.width, dataset.height, plan):
        array = dataset.read(1, window=window)
        has_nonfinite = has_nonfinite or bool(np.any(~np.isfinite(array)))
        valid = np.isfinite(array) & (array != np.float32(MACHINE_TIFF_NODATA))
        if np.any(valid):
            has_negative = has_negative or bool(np.any(array[valid] < 0.0))
            stats.update(array, valid)
    if has_nonfinite:
        errors.append("nonfinite_pixels")
    summary = stats.as_dict()
    if int(summary["count"]) <= 0:
        errors.append("valid_pixels")
    elif has_negative:
        errors.append("negative_rates")
    bounds = dataset.bounds
    if not all(math.isfinite(float(v)) for v in bounds) or bounds.left == bounds.right or bounds.bottom == bounds.top:
        errors.append("bounds")
    if errors:
        raise PrescriptionContractError("machine GeoTIFF contract failed: " + ", ".join(errors))
    return {
        "unit": CANONICAL_PRESCRIPTION_OUTPUT_UNIT,
        "rate_semantics": PRESCRIPTION_MACHINE_RATE_SEMANTICS,
        "dtype": dataset.dtypes[0],
        "bands": int(dataset.count),
        "nodata": float(dataset.nodata),
        "crs": str(dataset.crs),
        "transform": [float(v) for v in transform[:6]],
        "bounds": [float(v) for v in bounds],
        "valid_count": int(summary["count"]),
        "min_rate_kg_per_mu": float(summary["min"]),
        "mean_rate_kg_per_mu": float(summary["mean"]),
        "max_rate_kg_per_mu": float(summary["max"]),
    }


def _validate_sidecar_bytes(tfw_bytes: bytes, prj_bytes: bytes, transform: Affine, crs: CRS) -> None:
    try:
        tfw = tuple(float(v) for v in tfw_bytes.decode("ascii").splitlines() if v.strip())
    except (UnicodeDecodeError, ValueError) as exc:
        raise PrescriptionContractError("invalid TFW") from exc
    if len(tfw) != 6 or not np.allclose(tfw, _tfw_values(transform), rtol=0.0, atol=1e-10):
        raise PrescriptionContractError("TFW does not match GeoTIFF transform")
    try:
        prj_crs = CRS.from_wkt(prj_bytes.decode("utf-8"))
    except Exception as exc:
        raise PrescriptionContractError("invalid PRJ") from exc
    if prj_crs != crs:
        raise PrescriptionContractError("PRJ does not match GeoTIFF CRS")


def validate_machine_geotiff(path: str, *, require_sidecars: bool = True) -> dict[str, Any]:
    with rasterio.open(path) as dataset:
        result = _validate_dataset(dataset)
        transform = dataset.transform
        crs = dataset.crs
    if require_sidecars:
        base = os.path.splitext(path)[0]
        tfw_path, prj_path = base + ".tfw", base + ".prj"
        if not os.path.isfile(tfw_path) or not os.path.isfile(prj_path):
            raise PrescriptionContractError("machine GeoTIFF sidecars are missing")
        _validate_sidecar_bytes(Path(tfw_path).read_bytes(), Path(prj_path).read_bytes(), transform, crs)
    return result


def validate_dji_rx_package(zip_path: str) -> dict[str, Any]:
    with zipfile.ZipFile(zip_path, "r") as archive:
        if archive.testzip() is not None:
            raise PrescriptionContractError("DJI package CRC validation failed")
        names = archive.namelist()
        for name in names:
            posix = PurePosixPath(name.replace("\\", "/"))
            if posix.is_absolute() or ".." in posix.parts or ":" in name:
                raise PrescriptionContractError(f"unsafe ZIP member: {name}")
        tifs = [name for name in names if name.lower().endswith((".tif", ".tiff"))]
        if len(tifs) != 1 or not tifs[0].startswith(DJI_PACKAGE_ROOT + "/"):
            raise PrescriptionContractError("DJI package must contain exactly one DJI/RX machine TIFF")
        tif_name = tifs[0]
        base, _ = os.path.splitext(tif_name)
        tfw_name, prj_name = base + ".tfw", base + ".prj"
        if tfw_name not in names or prj_name not in names:
            raise PrescriptionContractError("DJI package sidecars are missing or mismatched")
        if set(names) != {tif_name, tfw_name, prj_name}:
            raise PrescriptionContractError("DJI package contains unexpected or ambiguous members")
        with MemoryFile(archive.read(tif_name)) as memory:
            with memory.open() as dataset:
                result = _validate_dataset(dataset)
                transform = dataset.transform
                crs = dataset.crs
        _validate_sidecar_bytes(archive.read(tfw_name), archive.read(prj_name), transform, crs)
    return {**result, "layout": f"{DJI_PACKAGE_ROOT}/<basename>.tif|tfw|prj", "tif_member": tif_name}


def build_dji_rx_package(
    machine_tif_path: str,
    zip_path: str,
    *,
    package_basename: str | None = None,
) -> str:
    validate_machine_geotiff(machine_tif_path, require_sidecars=True)
    basename = safe_ascii_basename(package_basename or machine_tif_path)
    source_base = os.path.splitext(machine_tif_path)[0]
    members = {
        machine_tif_path: f"{DJI_PACKAGE_ROOT}/{basename}.tif",
        source_base + ".tfw": f"{DJI_PACKAGE_ROOT}/{basename}.tfw",
        source_base + ".prj": f"{DJI_PACKAGE_ROOT}/{basename}.prj",
    }
    os.makedirs(os.path.dirname(os.path.realpath(zip_path)) or ".", exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for source, arcname in members.items():
            archive.write(source, arcname)
    validate_dji_rx_package(zip_path)
    return zip_path


__all__ = [
    "CANONICAL_PRESCRIPTION_OUTPUT_UNIT",
    "CANONICAL_PRESCRIPTION_DISPLAY_UNIT",
    "PRESCRIPTION_MACHINE_RATE_SEMANTICS",
    "MACHINE_TIFF_DTYPE",
    "MACHINE_TIFF_BANDS",
    "MACHINE_TIFF_NODATA",
    "DJI_IMPORT_MODE",
    "DJI_PACKAGE_ROOT",
    "PrescriptionContractError",
    "kg_per_ha_to_kg_per_mu",
    "kg_per_mu_to_kg_per_ha",
    "jin_per_mu_to_kg_per_mu",
    "kg_per_mu_to_jin_per_mu",
    "normalize_prescription_rate",
    "safe_ascii_basename",
    "affine_to_tfw",
    "sync_machine_sidecars",
    "write_machine_geotiff",
    "validate_machine_geotiff",
    "build_dji_rx_package",
    "validate_dji_rx_package",
]
