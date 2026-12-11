"""Shared bounded-memory primitives for production raster execution.

The helpers in this module deliberately operate on raster windows and scalar
statistics only.  They do not define agronomic formulas, thresholds, units, or
output schemas.  Algorithm services remain responsible for those semantics.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import heapq
import json
import math
import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import traceback
from typing import Callable, Iterable, Iterator, Mapping, Sequence
import uuid

import numpy as np
from rasterio.windows import Window

from .task_cancellation import raise_if_cancelled


MIB = 1024 * 1024
DEFAULT_MEMORY_BUDGET_MIB = 2048
MINIMUM_WORKING_SET_MIB = 64
DEFAULT_SAFETY_FACTOR = 1.35
DEFAULT_MIN_WINDOW_EDGE = 64
DEFAULT_TEMP_DISK_MULTIPLIER = 4
DEFAULT_STALE_TEMP_TTL_SECONDS = 24 * 60 * 60
_RESERVATION_DIR = ".rice_raster_reservations"
_RESERVATION_LOCK_DIR = ".rice_raster_reservation_lock"


class InsufficientMemoryBudget(ValueError):
    """Raised before allocation when no viable raster window fits the budget."""

    code = "INSUFFICIENT_MEMORY_BUDGET"


class InsufficientTempStorage(RuntimeError):
    """Raised before execution when temporary storage cannot fit the task."""

    code = "INSUFFICIENT_TEMP_STORAGE"


class TempStorageConfigurationError(RuntimeError):
    """Raised when a production worker has no explicitly configured temp root."""

    code = "TEMP_STORAGE_CONFIGURATION_INVALID"


def require_production_resource_configuration(
    *,
    prefix: str = "SMART_RASTER",
    require_heavy_concurrency: bool = True,
) -> None:
    """Reject a production heavy worker that would inherit development defaults.

    A bounded execution plan only protects a deployment when its budget and
    workspace live on deliberately provisioned storage.  Development remains
    ergonomic, but production must name every resource control explicitly.
    """

    app_env = str(os.environ.get("SMART_ENV", os.environ.get("APP_ENV", "development"))).strip().lower()
    if app_env not in {"production", "prod"}:
        return
    required = [
        f"{prefix}_MEMORY_MIB",
        f"{prefix}_BASELINE_MIB",
        f"{prefix}_TEMP_MIB",
        f"{prefix}_TEMP_RESERVE_MIB",
        f"{prefix}_TEMP_ROOT",
    ]
    if require_heavy_concurrency:
        required.append("SMART_HEAVY_CONCURRENCY")
    missing = [name for name in required if not str(os.environ.get(name, "")).strip()]
    if missing:
        raise TempStorageConfigurationError(
            "TEMP_STORAGE_CONFIGURATION_INVALID: production heavy worker requires explicit "
            + ",".join(missing)
        )


class MemoryBudgetExceeded(RuntimeError):
    """Raised by a healthy supervisor after terminating an oversized child."""

    code = "MEMORY_BUDGET_EXCEEDED"


class HeavyJobTerminated(RuntimeError):
    """Raised when an isolated heavy child exits without completing normally."""

    code = "HEAVY_JOB_TERMINATED"


@dataclass(frozen=True)
class MemoryExecutionContract:
    """Memory inputs used to derive a raster window instead of guessing a tile."""

    budget_bytes: int
    baseline_bytes: int = 0
    live_input_bands: int = 1
    input_itemsize: int = 4
    live_compute_arrays: int = 2
    compute_itemsize: int = 4
    live_output_arrays: int = 1
    output_itemsize: int = 4
    safety_factor: float = DEFAULT_SAFETY_FACTOR
    halo: int = 0
    min_window_edge: int = DEFAULT_MIN_WINDOW_EDGE

    @property
    def bytes_per_pixel(self) -> float:
        raw = (
            self.live_input_bands * self.input_itemsize
            + self.live_compute_arrays * self.compute_itemsize
            + self.live_output_arrays * self.output_itemsize
        )
        return float(raw) * float(self.safety_factor)

    @property
    def available_bytes(self) -> int:
        return max(0, int(self.budget_bytes) - int(self.baseline_bytes))

    @classmethod
    def from_environment(
        cls,
        *,
        prefix: str = "SMART_RASTER",
        default_budget_mib: int = DEFAULT_MEMORY_BUDGET_MIB,
        **kwargs,
    ) -> "MemoryExecutionContract":
        budget_mib = _positive_int_env(f"{prefix}_MEMORY_MIB", default_budget_mib)
        baseline_mib = _nonnegative_int_env(f"{prefix}_BASELINE_MIB", 0)
        return cls(
            budget_bytes=budget_mib * MIB,
            baseline_bytes=baseline_mib * MIB,
            **kwargs,
        )


@dataclass(frozen=True)
class WindowPlan:
    width: int
    height: int
    estimated_peak_bytes: int
    budget_bytes: int
    aligned_to_native_blocks: bool


@dataclass(frozen=True)
class WindowWithHalo:
    """Read an expanded window but write only its non-overlapping valid center."""

    read: Window
    write: Window
    valid_rows: slice
    valid_cols: slice


@dataclass(frozen=True)
class TempStorageContract:
    """Task-scoped disk budget and host free-space reserve."""

    budget_bytes: int
    reserve_free_bytes: int = 0

    @classmethod
    def from_environment(
        cls,
        *,
        prefix: str = "SMART_RASTER",
        memory_budget_mib: int | None = None,
    ) -> "TempStorageContract":
        memory_mib = int(
            memory_budget_mib
            if memory_budget_mib is not None
            else _positive_int_env(f"{prefix}_MEMORY_MIB", DEFAULT_MEMORY_BUDGET_MIB)
        )
        default_temp_mib = memory_mib * DEFAULT_TEMP_DISK_MULTIPLIER
        temp_mib = _positive_int_env(f"{prefix}_TEMP_MIB", default_temp_mib)
        reserve_mib = _nonnegative_int_env(f"{prefix}_TEMP_RESERVE_MIB", memory_mib)
        return cls(
            budget_bytes=temp_mib * MIB,
            reserve_free_bytes=reserve_mib * MIB,
        )


@dataclass(frozen=True)
class TempStorageAdmission:
    required_bytes: int
    budget_bytes: int
    free_bytes: int
    reserve_free_bytes: int
    root: Path
    aggregate_reserved_bytes: int = 0


@dataclass
class TempStorageReservation:
    """A cross-process lease for disk admitted before its files exist."""

    path: Path
    required_bytes: int
    root: Path

    def release(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def _pid_is_alive(pid: int) -> bool:
    """Best-effort process check used only to avoid unsafe stale cleanup."""

    if pid <= 0:
        return False
    try:
        import psutil
        return bool(psutil.pid_exists(pid))
    except Exception:
        try:
            os.kill(pid, 0)
        except (OSError, PermissionError):
            return False
        return True


def recover_stale_raster_workspaces(
    root: str | os.PathLike[str],
    *,
    prefix: str = "rice_raster_",
    ttl_seconds: int = DEFAULT_STALE_TEMP_TTL_SECONDS,
    now: float | None = None,
) -> int:
    """Remove only verified, orphaned task workspaces older than a TTL.

    A normal ``TemporaryDirectory`` cleanup covers success, Python exceptions,
    watchdog termination, and controlled timeouts.  Host crashes cannot run a
    finally block, so startup performs this conservative recovery pass.  It
    never follows links, never recurses outside ``root``, and ignores folders
    without this runtime's ownership marker.
    """

    parent = Path(root).expanduser().resolve()
    if not parent.is_dir():
        return 0
    ttl = max(1, int(ttl_seconds))
    current_time = time.time() if now is None else float(now)
    removed = 0
    for candidate in parent.glob(f"{prefix}*"):
        try:
            if not candidate.is_dir() or candidate.is_symlink() or candidate.parent.resolve() != parent:
                continue
            marker = parent / f".{candidate.name}.raster_workspace.json"
            if not marker.is_file():
                continue
            info = json.loads(marker.read_text(encoding="utf-8"))
            created_at = float(info.get("created_at", candidate.stat().st_mtime))
            pid = int(info.get("pid", 0))
            if current_time - created_at < ttl or _pid_is_alive(pid):
                continue
            shutil.rmtree(candidate)
            marker.unlink(missing_ok=True)
            removed += 1
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            # A permission error or a malformed third-party folder is not a
            # reason to delete it.  It remains visible to operations.
            continue
    return removed


@dataclass(frozen=True)
class ProcessWatchResult:
    returncode: int
    peak_rss_bytes: int
    over_budget: bool
    timed_out: bool
    stdout: str
    stderr: str
    cancelled: bool = False


def _positive_int_env(name: str, default: int) -> int:
    raw = str(os.environ.get(name, default)).strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(1, value)


def _nonnegative_int_env(name: str, default: int) -> int:
    raw = str(os.environ.get(name, default)).strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = int(default)
    return max(0, value)


def plan_window_shape(
    raster_width: int,
    raster_height: int,
    contract: MemoryExecutionContract,
    *,
    native_block_shape: tuple[int, int] | None = None,
) -> WindowPlan:
    """Return the largest near-square window that fits the declared live set.

    Native GeoTIFF block dimensions are used as alignment units when doing so is
    viable.  A low budget shrinks the window; a budget below the minimum viable
    window fails closed before raster allocation.
    """

    width = int(raster_width)
    height = int(raster_height)
    if width <= 0 or height <= 0:
        raise ValueError("raster dimensions must be positive")
    if contract.budget_bytes < MINIMUM_WORKING_SET_MIB * MIB:
        raise InsufficientMemoryBudget(
            f"INSUFFICIENT_MEMORY_BUDGET: budget={contract.budget_bytes} "
            f"minimum={MINIMUM_WORKING_SET_MIB * MIB}"
        )
    if contract.available_bytes <= 0 or contract.bytes_per_pixel <= 0:
        raise InsufficientMemoryBudget(
            "INSUFFICIENT_MEMORY_BUDGET: baseline leaves no raster working set"
        )

    max_extended_pixels = int(contract.available_bytes / contract.bytes_per_pixel)
    halo = max(0, int(contract.halo))
    edge = int(math.sqrt(max_extended_pixels)) - (2 * halo)
    edge = min(edge, width, height)
    minimum = max(1, int(contract.min_window_edge))
    if edge < minimum and min(width, height) > edge:
        raise InsufficientMemoryBudget(
            "INSUFFICIENT_MEMORY_BUDGET: no minimum viable raster window fits "
            f"budget={contract.budget_bytes} baseline={contract.baseline_bytes} "
            f"estimated_bytes_per_pixel={contract.bytes_per_pixel:.2f} halo={halo}"
        )

    plan_w = max(1, edge)
    plan_h = max(1, edge)
    aligned = False
    if native_block_shape:
        block_h, block_w = (max(1, int(x)) for x in native_block_shape)
        aligned_w = (plan_w // block_w) * block_w
        aligned_h = (plan_h // block_h) * block_h
        if aligned_w >= minimum or width < minimum:
            plan_w = min(width, max(1, aligned_w))
        if aligned_h >= minimum or height < minimum:
            plan_h = min(height, max(1, aligned_h))
        aligned = (plan_w % block_w == 0 or plan_w == width) and (
            plan_h % block_h == 0 or plan_h == height
        )

    extended_w = min(width, plan_w + 2 * halo)
    extended_h = min(height, plan_h + 2 * halo)
    estimated = int(math.ceil(extended_w * extended_h * contract.bytes_per_pixel))
    if estimated > contract.available_bytes:
        raise InsufficientMemoryBudget(
            "INSUFFICIENT_MEMORY_BUDGET: planned window exceeds available working set"
        )
    return WindowPlan(
        width=plan_w,
        height=plan_h,
        estimated_peak_bytes=estimated + contract.baseline_bytes,
        budget_bytes=contract.budget_bytes,
        aligned_to_native_blocks=aligned,
    )


def iter_windows(width: int, height: int, plan: WindowPlan) -> Iterator[Window]:
    """Cover a raster exactly once with non-overlapping write windows."""

    for row_off in range(0, int(height), int(plan.height)):
        win_h = min(int(plan.height), int(height) - row_off)
        for col_off in range(0, int(width), int(plan.width)):
            raise_if_cancelled("raster window")
            win_w = min(int(plan.width), int(width) - col_off)
            yield Window(col_off, row_off, win_w, win_h)


def with_halo(window: Window, *, width: int, height: int, halo: int) -> WindowWithHalo:
    """Expand a write window at raster edges and map back to its valid center."""

    h = max(0, int(halo))
    col0 = max(0, int(window.col_off) - h)
    row0 = max(0, int(window.row_off) - h)
    col1 = min(int(width), int(window.col_off + window.width) + h)
    row1 = min(int(height), int(window.row_off + window.height) + h)
    read = Window(col0, row0, col1 - col0, row1 - row0)
    valid_row0 = int(window.row_off) - row0
    valid_col0 = int(window.col_off) - col0
    return WindowWithHalo(
        read=read,
        write=window,
        valid_rows=slice(valid_row0, valid_row0 + int(window.height)),
        valid_cols=slice(valid_col0, valid_col0 + int(window.width)),
    )


class StreamingStatistics:
    """Exact finite-value count/min/max/mean/std accumulator.

    The sum and squared-deviation merge are evaluated in float64, matching the
    precision used by the existing repository summaries without retaining pixel
    arrays or Python lists.
    """

    def __init__(self) -> None:
        self.count = 0
        self.minimum = math.inf
        self.maximum = -math.inf
        self.mean = 0.0
        self.m2 = 0.0

    def update(self, values: np.ndarray, valid_mask: np.ndarray | None = None) -> None:
        arr = np.asarray(values)
        valid = np.isfinite(arr)
        if valid_mask is not None:
            valid &= np.asarray(valid_mask, dtype=bool)
        finite = arr[valid]
        if finite.size == 0:
            return
        chunk = np.asarray(finite, dtype=np.float64)
        chunk_count = int(chunk.size)
        chunk_mean = float(np.mean(chunk, dtype=np.float64))
        delta = chunk_mean - self.mean
        total = self.count + chunk_count
        self.m2 += float(np.sum((chunk - chunk_mean) ** 2, dtype=np.float64))
        self.m2 += delta * delta * self.count * chunk_count / total
        self.mean += delta * chunk_count / total
        self.count = total
        self.minimum = min(self.minimum, float(np.min(chunk)))
        self.maximum = max(self.maximum, float(np.max(chunk)))

    def as_dict(self) -> dict[str, float | int | None]:
        if self.count == 0:
            return {"count": 0, "min": None, "max": None, "mean": None, "std": None}
        return {
            "count": self.count,
            "min": self.minimum,
            "max": self.maximum,
            "mean": self.mean,
            "std": math.sqrt(self.m2 / self.count),
        }


class TemporaryRasterWorkspace:
    """Task-scoped temporary storage with deterministic success/failure cleanup."""

    def __init__(
        self,
        root: str | os.PathLike[str] | None = None,
        *,
        prefix: str = "rice_raster_",
        required_bytes: int = 0,
        temp_contract: TempStorageContract | None = None,
    ):
        self.root = Path(root).expanduser().resolve() if root else None
        self.prefix = prefix
        self.required_bytes = max(0, int(required_bytes))
        self.temp_contract = temp_contract
        self.path: Path | None = None
        self._marker_path: Path | None = None
        self._ctx: tempfile.TemporaryDirectory[str] | None = None
        self._reservation: TempStorageReservation | None = None

    def __enter__(self) -> "TemporaryRasterWorkspace":
        if self.root:
            self.root.mkdir(parents=True, exist_ok=True)
            recover_stale_raster_workspaces(
                self.root,
                prefix=self.prefix,
                ttl_seconds=_positive_int_env(
                    "SMART_RASTER_STALE_TEMP_TTL_SECONDS",
                    DEFAULT_STALE_TEMP_TTL_SECONDS,
                ),
            )
        if self.required_bytes > 0:
            self._reservation = reserve_temp_storage(
                self.root or Path(tempfile.gettempdir()),
                required_bytes=self.required_bytes,
                contract=self.temp_contract or TempStorageContract.from_environment(),
            )
        self._ctx = tempfile.TemporaryDirectory(
            prefix=self.prefix,
            dir=str(self.root) if self.root else None,
        )
        self.path = Path(self._ctx.name).resolve()
        # A sidecar marker makes restart recovery deliberately narrow without
        # polluting the task directory's data contract.  It never stores
        # request data, source paths, or secrets.
        self._marker_path = self.path.parent / f".{self.path.name}.raster_workspace.json"
        self._marker_path.write_text(
            json.dumps({"pid": os.getpid(), "created_at": time.time()}),
            encoding="utf-8",
        )
        return self

    def child(self, name: str) -> Path:
        if self.path is None:
            raise RuntimeError("temporary workspace has not been entered")
        if Path(name).name != name:
            raise ValueError("temporary child name must be a basename")
        return self.path / name

    def __exit__(self, exc_type, exc, traceback) -> None:
        # Exceptions retain frame locals through their traceback.  On Windows
        # that can keep memmap handles open and otherwise defeat deterministic
        # error cleanup, so close only mappings owned by this workspace.
        if self.path is not None:
            import gc

            workspace_prefix = os.path.normcase(str(self.path)) + os.sep
            for candidate in gc.get_objects():
                if not isinstance(candidate, np.memmap):
                    continue
                try:
                    filename = os.path.normcase(os.path.abspath(os.fspath(candidate.filename)))
                    if filename.startswith(workspace_prefix):
                        mmap_handle = getattr(candidate, "_mmap", None)
                        if mmap_handle is not None:
                            mmap_handle.close()
                except (AttributeError, OSError, TypeError, ValueError):
                    pass
            gc.collect()
        try:
            if self._ctx is not None:
                self._ctx.cleanup()
            if self._marker_path is not None:
                try:
                    self._marker_path.unlink(missing_ok=True)
                except OSError:
                    pass
        finally:
            if self._reservation is not None:
                self._reservation.release()
            self._reservation = None
            self.path = None
            self._marker_path = None
            self._ctx = None


def copy_bands_windowed(
    sources: Sequence,
    destination,
    *,
    destination_indexes: Sequence[int] | None = None,
    plan: WindowPlan,
    cast_dtype: str | np.dtype | None = None,
) -> None:
    """Copy aligned single-band datasets without full-band materialization."""

    if not sources:
        return
    indexes = tuple(destination_indexes or range(1, len(sources) + 1))
    if len(indexes) != len(sources):
        raise ValueError("destination index count must match source count")
    height = int(sources[0].height)
    width = int(sources[0].width)
    for source in sources:
        if int(source.width) != width or int(source.height) != height:
            raise ValueError("source rasters must be pixel-aligned before windowed copy")
    for window in iter_windows(width, height, plan):
        for source, dst_index in zip(sources, indexes):
            data = source.read(1, window=window)
            if cast_dtype is not None:
                data = data.astype(cast_dtype, copy=False)
            destination.write(data, int(dst_index), window=window)


def scan_raster(
    dataset,
    *,
    indexes: int | Sequence[int] = 1,
    plan: WindowPlan,
    transform: Callable[[np.ndarray], np.ndarray] | None = None,
    valid: Callable[[np.ndarray], np.ndarray] | None = None,
) -> StreamingStatistics:
    """Scan a raster in windows and return exact finite statistics."""

    stats = StreamingStatistics()
    for window in iter_windows(dataset.width, dataset.height, plan):
        values = dataset.read(indexes, window=window)
        if transform is not None:
            values = transform(values)
        mask = valid(values) if valid is not None else None
        stats.update(values, mask)
    return stats


def native_block_shape(dataset, band_index: int = 1) -> tuple[int, int] | None:
    try:
        block_h, block_w = dataset.block_shapes[int(band_index) - 1]
        return int(block_h), int(block_w)
    except Exception:
        return None


def plan_for_dataset(
    dataset,
    *,
    contract: MemoryExecutionContract,
    band_index: int = 1,
) -> WindowPlan:
    return plan_window_shape(
        int(dataset.width),
        int(dataset.height),
        contract,
        native_block_shape=native_block_shape(dataset, band_index),
    )


def write_array_windowed(destination, values: np.ndarray, *, band_index: int, plan: WindowPlan) -> None:
    """Write an existing array without asking GDAL for another full-band buffer."""

    array = np.asarray(values)
    if array.ndim != 2:
        raise ValueError("windowed writer expects a two-dimensional array")
    if array.shape != (int(destination.height), int(destination.width)):
        raise ValueError("array shape must match destination raster dimensions")
    for window in iter_windows(destination.width, destination.height, plan):
        rows = slice(int(window.row_off), int(window.row_off + window.height))
        cols = slice(int(window.col_off), int(window.col_off + window.width))
        destination.write(array[rows, cols], int(band_index), window=window)


def gdal_warp_memory_mib(contract: MemoryExecutionContract) -> int:
    """Allocate GDAL warp cache its declared share of the raster working set."""

    compute_bytes = max(
        0,
        int(contract.live_compute_arrays) * int(contract.compute_itemsize),
    )
    if compute_bytes <= 0 or contract.bytes_per_pixel <= 0:
        return 1
    share = compute_bytes / contract.bytes_per_pixel
    return max(1, int((contract.available_bytes * share) // MIB))


def estimate_temp_storage_bytes(
    width: int,
    height: int,
    *,
    layers: int,
    itemsize: int = 4,
    safety_factor: float = DEFAULT_SAFETY_FACTOR,
) -> int:
    """Estimate disk-backed intermediate bytes without allocating the layers."""

    if int(width) <= 0 or int(height) <= 0:
        raise ValueError("raster dimensions must be positive")
    if int(layers) < 0 or int(itemsize) <= 0 or float(safety_factor) < 1.0:
        raise ValueError("invalid temporary storage estimate inputs")
    return int(math.ceil(int(width) * int(height) * int(layers) * int(itemsize) * float(safety_factor)))


def legacy_randomstate_choice_indices(
    population_size: int,
    sample_size: int,
    *,
    workspace: str | os.PathLike[str],
    rng=None,
    initialize_chunk_size: int = 1_000_000,
) -> np.ndarray:
    """Reproduce legacy ``RandomState.choice(n, k, replace=False)`` on disk.

    NumPy's legacy ``RandomState`` implementation obtains this result from a
    Fisher-Yates permutation of ``arange(n)``.  Keeping that permutation in a
    memmap preserves both the selected indices *and* the caller-visible RNG
    state without retaining an O(n) integer array in RAM.  The returned array
    is bounded by ``sample_size``; callers remain responsible for admitting the
    ``8 * population_size`` temporary bytes before entering the workspace.

    ``rng`` may be ``numpy.random`` (the historical RGB global singleton) or a
    ``numpy.random.RandomState``.  ``Generator`` is intentionally rejected:
    its algorithm and state transitions are not legacy-compatible.
    """

    total = int(population_size)
    count = int(sample_size)
    if total < 0 or count < 0 or count > total:
        raise ValueError("sample_size must satisfy 0 <= sample_size <= population_size")
    if count == 0:
        return np.empty(0, dtype=np.int64)

    legacy_rng = np.random if rng is None else rng
    if isinstance(legacy_rng, np.random.Generator) or not hasattr(legacy_rng, "randint"):
        raise TypeError("rng must use the legacy numpy RandomState API")

    root = Path(workspace).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(prefix="legacy_choice_", suffix=".i64", dir=str(root))
    os.close(fd)
    path = Path(raw_path)
    permutation = None
    try:
        permutation = np.memmap(path, mode="w+", dtype=np.int64, shape=(total,))
        chunk_size = max(1, int(initialize_chunk_size))
        for start in range(0, total, chunk_size):
            stop = min(total, start + chunk_size)
            permutation[start:stop] = np.arange(start, stop, dtype=np.int64)

        # This loop intentionally performs all n-1 draws, even when k is small.
        # That is required to reproduce RandomState.choice's final RNG state.
        for upper in range(total - 1, 0, -1):
            selected = int(legacy_rng.randint(0, upper + 1))
            if selected != upper:
                value = int(permutation[selected])
                permutation[selected] = permutation[upper]
                permutation[upper] = value
        result = np.asarray(permutation[:count], dtype=np.int64).copy()
        return result
    finally:
        if permutation is not None:
            permutation.flush()
            mmap_handle = getattr(permutation, "_mmap", None)
            if mmap_handle is not None:
                mmap_handle.close()
            del permutation
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def generator_choice_indices_disk_backed(
    population_size: int,
    sample_size: int,
    *,
    workspace: str | os.PathLike[str],
    rng: np.random.Generator,
    initialize_chunk_size: int = 1_000_000,
) -> np.ndarray:
    """Reproduce ``Generator.choice(n, k, replace=False)`` with bounded RAM.

    NumPy's uniform sampler uses a tail Fisher-Yates shuffle when ``n > 10000``
    and ``k > n // 50`` (with the default ``shuffle=True``), otherwise it uses
    Floyd's algorithm whose storage is proportional to ``k``.  The former is
    the problematic M3M schedule: this implementation places its ``arange`` on
    disk and issues the same inclusive bounded integer draws.  The latter is
    already bounded by the caller's fixed sample cap and is delegated to NumPy
    so its hash-table and final-shuffle details remain version exact.
    """

    total = int(population_size)
    count = int(sample_size)
    if total < 0 or count < 0 or count > total:
        raise ValueError("sample_size must satisfy 0 <= sample_size <= population_size")
    if not isinstance(rng, np.random.Generator):
        raise TypeError("rng must be a numpy.random.Generator")
    if count == 0:
        return np.empty(0, dtype=np.int64)
    if not (total > 10_000 and count > total // 50):
        return np.asarray(rng.choice(total, size=count, replace=False), dtype=np.int64)

    root = Path(workspace).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(prefix="generator_choice_", suffix=".i64", dir=str(root))
    os.close(fd)
    path = Path(raw_path)
    permutation = None
    try:
        permutation = np.memmap(path, mode="w+", dtype=np.int64, shape=(total,))
        chunk_size = max(1, int(initialize_chunk_size))
        for start in range(0, total, chunk_size):
            stop = min(total, start + chunk_size)
            permutation[start:stop] = np.arange(start, stop, dtype=np.int64)

        first = max(total - count, 1)
        for upper in range(total - 1, first - 1, -1):
            selected = int(rng.integers(0, upper, endpoint=True, dtype=np.uint64))
            if selected != upper:
                value = int(permutation[selected])
                permutation[selected] = permutation[upper]
                permutation[upper] = value
        return np.asarray(permutation[total - count :], dtype=np.int64).copy()
    finally:
        if permutation is not None:
            permutation.flush()
            mmap_handle = getattr(permutation, "_mmap", None)
            if mmap_handle is not None:
                mmap_handle.close()
            del permutation
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _close_memmap(array: np.memmap | None) -> None:
    if array is None:
        return
    array.flush()
    mmap_handle = getattr(array, "_mmap", None)
    if mmap_handle is not None:
        mmap_handle.close()


def _raw_run_length(path: Path, dtype: np.dtype) -> int:
    size = path.stat().st_size
    if size % dtype.itemsize:
        raise RuntimeError(f"corrupt external-sort run: {path}")
    return size // dtype.itemsize


def _merge_sorted_runs(
    input_paths: Sequence[Path],
    output_path: Path,
    *,
    dtype: np.dtype,
    output_items: int,
) -> None:
    """Merge a fixed number of raw sorted runs with O(fan-in) RAM."""

    runs: list[np.memmap] = []
    output = None
    try:
        runs = [
            np.memmap(path, mode="r", dtype=dtype, shape=(_raw_run_length(path, dtype),))
            for path in input_paths
        ]
        output = np.memmap(output_path, mode="w+", dtype=dtype, shape=(int(output_items),))
        positions = [0] * len(runs)
        heap: list[tuple[object, int]] = []
        for run_index, run in enumerate(runs):
            if run.size:
                heapq.heappush(heap, (run[0].item(), run_index))
        write_index = 0
        while heap:
            value, run_index = heapq.heappop(heap)
            output[write_index] = value
            write_index += 1
            positions[run_index] += 1
            if positions[run_index] < runs[run_index].size:
                heapq.heappush(
                    heap,
                    (runs[run_index][positions[run_index]].item(), run_index),
                )
        if write_index != int(output_items):
            raise RuntimeError("external-sort merge item count mismatch")
    finally:
        _close_memmap(output)
        for run in runs:
            _close_memmap(run)


def exact_quantiles_disk_backed(
    values: np.ndarray,
    quantiles: Sequence[float] | np.ndarray,
    *,
    workspace: str | os.PathLike[str],
    valid_mask: np.ndarray | None = None,
    chunk_items: int = 1_000_000,
    merge_fan_in: int = 16,
) -> np.ndarray:
    """Compute NumPy ``method='linear'`` quantiles by an external merge sort.

    Finite values are compacted in C order into a disk-backed store.  Sorted
    runs and every merge pass are also disk-backed; only one bounded sort chunk
    plus a fixed fan-in heap can reside in RAM.  This deliberately avoids
    approximate/sample quantiles and avoids relying on undocumented memmap
    partition allocation behavior.
    """

    source = np.asarray(values)
    if source.dtype.kind not in "fiu":
        raise TypeError("exact disk-backed quantiles require a numeric dtype")
    q = np.asarray(quantiles, dtype=np.float64)
    if q.ndim > 1 or np.any(~np.isfinite(q)) or np.any((q < 0.0) | (q > 1.0)):
        raise ValueError("quantiles must be finite values in [0, 1]")
    flat = source.reshape(-1)
    mask_flat = None if valid_mask is None else np.asarray(valid_mask, dtype=bool).reshape(-1)
    if mask_flat is not None and mask_flat.size != flat.size:
        raise ValueError("valid_mask shape must match values")

    root = Path(workspace).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    dtype = source.dtype
    capacity = int(flat.size)
    compact_path = root / "quantile_values.raw"
    compact = None
    valid_count = 0
    chunk = max(1, int(chunk_items))
    try:
        compact = np.memmap(compact_path, mode="w+", dtype=dtype, shape=(capacity,))
        for start in range(0, capacity, chunk):
            stop = min(capacity, start + chunk)
            block = np.asarray(flat[start:stop])
            keep = np.isfinite(block)
            if mask_flat is not None:
                keep &= mask_flat[start:stop]
            selected = block[keep]
            if selected.size:
                compact[valid_count : valid_count + selected.size] = selected
                valid_count += int(selected.size)
        compact.flush()
    finally:
        _close_memmap(compact)

    if valid_count == 0:
        try:
            compact_path.unlink()
        except FileNotFoundError:
            pass
        raise ValueError("quantile input has no finite valid values")

    run_count = int(math.ceil(valid_count / chunk))
    compact = np.memmap(compact_path, mode="r", dtype=dtype, shape=(capacity,))
    try:
        for run_index in range(run_count):
            start = run_index * chunk
            stop = min(valid_count, start + chunk)
            run_values = np.array(compact[start:stop], dtype=dtype, copy=True)
            run_values.sort(kind="quicksort")
            run_path = root / f"quantile_p0_r{run_index}.raw"
            run = np.memmap(run_path, mode="w+", dtype=dtype, shape=(run_values.size,))
            try:
                run[:] = run_values
            finally:
                _close_memmap(run)
    finally:
        _close_memmap(compact)
        compact_path.unlink()

    pass_index = 0
    fan_in = max(2, int(merge_fan_in))
    while run_count > 1:
        next_count = int(math.ceil(run_count / fan_in))
        for output_index in range(next_count):
            first = output_index * fan_in
            last = min(run_count, first + fan_in)
            inputs = [root / f"quantile_p{pass_index}_r{i}.raw" for i in range(first, last)]
            output_path = root / f"quantile_p{pass_index + 1}_r{output_index}.raw"
            output_items = sum(_raw_run_length(path, dtype) for path in inputs)
            _merge_sorted_runs(inputs, output_path, dtype=dtype, output_items=output_items)
            for path in inputs:
                path.unlink()
        run_count = next_count
        pass_index += 1

    final_path = root / f"quantile_p{pass_index}_r0.raw"
    sorted_values = np.memmap(final_path, mode="r", dtype=dtype, shape=(valid_count,))
    try:
        virtual = q * np.float64(valid_count - 1)
        previous = np.floor(virtual).astype(np.intp)
        following = np.minimum(previous + 1, valid_count - 1).astype(np.intp)
        gamma = virtual - previous
        a = np.asarray(sorted_values[previous])
        b = np.asarray(sorted_values[following])
        difference = b - a
        result = np.add(a, difference * gamma)
        result = np.subtract(
            b,
            difference * (1.0 - gamma),
            out=result,
            where=gamma >= 0.5,
            casting="unsafe",
            dtype=result.dtype,
        )
        return np.asarray(result)
    finally:
        _close_memmap(sorted_values)
        final_path.unlink()


def resize_array_disk_backed(
    source: np.ndarray,
    destination: np.ndarray,
    *,
    order: int,
    tile_shape: tuple[int, int] = (512, 512),
    mode: str = "reflect",
    clip: bool = True,
) -> None:
    """Reproduce 2-D ``skimage.transform.resize`` in bounded output tiles.

    This is the exact coordinate convention used by scikit-image 0.26 for the
    M3M legacy schedule: SciPy grid mode maps an output center ``j`` to
    ``(j + .5) * input/output - .5`` and skimage ``reflect`` maps to SciPy
    ``mirror``.  Orders 0 and 1 require no spline prefilter.
    """

    from scipy import ndimage as ndi

    src = np.asarray(source)
    dst = np.asarray(destination)
    if src.ndim != 2 or dst.ndim != 2:
        raise ValueError("disk-backed resize expects two-dimensional arrays")
    if int(order) not in (0, 1):
        raise ValueError("bounded legacy resize only supports order 0 or 1")
    if mode != "reflect":
        raise ValueError("bounded legacy resize currently freezes mode='reflect'")
    in_h, in_w = (int(value) for value in src.shape)
    out_h, out_w = (int(value) for value in dst.shape)
    tile_h, tile_w = (max(1, int(value)) for value in tile_shape)
    row_scale = np.float64(in_h) / np.float64(out_h)
    col_scale = np.float64(in_w) / np.float64(out_w)

    minimum = maximum = None
    if clip:
        minimum = np.nanmin(src) if np.isnan(np.min(src)) else np.min(src)
        maximum = np.nanmax(src) if np.isnan(np.min(src)) else np.max(src)

    for row0 in range(0, out_h, tile_h):
        row1 = min(out_h, row0 + tile_h)
        rows = (np.arange(row0, row1, dtype=np.float64) + 0.5) * row_scale - 0.5
        for col0 in range(0, out_w, tile_w):
            col1 = min(out_w, col0 + tile_w)
            cols = (np.arange(col0, col1, dtype=np.float64) + 0.5) * col_scale - 0.5
            coordinates = np.meshgrid(rows, cols, indexing="ij")
            block = ndi.map_coordinates(
                src,
                coordinates,
                order=int(order),
                mode="mirror",
                cval=0.0,
                prefilter=False,
            )
            if clip:
                np.clip(block, minimum, maximum, out=block)
            dst[row0:row1, col0:col1] = block
    if isinstance(destination, np.memmap):
        destination.flush()


def gaussian_filter_array_disk_backed(
    source: np.ndarray,
    destination: np.ndarray,
    *,
    sigma: float,
    tile_shape: tuple[int, int] = (512, 512),
    truncate: float = 4.0,
    mode: str = "reflect",
) -> None:
    """Apply the legacy finite Gaussian kernel using exact global halos."""

    from scipy import ndimage as ndi

    src = np.asarray(source)
    dst = np.asarray(destination)
    if src.ndim != 2 or dst.shape != src.shape:
        raise ValueError("source and destination must be aligned 2-D arrays")
    if mode != "reflect":
        raise ValueError("bounded Gaussian currently freezes mode='reflect'")
    radius = int(float(truncate) * float(sigma) + 0.5)
    height, width = src.shape
    tile_h, tile_w = (max(1, int(value)) for value in tile_shape)
    for row0 in range(0, height, tile_h):
        row1 = min(height, row0 + tile_h)
        read_row0 = max(0, row0 - radius)
        read_row1 = min(height, row1 + radius)
        for col0 in range(0, width, tile_w):
            col1 = min(width, col0 + tile_w)
            read_col0 = max(0, col0 - radius)
            read_col1 = min(width, col1 + radius)
            block = np.asarray(src[read_row0:read_row1, read_col0:read_col1])
            filtered = ndi.gaussian_filter(
                block,
                sigma=float(sigma),
                mode="reflect",
                truncate=float(truncate),
            )
            dst[row0:row1, col0:col1] = filtered[
                row0 - read_row0 : row1 - read_row0,
                col0 - read_col0 : col1 - read_col0,
            ]
    if isinstance(destination, np.memmap):
        destination.flush()


def normalized_gaussian_filter_array_disk_backed(
    data: np.ndarray,
    mask: np.ndarray,
    destination: np.ndarray,
    *,
    sigma: float,
    tile_shape: tuple[int, int] = (512, 512),
    truncate: float = 4.0,
) -> None:
    """Exact tiled normalized convolution with NaN outside the source mask."""

    from scipy import ndimage as ndi

    src = np.asarray(data)
    valid = np.asarray(mask, dtype=bool)
    dst = np.asarray(destination)
    if src.ndim != 2 or valid.shape != src.shape or dst.shape != src.shape:
        raise ValueError("data, mask, and destination must be aligned 2-D arrays")
    radius = int(float(truncate) * float(sigma) + 0.5)
    height, width = src.shape
    tile_h, tile_w = (max(1, int(value)) for value in tile_shape)
    for row0 in range(0, height, tile_h):
        row1 = min(height, row0 + tile_h)
        read_row0 = max(0, row0 - radius)
        read_row1 = min(height, row1 + radius)
        for col0 in range(0, width, tile_w):
            col1 = min(width, col0 + tile_w)
            read_col0 = max(0, col0 - radius)
            read_col1 = min(width, col1 + radius)
            block_mask = valid[read_row0:read_row1, read_col0:read_col1]
            block_data = np.asarray(src[read_row0:read_row1, read_col0:read_col1])
            weights = block_mask.astype(np.float32, copy=False)
            filled = np.where(block_mask & np.isfinite(block_data), block_data, 0.0).astype(
                np.float32,
                copy=False,
            )
            filtered_data = ndi.gaussian_filter(
                filled,
                sigma=float(sigma),
                mode="reflect",
                truncate=float(truncate),
            )
            filtered_weights = ndi.gaussian_filter(
                weights,
                sigma=float(sigma),
                mode="reflect",
                truncate=float(truncate),
            )
            safe_weights = np.where(filtered_weights > 1e-6, filtered_weights, 1.0)
            filtered = (filtered_data / safe_weights).astype(np.float32, copy=False)
            center_rows = slice(row0 - read_row0, row1 - read_row0)
            center_cols = slice(col0 - read_col0, col1 - read_col0)
            center_mask = block_mask[center_rows, center_cols]
            dst[row0:row1, col0:col1] = np.where(
                center_mask,
                filtered[center_rows, center_cols],
                np.nan,
            ).astype(np.float32, copy=False)
    if isinstance(destination, np.memmap):
        destination.flush()


def median_filter_array_disk_backed(
    source: np.ndarray,
    destination: np.ndarray,
    *,
    size: int = 7,
    tile_shape: tuple[int, int] = (512, 512),
) -> None:
    """Apply the legacy RGB median filter with a fixed-size tile live set."""

    src = np.asarray(source)
    dst = np.asarray(destination)
    if src.ndim != 2 or dst.shape != src.shape:
        raise ValueError("source and destination must be aligned 2-D arrays")
    kernel = int(size)
    if kernel <= 0:
        raise ValueError("size must be positive")
    if kernel % 2 == 0:
        kernel += 1
    radius = kernel // 2
    tile_h, tile_w = (max(1, int(value)) for value in tile_shape)
    try:
        import cv2  # type: ignore[import-not-found]
    except Exception:  # pragma: no cover
        cv2 = None

    height, width = src.shape
    for row0 in range(0, height, tile_h):
        row1 = min(height, row0 + tile_h)
        read_row0 = max(0, row0 - radius)
        read_row1 = min(height, row1 + radius)
        for col0 in range(0, width, tile_w):
            col1 = min(width, col0 + tile_w)
            read_col0 = max(0, col0 - radius)
            read_col1 = min(width, col1 + radius)
            block = np.asarray(
                src[read_row0:read_row1, read_col0:read_col1], dtype=np.float32
            )
            if cv2 is not None:
                try:
                    filtered = cv2.medianBlur(block, kernel)
                except Exception:
                    from scipy.ndimage import median_filter

                    filtered = median_filter(block, size=kernel)
            else:
                from scipy.ndimage import median_filter

                filtered = median_filter(block, size=kernel)
            center_rows = slice(row0 - read_row0, row1 - read_row0)
            center_cols = slice(col0 - read_col0, col1 - read_col0)
            dst[row0:row1, col0:col1] = filtered[center_rows, center_cols]
    if isinstance(destination, np.memmap):
        destination.flush()


def crop_raster_to_disk_backed_arrays(
    dataset,
    geometries: Sequence[Mapping],
    indexes: Sequence[int],
    *,
    workspace: str | os.PathLike[str],
    output_dtype: str | np.dtype = np.float32,
    tile_shape: tuple[int, int] = (512, 512),
) -> tuple[list[np.memmap], object, Window]:
    """Crop/mask selected bands into task-scoped memmaps without full reads.

    Window rounding and per-pixel inclusion use Rasterio's own
    ``geometry_window``/``geometry_mask`` machinery, matching
    ``rasterio.mask.mask(..., crop=True, filled=False)``.  Dataset masks and
    nodata are applied by ``read(masked=True)`` before geometry masking.
    """

    from rasterio.features import geometry_mask, geometry_window
    from rasterio.windows import transform as window_transform

    if not geometries:
        raise ValueError("at least one crop geometry is required")
    selected = tuple(int(index) for index in indexes)
    if not selected:
        raise ValueError("at least one band index is required")
    # ``rasterio.mask.raster_geometry_mask`` delegates crop-window rounding to
    # this function before it allocates the full geometry mask.  Calling it
    # directly preserves that window while keeping masking tile-local.
    crop_window = geometry_window(dataset, list(geometries))
    out_transform = window_transform(crop_window, dataset.transform)
    height = int(crop_window.height)
    width = int(crop_window.width)
    if height <= 0 or width <= 0:
        raise ValueError("crop geometry does not intersect the raster")

    root = Path(workspace).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    dtype = np.dtype(output_dtype)
    outputs = [
        np.memmap(
            root / f"crop_band_{band_index}_{position}.{dtype.name}.raw",
            mode="w+",
            dtype=dtype,
            shape=(height, width),
        )
        for position, band_index in enumerate(selected)
    ]
    tile_h, tile_w = (max(1, int(value)) for value in tile_shape)
    plan = WindowPlan(
        width=min(width, tile_w),
        height=min(height, tile_h),
        estimated_peak_bytes=0,
        budget_bytes=0,
        aligned_to_native_blocks=False,
    )
    for output_window in iter_windows(width, height, plan):
        source_window = Window(
            int(crop_window.col_off) + int(output_window.col_off),
            int(crop_window.row_off) + int(output_window.row_off),
            int(output_window.width),
            int(output_window.height),
        )
        block = dataset.read(
            selected,
            window=source_window,
            out_dtype=dtype,
            masked=True,
        )
        block_mask = np.ma.getmaskarray(block)
        outside = geometry_mask(
            list(geometries),
            out_shape=(int(output_window.height), int(output_window.width)),
            transform=window_transform(source_window, dataset.transform),
            invert=False,
        )
        rows = slice(int(output_window.row_off), int(output_window.row_off + output_window.height))
        cols = slice(int(output_window.col_off), int(output_window.col_off + output_window.width))
        for position, output in enumerate(outputs):
            values = np.asarray(block.data[position], dtype=dtype)
            invalid = np.asarray(block_mask[position], dtype=bool) | outside
            output[rows, cols] = np.where(invalid, np.nan, values).astype(dtype, copy=False)
    for output in outputs:
        output.flush()
    return outputs, out_transform, crop_window


def _temp_storage_message(
    reason: str,
    *,
    required: int,
    contract: TempStorageContract,
    free: int,
    aggregate_reserved: int,
) -> str:
    effective_available = max(0, int(free) - int(contract.reserve_free_bytes) - int(aggregate_reserved))
    text = (
        f"required={required} budget={contract.budget_bytes} free={free} "
        f"reserve={contract.reserve_free_bytes} aggregate_reserved={aggregate_reserved} "
        f"effective_available={effective_available} suggested_minimum_budget={required}"
    )
    if reason == "TEMP_TASK_BUDGET_TOO_LOW":
        return "INSUFFICIENT_TEMP_STORAGE[TEMP_TASK_BUDGET_TOO_LOW]: required bytes exceed configured task budget " + text
    return "INSUFFICIENT_TEMP_STORAGE[HOST_TEMP_STORAGE_INSUFFICIENT]: host free space minus reserve is insufficient " + text


def _temp_storage_probe(root: Path):
    probe = root
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe)


def _reservation_bytes(reservation_dir: Path, *, malformed_bytes: int) -> int:
    total = 0
    for candidate in reservation_dir.glob("*.json"):
        try:
            if candidate.is_symlink() or not candidate.is_file():
                continue
            total += max(0, int(json.loads(candidate.read_text(encoding="utf-8")).get("required_bytes", 0)))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            # A malformed lease is never discarded during admission. Count it
            # as a full task cap until a human investigates or TTL recovery
            # can prove its owner is gone.
            total += max(0, int(malformed_bytes))
    return total


def _recover_stale_reservations(reservation_dir: Path, *, ttl_seconds: int) -> int:
    now = time.time()
    removed = 0
    for candidate in reservation_dir.glob("*.json"):
        try:
            if candidate.is_symlink() or not candidate.is_file():
                continue
            data = json.loads(candidate.read_text(encoding="utf-8"))
            created_at = float(data.get("created_at", candidate.stat().st_mtime))
            pid = int(data.get("pid", 0))
            if now - created_at >= max(1, int(ttl_seconds)) and not _pid_is_alive(pid):
                candidate.unlink()
                removed += 1
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
    return removed


@contextmanager
def _reservation_lock(root: Path, *, timeout_seconds: float = 10.0):
    """A portable mkdir lock; scope is one temp root/filesystem."""

    lock_path = root / _RESERVATION_LOCK_DIR
    deadline = time.monotonic() + max(0.1, float(timeout_seconds))
    while True:
        try:
            lock_path.mkdir()
            break
        except FileExistsError:
            try:
                if time.time() - lock_path.stat().st_mtime > max(30.0, float(timeout_seconds) * 3):
                    lock_path.rmdir()
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise InsufficientTempStorage(
                    "INSUFFICIENT_TEMP_STORAGE[HOST_TEMP_STORAGE_INSUFFICIENT]: "
                    "temporary-storage admission lock timed out"
                )
            time.sleep(0.025)
    try:
        yield
    finally:
        try:
            lock_path.rmdir()
        except OSError:
            pass


def reserve_temp_storage(
    root: str | os.PathLike[str],
    *,
    required_bytes: int,
    contract: TempStorageContract,
) -> TempStorageReservation:
    """Atomically admit a task against both host free space and live leases.

    Free-space checks alone race: two workers can both observe the same free
    bytes before either creates its memmaps.  The lease is deliberately stored
    below the configured temp root so separate worker processes and replicas
    sharing that volume enforce one aggregate gate.  It is released on normal
    cleanup and recovered only after owner death plus TTL.
    """

    target = Path(root).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    required = max(0, int(required_bytes))
    reservations = target / _RESERVATION_DIR
    reservations.mkdir(exist_ok=True)
    ttl = _positive_int_env("SMART_RASTER_STALE_TEMP_TTL_SECONDS", DEFAULT_STALE_TEMP_TTL_SECONDS)
    with _reservation_lock(target):
        _recover_stale_reservations(reservations, ttl_seconds=ttl)
        usage = _temp_storage_probe(target)
        aggregate = _reservation_bytes(
            reservations, malformed_bytes=int(contract.budget_bytes)
        )
        if required > int(contract.budget_bytes):
            raise InsufficientTempStorage(_temp_storage_message(
                "TEMP_TASK_BUDGET_TOO_LOW", required=required, contract=contract,
                free=int(usage.free), aggregate_reserved=aggregate,
            ))
        if required + aggregate > max(0, int(usage.free) - int(contract.reserve_free_bytes)):
            raise InsufficientTempStorage(_temp_storage_message(
                "HOST_TEMP_STORAGE_INSUFFICIENT", required=required, contract=contract,
                free=int(usage.free), aggregate_reserved=aggregate,
            ))
        lease = reservations / f"{os.getpid()}-{uuid.uuid4().hex}.json"
        lease.write_text(
            json.dumps(
                {"pid": os.getpid(), "created_at": time.time(), "required_bytes": required, "version": 1},
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
    return TempStorageReservation(path=lease, required_bytes=required, root=target)


def ensure_temp_storage(
    root: str | os.PathLike[str],
    *,
    required_bytes: int,
    contract: TempStorageContract,
) -> TempStorageAdmission:
    """Fail closed when either configured budget or host free space is insufficient."""

    target = Path(root).expanduser().resolve()
    probe = target
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    required = max(0, int(required_bytes))
    free_after_reserve = max(0, int(usage.free) - int(contract.reserve_free_bytes))
    if required > int(contract.budget_bytes):
        raise InsufficientTempStorage(_temp_storage_message(
            "TEMP_TASK_BUDGET_TOO_LOW", required=required, contract=contract,
            free=int(usage.free), aggregate_reserved=0,
        ))
    if required > free_after_reserve:
        raise InsufficientTempStorage(_temp_storage_message(
            "HOST_TEMP_STORAGE_INSUFFICIENT", required=required, contract=contract,
            free=int(usage.free), aggregate_reserved=0,
        ))
    return TempStorageAdmission(
        required_bytes=required,
        budget_bytes=int(contract.budget_bytes),
        free_bytes=int(usage.free),
        reserve_free_bytes=int(contract.reserve_free_bytes),
        root=target,
    )


def _process_tree_rss(process) -> int:
    try:
        import psutil
    except ImportError as exc:  # pragma: no cover - deployment dependency gate
        raise RuntimeError("psutil is required for process RSS supervision") from exc
    total = 0
    processes = [process]
    try:
        processes.extend(process.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    for item in processes:
        try:
            total += int(item.memory_info().rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return total


def _terminate_process_tree(process, *, grace_seconds: float) -> None:
    import psutil

    try:
        descendants = process.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        descendants = []
    for item in reversed(descendants):
        try:
            item.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    try:
        process.terminate()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    _, alive = psutil.wait_procs([*descendants, process], timeout=max(0.0, float(grace_seconds)))
    for item in alive:
        try:
            item.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass


def _supervised_returncode(returncode: int | None, *, policy_failed: bool) -> int:
    """Keep a detected watchdog policy breach from racing into success."""

    resolved = int(returncode if returncode is not None else -1)
    return -1 if policy_failed and resolved == 0 else resolved


def _callable_child_entry(target, args: tuple, kwargs: dict, error_path: str) -> None:
    """Spawn-safe entrypoint used by ``run_callable_with_memory_watchdog``."""

    try:
        target(*args, **kwargs)
    except BaseException:
        try:
            Path(error_path).write_text(traceback.format_exc(), encoding="utf-8")
        finally:
            raise


def run_callable_with_memory_watchdog(
    target: Callable,
    *,
    args: Sequence | None = None,
    kwargs: Mapping | None = None,
    memory_limit_bytes: int,
    workspace: str | os.PathLike[str],
    timeout_seconds: float | None = None,
    poll_interval_seconds: float = 0.05,
    terminate_grace_seconds: float = 2.0,
    cancel_check: Callable[[], bool] | None = None,
) -> ProcessWatchResult:
    """Run a pickle-safe Python callable in a recoverable supervised child.

    This is the production-runner counterpart of command supervision.  The
    parent remains alive after a budget breach, while traceback transfer uses a
    task-scoped file rather than an unbounded multiprocessing pipe.
    """

    try:
        import psutil
    except ImportError as exc:  # pragma: no cover - deployment dependency gate
        raise RuntimeError("psutil is required for process RSS supervision") from exc
    limit = int(memory_limit_bytes)
    if limit < MINIMUM_WORKING_SET_MIB * MIB:
        raise InsufficientMemoryBudget(
            f"INSUFFICIENT_MEMORY_BUDGET: watchdog limit={limit} "
            f"minimum={MINIMUM_WORKING_SET_MIB * MIB}"
        )

    root = Path(workspace).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    error_path = root / "child_error.txt"
    context = multiprocessing.get_context("spawn")
    child = context.Process(
        target=_callable_child_entry,
        args=(target, tuple(args or ()), dict(kwargs or {}), str(error_path)),
    )
    child.start()
    monitored = psutil.Process(child.pid)
    peak = 0
    over_budget = False
    timed_out = False
    cancelled = False
    started = time.monotonic()
    while child.is_alive():
        peak = max(peak, _process_tree_rss(monitored))
        if cancel_check is not None and bool(cancel_check()):
            cancelled = True
            _terminate_process_tree(monitored, grace_seconds=terminate_grace_seconds)
            break
        if peak > limit:
            over_budget = True
            _terminate_process_tree(monitored, grace_seconds=terminate_grace_seconds)
            break
        if timeout_seconds is not None and time.monotonic() - started > float(timeout_seconds):
            timed_out = True
            _terminate_process_tree(monitored, grace_seconds=terminate_grace_seconds)
            break
        time.sleep(max(0.005, float(poll_interval_seconds)))
    child.join(timeout=max(1.0, float(terminate_grace_seconds) + 1.0))
    stderr = error_path.read_text(encoding="utf-8") if error_path.is_file() else ""
    return ProcessWatchResult(
        returncode=_supervised_returncode(
            child.exitcode,
            policy_failed=over_budget or timed_out or cancelled,
        ),
        peak_rss_bytes=int(peak),
        over_budget=bool(over_budget),
        timed_out=bool(timed_out),
        stdout="",
        stderr=stderr,
        cancelled=cancelled,
    )


def run_command_with_memory_watchdog(
    command: Sequence[str],
    *,
    memory_limit_bytes: int,
    cwd: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float = 0.05,
    terminate_grace_seconds: float = 2.0,
) -> ProcessWatchResult:
    """Run one recoverable child and terminate its process tree above the RSS budget."""

    try:
        import psutil
    except ImportError as exc:  # pragma: no cover - deployment dependency gate
        raise RuntimeError("psutil is required for process RSS supervision") from exc
    limit = int(memory_limit_bytes)
    if limit < MINIMUM_WORKING_SET_MIB * MIB:
        raise InsufficientMemoryBudget(
            f"INSUFFICIENT_MEMORY_BUDGET: watchdog limit={limit} "
            f"minimum={MINIMUM_WORKING_SET_MIB * MIB}"
        )
    # File-backed capture prevents a verbose child from filling an OS pipe and
    # deadlocking below the RSS limit while the supervisor is polling it.
    with tempfile.TemporaryFile(mode="w+b") as stdout_file, tempfile.TemporaryFile(mode="w+b") as stderr_file:
        child = subprocess.Popen(
            [str(value) for value in command],
            cwd=str(Path(cwd).resolve()) if cwd is not None else None,
            env=dict(env) if env is not None else None,
            stdout=stdout_file,
            stderr=stderr_file,
        )
        monitored = psutil.Process(child.pid)
        peak = 0
        over_budget = False
        timed_out = False
        started = time.monotonic()
        while child.poll() is None:
            peak = max(peak, _process_tree_rss(monitored))
            if peak > limit:
                over_budget = True
                _terminate_process_tree(monitored, grace_seconds=terminate_grace_seconds)
                break
            if timeout_seconds is not None and time.monotonic() - started > float(timeout_seconds):
                timed_out = True
                _terminate_process_tree(monitored, grace_seconds=terminate_grace_seconds)
                break
            time.sleep(max(0.005, float(poll_interval_seconds)))
        child.wait(timeout=max(1.0, float(terminate_grace_seconds) + 1.0))
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read().decode("utf-8", errors="replace")
        stderr = stderr_file.read().decode("utf-8", errors="replace")
    return ProcessWatchResult(
        returncode=_supervised_returncode(
            child.returncode,
            policy_failed=over_budget or timed_out,
        ),
        peak_rss_bytes=int(peak),
        over_budget=bool(over_budget),
        timed_out=bool(timed_out),
        stdout=stdout,
        stderr=stderr,
    )


def heavy_concurrency(prefix: str = "SMART_HEAVY", default: int = 1) -> int:
    """Resolve the per-service heavy task limit; default is deliberately one."""

    return _positive_int_env(f"{prefix}_CONCURRENCY", default)
