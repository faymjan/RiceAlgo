"""Cloud asset validation and controlled local materialization.

The public platform never accepts an arbitrary client filesystem path.  Input
objects are fetched once into a dedicated staging volume, verified, then handed
to the existing algorithm service through its legacy upload adapter.  This
keeps scientific code unchanged and prevents raster tile loops from depending
on a remote network stream.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import ipaddress
import mimetypes
import os
from pathlib import Path, PurePosixPath
import shutil
import socket
import tempfile
from typing import Any, Iterator, Mapping
from urllib.parse import urljoin, urlsplit, urlunsplit

from .tool_contract_v1 import ToolContractError


_ALLOWED_CONTENT_TYPES = {
    "application/octet-stream",
    "application/geo+json",
    "application/json",
    "application/zip",
    "image/tiff",
    "image/geotiff",
    "image/png",
}
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_LOCAL_PATH_KEYS = {
    "path", "file", "file_path", "filepath", "local_path", "input_path", "output_path",
    "output_dir", "output_directory", "folder", "directory", "storage_uri", "download_path",
}
_OMIT = object()


def _csv_env(name: str) -> tuple[str, ...]:
    return tuple(value.strip().lower() for value in os.environ.get(name, "").split(",") if value.strip())


def redact_uri(value: Any) -> Any:
    """Remove URL userinfo/query/fragment before persistence or logging."""

    if not isinstance(value, str):
        return value
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"}:
        return value
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    return urlunsplit((parsed.scheme.lower(), host + port, parsed.path, "", ""))


def redact_asset_request(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): ("[REDACTED]" if str(key).lower() in {"token", "secret", "signature", "credential"}
                       else redact_asset_request(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_asset_request(item) for item in value]
    if isinstance(value, str):
        return redact_uri(value)
    return value


def _looks_like_client_local_path(value: str, *, key: str = "") -> bool:
    normalized = value.strip().replace("\\", "/")
    lowered = normalized.lower()
    if lowered.startswith("file://") or value.startswith("\\\\"):
        return True
    if len(normalized) > 2 and normalized[1:3] == ":/" and normalized[0].isalpha():
        return True
    key_lower = key.lower()
    path_key = key_lower in _LOCAL_PATH_KEYS or key_lower.endswith(("_path", "_dir", "_folder", "_directory"))
    if normalized.startswith("/") and not normalized.startswith("/artifacts/"):
        return True
    if path_key:
        scheme = urlsplit(normalized).scheme.lower()
        return not normalized.startswith("artifact:") and scheme not in {"asset", "s3", "https"}
    return False


def reject_client_local_paths(value: Any, *, key: str = "") -> None:
    """Reject local path smuggling outside the formal Asset Contract."""
    if isinstance(value, Mapping):
        for child_key, child in value.items():
            reject_client_local_paths(child, key=str(child_key))
    elif isinstance(value, list):
        for child in value:
            reject_client_local_paths(child, key=key)
    elif isinstance(value, str) and _looks_like_client_local_path(value, key=key):
        raise ToolContractError("INVALID_INPUT", "production request 不接受客户端本地路径")


def validate_cloud_request(request: Mapping[str, Any], policy: "AssetPolicy") -> None:
    reject_client_local_paths(request)
    for asset in request.get("inputs") or []:
        if str(asset.get("asset_type") or "").upper() != "STRUCTURED_AGRONOMIC_INPUT":
            validate_cloud_asset(asset, policy)


def sanitize_public_result(value: Any, *, key: str = "") -> Any:
    """Remove internal paths and signed credentials from public result data."""
    if isinstance(value, Mapping):
        output: dict[str, Any] = {}
        for child_key, child in value.items():
            sanitized = sanitize_public_result(child, key=str(child_key))
            if sanitized is not _OMIT:
                output[str(child_key)] = sanitized
        return output
    if isinstance(value, list):
        return [sanitized for child in value if (sanitized := sanitize_public_result(child, key=key)) is not _OMIT]
    if isinstance(value, str):
        if _looks_like_client_local_path(value, key=key):
            return _OMIT
        parsed = urlsplit(value)
        if parsed.scheme.lower() in {"http", "https"}:
            return redact_uri(value)
        if parsed.scheme.lower() in {"file", "s3", "oss", "cos"}:
            return _OMIT
    return value


def _is_forbidden_ip(raw: str) -> bool:
    ip = ipaddress.ip_address(raw)
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _validate_public_host(host: str, *, allowed_hosts: tuple[str, ...]) -> None:
    normalized = host.rstrip(".").lower()
    if not normalized:
        raise ToolContractError("INVALID_INPUT", "asset URL 缺少 host")
    if allowed_hosts and not any(normalized == item or normalized.endswith("." + item) for item in allowed_hosts):
        raise ToolContractError(
            "INVALID_INPUT", "asset URL host 不在 allowlist", detail={"host": normalized}
        )
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(normalized, None, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise ToolContractError("WORKER_UNAVAILABLE", "asset host DNS 解析失败") from exc
    if not addresses or any(_is_forbidden_ip(address) for address in addresses):
        raise ToolContractError("INVALID_INPUT", "asset URL 不得解析到 loopback/private/link-local 地址")


@dataclass(frozen=True)
class AssetPolicy:
    staging_root: Path
    controlled_root: Path
    https_allowed_hosts: tuple[str, ...]
    object_allowed_buckets: tuple[str, ...]
    max_size_bytes: int
    timeout_seconds: float
    redirect_limit: int

    @classmethod
    def from_env(cls) -> "AssetPolicy":
        repository = Path(__file__).resolve().parent.parent
        staging = Path(os.environ.get("PLATFORM_ASSET_STAGING_ROOT", repository / ".runtime" / "platform-assets"))
        controlled = Path(os.environ.get("PLATFORM_CONTROLLED_ASSET_ROOT", repository / ".runtime" / "controlled-assets"))
        return cls(
            staging_root=staging.expanduser().resolve(),
            controlled_root=controlled.expanduser().resolve(),
            https_allowed_hosts=_csv_env("ASSET_HTTPS_ALLOWED_HOSTS"),
            object_allowed_buckets=_csv_env("ASSET_OBJECT_ALLOWED_BUCKETS"),
            max_size_bytes=max(1, int(os.environ.get("ASSET_MAX_SIZE_BYTES", str(8 * 1024**3)))),
            timeout_seconds=max(1.0, float(os.environ.get("ASSET_FETCH_TIMEOUT_SECONDS", "120"))),
            redirect_limit=max(0, min(5, int(os.environ.get("ASSET_REDIRECT_LIMIT", "2")))),
        )


def validate_cloud_asset(asset: Mapping[str, Any], policy: AssetPolicy) -> tuple[str, str]:
    reference = asset.get("reference") or asset.get("uri") or asset.get("object_ref")
    if not isinstance(reference, str) or not reference.strip():
        raise ToolContractError("MISSING_REQUIRED_PARAMETER", "asset 缺少 uri/object_ref/reference")
    reference = reference.strip()
    if reference.startswith("\\\\") or (len(reference) > 2 and reference[1:3] in {":\\", ":/"}):
        raise ToolContractError("INVALID_INPUT", "production asset 不接受客户端本地路径")
    parsed = urlsplit(reference)
    scheme = parsed.scheme.lower()
    if scheme in {"", "file"}:
        raise ToolContractError("INVALID_INPUT", "production asset 只接受受控 asset://、s3:// 或 https:// reference")
    if scheme == "http":
        raise ToolContractError("INVALID_INPUT", "asset URL 必须使用 HTTPS")
    if scheme == "https":
        if parsed.username is not None or parsed.password is not None:
            raise ToolContractError("INVALID_INPUT", "asset URL 不得包含 userinfo credential")
        _validate_public_host(parsed.hostname or "", allowed_hosts=policy.https_allowed_hosts)
    elif scheme in {"s3", "asset"}:
        bucket = (parsed.netloc or "").lower()
        if not bucket:
            raise ToolContractError("INVALID_INPUT", f"{scheme} asset 缺少 bucket/provider")
        if policy.object_allowed_buckets and bucket not in policy.object_allowed_buckets:
            raise ToolContractError("INVALID_INPUT", "object bucket 不在 allowlist", detail={"bucket": bucket})
        path = PurePosixPath(parsed.path.lstrip("/"))
        if not str(path) or ".." in path.parts:
            raise ToolContractError("INVALID_INPUT", "object key 非法")
    else:
        raise ToolContractError("UNSUPPORTED_INPUT", f"asset scheme 不受支持：{scheme}")

    checksum = str(asset.get("sha256") or asset.get("checksum") or "").lower().strip()
    if len(checksum) != 64 or any(char not in "0123456789abcdef" for char in checksum):
        raise ToolContractError("MISSING_REQUIRED_PARAMETER", "cloud asset 必须提供 64 位 sha256")
    size = asset.get("size_bytes")
    if size is not None:
        try:
            size = int(size)
        except (TypeError, ValueError) as exc:
            raise ToolContractError("INVALID_INPUT", "asset size_bytes 必须为整数") from exc
        if size <= 0 or size > policy.max_size_bytes:
            raise ToolContractError("RESOURCE_LIMIT", "asset size_bytes 超出平台限制")
    content_type = str(asset.get("content_type") or "application/octet-stream").split(";", 1)[0].lower()
    if content_type not in _ALLOWED_CONTENT_TYPES:
        raise ToolContractError("UNSUPPORTED_INPUT", "asset content_type 不受支持")
    return reference, checksum


def _copy_and_hash(source: Any, destination: Path, *, max_bytes: int) -> tuple[int, str]:
    digest = hashlib.sha256()
    total = 0
    with destination.open("wb") as output:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ToolContractError("RESOURCE_LIMIT", "asset 超过 ASSET_MAX_SIZE_BYTES")
            digest.update(chunk)
            output.write(chunk)
    return total, digest.hexdigest()


class _IteratorReader:
    """Small read() facade for an iterator of response chunks."""

    def __init__(self, iterator: Any) -> None:
        self._iterator = iter(iterator)

    def read(self, _size: int = -1) -> bytes:
        try:
            return next(self._iterator)
        except StopIteration:
            return b""


def _download_https(reference: str, destination: Path, policy: AssetPolicy) -> tuple[int, str, str]:
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("https asset materialization requires httpx") from exc
    current = reference
    with httpx.Client(follow_redirects=False, timeout=policy.timeout_seconds) as client:
        for redirect_count in range(policy.redirect_limit + 1):
            parsed = urlsplit(current)
            if parsed.scheme.lower() != "https":
                raise ToolContractError("INVALID_INPUT", "asset redirect 不得降级到非 HTTPS scheme")
            if parsed.username is not None or parsed.password is not None:
                raise ToolContractError("INVALID_INPUT", "asset redirect 不得包含 userinfo credential")
            _validate_public_host(parsed.hostname or "", allowed_hosts=policy.https_allowed_hosts)
            with client.stream("GET", current, headers={"Accept-Encoding": "identity"}) as response:
                if response.status_code in _REDIRECT_CODES:
                    if redirect_count >= policy.redirect_limit:
                        raise ToolContractError("INVALID_INPUT", "asset redirect 次数超限")
                    location = response.headers.get("location")
                    if not location:
                        raise ToolContractError("INVALID_INPUT", "asset redirect 缺少 Location")
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 400:
                    raise ToolContractError("WORKER_UNAVAILABLE", f"asset 下载失败：HTTP {response.status_code}")
                length = response.headers.get("content-length")
                if length and int(length) > policy.max_size_bytes:
                    raise ToolContractError("RESOURCE_LIMIT", "asset Content-Length 超出限制")
                content_type = response.headers.get("content-type", "application/octet-stream").split(";", 1)[0].lower()
                if content_type not in _ALLOWED_CONTENT_TYPES:
                    raise ToolContractError("UNSUPPORTED_INPUT", "asset 响应 MIME 不受支持")
                size, checksum = _copy_and_hash(
                    _IteratorReader(response.iter_bytes()), destination, max_bytes=policy.max_size_bytes
                )
                return size, checksum, content_type
    raise ToolContractError("WORKER_UNAVAILABLE", "asset 下载未完成")


def _download_s3(reference: str, destination: Path, policy: AssetPolicy) -> tuple[int, str, str]:
    try:
        import boto3
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("s3 asset materialization requires boto3") from exc
    parsed = urlsplit(reference)
    bucket = parsed.netloc
    key = parsed.path.lstrip("/")
    endpoint = os.environ.get("ASSET_S3_ENDPOINT_URL") or None
    if endpoint:
        endpoint_parsed = urlsplit(endpoint)
        allowed_endpoints = _csv_env("ASSET_S3_ENDPOINT_ALLOWED_HOSTS")
        endpoint_host = (endpoint_parsed.hostname or "").lower()
        controlled_private = os.environ.get("ASSET_S3_ENDPOINT_ALLOW_PRIVATE", "0").strip().lower() in {"1", "true", "yes"}
        if endpoint_parsed.scheme.lower() == "http" and controlled_private and endpoint_host in allowed_endpoints:
            pass  # explicitly configured private object provider; never derived from a request
        elif endpoint_parsed.scheme.lower() == "https":
            _validate_public_host(endpoint_host, allowed_hosts=allowed_endpoints)
        else:
            raise ToolContractError("INVALID_INPUT", "S3 endpoint 必须为 HTTPS 或显式受控的私网 provider")
    client = boto3.client("s3", endpoint_url=endpoint)
    response = client.get_object(Bucket=bucket, Key=key)
    try:
        length = int(response.get("ContentLength") or 0)
        if length and length > policy.max_size_bytes:
            raise ToolContractError("RESOURCE_LIMIT", "S3 object 超出大小限制")
        content_type = str(response.get("ContentType") or "application/octet-stream").split(";", 1)[0].lower()
        if content_type not in _ALLOWED_CONTENT_TYPES:
            raise ToolContractError("UNSUPPORTED_INPUT", "S3 object MIME 不受支持")
        size, checksum = _copy_and_hash(response["Body"], destination, max_bytes=policy.max_size_bytes)
        return size, checksum, content_type
    finally:
        response["Body"].close()


def _copy_controlled(reference: str, destination: Path, policy: AssetPolicy) -> tuple[int, str, str]:
    parsed = urlsplit(reference)
    source = (policy.controlled_root / parsed.netloc / parsed.path.lstrip("/")).resolve()
    try:
        source.relative_to(policy.controlled_root)
    except ValueError as exc:
        raise ToolContractError("INVALID_INPUT", "controlled asset 越界") from exc
    if not source.is_file():
        raise ToolContractError("INVALID_INPUT", "controlled asset 不存在")
    if source.stat().st_size > policy.max_size_bytes:
        raise ToolContractError("RESOURCE_LIMIT", "controlled asset 超出大小限制")
    with source.open("rb") as stream:
        size, checksum = _copy_and_hash(stream, destination, max_bytes=policy.max_size_bytes)
    content_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
    return size, checksum, content_type


def materialize_asset(asset: Mapping[str, Any], destination: Path, policy: AssetPolicy) -> dict[str, Any]:
    reference, expected_checksum = validate_cloud_asset(asset, policy)
    parsed = urlsplit(reference)
    destination.parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(destination.parent).free
    expected_size = int(asset.get("size_bytes") or policy.max_size_bytes)
    if free < min(expected_size, policy.max_size_bytes) + 64 * 1024**2:
        raise ToolContractError("TEMP_STORAGE_INSUFFICIENT", "asset staging volume 可用空间不足")
    if parsed.scheme == "https":
        size, checksum, actual_type = _download_https(reference, destination, policy)
    elif parsed.scheme == "s3":
        size, checksum, actual_type = _download_s3(reference, destination, policy)
    else:
        size, checksum, actual_type = _copy_controlled(reference, destination, policy)
    if checksum != expected_checksum:
        destination.unlink(missing_ok=True)
        raise ToolContractError("INVALID_INPUT", "asset sha256 校验失败")
    declared_size = asset.get("size_bytes")
    if declared_size is not None and int(declared_size) != size:
        destination.unlink(missing_ok=True)
        raise ToolContractError("INVALID_INPUT", "asset size_bytes 与实际大小不一致")
    declared_type = str(asset.get("content_type") or "application/octet-stream").split(";", 1)[0].lower()
    if actual_type != "application/octet-stream" and declared_type != "application/octet-stream" and actual_type != declared_type:
        destination.unlink(missing_ok=True)
        raise ToolContractError("INVALID_INPUT", "asset MIME 与声明不一致")
    return {
        **dict(asset),
        "reference": str(destination),
        "sha256": checksum,
        "checksum": checksum,
        "size_bytes": size,
        "content_type": declared_type if declared_type != "application/octet-stream" else actual_type,
        "materialized_from": redact_uri(reference),
    }


@contextmanager
def materialized_request(request: Mapping[str, Any], *, policy: AssetPolicy | None = None) -> Iterator[dict[str, Any]]:
    """Yield a request whose cloud assets are local verified staging files."""

    policy = policy or AssetPolicy.from_env()
    policy.staging_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="platform_asset_", dir=str(policy.staging_root)))
    try:
        output = dict(request)
        assets = []
        for index, asset in enumerate(request.get("inputs") or []):
            if str(asset.get("asset_type") or "").upper() == "STRUCTURED_AGRONOMIC_INPUT":
                assets.append(dict(asset))
                continue
            suffix = PurePosixPath(urlsplit(str(asset.get("reference") or "")).path).suffix[:16]
            name = f"{index:02d}_{str(asset.get('asset_id') or 'asset')[:48]}{suffix}"
            assets.append(materialize_asset(asset, work / name, policy))
        output["inputs"] = assets
        yield output
    finally:
        shutil.rmtree(work, ignore_errors=True)


__all__ = [
    "AssetPolicy", "materialize_asset", "materialized_request", "redact_asset_request",
    "redact_uri", "reject_client_local_paths", "sanitize_public_result", "validate_cloud_asset",
    "validate_cloud_request",
]
