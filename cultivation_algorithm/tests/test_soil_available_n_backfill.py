import pytest


def test_normalize_for_pdf_backfills_available_n_from_alkali_hydrolyzable_n():
    from plan_normalization import normalize_for_pdf

    plan = {
        "soil_test": {
            "alkali_hydrolyzable_n_mg_per_kg": 88.0,
            "available_n_mg_per_kg": None,
        },
        "summary": {},
        "tables": {},
        "recommendations": {},
    }

    normalize_for_pdf(plan)
    assert plan["soil_test"]["available_n_mg_per_kg"] == pytest.approx(88.0)
