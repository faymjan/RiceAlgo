import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import numpy as np
import rasterio
import rasterio.features
from pyproj import CRS, Transformer
from rasterio.warp import transform_bounds, transform_geom
from shapely.geometry import shape as shp_shape

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except Exception:
    pass

from config import OUTPUT_BASE
from rx_service import utm_epsg_for_lon_lat


AOI = {
    "type": "Feature",
    "properties": {},
    "geometry": {
        "type": "Polygon",
        "coordinates": [[
            [117.895317, 34.025669],
            [117.903385, 34.025918],
            [117.902033, 34.022939],
            [117.901754, 34.021901],
            [117.902248, 34.019625],
            [117.884974, 34.018597],
            [117.886863, 34.036377],
            [117.893600, 34.036697],
            [117.895317, 34.025669],
        ]]
    },
}


def _post_json(url: str, payload: dict, timeout: int = 900) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    started = time.time()
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return {
                "http_status": int(resp.status),
                "elapsed_sec": round(time.time() - started, 3),
                "body": json.loads(raw),
                "raw": raw,
            }
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw}
        return {
            "http_status": int(exc.code),
            "elapsed_sec": round(time.time() - started, 3),
            "body": parsed,
            "raw": raw,
        }
    except URLError as exc:
        return {
            "http_status": 0,
            "elapsed_sec": round(time.time() - started, 3),
            "body": {"code": "CLIENT_ERROR", "message": str(exc)},
            "raw": str(exc),
        }


def _unwrap(resp: dict) -> dict:
    body = resp.get("body") or {}
    if isinstance(body.get("data"), dict):
        return body["data"]
    return body if isinstance(body, dict) else {}


def _rel_to_abs(rel: str) -> str:
    rel = str(rel or "").strip().replace("\\", "/").lstrip("/")
    if not rel:
        return ""
    return str((Path(OUTPUT_BASE) / rel).resolve())


def _dataset_meta(path: str) -> dict:
    with rasterio.open(path) as src:
        bounds = tuple(float(x) for x in src.bounds)
        center_x = (bounds[0] + bounds[2]) / 2.0
        center_y = (bounds[1] + bounds[3]) / 2.0
        if src.crs:
            b4326 = transform_bounds(src.crs, "EPSG:4326", *bounds, densify_pts=21)
            transformer = Transformer.from_crs(src.crs, "EPSG:4326", always_xy=True)
            lon, lat = transformer.transform(center_x, center_y)
            center_wgs84 = {"lon": float(lon), "lat": float(lat)}
        else:
            b4326 = bounds
            center_wgs84 = {"lon": float(center_x), "lat": float(center_y)}
        return {
            "path": path,
            "crs": str(src.crs) if src.crs else "",
            "epsg": int(src.crs.to_epsg()) if src.crs and src.crs.to_epsg() else None,
            "bounds": bounds,
            "bounds_wgs84": tuple(float(x) for x in b4326),
            "center_wgs84": center_wgs84,
            "width": int(src.width),
            "height": int(src.height),
            "count": int(src.count),
            "transform": repr(src.transform),
            "descriptions": [d or "" for d in src.descriptions],
        }


def _write_mask_debug(source_path: str, aoi_feature: dict, out_png: str) -> dict:
    geom_wgs84 = aoi_feature.get("geometry") or aoi_feature
    with rasterio.open(source_path) as src:
        descriptions = [str(d or "").lower() for d in src.descriptions]
        try:
            scl_idx = descriptions.index("scl") + 1
        except ValueError:
            scl_idx = src.count
        scl = src.read(scl_idx)
        aoi_src = transform_geom(CRS.from_epsg(4326), src.crs, geom_wgs84)
        aoi_mask = rasterio.features.geometry_mask(
            [aoi_src],
            out_shape=scl.shape,
            transform=src.transform,
            invert=True,
            all_touched=False,
        )
        scl_i = np.nan_to_num(scl.astype("float32"), nan=-9999).astype("int16")
        cloud = np.isin(scl_i, [3, 8, 9, 10])
        field = aoi_mask
        outside = ~field
        valid = field & ~cloud
        cloud_in = field & cloud
        image = np.zeros((scl.shape[0], scl.shape[1], 3), dtype=np.uint8)
        image[outside] = [105, 105, 105]
        image[valid] = [35, 150, 70]
        image[cloud_in] = [238, 128, 35]
        try:
            from PIL import Image
            Image.fromarray(image).save(out_png)
        except Exception:
            out_png = os.path.splitext(out_png)[0] + ".ppm"
            with open(out_png, "wb") as f:
                f.write(f"P6\n{scl.shape[1]} {scl.shape[0]}\n255\n".encode("ascii"))
                f.write(image.tobytes())
        field_count = int(np.count_nonzero(field))
        cloud_count = int(np.count_nonzero(cloud_in))
        valid_count = int(np.count_nonzero(valid))
        outside_count = int(np.count_nonzero(outside))
        class_counts = {
            str(k): int(np.count_nonzero(field & (scl_i == k)))
            for k in [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
        }
        return {
            "debug_mask_path": out_png,
            "scl_band_index": int(scl_idx),
            "shape": [int(scl.shape[0]), int(scl.shape[1])],
            "transform": repr(src.transform),
            "crs": str(src.crs),
            "bounds": tuple(float(x) for x in src.bounds),
            "bounding_pixel_count": int(scl.size),
            "field_pixel_count": field_count,
            "outside_pixel_count": outside_count,
            "cloud_shadow_pixel_count": cloud_count,
            "valid_non_cloud_pixel_count": valid_count,
            "field_cloud_ratio": float(cloud_count / field_count) if field_count else 0.0,
            "valid_non_cloud_ratio": float(valid_count / field_count) if field_count else 0.0,
            "scl_class_counts": class_counts,
        }


def main() -> int:
    reuse_report = os.environ.get("E2E_REUSE_REPORT", "").strip()
    if reuse_report:
        report_path = Path(reuse_report).resolve()
        report = json.loads(report_path.read_text(encoding="utf-8"))
        data = (((report.get("raw_first_body") or {}).get("data")) or {})
        task_id = str(data.get("task_id") or report.get("task_id") or "")
        source_rel = str(data.get("source_original_file") or data.get("source_imagery_file") or "")
        prescription_rel = str(data.get("prescription_file") or "")
        source_path = _rel_to_abs(source_rel)
        prescription_path = _rel_to_abs(prescription_rel)
        task_dir = str((Path(OUTPUT_BASE) / task_id).resolve()) if task_id else str(Path(source_path).parent)
        report.setdefault("source_original", {})["abs"] = source_path
        report["source_original"]["meta"] = _dataset_meta(source_path) if source_path and os.path.isfile(source_path) else {}
        report.setdefault("prescription", {})["abs"] = prescription_path
        report["prescription"]["meta"] = _dataset_meta(prescription_path) if prescription_path and os.path.isfile(prescription_path) else {}
        if source_path and os.path.isfile(source_path):
            report["mask_debug"] = _write_mask_debug(source_path, AOI, str((Path(task_dir) / "aoi_mask_debug.png").resolve()))
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({
            "report_path": str(report_path),
            "source_path": source_path,
            "prescription_path": prescription_path,
            "debug_mask_path": (report.get("mask_debug") or {}).get("debug_mask_path"),
        }, ensure_ascii=False, indent=2))
        return 0

    port = int(os.environ.get("E2E_PORT", "24256"))
    base = f"http://127.0.0.1:{port}"
    payload_base = {
        "aoi_geojson": AOI,
        "date_start": "2026-07-01",
        "date_end": "2026-07-17",
        "target_fertilization_date": "2026-07-17",
        "max_scene_age_days": 10,
        "qualitative_cloud_threshold": 30,
        "DAT": 45,
        "crop_type": "rice",
        "push_mode": "download",
        "drone_sn": "",
        "Ns": 0,
        "R_product": 10,
        "fertilizer_type": "urea",
        "nitrogen_percent": 46,
    }
    payload_success = {**payload_base, "max_cloud_cover": 30}
    payload_fail = {**payload_base, "max_cloud_cover": 15, "qualitative_cloud_threshold": 15}

    health = _post_json(f"{base}/api/health", {}, timeout=30) if False else {"http_status": None}
    first = _post_json(f"{base}/api/gen-rx-from-auto", payload_success, timeout=900)
    data = _unwrap(first)
    task_id = str(data.get("task_id") or "")
    source_rel = str(data.get("source_original_file") or data.get("source_imagery_file") or "")
    prescription_rel = str(data.get("prescription_file") or "")
    source_path = _rel_to_abs(source_rel)
    prescription_path = _rel_to_abs(prescription_rel)
    task_dir = str((Path(OUTPUT_BASE) / task_id).resolve()) if task_id else str(Path(source_path).parent if source_path else OUTPUT_BASE)

    source_meta = _dataset_meta(source_path) if source_path and os.path.isfile(source_path) else {}
    prescription_meta = _dataset_meta(prescription_path) if prescription_path and os.path.isfile(prescription_path) else {}
    debug = {}
    if source_path and os.path.isfile(source_path):
        debug_path = str((Path(task_dir) / "aoi_mask_debug.png").resolve())
        debug = _write_mask_debug(source_path, AOI, debug_path)

    second = _post_json(f"{base}/api/gen-rx-from-auto", payload_fail, timeout=900)
    aoi_geom = shp_shape(AOI["geometry"])
    west, south, east, north = aoi_geom.bounds
    center_lon = (west + east) / 2.0
    center_lat = (south + north) / 2.0
    zone, epsg = utm_epsg_for_lon_lat(center_lon, center_lat)
    report = {
        "service_base": base,
        "health": health,
        "first_request": {
            "http_status": first.get("http_status"),
            "elapsed_sec": first.get("elapsed_sec"),
            "body_code": (first.get("body") or {}).get("code"),
            "body_message": (first.get("body") or {}).get("message") or (first.get("body") or {}).get("msg"),
        },
        "second_request_cloud15": {
            "http_status": second.get("http_status"),
            "elapsed_sec": second.get("elapsed_sec"),
            "body_code": (second.get("body") or {}).get("code"),
            "body_message": (second.get("body") or {}).get("message") or (second.get("body") or {}).get("msg"),
            "has_task_id": bool((_unwrap(second) or {}).get("task_id")),
            "has_download_url": bool((_unwrap(second) or {}).get("prescription_download_url")),
        },
        "task_id": task_id,
        "scene_id": str(data.get("selected_scene_id") or (data.get("scene_metadata") or {}).get("id") or ""),
        "mode": str(data.get("mode") or ""),
        "allow_quant": data.get("allow_quant"),
        "aoi": {
            "bbox": {"west": west, "south": south, "east": east, "north": north},
            "center_bbox": {"lon": center_lon, "lat": center_lat},
            "expected_utm_zone": zone,
            "expected_epsg": epsg,
        },
        "field_cloud_mask_from_response": (((data.get("mode_decision") or {}).get("field_cloud_mask")) or ((data.get("scene_metadata") or {}).get("field_cloud_mask")) or {}),
        "source_original": {
            "rel": source_rel,
            "abs": source_path,
            "meta": source_meta,
        },
        "prescription": {
            "rel": prescription_rel,
            "abs": prescription_path,
            "meta": prescription_meta,
        },
        "mask_debug": debug,
        "download_path_belongs_to_task": bool(task_id and source_rel.startswith(task_id + "/") and prescription_rel.startswith(task_id + "/")),
        "raw_first_body": first.get("body"),
        "raw_second_body": second.get("body"),
    }
    out = Path(os.environ.get("E2E_REPORT_PATH", str(ROOT / "resources" / "tmp" / "real_stac_e2e_report.json")))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "report_path": str(out),
        "first_http_status": report["first_request"]["http_status"],
        "second_http_status": report["second_request_cloud15"]["http_status"],
        "task_id": task_id,
        "scene_id": report["scene_id"],
        "source_path": source_path,
        "debug_mask_path": debug.get("debug_mask_path"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
