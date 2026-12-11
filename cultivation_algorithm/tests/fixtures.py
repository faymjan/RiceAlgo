"""测试专用 fixtures。

注意：仓库早期测试里通常直接 import generate_full_plan.build_full_plan。
为了让新测试更清晰，统一提供 build_plan fixture。
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict

import pytest


def get_demo_payload_path() -> Path:
    root = Path(__file__).resolve().parent.parent
    candidates = [
        root / 'resources' / 'data' / 'request_demo.json',
        root / 'resources' / 'input' / 'request_demo.json',
        root / 'data' / 'request_demo.json',
    ]
    demo_file = next((p for p in candidates if p.exists()), None)
    if demo_file is None:
        raise FileNotFoundError('request_demo.json not found')
    return demo_file


def load_demo_payload() -> Dict[str, Any]:
    return json.loads(get_demo_payload_path().read_text(encoding='utf-8'))


def require_demo_payload() -> Dict[str, Any]:
    """Return the optional local demo fixture or explicitly skip its consumers.

    request_demo.json is intentionally ignored because it can carry local field
    inputs.  Contract tests using it must not turn a clean clone into a false
    product regression.
    """
    try:
        return load_demo_payload()
    except FileNotFoundError:
        pytest.skip("optional local request_demo.json is unavailable")


def require_visualcrossing_credential() -> None:
    """Explicitly gate CLI integration tests that use strict VisualCrossing."""
    if not os.getenv("VISUAL_CROSSING_API_KEY", "").strip():
        pytest.skip("optional VisualCrossing credential is unavailable")


@pytest.fixture()
def demo_payload() -> Dict[str, Any]:
    return deepcopy(load_demo_payload())


@pytest.fixture()
def build_plan():
    from generate_full_plan import build_full_plan

    def _build(raw_input: Dict[str, Any]) -> Dict[str, Any]:
        return build_full_plan(raw_input or {})

    return _build


@pytest.fixture()
def offline_weather_http(monkeypatch):
    """Deterministic transport for legacy plan/serialization tests, never runtime.

    These tests assert report contracts, not live provider availability. Keep the
    production mapping/coverage pipeline and test assertions intact.
    """
    from datetime import date, timedelta
    from types import SimpleNamespace
    import external_data

    def fake_get(url, params=None, **kwargs):
        assert "open-meteo.com" in url, "Unexpected provider in offline report test"
        start = date.fromisoformat(params["start_date"])
        end = date.fromisoformat(params["end_date"])
        days = [(start + timedelta(days=i)).isoformat() for i in range((end-start).days+1)]
        count = len(days)
        body = {"timezone": "Asia/Shanghai", "daily": {
            "time": days, "temperature_2m_max": [28.0]*count,
            "temperature_2m_min": [20.0]*count, "precipitation_sum": [1.0]*count,
            "windspeed_10m_max": [10.8]*count, "shortwave_radiation_sum": [18.0]*count,
        }}
        return SimpleNamespace(status_code=200, json=lambda: body, raise_for_status=lambda: None)

    monkeypatch.setattr(external_data.requests, "get", fake_get)
    monkeypatch.delenv("VISUAL_CROSSING_API_KEY", raising=False)
    external_data.VC_WEATHER_CACHE._data.clear()
