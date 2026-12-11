"""Compare crop footprints between two field boundary vector files.

This is a diagnostics tool to verify whether boundary vector changes keep the
same crop region, and therefore keep downstream calculations comparable.

Outputs a JSON-like report to stdout.

Usage (PowerShell):
    python tools/compare_boundaries.py --image data/input/real_multi_band.tif \
        --boundary-a resources/input/faycn.shp --boundary-b resources/input/faycn.shp

Notes:
- Will reproject vectors to match raster CRS when needed.
- Uses rasterio.mask to compute the crop window.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from typing import Any, Dict, Tuple

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.mask import mask


@dataclass
class CropFootprint:
    boundary_path: str
    raster_path: str
    raster_crs: str | None
    vector_crs: str | None
    width: int
    height: int
    bounds: Tuple[float, float, float, float]
    pixel_count: int
    pixel_size_x: float
    pixel_size_y: float
    area_m2: float


def _read_union_geom(boundary_path: str, target_crs) -> Tuple[Any, str | None]:
    if not os.path.exists(boundary_path):
        raise FileNotFoundError(boundary_path)
    gdf = gpd.read_file(boundary_path)
    v_crs = gdf.crs.to_string() if gdf.crs else None
    if target_crs is not None and gdf.crs is not None and gdf.crs != target_crs:
        gdf = gdf.to_crs(target_crs)
    # geopandas 0.14+: unary_union 已弃用，推荐 union_all()
    try:
        geom = gdf.geometry.union_all()
    except Exception:
        geom = gdf.unary_union
    return geom, v_crs


def compute_crop_footprint(raster_path: str, boundary_path: str) -> CropFootprint:
    if not os.path.exists(raster_path):
        raise FileNotFoundError(raster_path)

    with rasterio.open(raster_path) as src:
        raster_crs = src.crs.to_string() if src.crs else None
        geom, vector_crs = _read_union_geom(boundary_path, src.crs)
        out_image, out_transform = mask(src, [geom], crop=True, filled=False)

        # out_image: (bands, h, w)
        height = int(out_image.shape[1])
        width = int(out_image.shape[2])

        # Any band works for pixel count; use mask from band 1
        if np.ma.isMaskedArray(out_image):
            m = out_image.mask
            # mask can be (bands,h,w) or (h,w)
            if m.ndim == 3:
                m2 = m[0]
            else:
                m2 = m
            pixel_count = int(np.count_nonzero(~m2))
        else:
            pixel_count = int(height * width)

        pixel_size_x = float(abs(out_transform.a))
        pixel_size_y = float(abs(out_transform.e))
        area_m2 = float(pixel_count) * pixel_size_x * pixel_size_y

        # bounds from the crop transform + shape
        left = float(out_transform.c)
        top = float(out_transform.f)
        right = left + width * float(out_transform.a)
        bottom = top + height * float(out_transform.e)
        bounds = (min(left, right), min(bottom, top), max(left, right), max(bottom, top))

        return CropFootprint(
            boundary_path=boundary_path,
            raster_path=raster_path,
            raster_crs=raster_crs,
            vector_crs=vector_crs,
            width=width,
            height=height,
            bounds=bounds,
            pixel_count=pixel_count,
            pixel_size_x=pixel_size_x,
            pixel_size_y=pixel_size_y,
            area_m2=area_m2,
        )


def _iou_bounds(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return float(inter / union) if union > 0 else 0.0


def compare_boundaries(raster_path: str, boundary_a: str, boundary_b: str) -> Dict[str, Any]:
    fa = compute_crop_footprint(raster_path, boundary_a)
    fb = compute_crop_footprint(raster_path, boundary_b)

    area_ratio = float(fb.area_m2 / fa.area_m2) if fa.area_m2 > 0 else None
    pix_ratio = float(fb.pixel_count / fa.pixel_count) if fa.pixel_count > 0 else None

    bounds_iou = _iou_bounds(fa.bounds, fb.bounds)

    report: Dict[str, Any] = {
        "raster": os.path.normpath(raster_path),
        "a": {
            "boundary": os.path.normpath(boundary_a),
            "raster_crs": fa.raster_crs,
            "vector_crs": fa.vector_crs,
            "width": fa.width,
            "height": fa.height,
            "pixel_count": fa.pixel_count,
            "pixel_size_x": fa.pixel_size_x,
            "pixel_size_y": fa.pixel_size_y,
            "area_m2": fa.area_m2,
            "area_ha": fa.area_m2 / 10000.0,
            "bounds": fa.bounds,
        },
        "b": {
            "boundary": os.path.normpath(boundary_b),
            "raster_crs": fb.raster_crs,
            "vector_crs": fb.vector_crs,
            "width": fb.width,
            "height": fb.height,
            "pixel_count": fb.pixel_count,
            "pixel_size_x": fb.pixel_size_x,
            "pixel_size_y": fb.pixel_size_y,
            "area_m2": fb.area_m2,
            "area_ha": fb.area_m2 / 10000.0,
            "bounds": fb.bounds,
        },
        "diff": {
            "area_ratio_b_over_a": area_ratio,
            "pixel_ratio_b_over_a": pix_ratio,
            "bounds_iou": bounds_iou,
            "area_delta_m2": fb.area_m2 - fa.area_m2,
            "pixel_delta": fb.pixel_count - fa.pixel_count,
        },
    }
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare raster crop footprints between two boundary vectors")
    parser.add_argument("--image", required=True, help="Path to multi-band GeoTIFF")
    parser.add_argument("--boundary-a", required=True, help="Boundary vector A (baseline)")
    parser.add_argument("--boundary-b", required=True, help="Boundary vector B (to compare)")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    args = parser.parse_args()

    report = compare_boundaries(args.image, args.boundary_a, args.boundary_b)
    if args.pretty:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
