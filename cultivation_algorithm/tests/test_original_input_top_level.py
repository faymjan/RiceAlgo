import copy


def test_plan_original_input_is_raw_payload(build_plan):
    raw = {
        "latitude": 31.23,
        "longitude": 121.47,
        # include nested structure + falsy values to ensure not normalized/filtered
        "options": {"enable_dynamic_fertilizer": True, "some_flag": 0, "allow_non_weather_defaults": True},
        "nested": {"a": 1, "b": [1, 2, 3]},
        "targetYield": 0,
        "location": "31.23,121.47",
    }
    raw_snapshot = copy.deepcopy(raw)

    plan = build_plan(raw)

    assert "original_input" in plan
    assert plan["original_input"] == raw_snapshot

    # Also make sure we didn't keep a reference that could mutate later.
    assert plan["original_input"] is not raw

    # ✅ 前端兜底必需：tables['基准信息'] 必须包含经纬度/位置
    tables = plan.get("tables") or {}
    base = tables.get("基准信息") or {}
    assert base.get("latitude") is not None
    assert base.get("longitude") is not None
    assert base.get("location") is not None
