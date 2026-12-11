"""Fail-closed, same-filesystem publication of complete result directories.

The worker writes a result under a task-owned staging directory.  Publishing
that directory is deliberately separate from computation: a completed result
must never overwrite an unrelated result just because their display names
match.  This module contains no algorithm-specific logic and is safe to use
from Windows workers and Linux containers.
"""

from __future__ import annotations

from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path, PurePath
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence


IDENTITY_MARKER = ".result_identity.json"
DEFAULT_SHARING_RETRY_SECONDS = (0.1, 0.25, 0.5, 1.0)
_SHARING_VIOLATION_CODES = {32, 33}  # ERROR_SHARING_VIOLATION / ERROR_LOCK_VIOLATION
_PERMISSION_CODES = {5, errno.EACCES, errno.EPERM}  # ERROR_ACCESS_DENIED / POSIX equivalents


class ResultPromotionError(RuntimeError):
    """Base error for a post-computation result publication failure."""

    code = "RESULT_PROMOTION_FAILED"
    user_message = "结果计算已完成，但结果发布失败；未覆盖任何已有结果。"

    def __init__(self, detail: str = "") -> None:
        self.detail = str(detail)
        message = self.user_message
        if self.detail:
            message = f"{message} {self.detail}"
        super().__init__(f"[{self.code}] {message}")


class ResultDestinationConflict(ResultPromotionError):
    code = "RESULT_DESTINATION_CONFLICT"
    user_message = "结果计算已完成，但目标结果属于不同请求；未覆盖任何已有结果。"


class ResultPromotionSharingViolation(ResultPromotionError):
    code = "RESULT_PROMOTION_SHARING_VIOLATION"
    user_message = "结果计算已完成，但结果目录仍被短暂占用；未覆盖任何已有结果。"


class ResultPromotionPermissionDenied(ResultPromotionError):
    code = "RESULT_PROMOTION_PERMISSION_DENIED"
    user_message = "结果计算已完成，但目录权限拒绝发布；未覆盖任何已有结果。"


class ResultPromotionSourceMissing(ResultPromotionError):
    code = "RESULT_PROMOTION_SOURCE_MISSING"
    user_message = "结果发布源目录不存在；未覆盖任何已有结果。"


@dataclass(frozen=True)
class PromotionOutcome:
    """The final directory and whether an existing complete result was reused."""

    destination: Path
    reused_existing: bool


def _canonical_identity(value: Mapping[str, Any]) -> str:
    if not isinstance(value, Mapping) or not value:
        raise ValueError("expected_identity must be a non-empty mapping")
    try:
        return json.dumps(dict(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("expected_identity must be JSON serializable") from exc


def _normalise_required_artifacts(required_artifacts: Sequence[str]) -> tuple[str, ...]:
    normalised: list[str] = []
    for raw in required_artifacts:
        text = str(raw).replace("\\", "/").strip()
        path = PurePath(text)
        if not text or path.is_absolute() or ".." in path.parts:
            raise ValueError("required artifact path must be a relative safe path")
        normalised.append(path.as_posix())
    if not normalised:
        raise ValueError("at least one required artifact must be declared")
    return tuple(sorted(set(normalised)))


def _identity_payload(expected_identity: Mapping[str, Any], required_artifacts: Sequence[str]) -> dict[str, Any]:
    identity_json = _canonical_identity(expected_identity)
    return {
        "schema": "rice-algorithms/result-identity/v1",
        "identity": json.loads(identity_json),
        "required_artifacts": list(_normalise_required_artifacts(required_artifacts)),
    }


def _required_artifacts_complete(directory: Path, required_artifacts: Sequence[str]) -> bool:
    for relative in _normalise_required_artifacts(required_artifacts):
        candidate = directory / relative
        if not candidate.is_file() or candidate.is_symlink():
            return False
        try:
            if candidate.stat().st_size <= 0:
                return False
        except OSError:
            return False
    return True


def _read_identity_payload(directory: Path) -> dict[str, Any] | None:
    marker = directory / IDENTITY_MARKER
    if not marker.is_file() or marker.is_symlink():
        return None
    try:
        value = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def result_directory_matches_identity(
    directory: str | os.PathLike[str],
    expected_identity: Mapping[str, Any],
    required_artifacts: Sequence[str],
) -> bool:
    """Return true only for a complete directory with exactly this identity."""

    root = Path(directory).expanduser().resolve()
    if not root.is_dir() or root.is_symlink():
        return False
    expected = _identity_payload(expected_identity, required_artifacts)
    actual = _read_identity_payload(root)
    if actual is None:
        return False
    if actual.get("schema") != expected["schema"]:
        return False
    try:
        if _canonical_identity(actual.get("identity") or {}) != _canonical_identity(expected["identity"]):
            return False
        actual_required = _normalise_required_artifacts(actual.get("required_artifacts") or ())
    except ValueError:
        return False
    if actual_required != tuple(expected["required_artifacts"]):
        return False
    return _required_artifacts_complete(root, actual_required)


def write_result_identity(
    directory: str | os.PathLike[str],
    expected_identity: Mapping[str, Any],
    required_artifacts: Sequence[str],
) -> Path:
    """Record a validated staging identity without touching published results."""

    root = Path(directory).expanduser().resolve()
    if not root.is_dir() or root.is_symlink():
        raise ResultPromotionSourceMissing(str(root))
    payload = _identity_payload(expected_identity, required_artifacts)
    if not _required_artifacts_complete(root, payload["required_artifacts"]):
        raise ResultPromotionError("staging directory is missing a required artifact")

    marker = root / IDENTITY_MARKER
    if marker.exists():
        if result_directory_matches_identity(root, expected_identity, required_artifacts):
            return marker
        raise ResultPromotionError("staging identity marker does not match the completed result")

    fd, temporary = tempfile.mkstemp(prefix=f"{IDENTITY_MARKER}.", suffix=".tmp", dir=str(root))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        # The marker is task-local and does not replace an existing identity.
        os.rename(temporary, marker)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    return marker


def _native_error_code(error: OSError) -> int | None:
    raw = getattr(error, "winerror", None)
    if raw is None:
        raw = getattr(error, "errno", None)
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _same_filesystem(source: Path, destination_parent: Path) -> bool:
    try:
        return int(source.stat().st_dev) == int(destination_parent.stat().st_dev)
    except OSError:
        return False


def atomic_promote_directory(
    source: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    expected_identity: Mapping[str, Any],
    *,
    required_artifacts: Sequence[str],
    sharing_retry_seconds: Sequence[float] = DEFAULT_SHARING_RETRY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> PromotionOutcome:
    """Publish one complete result directory without overwriting another result.

    ``os.rename`` provides the Windows same-volume directory promotion used by
    the service.  We intentionally do not use ``os.replace`` because the
    destination must never be replaced.  Only Windows sharing/lock violations
    receive the bounded retry schedule; ACL/permission errors fail immediately.
    """

    src = Path(source).expanduser().resolve()
    dst = Path(destination).expanduser().resolve()
    if not src.is_dir() or src.is_symlink():
        raise ResultPromotionSourceMissing(str(src))
    if src == dst:
        raise ResultPromotionError("staging and final result directories must differ")

    destination_parent = dst.parent
    destination_parent.mkdir(parents=True, exist_ok=True)
    if not _same_filesystem(src, destination_parent):
        raise ResultPromotionError("staging and final result directories must share a filesystem")
    if not result_directory_matches_identity(src, expected_identity, required_artifacts):
        raise ResultPromotionError("staging directory is incomplete or identity validation failed")

    if dst.exists():
        if result_directory_matches_identity(dst, expected_identity, required_artifacts):
            return PromotionOutcome(destination=dst, reused_existing=True)
        raise ResultDestinationConflict(str(dst))

    delays = tuple(max(0.0, float(delay)) for delay in sharing_retry_seconds)
    for attempt in range(len(delays) + 1):
        try:
            # On Windows, rename fails when destination exists; no existing
            # directory is ever removed or recursively replaced by this helper.
            os.rename(src, dst)
        except FileExistsError:
            if result_directory_matches_identity(dst, expected_identity, required_artifacts):
                return PromotionOutcome(destination=dst, reused_existing=True)
            raise ResultDestinationConflict(str(dst)) from None
        except OSError as exc:
            if dst.exists():
                if result_directory_matches_identity(dst, expected_identity, required_artifacts):
                    return PromotionOutcome(destination=dst, reused_existing=True)
                raise ResultDestinationConflict(str(dst)) from exc
            native_code = _native_error_code(exc)
            if native_code in _SHARING_VIOLATION_CODES:
                if attempt < len(delays):
                    sleep(delays[attempt])
                    continue
                raise ResultPromotionSharingViolation(str(exc)) from exc
            if isinstance(exc, PermissionError) or native_code in _PERMISSION_CODES:
                raise ResultPromotionPermissionDenied(str(exc)) from exc
            raise ResultPromotionError(str(exc)) from exc
        else:
            if not result_directory_matches_identity(dst, expected_identity, required_artifacts):
                raise ResultPromotionError("published directory failed post-promotion identity validation")
            return PromotionOutcome(destination=dst, reused_existing=False)

    raise ResultPromotionSharingViolation("bounded sharing-violation retries exhausted")


__all__ = [
    "DEFAULT_SHARING_RETRY_SECONDS",
    "IDENTITY_MARKER",
    "PromotionOutcome",
    "ResultDestinationConflict",
    "ResultPromotionError",
    "ResultPromotionPermissionDenied",
    "ResultPromotionSharingViolation",
    "ResultPromotionSourceMissing",
    "atomic_promote_directory",
    "result_directory_matches_identity",
    "write_result_identity",
]
