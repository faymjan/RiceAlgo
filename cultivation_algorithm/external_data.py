"""External data acquisition module (enhanced).

Currently uses placeholder deterministic logic and local fallback to simulate weather and soil data.
Designed so real API calls can be inserted later without changing callers.

重要规则（真实天气链路 / 行为规范）：
- 如果模型任意部分要用 weather.daily，则 weather.daily 必须来自真实数据源（如 Visual Crossing 或调用方传入）。
- 禁止生成/合成 placeholder daily 进入计算。
- 若提供了 daily，则必须覆盖完整日期范围（播种 -> 成熟 + buffer），否则直接报错。
"""
from __future__ import annotations
from functools import lru_cache
from datetime import datetime, timezone, timedelta, date
from typing import Dict, Any, Optional, Tuple

import os, time
import threading
from dataclasses import dataclass

import requests

from weather_error_safety import SafeWeatherError, sanitize_text, sanitize_payload, protect_weather_transport_logs

# --- 统一化肥旧口径：历史数据按 15 倍存储 ---
LEGACY_FERT_MULTIPLIER = 15
FERT_SCALE = 1 / LEGACY_FERT_MULTIPLIER  # 旧数据(×15) -> 真实 kg/ha

class ExternalDataError(Exception):
    def __init__(self, message):
        super().__init__(sanitize_text(message))

# When True, allow generating synthetic daily series ONLY for local dev/testing.
# Default is strict: missing daily for require_daily=True is an error.
def _allow_dev_placeholder_daily() -> bool:
    return os.getenv("ALLOW_DEV_PLACEHOLDER_DAILY", "0").strip().lower() in ("1", "true", "yes", "y")

# Simple TTL cache for external fertilizer data
_FERT_CACHE: dict[str, Tuple[dict, float]] = {}
_FERT_TTL_SECONDS = float(os.getenv("FERT_CACHE_TTL", "1800"))  # default 30 minutes

# Weather date coverage buffer (days)
WEATHER_COVERAGE_BUFFER_DAYS = int(os.getenv("WEATHER_COVERAGE_BUFFER_DAYS", "12"))

# Quality defaults
_DEFAULT_WEATHER = {
    "avg_temp_C": 24.0,
    "avg_rh_percent": 78.0,
    "solar_MJ_m2": 18.0,
    "avg_wind_m_s": 1.8,
    "total_rain_mm": 120.0,
}
_DEFAULT_SOIL = {
    "soil_type": "壤土",
    "organic_matter_g_per_kg": 30.0,
    "total_n_g_per_kg": 1.4,
    "total_p_mg_per_kg": 25.0,
    "total_k_mg_per_kg": 90.0,
    "moisture_g_per_kg": 20.0,
    "ph": 6.5,
}


def _validate_numeric(key: str, val: Any, min_v: float | None = None, max_v: float | None = None) -> float:
    try:
        f = float(val)
    except Exception:
        raise ExternalDataError(f"Invalid numeric value for {key}: {val}")
    if min_v is not None and f < min_v:
        raise ExternalDataError(f"Value for {key} below minimum {min_v}: {f}")
    if max_v is not None and f > max_v:
        raise ExternalDataError(f"Value for {key} above maximum {max_v}: {f}")
    return f


def _parse_iso_date(s: Any, field_name: str) -> date:
    if isinstance(s, date) and not isinstance(s, datetime):
        return s
    if isinstance(s, datetime):
        return s.date()
    if isinstance(s, str) and s:
        try:
            return datetime.fromisoformat(s).date()
        except Exception:
            pass
    raise ExternalDataError(f"Invalid date for {field_name}: {s}")


WEATHER_RANGES = {
    "avg_temp_C": (-50, 60),
    "avg_rh_percent": (0, 100),
    "solar_MJ_m2": (0, 40),
    "avg_wind_m_s": (0, 25),
    "total_rain_mm": (0, 2000),
}
SOIL_MINIMA = {
    "organic_matter_g_per_kg": 0,
    "total_n_g_per_kg": 0,
    "total_p_mg_per_kg": 0,
    "total_k_mg_per_kg": 0,
    "moisture_g_per_kg": 0,
    "ph": 3.5,
}
SOIL_MAXIMA = {
    "ph": 9.5,
}

# --- New soil test sufficiency targets (mg/kg) ---
_SOIL_P_TARGET = 30.0
_SOIL_K_TARGET = 100.0


def _normalize_visual_crossing_days(days: list[dict]) -> list[dict]:
    """Use provider-local calendar identity; first occurrence wins on overlap.

    VC datetime is a local ISO date, unlike datetimeEpoch (UTC). Do not guess a
    local day from an epoch without timezone context or from the array position.
    """
    if not isinstance(days, list):
        raise SafeVisualCrossingError("VisualCrossing days must be an array",
                                      category="provider_format", safe_error_code="WEATHER_PROVIDER_FORMAT_ERROR")
    by_date: dict[str, dict] = {}
    for i, row in enumerate(days):
        identity = None
        if isinstance(row, dict):
            identity = row.get("datetime") or row.get("date") or row.get("datetimeStr")
        parsed = None
        if isinstance(identity, str) and len(identity) >= 10:
            try:
                # Keep the local date component: never convert it to host/UTC time.
                date.fromisoformat(identity[:10])
                parsed = datetime.fromisoformat(identity).date()
            except ValueError:
                pass
        if parsed is None:
            # Do not echo untrusted provider values in the format error.
            raise SafeVisualCrossingError(f"VisualCrossing days[{i}] missing or invalid local date identity",
                                          category="provider_format", safe_error_code="WEATHER_PROVIDER_FORMAT_ERROR")
        key = parsed.isoformat()
        if key not in by_date:
            by_date[key] = dict(row, datetime=key)
    return [by_date[key] for key in sorted(by_date)]


def _map_visual_crossing_days_to_daily(days: list[dict], *, startdate: date | None = None) -> list[dict]:
    """Visual Crossing timeline days[] -> internal daily[] mapping.

    新版内部 daily 字段（基础气象字段，全部来自 Visual Crossing）：
    - date: YYYY-MM-DD
    - tmax_c / tmin_c / tmean_c
    - rh_mean（或 dewpoint，当前优先 humidity）
    - wind_m_s
    - rain_mm
    - solar_MJ_m2（直接用 Visual Crossing solarenergy，按 MJ/m2/day 输出）
    - source（obs/fcst/stats/comb，用于审计）

    兼容字段：temp_C/rh_percent 保留（等同 tmean_c/rh_mean）。
    """
    mapped: list[dict] = []
    for i, d in enumerate(_normalize_visual_crossing_days(days)):
        dt = date.fromisoformat(d["datetime"])

        # tmax/tmin/tmean (C)
        tmax = d.get("tempmax")
        tmin = d.get("tempmin")
        tmean = d.get("temp")
        if tmean is None:
            if tmax is None or tmin is None:
                raise ExternalDataError(f"VisualCrossing day[{i}] missing temp or tempmax/tempmin")
            tmean = (_validate_numeric("tempmax", tmax, -50, 60) + _validate_numeric("tempmin", tmin, -50, 60)) / 2.0
        tmean_c = _validate_numeric("temp", tmean, -50, 60)
        tmax_c = _validate_numeric("tempmax", tmax if tmax is not None else tmean_c, -50, 60)
        tmin_c = _validate_numeric("tempmin", tmin if tmin is not None else tmean_c, -50, 60)

        # rh_mean (优先 humidity; 若无则可用 dewpoint 占位输出)
        rh_mean = None
        if d.get("humidity") is not None:
            rh_mean = _validate_numeric("humidity", d.get("humidity"), 0, 100)
        else:
            # 没有 humidity 时，允许记录 dew（露点）作为替代线索，但 rh_mean 置 None
            rh_mean = None

        # wind_m_s (VC metric: usually km/h)
        windspeed = d.get("windspeed")
        wind_m_s = None
        if windspeed is not None:
            wind_kmh = _validate_numeric("windspeed", windspeed, 0, 300)
            wind_m_s = wind_kmh / 3.6

        # rain_mm
        precip = d.get("precip")
        rain_mm = _validate_numeric("precip", precip if precip is not None else 0.0, 0, 1000)

        # solar_MJ_m2: 直接用 solarenergy
        solar_mj = 0.0
        if d.get("solarenergy") is not None:
            solar_mj = _validate_numeric("solarenergy", d.get("solarenergy"), 0, 1000)
        elif d.get("solarradiation") is not None:
            sr = _validate_numeric("solarradiation", d.get("solarradiation"), 0, 2000)
            solar_mj = sr * 86400 / 1e6

        src = d.get("source") or "comb"

        mapped.append({
            "date": dt.isoformat(),
            "tmax_c": round(float(tmax_c), 2),
            "tmin_c": round(float(tmin_c), 2),
            "tmean_c": round(float(tmean_c), 2),
            "rh_mean": (round(float(rh_mean), 1) if rh_mean is not None else None),
            "wind_m_s": round(float(wind_m_s) if wind_m_s is not None else _DEFAULT_WEATHER["avg_wind_m_s"], 3),
            "rain_mm": round(float(rain_mm), 3),
            "solar_MJ_m2": round(float(solar_mj), 3),
            "source": src,
            # 兼容字段
            "temp_C": round(float(tmean_c), 2),
            "rh_percent": (round(float(rh_mean), 1) if rh_mean is not None else None),
        })
    return mapped


def _validate_daily_coverage(daily: list[dict], start: date, end: date) -> None:
    if not isinstance(daily, list) or len(daily) == 0:
        raise ExternalDataError("weather.daily missing or empty")

    dates: list[date] = []
    for i, d in enumerate(daily):
        if not isinstance(d, dict):
            continue
        ds = d.get("date") or d.get("datetime")
        if not ds:
            raise ExternalDataError(f"weather.daily[{i}] missing date/datetime")
        dates.append(_parse_iso_date(ds, f"weather.daily[{i}].date"))

    if not dates:
        raise ExternalDataError("weather.daily has no valid dates")

    date_set = set(dates)
    cur = start
    missing: list[str] = []
    while cur <= end:
        if cur not in date_set:
            missing.append(cur.isoformat())
            # 只收集前 5 个缺口，避免报错信息过长
            if len(missing) >= 5:
                break
        cur += timedelta(days=1)

    if missing:
        raise ExternalDataError(
            f"weather.daily 日期覆盖不完整，缺少示例: {', '.join(missing)}；要求覆盖 {start.isoformat()} ~ {end.isoformat()}"
        )


def validate_weather(
    data: Dict[str, Any],
    *,
    require_daily: bool = False,
    startdate: date | None = None,
    enddate: date | None = None,
) -> Tuple[Dict[str, Any], list[str]]:
    """Validate weather payload.

    - require_daily=True 时：必须提供有效 daily 列表（禁止合成），且若传入 startdate/enddate 则做覆盖校验。
    - require_daily=False 时：允许不提供 daily（用于非计算/占位展示），但不会合成 daily。

    兼容历史/测试输入：
    - 若 daily 里只有 doy（无 date/datetime），且提供了 startdate，则自动补齐 date=startdate+(doy-1)。
      该补齐仅用于把调用方“真实逐日序列”接入模型计算，不会生成缺失日期段的 placeholder。
    """
    warnings: list[str] = []
    out: Dict[str, Any] = {}

    for k, default_v in _DEFAULT_WEATHER.items():
        raw = data.get(k, default_v)
        rng = WEATHER_RANGES.get(k)
        try:
            val = _validate_numeric(k, raw, rng[0] if rng else None, rng[1] if rng else None)
            out[k] = val
        except ExternalDataError as e:
            # 对汇总字段允许 fallback，不影响“daily 真实”规则
            warnings.append(f"WEATHER_WARN: {e}; fallback to default {default_v}")
            out[k] = default_v

    daily = data.get("daily")

    # Visual Crossing 标准结构映射：timeline 返回通常是 days[]
    if (not isinstance(daily, list) or len(daily) == 0) and isinstance(data.get("days"), list):
        daily = _map_visual_crossing_days_to_daily(data.get("days"), startdate=startdate)

    # Support doy->date patching whenever startdate is known (including require_daily=True).
    inferred_start = startdate
    if inferred_start is None:
        for k in ("actualSowingDate", "sowingDate", "startdate", "startDate"):
            if data.get(k):
                try:
                    inferred_start = _parse_iso_date(data.get(k), k)
                    break
                except Exception:
                    inferred_start = None

    if isinstance(daily, list) and daily and inferred_start is not None:
        try:
            patched: list[dict] = []
            any_patched = False
            for d in daily[:10000 if require_daily else 400]:
                if not isinstance(d, dict):
                    continue
                if d.get("date") is None and d.get("datetime") is None and d.get("doy") is not None:
                    try:
                        doy_i = int(d.get("doy"))
                    except Exception:
                        continue
                    dd = inferred_start + timedelta(days=max(0, doy_i - 1))
                    nd = dict(d)
                    nd["date"] = dd.isoformat()
                    nd.pop("doy", None)
                    patched.append(nd)
                    any_patched = True
                else:
                    patched.append(d)
            if any_patched:
                daily = patched
        except Exception:
            pass

    if require_daily:
        if not isinstance(daily, list) or len(daily) == 0:
            raise ExternalDataError("需要真实 weather.daily，但未提供 daily/days[]")

        cleaned: list[dict] = []
        for idx, d in enumerate(daily[:10000]):
            if not isinstance(d, dict):
                continue
            ds = d.get("date") or d.get("datetime")
            if ds is None:
                raise ExternalDataError(f"weather.daily[{idx}] missing date")
            dd = _parse_iso_date(ds, f"weather.daily[{idx}].date")

            # 新字段优先
            tmean = d.get("tmean_c") if d.get("tmean_c") is not None else d.get("temp_C")
            tmax = d.get("tmax_c")
            tmin = d.get("tmin_c")
            if tmean is None:
                raise ExternalDataError(f"weather.daily[{idx}] missing tmean_c/temp_C")
            tmean_c = _validate_numeric("tmean_c", tmean, -50, 60)
            tmax_c = _validate_numeric("tmax_c", tmax if tmax is not None else tmean_c, -50, 60)
            tmin_c = _validate_numeric("tmin_c", tmin if tmin is not None else tmean_c, -50, 60)

            rh = d.get("rh_mean") if d.get("rh_mean") is not None else d.get("rh_percent")
            rh_mean = _validate_numeric("rh_mean", rh, 0, 100) if rh is not None else None

            solar = _validate_numeric("solar_MJ_m2", d.get("solar_MJ_m2", 0), 0, 200)
            wind = _validate_numeric("wind_m_s", d.get("wind_m_s", _DEFAULT_WEATHER["avg_wind_m_s"]), 0, 50)
            rain = _validate_numeric("rain_mm", d.get("rain_mm", 0), 0, 1000)
            src = d.get("source") or "comb"

            cleaned.append({
                "date": dd.isoformat(),
                "tmax_c": float(tmax_c),
                "tmin_c": float(tmin_c),
                "tmean_c": float(tmean_c),
                "rh_mean": float(rh_mean) if rh_mean is not None else None,
                "wind_m_s": float(wind),
                "rain_mm": float(rain),
                "solar_MJ_m2": float(solar),
                "source": src,
                # 兼容字段
                "temp_C": float(tmean_c),
                "rh_percent": float(rh_mean) if rh_mean is not None else None,
            })

        if len(cleaned) == 0:
            raise ExternalDataError("weather.daily 无有效数据")
        out["daily"] = cleaned

        if startdate and enddate:
            _validate_daily_coverage(out["daily"], startdate, enddate)

    else:
        # 不要求 daily：不合成，占位时可缺失
        if isinstance(daily, list) and len(daily) > 0:
            # 尽量清洗可用字段，以便展示/调试
            try:
                cleaned = []
                for idx, d in enumerate(daily[:400]):
                    if not isinstance(d, dict):
                        continue

                    ds = d.get("date") or d.get("datetime")
                    if (not ds) and inferred_start is not None and d.get('doy') is not None:
                        try:
                            doy_i = int(d.get('doy'))
                            ds = (inferred_start + timedelta(days=max(0, doy_i - 1))).isoformat()
                        except Exception:
                            ds = None

                    if not ds:
                        continue

                    dd = _parse_iso_date(ds, f"weather.daily[{idx}].date")
                    cleaned.append({
                        "date": dd.isoformat(),
                        "temp_C": float(d.get("temp_C", out["avg_temp_C"])),
                        "rh_percent": float(d.get("rh_percent", out["avg_rh_percent"])),
                        "solar_MJ_m2": float(d.get("solar_MJ_m2", out["solar_MJ_m2"])),
                        "wind_m_s": float(d.get("wind_m_s", out["avg_wind_m_s"])),
                        "rain_mm": float(d.get("rain_mm", 0.0)),
                    })
                if cleaned:
                    out["daily"] = cleaned
            except Exception:
                pass

    out["source"] = data.get("source", "validated")
    return out, warnings


def validate_soil(data: Dict[str, Any]) -> Tuple[Dict[str, Any], list[str]]:
    warnings: list[str] = []
    out = {}
    for k, default_v in _DEFAULT_SOIL.items():
        raw = data.get(k, default_v)
        mn = SOIL_MINIMA.get(k)
        mx = SOIL_MAXIMA.get(k)
        try:
            out[k] = _validate_numeric(k, raw, mn, mx)
        except ExternalDataError as e:
            warnings.append(f"SOIL_WARN: {e}; fallback to default {default_v}")
            out[k] = default_v
    out["source"] = data.get("source", "validated")
    return out, warnings


# --- tiny in-memory TTL cache (inlined from weather_cache.py to reduce file count) ---

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except Exception:
        return default


def is_vc_cache_enabled() -> bool:
    return os.getenv("ENABLE_WEATHER_CACHE", "0").strip() in ("1", "true", "True", "yes", "YES")


def get_vc_cache_ttl_s() -> int:
    return _env_int("WEATHER_CACHE_TTL_S", 20 * 60)


@dataclass
class _CacheEntry:
    expires_at: float
    value: Dict[str, Any]


class _InMemoryTTLCache:
    """A tiny in-memory TTL cache (process-local)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: Dict[Tuple[str, str, str], _CacheEntry] = {}

    def get(self, key: Tuple[str, str, str]) -> Optional[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            ent = self._data.get(key)
            if not ent:
                return None
            if ent.expires_at <= now:
                self._data.pop(key, None)
                return None
            return ent.value

    def set(self, key: Tuple[str, str, str], value: Dict[str, Any], ttl_s: int) -> None:
        now = time.time()
        with self._lock:
            self._data[key] = _CacheEntry(expires_at=now + max(1, int(ttl_s)), value=value)


VC_WEATHER_CACHE = _InMemoryTTLCache()


class WeatherProviderError(Exception):
    pass


class SafeVisualCrossingError(SafeWeatherError, WeatherProviderError):
    """Normalized VC failure; retains the existing provider exception contract."""


@dataclass
class WeatherQuery:
    location: str
    start: date
    end: date


class WeatherProvider:
    def fetch(self, q: WeatherQuery) -> Dict[str, Any]:
        raise NotImplementedError


class VisualCrossingProvider(WeatherProvider):
    """Fetch daily weather from Visual Crossing Timeline API.

    Env:
      - VISUAL_CROSSING_API_KEY: required
      - VISUAL_CROSSING_BASE_URL: optional
      - WEATHER_HTTP_TIMEOUT_S: optional
      - VISUAL_CROSSING_UNIT_GROUP: optional (default metric)
      - VISUAL_CROSSING_INCLUDE: optional (default days)
      - VISUAL_CROSSING_ELEMENTS: optional (comma list, default empty)
      - VISUAL_CROSSING_LANG: optional
      - VISUAL_CROSSING_TIMEZONE: optional (e.g. Z)

    Output:
      - returns dict compatible with external_data.validate_weather (days[] will be mapped to daily[]).
    """

    def __init__(self):
        protect_weather_transport_logs()
        self.api_key = os.getenv("VISUAL_CROSSING_API_KEY", "").strip()
        self.base_url = os.getenv(
            "VISUAL_CROSSING_BASE_URL",
            "https://weather.visualcrossing.com/VisualCrossingWebServices/rest/services/timeline",
        ).rstrip("/")
        try:
            self.timeout_s = float(os.getenv("WEATHER_HTTP_TIMEOUT_S", "20"))
        except Exception:
            self.timeout_s = 20.0

        self.unit_group = os.getenv("VISUAL_CROSSING_UNIT_GROUP", "metric").strip() or "metric"
        self.include = os.getenv("VISUAL_CROSSING_INCLUDE", "days").strip() or "days"

        # Default to a minimal element set to reduce API cost, while still supporting
        # water management (ET0/ETc/rain) and basic diagnostics.
        default_elements = "tempmax,tempmin,temp,humidity,windspeed,precip,solarenergy,solarradiation"
        elements = [part.strip() for part in os.getenv("VISUAL_CROSSING_ELEMENTS", default_elements).split(",") if part.strip()]
        # Date identity is mandatory even when callers customize weather elements.
        if not elements or any(part.startswith(("add:", "remove:")) for part in elements):
            elements = [part for part in elements if part not in ("add:datetime", "remove:datetime")]
            elements.append("add:datetime")
        elif "datetime" not in elements:
            elements.append("datetime")
        self.elements = ",".join(elements)

        self.lang = os.getenv("VISUAL_CROSSING_LANG", "").strip()
        self.timezone = os.getenv("VISUAL_CROSSING_TIMEZONE", "").strip()

    def fetch(self, q: WeatherQuery) -> Dict[str, Any]:
        if not self.api_key:
            raise SafeVisualCrossingError("VISUAL_CROSSING_API_KEY 未配置")

        # Prefer caching by full requested range.
        cache_key = (q.location, q.start.isoformat(), q.end.isoformat())
        if is_vc_cache_enabled():
            cached = VC_WEATHER_CACHE.get(cache_key)
            if isinstance(cached, dict):
                cached = dict(cached)
                cached["days"] = _normalize_visual_crossing_days(cached.get("days"))
                cached.setdefault("cache", {})
                try:
                    cached["cache"]["hit"] = True
                    cached["cache"]["ttl_s"] = get_vc_cache_ttl_s()
                except Exception:
                    pass
                return cached

        # Visual Crossing timeline can be expensive for long ranges.
        # We fetch in segments and merge days[] to reduce per-request cost spikes.
        segment_days = _env_int("VC_RANGE_SEGMENT_DAYS", 30)
        if segment_days < 5:
            segment_days = 5

        params_base = {
            "unitGroup": self.unit_group,
            "include": self.include,
            "key": self.api_key,
            "contentType": "json",
        }
        if self.elements:
            params_base["elements"] = self.elements
        if self.lang:
            params_base["lang"] = self.lang
        if self.timezone:
            params_base["timezone"] = self.timezone

        # Helper: fetch one segment
        def _fetch_segment(seg_start: date, seg_end: date) -> Dict[str, Any]:
            url = f"{self.base_url}/{q.location}/{seg_start.isoformat()}/{seg_end.isoformat()}"
            failure = None
            try:
                resp = requests.get(url, params=params_base, timeout=self.timeout_s)
                if resp.status_code != 200:
                    # Sanitize before truncation, or a partial credential could escape.
                    message = sanitize_text(resp.text, secret=self.api_key)[:300]
                    code = None
                    try:
                        body = resp.json()
                        if isinstance(body, dict):
                            code = body.get("errorCode", body.get("code"))
                    except Exception:
                        pass
                    failure = SafeVisualCrossingError(
                        message, status_code=resp.status_code, safe_error_code=code,
                        retryable=resp.status_code == 429 or resp.status_code >= 500,
                        secret=self.api_key,
                    )
                else:
                    data = resp.json()
                    if not isinstance(data, dict):
                        failure = SafeVisualCrossingError("VisualCrossing returned a non-object JSON response")
            except Exception as exc:
                failure = SafeVisualCrossingError.from_transport(exc, secret=self.api_key)
            # Raise outside the except block: no raw __context__/__cause__ object.
            if failure is not None:
                raise failure from None
            return sanitize_payload(data)

        # Segment loop
        cur = q.start
        merged_days: list[dict] = []
        head: Dict[str, Any] | None = None
        while cur <= q.end:
            seg_end = cur.toordinal() + segment_days - 1
            seg_end = date.fromordinal(min(seg_end, q.end.toordinal()))
            seg = _fetch_segment(cur, seg_end)
            if head is None:
                head = seg
            merged_days.extend(_normalize_visual_crossing_days(seg.get("days")))
            cur = date.fromordinal(seg_end.toordinal() + 1)

        if head is None:
            head = {}

        deduped = _normalize_visual_crossing_days(merged_days)

        out: Dict[str, Any] = dict(head)
        out["days"] = deduped
        out.setdefault("source", "visualcrossing")
        out.setdefault("location", q.location)
        out.setdefault("range", {})
        try:
            out["range"] = {"start": q.start.isoformat(), "end": q.end.isoformat(), "segment_days": segment_days}
        except Exception:
            pass

        if is_vc_cache_enabled():
            try:
                ttl_s = get_vc_cache_ttl_s()
                VC_WEATHER_CACHE.set(cache_key, out, ttl_s=ttl_s)
                out.setdefault("cache", {})
                out["cache"]["hit"] = False
                out["cache"]["ttl_s"] = ttl_s
            except Exception:
                pass

        return out


class OpenMeteoProvider(WeatherProvider):
    """Fetch weather from Open-Meteo.

    - Forecast API: https://api.open-meteo.com/v1/forecast
    - Archive API:  https://archive-api.open-meteo.com/v1/archive

    We request both hourly and daily so we can construct internal daily series.

    Env:
      - OPEN_METEO_FORECAST_BASE_URL (optional)
      - OPEN_METEO_ARCHIVE_BASE_URL (optional)
      - OPEN_METEO_TIMEZONE (optional, default auto)
      - OPEN_METEO_MODELS (optional, default cma_grapes_global)
      - WEATHER_HTTP_TIMEOUT_S (shared)
    """

    def __init__(self) -> None:
        self.forecast_base_url = (os.getenv("OPEN_METEO_FORECAST_BASE_URL", "https://api.open-meteo.com/v1/forecast")).rstrip("/")
        self.archive_base_url = (os.getenv("OPEN_METEO_ARCHIVE_BASE_URL", "https://archive-api.open-meteo.com/v1/archive")).rstrip("/")
        self.timezone = os.getenv("OPEN_METEO_TIMEZONE", "auto").strip() or "auto"
        self.models = os.getenv("OPEN_METEO_MODELS", "cma_grapes_global").strip() or "cma_grapes_global"
        try:
            self.timeout_s = float(os.getenv("WEATHER_HTTP_TIMEOUT_S", "20"))
        except Exception:
            self.timeout_s = 20.0

    def fetch(self, q: WeatherQuery) -> Dict[str, Any]:
        # Open-Meteo needs lat/lon. Accept q.location as "lat,lon".
        try:
            lat_s, lon_s = [x.strip() for x in str(q.location).split(",", 1)]
            lat = float(lat_s)
            lon = float(lon_s)
        except Exception:
            raise WeatherProviderError("Open-Meteo 需要 location=lat,lon")

        cache_key = (f"openmeteo:{lat},{lon}", q.start.isoformat(), q.end.isoformat())
        if is_vc_cache_enabled():
            cached = VC_WEATHER_CACHE.get(cache_key)
            if isinstance(cached, dict):
                cached = dict(cached)
                cached.setdefault("cache", {})
                cached["cache"]["hit"] = True
                cached["cache"]["ttl_s"] = get_vc_cache_ttl_s()
                return cached

        # Decide endpoint: if end <= today+15, forecast; else archive for past window.
        today = date.today()
        use_archive = q.end < today
        base_url = self.archive_base_url if use_archive else self.forecast_base_url

        params = {
            "latitude": lat,
            "longitude": lon,
            "start_date": q.start.isoformat(),
            "end_date": q.end.isoformat(),
            "timezone": self.timezone,
            "models": self.models,
            # hourly
            "hourly": "temperature_2m,precipitation,windspeed_10m,relative_humidity_2m,shortwave_radiation",
            # daily
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,windspeed_10m_max,shortwave_radiation_sum",
        }

        try:
            resp = requests.get(base_url, params=params, timeout=self.timeout_s)
            resp.raise_for_status()
        except Exception as e:
            # 统一转为 ExternalDataError，避免网络/代理导致整个服务 500
            raise ExternalDataError(f"Open-Meteo 请求失败: {e}")

        data = resp.json()
        if not isinstance(data, dict):
            raise WeatherProviderError("Open-Meteo 返回不是 JSON 对象")

        out: Dict[str, Any] = {
            "source": "openmeteo",
            "location": f"{lat},{lon}",
            "raw": data,
            "hourly": data.get("hourly"),
            "daily": data.get("daily"),
            "timezone": data.get("timezone") or self.timezone,
        }

        if is_vc_cache_enabled():
            try:
                ttl_s = get_vc_cache_ttl_s()
                VC_WEATHER_CACHE.set(cache_key, out, ttl_s=ttl_s)
                out.setdefault("cache", {})
                out["cache"]["hit"] = False
                out["cache"]["ttl_s"] = ttl_s
            except Exception:
                pass

        return out


def get_weather_provider(provider_name: str | None = None) -> Optional[WeatherProvider]:
    """Select provider.

    说明：
    - 旧行为：从环境变量 WEATHER_PROVIDER 读取（进程全局）。
    - 新增：允许通过 provider_name 显式指定（并发安全），避免在请求处理中修改 os.environ。

    支持：
      - openmeteo / open-meteo / om
      - visualcrossing / vc
    """

    provider = (provider_name or os.getenv("WEATHER_PROVIDER", "openmeteo")).strip().lower()
    if provider in ("openmeteo", "open-meteo", "om"):
        return OpenMeteoProvider()
    if provider in ("visualcrossing", "vc"):
        return VisualCrossingProvider()
    return OpenMeteoProvider()


@lru_cache(maxsize=64)
def fetch_external_weather(location: Optional[str]) -> Dict[str, Any]:
    """Return placeholder weather (no daily) for display only.

    注意：该函数不会合成 daily，禁止 placeholder daily 进入计算。
    """
    base = {
        "location": location,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        **_DEFAULT_WEATHER,
        "source": "placeholder-cache"
    }
    validated, _ = validate_weather(base, require_daily=False)
    validated["timestamp"] = base["timestamp"]
    validated["location"] = location
    return validated


@lru_cache(maxsize=64)
def fetch_external_soil(location: Optional[str]) -> Dict[str, Any]:
    base = {
        "location": location,
        **_DEFAULT_SOIL,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": "placeholder-cache"
    }
    validated, _ = validate_soil(base)
    validated["timestamp"] = base["timestamp"]
    validated["location"] = location
    return validated

# --- New: fetch soil PK test (placeholder) ---
@lru_cache(maxsize=64)
def fetch_external_soil_test(location: Optional[str]) -> Dict[str, Any]:
    """Return placeholder soil test results (mg/kg).

    Includes:
    - alkali_hydrolyzable_n_mg_per_kg（碱解氮）
    - available_p_mg_per_kg（有效磷）
    - available_k_mg_per_kg（有效钾）

    Real implementation should query a lab database / soil API.
    """
    base = {
        "location": location,
        # 碱解氮：给一个合理区间占位（约 60~120 mg/kg）
        "alkali_hydrolyzable_n_mg_per_kg": 78.0 + (len(location or "") % 9) * 4.5,
        "available_p_mg_per_kg": 26.0 + (len(location or "") % 5) * 1.2,
        "available_k_mg_per_kg": 85.0 + (len(location or "") % 7) * 3.5,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": "soil-test-placeholder"
    }
    return base

def _scale_fertilizer_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return payload
    scaled = dict(payload)
    # 前端与外部来源若为旧口径（历史上按 ×15 存储），在此统一缩放一次到系统真值口径。
    # 说明：核心计算层(calculations.py) 固定使用 kg/ha 真值，避免口径混乱。
    def _scale_field(key: str) -> float | None:
        val = scaled.get(key)
        try:
            num = float(val)
        except (TypeError, ValueError):
            return None
        scaled_val = round(num * FERT_SCALE, 1)
        scaled[key] = scaled_val
        return scaled_val
    n_val = _scale_field("N_kg_ha")
    p_val = _scale_field("P2O5_kg_ha")
    k_val = _scale_field("K2O_kg_ha")
    if p_val is not None:
        scaled["P205_kg_ha"] = p_val
    if k_val is not None:
        scaled["K20_kg_ha"] = k_val
    stage_split = scaled.get("stage_split")
    if isinstance(stage_split, dict):
        for nutrient, phases in stage_split.items():
            if not isinstance(phases, dict):
                continue
            new_phases = {}
            for stage_name, amount in phases.items():
                try:
                    new_phases[stage_name] = round(float(amount) * FERT_SCALE, 1)
                except (TypeError, ValueError):
                    new_phases[stage_name] = amount
            stage_split[nutrient] = new_phases
    return scaled

def fetch_external_fertilizer(location: Optional[str]) -> Dict[str, Any]:
    """Fetch external recommended fertilizer amounts (placeholder + cache + validation).
    Returns keys: N_kg_ha, P2O5_kg_ha, K2O_kg_ha, P205_kg_ha (synonym), K20_kg_ha (synonym), stage_split.
    """
    now = time.time()
    if location in _FERT_CACHE:
        data, ts = _FERT_CACHE[location]
        if now - ts < _FERT_TTL_SECONDS:
            return data | {"source": "fert-cache"}
    # Derive baseline N by simple heuristic: base 180 + location length modulation
    base_N = 180.0 + (len(location or "") % 10) * 2.0
    # 施肥安全下限 / 上限检查
    if base_N < 50:
        base_N = 50.0
    if base_N > 400:
        base_N = 400.0
    P2O5 = round(base_N * 0.45, 1)
    K2O = round(base_N * 0.8, 1)
    stage_ratio = {"基施": 0.40, "分蘖肥": 0.35, "穗肥": 0.25}
    def split(total: float):
        return {k: round(total * r, 1) for k, r in stage_ratio.items()}
    fert = {
        "N_kg_ha": round(base_N, 1),
        "P2O5_kg_ha": P2O5,
        "K2O_kg_ha": K2O,
        "P205_kg_ha": P2O5,  # synonyms
        "K20_kg_ha": K2O,
        "stage_split": {
            "N": split(base_N),
            "P2O5": split(P2O5),
            "K2O": split(K2O),
        },
        "ratio": stage_ratio,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    scaled_fert = _scale_fertilizer_payload(fert)
    _FERT_CACHE[location or ""] = (scaled_fert, now)
    return scaled_fert | {"source": "fert-computed"}


def _build_dev_daily_series(startdate: date, enddate: date) -> list[dict]:
    """开发/测试用：生成确定性的 daily 序列（带 date），用于让本地 demo/测试跑通。

    注意：这里输出同样的“日尺度基础气象字段”结构，供后续水分/GDD/LAI 计算使用。
    """
    out: list[dict] = []
    cur = startdate
    i = 0
    while cur <= enddate:
        tmean = _DEFAULT_WEATHER["avg_temp_C"] + ((i % 7) - 3) * 0.4
        tmin = tmean - 2.0
        tmax = tmean + 2.0
        rh = _DEFAULT_WEATHER["avg_rh_percent"] + ((i % 9) - 4) * 0.8
        solar = max(0.0, _DEFAULT_WEATHER["solar_MJ_m2"] + ((i % 5) - 2) * 0.6)
        wind = max(0.0, _DEFAULT_WEATHER["avg_wind_m_s"] + ((i % 6) - 3) * 0.15)
        rain = max(0.0, ((i % 11) - 6) * 1.7)
        out.append({
            "date": cur.isoformat(),
            "tmax_c": round(float(tmax), 2),
            "tmin_c": round(float(tmin), 2),
            "tmean_c": round(float(tmean), 2),
            "rh_mean": round(float(min(100.0, max(0.0, rh))), 1),
            "wind_m_s": round(float(wind), 3),
            "rain_mm": round(float(rain), 3),
            "solar_MJ_m2": round(float(solar), 3),
            "source": "dev-generated-daily",
            "dev_placeholder": True,
            # 兼容字段
            "temp_C": round(float(tmean), 2),
            "rh_percent": round(float(min(100.0, max(0.0, rh))), 1),
        })
        cur += timedelta(days=1)
        i += 1
    return out


def integrate_external_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Allow front-end to inject external data directly under keys externalWeather / externalSoil / externalFertilizer.
    Returns dict with validated weather, soil, fertilizer, and a warnings list.

    关键口径：
    - 若 payload 包含播种/生育期信息（actualSowingDate + growthDays 或 maturityDate），则视为模型会使用 weather.daily，必须提供完整覆盖的真实 daily。
    - 若未提供这些信息，则 weather 仅作为展示占位，可缺 daily。

    严格规则：
    - require_daily=True 且未提供 externalWeather.daily/days[] 时，默认直接报错（不允许自动合成）。
    - 仅当设置环境变量 ALLOW_DEV_PLACEHOLDER_DAILY=1 时，才允许在本地开发/测试生成 deterministic daily。
    """
    warnings: list[str] = []

    # Ensure diagnostics container exists
    diagnostics: dict[str, Any] = {}
    try:
        diagnostics = payload.get('diagnostics') if isinstance(payload, dict) else None
        if not isinstance(diagnostics, dict):
            diagnostics = {}
    except Exception:
        diagnostics = {}

    def _build_weather_digest(
        *,
        provider: str,
        strict_weather: bool,
        require_daily: bool,
        location_used: str | None,
        startdate: date | None,
        enddate: date | None,
        weather_valid: dict,
    ) -> dict:
        daily = weather_valid.get("daily") if isinstance(weather_valid, dict) else None
        first_date = None
        last_date = None
        days_count = None
        if isinstance(daily, list) and daily:
            try:
                first_date = str((daily[0] or {}).get("date"))
                last_date = str((daily[-1] or {}).get("date"))
                days_count = len(daily)
            except Exception:
                pass
        return {
            "provider": provider,
            "strict_weather": bool(strict_weather),
            "require_daily": bool(require_daily),
            "location_used": location_used,
            "requested_range": {
                "start": startdate.isoformat() if isinstance(startdate, date) else None,
                "end": enddate.isoformat() if isinstance(enddate, date) else None,
                "buffer_days": WEATHER_COVERAGE_BUFFER_DAYS,
            },
            "daily": {
                "count": days_count,
                "first_date": first_date,
                "last_date": last_date,
                "fields_present": {
                    "tmax_c": bool(isinstance(daily, list) and daily and (daily[0] or {}).get("tmax_c") is not None),
                    "tmin_c": bool(isinstance(daily, list) and daily and (daily[0] or {}).get("tmin_c") is not None),
                    "solar_MJ_m2": bool(isinstance(daily, list) and daily and (daily[0] or {}).get("solar_MJ_m2") is not None),
                    "rain_mm": bool(isinstance(daily, list) and daily and (daily[0] or {}).get("rain_mm") is not None),
                    "wind_m_s": bool(isinstance(daily, list) and daily and (daily[0] or {}).get("wind_m_s") is not None),
                },
            },
        }

    # --- strict weather mode ---
    options = payload.get("options") if isinstance(payload, dict) else None
    strict_weather = False
    try:
        if isinstance(options, dict):
            strict_weather = bool(options.get("strict_weather") or options.get("strictWeather"))
        else:
            strict_weather = bool(payload.get("strict_weather") or payload.get("strictWeather"))
    except Exception:
        strict_weather = False

    # --- weather expected range ---
    require_daily = False
    try:
        sowing = payload.get("actualSowingDate") or payload.get("sowingDate")
        total_days = payload.get("growthDays") or payload.get("total_days") or payload.get("totalDays")
        maturity = payload.get("maturityDate")
        if sowing and (total_days or maturity):
            require_daily = True
    except Exception:
        require_daily = False

    if strict_weather:
        # strict_weather implies daily is required and must be fetched from VisualCrossing
        require_daily = True

        # 提前做依赖检查：避免跑到 provider.fetch() 才报“API key 未配置”，导致排障信息缺失。
        vc_key = os.getenv("VISUAL_CROSSING_API_KEY", "").strip()
        if not vc_key:
            raise ExternalDataError(
                "WEATHER_ERROR: strict_weather=true 需要 VisualCrossing。"
                "请配置 WEATHER_PROVIDER=visualcrossing 且设置 VISUAL_CROSSING_API_KEY。"
            )

    if require_daily:
        sowing_dt = _parse_iso_date(payload.get("actualSowingDate") or payload.get("sowingDate"), "actualSowingDate")
        if payload.get("maturityDate"):
            maturity_dt = _parse_iso_date(payload.get("maturityDate"), "maturityDate")
        else:
            td = int(payload.get("growthDays") or payload.get("total_days") or payload.get("totalDays") or 0)
            if td <= 0:
                raise ExternalDataError("growthDays/totalDays 缺失，无法校验 weather.daily 覆盖范围")
            maturity_dt = sowing_dt + timedelta(days=td)
        startdate = sowing_dt
        enddate = maturity_dt + timedelta(days=WEATHER_COVERAGE_BUFFER_DAYS)
    else:
        startdate = None
        enddate = None

    front_weather = payload.get("externalWeather")
    weather_location_used: str | None = None
    if strict_weather:
        # Strict: ignore any frontend-injected weather; must fetch from VisualCrossing provider
        if startdate is None or enddate is None:
            raise ExternalDataError("WEATHER_ERROR: startdate/enddate 缺失，无法请求外部天气")

        # Strict weather: prefer explicit lat/lon (avoid geocoding ambiguity).
        # For backward-compatibility with some tests/dev payloads, allow falling back to location
        # when it is already a 'lat,lon' string.
        loc = None
        lat = payload.get("latitude")
        lon = payload.get("longitude")
        if lat is not None and lon is not None:
            try:
                loc = f"{float(lat)},{float(lon)}"
            except Exception:
                raise ExternalDataError("WEATHER_ERROR: latitude/longitude 必须为数值")
        else:
            loc_str = payload.get("location")
            if isinstance(loc_str, str) and "," in loc_str:
                # do a light numeric check
                try:
                    a, b = [x.strip() for x in loc_str.split(",", 1)]
                    loc = f"{float(a)},{float(b)}"
                except Exception:
                    loc = None

        if not loc:
            raise ExternalDataError("WEATHER_ERROR: strict_weather=true 需要提供 latitude/longitude")

        provider = get_weather_provider(provider_name="visualcrossing")
        # 更稳的 provider 校验：优先检查 provider.name，其次回退到类名字符串（兼容旧实现）
        provider_name = getattr(provider, "name", None)
        provider_name = str(provider_name).lower() if isinstance(provider_name, str) else None
        if provider is None or (provider_name not in ("visualcrossing", "vc") and provider.__class__.__name__ != "VisualCrossingProvider"):
            raise ExternalDataError(
                "WEATHER_ERROR: strict_weather=true 但 WEATHER_PROVIDER 未配置为 visualcrossing"
            )

        weather_location_used = loc

        try:
            raw = provider.fetch(WeatherQuery(location=str(loc), start=startdate, end=enddate))
            weather_valid, w_warn = validate_weather(raw, require_daily=True, startdate=startdate, enddate=enddate)
            warnings.extend(w_warn)
        except Exception as e:
            raise ExternalDataError(f"WEATHER_ERROR: 外部天气服务获取失败: {e}")
    elif isinstance(front_weather, dict):
        try:
            weather_valid, w_warn = validate_weather(
                front_weather,
                require_daily=require_daily,
                startdate=startdate,
                enddate=enddate,
            )
            warnings.extend(w_warn)
            # best-effort: annotate location used for auditing
            weather_location_used = str(payload.get("location") or payload.get("decisionField") or payload.get("city") or "") or None
        except Exception as e:
            if require_daily:
                # Non-strict but require_daily: if provider is configured, prefer real-time fetch.
                provider = get_weather_provider()
                if provider is not None and (
                    str(getattr(provider, "name", "")).lower() in ("visualcrossing", "vc")
                    or provider.__class__.__name__ == "VisualCrossingProvider"
                ) and startdate and enddate:
                    # Prefer lat/lon when present; else allow location if it's already 'lat,lon'
                    loc = None
                    lat = payload.get("latitude")
                    lon = payload.get("longitude")
                    if lat is not None and lon is not None:
                        try:
                            loc = f"{float(lat)},{float(lon)}"
                        except Exception:
                            loc = None
                    if not loc:
                        loc_str = payload.get("location")
                        if isinstance(loc_str, str) and "," in loc_str:
                            try:
                                a, b = [x.strip() for x in loc_str.split(",", 1)]
                                loc = f"{float(a)},{float(b)}"
                            except Exception:
                                loc = None
                    if not loc:
                        # Keep original validation error for compatibility
                        raise

                    weather_location_used = loc
                    raw = provider.fetch(WeatherQuery(location=str(loc), start=startdate, end=enddate))
                    weather_valid, w_warn = validate_weather(raw, require_daily=True, startdate=startdate, enddate=enddate)
                    warnings.extend(w_warn)
                    warnings.append("WEATHER_INFO: frontend weather rejected; using VisualCrossing daily instead")
                else:
                    # 硬规则：不允许 fallback
                    raise
            else:
                # non-critical: fallback to defaults
                weather_valid, w_warn = validate_weather(_DEFAULT_WEATHER, require_daily=False)
                warnings.extend(w_warn)
    else:
        if require_daily:
            # Prefer merged pipeline when lat/lon is available: Open-Meteo primary + VC backfill.
            loc_for_weather = None
            lat = payload.get("latitude")
            lon = payload.get("longitude")
            if lat is not None and lon is not None:
                try:
                    loc_for_weather = f"{float(lat)},{float(lon)}"
                except Exception:
                    loc_for_weather = None
            if not loc_for_weather:
                loc_str = payload.get("location")
                if isinstance(loc_str, str) and "," in loc_str:
                    try:
                        a, b = [x.strip() for x in loc_str.split(",", 1)]
                        loc_for_weather = f"{float(a)},{float(b)}"
                    except Exception:
                        loc_for_weather = None

            if loc_for_weather and startdate is not None and enddate is not None:
                weather_location_used = loc_for_weather
                try:
                    weather_valid = _fetch_weather_daily_merged(
                        loc=str(loc_for_weather),
                        startdate=startdate,
                        enddate=enddate,
                        warnings=warnings,
                    )
                except Exception as e:
                    # If merged pipeline fails, fall back to legacy provider flow.
                    warnings.append(f"WEATHER_WARN: 合并天气流程失败，已回退旧流程：{e}")
                    provider = get_weather_provider()
                    if provider is None:
                        raise
                    try:
                        raw = provider.fetch(WeatherQuery(location=str(loc_for_weather), start=startdate, end=enddate))
                        weather_valid, w_warn = validate_weather(raw, require_daily=True, startdate=startdate, enddate=enddate)
                        warnings.extend(w_warn)
                    except Exception as e2:
                        # 非 strict：允许在网络/代理失败时继续（返回确定性 placeholder daily），避免测试/离线环境不稳定。
                        if not strict_weather and startdate is not None and enddate is not None:
                            vc_key = os.getenv("VISUAL_CROSSING_API_KEY", "").strip()
                            if vc_key:
                                vc_provider = get_weather_provider(provider_name="visualcrossing")
                                raw = vc_provider.fetch(WeatherQuery(location=str(loc_for_weather), start=startdate, end=enddate))
                                weather_valid, w_warn = validate_weather(raw, require_daily=True, startdate=startdate, enddate=enddate)
                                warnings.extend(w_warn)
                                warnings.append("WEATHER_WARN: Open-Meteo 失败；已用 VisualCrossing 兜底")
                            elif _allow_dev_placeholder_daily():
                                base = fetch_external_weather(payload.get("location"))
                                base["daily"] = _build_dev_daily_series(startdate, enddate)
                                base["source"] = "dev-generated-daily"
                                weather_valid, _ = validate_weather(base, require_daily=True, startdate=startdate, enddate=enddate)
                                warnings.append("WEATHER_WARN: Open-Meteo 请求失败且未配置 VC key；已使用开发模式逐日天气")
                            else:
                                raise ExternalDataError("WEATHER_ERROR: 真实逐日天气不可用，且未开启 ALLOW_DEV_PLACEHOLDER_DAILY")
                        else:
                            raise
            else:
                # 没有经纬度：严格按规则处理（默认不允许合成 daily，除非明确允许 dev placeholder）
                if _allow_dev_placeholder_daily() and startdate is not None and enddate is not None:
                    base = fetch_external_weather(payload.get("location"))
                    base["daily"] = _build_dev_daily_series(startdate, enddate)
                    base["source"] = "dev-generated-daily"
                    weather_valid, _ = validate_weather(base, require_daily=True, startdate=startdate, enddate=enddate)
                    warnings.append("WEATHER_WARN: 未提供经纬度；已使用开发模式确定性逐日天气")
                else:
                    raise ExternalDataError("WEATHER_ERROR: require_daily=True 且未提供 latitude/longitude 或 location=lat,lon，无法从外部天气服务拉取")
        else:
            weather_valid = fetch_external_weather(payload.get("location"))
            weather_location_used = str(payload.get("location") or "") or None

    front_soil = payload.get("externalSoil")
    if isinstance(front_soil, dict):
        try:
            soil_valid, s_warn = validate_soil(front_soil)
            warnings.extend(s_warn)
        except Exception as e:
            warnings.append(f"SOIL_ERROR: {e}; fallback placeholder")
            soil_valid = fetch_external_soil(payload.get("location"))
    else:
        soil_valid = fetch_external_soil(payload.get("location"))

    front_fert = payload.get("externalFertilizer")
    manual_scale = False
    manual_scale_hint = None
    if isinstance(front_fert, dict):
        # 明确的口径声明（避免误缩放/重复缩放）:
        # - legacy_x15: 历史按 15 倍存储，需要缩放到真值 kg/ha
        # - kg_ha: 已是真值，禁止再次缩放
        manual_scale_hint = front_fert.get("fertilizer_units") or front_fert.get("units") or front_fert.get("scale")
        if isinstance(manual_scale_hint, str):
            manual_scale_hint = manual_scale_hint.strip().lower()

        # allow alias input keys
        n_in = front_fert.get("N_kg_ha")
        p_in = front_fert.get("P2O5_kg_ha")
        if p_in is None:
            p_in = front_fert.get("P205_kg_ha")
        k_in = front_fert.get("K2O_kg_ha")
        if k_in is None:
            k_in = front_fert.get("K20_kg_ha")

        # Basic numeric sanity; fall back if invalid
        try:
            Nv = _validate_numeric("N_kg_ha", n_in, 0)
            Pv = _validate_numeric("P2O5_kg_ha", p_in, 0)
            Kv = _validate_numeric("K2O_kg_ha", k_in, 0)

            fert_valid = {
                "N_kg_ha": Nv,
                "P2O5_kg_ha": Pv,
                "K2O_kg_ha": Kv,
                # 兼容输入：允许 typo/别名，但不再把它们作为“对外扩散字段”写回输出
                "stage_split": front_fert.get("stage_split") or {},
                "ratio": front_fert.get("ratio") or {},
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "source": front_fert.get("source", "frontend"),
                "fertilizer_units": (manual_scale_hint if manual_scale_hint else "kg_ha"),
                # 便于排障：写出历史口径倍率（只要涉及 externalFertilizer，就始终提供）
                "legacy_multiplier": LEGACY_FERT_MULTIPLIER,
            }

            # 只有当明确声明是 legacy_x15 时才缩放。
            if manual_scale_hint in ("legacy_x15", "x15", "15x", "legacy"):
                manual_scale = True
            else:
                manual_scale = False

            if manual_scale_hint in (None, "", "kg_ha", "kgha"):
                # 不报错，仅提示：默认按真值处理
                warnings.append("FERT_INFO: externalFertilizer 未声明旧口径，默认按 kg/ha 真值处理（未缩放）")
        except Exception as e:
            warnings.append(f"FERT_ERROR: {e}; fallback placeholder")
            fert_valid = fetch_external_fertilizer(payload.get("location"))
            manual_scale = False
    else:
        fert_valid = fetch_external_fertilizer(payload.get("location"))

    if manual_scale:
        fert_valid = _scale_fertilizer_payload(fert_valid)
        try:
            fert_valid["fertilizer_units"] = "kg_ha"  # 缩放后已是真值
            fert_valid["legacy_multiplier"] = LEGACY_FERT_MULTIPLIER
            warnings.append("FERT_WARN: externalFertilizer 声明 legacy_x15，已执行 ×(1/15) 缩放到 kg/ha 真值")
        except Exception:
            pass

    # 在返回中附加 wind 与 rain 汇总便于后续应激分析
    if isinstance(weather_valid.get("daily"), list) and weather_valid.get("daily"):
        weather_valid["wind_mean_m_s"] = round(sum(d.get("wind_m_s", 0) for d in weather_valid.get("daily", [])) / max(1, len(weather_valid.get("daily", []))), 2)
        weather_valid["rain_total_mm"] = round(sum(d.get("rain_mm", 0) for d in weather_valid.get("daily", [])), 1)
    else:
        weather_valid["wind_mean_m_s"] = weather_valid.get("avg_wind_m_s", _DEFAULT_WEATHER["avg_wind_m_s"])
        weather_valid["rain_total_mm"] = weather_valid.get("total_rain_mm", _DEFAULT_WEATHER["total_rain_mm"])

    # --- NEW soil test integration ---
    soil_test_payload = payload.get("externalSoilTest") or payload.get("soilTest")
    if isinstance(soil_test_payload, dict):
        ap = soil_test_payload.get("available_p_mg_per_kg")
        ak = soil_test_payload.get("available_k_mg_per_kg")
        ahn = soil_test_payload.get("alkali_hydrolyzable_n_mg_per_kg")
        try:
            soil_test_valid = {
                "alkali_hydrolyzable_n_mg_per_kg": float(ahn) if ahn is not None else None,
                "available_p_mg_per_kg": float(ap) if ap is not None else None,
                "available_k_mg_per_kg": float(ak) if ak is not None else None,
                "source": soil_test_payload.get("source", "frontend"),
            }
        except Exception:
            soil_test_valid = {"source": "invalid_frontend"}
    else:
        soil_test_valid = fetch_external_soil_test(payload.get("location"))

    # --- Weather digest for UI/debug ---
    provider_name = "unknown"
    try:
        if strict_weather:
            provider_name = "visualcrossing"
        else:
            src = str(weather_valid.get("source") or "").strip().lower()
            if "openmeteo" in src:
                provider_name = "openmeteo"
            elif "visualcrossing" in src or src == "vc":
                provider_name = "visualcrossing"
            elif src:
                provider_name = src
            else:
                # fallback to env only for backwards compat / debug (not used for logic)
                provider_name = os.getenv("WEATHER_PROVIDER", "").strip().lower() or "none"
    except Exception:
        provider_name = os.getenv("WEATHER_PROVIDER", "").strip().lower() or "none"

    weather_valid["digest"] = _build_weather_digest(
        provider=provider_name,
        strict_weather=strict_weather,
        require_daily=require_daily,
        location_used=weather_location_used,
        startdate=startdate,
        enddate=enddate,
        weather_valid=weather_valid,
    )

    # When weather fetch/validation runs, fill diagnostics.weather.*
    # - diagnostics.weather.used_fallback: bool
    # - diagnostics.weather.fallback_reason: str
    # - diagnostics.weather.provider: real provider name or "fallback" (never empty/unknown)
    try:
        if isinstance(weather_valid, dict):
            src = str(weather_valid.get("source") or "").strip().lower()

            # True fallback cases: placeholder-cache/dev-generated daily
            if ("placeholder" in src) or ("dev-generated" in src):
                diagnostics["weather"] = {
                    "used_fallback": True,
                    "fallback_reason": "provider unavailable or missing lat/lon; using fallback weather",
                    "provider": "fallback",
                }
            elif strict_weather:
                diagnostics["weather"] = {
                    "used_fallback": False,
                    "fallback_reason": "",
                    "provider": "visualcrossing",
                }
            elif "openmeteo" in src:
                diagnostics["weather"] = {
                    "used_fallback": False,
                    "fallback_reason": "",
                    "provider": "openmeteo",
                }
            elif "visualcrossing" in src or src == "vc":
                diagnostics["weather"] = {
                    "used_fallback": False,
                    "fallback_reason": "",
                    "provider": "visualcrossing",
                }
            else:
                diagnostics["weather"] = {
                    "used_fallback": True,
                    "fallback_reason": f"unrecognized weather source: {src or 'empty'}",
                    "provider": "fallback",
                }
        else:
            diagnostics["weather"] = {
                "used_fallback": True,
                "fallback_reason": "invalid weather data",
                "provider": "fallback",
            }
    except Exception:
        diagnostics["weather"] = {
            "used_fallback": True,
            "fallback_reason": "diagnostics error",
            "provider": "fallback",
        }

    return {
        "weather": weather_valid,
        "soil": soil_valid,
        "soil_test": soil_test_valid,
        "fertilizer": fert_valid,
        "targets": {},
        "warnings": warnings,
    }


# --- Open-Meteo mapping & merge helpers ---

def _date_range(start: date, end: date) -> list[date]:
    cur = start
    out: list[date] = []
    while cur <= end:
        out.append(cur)
        cur += timedelta(days=1)
    return out


def _map_open_meteo_to_internal_daily(raw: dict, *, startdate: date, enddate: date) -> list[dict]:
    """将 Open-Meteo 响应映射到内部 daily 结构（优先 daily 字段，不足则用 hourly 聚合补齐）。"""
    daily = raw.get("daily") if isinstance(raw, dict) else None
    hourly = raw.get("hourly") if isinstance(raw, dict) else None

    by_date: dict[str, dict] = {}

    # 1) Use Open-Meteo daily vars first
    if isinstance(daily, dict) and isinstance(daily.get("time"), list):
        times = daily.get("time")
        tmax = daily.get("temperature_2m_max")
        tmin = daily.get("temperature_2m_min")
        rain = daily.get("precipitation_sum")
        wind_max = daily.get("windspeed_10m_max")
        sw_sum = daily.get("shortwave_radiation_sum")

        for i, ds in enumerate(times):
            if not ds:
                continue
            try:
                dd = date.fromisoformat(str(ds))
            except Exception:
                continue
            if dd < startdate or dd > enddate:
                continue

            def _at(arr, default=None):
                try:
                    return arr[i]
                except Exception:
                    return default

            tmax_i = _at(tmax)
            tmin_i = _at(tmin)
            tmean_i = None
            try:
                if tmax_i is not None and tmin_i is not None:
                    tmean_i = (float(tmax_i) + float(tmin_i)) / 2.0
            except Exception:
                tmean_i = None

            wind_m_s = None
            try:
                wm = _at(wind_max)
                wind_m_s = float(wm) / 3.6 if wm is not None else None
            except Exception:
                wind_m_s = None

            solar_mj = 0.0
            try:
                s = _at(sw_sum)
                solar_mj = float(s) if s is not None else 0.0
            except Exception:
                solar_mj = 0.0

            rain_mm = 0.0
            try:
                r = _at(rain, 0.0)
                rain_mm = float(r) if r is not None else 0.0
            except Exception:
                rain_mm = 0.0

            by_date[dd.isoformat()] = {
                "date": dd.isoformat(),
                "tmax_c": float(tmax_i) if tmax_i is not None else None,
                "tmin_c": float(tmin_i) if tmin_i is not None else None,
                "tmean_c": float(tmean_i) if tmean_i is not None else None,
                "rh_mean": None,
                "wind_m_s": wind_m_s,
                "rain_mm": rain_mm,
                "solar_MJ_m2": solar_mj,
                "source": "openmeteo",
                # compatibility
                "temp_C": float(tmean_i) if tmean_i is not None else None,
                "rh_percent": None,
            }

    # 2) Hourly aggregation to fill missing fields
    if isinstance(hourly, dict) and isinstance(hourly.get("time"), list):
        ht = hourly.get("time")
        htemp = hourly.get("temperature_2m")
        hprecip = hourly.get("precipitation")
        hwind = hourly.get("windspeed_10m")
        hrh = hourly.get("relative_humidity_2m")
        hsw = hourly.get("shortwave_radiation")

        buckets: dict[str, dict[str, list[float]]] = {}
        for i, ts in enumerate(ht):
            if not ts:
                continue
            day_str = str(ts)[:10]
            try:
                dd = date.fromisoformat(day_str)
            except Exception:
                continue
            if dd < startdate or dd > enddate:
                continue
            b = buckets.setdefault(day_str, {"t": [], "p": [], "w": [], "rh": [], "sw": []})
            try:
                if isinstance(htemp, list) and i < len(htemp) and htemp[i] is not None:
                    b["t"].append(float(htemp[i]))
                if isinstance(hprecip, list) and i < len(hprecip) and hprecip[i] is not None:
                    b["p"].append(float(hprecip[i]))
                if isinstance(hwind, list) and i < len(hwind) and hwind[i] is not None:
                    b["w"].append(float(hwind[i]))
                if isinstance(hrh, list) and i < len(hrh) and hrh[i] is not None:
                    b["rh"].append(float(hrh[i]))
                if isinstance(hsw, list) and i < len(hsw) and hsw[i] is not None:
                    b["sw"].append(float(hsw[i]))
            except Exception:
                pass

        for day_str, b in buckets.items():
            rec: dict[str, Any] = by_date.get(day_str) or {"date": day_str, "source": "openmeteo"}
            if b["t"]:
                if rec.get("tmax_c") is None: rec["tmax_c"] = float(max(b["t"]))
                if rec.get("tmin_c") is None: rec["tmin_c"] = float(min(b["t"]))
                if rec.get("tmean_c") is None: rec["tmean_c"] = float(sum(b["t"]) / len(b["t"]))
                rec["temp_C"] = rec.get("tmean_c")
            if b["p"]:
                if rec.get("rain_mm") is None: rec["rain_mm"] = float(sum(b["p"]))
            if b["w"]:
                if rec.get("wind_m_s") is None: rec["wind_m_s"] = float((sum(b["w"]) / len(b["w"])) / 3.6)
            if b["rh"]:
                if rec.get("rh_mean") is None: rec["rh_mean"] = float(sum(b["rh"]) / len(b["rh"]))
                rec["rh_percent"] = rec.get("rh_mean")
            if b["sw"]:
                if rec.get("solar_MJ_m2") is None: rec["solar_MJ_m2"] = float(sum(b["sw"]) * 3600.0 / 1e6)
            rec.setdefault("source", "openmeteo")
            by_date[day_str] = rec

    # 3) Build ordered list
    out: list[dict] = []
    for d in _date_range(startdate, enddate):
        out.append(by_date.get(d.isoformat()) or {"date": d.isoformat(), "source": "openmeteo"})
    return out


def _find_missing_dates(daily: list[dict], *, startdate: date, enddate: date) -> list[date]:
    have = set()
    for d in daily:
        if isinstance(d, dict) and d.get("date"):
            try:
                have.add(date.fromisoformat(str(d.get("date"))))
            except Exception:
                pass
    missing: list[date] = []
    for dd in _date_range(startdate, enddate):
        if dd not in have:
            missing.append(dd)
    return missing


def _merge_daily_fill_from_secondary(primary: list[dict], secondary: list[dict]) -> list[dict]:
    sec = {d.get("date"): d for d in secondary if isinstance(d, dict) and d.get("date")}
    out: list[dict] = []
    for d in primary:
        if not isinstance(d, dict) or not d.get("date"):
            continue
        cur = dict(d)
        alt = sec.get(cur.get("date"))
        if isinstance(alt, dict):
            for k in ("tmax_c","tmin_c","tmean_c","rh_mean","wind_m_s","rain_mm","solar_MJ_m2"):
                if cur.get(k) is None and alt.get(k) is not None:
                    cur[k] = alt.get(k)
            if cur.get("temp_C") is None and cur.get("tmean_c") is not None:
                cur["temp_C"] = cur.get("tmean_c")
        out.append(cur)
    return out


def _fill_missing_daily_fields_by_previous(daily: list[dict]) -> list[dict]:
    filled: list[dict] = []
    prev: dict | None = None
    for d in daily:
        cur = dict(d)
        # essential numeric fields
        for k, default_v in (
            ("tmax_c", None),
            ("tmin_c", None),
            ("tmean_c", None),
            ("rain_mm", 0.0),
            ("wind_m_s", _DEFAULT_WEATHER["avg_wind_m_s"]),
            ("solar_MJ_m2", 0.0),
        ):
            if cur.get(k) is None:
                if prev is not None and prev.get(k) is not None:
                    cur[k] = prev.get(k)
                else:
                    cur[k] = default_v
        if cur.get("tmean_c") is None and cur.get("tmax_c") is not None and cur.get("tmin_c") is not None:
            try:
                cur["tmean_c"] = (float(cur.get("tmax_c")) + float(cur.get("tmin_c"))) / 2.0
            except Exception:
                pass
        cur["temp_C"] = cur.get("tmean_c")
        filled.append(cur)
        prev = cur
    return filled


def _fetch_weather_daily_merged(
    *,
    loc: str,
    startdate: date,
    enddate: date,
    warnings: list[str],
) -> dict:
    """主源 Open-Meteo，缺口由 Visual Crossing 填补，最后做字段补齐与 validate_weather.

    关键约束（用于部署/稳定性）：
    - Open-Meteo 必须使用经纬度（location='lat,lon'）。
      因此外层调用方必须提供 latitude/longitude 或 location="lat,lon"。
    - 默认（非 strict）链路：openmeteo ->（若有 VC key）补缺 -> 合并。
      若无 VC key，则仅 Open-Meteo，并给 warning。

    并发安全：不修改全局环境变量，显式选择 provider。
    """
    # 0) 输入校验：Open-Meteo 只能用 lat,lon
    try:
        a, b = [x.strip() for x in str(loc).split(",", 1)]
        float(a)
        float(b)
    except Exception:
        raise ExternalDataError(
            "WEATHER_ERROR: Open-Meteo 需要经纬度。请传入 latitude/longitude 或 location='lat,lon'。"
        )

    # 1) Open-Meteo first
    om_provider = get_weather_provider(provider_name="openmeteo")
    raw_om = om_provider.fetch(WeatherQuery(location=str(loc), start=startdate, end=enddate))
    om_daily = _map_open_meteo_to_internal_daily(raw_om, startdate=startdate, enddate=enddate)

    missing = _find_missing_dates(om_daily, startdate=startdate, enddate=enddate)

    # 2) If missing dates, fetch VC for missing segments only (optional)
    vc_daily: list[dict] = []
    if missing:
        vc_key = os.getenv("VISUAL_CROSSING_API_KEY", "").strip()
        if vc_key:
            vc_provider = get_weather_provider(provider_name="visualcrossing")

            # consolidate missing dates into ranges to reduce API calls
            missing_sorted = sorted(missing)
            seg_start = missing_sorted[0]
            prev = missing_sorted[0]
            ranges: list[tuple[date, date]] = []
            for dd in missing_sorted[1:]:
                if dd.toordinal() == prev.toordinal() + 1:
                    prev = dd
                    continue
                ranges.append((seg_start, prev))
                seg_start = dd
                prev = dd
            ranges.append((seg_start, prev))

            merged_days: list[dict] = []
            for a, b in ranges:
                try:
                    raw_vc = vc_provider.fetch(WeatherQuery(location=str(loc), start=a, end=b))
                    if isinstance(raw_vc.get("days"), list):
                        merged_days.extend(raw_vc.get("days") or [])
                except Exception as e:
                    warnings.append(f"WEATHER_WARN: VisualCrossing 补缺失败：{e}")

            if merged_days:
                vc_daily = _map_visual_crossing_days_to_daily([d for d in merged_days if isinstance(d, dict)], startdate=startdate)
                warnings.append(f"WEATHER_INFO: Open-Meteo 有缺口，已用 VisualCrossing 补齐 {len(missing)} 天")
        else:
            warnings.append(
                "WEATHER_WARN: Open-Meteo 存在缺口，但未配置 VISUAL_CROSSING_API_KEY；将仅使用 Open-Meteo 输出（缺口字段会用前值/默认值补齐）。"
            )

    # 3) Merge + fill defaults
    merged = om_daily
    if vc_daily:
        merged = _merge_daily_fill_from_secondary(om_daily, vc_daily)

    merged = _fill_missing_daily_fields_by_previous(merged)

    # 4) Validate
    weather_payload = fetch_external_weather(None)
    weather_payload.update({
        "location": loc,
        "source": "openmeteo+vc-merged",
        "daily": merged,
    })
    weather_valid, w_warn = validate_weather(weather_payload, require_daily=True, startdate=startdate, enddate=enddate)
    warnings.extend(w_warn)
    return weather_valid

