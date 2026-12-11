"""Run pytest in batches to avoid CI / tool timeouts.

This repo has a few slow integration-ish tests (e.g. manual range fallback) that
can exceed a 5-minute execution limit when running the full suite in one go.

Usage (PowerShell):
    python tools/run_tests_batched.py

Optional:
    python tools/run_tests_batched.py --verbose
    python tools/run_tests_batched.py --timeout 290

Exit code:
    0 if all batches passed, otherwise pytest's failing exit code.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _run(cmd: list[str], cwd: Path) -> int:
    # On Windows, shell=False is fine for python -m pytest
    proc = subprocess.run(cmd, cwd=str(cwd))
    return int(proc.returncode)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run pytest in safe batches")
    parser.add_argument(
        "--timeout",
        type=int,
        default=290,
        help="Soft timeout budget (seconds) for a single batch. Used only to size batches.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Run pytest with -vv for more output.",
    )
    args = parser.parse_args()

    root = _repo_root()

    # Batches are ordered: fast -> medium -> slow. Keep slowest tests isolated.
    batches: list[list[str]] = [
        [
            "tests/test_fast_mode.py",
            "tests/test_fertilizer_calc.py",
            "tests/test_latest_plan.py",
        ],
        [
            "tests/test_preview_prescription.py",
            "tests/test_thematic_figure_layout.py",
        ],
        [
            "tests/test_skip_classification.py",
        ],
        # Split manual range fallback into individual tests (very slow)
        [
            "tests/test_manual_ranges_fallback.py::test_auto_classification_basic",
        ],
        [
            "tests/test_manual_ranges_fallback.py::test_manual_single_range_fallback",
        ],
        [
            "tests/test_manual_ranges_fallback.py::test_manual_invalid_range_error",
        ],
    ]

    pytest_args = ["-m", "pytest", "-ra"]
    # IMPORTANT: options must come after "-m pytest" (otherwise Python treats them as module names)
    if args.verbose:
        pytest_args.append("-vv")
    else:
        pytest_args.append("-q")

    # Avoid OpenMP oversubscription. Keep consistent with tests/conftest.py.
    os.environ.setdefault("OMP_NUM_THREADS", "1")

    failed = 0
    for idx, batch in enumerate(batches, start=1):
        print("\n" + "=" * 80)
        print(f"Batch {idx}/{len(batches)}: {' '.join(batch)}")
        print("=" * 80)

        cmd = [sys.executable] + pytest_args + batch
        code = _run(cmd, cwd=root)
        if code != 0:
            failed = code
            print(f"\nBatch {idx} FAILED with exit code {code}")
            break

    if failed == 0:
        print("\nAll test batches PASSED")
    return failed


if __name__ == "__main__":
    raise SystemExit(main())

