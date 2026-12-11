import pytest

from generate_full_plan import build_full_plan


def _payload():
    return {
        "location": "上海",
        "latitude": 31.23,
        "longitude": 121.47,
        "targetYield": 900,
        "actualSowingDate": "2025-05-15",
        "actualTransplantDate": "2025-06-15",
        "varietyParams": {"SP": 98, "GR": 90, "ER": 85, "GW": 25, "OPD": 12.5},
        "options": {"strict_weather": False},
    }


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("targetYield", -1, "targetYield"),
        ("latitude", 91, "latitude"),
        ("longitude", 181, "longitude"),
    ],
)
def test_invalid_basic_numeric_ranges_are_rejected(field, value, message):
    payload = _payload()
    payload[field] = value
    with pytest.raises(ValueError, match=message):
        build_full_plan(payload)
