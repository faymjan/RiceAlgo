import asyncio

import web_app
from web_app import AsgiLimitUploadSize, _save_upload_file_async


TWO_GIB_BYTES = 2 * 1024 * 1024 * 1024


def test_registered_default_upload_limit_is_two_gib():
    middleware = next(item for item in web_app.app.user_middleware if item.cls is AsgiLimitUploadSize)
    assert middleware.kwargs["max_upload_bytes"] == TWO_GIB_BYTES


def test_two_gib_env_limit_rejects_virtual_overflow_with_dynamic_message(monkeypatch):
    """Exercise 2 GiB + 1 byte without allocating a multi-gigabyte buffer."""

    class VirtualBody:
        def __bool__(self):
            return True

        def __len__(self):
            return TWO_GIB_BYTES + 1

    async def _run():
        async def app(scope, receive, send):
            await receive()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"OK"})

        monkeypatch.setenv("MAX_UPLOAD_BYTES", str(TWO_GIB_BYTES))
        middleware = AsgiLimitUploadSize(app, max_upload_bytes=1024)
        assert middleware._get_limit() == 2147483648

        scope = {"type": "http", "asgi": {"version": "3.0"}, "method": "POST", "path": "/upload", "headers": []}

        async def receive():
            return {"type": "http.request", "body": VirtualBody(), "more_body": True}

        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        await middleware(scope, receive, send)
        assert any(message.get("status") == 413 for message in sent)
        body = next(message["body"] for message in sent if message.get("type") == "http.response.body")
        assert b"PAYLOAD_TOO_LARGE" in body
        assert b"2048 MB" in body

    asyncio.run(_run())


def test_virtual_four_by_300_mib_request_passes_two_gib_limit(monkeypatch):
    """Prove the old ~1 GiB threshold is crossed without allocating 1.2 GiB."""
    request_bytes = 4 * 300 * 1024 * 1024

    class VirtualBody:
        def __bool__(self):
            return True

        def __len__(self):
            return request_bytes

    async def _run():
        received_lengths: list[int] = []

        async def app(scope, receive, send):
            message = await receive()
            received_lengths.append(len(message["body"]))
            await send({"type": "http.response.start", "status": 202, "headers": []})
            await send({"type": "http.response.body", "body": b"accepted"})

        monkeypatch.setenv("MAX_UPLOAD_BYTES", str(TWO_GIB_BYTES))
        middleware = AsgiLimitUploadSize(app, max_upload_bytes=1024)

        async def receive():
            return {"type": "http.request", "body": VirtualBody(), "more_body": False}

        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        await middleware(
            {"type": "http", "asgi": {"version": "3.0"}, "method": "POST", "path": "/upload", "headers": []},
            receive,
            send,
        )
        assert received_lengths == [request_bytes]
        assert any(message.get("status") == 202 for message in sent)
        assert not any(message.get("status") == 413 for message in sent)

    asyncio.run(_run())


def test_tiff_upload_is_saved_in_one_mib_chunks(tmp_path):
    payload = b"II*\x00" + (b"x" * (2 * 1024 * 1024 + 321))

    class FakeUpload:
        filename = "streamed_input.tif"

        def __init__(self):
            self.offset = 0
            self.requested_sizes: list[int] = []

        async def read(self, size=-1):
            self.requested_sizes.append(size)
            if size < 0:
                size = len(payload) - self.offset
            chunk = payload[self.offset : self.offset + size]
            self.offset += len(chunk)
            return chunk

        async def seek(self, offset):
            self.offset = offset

    upload = FakeUpload()
    target = tmp_path / "streamed_input.tif"
    asyncio.run(_save_upload_file_async(upload, str(target)))

    assert target.read_bytes() == payload
    data_reads = [size for size in upload.requested_sizes if size != 4]
    assert data_reads
    assert max(data_reads) == 1024 * 1024


def test_chunked_streaming_body_is_blocked_by_asgi_limiter():
    """Regression test: limiter must block streaming bodies even w/o Content-Length.

    We avoid TestClient/httpx because some versions may not fully consume the
    request body for 404/400 responses, which makes streaming-body tests flaky.
    """

    async def _run():
        async def app(scope, receive, send):
            # Minimal ASGI app that drains body, then responds. If limiter doesn't
            # cut off streaming bodies, this coroutine would never finish.
            while True:
                msg = await receive()
                if msg.get("type") != "http.request":
                    break
                if not msg.get("more_body", False):
                    break

            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"OK"})

        mw = AsgiLimitUploadSize(app, max_upload_bytes=1024)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "method": "POST",
            "path": "/__no_such_endpoint__",
            "headers": [(b"content-type", b"application/octet-stream")],
        }

        receive_calls = 0

        async def receive():
            nonlocal receive_calls
            receive_calls += 1
            await asyncio.sleep(0)
            # 2048B per chunk; exceed 1024 quickly.
            return {"type": "http.request", "body": b"x" * 2048, "more_body": True}

        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        await mw(scope, receive, send)

        assert any(m.get("type") == "http.response.start" and m.get("status") == 413 for m in sent), sent
        body_msgs = [m for m in sent if m.get("type") == "http.response.body"]
        assert body_msgs, sent
        body = body_msgs[-1].get("body") or b""
        assert b"PAYLOAD_TOO_LARGE" in body
        assert receive_calls <= 10, f"receive() called too many times: {receive_calls}"

    asyncio.run(_run())
