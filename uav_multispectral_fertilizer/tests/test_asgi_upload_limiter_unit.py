import asyncio

from web_app import AsgiLimitUploadSize


def test_chunked_streaming_body_is_blocked_by_asgi_limiter():
    """Bypass TestClient/httpx and assert at raw ASGI level.

    We simulate a chunked request body with no Content-Length, where the client
    keeps streaming chunks indefinitely.

    Contract:
    - When cumulative received bytes exceeds MAX_UPLOAD_BYTES, middleware must
      force a 413 JSON response with code=PAYLOAD_TOO_LARGE.
    - Middleware must cut off reading early (i.e., not keep consuming chunks
      forever once the limit is exceeded).
    """

    async def _run():
        async def app(scope, receive, send):
            # Minimal ASGI app that *drains* the request body and then responds.
            # If the limiter doesn't cut the stream, this app would never finish.
            while True:
                msg = await receive()
                if msg.get("type") != "http.request":
                    break
                if not msg.get("more_body", False):
                    break
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"OK"})

        # Set low limit so we exceed it quickly.
        mw = AsgiLimitUploadSize(app, max_upload_bytes=1024)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "method": "POST",
            "path": "/upload",
            "headers": [],
        }

        receive_calls = 0

        async def receive():
            nonlocal receive_calls
            receive_calls += 1
            # Yield a repeating stream of chunks ("infinite" body).
            # Use a size that exceeds the limit within a small number of calls.
            await asyncio.sleep(0)
            return {"type": "http.request", "body": b"x" * 600, "more_body": True}

        sent: list[dict] = []

        async def send(message):
            sent.append(message)

        await mw(scope, receive, send)

        # 413 must be produced.
        assert any(m.get("type") == "http.response.start" and m.get("status") == 413 for m in sent), sent
        body_msgs = [m for m in sent if m.get("type") == "http.response.body"]
        assert body_msgs, sent
        body = body_msgs[-1].get("body") or b""
        assert b"PAYLOAD_TOO_LARGE" in body

        # Must not keep draining unboundedly; the limiter should cut off quickly.
        # With 600B chunks and 1024B limit, we should exceed at call #2, and the
        # downstream app should terminate within a small constant factor.
        assert receive_calls <= 10, f"receive() called too many times: {receive_calls}"

    asyncio.run(_run())
