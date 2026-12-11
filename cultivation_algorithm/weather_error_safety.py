"""Weather error boundaries: never export transport objects or credential URLs."""
from __future__ import annotations

import html
import json
import logging
import os
import re
import traceback
from datetime import datetime, timezone
from urllib.parse import quote, quote_plus, unquote

REDACTED = "[REDACTED]"
_QUERY = re.compile(
    r"(?i)(\b(?:key|api_key|apikey|token|access_token|secret|credential|signature|sig)=)"
    r"[^\s&#\"'<>]*"
)


def sanitize_text(value: object, *, secret: str | None = None) -> str:
    text = str(value)
    # This value stays in memory only. Never retain it on the normalized error.
    credential = secret if secret is not None else os.getenv("VISUAL_CROSSING_API_KEY", "").strip()
    if credential:
        for candidate in {credential, quote(credential, safe=""), quote_plus(credential)}:
            text = text.replace(candidate, REDACTED)
    # Decode URL/JSON/HTML escaping only for messages containing sensitive queries.
    # This also covers a fully encoded URL when no credential is configured.
    decoded = text
    for _ in range(4):
        next_text = html.unescape(unquote(decoded))
        next_text = re.sub(r"\\u00([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), next_text)
        if next_text == decoded:
            break
        decoded = next_text
    if _QUERY.search(decoded) or (credential and credential in decoded):
        text = decoded
    if credential:
        text = text.replace(credential, REDACTED)
    return _QUERY.sub(lambda m: m[1] + REDACTED, text)


def sanitize_payload(value):
    """Copy nested error/result structures without changing numbers or schemas."""
    if isinstance(value, dict):
        return {sanitize_text(k): sanitize_payload(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(v) for v in value]
    return sanitize_text(value) if isinstance(value, str) else value


class SafeWeatherError(Exception):
    def __init__(self, message, *, category="provider", status_code=None,
                 safe_error_code=None, retryable=False, secret=None):
        self.details = {
            "provider": "visualcrossing", "category": sanitize_text(category, secret=secret),
            "status_code": status_code,
            "safe_error_code": sanitize_text(safe_error_code, secret=secret) if safe_error_code is not None else None,
            "sanitized_message": sanitize_text(message, secret=secret),
            "retryable": bool(retryable), "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        super().__init__(json.dumps(self.details, ensure_ascii=False))

    @classmethod
    def from_transport(cls, error, *, secret=None):
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
        if not isinstance(status, int):
            status = None
        return cls(error, category=type(error).__name__, status_code=status,
                   retryable=status is None or status == 429 or status >= 500, secret=secret)


class WeatherLogFilter(logging.Filter):
    """Sanitize at logger origin, including when handlers were already installed."""
    def filter(self, record):
        record.msg = sanitize_text(record.getMessage())
        record.args = ()
        if record.exc_info:
            record.exc_text = sanitize_text("".join(traceback.format_exception(*record.exc_info)))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = sanitize_text(record.exc_text)
        if record.stack_info:
            record.stack_info = sanitize_text(record.stack_info)
        return True


def protect_logger(logger):
    if not any(isinstance(f, WeatherLogFilter) for f in logger.filters):
        logger.addFilter(WeatherLogFilter())
    return logger


def protect_weather_transport_logs():
    # requests uses these loggers for request targets, even before it raises.
    for name in ("urllib3.connectionpool", "urllib3.util.retry", "requests.packages.urllib3.connectionpool"):
        protect_logger(logging.getLogger(name))
