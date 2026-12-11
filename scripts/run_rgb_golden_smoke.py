from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SERVICE_DIR = ROOT / "rgb_fertilizer"
MANIFEST_PATH = ROOT / "fixtures" / "algorithm_golden_cases" / "rgb_fertilization" / "asset_manifest.json"
SOURCE_FILES = (
    "rgb_fertilizer/web_app.py",
    "rgb_fertilizer/prescription_service.py",
    "rgb_fertilizer/processing.py",
    "rgb_fertilizer/requirements.txt",
)
REQUEST_FIELDS = {
    "fertilizer_type": "urea",
    "nitrogen_percent": "46.0",
    "levels": "3",
    "classification_mode": "equal",
    "Ns": "100.0",
    "DAT": "45",
    "x_mode": "r-b",
    "pnc_scale": "10.0",
    "veg_index_mode": "exg",
    "crop_variety": "general",
    "boundary_mode": "auto",
}
TERMINAL = {"success", "finished", "done", "completed", "error", "failed", "fail"}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _canonical_sha(payload: Any) -> str:
    raw = json.dumps(_json_safe(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return _sha256_bytes(raw.encode("utf-8"))


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return _json_safe(value.item())
    return value


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True, encoding="utf-8").strip()


def _source_sha256() -> str:
    digest = hashlib.sha256()
    for relative in SOURCE_FILES:
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update((ROOT / relative).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _resolve_asset(cli_asset: str | None, manifest: dict[str, Any]) -> Path:
    if cli_asset:
        return Path(cli_asset).expanduser().resolve()
    root = os.environ.get("RGB_GOLDEN_ASSET_ROOT")
    if root:
        return (Path(root).expanduser().resolve() / manifest["external_asset_path_hint"]).resolve()
    raise SystemExit("Provide --asset or set RGB_GOLDEN_ASSET_ROOT; no production path is hard-coded.")


def _raster_summary(path: Path) -> dict[str, Any]:
    import numpy as np
    import rasterio

    with rasterio.open(path) as src:
        arr = src.read(1, masked=True).astype("float64")
        values = arr.compressed()
        values = values[np.isfinite(values)]
        return {
            "file_name": path.name,
            "sha256": _sha256_file(path),
            "width": src.width,
            "height": src.height,
            "crs": src.crs.to_string() if src.crs else None,
            "bounds": [float(v) for v in src.bounds],
            "valid_count": int(values.size),
            "min": float(np.min(values)) if values.size else None,
            "max": float(np.max(values)) if values.size else None,
            "mean": float(np.mean(values)) if values.size else None,
        }


def _artifact_inventory(output_dir: Path, zip_response: Any) -> list[dict[str, Any]]:
    candidates = {
        "fertilizer_rgb.tif": "image/tiff",
        "rice_n_req_rgb.tif": "image/tiff",
        "fertilizer_overlay.png": "image/png",
        "metadata.json": "application/json",
        "result_metadata.json": "application/json",
        "analysis_report_rgb.pdf": "application/pdf",
    }
    artifacts: list[dict[str, Any]] = []
    for name, media_type in candidates.items():
        path = output_dir / name
        if path.is_file() and path.stat().st_size > 0:
            artifacts.append({
                "type": ("preview_png" if name == "fertilizer_overlay.png" else name),
                "file_name": name,
                "media_type": media_type,
                "size_bytes": path.stat().st_size,
                "sha256": _sha256_file(path),
            })
    if zip_response.status_code == 200 and zip_response.content:
        artifacts.append({
            "type": "result_zip",
            "file_name": "result.zip",
            "media_type": (zip_response.headers.get("content-type") or "application/zip").split(";")[0],
            "size_bytes": len(zip_response.content),
            "sha256": _sha256_bytes(zip_response.content),
        })
    return artifacts


def _run_once(client: Any, asset: Path, poll_timeout: float) -> dict[str, Any]:
    started_wall = time.time()
    started_perf = time.perf_counter()
    with asset.open("rb") as image_file:
        response = client.post(
            "/api/start-prescription",
            files={"image": (asset.name, image_file, "image/tiff")},
            data=REQUEST_FIELDS,
        )
    response.raise_for_status()
    task_id = response.json()["data"]["task_id"]

    deadline = time.monotonic() + poll_timeout
    progress_payload: dict[str, Any] = {}
    while time.monotonic() < deadline:
        progress_response = client.get(f"/api/progress/{task_id}")
        progress_response.raise_for_status()
        progress_payload = progress_response.json()
        status = str(progress_payload.get("data", {}).get("status") or "").lower()
        if status in TERMINAL:
            break
        time.sleep(0.5)
    else:
        raise TimeoutError(f"RGB task {task_id} did not reach a terminal state in {poll_timeout}s")

    data = progress_payload.get("data") or {}
    if str(data.get("status") or "").lower() not in {"success", "finished", "done", "completed"}:
        raise RuntimeError(f"RGB task {task_id} failed: {data.get('error') or data.get('message')}")
    result = data.get("result") or {}
    output_dir = Path(result["output_dir"]).resolve()
    task_basename = str(result.get("task_dir") or output_dir.name)
    zip_response = client.get(f"/api/download-zip/{task_basename}")
    stats = result.get("stats") or {}
    artifacts = _artifact_inventory(output_dir, zip_response)
    required_types = {
        "fertilizer_rgb.tif", "rice_n_req_rgb.tif", "preview_png", "metadata.json",
        "result_metadata.json", "analysis_report_rgb.pdf", "result_zip",
    }
    actual_types = {item["type"] for item in artifacts}
    missing = sorted(required_types - actual_types)
    if missing:
        raise RuntimeError(f"RGB task {task_id} is missing required real artifacts: {missing}")

    raster_stats = {
        name: _raster_summary(output_dir / name)
        for name in ("fertilizer_rgb.tif", "rice_n_req_rgb.tif")
    }
    warnings = []
    if stats.get("near_constant_indices"):
        warnings.append({"code": "NEAR_CONSTANT_INDICES", "details": stats["near_constant_indices"]})
    if stats.get("manual_ranges_warnings"):
        warnings.append({"code": "MANUAL_RANGE_WARNING", "details": stats["manual_ranges_warnings"]})
    core = {
        "levels": stats.get("levels"),
        "level_rates": stats.get("level_rates"),
        "thresholds": stats.get("thresholds"),
        "fertilizer_plan": result.get("fertilizer_plan"),
        "min_f": stats.get("min_f"),
        "max_f": stats.get("max_f"),
        "mean_f": stats.get("mean_f"),
        "total_area_ha": stats.get("total_area_ha"),
        "total_area_m2": stats.get("total_area_m2"),
        "prescription_unique_values": stats.get("prescription_unique_values"),
        "prescription_value_counts": stats.get("prescription_value_counts"),
        "raster_stats": raster_stats,
        "warnings": warnings,
        "artifact_types": sorted(actual_types),
    }
    return {
        "task_id": task_id,
        "result_status": data.get("status"),
        "runtime_seconds": round(time.perf_counter() - started_perf, 3),
        "started_at_epoch": round(started_wall, 3),
        "completed_at_epoch": round(time.time(), 3),
        "task_basename": task_basename,
        "fertilization_levels": stats.get("level_rates"),
        "average_rate": stats.get("mean_f"),
        "area_ha": stats.get("total_area_ha"),
        "warnings": warnings,
        "artifact_types": sorted(actual_types),
        "artifacts": artifacts,
        "result_metadata_sha256": _sha256_file(output_dir / "result_metadata.json"),
        "metadata_sha256": _sha256_file(output_dir / "metadata.json"),
        "core_result_sha256": _canonical_sha(core),
        "core_result": core,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the traceable external RGB golden asset through the real API.")
    parser.add_argument("--asset", help="External RGB orthomosaic path; never stored in production config")
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--poll-timeout", type=float, default=900.0)
    args = parser.parse_args()
    if args.runs < 1:
        raise SystemExit("--runs must be at least 1")

    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    asset = _resolve_asset(args.asset, manifest)
    if not asset.is_file() or asset.stat().st_size <= 0:
        raise SystemExit("RGB golden asset is missing or empty")
    input_sha = _sha256_file(asset)
    if input_sha != manifest["sha256"]:
        raise SystemExit(f"RGB asset SHA-256 mismatch: {input_sha}")

    os.chdir(SERVICE_DIR)
    sys.path.insert(0, str(SERVICE_DIR))
    from fastapi.testclient import TestClient
    from web_app import app

    request_sha = _canonical_sha({"endpoint": "/api/start-prescription", "fields": REQUEST_FIELDS, "input_sha256": input_sha})
    runs: list[dict[str, Any]] = []
    with TestClient(app) as client:
        for _ in range(args.runs):
            runs.append(_run_once(client, asset, args.poll_timeout))

    core_hashes = {run["core_result_sha256"] for run in runs}
    report = {
        "case_id": manifest["case_id"],
        "request_sha256": request_sha,
        "input_asset_sha256": input_sha,
        "algorithm_version": "0.1.0",
        "algorithm_repository_head": _git("rev-parse", "HEAD"),
        "algorithm_worktree_dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
        "key_source_files": list(SOURCE_FILES),
        "key_source_file_sha256": _source_sha256(),
        "runs": runs,
        "consistent": len(runs) >= 2 and len(core_hashes) == 1,
        "core_result_sha256": next(iter(core_hashes)) if len(core_hashes) == 1 else None,
    }
    print(json.dumps(_json_safe(report), ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if (len(runs) < 2 or report["consistent"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
