"""Generate minimal mock GIS test data.

Why this exists
---------------
The real project data (multi-band orthophoto GeoTIFF, field boundary files, etc.)
can be hundreds of MB and should not live in git. Some tests are therefore
`skip`ped if those files are missing.

This script generates *tiny but valid* stand-ins so the skipped tests can run.

It creates:
- data/input/real_multi_band.tif
- resources/input/real_multi_band.tif

Both are small multi-band GeoTIFFs (default: 64x64, 5 bands, uint16) with a
basic georeference.

Usage
-----
    python tools/generate_mock_data.py

Optional args:
    python tools/generate_mock_data.py --size 128 --bands 5

"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import numpy as np


def _write_tif(path: Path, *, size: int, bands: int, dtype: str = "uint16") -> None:
    try:
        import rasterio
        from rasterio.transform import from_origin
    except Exception as e:  # pragma: no cover
        raise SystemExit(
            "rasterio is required to generate mock .tif files. "
            "Install dependencies from requirements.txt first.\n"
            f"Import error: {e}"
        )

    path.parent.mkdir(parents=True, exist_ok=True)

    # Deterministic synthetic content.
    rng = np.random.default_rng(0)
    arr = rng.integers(0, 2000, size=(bands, size, size), dtype=np.dtype(dtype))

    # Simple georeference in EPSG:4326. Pixel size roughly ~1e-5 deg (~1m at equator).
    transform = from_origin(120.0, 30.0, 1e-5, 1e-5)

    profile = {
        "driver": "GTiff",
        "height": size,
        "width": size,
        "count": bands,
        "dtype": dtype,
        "crs": "EPSG:4326",
        "transform": transform,
        "tiled": False,
        "compress": "deflate",
    }

    with rasterio.open(path, "w", **profile) as dst:
        dst.write(arr)


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate minimal mock GIS test data")
    parser.add_argument("--size", type=int, default=64, help="Raster width/height in pixels")
    parser.add_argument("--bands", type=int, default=5, help="Number of bands")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]

    targets = [
        repo_root / "data" / "input" / "real_multi_band.tif",
        repo_root / "resources" / "input" / "real_multi_band.tif",
    ]

    for t in targets:
        _write_tif(t, size=args.size, bands=args.bands)
        print(f"[mock-data] wrote: {t.relative_to(repo_root)} ({os.path.getsize(t)} bytes)")

    print("[mock-data] done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

