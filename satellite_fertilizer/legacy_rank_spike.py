"""Bounded reproduction spike for NumPy 2.4.6 float32 indirect quicksort.

This module is deliberately not imported by the production prescription path.
It implements the scalar ``aquicksort_`` control flow from NumPy's 2.4.6
``numpy/_core/src/npysort/quicksort.cpp`` over disk-backed values and indices.
The installed Windows x86-64 build dispatches float32 argsort to x86-simd-sort,
so exact comparison with ``np.argsort`` is the integration gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np


SMALL_QUICKSORT = 15
SOURCE_URL = (
    "https://raw.githubusercontent.com/numpy/numpy/v2.4.6/"
    "numpy/_core/src/npysort/quicksort.cpp"
)
SIMD_DISPATCH_SOURCE_URL = (
    "https://raw.githubusercontent.com/numpy/numpy/v2.4.6/"
    "numpy/_core/src/npysort/x86_simd_argsort.dispatch.cpp"
)


@dataclass(frozen=True)
class FixtureComparison:
    name: str
    exact: bool
    size: int
    expected_prefix: tuple[int, ...]
    actual_prefix: tuple[int, ...]


def _float32_less(left: np.float32, right: np.float32) -> bool:
    """NumPy numeric sort ordering: finite values first and NaNs last."""
    left_nan = bool(np.isnan(left))
    right_nan = bool(np.isnan(right))
    if left_nan:
        return False
    if right_nan:
        return True
    return bool(left < right)


def _initialise_indices(indices: np.memmap, chunk_size: int = 65_536) -> None:
    for start in range(0, indices.size, chunk_size):
        stop = min(indices.size, start + chunk_size)
        indices[start:stop] = np.arange(start, stop, dtype=np.int64)


def scalar_aquicksort_disk_backed(
    values: np.memmap,
    index_path: str | Path,
) -> np.memmap:
    """Run the NumPy 2.4.6 scalar aquicksort schedule on a memmap index.

    RAM is limited to scalar pivots and an O(log N) partition stack.  Values
    remain in their source memmap and the full permutation remains in the
    returned int64 memmap.
    """
    if not isinstance(values, np.memmap):
        raise TypeError("values must be a disk-backed np.memmap")
    if values.dtype != np.dtype(np.float32) or values.ndim != 1:
        raise TypeError("values must be a one-dimensional float32 memmap")

    index_path = Path(index_path)
    indices = np.memmap(index_path, mode="w+", dtype=np.int64, shape=(values.size,))
    _initialise_indices(indices)
    if values.size < 2:
        indices.flush()
        return indices

    # Each tuple is (inclusive left, inclusive right, introsort depth).
    stack: list[tuple[int, int, int]] = []
    left = 0
    right = values.size - 1
    depth = (values.size.bit_length() - 1) * 2

    while True:
        # None of the bounded compatibility fixtures exhausts introsort depth.
        # A depth failure is explicit: silently substituting a different heap
        # schedule would invalidate the exact-permutation claim.
        if depth < 0:
            raise RuntimeError("scalar aquicksort prototype reached heapsort fallback")

        while right - left > SMALL_QUICKSORT:
            middle = left + ((right - left) >> 1)
            if _float32_less(values[indices[middle]], values[indices[left]]):
                indices[middle], indices[left] = indices[left], indices[middle]
            if _float32_less(values[indices[right]], values[indices[middle]]):
                indices[right], indices[middle] = indices[middle], indices[right]
            if _float32_less(values[indices[middle]], values[indices[left]]):
                indices[middle], indices[left] = indices[left], indices[middle]

            pivot = np.float32(values[indices[middle]])
            i = left
            j = right - 1
            indices[middle], indices[j] = indices[j], indices[middle]
            while True:
                i += 1
                while _float32_less(values[indices[i]], pivot):
                    i += 1
                j -= 1
                while _float32_less(pivot, values[indices[j]]):
                    j -= 1
                if i >= j:
                    break
                indices[i], indices[j] = indices[j], indices[i]
            indices[i], indices[right - 1] = indices[right - 1], indices[i]

            depth -= 1
            if i - left < right - i:
                stack.append((i + 1, right, depth))
                right = i - 1
            else:
                stack.append((left, i - 1, depth))
                left = i + 1

        for i in range(left + 1, right + 1):
            value_index = int(indices[i])
            pivot = np.float32(values[value_index])
            j = i
            k = i - 1
            while j > left and _float32_less(pivot, values[indices[k]]):
                indices[j] = indices[k]
                j -= 1
                k -= 1
            indices[j] = value_index

        if not stack:
            break
        left, right, depth = stack.pop()

    indices.flush()
    return indices


def adversarial_fixtures() -> Iterable[tuple[str, np.ndarray]]:
    rng = np.random.default_rng(20260826)
    yield "unique_ascending", np.arange(257, dtype=np.float32)
    yield "unique_descending", np.arange(257, dtype=np.float32)[::-1].copy()
    yield "random_unique", rng.permutation(521).astype(np.float32)
    yield "two_value_massive_ties", (np.arange(4097) % 2).astype(np.float32)
    yield "many_repeated_bins", rng.integers(-7, 8, 8193).astype(np.float32)
    yield "all_equal", np.ones(4097, dtype=np.float32)
    yield "ties_at_beginning_end", np.r_[np.zeros(96), np.arange(1, 98), np.full(96, 98)].astype(np.float32)
    with_nan = np.asarray([np.nan, 3, 1, np.nan, 1, 2, -9999, 2, np.nan], dtype=np.float32)
    yield "nodata_nan_filtered", with_nan[np.isfinite(with_nan) & (with_nan != -9999)]
    yield "guard_adjacent_before", (np.arange(16, dtype=np.float32) % 9)
    for sequence in range(20):
        yield f"randomized_fuzz_{sequence:02d}", rng.integers(-4, 5, rng.integers(17, 700)).astype(np.float32)


def compare_fixtures(workdir: str | Path) -> list[FixtureComparison]:
    root = Path(workdir)
    root.mkdir(parents=True, exist_ok=True)
    comparisons: list[FixtureComparison] = []
    for ordinal, (name, source) in enumerate(adversarial_fixtures()):
        values_path = root / f"{ordinal:02d}_{name}.values.f32"
        index_path = root / f"{ordinal:02d}_{name}.indices.i64"
        values = np.memmap(values_path, mode="w+", dtype=np.float32, shape=(source.size,))
        values[:] = source
        values.flush()
        actual = scalar_aquicksort_disk_backed(values, index_path)
        expected = np.argsort(source)
        comparisons.append(
            FixtureComparison(
                name=name,
                exact=bool(np.array_equal(expected, actual)),
                size=int(source.size),
                expected_prefix=tuple(int(item) for item in expected[:16]),
                actual_prefix=tuple(int(item) for item in actual[:16]),
            )
        )
        del actual
        del values
    return comparisons
