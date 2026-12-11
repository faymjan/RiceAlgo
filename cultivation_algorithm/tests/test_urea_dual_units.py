import pytest

from models import InputModel
from calculations import prepare_db_record_with_results


def test_frontend_report_urea_dual_units_are_consistent():
    payload = InputModel(
        targetYield=900,
        plantingVariety="南粳46",
        actualSowingDate="2025-05-15",
        actualTransplantDate="2025-06-15",
        seedPurity=98,
        germinationRate=90,
        emergenceRate=85,
        cultivar={"gw": 25.0, "panicle_grain_number": 120},
    )

    rec = prepare_db_record_with_results(payload)
    fr = (rec.get("computed") or {}).get("frontend_report") or {}
    fert = (fr.get("fertilizer") or {})

    u_ha = fert.get("urea_estimate_kg_ha")
    u_mu = fert.get("urea_estimate_kg_mu")

    assert u_ha is not None
    assert u_mu is not None

    # 1 ha = 15 亩
    assert float(u_ha) == pytest.approx(float(u_mu) * 15.0, abs=0.2)
