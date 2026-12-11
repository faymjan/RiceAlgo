"""User-invoked isolated acceptance runner for real RGB/M3M/satellite rasters.

This script is intentionally not called by the automated test suite.  The
parent process monitors an isolated algorithm child so a task crash or OOM is
reported without taking the monitoring shell down with it.
"""

from __future__ import annotations

import argparse
from datetime import date
import hashlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any
import zipfile

import numpy as np
import psutil
import rasterio

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from algorithm_runtime.bounded_raster import (  # noqa: E402
    MemoryExecutionContract,
    iter_windows,
    plan_for_dataset,
)


SERVICE_NAMES = {
    "rgb": "rgb_fertilizer",
    "m3m": "uav_multispectral_fertilizer",
    "satellite": "satellite_fertilizer",
}

DEFAULT_ACCEPTANCE_ROOT = (
    REPO_ROOT / ".runtime" / "acceptance" / "phase5" / date.today().strftime("%Y%m%d")
)


def _load_params(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and isinstance(payload.get("fields"), dict):
        return dict(payload["fields"])
    if not isinstance(payload, dict):
        raise ValueError("params JSON must contain an object")
    return payload


def _supported_kwargs(function, values: dict[str, Any]) -> dict[str, Any]:
    accepted = set(inspect.signature(function).parameters)
    return {key: value for key, value in values.items() if key in accepted}


def _find_primary_raster(algorithm: str, result: dict[str, Any], requested: Path | None) -> Path | None:
    if requested and requested.is_file():
        return requested.resolve()
    keys = (
        "dji_machine_tif",
        "fertilizer_f_tif",
        "output_file",
        "prescription_file",
        "prescription_tif",
    )
    for key in keys:
        candidate = result.get(key)
        if candidate and Path(str(candidate)).is_file():
            return Path(str(candidate)).resolve()
    for value in result.values():
        if isinstance(value, str) and value.lower().endswith((".tif", ".tiff")):
            candidate = Path(value)
            if candidate.is_file():
                return candidate.resolve()
    return None


def _artifact_metadata(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {"valid": False, "reason": "RESULT_RASTER_NOT_FOUND"}
    with rasterio.open(path) as src:
        return {
            "valid": bool(src.count > 0 and src.width > 0 and src.height > 0 and src.crs),
            "path": str(path),
            "size_bytes": path.stat().st_size,
            "width": src.width,
            "height": src.height,
            "bands": src.count,
            "dtypes": list(src.dtypes),
            "nodata": src.nodata,
            "crs": str(src.crs) if src.crs else None,
            "transform": [float(value) for value in src.transform[:6]],
            "bounds": [float(value) for value in src.bounds],
            "block_shapes": [list(value) for value in src.block_shapes],
        }


def _iter_output_paths(value: Any, output_root: Path):
    if isinstance(value, dict):
        for nested in value.values():
            yield from _iter_output_paths(nested, output_root)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _iter_output_paths(nested, output_root)
    elif isinstance(value, str):
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = (Path.cwd() / candidate).resolve()
        else:
            candidate = candidate.resolve()
        try:
            candidate.relative_to(output_root.resolve())
        except ValueError:
            return
        if candidate.is_file():
            yield candidate


def _validate_output_artifacts(result: dict[str, Any], output_root: Path) -> dict[str, Any]:
    supported = {".tif", ".tiff", ".zip", ".json", ".png", ".pdf", ".shp", ".tfw", ".prj"}
    paths = set(_iter_output_paths(result, output_root))
    for candidate in output_root.rglob("*"):
        if candidate.is_file() and candidate.suffix.lower() in supported:
            paths.add(candidate.resolve())
    paths = sorted(paths)
    checked: list[dict[str, Any]] = []
    invalid: list[str] = []
    for path in paths:
        suffix = path.suffix.lower()
        valid = path.stat().st_size > 0
        reason = None
        try:
            if suffix in (".tif", ".tiff"):
                with rasterio.open(path) as src:
                    valid = bool(valid and src.count > 0 and src.width > 0 and src.height > 0 and src.crs)
                    reason = None if valid else "INVALID_RASTER_METADATA"
            elif suffix == ".zip":
                valid = bool(valid and zipfile.is_zipfile(path))
                reason = None if valid else "INVALID_ZIP"
            elif suffix == ".json":
                json.loads(path.read_text(encoding="utf-8"))
            elif suffix == ".png":
                valid = bool(valid and path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n")
                reason = None if valid else "INVALID_PNG"
            elif suffix == ".pdf":
                valid = bool(valid and path.read_bytes()[:5] == b"%PDF-")
                reason = None if valid else "INVALID_PDF"
        except Exception as exc:
            valid = False
            reason = f"{type(exc).__name__}: {exc}"
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        checked.append({
            "path": str(path),
            "size_bytes": path.stat().st_size,
            "sha256": digest.hexdigest(),
            "valid": valid,
            "reason": reason,
        })
        if not valid:
            invalid.append(str(path))
    return {
        "valid": bool(checked and not invalid),
        "artifact_count": len(checked),
        "invalid_count": len(invalid),
        "invalid_paths": invalid,
        "artifacts": checked,
    }


def _contract_evidence(algorithm: str, params: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    stats = result.get("stats") if isinstance(result.get("stats"), dict) else {}
    requested_mode = str(params.get("dose_control_mode") or "AUTO").upper()
    evidence = {
        "prescription_unit": stats.get("prescription_unit"),
        "rate_semantics": stats.get("rate_semantics"),
        "dose_control_mode_requested": requested_mode,
        "dose_control_mode_reported": stats.get("dose_control_mode"),
        "requested_min_rate_kg_per_mu": stats.get("requested_min_rate_kg_per_mu"),
        "requested_max_rate_kg_per_mu": stats.get("requested_max_rate_kg_per_mu"),
        "actual_min_rate_kg_per_mu": stats.get("actual_min_rate_kg_per_mu"),
        "actual_max_rate_kg_per_mu": stats.get("actual_max_rate_kg_per_mu"),
        "unit_contract_pass": stats.get("prescription_unit") == "kg/mu",
        "user_range_contract": (
            "NOT_REQUESTED_AUTO_MODE"
            if requested_mode != "USER_RANGE"
            else (
                "PASS"
                if stats.get("dose_control_mode") == "USER_RANGE"
                and stats.get("requested_min_rate_kg_per_mu") is not None
                and stats.get("requested_max_rate_kg_per_mu") is not None
                else "FAIL"
            )
        ),
        "result_summary": {
            key: stats.get(key)
            for key in (
                "fertilization_levels",
                "thresholds",
                "average_rate",
                "average_rate_kg_per_mu",
                "algorithm_reported_area_ha",
                "processed_valid_area_ha",
                "prescription_value_counts",
                "zone_pixel_counts",
            )
            if key in stats
        },
    }
    if algorithm == "m3m":
        evidence["band_mapping_requested"] = params.get("band_order")
        evidence["execution_trace"] = stats.get("execution_trace")
    return evidence


def compare_rasters(actual_path: Path, baseline_path: Path, *, atol: float, rtol: float) -> dict[str, Any]:
    with rasterio.open(actual_path) as actual, rasterio.open(baseline_path) as baseline:
        metadata_equal = {
            "dimensions": (actual.width, actual.height) == (baseline.width, baseline.height),
            "crs": actual.crs == baseline.crs,
            "transform": actual.transform == baseline.transform,
            "nodata": (
                actual.nodata == baseline.nodata
                or (
                    actual.nodata is not None
                    and baseline.nodata is not None
                    and np.isclose(actual.nodata, baseline.nodata, equal_nan=True)
                )
            ),
            "dtype": actual.dtypes == baseline.dtypes,
            "band_count": actual.count == baseline.count,
        }
        if not all(metadata_equal.values()):
            return {"pass": False, "metadata_equal": metadata_equal, "pixel_compare": "NOT_RUN"}
        contract = MemoryExecutionContract.from_environment(
            live_input_bands=actual.count + baseline.count,
            input_itemsize=max(
                max(np.dtype(value).itemsize for value in actual.dtypes),
                max(np.dtype(value).itemsize for value in baseline.dtypes),
            ),
            live_compute_arrays=2,
            compute_itemsize=1,
            live_output_arrays=0,
        )
        plan = plan_for_dataset(actual, contract=contract)
        mismatched = 0
        compared = 0
        maximum_absolute_error = 0.0
        for window in iter_windows(actual.width, actual.height, plan):
            left = actual.read(window=window)
            right = baseline.read(window=window)
            equal = np.isclose(left, right, atol=atol, rtol=rtol, equal_nan=True)
            mismatched += int(equal.size - np.count_nonzero(equal))
            compared += int(equal.size)
            finite = np.isfinite(left) & np.isfinite(right)
            if np.any(finite):
                maximum_absolute_error = max(
                    maximum_absolute_error,
                    float(np.max(np.abs(left[finite].astype(np.float64) - right[finite].astype(np.float64)))),
                )
        return {
            "pass": mismatched == 0,
            "metadata_equal": metadata_equal,
            "pixel_compare": {
                "compared": compared,
                "mismatched": mismatched,
                "maximum_absolute_error": maximum_absolute_error,
                "atol": atol,
                "rtol": rtol,
            },
        }


def run_algorithm_worker(args) -> dict[str, Any]:
    source_root = args.source_root.resolve()
    service_dir = source_root / SERVICE_NAMES[args.algorithm]
    if not service_dir.is_dir():
        raise FileNotFoundError(f"algorithm service directory not found: {service_dir}")
    os.chdir(service_dir)
    if str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))
    sys.path.insert(0, str(service_dir))
    params = _load_params(args.params_json)
    if args.numpy_seed is not None:
        np.random.seed(int(args.numpy_seed))
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)

    worker_process = psutil.Process(os.getpid())
    worker_python_baseline_rss = int(worker_process.memory_info().rss)
    import prescription_service  # type: ignore  # service-local import by design
    worker_after_service_import_rss = int(worker_process.memory_info().rss)

    requested_output: Path | None = None
    if args.algorithm in ("rgb", "m3m"):
        function = prescription_service.generate_prescription
        params["output_root"] = str(output_root)
        result = function(str(args.input.resolve()), **_supported_kwargs(function, params))
    else:
        function = prescription_service.generate_prescription_service
        requested_output = output_root / "satellite_real_acceptance.tif"
        mapping = params.get("band_mapping")
        if mapping is None and isinstance(params.get("band_mapping_json"), str):
            mapping = json.loads(params["band_mapping_json"])
        satellite_params = {
            "fertilizer_type": params.get("fertilizer_type", "urea"),
            "nitrogen_percent": params.get("nitrogen_percent"),
            "dat": params.get("DAT", params.get("dat", 30)),
            "product_dose_kg_mu": params.get("R_product"),
            "ns_kg_ha": params.get("Ns", 100.0),
            "output_mode": params.get("output_mode", "quantitative"),
            "crop_geojson": params.get("crop_geojson"),
            "band_mapping": mapping,
            "crop_type": params.get("crop_type", "rice"),
            "region_code": params.get("region_code"),
            "dose_control_mode": params.get("dose_control_mode", "AUTO"),
            "min_rate_kg_per_mu": params.get("min_rate_kg_per_mu"),
            "max_rate_kg_per_mu": params.get("max_rate_kg_per_mu"),
        }
        result = function(
            str(args.input.resolve()),
            str(requested_output),
            **_supported_kwargs(function, satellite_params),
        )
    if not isinstance(result, dict):
        raise RuntimeError("algorithm result must be a dictionary")
    primary = _find_primary_raster(args.algorithm, result, requested_output)
    comparison = None
    if args.baseline_raster and primary:
        comparison = compare_rasters(
            primary,
            args.baseline_raster.resolve(),
            atol=float(args.atol),
            rtol=float(args.rtol),
        )
    payload = {
        "algorithm": args.algorithm,
        "result_path": str(primary) if primary else None,
        "artifact_validity": _artifact_metadata(primary),
        "artifact_set_validity": _validate_output_artifacts(result, output_root),
        "contract_evidence": _contract_evidence(args.algorithm, params, result),
        "result_equivalence": comparison if comparison is not None else "NA_NO_BASELINE",
        "worker_measurements": {
            "python_baseline_rss_mib": worker_python_baseline_rss / (1024 * 1024),
            "after_service_import_rss_mib": worker_after_service_import_rss / (1024 * 1024),
            "torch_loaded_at_completion": "torch" in sys.modules,
            "sam_runtime_loaded_at_completion": "sam_runtime" in sys.modules,
            "sam_model_loaded_at_completion": bool(
                getattr(sys.modules.get("sam_runtime"), "_sam_mask_generator", None)
            ),
        },
    }
    args.worker_result.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def _process_tree_rss(root: psutil.Process) -> int:
    total = 0
    processes = [root]
    try:
        processes.extend(root.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    for process in processes:
        try:
            total += int(process.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return total


def _process_tree_memory(root: psutil.Process) -> dict[str, int]:
    totals = {"rss": 0, "uss": 0, "private": 0, "shared": 0, "process_count": 0}
    processes = [root]
    try:
        processes.extend(root.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    for process in processes:
        try:
            info = process.memory_info()
            totals["rss"] += int(getattr(info, "rss", 0))
            totals["private"] += int(getattr(info, "private", 0))
            totals["shared"] += int(getattr(info, "shared", 0))
            try:
                totals["uss"] += int(getattr(process.memory_full_info(), "uss", 0))
            except (psutil.AccessDenied, AttributeError):
                pass
            totals["process_count"] += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return totals


def _single_process_memory(process: psutil.Process) -> dict[str, int]:
    totals = {"rss": 0, "uss": 0, "private": 0, "shared": 0}
    try:
        info = process.memory_info()
        totals["rss"] = int(getattr(info, "rss", 0))
        totals["private"] = int(getattr(info, "private", 0))
        totals["shared"] = int(getattr(info, "shared", 0))
        try:
            totals["uss"] = int(getattr(process.memory_full_info(), "uss", 0))
        except (psutil.AccessDenied, AttributeError):
            pass
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    return totals


def _directory_size(root: Path) -> int:
    total = 0
    try:
        for path in root.rglob("*"):
            try:
                if path.is_file():
                    total += path.stat().st_size
            except (FileNotFoundError, OSError):
                continue
    except (FileNotFoundError, OSError):
        pass
    return total


def _temp_workspace_is_clean(root: Path) -> bool:
    """Ignore empty runtime coordination directories, never task data.

    The shared temp-admission lease directory is intentionally persistent so
    independent workers can coordinate before creating files.  An empty lease
    directory is not leaked task data; any lease, lock, marker, or workspace
    remains a cleanup failure.
    """

    try:
        for child in root.iterdir():
            if child.name == ".rice_raster_reservations" and child.is_dir() and not any(child.iterdir()):
                continue
            return False
    except OSError:
        return False
    return True


def _peak_vram_mib(process_ids: set[int]) -> float | None:
    try:
        completed = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_memory",
                "--format=csv,noheader,nounits",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return None
    values = []
    for line in completed.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) != 2:
            continue
        try:
            if int(parts[0]) in process_ids:
                values.append(float(parts[1]))
        except ValueError:
            continue
    return sum(values) if values else 0.0


def monitor(args) -> dict[str, Any]:
    report_path = args.report or (
        DEFAULT_ACCEPTANCE_ROOT / "reports" / f"{args.algorithm.upper()}_REAL_ACCEPTANCE.txt"
    )
    report_path = report_path.resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    parent_process = psutil.Process(os.getpid())
    parent_baseline_rss = int(parent_process.memory_info().rss)
    monitor_temp_parent = DEFAULT_ACCEPTANCE_ROOT / "temp"
    monitor_temp_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f"{args.algorithm}_acceptance_monitor_", dir=monitor_temp_parent
    ) as temp_dir:
        temp_root = Path(temp_dir)
        task_temp_root = temp_root / "task_temp"
        task_temp_root.mkdir()
        worker_result = temp_root / "worker_result.json"
        worker_log = temp_root / "worker.log"
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            args.algorithm,
            "--worker",
            "--worker-result",
            str(worker_result),
            "--input",
            str(args.input.resolve()),
            "--output-root",
            str(args.output_root.resolve()),
            "--source-root",
            str(args.source_root.resolve()),
            "--atol",
            str(args.atol),
            "--rtol",
            str(args.rtol),
        ]
        if args.numpy_seed is not None:
            command.extend(["--numpy-seed", str(args.numpy_seed)])
        if args.params_json:
            command.extend(["--params-json", str(args.params_json.resolve())])
        if args.baseline_raster:
            command.extend(["--baseline-raster", str(args.baseline_raster.resolve())])

        started = time.perf_counter()
        worker_environment = dict(os.environ)
        worker_environment.update({
            "TEMP": str(task_temp_root),
            "TMP": str(task_temp_root),
            "TMPDIR": str(task_temp_root),
            # The production bounded services use this explicit root rather
            # than relying on the host's implicit temp selection.  Keeping it
            # here makes the acceptance monitor measure the actual memmap
            # workspace rather than only subprocess logs.
            "SMART_RASTER_TEMP_ROOT": str(task_temp_root),
        })
        with worker_log.open("w", encoding="utf-8") as log_stream:
            process = subprocess.Popen(
                command,
                stdout=log_stream,
                stderr=subprocess.STDOUT,
                text=True,
                env=worker_environment,
            )
            monitored = psutil.Process(process.pid)
            peak_rss = 0
            worker_baseline_rss = None
            peak_uss = 0
            peak_private = 0
            peak_shared = 0
            peak_process_count = 0
            peak_worker_rss = 0
            peak_worker_uss = 0
            peak_worker_private = 0
            peak_descendant_rss = 0
            observed_descendants: dict[int, dict[str, Any]] = {}
            peak_temp_disk = 0
            parent_peak_rss = parent_baseline_rss
            peak_vram: float | None = None
            timed_out = False
            over_budget = False
            while process.poll() is None:
                elapsed = time.perf_counter() - started
                if elapsed > float(args.timeout_seconds):
                    timed_out = True
                    try:
                        for child in monitored.children(recursive=True):
                            child.terminate()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                    process.terminate()
                    break
                memory = _process_tree_memory(monitored)
                worker_memory = _single_process_memory(monitored)
                peak_worker_rss = max(peak_worker_rss, worker_memory["rss"])
                peak_worker_uss = max(peak_worker_uss, worker_memory["uss"])
                peak_worker_private = max(peak_worker_private, worker_memory["private"])
                try:
                    descendants = monitored.children(recursive=True)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    descendants = []
                descendant_rss = 0
                descendant_uss = 0
                descendant_private = 0
                descendant_shared = 0
                for child in descendants:
                    child_memory = _single_process_memory(child)
                    descendant_rss += child_memory["rss"]
                    descendant_uss += child_memory["uss"]
                    descendant_private += child_memory["private"]
                    descendant_shared += child_memory["shared"]
                    record = observed_descendants.setdefault(
                        child.pid,
                        {"pid": child.pid, "name": None, "command_line": None, "peak_rss_mib": 0.0},
                    )
                    try:
                        record["name"] = child.name()
                        record["command_line"] = child.cmdline()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                    record["peak_rss_mib"] = max(
                        float(record["peak_rss_mib"]), child_memory["rss"] / (1024 * 1024)
                    )
                peak_descendant_rss = max(peak_descendant_rss, descendant_rss)
                if worker_baseline_rss is None and memory["rss"]:
                    worker_baseline_rss = memory["rss"]
                # Each process snapshot is taken separately.  Include the later
                # root+descendant observation so the reported tree peak cannot
                # be lower than its worker peak merely due to sampling order.
                peak_rss = max(peak_rss, memory["rss"], worker_memory["rss"] + descendant_rss)
                peak_uss = max(peak_uss, memory["uss"], worker_memory["uss"] + descendant_uss)
                peak_private = max(
                    peak_private,
                    memory["private"],
                    worker_memory["private"] + descendant_private,
                )
                peak_shared = max(
                    peak_shared,
                    memory["shared"],
                    worker_memory["shared"] + descendant_shared,
                )
                peak_process_count = max(peak_process_count, memory["process_count"], 1 + len(descendants))
                peak_temp_disk = max(peak_temp_disk, _directory_size(task_temp_root))
                parent_peak_rss = max(parent_peak_rss, int(parent_process.memory_info().rss))
                if args.memory_limit_mib is not None and peak_rss > float(args.memory_limit_mib) * 1024 * 1024:
                    over_budget = True
                    try:
                        descendants = monitored.children(recursive=True)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        descendants = []
                    for child in reversed(descendants):
                        try:
                            child.terminate()
                        except (psutil.NoSuchProcess, psutil.AccessDenied):
                            pass
                    try:
                        monitored.terminate()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                    break
                try:
                    pids = {monitored.pid, *(child.pid for child in monitored.children(recursive=True))}
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pids = {process.pid}
                current_vram = _peak_vram_mib(pids)
                if current_vram is not None:
                    peak_vram = max(peak_vram or 0.0, current_vram)
                time.sleep(0.2)
            try:
                exit_code = process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                exit_code = process.wait()
        wall = time.perf_counter() - started
        peak_temp_disk = max(peak_temp_disk, _directory_size(task_temp_root))
        temp_cleanup = _temp_workspace_is_clean(task_temp_root)
        worker_payload = {}
        if worker_result.is_file():
            worker_payload = json.loads(worker_result.read_text(encoding="utf-8"))
        log_tail = worker_log.read_text(encoding="utf-8", errors="replace")[-8000:]

    report = {
        "algorithm": args.algorithm,
        "input": str(args.input.resolve()),
        "wall_time_seconds": wall,
        "peak_rss_mib": peak_rss / (1024 * 1024),
        "worker_baseline_rss_mib": (worker_baseline_rss or 0) / (1024 * 1024),
        "parent_baseline_rss_mib": parent_baseline_rss / (1024 * 1024),
        "parent_peak_rss_mib": parent_peak_rss / (1024 * 1024),
        "peak_uss_mib": peak_uss / (1024 * 1024),
        "peak_private_mib": peak_private / (1024 * 1024),
        "peak_shared_mib": peak_shared / (1024 * 1024),
        "peak_process_count": peak_process_count,
        "worker_peak_rss_mib": peak_worker_rss / (1024 * 1024),
        "worker_peak_uss_mib": peak_worker_uss / (1024 * 1024),
        "worker_peak_private_mib": peak_worker_private / (1024 * 1024),
        "descendant_peak_summed_rss_mib": peak_descendant_rss / (1024 * 1024),
        "observed_descendants": list(observed_descendants.values()),
        "temp_disk_peak_mib": peak_temp_disk / (1024 * 1024),
        "temp_cleanup": temp_cleanup,
        "peak_vram_mib": peak_vram if peak_vram is not None else "NA_NO_NVIDIA_SMI",
        "process_exit": exit_code,
        "timed_out": timed_out,
        "over_budget": over_budget,
        "memory_limit_mib": args.memory_limit_mib,
        "result_path": worker_payload.get("result_path"),
        "result_equivalence": worker_payload.get("result_equivalence", "NOT_AVAILABLE"),
        "artifact_validity": worker_payload.get("artifact_validity", {"valid": False}),
        "artifact_set_validity": worker_payload.get("artifact_set_validity", {"valid": False}),
        "contract_evidence": worker_payload.get("contract_evidence", {}),
        "worker_measurements": worker_payload.get("worker_measurements", {}),
        "parent_runner_healthy": True,
        "log_tail": log_tail,
    }
    lines = [
        f"ALGORITHM={args.algorithm}",
        f"INPUT={report['input']}",
        f"WALL_TIME_SECONDS={wall:.6f}",
        f"PEAK_RSS_MIB={report['peak_rss_mib']:.3f}",
        f"WORKER_BASELINE_RSS_MIB={report['worker_baseline_rss_mib']:.3f}",
        f"WORKER_PYTHON_BASELINE_RSS_MIB={float(report['worker_measurements'].get('python_baseline_rss_mib') or 0):.3f}",
        f"WORKER_AFTER_SERVICE_IMPORT_RSS_MIB={float(report['worker_measurements'].get('after_service_import_rss_mib') or 0):.3f}",
        f"PARENT_BASELINE_RSS_MIB={report['parent_baseline_rss_mib']:.3f}",
        f"PARENT_PEAK_RSS_MIB={report['parent_peak_rss_mib']:.3f}",
        f"PEAK_USS_MIB={report['peak_uss_mib']:.3f}",
        f"PEAK_PRIVATE_MIB={report['peak_private_mib']:.3f}",
        f"PEAK_SHARED_MIB={report['peak_shared_mib']:.3f}",
        f"PEAK_PROCESS_COUNT={report['peak_process_count']}",
        f"TEMP_DISK_PEAK_MIB={report['temp_disk_peak_mib']:.3f}",
        f"TEMP_CLEANUP={'PASS' if report['temp_cleanup'] else 'FAIL'}",
        f"PEAK_VRAM_MIB={report['peak_vram_mib']}",
        f"PROCESS_EXIT={exit_code}",
        f"TIMED_OUT={str(timed_out).upper()}",
        f"OVER_BUDGET={str(over_budget).upper()}",
        f"RESULT_PATH={report['result_path']}",
        f"ARTIFACT_VALIDITY={'PASS' if report['artifact_validity'].get('valid') else 'FAIL'}",
        f"ARTIFACT_SET_VALIDITY={'PASS' if report['artifact_set_validity'].get('valid') else 'FAIL'}",
        "RESULT_EQUIVALENCE=" + (
            "PASS" if isinstance(report["result_equivalence"], dict) and report["result_equivalence"].get("pass")
            else ("FAIL" if isinstance(report["result_equivalence"], dict) else str(report["result_equivalence"]))
        ),
        "",
        json.dumps(report, ensure_ascii=False, indent=2),
    ]
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # Keep console output portable on Windows code pages; the UTF-8 report retains Chinese details.
    print(json.dumps({**report, "report": str(report_path)}, ensure_ascii=True, indent=2))
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("algorithm", choices=tuple(SERVICE_NAMES))
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument(
        "--output-root",
        type=Path,
        help="Generated artifact root; defaults to repo-local .runtime/acceptance/phase5/<date>/<algorithm>.",
    )
    parser.add_argument("--params-json", type=Path)
    parser.add_argument("--baseline-raster", type=Path)
    parser.add_argument("--atol", type=float, default=1e-6)
    parser.add_argument("--rtol", type=float, default=1e-6)
    parser.add_argument("--timeout-seconds", type=float, default=14400)
    parser.add_argument("--memory-limit-mib", type=float)
    parser.add_argument("--source-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--numpy-seed", type=int)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--worker-result", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.output_root is None:
        directory_name = "satellite_measurement" if args.algorithm == "satellite" else args.algorithm
        args.output_root = DEFAULT_ACCEPTANCE_ROOT / directory_name
    if args.worker:
        if args.worker_result is None:
            parser.error("--worker-result is required in worker mode")
        run_algorithm_worker(args)
        return 0
    report = monitor(args)
    return 0 if (
        report["process_exit"] == 0
        and report["artifact_validity"].get("valid")
        and report["artifact_set_validity"].get("valid")
        and report["temp_cleanup"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
