from __future__ import annotations

import asyncio
import importlib
import json
import logging
import warnings
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock

import pytest

from swiftpy import (
    Application,
    DeferredCallback,
    Response,
    abort,
    defer,
    deferred_scope,
    helpers,
    json_response,
    support,
)
from swiftpy.console.loader import run_app_action
from swiftpy.core.container import get_container
from swiftpy.core.context import Context
from swiftpy.helpers import helper as helper_module
from swiftpy.http.exceptions import ClientDisconnect
from swiftpy.http.response import StreamingResponse
from swiftpy.queue.job import Job
from swiftpy.queue.worker import QueueWorker
from swiftpy.testing.http_client import TestClient

defer_module = importlib.import_module("swiftpy.support.defer")


class _TrackService:
    def __init__(self) -> None:
        self.events: list[str] = []


class _SampleSuccessJob(Job):
    log: list[str] = []

    async def handle(self) -> None:
        _SampleSuccessJob.log.append("handle")
        defer(lambda: _SampleSuccessJob.log.append("deferred"))
        defer(lambda: _SampleSuccessJob.log.append("always")).always()


class _SampleFailJob(Job):
    log: list[str] = []

    async def handle(self) -> None:
        _SampleFailJob.log.append("handle")
        defer(lambda: _SampleFailJob.log.append("deferred"))
        defer(lambda: _SampleFailJob.log.append("always")).always()
        raise RuntimeError("job failed")


def test_defer_exports_identity() -> None:
    assert defer is defer_module.defer
    assert deferred_scope is defer_module.deferred_scope
    assert DeferredCallback is defer_module.DeferredCallback
    assert support.defer is defer
    assert support.deferred_scope is deferred_scope
    assert helpers.defer is defer
    assert helper_module.defer is defer


@pytest.mark.asyncio
async def test_defer_runs_strictly_after_http_response_and_only_always_on_error_or_4xx() -> None:
    timeline: list[str] = []
    app = Application(auto_discover_providers=False)
    app.container.singleton(_TrackService)

    @app.get("/ok")
    async def ok_route() -> Response:
        timeline.append("handler")

        async def _after() -> None:
            # Container is still bound during post-response defer execution
            svc = get_container().resolve(_TrackService)
            svc.events.append("after-async")
            timeline.append("defer-async")

        defer(lambda: timeline.append("defer-sync"))
        defer(_after).always()
        return json_response({"ok": True})

    @app.get("/bad-request")
    async def bad_route() -> Response:
        defer(lambda: timeline.append("bad-normal"))
        defer(lambda: timeline.append("bad-always")).always()
        abort(422, "Invalid")

    @app.get("/crash")
    async def crash_route() -> Response:
        defer(lambda: timeline.append("crash-normal"))
        defer(lambda: timeline.append("crash-always")).always()
        raise RuntimeError("boom")

    @app.get("/disconnect")
    async def disconnect_route() -> Response:
        defer(lambda: timeline.append("disc-normal"))
        defer(lambda: timeline.append("disc-always")).always()
        raise ClientDisconnect()

    @app.get("/stream")
    async def stream_route() -> StreamingResponse:
        async def _chunks() -> AsyncIterator[bytes]:
            yield b"a"
            yield b"b"

        defer(lambda: timeline.append("stream-defer"))
        return StreamingResponse(_chunks())

    # Verify ordering against raw ASGI send()
    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(msg: dict[str, Any]) -> None:
        if msg["type"] == "http.response.start":
            timeline.append("asgi-start")
        elif msg["type"] == "http.response.body":
            timeline.append(f"asgi-body:{msg.get('more_body', False)}")

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "method": "GET",
            "path": "/ok",
            "raw_path": b"/ok",
            "query_string": b"",
            "headers": [],
        },
        _receive,
        _send,
    )
    assert timeline == [
        "handler",
        "asgi-start",
        "asgi-body:False",
        "defer-sync",
        "defer-async",
    ]
    assert app.container.resolve(_TrackService).events == ["after-async"]

    timeline.clear()
    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "method": "GET",
            "path": "/stream",
            "raw_path": b"/stream",
            "query_string": b"",
            "headers": [],
        },
        _receive,
        _send,
    )
    assert timeline[-1] == "stream-defer"
    assert timeline.index("asgi-body:False") < timeline.index("stream-defer")

    timeline.clear()
    client = TestClient(app)

    res_422 = await client.get("/bad-request")
    res_422.assert_status(422)
    assert timeline == ["bad-always"]

    timeline.clear()
    res_500 = await client.get("/crash")
    res_500.assert_server_error()
    assert timeline == ["crash-always"]

    timeline.clear()
    await client.get("/disconnect")
    assert timeline == ["disc-always"]
    assert Context.get("__swiftpy_deferred__") is None


@pytest.mark.asyncio
async def test_defer_error_isolation_dedup_validation_and_concurrency(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = Application(auto_discover_providers=False)
    ran: list[str] = []

    @app.get("/multi/{idx}")
    async def multi(idx: int) -> dict[str, int]:
        # Named deduplication replaces earlier entry with same name
        defer(lambda: ran.append(f"first-{idx}"), name="metrics")
        defer(lambda: ran.append(f"replaced-{idx}"), name="metrics")

        def _failing() -> None:
            raise ValueError(f"broken-{idx}")

        defer(_failing, name="broken")
        defer(lambda: ran.append(f"final-{idx}"))

        # Child task spawned inside request cannot mutate parent request's deferred queue
        async def _child() -> None:
            with pytest.raises(RuntimeError, match="deferred_scope"):
                defer(lambda: ran.append("illegal-child"))

        await asyncio.create_task(_child())
        return {"idx": idx}

    client = TestClient(app)
    with caplog.at_level(logging.ERROR):
        responses = await asyncio.gather(*(client.get(f"/multi/{i}") for i in range(30)))

    for i, resp in enumerate(responses):
        resp.assert_ok()
        assert f"replaced-{i}" in ran
        assert f"final-{i}" in ran
        assert f"first-{i}" not in ran
    assert "illegal-child" not in ran
    assert "Deferred callback 'broken' failed" in caplog.text

    # Out-of-scope defer fails loudly; bad inputs fail cleanly
    Context.clear()
    with pytest.raises(RuntimeError, match="deferred_scope"):
        defer(lambda: None)

    async def _sample_coro() -> None:
        return None

    async with deferred_scope():
        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter("always")
            coro_obj: Any = _sample_coro()
            with pytest.raises(TypeError, match="already-created coroutine"):
                defer(coro_obj)
        assert not [w for w in recorded if issubclass(w.category, RuntimeWarning)]

        with pytest.raises(ValueError, match="empty"):
            defer(lambda: None, name="   ")
        bad_cb: Any = 123
        with pytest.raises(TypeError):
            defer(bad_cb)

        for idx in range(1_000):
            defer(lambda: None, name=f"cb-{idx}")
        with pytest.raises(RuntimeError, match="Exceeded maximum"):
            defer(lambda: None, name="cb-overflow")


@pytest.mark.asyncio
async def test_defer_nested_scopes_cancellation_queue_worker_and_cli() -> None:
    order: list[str] = []
    async with deferred_scope():
        defer(lambda: order.append("outer"))
        async with deferred_scope():
            defer(lambda: order.append("inner"))
        assert order == ["inner"]
    assert order == ["inner", "outer"]

    # Cancellation does not execute deferred callbacks
    order.clear()
    with pytest.raises(asyncio.CancelledError):
        async with deferred_scope():
            defer(lambda: order.append("should-not-run"))
            defer(lambda: order.append("always-should-not-run-on-cancel")).always()
            raise asyncio.CancelledError()
    assert order == []
    assert Context.get("__swiftpy_deferred__") is None

    # QueueWorker integration
    _SampleSuccessJob.log.clear()
    _SampleFailJob.log.clear()
    Job.allow_job_class(_SampleSuccessJob)
    Job.allow_job_class(_SampleFailJob)
    dispatcher = AsyncMock()
    dispatcher.ack = AsyncMock()
    dispatcher.release = AsyncMock()
    dispatcher.push_failed = AsyncMock()

    worker = QueueWorker(dispatcher=dispatcher, allow_unsigned=True)
    ok_payload = json.dumps(_SampleSuccessJob().serialize(allow_unsigned=True))
    assert await worker.process_job("default", ok_payload) is True
    assert _SampleSuccessJob.log == ["handle", "deferred", "always"]

    fail_job = _SampleFailJob()
    fail_job.tries = 1
    fail_payload = json.dumps(fail_job.serialize(allow_unsigned=True))
    assert await worker.process_job("default", fail_payload) is False
    assert _SampleFailJob.log == ["handle", "always"]

    # CLI run_app_action integration
    cli_events: list[str] = []

    async def _cli_action() -> None:
        cli_events.append("action")
        defer(lambda: cli_events.append("cli-defer"))

    run_app_action(_cli_action)
    assert cli_events == ["action", "cli-defer"]


@pytest.mark.asyncio
async def test_defer_body_failure_streaming_failure_chained_fifo_and_always_isolation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    events: list[str] = []
    app = Application(auto_discover_providers=False)

    @app.get("/fifo")
    async def fifo_route() -> Response:
        def _register_more() -> None:
            events.append("first")
            defer(lambda: events.append("chained-normal"))

            async def _chained_async() -> None:
                events.append("chained-async")

            defer(_chained_async).always()

        defer(_register_more)
        defer(lambda: events.append("second"))
        return json_response({"ok": True})

    @app.get("/body-fail")
    async def body_fail_route() -> Response:
        defer(lambda: events.append("normal-skipped"))

        def _failing_always() -> None:
            events.append("always-1-before-boom")
            raise RuntimeError("always 1 boom")

        async def _always_2() -> None:
            events.append("always-2")
            defer(lambda: events.append("chained-normal-skipped"))
            defer(lambda: events.append("chained-always")).always()

        defer(_failing_always).always()
        defer(_always_2).always()
        return json_response({"ok": True})

    @app.get("/stream-mid-fail")
    async def stream_mid_fail_route() -> StreamingResponse:
        async def _broken_stream() -> AsyncIterator[bytes]:
            yield b"chunk-1"
            raise OSError("upstream stream broken")

        defer(lambda: events.append("stream-fail-normal"))
        defer(lambda: events.append("stream-fail-always")).always()
        return StreamingResponse(_broken_stream())

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _ok_send(_msg: dict[str, Any]) -> None:
        return None

    async def _fail_body_send(msg: dict[str, Any]) -> None:
        if msg["type"] == "http.response.body":
            raise OSError("socket write failed")

    # 1. FIFO registration order & callback registered during deferred execution
    events.clear()
    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "method": "GET",
            "path": "/fifo",
            "raw_path": b"/fifo",
            "query_string": b"",
            "headers": [],
        },
        _receive,
        _ok_send,
    )
    assert events == ["first", "second", "chained-normal", "chained-async"]

    # 2. Body send failure after start: skips normal callbacks; isolates failing .always()
    events.clear()
    with caplog.at_level(logging.ERROR):
        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "method": "GET",
                "path": "/body-fail",
                "raw_path": b"/body-fail",
                "query_string": b"",
                "headers": [],
            },
            _receive,
            _fail_body_send,
        )
    assert events == ["always-1-before-boom", "always-2", "chained-always"]
    assert "Deferred callback failed" in caplog.text

    # 3. Streaming generator raising midway runs only .always()
    events.clear()
    with caplog.at_level(logging.ERROR):
        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "method": "GET",
                "path": "/stream-mid-fail",
                "raw_path": b"/stream-mid-fail",
                "query_string": b"",
                "headers": [],
            },
            _receive,
            _ok_send,
        )
    assert events == ["stream-fail-always"]


@pytest.mark.asyncio
async def test_defer_nested_scope_failure_matrix_and_multi_app_isolation() -> None:
    # Inner fails while outer catches -> inner flushes immediately (.always only), outer finishes cleanly
    log: list[str] = []
    async with deferred_scope():
        defer(lambda: log.append("outer-normal"))
        defer(lambda: log.append("outer-always")).always()
        try:
            async with deferred_scope():
                defer(lambda: log.append("inner-normal"))
                defer(lambda: log.append("inner-always")).always()
                raise RuntimeError("inner failure")
        except RuntimeError:
            log.append("caught")
        assert log == ["inner-always", "caught"]
    assert log == ["inner-always", "caught", "outer-normal", "outer-always"]

    # Inner succeeds cleanly (flushes immediately!), then outer fails -> outer runs only .always()
    log.clear()
    with pytest.raises(ValueError, match="outer failure"):
        async with deferred_scope():
            defer(lambda: log.append("outer-normal"))
            defer(lambda: log.append("outer-always")).always()
            async with deferred_scope():
                defer(lambda: log.append("inner-normal"))
                defer(lambda: log.append("inner-always")).always()
            assert log == ["inner-normal", "inner-always"]
            raise ValueError("outer failure")
    assert log == ["inner-normal", "inner-always", "outer-always"]

    # Concurrent multi-Application isolation: separate instances and containers never cross
    app_a = Application(auto_discover_providers=False)
    app_b = Application(auto_discover_providers=False)
    svc_a = _TrackService()
    svc_b = _TrackService()
    app_a.container.instance(_TrackService, svc_a)
    app_b.container.instance(_TrackService, svc_b)

    @app_a.get("/tag/{idx}")
    async def _route_a(idx: int) -> dict[str, str]:
        async def _after() -> None:
            await asyncio.sleep(0)
            get_container().resolve(_TrackService).events.append(f"A-{idx}")

        defer(_after)
        return {"app": "A"}

    @app_b.get("/tag/{idx}")
    async def _route_b(idx: int) -> dict[str, str]:
        async def _after() -> None:
            await asyncio.sleep(0)
            get_container().resolve(_TrackService).events.append(f"B-{idx}")

        defer(_after)
        return {"app": "B"}

    client_a = TestClient(app_a)
    client_b = TestClient(app_b)
    await asyncio.gather(
        *(client_a.get(f"/tag/{i}") for i in range(15)),
        *(client_b.get(f"/tag/{i}") for i in range(15)),
    )
    assert len(svc_a.events) == 15
    assert all(ev.startswith("A-") for ev in svc_a.events)
    assert len(svc_b.events) == 15
    assert all(ev.startswith("B-") for ev in svc_b.events)


@pytest.mark.asyncio
async def test_defer_optional_per_callback_and_scope_timeout(
    caplog: pytest.LogCaptureFixture,
) -> None:
    completed: list[str] = []

    async def _too_slow() -> None:
        await asyncio.sleep(5.0)
        completed.append("never")

    with caplog.at_level(logging.ERROR):
        async with deferred_scope(timeout=0.02):
            defer(_too_slow)
            defer(lambda: completed.append("fast-after-timeout"))

    assert completed == ["fast-after-timeout"]
    assert "Deferred callback failed" in caplog.text

    completed.clear()
    with caplog.at_level(logging.ERROR):
        async with deferred_scope():
            defer(_too_slow, timeout=0.02)
            defer(lambda: completed.append("override-ok"))

    assert completed == ["override-ok"]

    async with deferred_scope():
        for bad_t in (0, -1.0, float("nan"), float("inf"), True, "1"):
            bad_val: Any = bad_t
            with pytest.raises((TypeError, ValueError)):
                defer(lambda: None, timeout=bad_val)

    for bad_t in (0, -0.5, float("nan"), True, "1"):
        bad_s: Any = bad_t
        with pytest.raises((TypeError, ValueError)):
            async with deferred_scope(timeout=bad_s):
                pass


class _TimedDeferJob(Job):
    timeout = 5.0
    events: list[str] = []

    async def handle(self) -> None:
        _TimedDeferJob.events.append("handle")
        defer(lambda: _TimedDeferJob.events.append("normal"))
        defer(lambda: _TimedDeferJob.events.append("always")).always()


@pytest.mark.asyncio
async def test_defer_queue_worker_timeout_and_ack_failure_flushes_always() -> None:
    Job.allow_job_class(_TimedDeferJob)

    # 1. Job with timeout > 0 runs defer() in the same task cleanly
    _TimedDeferJob.events.clear()
    dispatcher_ok = AsyncMock()
    dispatcher_ok.ack = AsyncMock()
    dispatcher_ok.release = AsyncMock()
    dispatcher_ok.push_failed = AsyncMock()
    worker_ok = QueueWorker(dispatcher=dispatcher_ok, allow_unsigned=True, timeout=30.0)
    payload = json.dumps(_TimedDeferJob().serialize(allow_unsigned=True))
    assert await worker_ok.process_job("default", payload) is True
    assert _TimedDeferJob.events == ["handle", "normal", "always"]

    # 2. If ack() fails after handle() succeeds, .always() still flushes (normal skipped)
    _TimedDeferJob.events.clear()
    dispatcher_err = AsyncMock()
    dispatcher_err.ack = AsyncMock(side_effect=RuntimeError("ack lost"))
    worker_err = QueueWorker(dispatcher=dispatcher_err, allow_unsigned=True, timeout=30.0)
    with pytest.raises(RuntimeError, match="ack lost"):
        await worker_err.process_job("default", payload)
    assert _TimedDeferJob.events == ["handle", "always"]
