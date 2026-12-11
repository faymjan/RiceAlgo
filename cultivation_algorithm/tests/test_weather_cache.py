from datetime import date

import pytest


@pytest.fixture(autouse=True)
def _clear_weather_cache():
    # Ensure test isolation: clear process-local cache between tests.
    import external_data

    try:
        external_data.VC_WEATHER_CACHE._data.clear()  # type: ignore[attr-defined]
    except Exception:
        pass


def test_visualcrossing_cache_hit(monkeypatch):
    """When ENABLE_WEATHER_CACHE=1, identical VC fetch should hit cache and avoid extra HTTP calls."""
    monkeypatch.setenv("WEATHER_PROVIDER", "visualcrossing")
    monkeypatch.setenv("VISUAL_CROSSING_API_KEY", "dummy")
    monkeypatch.setenv("ENABLE_WEATHER_CACHE", "1")
    monkeypatch.setenv("WEATHER_CACHE_TTL_S", "60")

    import external_data

    calls = {"n": 0}

    class DummyResp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload
            self.text = "ok"

        def json(self):
            return self._payload

    def fake_get(url, params=None, timeout=None):
        calls["n"] += 1
        return DummyResp({"days": [{"datetime": "2025-05-15", "temp": 25.0}]})

    monkeypatch.setattr(external_data.requests, "get", fake_get)

    p = external_data.VisualCrossingProvider()
    q = external_data.WeatherQuery(location="31.23,121.47", start=date(2025, 5, 15), end=date(2025, 5, 16))

    d1 = p.fetch(q)
    d2 = p.fetch(q)

    assert calls["n"] == 1
    assert d2.get("cache", {}).get("hit") is True


def test_visualcrossing_cache_expires(monkeypatch):
    """Cache should expire after TTL and cause a new HTTP call."""
    monkeypatch.setenv("WEATHER_PROVIDER", "visualcrossing")
    monkeypatch.setenv("VISUAL_CROSSING_API_KEY", "dummy")
    monkeypatch.setenv("ENABLE_WEATHER_CACHE", "1")
    monkeypatch.setenv("WEATHER_CACHE_TTL_S", "1")

    import external_data

    calls = {"n": 0}

    class DummyResp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload
            self.text = "ok"

        def json(self):
            return self._payload

    def fake_get(url, params=None, timeout=None):
        calls["n"] += 1
        return DummyResp({"days": [{"datetime": "2025-05-15", "temp": 25.0, "seq": calls["n"]}]})

    monkeypatch.setattr(external_data.requests, "get", fake_get)

    p = external_data.VisualCrossingProvider()
    q = external_data.WeatherQuery(location="31.23,121.47", start=date(2025, 5, 15), end=date(2025, 5, 16))

    d1 = p.fetch(q)
    assert calls["n"] == 1

    import time

    time.sleep(1.1)

    d2 = p.fetch(q)
    assert calls["n"] == 2
    assert d2.get("cache", {}).get("hit") is False
    assert d1["days"][0].get("seq") != d2["days"][0].get("seq")
