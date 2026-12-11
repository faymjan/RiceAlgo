from __future__ import annotations

from typing import Any

from compat_api import register_compat_routes


def bootstrap_compat_routes(app: Any, deps: dict[str, Any]) -> None:
    """Register compatibility routes via an isolated bootstrap module."""
    register_compat_routes(app, deps)

