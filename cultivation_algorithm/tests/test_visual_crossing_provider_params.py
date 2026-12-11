from datetime import date

from external_data import VisualCrossingProvider, WeatherQuery


def test_visual_crossing_provider_builds_params_from_env(monkeypatch):
    monkeypatch.setenv("VISUAL_CROSSING_API_KEY", "dummy")
    monkeypatch.setenv("VISUAL_CROSSING_UNIT_GROUP", "metric")
    monkeypatch.setenv("VISUAL_CROSSING_INCLUDE", "days")
    monkeypatch.setenv("VISUAL_CROSSING_ELEMENTS", "tempmax,tempmin,temp,humidity,windspeed,precip,solarenergy")
    monkeypatch.setenv("VISUAL_CROSSING_LANG", "zh")
    monkeypatch.setenv("VISUAL_CROSSING_TIMEZONE", "Z")

    calls = {}

    class DummyResp:
        status_code = 200

        def json(self):
            return {"days": []}

    def fake_get(url, params=None, timeout=None):
        calls["url"] = url
        calls["params"] = params
        calls["timeout"] = timeout
        return DummyResp()

    monkeypatch.setattr("external_data.requests.get", fake_get)

    p = VisualCrossingProvider()
    p.fetch(WeatherQuery(location="Shanghai,China", start=date(2025, 5, 15), end=date(2025, 5, 20)))

    assert "timeline/Shanghai,China/2025-05-15/2025-05-20" in calls["url"].replace("\\", "/")
    assert calls["params"]["unitGroup"] == "metric"
    assert calls["params"]["include"] == "days"
    assert calls["params"]["elements"].startswith("tempmax")
    assert calls["params"]["lang"] == "zh"
    assert calls["params"]["timezone"] == "Z"
    assert calls["params"]["key"] == "dummy"
