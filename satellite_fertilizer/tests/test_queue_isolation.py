from __future__ import annotations

import pytest

import tasks


def test_production_requires_external_queue_by_default(monkeypatch):
    monkeypatch.delenv("REQUIRE_REDIS_QUEUE", raising=False)
    monkeypatch.setenv("SMART_ENV", "production")
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("SMART_RICE_REDIS_URL", raising=False)

    assert tasks._require_redis_queue() is True
    with pytest.raises(RuntimeError, match="REDIS_REQUIRED"):
        tasks.enqueue_generate_prescription(
            task_id="isolated-job",
            params={},
            img_path="unused.tif",
            runner=lambda *_args, **_kwargs: None,
        )


def test_explicit_override_remains_available_for_local_operations(monkeypatch):
    monkeypatch.setenv("SMART_ENV", "production")
    monkeypatch.setenv("REQUIRE_REDIS_QUEUE", "0")
    assert tasks._require_redis_queue() is False
