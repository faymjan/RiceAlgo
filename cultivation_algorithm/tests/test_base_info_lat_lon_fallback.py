def test_base_info_has_lat_lon_location(build_plan):
    raw = {
        "latitude": 30.0,
        "longitude": 120.0,
        "location": "30.0,120.0",
        "targetYield": 900,
        "options": {"allow_non_weather_defaults": True},
    }

    plan = build_plan(raw)

    base = (plan.get("tables") or {}).get("基准信息") or {}

    assert base.get("latitude") is not None
    assert base.get("longitude") is not None
    assert base.get("location") is not None
