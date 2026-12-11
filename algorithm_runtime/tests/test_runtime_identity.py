from __future__ import annotations

import hashlib
from pathlib import Path

from algorithm_runtime.runtime_identity import runtime_source_identity, with_runtime_identity


def test_runtime_source_identity_matches_repository_and_entrypoint() -> None:
    entrypoint = Path(__file__).resolve()
    identity = runtime_source_identity(entrypoint)

    assert len(identity["source_commit"]) == 40
    assert identity["algorithm_commit"] == identity["source_commit"]
    assert identity["source_repo"] == "https://github.com/faymjan/rice-algorithms"
    assert identity["entrypoint"] == "algorithm_runtime/tests/test_runtime_identity.py"
    assert identity["entrypoint_sha256"] == hashlib.sha256(entrypoint.read_bytes()).hexdigest()
    assert isinstance(identity["process_id"], int)


def test_with_runtime_identity_preserves_contract_and_adds_stable_checksum() -> None:
    contract = {
        "algorithm_key": "rgb_fertilization",
        "contract_version": "fertilizer-dose-control/1.0",
        "machine_rate_unit": "kg/mu",
        "dose_control_modes": ["AUTO", "USER_RANGE"],
    }
    first = with_runtime_identity(contract, __file__)
    second = with_runtime_identity(contract, __file__)

    assert first["manifest_contract_sha256"] == second["manifest_contract_sha256"]
    assert first["machine_rate_unit"] == "kg/mu"
    assert first["dose_control_modes"] == ["AUTO", "USER_RANGE"]


def test_container_identity_uses_immutable_build_commit_without_git(monkeypatch) -> None:
    import algorithm_runtime.runtime_identity as identity_module

    commit = "a" * 40
    monkeypatch.setenv("ALGORITHM_GIT_COMMIT", commit)
    monkeypatch.setattr(identity_module, "_git", lambda *_args: None)

    identity = identity_module.runtime_source_identity(__file__)

    assert identity["source_commit"] == commit
    assert identity["algorithm_commit"] == commit
    assert identity["source_worktree_dirty"] is False
