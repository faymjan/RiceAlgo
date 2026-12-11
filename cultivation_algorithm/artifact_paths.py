from __future__ import annotations

from pathlib import Path

ARTIFACT_CANDIDATES: dict[str, tuple[str, ...]] = {
    "input": ("1_input.json", "input.json"),
    "json": ("2_result.json", "result.json", "rice_plan_result.json"),
    "pdf": ("3_report.pdf", "report.pdf", "报告.pdf"),
}

CANONICAL_ARTIFACT_NAMES: dict[str, str] = {
    "input": "1_input.json",
    "json": "2_result.json",
    "pdf": "3_report.pdf",
}


def canonical_task_artifact_path(task_dir: Path, artifact_type: str) -> Path:
    name = CANONICAL_ARTIFACT_NAMES[str(artifact_type).lower()]
    return task_dir / name


def artifact_alias_paths(task_dir: Path, artifact_type: str) -> list[Path]:
    names = ARTIFACT_CANDIDATES.get(str(artifact_type).lower()) or ()
    canonical = CANONICAL_ARTIFACT_NAMES.get(str(artifact_type).lower())
    return [task_dir / name for name in names if name != canonical]


def resolve_task_artifact(task_dir: Path, artifact_type: str) -> Path | None:
    names = ARTIFACT_CANDIDATES.get(str(artifact_type).lower())
    if not names:
        return None
    for name in names:
        candidate = task_dir / name
        if candidate.exists():
            return candidate
    return None


def iter_task_artifact_candidates(output_dir: Path, artifact_type: str):
    names = ARTIFACT_CANDIDATES.get(str(artifact_type).lower()) or ()
    for name in names:
        yield from output_dir.glob(f"**/{name}")


def find_latest_task_artifact(output_dir: Path, artifact_type: str) -> Path | None:
    candidates: list[Path] = []
    seen: set[Path] = set()
    for candidate in iter_task_artifact_candidates(output_dir, artifact_type):
        try:
            resolved = candidate.resolve()
        except Exception:
            resolved = candidate
        if resolved in seen:
            continue
        seen.add(resolved)
        candidates.append(candidate)
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]
