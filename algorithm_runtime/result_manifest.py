"""Safe, portable references and validation for finalized result metadata."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from .result_promotion import ResultPromotionError


ALLOWED_ARTIFACT_ROLES = {
    "PRIMARY_RESULT",
    "MACHINE_EXECUTION",
    "REPORT",
    "PREVIEW",
    "AUXILIARY",
    "PROVENANCE",
}


class ResultManifestInvalid(ResultPromotionError):
    code = "RESULT_MANIFEST_INVALID"
    user_message = "结果计算已完成，但结果清单验证失败；结果未注册为成功。"


class ResultMetadataStagingReference(ResultManifestInvalid):
    code = "RESULT_METADATA_STAGING_REFERENCE"
    user_message = "结果元数据仍引用临时 staging 路径；结果未注册为成功。"


class ResultMetadataReferenceMissing(ResultManifestInvalid):
    code = "RESULT_METADATA_REFERENCE_MISSING"
    user_message = "结果元数据引用的 artifact 不存在；结果未注册为成功。"


class ResultMetadataReferenceOutsideRoot(ResultManifestInvalid):
    code = "RESULT_METADATA_REFERENCE_OUTSIDE_ROOT"
    user_message = "结果元数据引用越出结果目录；结果未注册为成功。"


class ResultMetadataChecksumMismatch(ResultManifestInvalid):
    code = "RESULT_METADATA_CHECKSUM_MISMATCH"
    user_message = "结果 artifact 校验和不匹配；结果未注册为成功。"


def _reference_text(reference: Any) -> str:
    text = str(reference or "").strip()
    if not text or "\x00" in text:
        raise ResultManifestInvalid("artifact reference must be a non-empty string")
    return text


def _looks_absolute(text: str) -> bool:
    normalized = text.replace("\\", "/")
    return bool(
        Path(text).is_absolute()
        or PureWindowsPath(text).is_absolute()
        or normalized.startswith("//")
    )


def _native_absolute_path(text: str) -> Path:
    """Return a host-native absolute path, rejecting foreign path syntax."""

    candidate = Path(text)
    if not candidate.is_absolute():
        # PureWindowsPath deliberately detects drive/UNC injection on Linux,
        # where Path("C:\\...") would otherwise be treated as relative.
        raise ResultMetadataReferenceOutsideRoot(text)
    return candidate


def _relative_parts(text: str) -> tuple[str, ...]:
    normalized = text.replace("\\", "/")
    path = PurePosixPath(normalized)
    if (
        not normalized
        or normalized.startswith("/")
        or PureWindowsPath(text).drive
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise ResultMetadataReferenceOutsideRoot(text)
    return tuple(path.parts)


def _inside(root: Path, candidate: Path) -> Path:
    resolved_root = root.expanduser().resolve()
    resolved_candidate = candidate.expanduser().resolve()
    try:
        resolved_candidate.relative_to(resolved_root)
    except ValueError as exc:
        raise ResultMetadataReferenceOutsideRoot(str(candidate)) from exc
    return resolved_candidate


def normalize_artifact_reference(
    artifact_path: str | os.PathLike[str],
    result_root: str | os.PathLike[str],
) -> str:
    """Convert a path under ``result_root`` to a portable POSIX reference."""

    root = Path(result_root).expanduser().resolve()
    text = _reference_text(artifact_path)
    if ".staging" in text.replace("\\", "/").lower().split("/") and not _looks_absolute(text):
        raise ResultMetadataStagingReference(text)
    if _looks_absolute(text):
        candidate = _inside(root, _native_absolute_path(text))
    else:
        candidate = _inside(root, root.joinpath(*_relative_parts(text)))
    relative = candidate.relative_to(root).as_posix()
    if not relative or relative == ".":
        raise ResultMetadataReferenceOutsideRoot(text)
    return relative


def resolve_artifact_reference(
    result_root: str | os.PathLike[str],
    stored_reference: str | os.PathLike[str],
    *,
    allow_legacy_final_absolute: bool = False,
    require_exists: bool = True,
) -> Path:
    """Resolve one reference and enforce containment below the final root."""

    root = Path(result_root).expanduser().resolve()
    text = _reference_text(stored_reference)
    normalized = text.replace("\\", "/")
    if ".staging" in normalized.lower().split("/"):
        raise ResultMetadataStagingReference(text)
    if _looks_absolute(text):
        if not allow_legacy_final_absolute:
            raise ResultMetadataReferenceOutsideRoot(text)
        candidate = _inside(root, _native_absolute_path(text))
    else:
        candidate = _inside(root, root.joinpath(*_relative_parts(text)))
    if require_exists and (not candidate.is_file() or candidate.is_symlink()):
        raise ResultMetadataReferenceMissing(text)
    return candidate


def repair_legacy_artifact_reference(
    stored_reference: str | os.PathLike[str],
    final_result_root: str | os.PathLike[str],
    *,
    legacy_staging_root: str | os.PathLike[str] | None = None,
) -> str:
    """Map only a known final/staging reference to an existing final artifact."""

    final_root = Path(final_result_root).expanduser().resolve()
    text = _reference_text(stored_reference)
    if not _looks_absolute(text):
        return normalize_artifact_reference(text, final_root)

    candidate = _native_absolute_path(text).expanduser().resolve()
    try:
        relative = candidate.relative_to(final_root)
    except ValueError:
        relative = None
    if relative is not None:
        repaired = _inside(final_root, final_root / relative)
        if not repaired.is_file() or repaired.is_symlink():
            raise ResultMetadataReferenceMissing(text)
        return relative.as_posix()

    if legacy_staging_root is not None:
        staging_root = Path(legacy_staging_root).expanduser().resolve()
        try:
            relative = candidate.relative_to(staging_root)
        except ValueError:
            relative = None
        if relative is not None:
            repaired = _inside(final_root, final_root / relative)
            if not repaired.is_file() or repaired.is_symlink():
                raise ResultMetadataReferenceMissing(text)
            return relative.as_posix()

    if ".staging" in text.replace("\\", "/").lower().split("/"):
        raise ResultMetadataStagingReference(text)
    raise ResultMetadataReferenceOutsideRoot(text)


def atomic_write_json(path: str | os.PathLike[str], payload: Mapping[str, Any]) -> Path:
    """Atomically replace one JSON document after flush and fsync."""

    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(dict(payload), handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise
    return target


def sha256_file(path: str | os.PathLike[str]) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_artifact_manifest(
    result_root: str | os.PathLike[str],
    *,
    roles: Mapping[str, str] | None = None,
    exclude: Sequence[str] = ("metadata.json", ".result_identity.json"),
) -> list[dict[str, Any]]:
    """Describe current result files without creating self-referential hashes."""

    root = Path(result_root).expanduser().resolve()
    role_map = {str(key).replace("\\", "/"): str(value) for key, value in (roles or {}).items()}
    excluded = {str(item).replace("\\", "/") for item in exclude}
    records: list[dict[str, Any]] = []
    for candidate in sorted(root.rglob("*")):
        if not candidate.is_file() or candidate.is_symlink():
            continue
        reference = normalize_artifact_reference(candidate, root)
        if reference in excluded or reference.endswith(".tmp"):
            continue
        role = role_map.get(reference, "AUXILIARY")
        if role not in ALLOWED_ARTIFACT_ROLES:
            raise ResultManifestInvalid(f"unsupported artifact role: {role}")
        records.append({
            "reference": reference,
            "role": role,
            "sha256": sha256_file(candidate),
            "size_bytes": candidate.stat().st_size,
        })
    return records


def staging_reference_count(value: Any) -> int:
    if isinstance(value, Mapping):
        return sum(staging_reference_count(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return sum(staging_reference_count(item) for item in value)
    if isinstance(value, str):
        parts = value.replace("\\", "/").lower().split("/")
        return int(".staging" in parts)
    return 0


def _is_public_local_absolute(value: str) -> bool:
    parsed = urlsplit(value)
    if parsed.scheme.lower() in {"http", "https", "artifact", "input", "asset", "s3"}:
        return False
    normalized = value.replace("\\", "/")
    if ".runtime" in normalized.lower().split("/"):
        return True
    if normalized.startswith(("/api/", "/artifacts/", "/resources/output/", "api/")):
        return False
    return _looks_absolute(value)


def public_local_absolute_path_count(value: Any) -> int:
    if isinstance(value, Mapping):
        return sum(public_local_absolute_path_count(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return sum(public_local_absolute_path_count(item) for item in value)
    return int(isinstance(value, str) and _is_public_local_absolute(value))


def validate_result_manifest(
    final_result_root: str | os.PathLike[str],
    *,
    metadata_filename: str = "metadata.json",
    required_artifacts: Sequence[str] = (),
) -> dict[str, Any]:
    """Validate metadata references, artifact roles, sizes and checksums."""

    root = Path(final_result_root).expanduser().resolve()
    metadata_path = root / metadata_filename
    if not metadata_path.is_file() or metadata_path.is_symlink():
        raise ResultMetadataReferenceMissing(metadata_filename)
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResultManifestInvalid(f"invalid {metadata_filename}: {exc}") from exc
    if not isinstance(metadata, dict):
        raise ResultManifestInvalid(f"{metadata_filename} must contain an object")
    if staging_reference_count(metadata):
        raise ResultMetadataStagingReference(metadata_filename)
    if public_local_absolute_path_count(metadata):
        raise ResultMetadataReferenceOutsideRoot("persisted metadata contains a local absolute path")

    manifest = metadata.get("result_manifest")
    if not isinstance(manifest, Mapping) or manifest.get("schema") != "rice-algorithms/result-manifest/v1":
        raise ResultManifestInvalid("result_manifest schema is missing or unsupported")
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise ResultManifestInvalid("result_manifest.artifacts must be non-empty")

    seen: set[str] = set()
    for record in artifacts:
        if not isinstance(record, Mapping):
            raise ResultManifestInvalid("artifact record must be an object")
        reference = normalize_artifact_reference(str(record.get("reference") or ""), root)
        if reference in seen:
            raise ResultManifestInvalid(f"duplicate artifact reference: {reference}")
        seen.add(reference)
        role = str(record.get("role") or "")
        if role not in ALLOWED_ARTIFACT_ROLES:
            raise ResultManifestInvalid(f"unsupported artifact role: {role}")
        artifact = resolve_artifact_reference(root, reference)
        expected_checksum = str(record.get("sha256") or "").lower()
        if len(expected_checksum) != 64 or sha256_file(artifact) != expected_checksum:
            raise ResultMetadataChecksumMismatch(reference)
        expected_size = record.get("size_bytes")
        try:
            size_matches = (
                expected_size is not None
                and int(expected_size) == artifact.stat().st_size
            )
        except (TypeError, ValueError, OverflowError):
            size_matches = False
        if not size_matches:
            raise ResultManifestInvalid(f"artifact size mismatch: {reference}")

    for required in required_artifacts:
        reference = normalize_artifact_reference(required, root)
        if reference == metadata_filename:
            if not metadata_path.is_file():
                raise ResultMetadataReferenceMissing(reference)
            continue
        if reference not in seen:
            raise ResultMetadataReferenceMissing(reference)
    return metadata


__all__ = [
    "ALLOWED_ARTIFACT_ROLES",
    "ResultManifestInvalid",
    "ResultMetadataChecksumMismatch",
    "ResultMetadataReferenceMissing",
    "ResultMetadataReferenceOutsideRoot",
    "ResultMetadataStagingReference",
    "atomic_write_json",
    "build_artifact_manifest",
    "normalize_artifact_reference",
    "public_local_absolute_path_count",
    "repair_legacy_artifact_reference",
    "resolve_artifact_reference",
    "sha256_file",
    "staging_reference_count",
    "validate_result_manifest",
]
