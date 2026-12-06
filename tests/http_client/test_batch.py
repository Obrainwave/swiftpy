from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from swiftpy import (
    Application,
    BatchInProgressException,
    ConnectionException,
    Http,
    HttpBatch,
    HttpClientException,
    HttpResponse,
    RequestException,
    abort,
    deferred_scope,
)
from swiftpy.http.response import StreamingResponse
from swiftpy.testing.http_client import TestClient


@pytest.mark.asyncio
async def test_batch_success_lifecycle_hooks_and_counters() -> None:
    events: list[str] = []
    in_flight = 0
    peak_in_flight = 0

    class _BatchTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, peak_in_flight
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            try:
                await asyncio.sleep(0.01)
                return httpx.Response(200, json={"path": request.url.path})
            finally:
                in_flight -= 1

    Http.global_options({"transport": _BatchTransport()})

    async def on_before(b: HttpBatch) -> None:
        events.append(f"before:{b.total_requests}:{b.pending_requests}:{b.processed_requests()}:{b.finished()}")

    async def on_progress(b: HttpBatch, key: int | str, resp: HttpResponse) -> None:
        events.append(f"progress:{key}:{resp.status()}:pending={b.pending_requests}")

    def on_catch(b: HttpBatch, key: int | str, exc: HttpResponse | HttpClientException) -> None:
        events.append(f"catch:{key}")

    async def on_then(b: HttpBatch, results: dict[int | str, HttpResponse | HttpClientException]) -> None:
        events.append(f"then:{len(results)}:failed={b.failed_requests}:finished={b.finished()}")

    def on_finally(b: HttpBatch, results: dict[int | str, HttpResponse | HttpClientException]) -> None:
        events.append(f"finally:{len(results)}:has_failures={b.has_failures()}")

    results = (
        await Http.batch(
            lambda b: [
                b.as_("first").get("https://batch.test/1"),
                b.as_("second").get("https://batch.test/2"),
                b.as_("third").get("https://batch.test/3"),
                b.as_("fourth").get("https://batch.test/4"),
            ]
        )
        .before(on_before)
        .progress(on_progress)
        .catch(on_catch)
        .then(on_then)
        .finally_(on_finally)
        .concurrency(2)
        .send()
    )

    assert peak_in_flight == 2
    assert list(results.keys()) == ["first", "second", "third", "fourth"]
    assert events[0] == "before:4:4:0:False"
    assert sum(1 for e in events if e.startswith("progress:")) == 4
    assert not any(e.startswith("catch:") for e in events)
    assert events[-2] == "then:4:failed=0:finished=True"
    assert events[-1] == "finally:4:has_failures=False"


@pytest.mark.asyncio
async def test_batch_failure_runs_catch_and_finally_skips_then_and_blocks_in_progress_mutation() -> None:
    events: list[str] = []
    mutation_blocked = False

    def mixed_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/404":
            return httpx.Response(404, text="not found")
        if req.url.path == "/conn":
            raise httpx.ConnectError("refused", request=req)
        return httpx.Response(200, json={"ok": True})

    Http.global_options({"transport": httpx.MockTransport(mixed_handler)})

    def on_before(b: HttpBatch) -> None:
        nonlocal mutation_blocked
        try:
            b.get("https://batch.test/extra")
        except BatchInProgressException:
            mutation_blocked = True

    batch = (
        Http.batch(
            lambda b: [
                b.get("https://batch.test/ok"),
                b.get("https://batch.test/404"),
                b.get("https://batch.test/conn"),
            ]
        )
        .before(on_before)
        .progress(lambda _b, key, _r: events.append(f"progress:{key}"))
        .catch(lambda _b, key, err: events.append(f"catch:{key}:{type(err).__name__}"))
        .then(lambda _b, _r: events.append("then"))
        .finally_(lambda b, _r: events.append(f"finally:{b.failed_requests}:{b.has_failures()}"))
    )

    results = await batch.send()
    assert mutation_blocked
    assert batch.finished() is True
    assert batch.has_failures() is True
    assert batch.failed_requests == 2
    assert batch.processed_requests() == 3
    assert batch.pending_requests == 0
    assert isinstance(results[0], HttpResponse)
    assert isinstance(results[1], HttpResponse) and results[1].not_found()
    assert isinstance(results[2], ConnectionException)
    assert "then" not in events
    assert "progress:0" in events
    assert "catch:1:HttpResponse" in events
    assert "catch:2:ConnectionException" in events
    assert events[-1] == "finally:2:True"

    with pytest.raises(BatchInProgressException):
        await batch.send()
    with pytest.raises(BatchInProgressException):
        batch.concurrency(2)
    with pytest.raises(BatchInProgressException):
        batch.then(lambda _b, _r: None)


@pytest.mark.asyncio
async def test_batch_defer_runs_strictly_after_http_response_and_within_deferred_scope() -> None:
    timeline: list[str] = []

    def hook_handler(req: httpx.Request) -> httpx.Response:
        timeline.append(f"http:{req.url.path}")
        return httpx.Response(200, json={"sent": True})

    transport = httpx.MockTransport(hook_handler)
    app = Application(auto_discover_providers=False)
    Http.global_options({"transport": transport})

    @app.post("/notify")
    async def notify() -> dict[str, Any]:
        timeline.append("handler")
        (
            Http.batch(
                lambda b: [
                    b.get("https://hooks.test/first"),
                    b.get("https://hooks.test/second"),
                ]
            )
            .then(lambda _b, res: timeline.append(f"then:{len(res)}"))
            .defer()
        )
        return {"queued": True}

    @app.post("/fail-always")
    async def fail_always() -> dict[str, Any]:
        timeline.append("handler_400")
        (
            Http.batch(lambda b: [b.get("https://hooks.test/audit")])
            .defer()
            .always()
        )
        abort(400, "bad")
        return {}

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(msg: dict[str, Any]) -> None:
        if msg.get("type") == "http.response.body" and not msg.get("more_body", False):
            timeline.append("asgi_response_body_sent")

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "method": "POST",
            "path": "/notify",
            "raw_path": b"/notify",
            "query_string": b"",
            "headers": [],
        },
        _receive,
        _send,
    )
    assert timeline[:2] == ["handler", "asgi_response_body_sent"]
    assert set(timeline[2:4]) == {"http:/first", "http:/second"}
    assert timeline[-1] == "then:2"

    timeline.clear()
    async with TestClient(app) as client:
        res_400 = await client.post("/fail-always")
        res_400.assert_status(400)
        assert timeline == ["handler_400", "http:/audit"]

    # Standalone deferred_scope works cleanly; calling defer() outside scope fails loudly
    timeline.clear()
    async with deferred_scope():
        deferred_batch = Http.batch(lambda b: [b.get("https://hooks.test/standalone")])
        deferred_batch.defer()
        with pytest.raises(BatchInProgressException):
            deferred_batch.defer()
    assert timeline == ["http:/standalone"]

    with pytest.raises(RuntimeError, match="active HTTP request"):
        Http.batch(lambda b: [b.get("https://hooks.test/outside")]).defer()

    # Test RequestException in pool/batch via retry(2, 0) inside batch
    fail_500 = httpx.MockTransport(lambda _r: httpx.Response(500, text="err"))
    Http.global_options({"transport": fail_500})
    res_retry = await Http.batch(
        lambda b: [b.retry(2, 0).get("https://hooks.test/retry")]
    ).send()
    assert isinstance(res_retry[0], RequestException)


@pytest.mark.asyncio
async def test_batch_empty_single_duplicate_order_callbacks_and_cancellation() -> None:
    # 1. Empty & single-request batch
    empty_events: list[str] = []
    empty_res = (
        await Http.batch(lambda _b: [])
        .before(lambda b: empty_events.append(f"before:{b.total_requests}"))
        .then(lambda _b, _r: empty_events.append("then"))
        .finally_(lambda b, _r: empty_events.append(f"finally:{b.finished()}"))
        .send()
    )
    assert empty_res == {}
    assert empty_events == ["before:0", "then", "finally:True"]

    with pytest.raises(ValueError, match="Duplicate"):
        Http.batch(
            lambda b: [
                b.as_("same").get("https://b.test/1"),
                b.as_("same").get("https://b.test/2"),
            ]
        )

    for bad_conc in (0, -1):
        with pytest.raises(ValueError):
            Http.batch(lambda _b: []).concurrency(bad_conc)
    bad_conc_obj: Any = 1.5
    with pytest.raises(TypeError):
        Http.batch(lambda _b: []).concurrency(bad_conc_obj)

    # 2. Deterministic submission order regardless of reverse completion order
    completed: list[str] = []

    class _ReverseBatchTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            seg = request.url.path.strip("/")
            await asyncio.sleep(0.03 if seg == "0" else 0.005)
            completed.append(seg)
            return httpx.Response(200, json={"seg": seg})

    Http.global_options({"transport": _ReverseBatchTransport()})
    single = await Http.batch(lambda b: [b.get("https://b.test/solo")]).send()
    assert list(single.keys()) == [0]

    completed.clear()
    ordered = await Http.batch(
        lambda b: [b.get("https://b.test/0"), b.get("https://b.test/1")]
    ).concurrency(2).send()
    assert completed == ["1", "0"]
    assert list(ordered.keys()) == [0, 1]

    # 3. Exceptions inside before / progress / catch / then / finally_
    class _HookBoomError(RuntimeError):
        pass

    finally_ran = False

    def _boom_before(_b: HttpBatch) -> None:
        raise _HookBoomError("before")

    def _mark_finally(_b: HttpBatch, _r: dict[int | str, HttpResponse | HttpClientException]) -> None:
        nonlocal finally_ran
        finally_ran = True

    with pytest.raises(_HookBoomError, match="before"):
        await (
            Http.batch(lambda b: [b.get("https://b.test/solo")])
            .before(_boom_before)
            .finally_(_mark_finally)
            .send()
        )
    assert finally_ran

    Http.global_options(
        {
            "transport": httpx.MockTransport(
                lambda req: httpx.Response(500 if "err" in str(req.url) else 200)
            )
        }
    )

    with pytest.raises(_HookBoomError, match="progress"):
        await (
            Http.batch(lambda b: [b.get("https://b.test/ok")])
            .progress(lambda _b, _k, _r: (_ for _ in ()).throw(_HookBoomError("progress")))
            .send()
        )
    with pytest.raises(_HookBoomError, match="catch"):
        await (
            Http.batch(lambda b: [b.get("https://b.test/err")])
            .catch(lambda _b, _k, _e: (_ for _ in ()).throw(_HookBoomError("catch")))
            .send()
        )
    with pytest.raises(_HookBoomError, match="then"):
        await (
            Http.batch(lambda b: [b.get("https://b.test/ok")])
            .then(lambda _b, _r: (_ for _ in ()).throw(_HookBoomError("then")))
            .send()
        )

    # 4. Two batches running concurrently & rejecting concurrent re-send on same batch
    gate = asyncio.Event()
    slot_started = 0

    class _GateTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal slot_started
            slot_started += 1
            if slot_started == 1:
                await gate.wait()
            return httpx.Response(200, json={"p": request.url.path})

    Http.global_options({"transport": _GateTransport()})
    b1 = Http.batch(lambda b: [b.get("https://b.test/one"), b.get("https://b.test/two")]).concurrency(1)
    b2 = Http.batch(lambda b: [b.get("https://b.test/three")]).concurrency(1)
    t1 = asyncio.create_task(b1.send())
    await asyncio.sleep(0.01)

    with pytest.raises(BatchInProgressException):
        await b1.send()
    with pytest.raises(BatchInProgressException):
        b1.before(lambda _b: None)

    gate.set()
    res1, res2 = await asyncio.gather(t1, b2.send())
    assert len(res1) == 2 and len(res2) == 1

    # 5. Cancellation while waiting for concurrency slot
    cancelled_workers = 0

    class _HoldTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal cancelled_workers
            try:
                await asyncio.sleep(5)
                return httpx.Response(200)
            except asyncio.CancelledError:
                cancelled_workers += 1
                raise

    Http.global_options({"transport": _HoldTransport()})
    held_batch = Http.batch(
        lambda b: [b.get("https://b.test/1"), b.get("https://b.test/2")]
    ).concurrency(1)
    t_held = asyncio.create_task(held_batch.send())
    await asyncio.sleep(0.01)
    t_held.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_held
    assert cancelled_workers == 1


@pytest.mark.asyncio
async def test_deferred_batches_multiple_failures_nested_streaming_concurrent_and_cancel() -> None:
    events: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        events.append(f"sent:{req.url.path}")
        return httpx.Response(200)

    Http.global_options({"transport": httpx.MockTransport(handler)})

    app = Application(auto_discover_providers=False)
    Http.global_options({"transport": httpx.MockTransport(handler)})

    @app.post("/multi/{tag}")
    async def multi(tag: str) -> dict[str, Any]:
        # First deferred batch whose callback fails must NOT block second deferred batch
        (
            Http.batch(lambda b: [b.get(f"https://d.test/{tag}-first")])
            .then(lambda _b, _r: (_ for _ in ()).throw(RuntimeError("deferred hook fail")))
            .defer()
        )
        (
            Http.batch(lambda b: [b.get(f"https://d.test/{tag}-second")])
            .then(lambda _b, _r: events.append(f"ok:{tag}-second"))
            .defer()
        )
        return {"tag": tag}

    @app.get("/stream-fail")
    async def stream_fail() -> StreamingResponse:
        async def _broken_stream() -> AsyncIterator[bytes]:
            yield b"chunk1"
            raise RuntimeError("stream aborted")

        Http.batch(lambda b: [b.get("https://d.test/stream-normal")]).defer()
        Http.batch(lambda b: [b.get("https://d.test/stream-always")]).defer().always()
        return StreamingResponse(_broken_stream())

    # Simultaneous HTTP requests keep deferred batches isolated per request
    async with TestClient(app) as client:
        r_a, r_b = await asyncio.gather(
            client.post("/multi/A"),
            client.post("/multi/B"),
        )
        r_a.assert_ok()
        r_b.assert_ok()
        assert "ok:A-second" in events
        assert "ok:B-second" in events
        assert "sent:/A-first" in events and "sent:/B-first" in events

        events.clear()
        await client.get("/stream-fail")
        assert "sent:/stream-normal" not in events
        assert "sent:/stream-always" in events

    # Nested deferred scopes flush inner on inner exit and outer on outer exit
    events.clear()
    async with deferred_scope():
        Http.batch(lambda b: [b.get("https://d.test/outer")]).defer()
        async with deferred_scope():
            Http.batch(lambda b: [b.get("https://d.test/inner")]).defer()
        assert events == ["sent:/inner"]
    assert events == ["sent:/inner", "sent:/outer"]

    # Cancellation during deferred execution skips deferred callbacks and propagates
    events.clear()

    async def _cancel_inside_scope() -> None:
        async with deferred_scope():
            Http.batch(lambda b: [b.get("https://d.test/never-on-cancel")]).defer().always()
            await asyncio.sleep(5)

    t_cancel = asyncio.create_task(_cancel_inside_scope())
    await asyncio.sleep(0.01)
    t_cancel.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_cancel
    assert events == []


@pytest.mark.asyncio
async def test_batch_cancelled_state_concurrency_none_and_finally_error_preservation() -> None:
    started = asyncio.Event()
    gate = asyncio.Event()

    async def slow_fake(_req: Any) -> HttpResponse:
        started.set()
        await gate.wait()
        return Http.response("ok")

    with Http.fake(slow_fake):
        b = Http.batch(lambda x: [x.get("https://b.test/1"), x.get("https://b.test/2")]).concurrency(None)
        t = asyncio.create_task(b.send())
        await started.wait()
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        assert b.cancelled() is True
        assert b.finished() is False
        with pytest.raises(BatchInProgressException):
            await b.send()

    # Multiple finally_ callbacks run even if one raises, without masking primary error
    fin_calls: list[str] = []

    class _PrimaryErr(RuntimeError):
        pass

    def _raise_primary(_b: HttpBatch) -> None:
        raise _PrimaryErr("primary")

    def _fail_first_finally(
        _b: HttpBatch, _r: dict[int | str, HttpResponse | HttpClientException]
    ) -> None:
        fin_calls.append("f1")
        raise RuntimeError("secondary")

    with Http.fake({"*": Http.response("ok")}):
        b2 = (
            Http.batch(lambda x: [x.get("https://b.test/ok")])
            .before(_raise_primary)
            .finally_(_fail_first_finally)
            .finally_(lambda _b, _r: fin_calls.append("f2"))
        )
        with pytest.raises(_PrimaryErr, match="primary"):
            await b2.send()
        assert fin_calls == ["f1", "f2"]
        assert b2.finished() is False
