"""RGB result metadata normalization, validation and governed repair."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Mapping
from urllib.parse import urlsplit, urlunsplit

from algorithm_runtime.asset_contract import sanitize_public_result
from algorithm_runtime.result_promotion import result_directory_matches_identity
from algorithm_runtime.result_manifest import (
    ResultManifestInvalid,
    ResultMetadataReferenceMissing,
    ResultMetadataReferenceOutsideRoot,
    ResultMetadataStagingReference,
    atomic_write_json,
    build_artifact_manifest,
    normalize_artifact_reference,
    public_local_absolute_path_count,
    repair_legacy_artifact_reference,
    resolve_artifact_reference,
    staging_reference_count,
    validate_result_manifest,
)


RGB_METADATA_FILENAME = "metadata.json"
RGB_REQUIRED_ARTIFACTS = (
    "metadata.json",
    "analysis_report_rgb.pdf",
    "fertilizer_rgb.tif",
    "prescription_machine.zip",
)
RGB_METADATA_ARTIFACT_FIELDS = {
    "preview_png": "prescription_preview_rgb.png",
    "preview_png_rel": "prescription_preview_rgb.png",
    "agb_png_rel": "agb_vis_rgb.png",
    "pnc_png_rel": "pnc_vis_rgb.png",
    "nni_png_rel": "nni_vis_rgb.png",
    "cluster_png_rel": "cluster_vis_rgb.png",
}
RGB_RESULT_ARTIFACT_FIELDS = {
    "fertilizer_n_tif": "rice_n_req_rgb.tif",
    "fertilizer_f_tif": "fertilizer_rgb.tif",
    "dji_machine_tif": "rice_prescription_rgb_dji.tif",
    "dji_machine_zip": "prescription_machine.zip",
    "metadata": "metadata.json",
    "metadata_rel": "metadata.json",
}
RGB_ARTIFACT_ROLES = {
    "fertilizer_rgb.tif": "PRIMARY_RESULT",
    "analysis_report_rgb.pdf": "REPORT",
    "prescription_machine.zip": "MACHINE_EXECUTION",
    "prescription_preview_rgb.png": "PREVIEW",
    "prescription_preview_gq_rgb.png": "PREVIEW",
    "fertilizer_overlay.png": "PREVIEW",
    "agb_vis_rgb.png": "PREVIEW",
    "pnc_vis_rgb.png": "PREVIEW",
    "nni_vis_rgb.png": "PREVIEW",
    "cluster_vis_rgb.png": "PREVIEW",
}
RGB_MUTABLE_SIDECARS = (
    "metadata.json",
    ".result_identity.json",
    "result_metadata.json",
    "summary.json",
)
RGB_DYNAMIC_DOWNLOAD_SUFFIXES = ("_bundle.zip",)
_SAFE_STORAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,255}$")


def _portable_basename(value: str) -> str:
    text = str(value or "").strip()
    windows_name = PureWindowsPath(text).name
    posix_name = PurePosixPath(text.replace("\\", "/")).name
    return windows_name or posix_name


def logical_input_reference(value: Any) -> str | None:
    """Retain non-secret input identity without persisting a host path."""

    text = str(value or "").strip()
    if not text:
        return None
    parsed = urlsplit(text)
    if parsed.scheme.lower() in {"https", "s3", "asset"}:
        if parsed.scheme.lower() == "https":
            return urlunsplit((parsed.scheme.lower(), parsed.netloc, parsed.path, "", ""))
        return text
    if parsed.scheme.lower() == "input":
        return text
    name = _portable_basename(text)
    if not name or name in {".", ".."}:
        raise ResultManifestInvalid("input provenance has no safe source name")
    return f"input:{name}"


def _stable_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_json_object(path: Path) -> dict[str, Any]:
    if not path.is_file() or path.is_symlink():
        raise ResultMetadataReferenceMissing(path.name)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResultManifestInvalid(f"invalid {path.name}: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ResultManifestInvalid(f"{path.name} must contain an object")
    return dict(payload)


def _known_artifact_reference(
    value: Any,
    expected_name: str,
    result_root: Path,
    *,
    legacy_staging_root: Path | None,
) -> str | None:
    expected = result_root / expected_name
    if value is None or str(value).strip() == "":
        return expected_name if expected.is_file() and not expected.is_symlink() else None
    text = str(value).strip()
    try:
        reference = repair_legacy_artifact_reference(
            text,
            result_root,
            legacy_staging_root=legacy_staging_root,
        )
        resolved = resolve_artifact_reference(result_root, reference)
        if resolved.name != expected_name:
            raise ResultManifestInvalid(f"unexpected artifact for metadata field: {text}")
        return reference
    except ResultManifestInvalid:
        # Historical RGB metadata used resources/output/<display>/<file>.
        # Map only an exact, known filename to an existing result-root file.
        normalized = text.replace("\\", "/")
        legacy_path = PurePosixPath(normalized)
        if (
            staging_reference_count(text)
            or legacy_path.is_absolute()
            or PureWindowsPath(text).drive
            or any(part in {"", ".", ".."} for part in legacy_path.parts)
            or not legacy_path.parts
            or legacy_path.parts[0] != "resources"
        ):
            raise
        if (
            _portable_basename(text) == expected_name
            and expected.is_file()
            and not expected.is_symlink()
        ):
            return expected_name
        raise


def normalize_rgb_metadata(
    payload: Mapping[str, Any],
    result_root: str | Path,
    *,
    expected_identity: Mapping[str, Any],
    provenance: Mapping[str, Any],
    legacy_staging_root: str | Path | None = None,
) -> dict[str, Any]:
    """Return portable RGB metadata while preserving scientific values."""

    root = Path(result_root).expanduser().resolve()
    legacy = Path(legacy_staging_root).expanduser().resolve() if legacy_staging_root else None
    metadata = deepcopy(dict(payload))
    metadata["schema"] = "rgb-fertilizer/result-metadata/v2"
    metadata["field_boundary_path"] = logical_input_reference(
        metadata.get("field_boundary_path")
    )
    metadata["multi_band_path"] = logical_input_reference(metadata.get("multi_band_path"))

    stats = metadata.get("stats")
    if not isinstance(stats, Mapping):
        raise ResultManifestInvalid("metadata.stats must be an object")
    normalized_stats = deepcopy(dict(stats))
    for field, expected_name in RGB_METADATA_ARTIFACT_FIELDS.items():
        normalized_stats[field] = _known_artifact_reference(
            normalized_stats.get(field),
            expected_name,
            root,
            legacy_staging_root=legacy,
        )
    metadata["stats"] = normalized_stats

    identity = dict(expected_identity)
    task_id = str(identity.get("task_id") or "")
    result_id = str(identity.get("storage_id") or "")
    if not task_id or not result_id:
        raise ResultManifestInvalid("result identity requires task_id and storage_id")
    metadata["result_identity"] = identity

    algorithm_commit = str(provenance.get("algorithm_commit") or "").strip()
    manifest_fingerprint = str(provenance.get("manifest_contract_sha256") or "").strip()
    if not algorithm_commit or not manifest_fingerprint:
        raise ResultManifestInvalid("RGB provenance requires algorithm commit and manifest fingerprint")
    parameter_snapshot = {
        key: metadata.get(key)
        for key in ("Ns", "DAT", "x_mode", "pnc_scale")
        if key in metadata
    }
    existing_manifest = metadata.get("result_manifest")
    existing_provenance = (
        existing_manifest.get("provenance")
        if isinstance(existing_manifest, Mapping)
        and isinstance(existing_manifest.get("provenance"), Mapping)
        else {}
    )
    provenance_payload = {
        "algorithm_commit": algorithm_commit,
        "manifest_contract_sha256": manifest_fingerprint,
        "task_id": task_id,
        "result_id": result_id,
        "parameter_hash": str(
            provenance.get("parameter_hash")
            or existing_provenance.get("parameter_hash")
            or _stable_sha256(parameter_snapshot)
        ),
        "input_references": {
            "field_boundary": metadata.get("field_boundary_path"),
            "multi_band": metadata.get("multi_band_path"),
        },
    }
    input_checksum = provenance.get("input_checksum") or existing_provenance.get(
        "input_checksum"
    )
    if input_checksum:
        provenance_payload["input_checksum"] = str(input_checksum)
    artifact_records = [
        record
        for record in build_artifact_manifest(
            root,
            roles=RGB_ARTIFACT_ROLES,
            exclude=RGB_MUTABLE_SIDECARS,
        )
        if not str(record.get("reference") or "").endswith(RGB_DYNAMIC_DOWNLOAD_SUFFIXES)
    ]
    metadata["result_manifest"] = {
        "schema": "rice-algorithms/result-manifest/v1",
        "artifacts": artifact_records,
        "provenance": provenance_payload,
    }
    if staging_reference_count(metadata):
        raise ResultMetadataStagingReference(RGB_METADATA_FILENAME)
    if public_local_absolute_path_count(metadata):
        raise ResultMetadataReferenceOutsideRoot(
            "normalized RGB metadata contains a local absolute path"
        )
    return metadata


def normalize_and_write_rgb_metadata(
    result_root: str | Path,
    *,
    expected_identity: Mapping[str, Any],
    provenance: Mapping[str, Any],
    legacy_staging_root: str | Path | None = None,
    validate_sidecars: bool = True,
    require_identity_marker: bool = False,
) -> dict[str, Any]:
    """Atomically normalize metadata and immediately validate the result."""

    root = Path(result_root).expanduser().resolve()
    metadata_path = root / RGB_METADATA_FILENAME
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResultManifestInvalid(f"cannot read RGB metadata: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ResultManifestInvalid("RGB metadata must contain an object")
    normalized = normalize_rgb_metadata(
        payload,
        root,
        expected_identity=expected_identity,
        provenance=provenance,
        legacy_staging_root=legacy_staging_root,
    )
    atomic_write_json(metadata_path, normalized)
    return validate_rgb_result_manifest(
        root,
        expected_identity=expected_identity,
        validate_sidecars=validate_sidecars,
        require_identity_marker=require_identity_marker,
    )


def validate_rgb_result_manifest(
    final_result_root: str | Path,
    *,
    expected_identity: Mapping[str, Any],
    validate_sidecars: bool = True,
    require_identity_marker: bool = True,
) -> dict[str, Any]:
    """Enforce the complete post-promotion RGB result contract."""

    root = Path(final_result_root).expanduser().resolve()
    if require_identity_marker and not result_directory_matches_identity(
        root,
        expected_identity,
        RGB_REQUIRED_ARTIFACTS,
    ):
        raise ResultManifestInvalid("RGB result identity marker is missing or invalid")
    metadata = validate_result_manifest(
        root,
        required_artifacts=RGB_REQUIRED_ARTIFACTS,
    )
    if metadata.get("schema") != "rgb-fertilizer/result-metadata/v2":
        raise ResultManifestInvalid("RGB metadata schema is missing or unsupported")
    if metadata.get("result_identity") != dict(expected_identity):
        raise ResultManifestInvalid("RGB metadata identity does not match result identity")
    manifest = metadata.get("result_manifest") or {}
    provenance = manifest.get("provenance") if isinstance(manifest, Mapping) else None
    if not isinstance(provenance, Mapping):
        raise ResultManifestInvalid("RGB result provenance is missing")
    if str(provenance.get("task_id") or "") != str(
        expected_identity.get("task_id") or ""
    ):
        raise ResultManifestInvalid("RGB provenance task_id mismatch")
    if str(provenance.get("result_id") or "") != str(
        expected_identity.get("storage_id") or ""
    ):
        raise ResultManifestInvalid("RGB provenance result_id mismatch")
    for key in ("algorithm_commit", "manifest_contract_sha256", "parameter_hash"):
        if not str(provenance.get(key) or "").strip():
            raise ResultManifestInvalid(f"RGB provenance {key} is missing")
    for key in ("manifest_contract_sha256", "parameter_hash"):
        checksum = str(provenance.get(key) or "").lower()
        if len(checksum) != 64 or any(
            char not in "0123456789abcdef" for char in checksum
        ):
            raise ResultManifestInvalid(f"RGB provenance {key} is invalid")
    stats = metadata.get("stats") or {}
    for field, expected_name in RGB_METADATA_ARTIFACT_FIELDS.items():
        reference = stats.get(field)
        if reference is None:
            continue
        resolved = resolve_artifact_reference(root, reference)
        if resolved.name != expected_name:
            raise ResultManifestInvalid(
                f"RGB metadata field {field} points to an unexpected artifact"
            )
    if validate_sidecars:
        validate_rgb_persisted_sidecars(root)
    return metadata


def validate_rgb_persisted_sidecars(final_result_root: str | Path) -> None:
    """Reject host/staging paths in optional consumer-facing JSON sidecars."""

    root = Path(final_result_root).expanduser().resolve()
    for filename in ("result_metadata.json", "summary.json"):
        path = root / filename
        if not path.exists():
            continue
        payload = _load_json_object(path)
        if staging_reference_count(payload):
            raise ResultMetadataStagingReference(filename)
        if public_local_absolute_path_count(payload):
            raise ResultMetadataReferenceOutsideRoot(
                f"{filename} contains a local absolute path"
            )


def _rewrite_legacy_rgb_sidecars(
    final_result_root: Path,
    *,
    normalized_metadata: Mapping[str, Any],
    legacy_staging_root: Path,
) -> None:
    result_metadata_path = final_result_root / "result_metadata.json"
    if result_metadata_path.exists():
        payload = _load_json_object(result_metadata_path)
        result_summary = payload.get("result_summary")
        safe_result_summary: dict[str, Any] | None = None
        if isinstance(result_summary, Mapping):
            internal = dict(result_summary)
            internal["output_dir"] = str(final_result_root)
            internal["stats"] = deepcopy(dict(normalized_metadata.get("stats") or {}))
            identity = normalized_metadata.get("result_identity") or {}
            if isinstance(identity, Mapping) and identity.get("storage_name"):
                internal["task_dir"] = str(identity["storage_name"])
            safe_result_summary = public_rgb_result(
                internal,
                result_root=final_result_root,
                legacy_staging_root=legacy_staging_root,
            )
            payload["result_summary"] = safe_result_summary
            payload["metrics"] = deepcopy(dict(normalized_metadata.get("stats") or {}))
            payload["files"] = safe_result_summary.get("zip_bundles") or {}
        sanitized = sanitize_public_result(payload)
        # ``task_dir`` is a validated logical storage ID, while the shared
        # Cloud sanitizer conservatively treats every *_dir key as local.
        if safe_result_summary is not None:
            sanitized["result_summary"] = safe_result_summary
            sanitized["metrics"] = payload["metrics"]
            sanitized["files"] = payload["files"]
        if staging_reference_count(sanitized):
            raise ResultMetadataStagingReference(result_metadata_path.name)
        if public_local_absolute_path_count(sanitized):
            raise ResultMetadataReferenceOutsideRoot(
                "repaired result_metadata.json contains a local absolute path"
            )
        atomic_write_json(result_metadata_path, sanitized)

    summary_path = final_result_root / "summary.json"
    if summary_path.exists():
        summary = sanitize_public_result(_load_json_object(summary_path))
        if staging_reference_count(summary):
            raise ResultMetadataStagingReference(summary_path.name)
        if public_local_absolute_path_count(summary):
            raise ResultMetadataReferenceOutsideRoot(
                "repaired summary.json contains a local absolute path"
            )
        atomic_write_json(summary_path, summary)


def repair_rgb_result_metadata(
    final_result_root: str | Path,
    *,
    expected_identity: Mapping[str, Any],
    provenance: Mapping[str, Any],
    legacy_staging_root: str | Path,
) -> dict[str, Any]:
    """Governed repair for a known legacy staging root; never recomputes RGB."""

    root = Path(final_result_root).expanduser().resolve()
    legacy = Path(legacy_staging_root).expanduser().resolve()
    normalized = normalize_and_write_rgb_metadata(
        root,
        expected_identity=expected_identity,
        provenance=provenance,
        legacy_staging_root=legacy,
        validate_sidecars=False,
        require_identity_marker=True,
    )
    _rewrite_legacy_rgb_sidecars(
        root,
        normalized_metadata=normalized,
        legacy_staging_root=legacy,
    )
    return validate_rgb_result_manifest(root, expected_identity=expected_identity)


def _artifact_public_reference(
    value: Any,
    expected_name: str,
    *,
    result_root: Path | None,
    legacy_staging_root: Path | None,
) -> str:
    text = str(value or "").strip()
    if text.startswith("artifact:"):
        raw_reference = text.split(":", 1)[1]
        if result_root is not None:
            reference = normalize_artifact_reference(raw_reference, result_root)
            resolved = resolve_artifact_reference(result_root, reference)
            valid = resolved.name == expected_name and reference == expected_name
        else:
            normalized = raw_reference.replace("\\", "/")
            path = PurePosixPath(normalized)
            if (
                not normalized
                or path.is_absolute()
                or PureWindowsPath(raw_reference).drive
                or any(part in {"", ".", ".."} for part in path.parts)
            ):
                raise ResultMetadataReferenceOutsideRoot(raw_reference)
            valid = normalized == expected_name
        if not valid or staging_reference_count(raw_reference):
            raise ResultManifestInvalid(f"invalid public artifact reference: {text}")
        return f"artifact:{expected_name}"
    if result_root is not None:
        reference = _known_artifact_reference(
            text,
            expected_name,
            result_root,
            legacy_staging_root=legacy_staging_root,
        )
        if reference is None:
            raise ResultMetadataReferenceMissing(expected_name)
        if resolve_artifact_reference(result_root, reference).name != expected_name:
            raise ResultManifestInvalid(f"unexpected artifact for result field: {text}")
        return f"artifact:{reference}"
    if _portable_basename(text) != expected_name or staging_reference_count(text):
        raise ResultManifestInvalid(f"invalid result artifact field: {text}")
    return f"artifact:{expected_name}"


def _finalize_public_routes(public: dict[str, Any]) -> None:
    storage_name = str(public.get("task_dir") or "").strip()
    if not storage_name:
        return
    public["zip_urls"] = {
        "task_zip": f"/api/download-zip/{storage_name}",
        "task_hd_zip": f"/api/download-hd-zip/{storage_name}",
        "pack_prescription": f"/api/download-pack/prescription/{storage_name}",
        "pack_AGB": f"/api/download-pack/AGB/{storage_name}",
        "pack_PNC": f"/api/download-pack/PNC/{storage_name}",
        "pack_NNI": f"/api/download-pack/NNI/{storage_name}",
    }
    public["zip_bundles"] = {
        "prescription_machine": f"api/download-pack/prescription_machine/{storage_name}",
        "prescription_map_bundle": f"api/download-pack/prescription_map_bundle/{storage_name}",
        "prescription_bundle": f"api/download-pack/prescription_bundle/{storage_name}",
        "fertilizer_map_bundle": f"api/download-pack/fertilizer_map/{storage_name}",
        "thematic_agb": f"api/download-pack/agb/{storage_name}",
        "thematic_pnc": f"api/download-pack/pnc/{storage_name}",
        "thematic_nni": f"api/download-pack/nni/{storage_name}",
        "thematic_cluster": f"api/download-pack/cluster/{storage_name}",
        "thematic_all": f"api/download-pack/thematic_all/{storage_name}",
        "project_all": f"api/download-zip/{storage_name}",
        "rasters_all": f"api/download-hd-zip/{storage_name}",
        "meta_bundle": f"api/download-pack/meta_bundle/{storage_name}",
        "reports": f"api/download-pack/meta_bundle/{storage_name}",
    }
    if public.get("fertilizer_overlay_png_url"):
        public["fertilizer_overlay_png_url"] = (
            f"/resources/output/{storage_name}/fertilizer_overlay.png"
        )


def _safe_storage_name(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if (
        text in {".", ".."}
        or "/" in text
        or "\\" in text
        or PureWindowsPath(text).drive
        or staging_reference_count(text)
        or not _SAFE_STORAGE_NAME.fullmatch(text)
    ):
        raise ResultManifestInvalid("invalid RGB result storage name")
    return text


def public_rgb_result(
    result: Mapping[str, Any],
    *,
    result_root: str | Path | None = None,
    legacy_staging_root: str | Path | None = None,
) -> dict[str, Any]:
    """Expose artifact references/routes without host filesystem paths."""

    public = deepcopy(dict(result))
    output_dir = str(public.pop("output_dir", "") or "")
    public.pop("_tmp_dir", None)
    public.pop("tmp_dir", None)
    storage_name = _safe_storage_name(public.get("task_dir"))
    root_value = result_root or output_dir
    root = Path(root_value).expanduser().resolve() if root_value else None
    legacy = Path(legacy_staging_root).expanduser().resolve() if legacy_staging_root else None
    for field, expected_name in RGB_RESULT_ARTIFACT_FIELDS.items():
        value = public.get(field)
        if not value:
            continue
        public[field] = _artifact_public_reference(
            value,
            expected_name,
            result_root=root,
            legacy_staging_root=legacy,
        )
    _finalize_public_routes(public)
    sanitized = sanitize_public_result(public)
    if storage_name:
        sanitized["task_dir"] = storage_name
        if public.get("fertilizer_overlay_png_url"):
            sanitized["fertilizer_overlay_png_url"] = (
                f"/resources/output/{storage_name}/fertilizer_overlay.png"
            )
    if public_local_absolute_path_count(sanitized):
        raise ResultMetadataReferenceOutsideRoot("public RGB result contains a local absolute path")
    if staging_reference_count(sanitized):
        raise ResultMetadataStagingReference("public RGB result")
    return sanitized


__all__ = [
    "RGB_ARTIFACT_ROLES",
    "RGB_DYNAMIC_DOWNLOAD_SUFFIXES",
    "RGB_METADATA_ARTIFACT_FIELDS",
    "RGB_METADATA_FILENAME",
    "RGB_REQUIRED_ARTIFACTS",
    "RGB_RESULT_ARTIFACT_FIELDS",
    "RGB_MUTABLE_SIDECARS",
    "logical_input_reference",
    "normalize_and_write_rgb_metadata",
    "normalize_rgb_metadata",
    "public_rgb_result",
    "repair_rgb_result_metadata",
    "validate_rgb_persisted_sidecars",
    "validate_rgb_result_manifest",
]
