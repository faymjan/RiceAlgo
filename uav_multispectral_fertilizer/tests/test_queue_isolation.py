from __future__ import annotations

import pytest

import task_queue


def test_production_requires_external_queue_by_default(monkeypatch):
    monkeypatch.delenv("REQUIRE_REDIS_QUEUE", raising=False)
    monkeypatch.setenv("SMART_ENV", "production")
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("SMART_RICE_REDIS_URL", raising=False)

    assert task_queue._require_redis_queue() is True
    with pytest.raises(RuntimeError, match="REDIS_REQUIRED"):
        task_queue.enqueue_generate_prescription(
            task_id="isolated-job",
            params={},
            img_path="unused.tif",
            runner=lambda *_args, **_kwargs: None,
        )


def test_development_keeps_explicit_local_fallback_policy(monkeypatch):
    monkeypatch.delenv("REQUIRE_REDIS_QUEUE", raising=False)
    monkeypatch.setenv("SMART_ENV", "development")
    assert task_queue._require_redis_queue() is False
