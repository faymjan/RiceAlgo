from __future__ import annotations

from pathlib import Path
import json
import subprocess
import sys

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from algorithm_runtime.bounded_raster import (
    MIB,
    InsufficientMemoryBudget,
    InsufficientTempStorage,
    MemoryExecutionContract,
    StreamingStatistics,
    TempStorageContract,
    TempStorageConfigurationError,
    TemporaryRasterWorkspace,
    copy_bands_windowed,
    crop_raster_to_disk_backed_arrays,
    exact_quantiles_disk_backed,
    gaussian_filter_array_disk_backed,
    generator_choice_indices_disk_backed,
    gdal_warp_memory_mib,
    heavy_concurrency,
    iter_windows,
    legacy_randomstate_choice_indices,
    median_filter_array_disk_backed,
    normalized_gaussian_filter_array_disk_backed,
    plan_for_dataset,
    plan_window_shape,
    require_production_resource_configuration,
    ensure_temp_storage,
    estimate_temp_storage_bytes,
    run_command_with_memory_watchdog,
    run_callable_with_memory_watchdog,
    recover_stale_raster_workspaces,
    require_production_resource_configuration,
    reserve_temp_storage,
    resize_array_disk_backed,
    write_array_windowed,
    with_halo,
)


def _contract(**overrides) -> MemoryExecutionContract:
    values = dict(
        budget_bytes=128 * MIB,
        baseline_bytes=16 * MIB,
        live_input_bands=4,
        input_itemsize=2,
        live_compute_arrays=7,
        compute_itemsize=4,
        live_output_arrays=2,
        output_itemsize=4,
        safety_factor=1.4,
        halo=3,
        min_window_edge=32,
    )
    values.update(overrides)
    return MemoryExecutionContract(**values)


def _allocate_until_terminated(marker_path: str) -> None:
    Path(marker_path).write_text("started", encoding="utf-8")
    chunks = []
    for _ in range(40):
        chunks.append(bytearray(4 * MIB))
        import time
        time.sleep(0.03)


def _write_small_marker(marker_path: str) -> None:
    Path(marker_path).write_text("next-job-ok", encoding="utf-8")


def test_window_coverage_has_no_gap_or_overlap():
    plan = plan_window_shape(997, 613, _contract(), native_block_shape=(64, 128))
    coverage = np.zeros((613, 997), dtype=np.uint8)
    for window in iter_windows(997, 613, plan):
        rows = slice(int(window.row_off), int(window.row_off + window.height))
        cols = slice(int(window.col_off), int(window.col_off + window.width))
        coverage[rows, cols] += 1
    assert np.all(coverage == 1)


def test_halo_valid_center_matches_write_window_at_edges():
    plan = plan_window_shape(233, 171, _contract(), native_block_shape=(32, 32))
    source = np.arange(171 * 233, dtype=np.int64).reshape(171, 233)
    rebuilt = np.empty_like(source)
    for write in iter_windows(233, 171, plan):
        mapping = with_halo(write, width=233, height=171, halo=3)
        read_rows = slice(int(mapping.read.row_off), int(mapping.read.row_off + mapping.read.height))
        read_cols = slice(int(mapping.read.col_off), int(mapping.read.col_off + mapping.read.width))
        tile = source[read_rows, read_cols]
        center = tile[mapping.valid_rows, mapping.valid_cols]
        out_rows = slice(int(write.row_off), int(write.row_off + write.height))
        out_cols = slice(int(write.col_off), int(write.col_off + write.width))
        rebuilt[out_rows, out_cols] = center
    assert np.array_equal(rebuilt, source)


def test_halo_neighbor_result_matches_whole_raster_at_tile_boundaries():
    source = np.arange(79 * 113, dtype=np.float64).reshape(79, 113)

    def box_sum(values: np.ndarray) -> np.ndarray:
        padded = np.pad(values, 1, mode="constant", constant_values=0)
        windows = np.lib.stride_tricks.sliding_window_view(padded, (3, 3))
        return np.sum(windows, axis=(-2, -1), dtype=np.float64)

    expected = box_sum(source)
    rebuilt = np.empty_like(expected)
    plan = plan_window_shape(
        source.shape[1],
        source.shape[0],
        _contract(
            budget_bytes=64 * MIB,
            baseline_bytes=64 * MIB - 128 * 1024,
            halo=1,
            min_window_edge=8,
        ),
    )
    for write in iter_windows(source.shape[1], source.shape[0], plan):
        mapping = with_halo(
            write,
            width=source.shape[1],
            height=source.shape[0],
            halo=1,
        )
        read_rows = slice(int(mapping.read.row_off), int(mapping.read.row_off + mapping.read.height))
        read_cols = slice(int(mapping.read.col_off), int(mapping.read.col_off + mapping.read.width))
        filtered = box_sum(source[read_rows, read_cols])
        out_rows = slice(int(write.row_off), int(write.row_off + write.height))
        out_cols = slice(int(write.col_off), int(write.col_off + write.width))
        rebuilt[out_rows, out_cols] = filtered[mapping.valid_rows, mapping.valid_cols]
    assert np.array_equal(rebuilt, expected)


def test_lower_budget_reduces_window_area():
    large = plan_window_shape(10000, 10000, _contract(budget_bytes=512 * MIB))
    small = plan_window_shape(10000, 10000, _contract(budget_bytes=96 * MIB))
    assert small.width * small.height < large.width * large.height
    assert small.estimated_peak_bytes <= small.budget_bytes


def test_insufficient_budget_fails_closed():
    with pytest.raises(InsufficientMemoryBudget, match="INSUFFICIENT_MEMORY_BUDGET"):
        plan_window_shape(1000, 1000, _contract(budget_bytes=32 * MIB))


def test_streaming_statistics_equal_numpy_float64():
    rng = np.random.default_rng(20260826)
    values = rng.normal(size=(173, 219)).astype(np.float32)
    values[::11, ::7] = np.nan
    stats = StreamingStatistics()
    for row in range(0, values.shape[0], 23):
        stats.update(values[row : row + 23])
    finite = values[np.isfinite(values)].astype(np.float64)
    result = stats.as_dict()
    assert result["count"] == finite.size
    assert result["min"] == pytest.approx(float(np.min(finite)))
    assert result["max"] == pytest.approx(float(np.max(finite)))
    assert result["mean"] == pytest.approx(float(np.mean(finite)), abs=1e-12)
    assert result["std"] == pytest.approx(float(np.std(finite)), abs=1e-12)


@pytest.mark.parametrize("population_size,sample_size", [(20001, 20000), (50003, 20000)])
def test_disk_backed_legacy_choice_matches_indices_and_final_randomstate(
    tmp_path: Path,
    population_size: int,
    sample_size: int,
):
    expected_rng = np.random.RandomState(20260826)
    actual_rng = np.random.RandomState(20260826)

    expected = expected_rng.choice(population_size, sample_size, replace=False)
    actual = legacy_randomstate_choice_indices(
        population_size,
        sample_size,
        workspace=tmp_path,
        rng=actual_rng,
        initialize_chunk_size=997,
    )

    assert np.array_equal(actual, expected)
    expected_state = expected_rng.get_state()
    actual_state = actual_rng.get_state()
    assert expected_state[0] == actual_state[0]
    assert np.array_equal(expected_state[1], actual_state[1])
    assert expected_state[2:] == actual_state[2:]
    assert list(tmp_path.iterdir()) == []


def test_disk_backed_legacy_choice_rejects_generator(tmp_path: Path):
    with pytest.raises(TypeError, match="legacy numpy RandomState API"):
        legacy_randomstate_choice_indices(
            32,
            8,
            workspace=tmp_path,
            rng=np.random.default_rng(0),
        )


@pytest.mark.parametrize("population_size", [200_001, 250_003, 1_000_003])
def test_disk_backed_generator_choice_matches_m3m_sequence_and_final_state(
    tmp_path: Path,
    population_size: int,
):
    expected_rng = np.random.default_rng(0)
    actual_rng = np.random.default_rng(0)
    expected = expected_rng.choice(population_size, size=200_000, replace=False)
    actual = generator_choice_indices_disk_backed(
        population_size,
        200_000,
        workspace=tmp_path,
        rng=actual_rng,
        initialize_chunk_size=8191,
    )
    assert np.array_equal(actual, expected)
    assert actual_rng.bit_generator.state == expected_rng.bit_generator.state
    assert list(tmp_path.iterdir()) == []


def test_rgb_gt20000_exact_quantile_matches_numpy_with_ties_nodata_and_edges(tmp_path: Path):
    rng = np.random.default_rng(20260826)
    values = rng.integers(-9, 10, size=30_017).astype(np.float32)
    values[::97] = np.nan
    values[1] = np.finfo(np.float32).min
    values[2] = np.finfo(np.float32).max
    values[3] = -0.0
    values[4] = 0.0
    valid = np.ones(values.shape, dtype=bool)
    valid[::131] = False
    quantiles = np.linspace(0.0, 1.0, 6)
    expected = np.quantile(values[valid & np.isfinite(values)], quantiles)

    with TemporaryRasterWorkspace(tmp_path, prefix="exact_quantile_") as workspace:
        actual = exact_quantiles_disk_backed(
            values,
            quantiles,
            workspace=workspace.path,
            valid_mask=valid,
            chunk_items=4093,
            merge_fan_in=3,
        )
        assert np.array_equal(actual, expected)
        assert list(workspace.path.iterdir()) == []


def test_m3m_striped_resize_stages_are_bit_exact(tmp_path: Path):
    from skimage.transform import resize

    rng = np.random.default_rng(20260826)
    source_values = rng.normal(size=(1001, 1003)).astype(np.float32)
    source = np.memmap(
        tmp_path / "resize_source.f32",
        mode="w+",
        dtype=np.float32,
        shape=source_values.shape,
    )
    source[:] = source_values

    reduced_shape = (source.shape[0] // 4, source.shape[1] // 4)
    stage1 = np.memmap(
        tmp_path / "resize_stage1.f32",
        mode="w+",
        dtype=np.float32,
        shape=reduced_shape,
    )
    resize_array_disk_backed(source, stage1, order=0, tile_shape=(73, 61))
    expected_stage1 = resize(
        source_values,
        reduced_shape,
        order=0,
        anti_aliasing=False,
        preserve_range=True,
    )
    assert np.array_equal(stage1, expected_stage1)

    stage2 = np.memmap(
        tmp_path / "resize_stage2.f32",
        mode="w+",
        dtype=np.float32,
        shape=source_values.shape,
    )
    resize_array_disk_backed(stage1, stage2, order=1, tile_shape=(79, 67))
    expected_stage2 = resize(
        expected_stage1,
        source_values.shape,
        order=1,
        anti_aliasing=False,
        preserve_range=True,
    )
    assert np.array_equal(stage2, expected_stage2)


def test_m3m_tiled_gaussian_full_grid_is_bit_exact_across_tiles(tmp_path: Path):
    from scipy import ndimage as ndi

    rng = np.random.default_rng(20260826)
    values = rng.normal(size=(1001, 1003)).astype(np.float32)
    source = np.memmap(
        tmp_path / "gaussian_source.f32",
        mode="w+",
        dtype=np.float32,
        shape=values.shape,
    )
    destination = np.memmap(
        tmp_path / "gaussian_output.f32",
        mode="w+",
        dtype=np.float32,
        shape=values.shape,
    )
    source[:] = values
    gaussian_filter_array_disk_backed(
        source,
        destination,
        sigma=1.5,
        truncate=4.0,
        tile_shape=(127, 131),
    )
    expected = ndi.gaussian_filter(values, sigma=1.5, mode="reflect", truncate=4.0)
    assert np.array_equal(destination, expected)


def test_m3m_tiled_normalized_gaussian_is_bit_exact(tmp_path: Path):
    from scipy import ndimage as ndi

    rng = np.random.default_rng(7)
    values = rng.normal(size=(257, 263)).astype(np.float32)
    mask = rng.random(values.shape) > 0.17
    expected_values = ndi.gaussian_filter(
        np.where(mask, values, 0.0).astype(np.float32),
        sigma=0.5,
    )
    expected_weights = ndi.gaussian_filter(mask.astype(np.float32), sigma=0.5)
    expected = np.where(
        mask,
        expected_values / np.where(expected_weights > 1e-6, expected_weights, 1.0),
        np.nan,
    ).astype(np.float32)
    destination = np.memmap(
        tmp_path / "normalized_gaussian.f32",
        mode="w+",
        dtype=np.float32,
        shape=values.shape,
    )
    normalized_gaussian_filter_array_disk_backed(
        values,
        mask,
        destination,
        sigma=0.5,
        tile_shape=(61, 59),
    )
    assert np.array_equal(destination, expected, equal_nan=True)


def test_rgb_tiled_median_is_bit_exact_across_tiles(tmp_path: Path):
    rng = np.random.default_rng(20260826)
    values = rng.normal(size=(513, 519)).astype(np.float32)
    destination = np.memmap(
        tmp_path / "median.f32", mode="w+", dtype=np.float32, shape=values.shape
    )
    median_filter_array_disk_backed(
        values, destination, size=7, tile_shape=(127, 131)
    )
    try:
        import cv2

        expected = cv2.medianBlur(values, 7)
    except Exception:
        from scipy.ndimage import median_filter

        expected = median_filter(values, size=7)
    assert np.array_equal(destination, expected)


def test_windowed_geometry_crop_matches_rasterio_mask(tmp_path: Path):
    from rasterio.mask import mask as raster_mask
    from shapely.geometry import box, mapping

    values = np.arange(3 * 79 * 113, dtype=np.uint16).reshape(3, 79, 113)
    values[:, 9, 11] = 65535
    raster_path = tmp_path / "crop_source.tif"
    profile = {
        "driver": "GTiff",
        "width": 113,
        "height": 79,
        "count": 3,
        "dtype": "uint16",
        "crs": "EPSG:32650",
        "transform": from_origin(500000.0, 3500000.0, 2.0, 2.0),
        "nodata": 65535,
    }
    with rasterio.open(raster_path, "w", **profile) as destination:
        destination.write(values)
    geometry = mapping(box(500017.5, 3499877.0, 500181.25, 3499983.5))
    with rasterio.open(raster_path) as source:
        expected, expected_transform = raster_mask(
            source,
            [geometry],
            crop=True,
            filled=False,
            indexes=(1, 2, 3),
        )
        outputs, actual_transform, _window = crop_raster_to_disk_backed_arrays(
            source,
            [geometry],
            (1, 2, 3),
            workspace=tmp_path,
            tile_shape=(17, 19),
        )
    expected_float = expected.data.astype(np.float32)
    expected_float[np.ma.getmaskarray(expected)] = np.nan
    assert actual_transform == expected_transform
    assert all(
        np.array_equal(output, expected_float[index], equal_nan=True)
        for index, output in enumerate(outputs)
    )


def test_temporary_workspace_cleans_up_on_success_and_failure(tmp_path: Path):
    with TemporaryRasterWorkspace(tmp_path) as workspace:
        success_path = workspace.path
        workspace.child("chunk.bin").write_bytes(b"ok")
    assert success_path is not None and not success_path.exists()

    failure_path = None
    with pytest.raises(RuntimeError):
        with TemporaryRasterWorkspace(tmp_path) as workspace:
            failure_path = workspace.path
            workspace.child("chunk.bin").write_bytes(b"partial")
            raise RuntimeError("boom")
    assert failure_path is not None and not failure_path.exists()


def test_windowed_band_copy_preserves_values_dtype_nodata_and_georeference(tmp_path: Path):
    transform = from_origin(768884.0, 3664589.0, 0.03, 0.03)
    source_path = tmp_path / "source.tif"
    output_path = tmp_path / "output.tif"
    values = np.arange(37 * 53, dtype=np.uint16).reshape(37, 53)
    values[::7, ::5] = 65535
    profile = {
        "driver": "GTiff",
        "width": values.shape[1],
        "height": values.shape[0],
        "count": 1,
        "dtype": "uint16",
        "crs": "EPSG:32650",
        "transform": transform,
        "nodata": 65535,
    }
    with rasterio.open(source_path, "w", **profile) as destination:
        destination.write(values, 1)

    with rasterio.open(source_path) as source:
        plan = plan_for_dataset(source, contract=_contract(min_window_edge=1))
        with rasterio.open(output_path, "w", **source.profile) as destination:
            copy_bands_windowed([source], destination, plan=plan)

    with rasterio.open(source_path) as source, rasterio.open(output_path) as output:
        assert output.dtypes == source.dtypes == ("uint16",)
        assert output.nodata == source.nodata == 65535
        assert output.crs == source.crs
        assert output.transform == source.transform
        assert output.bounds == source.bounds
        assert np.array_equal(output.read(1), values)


def test_windowed_array_writer_is_exact_without_overlap(tmp_path: Path):
    output_path = tmp_path / "written.tif"
    values = np.linspace(-2.5, 4.5, 41 * 67, dtype=np.float32).reshape(41, 67)
    profile = {
        "driver": "GTiff",
        "width": values.shape[1],
        "height": values.shape[0],
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": from_origin(121.0, 31.0, 0.0001, 0.0001),
        "nodata": -9999.0,
    }
    plan = plan_window_shape(values.shape[1], values.shape[0], _contract(min_window_edge=1))
    with rasterio.open(output_path, "w", **profile) as destination:
        write_array_windowed(destination, values, band_index=1, plan=plan)
    with rasterio.open(output_path) as result:
        assert result.dtypes == ("float32",)
        assert result.nodata == -9999.0
        assert result.crs.to_string() == "EPSG:4326"
        assert result.transform == profile["transform"]
        assert np.array_equal(result.read(1), values)


def test_heavy_concurrency_defaults_to_one_and_accepts_explicit_override(monkeypatch):
    monkeypatch.delenv("TEST_HEAVY_CONCURRENCY", raising=False)
    assert heavy_concurrency("TEST_HEAVY") == 1
    monkeypatch.setenv("TEST_HEAVY_CONCURRENCY", "2")
    assert heavy_concurrency("TEST_HEAVY") == 2


def test_production_resource_configuration_requires_explicit_deployment_controls(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SMART_ENV", "production")
    for name in (
        "SMART_RASTER_MEMORY_MIB",
        "SMART_RASTER_BASELINE_MIB",
        "SMART_RASTER_TEMP_MIB",
        "SMART_RASTER_TEMP_RESERVE_MIB",
        "SMART_RASTER_TEMP_ROOT",
        "SMART_HEAVY_CONCURRENCY",
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(TempStorageConfigurationError, match="SMART_RASTER_MEMORY_MIB"):
        require_production_resource_configuration()

    monkeypatch.setenv("SMART_RASTER_MEMORY_MIB", "6144")
    monkeypatch.setenv("SMART_RASTER_BASELINE_MIB", "512")
    monkeypatch.setenv("SMART_RASTER_TEMP_MIB", "8192")
    monkeypatch.setenv("SMART_RASTER_TEMP_RESERVE_MIB", "8192")
    monkeypatch.setenv("SMART_RASTER_TEMP_ROOT", str(tmp_path))
    monkeypatch.setenv("SMART_HEAVY_CONCURRENCY", "1")
    require_production_resource_configuration()


def test_gdal_warp_cache_is_budget_derived_and_leaves_room_for_other_arrays():
    small = _contract(budget_bytes=128 * MIB, baseline_bytes=32 * MIB)
    large = _contract(budget_bytes=256 * MIB, baseline_bytes=32 * MIB)
    assert 1 <= gdal_warp_memory_mib(small) < small.available_bytes // MIB
    assert gdal_warp_memory_mib(small) < gdal_warp_memory_mib(large)


def test_temp_disk_budget_admits_estimate_and_fails_closed(tmp_path: Path):
    required = estimate_temp_storage_bytes(100, 80, layers=3, itemsize=4)
    admitted = ensure_temp_storage(
        tmp_path,
        required_bytes=required,
        contract=TempStorageContract(budget_bytes=required + 1, reserve_free_bytes=0),
    )
    assert admitted.required_bytes == required
    with pytest.raises(InsufficientTempStorage, match="INSUFFICIENT_TEMP_STORAGE"):
        ensure_temp_storage(
            tmp_path,
            required_bytes=required,
            contract=TempStorageContract(budget_bytes=required - 1, reserve_free_bytes=0),
        )


def test_temp_storage_errors_distinguish_task_cap_from_host_free_space(tmp_path: Path, monkeypatch):
    required = 4096
    with pytest.raises(InsufficientTempStorage, match="TEMP_TASK_BUDGET_TOO_LOW"):
        ensure_temp_storage(
            tmp_path,
            required_bytes=required,
            contract=TempStorageContract(budget_bytes=required - 1, reserve_free_bytes=0),
        )

    class _Usage:
        free = 1024

    monkeypatch.setattr("algorithm_runtime.bounded_raster.shutil.disk_usage", lambda _path: _Usage())
    with pytest.raises(InsufficientTempStorage, match="HOST_TEMP_STORAGE_INSUFFICIENT"):
        ensure_temp_storage(
            tmp_path,
            required_bytes=required,
            contract=TempStorageContract(budget_bytes=required, reserve_free_bytes=0),
        )


def test_temp_storage_reservation_closes_cross_worker_free_space_race(tmp_path: Path, monkeypatch):
    class _Usage:
        free = 3000

    monkeypatch.setattr("algorithm_runtime.bounded_raster.shutil.disk_usage", lambda _path: _Usage())
    contract = TempStorageContract(budget_bytes=4096, reserve_free_bytes=0)
    first = reserve_temp_storage(tmp_path, required_bytes=2000, contract=contract)
    try:
        with pytest.raises(InsufficientTempStorage, match="HOST_TEMP_STORAGE_INSUFFICIENT"):
            reserve_temp_storage(tmp_path, required_bytes=2000, contract=contract)
    finally:
        first.release()
    second = reserve_temp_storage(tmp_path, required_bytes=2000, contract=contract)
    assert second.path.exists()
    second.release()


def test_production_requires_explicit_resource_controls(monkeypatch):
    monkeypatch.setenv("SMART_ENV", "production")
    for name in (
        "SMART_RASTER_MEMORY_MIB", "SMART_RASTER_BASELINE_MIB", "SMART_RASTER_TEMP_MIB",
        "SMART_RASTER_TEMP_RESERVE_MIB", "SMART_RASTER_TEMP_ROOT", "SMART_HEAVY_CONCURRENCY",
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(RuntimeError, match="TEMP_STORAGE_CONFIGURATION_INVALID"):
        require_production_resource_configuration()
    for name, value in {
        "SMART_RASTER_MEMORY_MIB": "6144", "SMART_RASTER_BASELINE_MIB": "512",
        "SMART_RASTER_TEMP_MIB": "8192", "SMART_RASTER_TEMP_RESERVE_MIB": "8192",
        "SMART_RASTER_TEMP_ROOT": "C:/data/raster-temp", "SMART_HEAVY_CONCURRENCY": "1",
    }.items():
        monkeypatch.setenv(name, value)
    require_production_resource_configuration()

def test_stale_workspace_recovery_removes_only_expired_orphaned_owned_workspace(tmp_path: Path):
    stale = tmp_path / "m3m_main_path_stale"
    stale.mkdir()
    (tmp_path / ".m3m_main_path_stale.raster_workspace.json").write_text(
        json.dumps({"pid": 0, "created_at": 1.0}), encoding="utf-8"
    )
    (stale / "partial.raw").write_bytes(b"partial")

    active = tmp_path / "m3m_main_path_active"
    active.mkdir()
    (tmp_path / ".m3m_main_path_active.raster_workspace.json").write_text(
        json.dumps({"pid": 0, "created_at": 999.0}), encoding="utf-8"
    )
    unowned = tmp_path / "m3m_main_path_unowned"
    unowned.mkdir()

    assert recover_stale_raster_workspaces(
        tmp_path, prefix="m3m_main_path_", ttl_seconds=60, now=1000.0
    ) == 1
    assert not stale.exists()
    assert active.exists()
    assert unowned.exists()


def test_over_budget_child_is_terminated_parent_survives_temp_cleans_and_next_job_runs(tmp_path: Path):
    marker_parent = tmp_path / "watchdog"
    with TemporaryRasterWorkspace(
        marker_parent,
        required_bytes=1024,
        temp_contract=TempStorageContract(budget_bytes=4096, reserve_free_bytes=0),
    ) as workspace:
        workspace_path = workspace.path
        marker = workspace.child("child_started.txt")
        code = (
            "import pathlib,time; "
            f"pathlib.Path({str(marker)!r}).write_text('started'); "
            "chunks=[]; "
            "[(chunks.append(bytearray(4*1024*1024)), time.sleep(0.03)) for _ in range(40)]"
        )
        result = run_command_with_memory_watchdog(
            [sys.executable, "-c", code],
            memory_limit_bytes=96 * MIB,
            timeout_seconds=10,
        )
        assert marker.is_file()
        assert result.over_budget is True
        assert result.returncode != 0
        assert subprocess.run(
            [sys.executable, "-c", "print('next-job-ok')"],
            check=False,
            capture_output=True,
            text=True,
        ).stdout.strip() == "next-job-ok"
    assert workspace_path is not None and not workspace_path.exists()


def test_callable_watchdog_terminates_over_budget_child_and_runs_next_job(tmp_path: Path):
    marker = tmp_path / "callable_started.txt"
    with TemporaryRasterWorkspace(tmp_path, prefix="callable_watch_") as workspace:
        result = run_callable_with_memory_watchdog(
            _allocate_until_terminated,
            args=(str(marker),),
            memory_limit_bytes=96 * MIB,
            workspace=workspace.path,
            timeout_seconds=10,
        )
        assert result.over_budget is True
        assert result.returncode != 0
        next_marker = workspace.child("next_job.txt")
        next_result = run_callable_with_memory_watchdog(
            _write_small_marker,
            args=(str(next_marker),),
            memory_limit_bytes=96 * MIB,
            workspace=workspace.path,
            timeout_seconds=10,
        )
        assert next_result.over_budget is False
        assert next_result.returncode == 0
        assert next_marker.read_text(encoding="utf-8") == "next-job-ok"
