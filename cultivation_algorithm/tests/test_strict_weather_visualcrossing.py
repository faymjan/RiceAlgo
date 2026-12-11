import pytest

from external_data import ExternalDataError, integrate_external_payload


def _fake_vc_json(start: str, end: str) -> dict:
    # Minimal VisualCrossing-like response with days[] that covers start..end inclusive
    # Values are metric-compatible.
    from datetime import date, timedelta

    s = date.fromisoformat(start)
    e = date.fromisoformat(end)
    days = []
    cur = s
    i = 0
    while cur <= e:
        t = 24.0 + (i % 3) * 0.3
        days.append(
            {
                "datetime": cur.isoformat(),
                "temp": t,
                "tempmax": t + 2.0,
                "tempmin": t - 2.0,
                "humidity": 75.0,
                "windspeed": 10.8,  # km/h -> 3 m/s
                "precip": 1.0,
                "solarenergy": 18.0,
                "source": "fcst",
            }
        )
        cur += timedelta(days=1)
        i += 1
    return {"days": days, "source": "visualcrossing"}


def test_strict_weather_requires_visualcrossing_provider(monkeypatch):
    monkeypatch.setenv("ALLOW_DEV_PLACEHOLDER_DAILY", "1")
    monkeypatch.delenv("WEATHER_PROVIDER", raising=False)

    payload = {
        "location": "31.23,121.47",
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
        "options": {"strict_weather": True},
    }

    with pytest.raises(ExternalDataError) as ei:
        integrate_external_payload(payload)
    # 错误信息应提示如何配置 provider（便于排障）
    assert "WEATHER_PROVIDER" in str(ei.value)


def test_strict_weather_ignores_frontend_weather_and_fetches_provider(monkeypatch):
    # Enable provider
    monkeypatch.setenv("WEATHER_PROVIDER", "visualcrossing")
    monkeypatch.setenv("VISUAL_CROSSING_API_KEY", "dummy")

    # Patch requests.get used by VisualCrossingProvider
    import external_data

    def fake_get(url, params=None, timeout=None):
        # parse start/end from url tail
        parts = url.rstrip("/").split("/")
        end = parts[-1]
        start = parts[-2]

        class Resp:
            status_code = 200

            def json(self_inner):
                return _fake_vc_json(start, end)

            text = "{}"

        return Resp()

    monkeypatch.setattr(external_data.requests, "get", fake_get)

    payload = {
        "location": "31.23,121.47",
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
        "externalWeather": {"daily": [{"date": "1900-01-01", "temp_C": 0}]},
        "options": {"strict_weather": True},
    }

    out = integrate_external_payload(payload)
    daily = out["weather"].get("daily")
    assert isinstance(daily, list)
    # strict path uses provider and validates full coverage incl buffer
    assert len(daily) >= 10
    assert daily[0].get("source") in ("fcst", "comb", "obs", "stats")


def test_strict_weather_accepts_lat_lon_to_construct_location(monkeypatch):
    monkeypatch.setenv("WEATHER_PROVIDER", "visualcrossing")
    monkeypatch.setenv("VISUAL_CROSSING_API_KEY", "dummy")

    import external_data

    def fake_get(url, params=None, timeout=None):
        parts = url.rstrip("/").split("/")
        end = parts[-1]
        start = parts[-2]

        class Resp:
            status_code = 200

            def json(self_inner):
                return _fake_vc_json(start, end)

            text = "{}"

        return Resp()

    monkeypatch.setattr(external_data.requests, "get", fake_get)

    payload = {
        "latitude": 31.23,
        "longitude": 121.47,
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
        "options": {"strict_weather": True},
    }

    out = integrate_external_payload(payload)
    assert isinstance(out["weather"].get("daily"), list)
