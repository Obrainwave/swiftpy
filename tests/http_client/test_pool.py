from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from swiftpy import ConnectionException, Http, HttpPool, HttpResponse, RequestException
from swiftpy.http.client.pool import PooledRequest


@pytest.mark.asyncio
async def test_pool_unnamed_named_and_per_request_middleware() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "path": req.url.path,
                "example": req.headers.get("x-example"),
                "mw": req.headers.get("x-mw"),
            },
        )

    Http.global_options({"transport": httpx.MockTransport(handler)})

    unnamed = await Http.pool(
        lambda pool: [
            pool.get("http://localhost/first"),
            pool.get("http://localhost/second"),
            pool.get("http://localhost/third"),
        ]
    )
    assert len(unnamed) == 3
    r0 = unnamed[0]
    r1 = unnamed[1]
    r2 = unnamed[2]
    assert isinstance(r0, HttpResponse) and r0.ok()
    assert isinstance(r1, HttpResponse) and r1.ok()
    assert isinstance(r2, HttpResponse) and r2.ok()

    headers = {"X-Example": "example"}
    named = await Http.pool(
        lambda pool: [
            pool.as_("first")
            .with_headers(headers)
            .with_request_middleware(lambda req: req.with_header("X-MW", "m1"))
            .get("http://laravel.test/one"),
            pool.as_("second").with_headers(headers).post("http://laravel.test/two", {"k": 1}),
            pool.as_("third").send("PUT", "http://laravel.test/three"),
        ]
    )
    assert list(named.keys()) == ["first", "second", "third"]
    first_res = named["first"]
    assert isinstance(first_res, HttpResponse)
    assert first_res.json("example") == "example"
    assert first_res.json("mw") == "m1"


@pytest.mark.asyncio
async def test_pool_bounded_concurrency_and_failure_isolation() -> None:
    in_flight = 0
    peak_in_flight = 0

    class _DelayedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal in_flight, peak_in_flight
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            try:
                await asyncio.sleep(0.03)
                idx = int(request.url.path.strip("/"))
                if idx == 2:
                    raise httpx.ConnectTimeout("timeout on 2", request=request)
                if idx == 5:
                    return httpx.Response(503, text="upstream down")
                return httpx.Response(200, json={"idx": idx})
            finally:
                in_flight -= 1

    Http.global_options({"transport": _DelayedTransport()})

    def build(pool: HttpPool) -> list[PooledRequest]:
        entries: list[PooledRequest] = []
        for i in range(10):
            if i == 5:
                entries.append(pool.retry(2, 0).get(f"https://pool.test/{i}"))
            else:
                entries.append(pool.get(f"https://pool.test/{i}"))
        return entries

    results = await Http.pool(build, concurrency=3)

    assert peak_in_flight == 3
    assert isinstance(results[0], HttpResponse) and results[0].ok()
    assert isinstance(results[2], ConnectionException)
    assert isinstance(results[5], RequestException)
    assert isinstance(results[9], HttpResponse) and results[9].json("idx") == 9


@pytest.mark.asyncio
async def test_pool_validation_and_cancellation() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        await Http.pool(
            lambda p: [
                p.as_("dup").get("https://a.test/1"),
                p.as_("dup").get("https://a.test/2"),
            ]
        )

    started = asyncio.Event()
    cancelled_seen = False

    class _SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal cancelled_seen
            started.set()
            try:
                await asyncio.sleep(5)
                return httpx.Response(200)
            except asyncio.CancelledError:
                cancelled_seen = True
                raise

    Http.global_options({"transport": _SlowTransport()})

    task = asyncio.create_task(
        Http.pool(
            lambda p: [p.get("https://slow.test/1"), p.get("https://slow.test/2")],
            concurrency=2,
        )
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled_seen


@pytest.mark.asyncio
async def test_pool_empty_single_mixed_keys_reverse_completion_order_and_validation() -> None:
    completion_order: list[str] = []

    class _ReverseTimingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            path = request.url.path.strip("/")
            if path in ("0", "slow"):
                await asyncio.sleep(0.04)
            else:
                await asyncio.sleep(0.005)
            completion_order.append(path)
            return httpx.Response(200, json={"path": path})

    Http.global_options({"transport": _ReverseTimingTransport()})

    # Empty & single-request pools
    assert await Http.pool(lambda _p: []) == {}
    single = await Http.pool(lambda p: [p.get("https://p.test/fast")])
    assert list(single.keys()) == [0]
    assert isinstance(single[0], HttpResponse) and single[0]["path"] == "fast"

    # Submission order must be preserved even when requests complete in reverse order
    completion_order.clear()
    ordered_unnamed = await Http.pool(
        lambda p: [p.get("https://p.test/0"), p.get("https://p.test/1")],
        concurrency=2,
    )
    assert completion_order == ["1", "0"]
    assert list(ordered_unnamed.keys()) == [0, 1]
    assert isinstance(ordered_unnamed[0], HttpResponse) and ordered_unnamed[0]["path"] == "0"
    assert isinstance(ordered_unnamed[1], HttpResponse) and ordered_unnamed[1]["path"] == "1"

    # Mixed named and unnamed keys preserve exact submission order
    mixed = await Http.pool(
        lambda p: [
            p.as_("first").get("https://p.test/a"),
            p.get("https://p.test/b"),
            p.as_("last").get("https://p.test/c"),
        ],
        concurrency=3,
    )
    assert list(mixed.keys()) == ["first", 0, "last"]

    # Duplicate names mixed with unnamed requests raise ValueError
    with pytest.raises(ValueError, match="Duplicate"):
        await Http.pool(
            lambda p: [
                p.get("https://p.test/a"),
                p.as_("dup").get("https://p.test/b"),
                p.as_("dup").get("https://p.test/c"),
            ]
        )

    # Invalid concurrency values & invalid builder returns
    for bad_conc in (0, -2):
        with pytest.raises(ValueError):
            await Http.pool(lambda _p: [], concurrency=bad_conc)
    for bad_conc_type in (True, 1.5):
        bad_any: Any = bad_conc_type
        with pytest.raises(TypeError):
            await Http.pool(lambda _p: [], concurrency=bad_any)

    bad_item: Any = "not-a-descriptor"
    with pytest.raises(TypeError):
        await Http.pool(lambda _p: [bad_item])

    # Partial completion + cancellation cleans up pending worker tasks
    first_done = asyncio.Event()
    second_cancelled = False

    class _PartialCancelTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal second_cancelled
            if request.url.path == "/fast":
                first_done.set()
                return httpx.Response(200)
            try:
                await asyncio.sleep(5)
                return httpx.Response(200)
            except asyncio.CancelledError:
                second_cancelled = True
                raise

    Http.global_options({"transport": _PartialCancelTransport()})
    t = asyncio.create_task(
        Http.pool(
            lambda p: [p.get("https://p.test/fast"), p.get("https://p.test/slow")],
            concurrency=2,
        )
    )
    await first_done.wait()
    await asyncio.sleep(0.01)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert second_cancelled
