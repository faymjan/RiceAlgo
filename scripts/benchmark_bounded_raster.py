"""Lightweight synthetic RSS/time/equivalence benchmark for raster I/O paths.

Synthetic GeoTIFFs are generated and consumed window-by-window.  No repository
artifact or real user raster is read.  The baseline worker intentionally
materializes the complete raster so its RSS scaling can be compared with the
bounded worker in isolated subprocesses.
"""

from __future__ import annotations

import argparse
import hashlib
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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from algorithm_runtime.bounded_raster import (  # noqa: E402
    MemoryExecutionContract,
    iter_windows,
    plan_for_dataset,
)


def _profile(width: int, height: int, count: int = 4) -> dict:
    return {
        "driver": "GTiff",
        "width": width,
        "height": height,
        "count": count,
        "dtype": "uint16",
        "crs": "EPSG:32650",
        "transform": from_origin(500000.0, 3500000.0, 0.1, 0.1),
        "nodata": 0,
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "compress": "lzw",
        "BIGTIFF": "IF_SAFER",
    }


def generate_synthetic(path: Path, width: int, height: int) -> None:
    profile = _profile(width, height)
    with rasterio.open(path, "w", **profile) as dst:
        for _, window in dst.block_windows(1):
            rows = np.arange(
                int(window.row_off), int(window.row_off + window.height), dtype=np.uint32
            )[:, None]
            cols = np.arange(
                int(window.col_off), int(window.col_off + window.width), dtype=np.uint32
            )[None, :]
            for band in range(1, profile["count"] + 1):
                values = ((rows * 17 + cols * 31 + band * 997) % 65534 + 1).astype(np.uint16)
                dst.write(values, band, window=window)


def _start_rss_sampler() -> tuple[list[int], threading.Event, threading.Thread]:
    samples: list[int] = []
    stop = threading.Event()
    process = psutil.Process(os.getpid())

    def sample() -> None:
        while not stop.wait(0.01):
            samples.append(int(process.memory_info().rss))

    thread = threading.Thread(target=sample, daemon=True)
    samples.append(int(process.memory_info().rss))
    thread.start()
    return samples, stop, thread


def _hash_dataset(path: Path) -> str:
    digest = hashlib.sha256()
    with rasterio.open(path) as src:
        digest.update(str(src.crs).encode())
        digest.update(repr(tuple(src.transform)).encode())
        digest.update(repr((src.count, src.height, src.width, src.dtypes)).encode())
        for _, window in src.block_windows(1):
            digest.update(src.read(window=window).tobytes(order="C"))
    return digest.hexdigest()


def run_worker(mode: str, source_path: Path, output_path: Path, memory_mib: int) -> dict:
    samples, stop, sampler = _start_rss_sampler()
    start_rss = samples[0]
    started = time.perf_counter()
    gdal_cache_bytes = min(32, max(8, int(memory_mib) // 4)) * 1024 * 1024
    with rasterio.Env(GDAL_CACHEMAX=gdal_cache_bytes):
        with rasterio.open(source_path) as src:
            profile = src.profile.copy()
            profile.update(dtype="float32", compress="lzw", BIGTIFF="IF_SAFER")
            with rasterio.open(output_path, "w", **profile) as dst:
                if mode == "baseline":
                    full = src.read().astype(np.float32)
                    dst.write(full)
                else:
                    contract = MemoryExecutionContract(
                        budget_bytes=int(memory_mib) * 1024 * 1024,
                        baseline_bytes=32 * 1024 * 1024,
                        live_input_bands=src.count,
                        input_itemsize=np.dtype(src.dtypes[0]).itemsize,
                        live_compute_arrays=src.count,
                        compute_itemsize=4,
                        live_output_arrays=src.count,
                        output_itemsize=4,
                        safety_factor=1.35,
                        min_window_edge=64,
                    )
                    plan = plan_for_dataset(src, contract=contract)
                    for window in iter_windows(src.width, src.height, plan):
                        tile = src.read(window=window).astype(np.float32)
                        dst.write(tile, window=window)
    wall = time.perf_counter() - started
    stop.set()
    sampler.join(timeout=2.0)
    samples.append(int(psutil.Process(os.getpid()).memory_info().rss))
    return {
        "mode": mode,
        "wall_time_seconds": wall,
        "start_rss_mib": start_rss / (1024 * 1024),
        "peak_rss_mib": max(samples) / (1024 * 1024),
        "peak_delta_rss_mib": (max(samples) - start_rss) / (1024 * 1024),
        "output_sha256": _hash_dataset(output_path),
    }


def _run_isolated(mode: str, source: Path, output: Path, memory_mib: int) -> dict:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        mode,
        "--source",
        str(source),
        "--output",
        str(output),
        "--memory-mib",
        str(memory_mib),
    ]
    completed = subprocess.run(command, check=False, capture_output=True, text=True)
    if completed.returncode != 0:
        raise RuntimeError(
            f"benchmark worker failed mode={mode} exit={completed.returncode}: {completed.stderr}"
        )
    return json.loads(completed.stdout)


def orchestrate(sizes: list[int], memory_mib: int) -> dict:
    cases = []
    with tempfile.TemporaryDirectory(prefix="rice_bounded_benchmark_") as temp_dir:
        root = Path(temp_dir)
        for edge in sizes:
            source = root / f"source_{edge}.tif"
            baseline_output = root / f"baseline_{edge}.tif"
            bounded_output = root / f"bounded_{edge}.tif"
            generate_synthetic(source, edge, edge)
            baseline = _run_isolated("baseline", source, baseline_output, memory_mib)
            bounded = _run_isolated("bounded", source, bounded_output, memory_mib)
            equivalent = baseline["output_sha256"] == bounded["output_sha256"]
            cases.append(
                {
                    "size": [edge, edge],
                    "pixels": edge * edge,
                    "input_size_mib": source.stat().st_size / (1024 * 1024),
                    "baseline": baseline,
                    "bounded": bounded,
                    "result_equivalence": equivalent,
                    "wall_time_ratio": (
                        bounded["wall_time_seconds"] / baseline["wall_time_seconds"]
                        if baseline["wall_time_seconds"] > 0
                        else None
                    ),
                }
            )
    bounded_peaks = [case["bounded"]["peak_delta_rss_mib"] for case in cases]
    largest_ratio = cases[-1]["wall_time_ratio"] if cases else None
    plateau_delta = (
        abs(bounded_peaks[-1] - bounded_peaks[-2])
        if len(bounded_peaks) >= 2
        else None
    )
    plateau_limit = max(16.0, float(memory_mib) * 0.15)
    return {
        "benchmark": "bounded_raster_io_synthetic",
        "memory_budget_mib": memory_mib,
        "cases": cases,
        "result_equivalence": all(case["result_equivalence"] for case in cases),
        "bounded_peak_delta_spread_mib": max(bounded_peaks) - min(bounded_peaks) if bounded_peaks else None,
        "largest_two_bounded_peak_delta_difference_mib": plateau_delta,
        "input_scaling_memory_plateau_limit_mib": plateau_limit,
        "input_scaling_memory_pass": bool(
            plateau_delta is not None and plateau_delta <= plateau_limit
        ),
        "performance_preservation_target_ratio": 1.20,
        "largest_case_wall_time_ratio": largest_ratio,
        "performance_preservation_pass": bool(largest_ratio is not None and largest_ratio <= 1.20),
        "scope": "raster_io_foundation_only_not_full_algorithm",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", choices=("baseline", "bounded"))
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--memory-mib", type=int, default=128)
    parser.add_argument("--sizes", default="512,1536,3072")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.worker:
        if not args.source or not args.output:
            parser.error("--source and --output are required in worker mode")
        print(json.dumps(run_worker(args.worker, args.source, args.output, args.memory_mib)))
        return 0

    sizes = [int(value.strip()) for value in args.sizes.split(",") if value.strip()]
    report = orchestrate(sizes, args.memory_mib)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    gates = (
        report["result_equivalence"],
        report["input_scaling_memory_pass"],
        report["performance_preservation_pass"],
    )
    return 0 if all(gates) else 1


if __name__ == "__main__":
    raise SystemExit(main())
