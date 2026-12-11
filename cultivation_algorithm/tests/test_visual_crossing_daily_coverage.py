"""Offline date identity/coverage contracts; fixture weather is never runtime data."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
import requests

import external_data as weather

START = date(2026, 5, 10)
END = date(2026, 10, 29)


def dates(start=START, end=END):
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def row(day, **extra):
    return dict(datetime=day.isoformat(), temp=24.0, tempmax=28.0, tempmin=20.0,
                humidity=75.0, windspeed=10.8, precip=1.0, solarenergy=18.0, **extra)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("NETWORK_FORBIDDEN")
    monkeypatch.setattr(requests.sessions.Session, "send", forbidden)
    monkeypatch.setenv("VISUAL_CROSSING_API_KEY", "TEST_VISUAL_CROSSING_SECRET_DO_NOT_LEAK")
    monkeypatch.setenv("ENABLE_WEATHER_CACHE", "0")
    monkeypatch.setenv("VC_RANGE_SEGMENT_DAYS", "30")
    monkeypatch.delenv("VISUAL_CROSSING_ELEMENTS", raising=False)
    monkeypatch.delenv("VISUAL_CROSSING_TIMEZONE", raising=False)
    weather.VC_WEATHER_CACHE._data.clear()


def install(monkeypatch, transform=lambda records, start, end: records):
    calls = []
    def get(url, params=None, **kwargs):
        start, end = map(date.fromisoformat, url.rsplit("/", 2)[1:])
        calls.append((start, end, params))
        payload = {"timezone": "Asia/Shanghai", "days": transform([row(d) for d in dates(start, end)], start, end)}
        return SimpleNamespace(status_code=200, json=lambda: payload)
    monkeypatch.setattr(weather.requests, "get", get)
    return calls


def fetch():
    return weather.VisualCrossingProvider().fetch(weather.WeatherQuery("31.11,120.11", START, END))


def assert_complete(raw):
    assert [d["datetime"] for d in raw["days"]] == [d.isoformat() for d in dates()]
    mapped, _ = weather.validate_weather(raw, require_daily=True, startdate=START, enddate=END)
    assert len(mapped["daily"]) == 173
    weather._validate_daily_coverage(mapped["daily"], START, END)
    return mapped


@pytest.mark.parametrize("elements", [None, "tempmax,tempmin,temp", "datetime,temp", "", "add:aqius,remove:windgust", "remove:datetime,add:aqius"])
def test_request_always_includes_local_date_identity(monkeypatch, elements):
    if elements is not None:
        monkeypatch.setenv("VISUAL_CROSSING_ELEMENTS", elements)
    calls = install(monkeypatch)
    fetch()
    for _, _, params in calls:
        selected = params["elements"].split(",")
        assert "datetime" in selected or "add:datetime" in selected
        assert "remove:datetime" not in selected
        assert params["unitGroup"] == "metric" and params["include"] == "days"
        assert "timezone" not in params
        if elements is None:
            assert selected[:-1] == ["tempmax", "tempmin", "temp", "humidity", "windspeed", "precip", "solarenergy", "solarradiation"]


def test_complete_173_days_one_response(monkeypatch):
    monkeypatch.setenv("VC_RANGE_SEGMENT_DAYS", "200")
    calls = install(monkeypatch)
    assert_complete(fetch())
    assert len(calls) == 1 and calls[0][:2] == (START, END)


def test_segment_boundary_overlap_preserves_all_173_dates(monkeypatch):
    def overlap(records, start, end):
        if start > START:
            records.insert(0, row(start - timedelta(days=1)))
        return records
    calls = install(monkeypatch, overlap)
    assert_complete(fetch())
    assert len(calls) == 6 and calls[0][0] == START and calls[-1][1] == END


@pytest.mark.parametrize("invalid", [{}, {"datetime": None}, {"datetime": ""}, {"datetime": "not-a-date"}, {"datetime": "2026-02-30"}, {"datetimeEpoch": 1778342400}, None])
def test_missing_invalid_or_epoch_only_date_fails_closed(monkeypatch, invalid):
    install(monkeypatch, lambda records, start, end: [records[0], invalid, *records[1:]])
    with pytest.raises(weather.SafeVisualCrossingError) as caught:
        fetch()
    assert caught.value.details["category"] == "provider_format"
    assert caught.value.details["safe_error_code"] == "WEATHER_PROVIDER_FORMAT_ERROR"
    assert "days[1]" in str(caught.value)


def test_mapping_never_infers_dates_from_start_or_array_positions():
    with pytest.raises(weather.SafeVisualCrossingError):
        weather._map_visual_crossing_days_to_daily([{"temp": 24.0}] * 173, startdate=START)


def test_actual_calendar_gap_is_rejected(monkeypatch):
    missing = {date(2026, 5, day).isoformat() for day in range(11, 16)}
    install(monkeypatch, lambda records, start, end: [d for d in records if d["datetime"] not in missing])
    raw = fetch()
    assert len(raw["days"]) == 168
    with pytest.raises(weather.ExternalDataError) as caught:
        weather.validate_weather(raw, require_daily=True, startdate=START, enddate=END)
    assert all(day in str(caught.value) for day in missing)


def test_unsorted_rows_are_sorted_before_coverage(monkeypatch):
    install(monkeypatch, lambda records, start, end: records[::-1])
    assert_complete(fetch())


def test_same_calendar_date_keeps_first_observation(monkeypatch):
    def duplicates(records, start, end):
        duplicate = dict(records[0], datetime=start.isoformat() + "T00:00:00+08:00", temp=30.0)
        return [records[0], duplicate, *records[1:]]
    install(monkeypatch, duplicates)
    mapped = assert_complete(fetch())
    assert mapped["daily"][0]["temp_C"] == 24.0


@pytest.mark.parametrize("form", ["2026-05-10", "2026-05-10T00:00:00", "2026-05-10T00:00:00+08:00", "2026-05-10T23:00:00-05:00"])
@pytest.mark.parametrize("key", ["datetime", "date", "datetimeStr"])
def test_local_calendar_day_is_not_shifted_to_utc(key, form):
    source = row(START)
    source.pop("datetime")
    source[key] = form
    source["datetimeEpoch"] = 1778342400
    assert weather._normalize_visual_crossing_days([source])[0]["datetime"] == "2026-05-10"


def test_cached_rows_also_require_valid_date_identity(monkeypatch):
    monkeypatch.setenv("ENABLE_WEATHER_CACHE", "1")
    weather.VC_WEATHER_CACHE.set(("31.11,120.11", START.isoformat(), END.isoformat()), {"days": [{"temp": 24.0}]}, ttl_s=60)
    with pytest.raises(weather.SafeVisualCrossingError):
        fetch()
