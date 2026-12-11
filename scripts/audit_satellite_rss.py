"""Measure fixed and NFOA RSS components without loading user imagery."""

from __future__ import annotations

import argparse
import gc
import json
import os
import sys
import threading
import time
from pathlib import Path

import psutil


REPO_ROOT = Path(__file__).resolve().parents[1]


def rss_mib() -> float:
    return psutil.Process(os.getpid()).memory_info().rss / (1024.0 * 1024.0)


def memory_snapshot() -> dict[str, float | str]:
    process = psutil.Process(os.getpid())
    info = process.memory_info()
    try:
        full = process.memory_full_info()
        uss: float | str = float(getattr(full, "uss")) / (1024.0 * 1024.0)
    except (psutil.AccessDenied, AttributeError):
        uss = "NOT_SUPPORTED"
    shared_raw = getattr(info, "shared", None)
    return {
        "rss_mib": float(info.rss) / (1024.0 * 1024.0),
        "uss_mib": uss,
        "private_mib": float(getattr(info, "private", 0)) / (1024.0 * 1024.0),
        "shared_mib": (
            float(shared_raw) / (1024.0 * 1024.0)
            if shared_raw is not None
            else "NOT_EXPOSED_BY_PSUTIL_ON_WINDOWS"
        ),
        "vms_mib": float(getattr(info, "vms", 0)) / (1024.0 * 1024.0),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, default=REPO_ROOT)
    args = parser.parse_args()
    source_root = args.source_root.resolve()
    satellite_root = source_root / "satellite_fertilizer"
    sys.path.insert(0, str(satellite_root))
    sys.path.insert(0, str(source_root))

    result: dict[str, object] = {
        "source_root": str(source_root),
        "process_baseline": memory_snapshot(),
        "process_baseline_rss_mib": rss_mib(),
    }

    import numpy as np

    result["after_numpy_import_rss_mib"] = rss_mib()
    result["after_numpy_import"] = memory_snapshot()
    import processing

    result["after_processing_import_rss_mib"] = rss_mib()
    result["after_processing_import"] = memory_snapshot()
    import rx_service  # noqa: F401

    result["after_geospatial_service_import_rss_mib"] = rss_mib()
    result["after_geospatial_service_import"] = memory_snapshot()
    result["before_nfoa_rss_mib"] = rss_mib()

    peak = [rss_mib()]
    stop = threading.Event()

    def monitor() -> None:
        while not stop.wait(0.002):
            peak[0] = max(peak[0], rss_mib())

    monitor_thread = threading.Thread(target=monitor, daemon=True)
    monitor_thread.start()
    grid = np.linspace(0.08, 0.82, 256 * 256, dtype=np.float32).reshape(256, 256)
    red = np.clip(grid * 0.42, 0.02, 0.7).astype(np.float32)
    nir = np.clip(grid + 0.14, 0.05, 0.95).astype(np.float32)
    rededge = np.clip(grid * 0.58 + 0.05, 0.03, 0.8).astype(np.float32)
    outputs = processing.generate_nfoa_prescription(
        red, nir, rededge, dat=48, base_product_kg_mu=20.0
    )
    peak[0] = max(peak[0], rss_mib())
    stop.set()
    monitor_thread.join(timeout=2)
    result["nfoa_peak_rss_mib"] = peak[0]
    result["nfoa_output_valid"] = bool(np.count_nonzero(outputs[3]) > 0)
    del outputs, red, nir, rededge, grid
    gc.collect()
    result["after_nfoa_cleanup_rss_mib"] = rss_mib()
    result["after_nfoa_cleanup"] = memory_snapshot()

    # Importing the optional vector path should no longer import torch/SAM.
    import vector_extraction  # noqa: F401
    import sam_runtime

    result["optional_vector_import_rss_mib"] = rss_mib()
    result["optional_vector_import"] = memory_snapshot()
    result["torch_loaded_by_vector_import"] = "torch" in sys.modules
    checkpoint = os.environ.get(
        "SAM_CHECKPOINT_PATH", str(satellite_root / "models" / "sam_vit_b_01ec64.pth")
    )
    if Path(checkpoint).is_file():
        result["after_model_load_rss_mib"] = "NOT_RUN_SAFETY_MODEL_LOAD_REQUIRES_EXPLICIT_ACCEPTANCE"
    else:
        result["after_model_load_rss_mib"] = "NOT_AVAILABLE_CHECKPOINT_MISSING"
    unloaded = getattr(sam_runtime, "_UNLOADED", None)
    result["sam_dependency_state"] = (
        "UNLOADED" if unloaded is not None and sam_runtime.torch is unloaded else "LOADED_OR_LEGACY_EAGER"
    )
    result["shared_or_mapped_memory_method"] = (
        "psutil.memory_info.shared is unavailable on this Windows build; "
        "USS and private commit are reported separately"
    )

    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
