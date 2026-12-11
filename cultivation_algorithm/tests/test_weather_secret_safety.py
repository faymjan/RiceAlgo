import json
import logging
import traceback
from datetime import date
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import requests

import external_data as weather
from weather_error_safety import sanitize_text

SENTINEL = "TEST_VISUAL_CROSSING_SECRET_DO_NOT_LEAK"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("NETWORK_FORBIDDEN")
    monkeypatch.setattr(requests.sessions.Session, "send", forbidden)
    monkeypatch.setenv("VISUAL_CROSSING_API_KEY", SENTINEL)
    monkeypatch.setenv("WEATHER_PROVIDER", "visualcrossing")
    monkeypatch.setenv("VC_CACHE_ENABLED", "0")
    weather.VC_WEATHER_CACHE._data.clear()


def target(parameter="key"):
    return "https://example.test/weather?days=2&" + parameter + "=" + SENTINEL + "&unit=metric"


@pytest.mark.parametrize("parameter", ["key", "api_key", "apikey", "token", "access_token", "secret", "credential"])
@pytest.mark.parametrize("encoding", ["plain", "percent", "double", "json", "html"])
def test_queries_without_environment(monkeypatch, parameter, encoding):
    monkeypatch.delenv("VISUAL_CROSSING_API_KEY")
    value = target(parameter)
    if encoding == "percent":
        value = quote(value, safe="")
    elif encoding == "double":
        value = quote(quote(value, safe=""), safe="")
    elif encoding == "json":
        value = value.replace("&", r"\u0026").replace("=", r"\u003d")
    elif encoding == "html":
        value = value.replace("&", "&amp;")
    safe = sanitize_text(value)
    assert SENTINEL not in safe
    assert parameter + "=[REDACTED]" in safe
    assert "unit=metric" in safe


def fetch():
    return weather.VisualCrossingProvider().fetch(weather.WeatherQuery("31,120", date(2026, 5, 1), date(2026, 5, 2)))


def install_failure(monkeypatch):
    def failed(*args, **kwargs):
        message = "Connection timed out: " + target() + " encoded=" + quote(target(), safe="") + " literal=" + SENTINEL
        logging.getLogger("urllib3.connectionpool").warning("request failed %s", message)
        try:
            raise ValueError(message)
        except ValueError as inner:
            raise requests.exceptions.Timeout(message) from inner
    monkeypatch.setattr(weather.requests, "get", failed)


def test_transport_chain_logging_and_artifact(monkeypatch, caplog, tmp_path):
    from logging_utils import get_logger
    install_failure(monkeypatch)
    with pytest.raises(weather.WeatherProviderError) as caught:
        fetch()
    error = caught.value
    assert error.details["category"] == "Timeout"
    assert error.details["provider"] == "visualcrossing"
    assert error.details["retryable"] is True
    assert "timed out" in str(error)
    assert error.__cause__ is None and error.__context__ is None
    try:
        raise error
    except weather.WeatherProviderError:
        get_logger("weather-safety-test").exception("safe error %r", error)
    serialized = json.dumps(error.details) + repr(error) + "".join(traceback.format_exception(error))
    assert SENTINEL not in serialized + caplog.text
    for record in caplog.records:
        assert SENTINEL not in record.getMessage() + str(record.exc_text)
    artifact = tmp_path / "safe-error.json"
    artifact.write_text(serialized, encoding="utf-8")
    assert SENTINEL not in artifact.read_text(encoding="utf-8")


@pytest.mark.parametrize("status", [401, 429, 503])
def test_provider_status_code_and_truncation(monkeypatch, status):
    body = "quota or permission denied " + "x" * 260 + " " + target()
    monkeypatch.setattr(weather.requests, "get", lambda *a, **k: SimpleNamespace(
        status_code=status, text=body, json=lambda: {"errorCode": "ACCOUNT_LIMIT"}))
    with pytest.raises(weather.WeatherProviderError) as caught:
        fetch()
    info = caught.value.details
    assert info["status_code"] == status
    assert info["safe_error_code"] == "ACCOUNT_LIMIT"
    assert info["retryable"] == (status != 401)
    assert "quota or permission denied" in info["sanitized_message"]
    assert "TEST_VISUAL" not in str(caught.value)


def test_log_defense_handles_unsanitized_nested_cause(caplog):
    from logging_utils import get_logger
    try:
        try:
            raise ValueError(target())
        except ValueError as cause:
            raise RuntimeError("outer " + SENTINEL) from cause
    except RuntimeError as error:
        get_logger("weather-safety-raw-test").exception("failure %r", error)
    assert SENTINEL not in caplog.text
    assert "ValueError" in caplog.text and "RuntimeError" in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


def test_plain_error_and_literal():
    assert sanitize_text("Coverage missing 2026-05-01; retry after 60 seconds") == "Coverage missing 2026-05-01; retry after 60 seconds"
    assert SENTINEL not in sanitize_text("literal " + SENTINEL)
    escaped_literal = "".join("%%%02X" % ord(c) for c in SENTINEL)
    assert sanitize_text(escaped_literal) == "[REDACTED]"


def test_redis_serialization_boundary(monkeypatch):
    import main
    from contextlib import nullcontext
    writes = []
    redis = SimpleNamespace(lock=lambda *a, **k: nullcontext(), get=lambda *a: None,
                            setex=lambda *a: writes.append(a[-1]))
    monkeypatch.setattr(main, "redis_client", redis)
    main._task_set("safe-test", {"status": "FAILED", "error": target(),
                                "message": SENTINEL, "nested": {"warning": target()}})
    assert len(writes) == 1 and SENTINEL not in writes[0]
    assert json.loads(writes[0])["status"] == "FAILED"


def test_compat_api_error_is_safe(monkeypatch, caplog):
    import web_app
    from fastapi.testclient import TestClient
    def failed(*args, **kwargs):
        raise RuntimeError("weather transport " + target())
    monkeypatch.setattr(web_app, "execute_prescription_task", failed)
    client = TestClient(web_app.app)
    for endpoint in ("/api/prescription/generate", "/api/prescription/generate-report"):
        response = client.post(endpoint, json={"targetYield": 900})
        assert response.status_code == 500
        assert SENTINEL not in response.text + caplog.text
        assert "weather transport" in response.text


def test_strict_wrapper_and_http_error(monkeypatch, caplog):
    import main
    from fastapi.testclient import TestClient
    install_failure(monkeypatch)
    payload = {"latitude": 31, "longitude": 120, "actualSowingDate": "2026-05-01",
               "growthDays": 2, "options": {"strict_weather": True}}
    monkeypatch.setattr(main, "build_full_plan", lambda raw: weather.integrate_external_payload(payload))
    response = TestClient(main.app).post("/api/v1/full-plan", json=payload)
    assert response.status_code == 400
    assert "WEATHER_ERROR" in response.text and "Timeout" in response.text
    assert SENTINEL not in response.text + caplog.text


@pytest.mark.parametrize("failure_type", ["transport", "http", "unexpected"])
def test_async_task_persistence_api_and_bypass(monkeypatch, caplog, tmp_path, failure_type):
    import main
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    install_failure(monkeypatch)
    monkeypatch.setenv("ALLOW_LOCAL_TASK_STORE", "1")
    monkeypatch.setattr(main, "redis_client", None)
    monkeypatch.setattr(main, "_local_task_store", {})
    monkeypatch.setattr(main, "__file__", str(tmp_path / "main.py"))
    monkeypatch.setattr(main, "bypass_create_job", lambda **kw: "test-job")
    monkeypatch.setattr(main, "bypass_start_job", lambda *a, **kw: None)
    persisted = []
    monkeypatch.setattr(main, "bypass_fail_job", lambda *a, **kw: persisted.append(kw))
    def resolve(*args, **kwargs):
        if failure_type == "http":
            raise HTTPException(400, "WEATHER_ERROR " + target())
        if failure_type == "unexpected":
            raise RuntimeError("unexpected " + target())
        return fetch()
    monkeypatch.setattr(main, "_resolve_pdf_plan_input", resolve)
    class ImmediateThread:
        def __init__(self, *, target, **kw):
            self.target = target
        def start(self):
            self.target()
    monkeypatch.setattr(main, "threading", SimpleNamespace(Thread=ImmediateThread))
    response = main.start_pdf_save_task({"targetYield": 900})
    task_id = json.loads(response.body)["data"]["task_id"]
    state = main._task_get(task_id)
    assert state["status"] == "FAILED" and persisted
    result = TestClient(main.app).get("/api/progress/" + task_id)
    assert result.status_code == 200
    serialized = json.dumps(state) + json.dumps(persisted) + result.text + caplog.text
    assert SENTINEL not in serialized
    assert "[REDACTED]" in serialized
    artifact = tmp_path / "task-state.json"
    artifact.write_text(json.dumps(state), encoding="utf-8")
    assert all(SENTINEL not in p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.json"))
