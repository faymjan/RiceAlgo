from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import time

from fastapi.testclient import TestClient

from algorithm_hub import main
from algorithm_hub import platform_api
from algorithm_runtime.asset_contract import AssetPolicy
from algorithm_runtime.platform_runtime import PlatformCoordinator, _result_artifact_candidates
from algorithm_runtime.platform_store import PlatformJobStore
from algorithm_runtime.tool_contract_v1 import build_result_envelope


class FakeClient:
    def __init__(self):
        self.base_urls = {"cultivation": "http://cultivation"}
        self.api_key = "internal-test"
        self.cancelled = set()
        self.submits = 0

    def submit_task(self, request, *, tool_id=None):
        self.submits += 1
        return {"task_id": "downstream-1", "status": "QUEUED"}

    def get_task(self, tool_id, task_id):
        if task_id in self.cancelled:
            return {"task_id": task_id, "status": "CANCELLED", "progress_percent": 10}
        return {"task_id": task_id, "status": "SUCCEEDED", "progress_percent": 100}

    def get_result(self, tool_id, task_id):
        return build_result_envelope(
            tool_id=tool_id,
            task_id=task_id,
            domain_result={
                "plan": "ok",
                "output_path": "C:/private/result.json",
                "source_url": "https://assets.example.com/result.json?signature=secret",
            },
        )

    def cancel_task(self, tool_id, task_id):
        self.cancelled.add(task_id)
        return {"accepted": True}


class RunningClient(FakeClient):
    def get_task(self, tool_id, task_id):
        if task_id in self.cancelled:
            return {"task_id": task_id, "status": "CANCELLED", "progress_percent": 10}
        return {"task_id": task_id, "status": "RUNNING", "progress_percent": 10}


class BatchClient(FakeClient):
    def submit_batch(self, request, *, tool_id=None):
        self.submits += 1
        return {"batch_id": "downstream-batch-1", "status": "QUEUED"}

    def get_batch(self, tool_id, batch_id):
        return {"batch_id": batch_id, "status": "SUCCEEDED", "progress_percent": 100}

    def get_batch_result(self, tool_id, batch_id):
        return {"batch_id": batch_id, "items": [{"item_id": "field-a", "status": "SUCCEEDED"}]}

    def cancel_batch(self, tool_id, batch_id):
        self.cancelled.add(batch_id)
        return {"accepted": True}


class CachedSatelliteClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.materialized_path_seen = False

    def submit_task(self, request, *, tool_id=None):
        self.submits += 1
        self.materialized_path_seen = Path(request["inputs"][0]["reference"]).is_file()
        return {"task_id": "cached-satellite-1", "status": "QUEUED"}


def _coordinator(tmp_path, fake):
    policy = AssetPolicy(
        staging_root=tmp_path / "staging", controlled_root=tmp_path / "controlled",
        https_allowed_hosts=(), object_allowed_buckets=(), max_size_bytes=1024,
        timeout_seconds=1, redirect_limit=0,
    )
    value = PlatformCoordinator(PlatformJobStore(tmp_path / "jobs.sqlite3"), fake, policy)
    value.poll_seconds = 0.01
    return value


def _headers(consumer="SMART_RICE"):
    return {
        "X-Consumer-ID": consumer,
        "X-API-Key": "smart-secret" if consumer == "SMART_RICE" else "agent-secret",
        "X-Request-ID": "request-1",
        "X-Trace-ID": "trace-1",
    }


def test_nested_batch_artifact_candidates_are_discovered_once():
    result = {
        "artifacts": [{"artifact_id": "top", "reference": "/download/top"}],
        "domain_result": {
            "field_results": [{"artifacts": [{"artifact_id": "child", "reference": "/download/child"}]}]
        },
    }
    assert [item["artifact_id"] for item in _result_artifact_candidates(result)] == ["top", "child"]


def _wait(client, job_id, status):
    for _ in range(100):
        body = client.get(f"/jobs/{job_id}", headers=_headers()).json()
        if body.get("status") == status:
            return body
        time.sleep(0.01)
    raise AssertionError(f"job did not reach {status}: {body}")


def _batch_payload():
    values = {
        "organic_matter_g_per_kg": 28.5,
        "total_n_g_per_kg": 1.8,
        "alkali_hydrolyzable_n_mg_per_kg": 121,
        "available_p_mg_per_kg": 24,
        "available_k_mg_per_kg": 110,
    }
    return {
        "tool_id": "cultivation",
        "items": [{
            "item_id": "field-a",
            "field_context": {"field_id": "field-a"},
            "inputs": {
                "sampling_binding": {
                    "external_dataset_id": "dataset-a",
                    "dataset_checksum": "sha256:dataset-a",
                    "sampling_date": "2026-05-01",
                    "points": [{"point_id": "point-a", "field_id": "field-a", "values": values}],
                },
                "algorithm_input": {
                    "externalSoil": {key: values[key] for key in ("organic_matter_g_per_kg", "total_n_g_per_kg")},
                    "soilTest": {key: values[key] for key in (
                        "alkali_hydrolyzable_n_mg_per_kg", "available_p_mg_per_kg", "available_k_mg_per_kg"
                    )},
                },
            },
            "parameters": {},
        }],
        "execution": {"batch_item_concurrency": 1, "idempotency_key": "batch-idem-1"},
    }


def test_platform_fails_closed_when_service_keys_absent(monkeypatch):
    for name in ("PLATFORM_SERVICE_API_KEYS_JSON", "SMART_RICE_PLATFORM_API_KEY", "RICE_AGENT_PLATFORM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    client = TestClient(main.app)
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 503
    assert client.get("/algorithms").status_code == 503


def test_production_readiness_requires_live_dependencies_and_release_identity(monkeypatch, tmp_path):
    monkeypatch.setenv("SMART_ENV", "production")
    monkeypatch.setenv("PLATFORM_SERVICE_API_KEYS_JSON", '{"SMART_RICE":"smart-secret","RICE_AGENT":"agent-secret"}')
    monkeypatch.setenv("INTERNAL_ALGORITHM_API_KEY", "internal-test")
    monkeypatch.setenv("PLATFORM_JOB_DB_PATH", str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setenv("PLATFORM_ASSET_STAGING_ROOT", str(tmp_path / "staging"))
    monkeypatch.setenv("PLATFORM_GATEWAY_IMAGE_DIGEST", "sha256:" + "a" * 64)
    for name in (
        "CULTIVATION_IMAGE_DIGEST", "RGB_IMAGE_DIGEST", "M3M_IMAGE_DIGEST",
        "SATELLITE_IMAGE_DIGEST", "PHENOLOGY_ADAPTER_IMAGE_DIGEST",
    ):
        monkeypatch.setenv(name, "sha256:" + "b" * 64)
    monkeypatch.setattr(platform_api, "artifact_storage_ready", lambda: True)

    async def services_ready():
        return {"service_cultivation": True, "service_satellite_fertilization": True}

    monkeypatch.setattr(platform_api, "_service_readiness", services_ready)
    ready, checks = asyncio.run(platform_api._readiness())
    assert ready is True
    assert all(checks.values())


def test_catalog_submit_result_idempotency_and_source_identity(monkeypatch, tmp_path):
    monkeypatch.setenv("PLATFORM_SERVICE_API_KEYS_JSON", '{"SMART_RICE":"smart-secret","RICE_AGENT":"agent-secret"}')
    monkeypatch.setenv("ARTIFACT_STORAGE_ROOT", str(tmp_path / "artifacts"))
    import algorithm_runtime.artifact_storage as artifact_storage
    monkeypatch.setattr(artifact_storage, "_BACKEND", "local")
    monkeypatch.setattr(artifact_storage, "_LOCAL_ROOT", tmp_path / "artifacts")
    fake = FakeClient()
    runtime = _coordinator(tmp_path, fake)
    monkeypatch.setattr(platform_api, "coordinator", runtime)

    with TestClient(main.app) as client:
        catalog = client.get("/algorithms", headers=_headers())
        assert catalog.status_code == 200
        assert catalog.json()["total"] == 5
        assert catalog.json()["algorithms"][1]["origin_type"] == "EXTERNAL_BLACKBOX"
        versions = client.get("/version").json()["services"]
        catalog_fingerprints = {
            item["tool_id"]: item["algorithm_manifest_fingerprint"]
            for item in catalog.json()["algorithms"]
        }
        assert all(
            catalog_fingerprints[item["algorithm_key"]] == item["algorithm_manifest_fingerprint"]
            for item in versions
        )

        payload = {
            "tool_id": "cultivation", "parameters": {"legacy_payload": {"base_info": {"variety": "test"}}},
            "execution": {"mode": "ASYNC", "idempotency_key": "idem-platform-1"},
        }
        submitted = client.post("/algorithms/cultivation/jobs", headers=_headers(), json=payload)
        assert submitted.status_code == 202
        job_id = submitted.json()["job_id"]
        finished = _wait(client, job_id, "SUCCEEDED")
        assert finished["consumer_id"] == "SMART_RICE"

        result = client.get(f"/jobs/{job_id}/result", headers=_headers()).json()["result"]
        provenance = result["provenance"]
        assert provenance["algorithm_key"] == "cultivation"
        assert provenance["git_repository"].endswith("rice-algorithms")
        assert provenance["algorithm_manifest_fingerprint"]
        assert provenance["parameter_hash"]
        assert result["artifacts"][0]["reference"].startswith("/artifacts/")
        assert result["artifacts"][0]["retention_class"] == "EVIDENCE"
        assert not result["artifacts"][0]["reference"].startswith(("C:", "/tmp", "/opt"))
        assert "output_path" not in result["domain_result"]
        assert result["domain_result"]["source_url"] == "https://assets.example.com/result.json"
        artifact_download = client.get(result["artifacts"][0]["reference"], headers=_headers())
        assert artifact_download.status_code == 200
        evidence = artifact_download.json()
        assert evidence["provenance"]["git_commit"] == provenance["git_commit"]
        assert "output_path" not in evidence["domain_result"]

        repeated = client.post("/algorithms/cultivation/jobs", headers=_headers(), json=payload)
        assert repeated.status_code == 200
        assert repeated.json()["job_id"] == job_id
        assert fake.submits == 1

        assert client.get(f"/jobs/{job_id}", headers=_headers("RICE_AGENT")).status_code == 404
        assert client.get(result["artifacts"][0]["reference"], headers=_headers("RICE_AGENT")).status_code == 404

        local_path = client.post(
            "/algorithms/cultivation/jobs",
            headers=_headers(),
            json={
                "parameters": {"legacy_payload": {"input_file_path": "E:/private/input.tif"}},
                "execution": {"idempotency_key": "reject-local-path"},
            },
        )
        assert local_path.status_code == 422
        assert local_path.json()["detail"]["category"] == "INVALID_INPUT"


def test_cancel_is_forwarded_to_downstream(monkeypatch, tmp_path):
    monkeypatch.setenv("PLATFORM_SERVICE_API_KEYS_JSON", '{"SMART_RICE":"smart-secret","RICE_AGENT":"agent-secret"}')
    fake = RunningClient()
    runtime = _coordinator(tmp_path, fake)
    monkeypatch.setattr(platform_api, "coordinator", runtime)
    with TestClient(main.app) as client:
        response = client.post(
            "/algorithms/cultivation/jobs", headers=_headers(),
            json={"tool_id": "cultivation", "parameters": {}, "execution": {"mode": "ASYNC", "idempotency_key": "cancel-1"}},
        )
        job_id = response.json()["job_id"]
        for _ in range(100):
            current = runtime.store.get(job_id)
            if current and current.get("external_task_id"):
                break
            time.sleep(0.01)
        assert current["external_task_id"] == "downstream-1"
        cancelled = client.post(f"/jobs/{job_id}/cancel", headers=_headers())
        assert cancelled.status_code == 202
        _wait(client, job_id, "CANCELLED")
        assert "downstream-1" in fake.cancelled


def test_restart_recovers_accepted_downstream_task(monkeypatch, tmp_path):
    import algorithm_runtime.artifact_storage as artifact_storage
    monkeypatch.setattr(artifact_storage, "_BACKEND", "local")
    monkeypatch.setattr(artifact_storage, "_LOCAL_ROOT", tmp_path / "artifacts")
    store = PlatformJobStore(tmp_path / "jobs.sqlite3")
    record, _ = store.create(
        kind="JOB", algorithm_key="cultivation", consumer_id="SMART_RICE",
        request_id="r", trace_id="t", idempotency_key="i", request_fingerprint="f",
        durable_request={}, provenance={"algorithm_key": "cultivation"},
    )
    store.update(record["job_id"], status="RUNNING", external_task_id="downstream-1")
    runtime = _coordinator(tmp_path, FakeClient())

    async def scenario():
        await runtime.startup()
        for _ in range(100):
            current = store.get(record["job_id"])
            if current["status"] == "SUCCEEDED":
                break
            await asyncio.sleep(0.01)
        await runtime.shutdown()
        return current

    recovered = asyncio.run(scenario())
    assert recovered["status"] == "SUCCEEDED"


def test_restart_before_dispatch_is_honestly_failed(tmp_path):
    store = PlatformJobStore(tmp_path / "jobs.sqlite3")
    record, _ = store.create(
        kind="JOB", algorithm_key="cultivation", consumer_id="SMART_RICE",
        request_id="r", trace_id="t", idempotency_key="restart-before-dispatch",
        request_fingerprint="f", durable_request={}, provenance={},
    )
    runtime = _coordinator(tmp_path, FakeClient())

    async def scenario():
        await runtime.startup()
        current = store.get(record["job_id"])
        await runtime.shutdown()
        return current

    recovered = asyncio.run(scenario())
    assert recovered["status"] == "FAILED"
    assert recovered["error"]["detail"]["code"] == "GATEWAY_RESTART_BEFORE_DISPATCH"


def test_platform_batch_is_durable_idempotent_and_returns_v1_result(monkeypatch, tmp_path):
    monkeypatch.setenv("PLATFORM_SERVICE_API_KEYS_JSON", '{"SMART_RICE":"smart-secret","RICE_AGENT":"agent-secret"}')
    import algorithm_runtime.artifact_storage as artifact_storage
    monkeypatch.setattr(artifact_storage, "_BACKEND", "local")
    monkeypatch.setattr(artifact_storage, "_LOCAL_ROOT", tmp_path / "artifacts")
    fake = BatchClient()
    runtime = _coordinator(tmp_path, fake)
    monkeypatch.setattr(platform_api, "coordinator", runtime)

    with TestClient(main.app) as client:
        submitted = client.post("/algorithms/cultivation/batches", headers=_headers(), json=_batch_payload())
        assert submitted.status_code == 202
        batch_id = submitted.json()["batch_id"]
        for _ in range(100):
            current = client.get(f"/batches/{batch_id}", headers=_headers()).json()
            if current["status"] == "SUCCEEDED":
                break
            time.sleep(0.01)
        result = client.get(f"/batches/{batch_id}/result", headers=_headers())
        assert result.status_code == 200
        assert result.json()["result"]["tool_contract_version"] == "1"
        assert result.json()["result"]["provenance"]["algorithm_key"] == "cultivation"
        replay = client.post("/algorithms/cultivation/batches", headers=_headers(), json=_batch_payload())
        assert replay.status_code == 200
        assert replay.json()["batch_id"] == batch_id
        assert fake.submits == 1


def test_provider_failure_is_separate_from_cached_satellite_computation(monkeypatch, tmp_path):
    monkeypatch.setenv("PLATFORM_SERVICE_API_KEYS_JSON", '{"SMART_RICE":"smart-secret","RICE_AGENT":"agent-secret"}')
    monkeypatch.setenv("STAC_API_URL", "http://127.0.0.1:9/private-provider")
    import algorithm_runtime.artifact_storage as artifact_storage
    monkeypatch.setattr(artifact_storage, "_BACKEND", "local")
    monkeypatch.setattr(artifact_storage, "_LOCAL_ROOT", tmp_path / "artifacts")
    fake = CachedSatelliteClient()
    runtime = _coordinator(tmp_path, fake)
    source = runtime.asset_policy.controlled_root / "canonical" / "scene.tif"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"cached-radiometry-preserving-scene")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setattr(platform_api, "coordinator", runtime)

    with TestClient(main.app) as client:
        provider = client.get(
            "/algorithms/satellite_fertilization/provider-health", headers=_headers()
        )
        assert provider.status_code == 503
        assert provider.json()["provider_status"] == "MISCONFIGURED"
        assert provider.json()["cached_computation_ready"] is True
        assert provider.json()["required_for_cached_computation"] is False

        submitted = client.post(
            "/algorithms/satellite_fertilization/jobs",
            headers=_headers(),
            json={
                "inputs": [{
                    "asset_id": "cached-scene",
                    "asset_type": "SATELLITE_SCENE",
                    "reference": "asset://canonical/scene.tif",
                    "sha256": digest,
                    "size_bytes": source.stat().st_size,
                    "content_type": "image/tiff",
                    "bands": {"red": {"scale": 0.0001, "offset": -0.1}},
                }],
                "parameters": {},
                "execution": {"mode": "ASYNC", "idempotency_key": "cached-satellite-idem"},
            },
        )
        assert submitted.status_code == 202
        _wait(client, submitted.json()["job_id"], "SUCCEEDED")
        assert fake.materialized_path_seen is True


def test_failed_promotion_removes_partial_artifact(monkeypatch, tmp_path):
    import algorithm_runtime.artifact_storage as artifact_storage

    monkeypatch.setattr(artifact_storage, "_BACKEND", "local")
    monkeypatch.setattr(artifact_storage, "_LOCAL_ROOT", tmp_path / "artifacts")
    runtime = _coordinator(tmp_path, FakeClient())
    record, _ = runtime.store.create(
        kind="JOB", algorithm_key="cultivation", consumer_id="SMART_RICE",
        request_id="r", trace_id="t", idempotency_key="partial-cleanup",
        request_fingerprint="f", durable_request={}, provenance={},
    )
    stored = artifact_storage.save_artifact(
        algorithm_key="cultivation", job_id=record["job_id"], file_name="partial.json",
        data=b"partial", mime_type="application/json",
    )
    runtime.store.add_artifact(
        artifact_id="partial", job_id=record["job_id"], metadata={},
        storage_uri=stored["storage_uri"], retention_class="RESULT",
    )

    asyncio.run(runtime._fail(record["job_id"], "INTERNAL_ERROR", "promotion failed"))

    assert runtime.store.get(record["job_id"])["status"] == "FAILED"
    assert runtime.store.get_artifact("partial") is None
    assert not Path(stored["storage_uri"]).exists()
