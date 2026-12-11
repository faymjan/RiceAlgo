"""Production-safe acquisition boundary for Satellite rasters.

This module deliberately contains network and cache concerns only.  The
prescription computation receives ordinary local GeoTIFF paths and therefore
does not need a network, a proxy, or knowledge of a STAC provider.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit, urlunsplit

import rasterio
import requests

from config import PrescriptionError, get_tmp_root


PROVIDER_ID = "element84-earth-search"
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_thread_locks: dict[str, threading.Lock] = {}
_thread_locks_guard = threading.Lock()


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


def public_source_reference(href: str) -> str:
    """Never persist credentials, URL queries/fragments, or local paths."""
    try:
        parts = urlsplit(str(href))
        if parts.scheme in {"http", "https"} and parts.hostname:
            host = parts.hostname
            if parts.port:
                host += ":" + str(parts.port)
            return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except ValueError:
        pass
    return ""


def safe_provider_detail(exc: Exception) -> str:
    # Deliberately do not stringify transport exceptions: they contain signed URLs.
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return "provider=" + PROVIDER_ID + "; category=" + type(exc).__name__ + ("; http_status=" + str(int(status)) if isinstance(status, int) else "")


def _cache_root() -> Path:
    configured = str(os.environ.get("SATELLITE_CACHE_ROOT", "")).strip()
    root = Path(configured) if configured else get_tmp_root() / "satellite_asset_cache"
    root.mkdir(parents=True, exist_ok=True)
    return root


def cache_ready() -> bool:
    try:
        return _cache_root().is_dir()
    except OSError:
        return False


def _prune_cache(*, keep: Path) -> None:
    """Bound cache growth by size; completed results retain their own source clip."""
    try:
        limit = _env_int("SATELLITE_CACHE_LIMIT_BYTES", 50 * 1024 * 1024 * 1024)
        entries = [p for p in _cache_root().iterdir() if p.is_dir() and (p / "manifest.json").is_file()]
        sized = []
        for entry in entries:
            size = sum(p.stat().st_size for p in entry.rglob("*") if p.is_file())
            sized.append((entry.stat().st_mtime, entry, size))
        total = sum(size for _, _, size in sized)
        for _, entry, size in sorted(sized):
            if total <= limit:
                break
            if entry == keep or entry.with_suffix(".lock").exists():
                continue
            shutil.rmtree(entry, ignore_errors=True)
            total -= size
    except Exception:
        # Cache retention must never turn a successful acquisition into a failure.
        return


def _identity(*, provider: str, scene_id: str, asset_id: str, acquired_at: str, href: str) -> str:
    value = json.dumps(
        {"provider": provider, "scene_id": scene_id, "asset_id": asset_id,
         "acquired_at": acquired_at, "href": public_source_reference(href) or str(href)}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _validate_raster(path: Path) -> dict[str, Any]:
    try:
        with rasterio.open(path) as dataset:
            if dataset.count < 1 or dataset.width < 1 or dataset.height < 1:
                raise ValueError("empty raster")
            return {
                "crs": str(dataset.crs) if dataset.crs else "",
                "bounds": [float(v) for v in dataset.bounds],
                "resolution": [float(v) for v in dataset.res],
                "nodata": dataset.nodata,
                "band_count": int(dataset.count),
                "scales": [float(v) for v in dataset.scales],
                "offsets": [float(v) for v in dataset.offsets],
            }
    except Exception as exc:
        raise PrescriptionError("SATELLITE_CACHE_INVALID", "卫星影像缓存不完整或无法读取，已阻止计算并将重新获取。", detail=safe_provider_detail(exc)) from None


@contextmanager
def _single_flight(lock_path: Path) -> Iterator[None]:
    """Cross-process best-effort lock; lock creation is atomic on local disks."""
    with _thread_locks_guard:
        local = _thread_locks.setdefault(str(lock_path), threading.Lock())
    with local:
        deadline = time.monotonic() + _env_int("SATELLITE_CACHE_LOCK_TIMEOUT_SEC", 300)
        fd: int | None = None
        while fd is None:
            try:
                fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    if time.time() - lock_path.stat().st_mtime > _env_int("SATELLITE_CACHE_LOCK_STALE_SEC", 1800):
                        lock_path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() >= deadline:
                    raise PrescriptionError("SATELLITE_DOWNLOAD_FAILED", "卫星影像准备超时，请稍后重试。")
                time.sleep(0.2)
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
            yield
        finally:
            os.close(fd)
            lock_path.unlink(missing_ok=True)


def _load_valid(entry: Path, expected: dict[str, Any]) -> dict[str, Any] | None:
    raster = entry / "asset.tif"
    manifest_path = entry / "manifest.json"
    if not raster.is_file() or not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        required = {"provider", "scene_id", "asset_id", "acquired_at", "href", "checksum_sha256", "cached_at", "raster"}
        if manifest.get("manifest_version") != 2 or not required.issubset(manifest) or any(manifest[k] != expected[k] for k in ("provider", "scene_id", "asset_id", "acquired_at", "href")):
            return None
        if _sha256(raster) != manifest["checksum_sha256"]:
            return None
        _validate_raster(raster)
        manifest["local_path"] = str(raster)
        manifest["source_mode"] = "CACHE"
        return manifest
    except Exception:
        return None


def _download(url: str, staging: Path) -> tuple[str, int]:
    timeout = (_env_int("SATELLITE_CONNECT_TIMEOUT_SEC", 15), _env_int("SATELLITE_DOWNLOAD_TIMEOUT_SEC", 180))
    attempts = min(5, _env_int("SATELLITE_ACQUISITION_RETRIES", 3))
    max_bytes = _env_int("SATELLITE_DOWNLOAD_MAX_BYTES", 1_500_000_000)
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            with requests.get(url, stream=True, timeout=timeout) as response:
                if response.status_code in _RETRYABLE_STATUS:
                    raise requests.HTTPError(f"retryable HTTP {response.status_code}", response=response)
                if response.status_code in {401, 403}:
                    raise PrescriptionError("SATELLITE_ASSET_UNAVAILABLE", "卫星影像资源当前不可访问。", detail="http_status=" + str(response.status_code))
                if response.status_code >= 400:
                    raise PrescriptionError("SATELLITE_ASSET_UNAVAILABLE", "Satellite asset unavailable.", detail="http_status=" + str(response.status_code))
                response.raise_for_status()
                total = 0
                with staging.open("wb") as target:
                    for block in response.iter_content(chunk_size=1024 * 1024):
                        if not block:
                            continue
                        total += len(block)
                        if total > max_bytes:
                            raise PrescriptionError("SATELLITE_DOWNLOAD_FAILED", "卫星影像文件超过部署允许的大小上限。")
                        target.write(block)
                return str(response.headers.get("ETag", "")).strip('"'), total
        except PrescriptionError:
            raise
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(min(2 ** attempt, 4))
                continue
            break
        except requests.RequestException as exc:
            last_error = exc
            break
    raise PrescriptionError("SATELLITE_DOWNLOAD_FAILED", "卫星数据服务暂时不可用，处方计算尚未开始。已有缓存影像仍可正常使用。", detail=safe_provider_detail(last_error) if last_error is not None else "download failed") from None


class SatelliteProvider:
    """Minimal provider contract.  Additional providers can implement this shape."""
    provider_id: str

    def search_scene(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover - protocol
        raise NotImplementedError

    def resolve_assets(self, item: Any) -> dict[str, Any]:  # pragma: no cover - protocol
        raise NotImplementedError

    def fetch_metadata(self, url: str) -> dict[str, str]:  # pragma: no cover - protocol
        raise NotImplementedError

    def materialize_asset(self, **kwargs: Any) -> dict[str, Any]:  # pragma: no cover - protocol
        raise NotImplementedError

    def health(self) -> dict[str, Any]:  # pragma: no cover - protocol
        raise NotImplementedError


class Element84EarthSearchProvider(SatelliteProvider):
    provider_id = PROVIDER_ID

    def search_scene(self, catalog: Any, **kwargs: Any) -> Any:
        return catalog.search(**kwargs)

    def resolve_assets(self, item: Any) -> dict[str, Any]:
        return dict(getattr(item, "assets", {}) or {})

    def fetch_metadata(self, url: str) -> dict[str, str]:
        try:
            response = requests.head(url, allow_redirects=True, timeout=(_env_int("SATELLITE_CONNECT_TIMEOUT_SEC", 15), _env_int("SATELLITE_METADATA_TIMEOUT_SEC", 30)))
            response.raise_for_status()
            return {"etag": str(response.headers.get("ETag", "")).strip('"'), "content_length": str(response.headers.get("Content-Length", ""))}
        except requests.RequestException as exc:
            raise PrescriptionError("SATELLITE_ASSET_UNAVAILABLE", "卫星影像资源当前不可访问。", detail=safe_provider_detail(exc)) from None

    def materialize_asset(self, *, scene_id: str, asset_id: str, href: str, acquired_at: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        expected = {"provider": self.provider_id, "scene_id": str(scene_id), "asset_id": str(asset_id), "acquired_at": str(acquired_at), "href": public_source_reference(href) or "local-asset:" + hashlib.sha256(str(href).encode()).hexdigest()}
        entry = _cache_root() / _identity(**expected)
        cached = _load_valid(entry, expected)
        if cached:
            return cached
        entry.parent.mkdir(parents=True, exist_ok=True)
        with _single_flight(entry.with_suffix(".lock")):
            cached = _load_valid(entry, expected)
            if cached:
                return cached
            stage = entry.with_name(entry.name + ".staging-" + hashlib.sha256(os.urandom(16)).hexdigest()[:10])
            stage.mkdir(parents=True, exist_ok=False)
            try:
                staged = stage / "asset.tif.part"
                source_path = Path(href)
                is_remote = urlsplit(href).scheme in {"http", "https"}
                if not is_remote and source_path.is_file():
                    shutil.copy2(source_path, staged)
                    etag, size = "", staged.stat().st_size
                elif is_remote:
                    etag, size = _download(href, staged)
                else:
                    raise PrescriptionError("SATELLITE_ASSET_UNAVAILABLE", "Satellite asset source must be an existing authorized file or HTTP(S) resource.")
                raster_meta = _validate_raster(staged)
                final_raster = stage / "asset.tif"
                os.replace(staged, final_raster)
                manifest = {**expected, "etag": etag, "content_length": size, "checksum_sha256": _sha256(final_raster),
                            "cached_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "raster": raster_meta,
                            "manifest_version": 2}
                (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True), encoding="utf-8")
                if entry.exists():
                    shutil.rmtree(entry)
                os.replace(stage, entry)
                _prune_cache(keep=entry)
            except Exception:
                shutil.rmtree(stage, ignore_errors=True)
                raise
        loaded = _load_valid(entry, expected)
        if not loaded:
            raise PrescriptionError("SATELLITE_CACHE_INVALID", "卫星影像缓存校验失败，处方计算尚未开始。")
        loaded["source_mode"] = "ONLINE"
        return loaded

    def health(self) -> dict[str, Any]:
        # This is intentionally metadata-only: it never downloads a raster for health checks.
        try:
            response = requests.get(os.environ.get("STAC_API_URL", "https://earth-search.aws.element84.com/v1").rstrip("/") + "/conformance", timeout=(_env_int("SATELLITE_CONNECT_TIMEOUT_SEC", 15), _env_int("SATELLITE_SEARCH_TIMEOUT_SEC", 30)))
            response.raise_for_status()
            payload = response.json()
            search_ready = isinstance(payload, dict) and isinstance(payload.get("conformsTo"), list) and bool(payload["conformsTo"])
        except (requests.RequestException, ValueError):
            search_ready = False
        return {"provider": self.provider_id, "PROVIDER_SEARCH_READY": search_ready,
                "PROVIDER_ASSET_READY": "NOT_PROBED", "CACHE_READY": cache_ready()}
