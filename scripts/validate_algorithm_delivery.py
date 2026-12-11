from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "docs" / "algorithm_integration_handoff" / "delivery_manifest.json"
REQUIRED_FIELDS = {
    "algorithm_key",
    "native_algorithm_id",
    "algorithm_version",
    "build_git_sha",
    "execution_type",
    "primary_entrypoint",
    "secondary_entrypoint",
    "request_schema",
    "response_schema",
    "error_mapping",
    "artifact_types",
    "typical_runtime",
    "integration_status",
    "scientific_validation_status",
    "external_dependency_status",
    "known_limitations",
    "golden_case_path",
}
EXPECTED_PRIMARY = {
    "rice_cultivation_plan": "POST /api/full-plan/pdf/save",
    "rice_phenology_prediction": "POST /api/predict",
    "rgb_fertilizer_prescription": "POST /api/start-prescription",
    "uav_multispectral_fertilizer_prescription": "POST /api/start-prescription",
    "satellite_fertilizer_prescription": "POST /api/gen-rx-from-upload",
}


def _git_index_bytes(relative: str) -> bytes:
    """Read canonical bytes from the Git index, independent of CRLF/worktree edits."""
    try:
        return subprocess.check_output(["git", "show", f":{relative}"], cwd=ROOT)
    except subprocess.CalledProcessError:
        return (ROOT / relative).read_bytes()


def _source_digest(files: list[str]) -> str:
    digest = hashlib.sha256()
    for relative in files:
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_git_index_bytes(relative))
        digest.update(b"\0")
    return digest.hexdigest()


def validate_delivery_manifest(path: Path = DEFAULT_MANIFEST) -> list[str]:
    errors: list[str] = []
    payload = json.loads(path.read_text(encoding="utf-8"))
    algorithms = payload.get("algorithms") or []
    if len(algorithms) != 5:
        errors.append(f"expected 5 algorithms, got {len(algorithms)}")

    try:
        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, encoding="utf-8"
        ).strip()
    except Exception as exc:
        errors.append(f"cannot read git HEAD: {exc}")
        head = ""

    seen: set[str] = set()
    for algorithm in algorithms:
        key = str(algorithm.get("algorithm_key") or "")
        missing = REQUIRED_FIELDS - set(algorithm)
        if missing:
            errors.append(f"{key or '<missing-key>'}: missing fields {sorted(missing)}")
            continue
        if key in seen:
            errors.append(f"duplicate algorithm_key: {key}")
        seen.add(key)
        if algorithm["primary_entrypoint"] != EXPECTED_PRIMARY.get(key):
            errors.append(f"{key}: unexpected primary_entrypoint")
        if not re.fullmatch(r"\d+\.\d+\.\d+", str(algorithm["algorithm_version"])):
            errors.append(f"{key}: algorithm_version is not semver")
        build_git_sha = str(algorithm["build_git_sha"])
        if subprocess.run(
            ["git", "merge-base", "--is-ancestor", build_git_sha, head],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode != 0:
            errors.append(f"{key}: build_git_sha is not an ancestor of HEAD")
        for ref_field in ("request_schema", "response_schema", "golden_case_path"):
            if not (ROOT / str(algorithm[ref_field])).exists():
                errors.append(f"{key}: missing {ref_field} path {algorithm[ref_field]}")
        source_files = algorithm.get("build_source_files") or []
        if not source_files or any(not (ROOT / relative).is_file() for relative in source_files):
            errors.append(f"{key}: build_source_files missing or invalid")
        elif _source_digest(source_files) != algorithm.get("build_source_sha256"):
            errors.append(f"{key}: build_source_sha256 mismatch")
        if not isinstance(algorithm["error_mapping"], dict) or not algorithm["error_mapping"]:
            errors.append(f"{key}: error_mapping must be non-empty object")
        if not isinstance(algorithm["artifact_types"], list) or not algorithm["artifact_types"]:
            errors.append(f"{key}: artifact_types must be non-empty list")

    if seen != set(EXPECTED_PRIMARY):
        errors.append(f"algorithm key set mismatch: {sorted(seen)}")

    satellite = next((item for item in algorithms if item.get("algorithm_key") == "satellite_fertilizer_prescription"), {})
    if satellite.get("secondary_entrypoint") != "POST /api/gen-rx-from-auto":
        errors.append("satellite secondary entrypoint must remain auto STAC")
    if satellite.get("external_dependency_status") not in {
        "SECONDARY_ENTRYPOINT_AVAILABLE_NO_SCENE_FOR_AUDIT_WINDOW",
        "SECONDARY_ENTRYPOINT_AVAILABLE",
        "SECONDARY_ENTRYPOINT_UNAVAILABLE",
    }:
        errors.append("satellite automatic STAC dependency status is invalid")

    phenology = next((item for item in algorithms if item.get("algorithm_key") == "rice_phenology_prediction"), {})
    if phenology.get("integration_status") != "EXTERNAL_PROVIDER_INTEGRATION_READY":
        errors.append("phenology must be external-provider integration ready")
    if phenology.get("scientific_validation_status") != "PROVIDER_OWNED":
        errors.append("phenology scientific validation must remain provider-owned")
    if phenology.get("maintenance_owner") != "EXTERNAL_PROVIDER":
        errors.append("phenology maintenance owner must remain external provider")
    return errors


def main() -> int:
    errors = validate_delivery_manifest()
    if errors:
        print(json.dumps({"status": "FAIL", "errors": errors}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps({"status": "PASS", "algorithms": 5}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
