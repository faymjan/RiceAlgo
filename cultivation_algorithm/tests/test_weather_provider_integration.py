import pytest

from external_data import ExternalDataError, integrate_external_payload


def test_require_daily_without_external_weather_and_without_provider_raises(monkeypatch):
    # Ensure dev placeholder not allowed and provider not enabled
    monkeypatch.setenv("ALLOW_DEV_PLACEHOLDER_DAILY", "0")
    monkeypatch.delenv("WEATHER_PROVIDER", raising=False)

    payload = {
        "location": "上海",
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
    }

    with pytest.raises(ExternalDataError):
        integrate_external_payload(payload)


def test_require_daily_with_dev_placeholder_allowed_still_works(monkeypatch):
    monkeypatch.setenv("ALLOW_DEV_PLACEHOLDER_DAILY", "1")
    monkeypatch.delenv("WEATHER_PROVIDER", raising=False)

    payload = {
        "location": "上海",
        "actualSowingDate": "2025-05-15",
        "growthDays": 10,
    }

    out = integrate_external_payload(payload)
    assert "weather" in out
    assert isinstance(out["weather"].get("daily"), list)
    assert len(out["weather"]["daily"]) >= 10
