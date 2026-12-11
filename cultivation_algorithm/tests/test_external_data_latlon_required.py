import os
import pytest

from external_data import integrate_external_payload, ExternalDataError


def test_require_latlon_for_openmeteo_pipeline_when_require_daily_and_no_front_weather():
    """当 require_daily=True 且前端未注入 externalWeather 时，系统默认走 openmeteo->(可选VC补缺)。

    由于 Open-Meteo 必须 lat/lon，这里要求调用方必须提供 latitude/longitude 或 location='lat,lon'。
    """
    payload = {
        "actualSowingDate": "2025-05-01",
        "growthDays": 120,
        # 故意不传 latitude/longitude/location
        "options": {"strict_weather": False},
    }

    # 确保不会因为 dev placeholder 逻辑而绕过
    os.environ["ALLOW_DEV_PLACEHOLDER_DAILY"] = "0"

    with pytest.raises(ExternalDataError):
        integrate_external_payload(payload)


def test_openmeteo_only_when_no_vc_key_warns_if_gap(monkeypatch, offline_weather_http):
    """VC key 未配置时，仍应仅用 Open-Meteo，并给出 warning（不应强制报错）。

    这里不强制制造缺口（缺口是否出现取决于 Open-Meteo 数据源），
    只要当 key 为空时，流程能跑通并返回 weather.daily 即可。
    """
    monkeypatch.delenv("VISUAL_CROSSING_API_KEY", raising=False)
    os.environ["ALLOW_DEV_PLACEHOLDER_DAILY"] = "0"

    payload = {
        "actualSowingDate": "2025-05-01",
        "growthDays": 5,
        "latitude": 31.2304,
        "longitude": 121.4737,
        "options": {"strict_weather": False},
    }

    out = integrate_external_payload(payload)
    assert isinstance(out, dict)
    assert isinstance(out.get("weather"), dict)
    assert isinstance(out["weather"].get("daily"), list)
    assert out["weather"]["daily"], "weather.daily should not be empty"
    # 如果 openmeteo 没缺口，warning 可能没有；因此这里只断言“不报错且可用”。

