"""RGB-specific identity and recovery rules for staged result directories."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from algorithm_runtime.result_promotion import (
    PromotionOutcome,
    ResultPromotionError,
    atomic_promote_directory,
    write_result_identity,
)
from algorithm_runtime.task_cancellation import rebase_payload_paths
from result_manifest import (
    RGB_REQUIRED_ARTIFACTS,
    normalize_and_write_rgb_metadata,
    validate_rgb_result_manifest,
)

_SAFE_STORAGE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$")


def rgb_result_storage_name(display_name: str, task_id: str) -> str:
    """Keep a human display prefix but make storage identity task-unique."""

    display = str(display_name or "").strip()
    identity = str(task_id or "").strip()
    if not display or Path(display).name != display or display in {".", ".."}:
        raise ResultPromotionError("result display name is not a safe directory name")
    if not _SAFE_STORAGE_TOKEN.fullmatch(identity):
        raise ResultPromotionError("task identity is not a safe storage token")
    return f"{display}__{identity}"


def rgb_result_identity(task_id: str, display_name: str) -> dict[str, str]:
    storage_name = rgb_result_storage_name(display_name, task_id)
    return {
        "schema": "rgb-fertilizer/result-identity/v1",
        "algorithm": "rgb_fertilizer",
        "task_id": str(task_id),
        "storage_id": str(task_id),
        "display_name": str(display_name),
        "storage_name": storage_name,
    }


def promote_rgb_result_directory(
    source: str | Path,
    output_root: str | Path,
    task_id: str,
    result: Mapping[str, Any],
    *,
    provenance: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], PromotionOutcome]:
    """Validate, identify and publish a completed RGB result without overwrite."""

    src = Path(source).expanduser().resolve()
    output = Path(output_root).expanduser().resolve()
    display_name = src.name
    identity = rgb_result_identity(task_id, display_name)
    normalized_metadata = normalize_and_write_rgb_metadata(
        src,
        expected_identity=identity,
        provenance=provenance or {},
    )
    write_result_identity(src, identity, RGB_REQUIRED_ARTIFACTS)
    outcome = atomic_promote_directory(
        src,
        output / identity["storage_name"],
        identity,
        required_artifacts=RGB_REQUIRED_ARTIFACTS,
    )
    final_metadata = validate_rgb_result_manifest(
        outcome.destination,
        expected_identity=identity,
    )
    promoted = rebase_payload_paths(
        dict(result),
        ((str(src), str(outcome.destination)), (src.as_posix(), outcome.destination.as_posix())),
    )
    promoted["output_dir"] = str(outcome.destination)
    promoted["metadata_rel"] = "metadata.json"
    promoted["stats"] = final_metadata.get("stats", normalized_metadata.get("stats", {}))
    promoted["task_dir"] = identity["storage_name"]
    promoted["result_display_name"] = display_name
    promoted["result_storage_id"] = identity["storage_id"]
    promoted["result_promotion"] = {
        "storage_name": identity["storage_name"],
        "reused_existing": outcome.reused_existing,
    }
    storage_name = identity["storage_name"]
    promoted["zip_urls"] = {
        "task_zip": f"/api/download-zip/{storage_name}",
        "task_hd_zip": f"/api/download-hd-zip/{storage_name}",
        "pack_prescription": f"/api/download-pack/prescription/{storage_name}",
        "pack_AGB": f"/api/download-pack/AGB/{storage_name}",
        "pack_PNC": f"/api/download-pack/PNC/{storage_name}",
        "pack_NNI": f"/api/download-pack/NNI/{storage_name}",
    }
    promoted["zip_bundles"] = {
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
    if promoted.get("fertilizer_overlay_png_url"):
        promoted["fertilizer_overlay_png_url"] = f"/resources/output/{storage_name}/fertilizer_overlay.png"
    return promoted, outcome


__all__ = [
    "RGB_REQUIRED_ARTIFACTS",
    "promote_rgb_result_directory",
    "rgb_result_identity",
    "rgb_result_storage_name",
]
