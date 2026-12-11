"""Utilities for handling optional boundary shapefile uploads in the web app.

Supported inputs
- A single *.zip containing a shapefile set: .shp + .shx + .dbf (+ optional .prj/.cpg).
- A single *.shp if sidecar files are already present in the same directory (best-effort).

The web UI prefers zip uploads because multipart upload of multiple sidecars is awkward.
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path


def _safe_extract_zip(zip_path: str, dest_dir: str) -> None:
    """Extract zip to dest_dir with ZipSlip protection."""
    dest = Path(dest_dir).resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            # Normalize path and ensure it stays within dest
            target = (dest / member.filename).resolve()
            if not str(target).startswith(str(dest) + os.sep) and target != dest:
                raise ValueError("Invalid zip: path traversal detected")
        zf.extractall(dest)


def prepare_boundary_from_upload(upload_path: str, *, work_dir: str) -> str:
    """Prepare a boundary shapefile path from an uploaded file.

    Parameters
    ----------
    upload_path:
        Path to an uploaded file (.zip or .shp)
    work_dir:
        Directory to unpack/copy boundary files into.

    Returns
    -------
    str
        A path to a .shp file that can be used by geopandas.

    Raises
    ------
    ValueError
        If the input isn't a supported archive or doesn't contain a valid shapefile.
    """
    p = Path(upload_path)
    if not p.exists():
        raise ValueError("boundary upload not found")

    os.makedirs(work_dir, exist_ok=True)

    suffix = p.suffix.lower()
    if suffix == ".zip":
        _safe_extract_zip(str(p), work_dir)
        # Find a shp in extracted content
        shps = list(Path(work_dir).rglob("*.shp"))
        if not shps:
            raise ValueError("zip does not contain .shp")
        # Prefer a top-level shp with required sidecars
        for shp in shps:
            base = shp.with_suffix("")
            if base.with_suffix(".shx").exists() and base.with_suffix(".dbf").exists():
                return str(shp)
        # Fallback to the first shp
        return str(shps[0])

    if suffix == ".shp":
        # Expect required sidecars in the same directory
        base = p.with_suffix("")
        if not (base.with_suffix(".shx").exists() and base.with_suffix(".dbf").exists()):
            raise ValueError(".shp sidecar files (.shx/.dbf) missing; please upload a zip")
        return str(p)

    raise ValueError("unsupported boundary file type (use .zip or .shp)")

