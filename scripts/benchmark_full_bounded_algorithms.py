"""Three-scale synthetic benchmark for the RGB and M3M production entrypoints.

The parent enforces a hard process-tree RSS cap. Inputs are generated fixtures,
never repository or user imagery. Each worker invokes the public production
service and records the task-scoped disk peak while it exists.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np
import psutil
import rasterio
from rasterio.transform import from_origin


REPO_ROOT = Path(__file__).resolve().parents[1]
MIB = 1024 * 1024


def generate_fixture(path: Path, algorithm: str, edge: int) -> None:
    count = 3 if algorithm == "rgb" else 5
    dtype = "uint8" if algorithm == "rgb" else "float32"
    profile = {
        "driver": "GTiff",
        "width": edge,
        "height": edge,
        "count": count,
        "dtype": dtype,
        "crs": "EPSG:4326",
        # About 0.66 m at 31 N: avoids M3M's pre-existing 0.5 m thinning.
        "transform": from_origin(120.0, 31.0, 0.000006, 0.000006),
        "nodata": None if algorithm == "rgb" else -10000.0,
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "compress": "lzw",
        "BIGTIFF": "IF_SAFER",
    }
    with rasterio.open(path, "w", **profile) as dst:
        for _, window in dst.block_windows(1):
            rows = np.arange(int(window.row_off), int(window.row_off + window.height), dtype=np.float32)[:, None]
            cols = np.arange(int(window.col_off), int(window.col_off + window.width), dtype=np.float32)[None, :]
            phase = ((rows * 13 + cols * 29) % 251) / np.float32(250.0)
            if algorithm == "rgb":
                bands = (
                    np.asarray(35 + phase * 150, dtype=np.uint8),
                    np.asarray(45 + np.mod(phase * 1.31, 1.0) * 165, dtype=np.uint8),
                    np.asarray(25 + np.mod(phase * 1.73, 1.0) * 125, dtype=np.uint8),
                )
            else:
                bands = (
                    np.asarray(0.11 + phase * 0.06, dtype=np.float32),
                    np.asarray(0.14 + phase * 0.05, dtype=np.float32),
                    np.asarray(0.09 + phase * 0.03, dtype=np.float32),
                    np.asarray(0.21 + phase * 0.10, dtype=np.float32),
                    np.asarray(0.62 + phase * 0.18, dtype=np.float32),
                )
            for band_index, values in enumerate(bands, 1):
                dst.write(values, band_index, window=window)


def _task_temp_bytes(prefix: str) -> int:
    root = Path(tempfile.gettempdir())
    total = 0
    for workspace in root.glob(f"{prefix}*"):
        try:
            total += sum(item.stat().st_size for item in workspace.rglob("*") if item.is_file())
        except (FileNotFoundError, OSError):
            continue
    return total


def run_worker(algorithm: str, source: Path, output_root: Path) -> dict:
    algorithm_root = REPO_ROOT / ("rgb_fertilizer" if algorithm == "rgb" else "uav_multispectral_fertilizer")
    sys.path.insert(0, str(algorithm_root))
    sys.path.insert(1, str(REPO_ROOT))
    from prescription_service import generate_prescription

    prefix = "rgb_main_path_" if algorithm == "rgb" else "m3m_main_path_"
    process = psutil.Process(os.getpid())
    start_rss = process.memory_info().rss
    peak_rss = [start_rss]
    peak_temp = [0]
    stop = threading.Event()

    def monitor() -> None:
        while not stop.wait(0.005):
            peak_rss[0] = max(peak_rss[0], process.memory_info().rss)
            peak_temp[0] = max(peak_temp[0], _task_temp_bytes(prefix))

    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    started = time.perf_counter()
    if algorithm == "rgb":
        result = generate_prescription(
            str(source), output_root=str(output_root), boundary_mode="bbox",
            classification_mode="kmeans", levels=3,
        )
    else:
        result = generate_prescription(
            str(source), output_root=str(output_root), band_order="R,G,B,RE,NIR",
            classification_mode="kmeans", levels=3,
        )
    wall = time.perf_counter() - started
    peak_rss[0] = max(peak_rss[0], process.memory_info().rss)
    peak_temp[0] = max(peak_temp[0], _task_temp_bytes(prefix))
    stop.set()
    thread.join(timeout=2)

    machine_path = Path(result["dji_machine_tif"])
    with rasterio.open(machine_path) as machine:
        valid_count = 0
        for _, window in machine.block_windows(1):
            block = machine.read(1, window=window)
            valid_count += int(np.count_nonzero(np.isfinite(block) & (block != machine.nodata)))
        grid = [machine.height, machine.width]
        machine_dtype = machine.dtypes[0]
    return {
        "wall_time_seconds": wall,
        "baseline_rss_mib": start_rss / MIB,
        "peak_rss_mib": peak_rss[0] / MIB,
        "peak_delta_rss_mib": (peak_rss[0] - start_rss) / MIB,
        "temp_disk_peak_mib": peak_temp[0] / MIB,
        "output_validity": bool(machine_path.is_file() and valid_count > 0),
        "output_grid": grid,
        "output_dtype": machine_dtype,
        "output_valid_pixels": valid_count,
        "result_equivalence": bool((result.get("stats") or {}).get("dji_machine_tiff")),
    }


def _tree_rss(process: psutil.Process) -> int:
    total = 0
    for child in [process, *process.children(recursive=True)]:
        try:
            total += child.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return total


def run_isolated(algorithm: str, source: Path, output: Path, rss_cap_mib: int) -> dict:
    command = [
        sys.executable, str(Path(__file__).resolve()), "--worker", algorithm,
        "--source", str(source), "--output-root", str(output),
    ]
    env = dict(os.environ)
    env.update({
        "SMART_RASTER_MEMORY_MIB": "256",
        "SMART_RASTER_BASELINE_MIB": "96",
        "SMART_RASTER_TEMP_MIB": "4096",
        "SMART_RASTER_TEMP_RESERVE_MIB": "512",
        "SMART_MAX_PIXELS_FOR_COMPUTE": "16777216",
        "MPLBACKEND": "Agg",
    })
    # File-backed streams avoid the classic child deadlock when verbose
    # production logging fills an unread PIPE buffer.
    with tempfile.TemporaryFile(mode="w+b") as stdout_file, tempfile.TemporaryFile(
        mode="w+b"
    ) as stderr_file:
        child = subprocess.Popen(command, stdout=stdout_file, stderr=stderr_file, env=env)
        process = psutil.Process(child.pid)
        observed_peak = 0
        over_cap = False
        while child.poll() is None:
            observed_peak = max(observed_peak, _tree_rss(process))
            if observed_peak > rss_cap_mib * MIB:
                over_cap = True
                for descendant in process.children(recursive=True):
                    try:
                        descendant.kill()
                    except psutil.NoSuchProcess:
                        pass
                process.kill()
                break
            time.sleep(0.01)
        child.wait(timeout=30)
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read().decode("utf-8", errors="replace")
        stderr = stderr_file.read().decode("utf-8", errors="replace")
    if over_cap:
        raise RuntimeError(f"{algorithm} exceeded hard RSS cap {rss_cap_mib} MiB")
    if child.returncode != 0:
        raise RuntimeError(f"{algorithm} worker exit={child.returncode}: {stderr[-4000:]}")
    payload = json.loads(stdout.strip().splitlines()[-1])
    payload["process_tree_peak_rss_mib"] = observed_peak / MIB
    payload["hard_rss_cap_mib"] = rss_cap_mib
    return payload


def orchestrate(sizes: list[int], rss_cap_mib: int) -> dict:
    result: dict[str, object] = {
        "scope": "full_production_entrypoint_synthetic_no_user_data",
        "hard_rss_cap_mib": rss_cap_mib,
        "algorithms": {},
    }
    with tempfile.TemporaryDirectory(prefix="rice_phase4_scaling_") as directory:
        root = Path(directory)
        for algorithm in ("rgb", "m3m"):
            cases = []
            for label, edge in zip(("small", "medium", "large"), sizes, strict=True):
                source = root / f"{algorithm}_{edge}.tif"
                output = root / f"{algorithm}_{edge}_output"
                generate_fixture(source, algorithm, edge)
                measurement = run_isolated(algorithm, source, output, rss_cap_mib)
                cases.append({
                    "scale": label, "width": edge, "height": edge,
                    "pixels": edge * edge, "bands": 3 if algorithm == "rgb" else 5,
                    **measurement,
                })
            peaks = [case["peak_delta_rss_mib"] for case in cases]
            result["algorithms"][algorithm] = {
                "cases": cases,
                "bounded_peak_delta_spread_mib": max(peaks) - min(peaks),
                "all_outputs_valid": all(case["output_validity"] for case in cases),
                "all_result_equivalent": all(case["result_equivalence"] for case in cases),
            }
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", choices=("rgb", "m3m"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--sizes", default="256,1024,2048")
    parser.add_argument("--rss-cap-mib", type=int, default=1024)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(run_worker(args.worker, args.source, args.output_root)))
        return 0
    sizes = [int(part) for part in args.sizes.split(",")]
    if len(sizes) != 3:
        parser.error("--sizes must contain exactly three edges")
    payload = orchestrate(sizes, args.rss_cap_mib)
    rendered = json.dumps(payload, indent=2, ensure_ascii=False)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
