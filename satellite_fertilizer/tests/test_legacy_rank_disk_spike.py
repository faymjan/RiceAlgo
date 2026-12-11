from __future__ import annotations

import numpy as np

from legacy_rank_spike import compare_fixtures
import processing


def test_scalar_release_source_prototype_records_first_simd_non_equivalence(tmp_path):
    comparisons = compare_fixtures(tmp_path)
    by_name = {item.name: item for item in comparisons}

    assert len(comparisons) == 29
    assert by_name["unique_ascending"].exact
    assert by_name["unique_descending"].exact
    assert by_name["random_unique"].exact

    # This is a passing blocker test, not an xfail: it guards against claiming
    # integration until every installed-NumPy index permutation is identical.
    first_failure = next(item for item in comparisons if not item.exact)
    assert first_failure.name == "two_value_massive_ties"
    assert first_failure.expected_prefix != first_failure.actual_prefix


def test_installed_numpy_float32_dispatch_differs_at_smallest_observed_tie_case(tmp_path):
    source = (np.arange(17) % 2).astype(np.float32)
    values = np.memmap(tmp_path / "values.f32", mode="w+", dtype=np.float32, shape=source.shape)
    values[:] = source
    values.flush()

    from legacy_rank_spike import scalar_aquicksort_disk_backed

    actual = scalar_aquicksort_disk_backed(values, tmp_path / "indices.i64")
    expected = np.argsort(source)
    assert expected.tolist() == [0, 2, 6, 4, 12, 14, 10, 8, 16, 7, 1, 5, 11, 9, 13, 3, 15]
    assert actual.tolist() == [0, 14, 12, 10, 6, 8, 4, 2, 16, 7, 15, 9, 3, 11, 13, 1, 5]
    assert not np.array_equal(expected, actual)


def test_scalar_prototype_does_not_reproduce_guard_adjacent_business_branch(tmp_path):
    from legacy_rank_spike import scalar_aquicksort_disk_backed

    before = np.arange(16, dtype=np.float32) % 9
    valid = np.ones((1, 16), dtype=bool)
    restored, _ = processing._water_filling_mean_restore(
        before.reshape(1, -1), valid, lower=0.0, upper=8.0,
        target_mean=float(np.mean(before) + 2.0), max_iter=8, tol=1e-6,
    )

    def prototype_rank(values: np.ndarray, name: str) -> np.ndarray:
        source = np.memmap(tmp_path / f"{name}.f32", mode="w+", dtype=np.float32, shape=(values.size,))
        source[:] = values.reshape(-1)
        source.flush()
        order = scalar_aquicksort_disk_backed(source, tmp_path / f"{name}.i64")
        inverse = np.memmap(tmp_path / f"{name}.rank.i64", mode="w+", dtype=np.int64, shape=(values.size,))
        for rank, source_index in enumerate(order):
            inverse[int(source_index)] = rank
        return np.asarray(inverse, dtype=np.float32).copy()

    legacy_corr = processing._safe_rank_corrcoef(before, restored.reshape(-1))
    prototype_corr = float(
        np.corrcoef(
            prototype_rank(before, "before"),
            prototype_rank(restored, "restored"),
        )[0, 1]
    )
    assert legacy_corr == np.float64(0.9794117647058824)
    assert prototype_corr == np.float64(0.9911764705882352)
    assert legacy_corr < 0.98 <= prototype_corr
