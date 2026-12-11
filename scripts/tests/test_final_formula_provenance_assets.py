from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "docs" / "audit"


def _rows() -> list[dict[str, str]]:
    with (AUDIT / "FINAL_ALGORITHM_FORMULA_PROVENANCE_MATRIX.csv").open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        return list(csv.DictReader(handle))


def test_final_matrix_covers_all_five_algorithms_and_uses_closed_status_enum() -> None:
    rows = _rows()
    assert len(rows) == 80
    assert {"RGB", "M3M", "SATELLITE", "CULTIVATION", "PHENOLOGY"} <= {
        row["ALGORITHM"] for row in rows
    }
    allowed = {
        "VERIFIED", "PARTIALLY_VERIFIED", "EMPIRICAL_NEEDS_CALIBRATION",
        "ENGINEERING_RULE", "OFFICIAL_STANDARD", "UNIT_CONVERSION",
        "EXTERNAL_BLACK_BOX", "CONFLICT", "NOT_VERIFIED", "REPLACE_REQUIRED",
    }
    assert {row["STATUS"] for row in rows} <= allowed
    assert all(row["SCIENTIFIC_OR_ENGINEERING"] for row in rows)


def test_rgb_agb_is_fixed_but_unsourced_pnc_chain_is_not_promoted() -> None:
    by_step = {row["STEP"]: row for row in _rows()}
    agb = by_step["RGB-P03"]
    assert agb["STATUS"] == "VERIFIED"
    assert agb["UNIT"] == "g/m²"
    assert agb["DOI"] == "10.19303/j.issn.1008-0384.2022.007.002"
    assert "*0.01" in by_step["RGB-P05"]["FORMULA"]
    assert by_step["RGB-P04"]["STATUS"] == "REPLACE_REQUIRED"
    assert by_step["RGB-P13"]["STATUS"] == "REPLACE_REQUIRED"


def test_engineering_rules_and_external_black_box_are_not_scientific_claims() -> None:
    rows = _rows()
    by_step = {row["STEP"]: row for row in rows}
    for step in ("RGB-P16", "M3M-P12", "SAT-P13", "SAT-P15"):
        assert by_step[step]["STATUS"] == "ENGINEERING_RULE"
    phenology = [row for row in rows if row["ALGORITHM"] == "PHENOLOGY"]
    assert len(phenology) == 8
    assert {row["STATUS"] for row in phenology} == {"EXTERNAL_BLACK_BOX"}


def test_report_counts_match_matrix() -> None:
    rows = _rows()
    counts = Counter(row["STATUS"] for row in rows)
    report = (AUDIT / "FINAL_ALGORITHM_FORMULA_PROVENANCE_STATUS.md").read_text(encoding="utf-8")
    assert f"TOTAL_FORMULA_ITEMS={len(rows)}" in report
    for status, count in counts.items():
        assert f"{status}_COUNT={count}" in report
