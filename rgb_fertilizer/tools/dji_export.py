"""Build a DJI-uploadable prescription pair (tif + tfw) matching the known-good data/ format.

Why this exists
- DJI's third-party prescription upload can be picky.
- The repo already contains a known-good pair under data/:
  - data/prescription_033013.tif
  - data/prescription_033009.tfw
  (note: basenames differ; some portals still accept it; many require same basename)

What this tool does
- Creates a NEW folder with a matched basename:
    <out_dir>/<name>.tif
    <out_dir>/<name>.tfw
    <out_dir>/<name>.prj (optional but recommended)
- The .tif is copied from a source tif.
- The .tfw is generated from the GeoTIFF transform and appends width/height (8-line format)
  to match data/prescription_033009.tfw.

Usage (PowerShell)
    python tools/dji_export.py --src-tif resources/output/<task>/fertilizer_rgb.tif --out-dir resources/output/<task>/dji_upload --name prescription

Then upload:
    prescription.tif + prescription.tfw (+ prescription.prj)
"""

from __future__ import annotations

import argparse
import os
import shutil

import rasterio


def write_dji_tfw_from_tif(src_tif: str, dst_tfw: str) -> None:
    with rasterio.open(src_tif) as ds:
        t = ds.transform
        lines = [
            f"{t.a}",
            f"{t.b}",
            f"{t.d}",
            f"{t.e}",
            f"{t.c}",
            f"{t.f}",
            str(ds.width),
            str(ds.height),
        ]
    os.makedirs(os.path.dirname(dst_tfw), exist_ok=True)
    with open(dst_tfw, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def write_prj_from_tif(src_tif: str, dst_prj: str) -> None:
    with rasterio.open(src_tif) as ds:
        crs = ds.crs
    if not crs:
        return
    try:
        wkt = crs.to_wkt()  # type: ignore[union-attr]
    except Exception:
        wkt = str(crs)
    with open(dst_prj, "w", encoding="utf-8") as f:
        f.write(wkt)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src-tif", required=True, help="Source GeoTIFF to upload (will be copied as-is)")
    ap.add_argument("--out-dir", required=True, help="Output directory")
    ap.add_argument("--name", default="prescription", help="Basename for exported files")
    ap.add_argument("--with-prj", action="store_true", help="Also write a .prj")
    args = ap.parse_args()

    src_tif = os.path.abspath(args.src_tif)
    if not os.path.exists(src_tif):
        raise FileNotFoundError(src_tif)

    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)

    dst_tif = os.path.join(out_dir, f"{args.name}.tif")
    dst_tfw = os.path.join(out_dir, f"{args.name}.tfw")
    dst_prj = os.path.join(out_dir, f"{args.name}.prj")

    shutil.copy2(src_tif, dst_tif)
    write_dji_tfw_from_tif(dst_tif, dst_tfw)
    if args.with_prj:
        write_prj_from_tif(dst_tif, dst_prj)

    print(out_dir)
    print("FILES:")
    print(" -", dst_tif)
    print(" -", dst_tfw)
    if args.with_prj and os.path.exists(dst_prj):
        print(" -", dst_prj)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

