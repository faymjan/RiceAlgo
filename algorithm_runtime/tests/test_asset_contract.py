from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from algorithm_runtime.asset_contract import (
    AssetPolicy,
    _download_https,
    materialized_request,
    reject_client_local_paths,
    sanitize_public_result,
    validate_cloud_asset,
)
from algorithm_runtime.tool_contract_v1 import ToolContractError


def _policy(tmp_path: Path) -> AssetPolicy:
    return AssetPolicy(
        staging_root=tmp_path / "staging",
        controlled_root=tmp_path / "controlled",
        https_allowed_hosts=("assets.example.com",),
        object_allowed_buckets=("canonical",),
        max_size_bytes=1024,
        timeout_seconds=2,
        redirect_limit=1,
    )


@pytest.mark.parametrize(
    "reference",
    ["C:/users/me/input.tif", r"\\server\share\input.tif", "file:///tmp/input.tif", "http://example.com/a.tif"],
)
def test_cloud_asset_rejects_local_and_insecure_references(tmp_path, reference):
    with pytest.raises(ToolContractError):
        validate_cloud_asset(
            {"reference": reference, "sha256": "a" * 64, "content_type": "image/tiff"},
            _policy(tmp_path),
        )


def test_cloud_asset_rejects_private_ip_ssrf(tmp_path):
    with pytest.raises(ToolContractError, match="allowlist"):
        validate_cloud_asset(
            {"reference": "https://127.0.0.1/metadata", "sha256": "a" * 64, "content_type": "image/tiff"},
            _policy(tmp_path),
        )


def test_controlled_asset_materializes_and_cleans_up(tmp_path):
    policy = _policy(tmp_path)
    source = policy.controlled_root / "canonical" / "scene.tif"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"canonical-raster-bytes")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    request = {
        "inputs": [{
            "asset_id": "scene-1",
            "asset_type": "SATELLITE_SCENE",
            "reference": "asset://canonical/scene.tif",
            "sha256": digest,
            "size_bytes": source.stat().st_size,
            "content_type": "image/tiff",
            "bands": {"red": {"scale": 0.0001, "offset": -0.1}},
        }]
    }
    with materialized_request(request, policy=policy) as local:
        materialized = Path(local["inputs"][0]["reference"])
        assert materialized.read_bytes() == source.read_bytes()
        assert local["inputs"][0]["bands"] == request["inputs"][0]["bands"]
        assert local["inputs"][0]["materialized_from"] == "asset://canonical/scene.tif"
    assert not materialized.exists()


def test_controlled_asset_checksum_mismatch_fails_closed(tmp_path):
    policy = _policy(tmp_path)
    source = policy.controlled_root / "canonical" / "scene.tif"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"wrong")
    with pytest.raises(ToolContractError, match="sha256"):
        with materialized_request({"inputs": [{
            "asset_id": "scene-1", "asset_type": "SATELLITE_SCENE",
            "reference": "asset://canonical/scene.tif", "sha256": "0" * 64,
            "size_bytes": 5, "content_type": "image/tiff",
        }]}, policy=policy):
            pass


def test_https_redirect_cannot_downgrade_to_http(monkeypatch, tmp_path):
    import algorithm_runtime.asset_contract as module

    class RedirectResponse:
        status_code = 302
        headers = {"location": "http://assets.example.com/insecure.tif"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def stream(self, *_args, **_kwargs):
            return RedirectResponse()

    monkeypatch.setattr(module, "_validate_public_host", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("httpx.Client", FakeClient)

    with pytest.raises(ToolContractError, match="HTTPS"):
        _download_https(
            "https://assets.example.com/original.tif",
            tmp_path / "asset.tif",
            _policy(tmp_path),
        )


@pytest.mark.parametrize("value", ["C:/private/input.tif", "/srv/private/input.tif", "resources/input.tif"])
def test_nested_parameter_cannot_smuggle_local_path(value):
    with pytest.raises(ToolContractError, match="本地路径"):
        reject_client_local_paths({"parameters": {"legacy_payload": {"input_file_path": value}}})


def test_public_result_removes_paths_and_redacts_signed_url():
    sanitized = sanitize_public_result({
        "output_path": "C:/private/output.tif",
        "relative_path": "task/output.tif",
        "download": "/internal/download/output.tif",
        "source_url": "https://assets.example.com/output.tif?signature=secret",
        "artifact": "/artifacts/a-1",
        "scientific_value": 42,
    })
    assert "output_path" not in sanitized
    assert "relative_path" not in sanitized
    assert "download" not in sanitized
    assert sanitized["source_url"] == "https://assets.example.com/output.tif"
    assert sanitized["artifact"] == "/artifacts/a-1"
    assert sanitized["scientific_value"] == 42
