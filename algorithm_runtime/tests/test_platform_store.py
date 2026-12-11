from __future__ import annotations

from algorithm_runtime.platform_store import IdempotencyConflict, PlatformJobStore


def _create(store: PlatformJobStore, *, fingerprint: str = "fp"):
    return store.create(
        kind="JOB", algorithm_key="cultivation", consumer_id="SMART_RICE",
        request_id="req-1", trace_id="trace-1", idempotency_key="idem-1",
        request_fingerprint=fingerprint, durable_request={"safe": True}, provenance={"source": "test"},
    )


def test_store_persists_terminal_result_across_instances(tmp_path):
    path = tmp_path / "platform.sqlite3"
    first = PlatformJobStore(path)
    record, created = _create(first)
    assert created is True
    first.update(record["job_id"], status="SUCCEEDED", result_json={"ok": True}, progress=100)

    second = PlatformJobStore(path)
    restored = second.get(record["job_id"])
    assert restored["status"] == "SUCCEEDED"
    assert restored["result"] == {"ok": True}


def test_online_backup_restores_terminal_result(tmp_path):
    live = PlatformJobStore(tmp_path / "live" / "platform.sqlite3")
    record, _ = _create(live)
    live.update(record["job_id"], status="SUCCEEDED", result_json={"restorable": True}, progress=100)

    backup = live.backup_to(tmp_path / "backup" / "platform.sqlite3")
    restored = PlatformJobStore(backup).get(record["job_id"])

    assert restored["status"] == "SUCCEEDED"
    assert restored["result"] == {"restorable": True}


def test_store_idempotency_returns_same_job_and_rejects_conflict(tmp_path):
    store = PlatformJobStore(tmp_path / "platform.sqlite3")
    first, created = _create(store)
    second, created_again = _create(store)
    assert created is True and created_again is False
    assert second["job_id"] == first["job_id"]

    try:
        _create(store, fingerprint="different")
    except IdempotencyConflict:
        pass
    else:
        raise AssertionError("different request must not reuse an idempotency key")


def test_store_lists_only_nonterminal_records_for_restart(tmp_path):
    store = PlatformJobStore(tmp_path / "platform.sqlite3")
    record, _ = _create(store)
    assert [item["job_id"] for item in store.recoverable()] == [record["job_id"]]
    store.update(record["job_id"], status="FAILED")
    assert store.recoverable() == []
