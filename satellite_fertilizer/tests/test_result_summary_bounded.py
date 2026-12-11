from __future__ import annotations

import numpy as np
import rasterio
from rasterio.transform import from_origin
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from algorithm_runtime.bounded_raster import MemoryExecutionContract

SATELLITE_ROOT = Path(__file__).resolve().parents[1]
if str(SATELLITE_ROOT) not in sys.path:
    sys.path.insert(0, str(SATELLITE_ROOT))
from rx_service import _raster_execution_summary_windowed


def test_final_machine_result_summary_is_windowed_exact_and_filters_nodata(tmp_path) -> None:
    path = tmp_path / "machine.tif"
    values = np.array(
        [
            [9.0, 12.0, 15.0, -9999.0],
            [9.0, np.nan, np.inf, 15.0],
            [12.0, 12.0, 15.0, 9.0],
        ],
        dtype=np.float32,
    )
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype="float32",
        nodata=-9999.0,
        crs="EPSG:4326",
        transform=from_origin(120.0, 31.0, 0.0001, 0.0001),
    ) as dst:
        dst.write(values, 1)

    summary = _raster_execution_summary_windowed(
        str(path),
        nodata_value=-9999.0,
        contract=MemoryExecutionContract.from_environment(),
    )
    expected = np.array([9.0, 12.0, 15.0, 9.0, 15.0, 12.0, 12.0, 15.0, 9.0])
    assert summary["valid_count"] == expected.size
    assert summary["min"] == 9.0
    assert summary["max"] == 15.0
    assert summary["mean"] == np.mean(expected)
    assert summary["levels_kg_per_mu"] == [9.0, 12.0, 15.0]


def test_final_machine_result_summary_fails_closed_for_unexpected_continuous_levels(
    tmp_path,
) -> None:
    path = tmp_path / "unexpected-continuous-machine.tif"
    values = np.arange(300, dtype=np.float32).reshape(15, 20)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype="float32",
        nodata=-9999.0,
        crs="EPSG:4326",
        transform=from_origin(120.0, 31.0, 0.0001, 0.0001),
    ) as dst:
        dst.write(values, 1)

    with np.testing.assert_raises_regex(RuntimeError, "bounded exact execution-level contract"):
        _raster_execution_summary_windowed(
            str(path),
            nodata_value=-9999.0,
            contract=MemoryExecutionContract.from_environment(),
        )
