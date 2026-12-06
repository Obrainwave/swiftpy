from __future__ import annotations

import asyncio
import io
import math
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from swiftpy import (
    Application,
    ConnectionException,
    Http,
    PendingRequest,
    RequestException,
    Sleep,
)
from swiftpy.testing.http_client import TestClient


@pytest.mark.asyncio
async def test_retry_fixed_callable_and_schedule_with_sleep_fake() -> None:
    attempts = 0

    def flaky(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return httpx.Response(503, text=f"fail-{attempts}")
        return httpx.Response(200, json={"ok": True, "attempts": attempts})

    Http.global_options({"transport": httpx.MockTransport(flaky)})

    with Sleep.fake() as fake:
        resp = await Http.retry(3, 100).post("https://api.test/retry")
        assert resp.ok()
        assert resp.json("attempts") == 3
        fake.assert_sequence([timedelta(milliseconds=100), timedelta(milliseconds=100)])

    attempts = 0
    with Sleep.fake() as fake:
        resp2 = await Http.retry(3, lambda attempt, _exc: attempt * 100).post(
            "https://api.test/retry"
        )
        assert resp2.ok()
        fake.assert_sequence([timedelta(milliseconds=100), timedelta(milliseconds=200)])

    attempts = 0
    with Sleep.fake() as fake:
        resp3 = await Http.retry([100, 250]).post("https://api.test/retry")
        assert resp3.ok()
        fake.assert_sequence([timedelta(milliseconds=100), timedelta(milliseconds=250)])


@pytest.mark.asyncio
async def test_retry_when_async_token_refresh_and_throw_false() -> None:
    seen_tokens: list[str | None] = []

    def auth_retry_handler(req: httpx.Request) -> httpx.Response:
        tok = req.headers.get("authorization")
        seen_tokens.append(tok)
        if tok == "Bearer expired-tok":
            return httpx.Response(401, json={"error": "expired"})
        return httpx.Response(200, json={"authed": True})

    Http.global_options({"transport": httpx.MockTransport(auth_retry_handler)})

    async def _refresh_token() -> str:
        return "fresh-tok"

    async def _when_401(exc: Exception, req: PendingRequest) -> bool:
        if not isinstance(exc, RequestException) or exc.response.status() != 401:
            return False
        new_token = await _refresh_token()
        req.with_token(new_token)
        return True

    template = Http.with_token("expired-tok").retry(2, 0, _when_401)
    resp = await template.post("https://api.test/protected")
    assert resp.ok()
    assert seen_tokens == ["Bearer expired-tok", "Bearer fresh-tok"]

    # Calling the shared template again still starts from original configured token
    seen_tokens.clear()
    resp_again = await template.post("https://api.test/protected")
    assert resp_again.ok()
    assert seen_tokens == ["Bearer expired-tok", "Bearer fresh-tok"]

    # retry(throw=False) returns last HttpResponse on exhausted HTTP error
    always_500 = httpx.MockTransport(lambda _r: httpx.Response(500, text="boom"))
    with Sleep.fake():
        last_resp = (
            await Http.with_options({"transport": always_500})
            .retry(3, 50, throw=False)
            .post("https://api.test/fail")
        )
    assert last_resp.status() == 500
    assert last_resp.body() == "boom"

    # ConnectionException still raises even when throw=False
    conn_fail = httpx.MockTransport(
        lambda req: (_ for _ in ()).throw(httpx.ConnectError("down", request=req))
    )
    with Sleep.fake(), pytest.raises(ConnectionException):
        await (
            Http.with_options({"transport": conn_fail})
            .retry(2, 10, throw=False)
            .post("https://api.test/down")
        )


@pytest.mark.asyncio
async def test_retry_replays_disk_stream_payload(tmp_path: Path) -> None:
    seen_bodies: list[bytes] = []
    attempt = 0

    def upload_handler(req: httpx.Request) -> httpx.Response:
        nonlocal attempt
        attempt += 1
        seen_bodies.append(req.content)
        if attempt == 1:
            return httpx.Response(503)
        return httpx.Response(200)

    sample = tmp_path / "payload.bin"
    sample.write_bytes(b"DISK-STREAM-DATA")
    with sample.open("rb") as fh:
        res = (
            await Http.with_options({"transport": httpx.MockTransport(upload_handler)})
            .with_body(fh, "application/octet-stream")
            .retry(2, 0)
            .post("https://api.test/upload")
        )
    assert res.ok()
    assert seen_bodies == [b"DISK-STREAM-DATA", b"DISK-STREAM-DATA"]


@pytest.mark.asyncio
async def test_on_error_and_throw_helpers() -> None:
    def status_handler(req: httpx.Request) -> httpx.Response:
        code = int(req.url.path.strip("/"))
        return httpx.Response(code, json={"user": {"id": 9}, "code": code})

    Http.global_options({"transport": httpx.MockTransport(status_handler)})

    ok_resp = await Http.get("https://api.test/200")
    on_err_called: list[int] = []
    assert ok_resp.on_error(lambda r: on_err_called.append(r.status())) is ok_resp
    assert on_err_called == []
    assert ok_resp.throw().throw_if(True).throw_unless(False) is ok_resp
    assert ok_resp.throw_if_server_error().throw_if_client_error() is ok_resp
    assert ok_resp.throw_unless_status(200)["user"]["id"] == 9

    with pytest.raises(RequestException):
        ok_resp.throw_unless_status(201)

    err_403 = await Http.get("https://api.test/403")
    assert err_403.failed() and err_403.client_error()
    err_403.on_error(lambda r: on_err_called.append(r.status()))
    assert on_err_called == [403]

    await err_403.on_error_async(lambda r: on_err_called.append(r.status() + 1000))
    assert on_err_called == [403, 1403]

    callback_log: list[tuple[int, int]] = []
    with pytest.raises(RequestException) as exc_403:
        err_403.throw(lambda r, e: callback_log.append((r.status(), e.response.status())))
    assert exc_403.value.response is err_403
    assert callback_log == [(403, 403)]

    assert err_403.throw_if(False) is err_403
    assert err_403.throw_unless(True) is err_403
    assert err_403.throw_if_server_error() is err_403

    with pytest.raises(RequestException):
        err_403.throw_if(lambda r: r.status() == 403)
    with pytest.raises(RequestException):
        err_403.throw_unless(lambda r: r.status() == 200)
    with pytest.raises(RequestException):
        err_403.throw_if_status(403)
    with pytest.raises(RequestException):
        err_403.throw_if_client_error()

    err_500 = await Http.get("https://api.test/500")
    assert err_500.throw_if_client_error() is err_500
    with pytest.raises(RequestException):
        err_500.throw_if_server_error()


@pytest.mark.asyncio
async def test_request_exception_truncation_and_asgi_production_masking() -> None:
    long_body = "A" * 300
    Http.global_options(
        {
            "transport": httpx.MockTransport(
                lambda _r: httpx.Response(500, text=long_body)
            )
        }
    )

    resp = await Http.get("https://api.test/fail")
    exc_default = resp.to_exception()
    assert exc_default is not None
    assert "A" * 120 in str(exc_default)
    assert "A" * 121 not in str(exc_default)
    assert "(truncated...)" in str(exc_default)

    RequestException.truncate_at(240)
    exc_240 = resp.to_exception()
    assert exc_240 is not None
    assert "A" * 240 in str(exc_240)
    assert "A" * 241 not in str(exc_240)

    RequestException.dont_truncate()
    exc_full = resp.to_exception()
    assert exc_full is not None
    assert long_body in str(exc_full)
    assert "(truncated...)" not in str(exc_full)

    # Per-request override takes precedence over global setting
    resp_short = await Http.truncate_exceptions_at(25).get("https://api.test/fail")
    exc_short = resp_short.to_exception()
    assert exc_short is not None
    assert "A" * 25 in str(exc_short)
    assert "A" * 26 not in str(exc_short)

    RequestException.truncate_at(20)
    resp_unbounded = await Http.dont_truncate_exceptions().get("https://api.test/fail")
    exc_unbounded = resp_unbounded.to_exception()
    assert exc_unbounded is not None
    assert long_body in str(exc_unbounded)

    # Production ASGI ExceptionHandler must NOT leak RequestException status/body
    app = Application(
        config={"app": {"env": "production", "debug": False, "key": "base64:" + "B" * 44}},
        debug=False,
        auto_discover_providers=False,
    )

    @app.get("/upstream-fail")
    async def upstream_fail() -> dict[str, Any]:
        mock = httpx.MockTransport(
            lambda _r: httpx.Response(418, text="SECRET_UPSTREAM_BODY_XYZ")
        )
        res = await Http.with_options({"transport": mock}).get("https://internal.local/secret")
        res.throw()
        return {"ok": True}

    async with TestClient(app) as client:
        api_res = await client.get("/upstream-fail")
        api_res.assert_status(500)
        assert "SECRET_UPSTREAM_BODY_XYZ" not in api_res.text
        assert "internal.local" not in api_res.text
        assert api_res.status_code != 418


@pytest.mark.asyncio
async def test_retry_edge_cases_non_rewindable_streams_cancellation_and_invalid_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. retry(1) makes exactly 1 attempt with zero sleep; when returning False stops immediately
    attempts = 0

    def always_fail(req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if "conn" in str(req.url):
            raise httpx.ConnectError("down", request=req)
        return httpx.Response(502, text="bad gateway")

    Http.global_options({"transport": httpx.MockTransport(always_fail)})

    with pytest.raises(RequestException):
        await Http.retry(1, 50).get("https://api.test/one")
    assert attempts == 1

    attempts = 0
    with pytest.raises(RequestException):
        await Http.retry(5, 0, when=lambda _e, _r: False).get("https://api.test/stop")
    assert attempts == 1

    # 2. Exception raised inside when() propagates immediately without swallowing
    class _WhenError(RuntimeError):
        pass

    def _bad_when(_exc: Exception, _req: PendingRequest) -> bool:
        raise _WhenError("predicate broke")

    with pytest.raises(_WhenError):
        await Http.retry(3, 0, when=_bad_when).get("https://api.test/when-err")

    # 3. Exhaustion after repeated ConnectionException
    attempts = 0
    with Sleep.fake(), pytest.raises(ConnectionException):
        await Http.retry(3, 25).get("https://api.test/conn")
    assert attempts == 3

    # 4. Invalid retry configuration / invalid dynamic sleep return values
    for bad_times in (0, -1, 1001):
        with pytest.raises(ValueError):
            Http.retry(bad_times)
    with pytest.raises(TypeError):
        Http.retry(True)
    with pytest.raises(ValueError):
        Http.retry([10, 20], 50)

    for bad_delay in (-5.0, math.nan, math.inf):
        def _bad_delay(_a: int, _e: Exception, d: float = bad_delay) -> float:
            return d

        with pytest.raises(ValueError):
            await Http.retry(2, _bad_delay).get("https://api.test/bad-delay")

    # 5. Cancellation during retry sleep propagates immediately
    sleep_started = asyncio.Event()
    orig_sleep = asyncio.sleep

    async def _slow_sleep(_secs: float) -> None:
        sleep_started.set()
        await orig_sleep(5)

    monkeypatch.setattr(asyncio, "sleep", _slow_sleep)
    attempts = 0
    task = asyncio.create_task(
        Http.retry(3, 1000).get("https://api.test/cancel-sleep")
    )
    await sleep_started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert attempts == 1
    monkeypatch.undo()

    # 6. Retry with non-rewindable single-read stream + multipart + BytesIO replays cleanly
    class _NonRewindableStream(io.RawIOBase):
        def __init__(self, data: bytes) -> None:
            self._data = data
            self._consumed = False

        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return False

        def read(self, size: int = -1) -> bytes:
            if self._consumed:
                return b""
            self._consumed = True
            return self._data

    seen_bodies: list[bytes] = []
    call_num = 0

    def mp_flaky(req: httpx.Request) -> httpx.Response:
        nonlocal call_num
        call_num += 1
        seen_bodies.append(req.content)
        return httpx.Response(503 if call_num == 1 else 200)

    Http.global_options({"transport": httpx.MockTransport(mp_flaky)})
    stream_res = (
        await Http.attach("doc", _NonRewindableStream(b"PIPE-BYTES"), "pipe.bin")
        .attach("mem", io.BytesIO(b"MEM-BYTES"), "mem.bin")
        .retry(2, 0)
        .post("https://api.test/mp-retry")
    )
    assert stream_res.ok()
    assert len(seen_bodies) == 2
    assert b"PIPE-BYTES" in seen_bodies[0] and b"PIPE-BYTES" in seen_bodies[1]
    assert b"MEM-BYTES" in seen_bodies[0] and b"MEM-BYTES" in seen_bodies[1]


@pytest.mark.asyncio
async def test_retry_body_mutation_redacted_exceptions_and_non_digest_value_error() -> None:
    # 1. retry(..., when=...) mutating with_body() sends updated body on retry,
    #    and supports 0-arg / 1-arg callbacks
    seen_bodies: list[str] = []

    def _body_stub(req: Any) -> Any:
        seen_bodies.append(req.body())
        if len(seen_bodies) == 1:
            return Http.response("fail", status=500)
        return Http.response("ok", status=200)

    def _mutate_when(_exc: Exception, req: PendingRequest) -> bool:
        req.with_body("v2", "text/plain")
        return True

    with Sleep.fake() as fake_sleep, Http.fake(_body_stub):
        resp = await Http.with_body("v1", "text/plain").retry(
            2,
            lambda attempt: attempt * 25.0,
            when=_mutate_when,
        ).post("https://api.test/mutate-body")
        assert resp.ok()
        assert seen_bodies == ["v1", "v2"]
        fake_sleep.assert_sequence([timedelta(milliseconds=25)])

    # 2. ConnectionException scrubs user:pass@ and sensitive query params
    def fail_conn(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Failed connecting to {req.url}", request=req)

    Http.global_options({"transport": httpx.MockTransport(fail_conn)})
    with pytest.raises(ConnectionException) as conn_exc:
        await Http.get("https://alice:SUPERPASS@secret.test/p?api_key=MYKEY&page=1")
    msg = str(conn_exc.value)
    assert "SUPERPASS" not in msg
    assert "MYKEY" not in msg
    assert "[REDACTED]@secret.test" in msg
    assert "page=1" in msg

    # 3. RequestException redacts echoed credentials while preserving normal text like "Token expired"
    resp_secret = Http.response(
        '{"error":"Token expired","token":"sk-live-SUPERSECRET","header":"Bearer eyJhbGciOiJIUzI1NiJ9"}',
        status=401,
    )
    req_exc = resp_secret.to_exception()
    assert req_exc is not None
    req_msg = str(req_exc)
    assert "Token expired" in req_msg
    assert "sk-live-SUPERSECRET" not in req_msg
    assert "eyJhbGciOiJIUzI1NiJ9" not in req_msg
    assert "[REDACTED]" in req_msg

    # 4. Non-DigestAuth transport ValueError propagates instead of masquerading as ConnectionException
    def bad_transport(_req: httpx.Request) -> httpx.Response:
        raise ValueError("internal transport programming error")

    Http.global_options({"transport": httpx.MockTransport(bad_transport)})
    with pytest.raises(ValueError, match="internal transport programming error"):
        await Http.get("https://api.test/ve")
