from algorithm_runtime import artifact_storage
from algorithm_runtime.artifact_retention import purge_expired_artifacts
from algorithm_runtime.platform_store import PlatformJobStore


def test_expired_artifact_is_deleted_from_storage_and_metadata(monkeypatch, tmp_path):
    monkeypatch.setattr(artifact_storage, "_BACKEND", "local")
    monkeypatch.setattr(artifact_storage, "_LOCAL_ROOT", tmp_path / "objects")
    store = PlatformJobStore(tmp_path / "jobs.sqlite3")
    job, _ = store.create(
        kind="JOB", algorithm_key="cultivation", consumer_id="SMART_RICE",
        request_id="r", trace_id="t", idempotency_key="i", request_fingerprint="f",
        durable_request={}, provenance={},
    )
    saved = artifact_storage.save_artifact(
        algorithm_key="cultivation", job_id=job["job_id"], file_name="result.json",
        data=b"{}", mime_type="application/json",
    )
    store.add_artifact(
        artifact_id="expired", job_id=job["job_id"], metadata={},
        storage_uri=saved["storage_uri"], retention_class="RESULT",
        expires_at="2020-01-01T00:00:00Z",
    )

    result = purge_expired_artifacts(store, as_of="2021-01-01T00:00:00Z")

    assert result["purged_artifact_ids"] == ["expired"]
    assert store.get_artifact("expired") is None
    assert not (tmp_path / "objects" / saved["storage_key"]).exists()
