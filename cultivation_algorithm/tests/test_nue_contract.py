import pytest

from models import InputModel
from calculations import prepare_db_record_with_results


def test_chlorine_utilization_is_used_as_nue_and_normalizes_percentages():
    # chlorineUtilization 语义=氮肥利用率 NUE，允许 0-1 或 0-100
    payload = {
        "targetYield": 600,
        "chlorineUtilization": 80,  # 80% => 0.8
        "phosphorusUtilization": 30,
        "potassiumUtilization": 50,
        "seedPurity": 95,
        "germinationRate": 90,
        "emergenceRate": 85,
        "cultivar": {"gw": 25.0, "panicle_grain_number": 120},
    }

    im = InputModel.model_validate(payload)
    rec = prepare_db_record_with_results(im)

    nutr = rec.get("nutrient_utilization_rates") or {}
    assert pytest.approx(nutr.get("N"), rel=1e-9, abs=1e-9) == 0.8


def test_nue_out_of_range_raises():
    # 0 或负数应被拒
    with pytest.raises(Exception):
        InputModel.model_validate({
            "targetYield": 600,
            "chlorineUtilization": 0,
            "seedPurity": 0.95,
            "germinationRate": 0.9,
            "emergenceRate": 0.85,
            "cultivar": {"gw": 25.0, "panicle_grain_number": 120},
        })
