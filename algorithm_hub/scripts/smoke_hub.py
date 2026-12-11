"""Smoke test for Algorithm Hub.

Usage:
    python scripts/smoke_hub.py
    python scripts/smoke_hub.py --base-url http://127.0.0.1:33456

Exit codes:
    0  Hub is healthy (downstream algorithms may be offline — only WARNING printed)
    1  Hub itself is unreachable or unhealthy
"""
from __future__ import annotations

import argparse
import sys
import time
import urllib.error
import urllib.request
import json
from typing import Any


def _get(url: str, timeout: float = 5.0) -> tuple[int, Any, float]:
    """Return (status_code, parsed_json_or_None, latency_ms)."""
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            latency_ms = round((time.monotonic() - t0) * 1000, 1)
            body = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(body), latency_ms
            except Exception:
                return resp.status, None, latency_ms
    except urllib.error.HTTPError as e:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        try:
            body = e.read().decode("utf-8", errors="replace")
            return e.code, json.loads(body), latency_ms
        except Exception:
            return e.code, None, latency_ms
    except Exception:
        latency_ms = round((time.monotonic() - t0) * 1000, 1)
        return 0, None, latency_ms


def _fmt_latency(ms: float | None) -> str:
    return f"{ms}ms" if ms is not None else "N/A"


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test for Algorithm Hub")
    parser.add_argument("--base-url", default="http://127.0.0.1:33456", help="Hub base URL")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    print(f"=== Algorithm Hub Smoke Test ===")
    print(f"Target: {base}\n")

    # ── 1. Hub health ──────────────────────────────────────────────────────────
    status, body, latency = _get(f"{base}/api/health")
    if status == 200:
        print(f"[OK]   Hub /api/health  {_fmt_latency(latency)}")
    else:
        print(f"[FAIL] Hub /api/health  status={status}  latency={_fmt_latency(latency)}")
        print("       Hub is unreachable or unhealthy — aborting.")
        return 1

    # ── 2. /api/services ──────────────────────────────────────────────────────
    status, body, latency = _get(f"{base}/api/services")
    if status != 200 or not isinstance(body, dict):
        print(f"[FAIL] Hub /api/services  status={status}  latency={_fmt_latency(latency)}")
        print("       Cannot read service list — aborting.")
        return 1

    print(f"[OK]   Hub /api/services  {_fmt_latency(latency)}\n")

    services: list[dict[str, Any]] = (body.get("data") or {}).get("services") or []
    summary: dict[str, Any] = (body.get("data") or {}).get("summary") or {}

    # ── 3. Per-algorithm report ───────────────────────────────────────────────
    algo_ids = ["cultivation", "rgb", "uav", "satellite"]
    svc_map = {s.get("id"): s for s in services}

    for algo_id in algo_ids:
        svc = svc_map.get(algo_id)
        if svc is None:
            print(f"[WARN] {algo_id:20s}  not found in /api/services response")
            continue

        svc_status = svc.get("status", "unknown")
        svc_latency = svc.get("latency_ms")
        svc_error = svc.get("error")
        version = (svc.get("version") or {}).get("version") if isinstance(svc.get("version"), dict) else svc.get("version")
        manifest_status = svc.get("manifest_status", "")

        if svc_status == "online":
            tag = "[OK]  "
        else:
            tag = "[WARN]"

        parts = [f"{tag} {algo_id:20s}  status={svc_status}  latency={_fmt_latency(svc_latency)}"]
        if version:
            parts.append(f"version={version}")
        if manifest_status:
            parts.append(f"manifest={manifest_status}")
        if svc_error:
            parts.append(f"error={svc_error!r}")
        print("  ".join(parts))

    # ── 4. Summary ────────────────────────────────────────────────────────────
    total = summary.get("total", len(algo_ids))
    online = summary.get("online", 0)
    offline = summary.get("offline", total - online)
    print(f"\nSummary: {online}/{total} online, {offline} offline")

    if offline > 0:
        print("WARNING: some downstream algorithms are offline — Hub itself is healthy.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
