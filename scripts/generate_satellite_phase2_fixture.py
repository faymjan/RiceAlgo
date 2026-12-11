"""Recreate the synthetic georeferenced Satellite fixture used in Phase 2.

The pixel formula and georeference are the 256x256 expansion of the existing
Satellite DJI contract fixture.  Reprojection to EPSG:4326 produces the
275x235 (64,625 pixel) machine raster recorded by the Phase 2 E2E report.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import calculate_default_transform


def generate(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows, cols = np.indices((256, 256))
    red = (900 + rows * 3).astype(np.uint16)
    rededge = (1100 + cols * 5).astype(np.uint16)
    nir = (2100 + rows * 4 + cols * 2).astype(np.uint16)
    transform = from_origin(500000.0, 3500000.0, 10.0, 10.0)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=256,
        height=256,
        count=3,
        dtype="uint16",
        crs="EPSG:32650",
        transform=transform,
    ) as dataset:
        dataset.write(red, 1)
        dataset.write(rededge, 2)
        dataset.write(nir, 3)
        dataset.set_band_description(1, "red")
        dataset.set_band_description(2, "rededge")
        dataset.set_band_description(3, "nir")

    left, bottom, right, top = rasterio.transform.array_bounds(256, 256, transform)
    _, width, height = calculate_default_transform(
        "EPSG:32650", "EPSG:4326", 256, 256, left, bottom, right, top
    )
    if (width, height) != (275, 235):
        raise RuntimeError(f"unexpected WGS84 fixture dimensions: {width}x{height}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    generate(args.output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
