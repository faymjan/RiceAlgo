import pytest

from generate_full_plan import build_full_plan


def _base_payload() -> dict:
    return {
        "location": "31.2,121.4",
        "latitude": 31.2,
        "longitude": 121.4,
        "plantingVariety": "南粳46",
        "targetYield": 900,
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "growthDays": 160,
        "plantingMethod": "机插",
        "cultivar": {"gw": 24.0},
        "options": {"strict_weather": False},
    }


def test_build_full_plan_raises_when_sr_inputs_missing():
    payload = _base_payload()

    with pytest.raises(ValueError) as exc:
        build_full_plan(payload)

    msg = str(exc.value)
    assert "播种量计算必需参数" in msg
    assert "SP" in msg and "GR" in msg and "ER" in msg


def test_build_full_plan_writes_sr_to_summary_and_sowing_table(offline_weather_http):
    payload = _base_payload()
    payload.update(
        {
            "seedPurity": 98,
            "germinationRate": 90,
            "emergenceRate": 85,
        }
    )

    plan = build_full_plan(payload)
    summary = plan.get("summary") or {}
    sow_tbl = (plan.get("tables") or {}).get("播种信息") or {}
    sr_kg_ha = ((plan.get("computed_core") or {}).get("SR_kg_per_ha"))

    assert summary.get("播田播种量_公斤每亩") is not None
    assert sow_tbl.get("播田播种量_公斤每亩") is not None
    assert summary.get("播田播种量_公斤每公顷") is not None
    assert sow_tbl.get("播田播种量_公斤每公顷") is not None
    assert sr_kg_ha is not None
    assert abs(float(summary.get("播田播种量_公斤每亩")) - round(float(sr_kg_ha) / 15.0, 3)) < 1e-9

