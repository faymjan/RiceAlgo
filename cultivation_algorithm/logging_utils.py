from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any, Optional

from weather_error_safety import protect_logger, sanitize_text


LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()


def setup_logging() -> None:
    """Configure root logging once.

    We keep it lightweight and dependency-free.
    Format includes request_id when provided via LoggerAdapter.
    """
    root = logging.getLogger()

    # Avoid duplicate handlers when reloading
    if root.handlers:
        return

    class _SafeFormatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            # Only provide a fallback when missing; do NOT set an attribute that could
            # conflict with LoggerAdapter(extra={'request_id': ...}).
            if not hasattr(record, "request_id"):
                record.__dict__["request_id"] = "-"
            return super().format(record)

    root.setLevel(LOG_LEVEL)
    handler = logging.StreamHandler()
    formatter = _SafeFormatter(
        fmt="%(asctime)s %(levelname)s %(name)s request_id=%(request_id)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    handler.setFormatter(formatter)
    root.addHandler(handler)


class JsonLogAdapter(logging.LoggerAdapter):
    """LoggerAdapter that injects request_id and supports JSON payload logging."""

    def process(self, msg, kwargs):
        extra = kwargs.get("extra") or {}
        base = self.extra.copy() if isinstance(self.extra, dict) else {}
        base.update(extra)
        kwargs["extra"] = base
        return msg, kwargs


def new_request_id() -> str:
    return uuid.uuid4().hex


def scrub_payload(payload: Any, *, max_len: int = 2000) -> str:
    """Best-effort payload scrubbing for logs.

    - Keep it as a compact JSON string
    - Truncate to avoid huge logs
    - Do not attempt deep PII detection (domain-specific)
    """
    try:
        s = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        s = str(payload)
    s = sanitize_text(s)
    if len(s) > max_len:
        return s[:max_len] + "...<truncated>"
    return s


class Timer:
    def __init__(self):
        self._t0 = time.perf_counter()

    def ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000.0


def get_logger(name: str, request_id: Optional[str] = None) -> JsonLogAdapter:
    base = protect_logger(logging.getLogger(name))
    return JsonLogAdapter(base, {"request_id": request_id or "-"})


def safe_int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except Exception:
        return default


# -----------------------------------------------------------------------------
# Consolidated: metrics + middleware
# -----------------------------------------------------------------------------

import threading
from dataclasses import dataclass
from typing import Callable

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response


@dataclass
class PathStats:
    count: int = 0
    errors: int = 0
    total_ms: float = 0.0
    max_ms: float = 0.0

    def observe(self, duration_ms: float, is_error: bool) -> None:
        self.count += 1
        if is_error:
            self.errors += 1
        self.total_ms += duration_ms
        if duration_ms > self.max_ms:
            self.max_ms = duration_ms

    @property
    def avg_ms(self) -> float:
        return (self.total_ms / self.count) if self.count else 0.0


class InMemoryMetrics:
    """Tiny in-memory metrics registry (no external deps)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started_at = time.time()
        self._paths: dict[str, PathStats] = {}

    def observe(self, path: str, duration_ms: float, status_code: int | None = None) -> None:
        is_error = bool(status_code and status_code >= 400)
        with self._lock:
            st = self._paths.get(path)
            if st is None:
                st = PathStats()
                self._paths[path] = st
            st.observe(duration_ms, is_error=is_error)

    def snapshot(self) -> dict:
        with self._lock:
            paths = {
                p: {
                    "count": st.count,
                    "errors": st.errors,
                    "avg_ms": round(st.avg_ms, 2),
                    "max_ms": round(st.max_ms, 2),
                }
                for p, st in self._paths.items()
            }
        return {
            "uptime_s": int(time.time() - self._started_at),
            "paths": paths,
        }


METRICS = InMemoryMetrics()


class RequestContextLoggingMiddleware(BaseHTTPMiddleware):
    """Adds request_id, logs request/response summary, and exposes X-Request-Id header."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        request_id = request.headers.get("X-Request-Id") or new_request_id()
        request.state.request_id = request_id

        logger = get_logger("api", request_id=request_id)
        t = Timer()

        try:
            logger.info(
                "request_start method=%s path=%s query=%s",
                request.method,
                request.url.path,
                request.url.query,
            )
        except Exception:
            pass

        try:
            response = await call_next(request)
        except Exception as e:
            logger.exception("request_error path=%s err=%s", request.url.path, e)
            raise

        try:
            response.headers["X-Request-Id"] = request_id
        except Exception:
            pass

        duration_ms = t.ms()
        try:
            METRICS.observe(request.url.path, duration_ms, status_code=getattr(response, "status_code", None))
        except Exception:
            pass

        extra_kv = ""
        try:
            variety = getattr(request.state, "planting_variety", None)
            target = getattr(request.state, "target_yield", None)
            if variety is not None:
                extra_kv += f" variety={variety}"
            if target is not None:
                extra_kv += f" targetYield={target}"
        except Exception:
            extra_kv = ""

        logger.info(
            f"request_end method=%s path=%s status=%s duration_ms=%.2f{extra_kv}",
            request.method,
            request.url.path,
            getattr(response, "status_code", "-"),
            duration_ms,
        )
        return response


async def extract_payload_for_logging(request: Request):
    """Optional helper: read JSON payload once and attach to state for downstream use."""
    try:
        data = await request.json()
        request.state.payload_summary = scrub_payload(data)
        return data
    except Exception:
        return None

