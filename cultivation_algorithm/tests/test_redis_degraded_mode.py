from fastapi.testclient import TestClient

import main


client = TestClient(main.app)


def test_async_pdf_save_uses_in_memory_fallback_when_redis_unavailable(monkeypatch):
    task_id = "memory_fallback_task"
    state = {}

    monkeypatch.setattr(main, "redis_client", None)
    monkeypatch.setattr(main, "_local_task_store", {})
    monkeypatch.setattr(main, "_new_task_id", lambda: task_id)

    def fake_task_set(tid, patch):
        cur = state.get(tid, {}).copy()
        cur.update(patch)
        state[tid] = cur
        main._local_task_store[tid] = cur.copy()

    monkeypatch.setattr(main, "_task_set", fake_task_set)

    class _ImmediateThread:
        def __init__(self, *args, target=None, daemon=None, **kwargs):
            self._target = target if callable(target) else None
        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(main.threading, "Thread", _ImmediateThread)
    monkeypatch.setattr(main, "_resolve_pdf_plan_input", lambda *_args, **_kwargs: ({"summary": {}, "tables": {}, "original_input": {}}, {}))

    import plan_normalization
    monkeypatch.setattr(plan_normalization, "normalize_for_pdf", lambda plan: None)
    monkeypatch.setattr(plan_normalization, "normalize_for_pdf_strict", lambda plan, payload=None: None)
    monkeypatch.setattr(main, "generate_pdf_report", lambda plan, path, strict=False: path.write_bytes(b"%PDF-1.4\n%fake\n"))

    response = main.start_pdf_save_task({"targetYield": 900})

    assert response.status_code == 200
    body = main.json.loads(response.body.decode("utf-8"))
    assert body["data"]["task_id"] == task_id
    assert task_id in main._local_task_store
    assert main._local_task_store[task_id]["status"] == "SUCCESS"


def test_progress_endpoint_reads_from_in_memory_fallback_when_redis_unavailable(monkeypatch):
    task_id = "test_task"
    monkeypatch.setattr(main, "redis_client", None)
    monkeypatch.setattr(main, "_local_task_store", {
        task_id: {
            "status": "RUNNING",
            "progress": 42,
            "message": "处理中",
            "result": None,
            "error": None,
            "start_time": "2026-03-16T22:58:00",
            "end_time": None,
        }
    })

    response = client.get(f"/api/progress/{task_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 200
    assert body["msg"] == "处理中"
    assert body["data"]["task_id"] == task_id
    assert body["data"]["status"] == "RUNNING"
    assert body["data"]["progress"] == 42
