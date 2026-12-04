from __future__ import annotations

import asyncio
import gc
import math
import warnings
import weakref
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import AsyncMock

import pytest

from swiftpy import (
    Application,
    Request,
    Response,
    helpers,
    json_response,
    once,
    retry,
    support,
    throw_if,
    throw_unless,
)
from swiftpy.core.context import Context
from swiftpy.helpers import helper as helper_module
from swiftpy.support import flow as flow_module
from swiftpy.testing.http_client import TestClient


class _CustomDomainError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def test_flow_helper_exports_identity() -> None:
    for name in ("once", "retry", "throw_if", "throw_unless"):
        fn = getattr(flow_module, name)
        assert getattr(support, name) is fn
        assert getattr(helpers, name) is fn
        assert getattr(helper_module, name) is fn
    assert once is flow_module.once
    assert retry is flow_module.retry
    assert throw_if is flow_module.throw_if
    assert throw_unless is flow_module.throw_unless


def test_throw_if_and_throw_unless() -> None:
    assert throw_if(False, _CustomDomainError, "E1") is False
    assert throw_if(0, "never") == 0
    assert throw_if(None, RuntimeError("never")) is None

    assert throw_unless(True, _CustomDomainError, "E1") is True
    assert throw_unless("payload", RuntimeError) == "payload"
    assert throw_unless(42, "never") == 42

    with pytest.raises(_CustomDomainError) as exc_cls:
        throw_if(True, _CustomDomainError, "E_FORBIDDEN", "Access denied")
    assert exc_cls.value.code == "E_FORBIDDEN"
    assert exc_cls.value.detail == "Access denied"

    explicit_exc = ValueError("already built")
    with pytest.raises(ValueError) as exc_inst:
        throw_unless(False, explicit_exc)
    assert exc_inst.value is explicit_exc

    with pytest.raises(RuntimeError, match="Plain message error"):
        throw_if("truthy", "Plain message error")

    with pytest.raises(RuntimeError):
        throw_if(True)

    with pytest.raises(TypeError):
        throw_if(False, explicit_exc, "extra-arg")
    with pytest.raises(TypeError):
        throw_unless(True, explicit_exc, "extra-arg")

    with pytest.raises(TypeError):
        throw_if(False, "msg", "extra-arg")
    with pytest.raises(TypeError):
        throw_unless(True, "msg", "extra-arg")

    bad_excs: tuple[Any, ...] = (123, KeyboardInterrupt, KeyboardInterrupt(), object())
    for bad_exc in bad_excs:
        with pytest.raises(TypeError):
            throw_if(False, bad_exc)
        with pytest.raises(TypeError):
            throw_unless(True, bad_exc)

    # Traceback preserves call site when raising class or existing instance
    def _helper_call_site() -> None:
        throw_if(True, ValueError, "trace-check")

    with pytest.raises(ValueError) as tb_info:
        _helper_call_site()
    assert any(
        frame.name == "_helper_call_site" for frame in tb_info.traceback
    )


@pytest.mark.asyncio
async def test_retry_async_sync_backoff_when_and_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep_mock = AsyncMock(return_value=None)
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)

    # 1. Succeeds on 1st attempt without sleeping
    async def immediate() -> str:
        return "ok"

    assert await retry(3, immediate, sleep=0.5) == "ok"
    assert sleep_mock.await_count == 0

    # 2. Async callback accepting attempt succeeds on 3rd attempt
    seen_attempts: list[int] = []

    async def flaky_with_attempt(attempt: int) -> int:
        seen_attempts.append(attempt)
        if attempt < 3:
            raise ValueError(f"fail-{attempt}")
        return attempt * 10

    assert await retry(5, flaky_with_attempt, sleep=0.25) == 30
    assert seen_attempts == [1, 2, 3]
    assert [call.args[0] for call in sleep_mock.await_args_list] == [0.25, 0.25]

    # 3. Sync zero-arg callback + sleep schedule sequence + exhaustion re-raises last exception
    sleep_mock.reset_mock()
    errors = [RuntimeError("e1"), RuntimeError("e2"), RuntimeError("e3")]
    sync_calls = 0

    def always_fails() -> int:
        nonlocal sync_calls
        err = errors[sync_calls]
        sync_calls += 1
        raise err

    with pytest.raises(RuntimeError) as final_exc:
        await retry([0.1, 0.2], always_fails)
    assert final_exc.value is errors[2]
    assert sync_calls == 3
    assert [call.args[0] for call in sleep_mock.await_args_list] == [0.1, 0.2]

    # 4. Empty schedule runs exactly 1 attempt
    sleep_mock.reset_mock()
    assert await retry([], lambda: "single") == "single"
    assert sleep_mock.await_count == 0

    # 5. Dynamic sleep callback and when veto
    sleep_mock.reset_mock()
    attempts_dyn = 0

    async def transient_then_fatal(attempt: int) -> str:
        nonlocal attempts_dyn
        attempts_dyn += 1
        if attempt == 1:
            raise TimeoutError("transient")
        raise PermissionError("fatal")

    with pytest.raises(PermissionError):
        await retry(
            5,
            transient_then_fatal,
            sleep=lambda attempt, exc: attempt * 0.5,
            when=lambda exc: isinstance(exc, TimeoutError),
        )
    assert attempts_dyn == 2
    assert [call.args[0] for call in sleep_mock.await_args_list] == [0.5]

    # 6. CancelledError propagates immediately without retry or sleep
    sleep_mock.reset_mock()
    cancel_calls = 0

    async def cancels() -> None:
        nonlocal cancel_calls
        cancel_calls += 1
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await retry(3, cancels, sleep=0.1)
    assert cancel_calls == 1
    assert sleep_mock.await_count == 0

    # 7. when returning False on 1st failure stops immediately with 0 sleeps; when raising propagates
    sleep_mock.reset_mock()
    veto_calls = 0

    def fail_veto(attempt: int) -> None:
        nonlocal veto_calls
        veto_calls += 1
        raise RuntimeError(f"veto-{attempt}")

    with pytest.raises(RuntimeError, match="veto-1"):
        await retry(4, fail_veto, sleep=0.5, when=lambda _exc: False)
    assert veto_calls == 1
    assert sleep_mock.await_count == 0

    def bad_when(_exc: Exception) -> bool:
        raise ValueError("predicate-error")

    with pytest.raises(ValueError, match="predicate-error"):
        await retry(3, fail_veto, sleep=0.1, when=bad_when)

    # 8. Sleep callback receives exact (attempt, exc), can raise, and handles tiny positive delays
    sleep_mock.reset_mock()
    sleep_args: list[tuple[int, str]] = []
    seen_multi: list[int] = []

    def multi_fail_then_ok(attempt: int) -> str:
        seen_multi.append(attempt)
        if attempt < 4:
            raise TimeoutError(f"t-{attempt}")
        return "done"

    def calc_sleep(attempt: int, exc: Exception) -> float:
        sleep_args.append((attempt, str(exc)))
        return 1e-6

    assert await retry(5, multi_fail_then_ok, sleep=calc_sleep) == "done"
    assert seen_multi == [1, 2, 3, 4]
    assert sleep_args == [(1, "t-1"), (2, "t-2"), (3, "t-3")]
    assert [call.args[0] for call in sleep_mock.await_args_list] == [1e-6, 1e-6, 1e-6]

    def bad_sleep_cb(_attempt: int, _exc: Exception) -> float:
        raise LookupError("sleep-cb-boom")

    with pytest.raises(LookupError, match="sleep-cb-boom"):
        await retry(3, lambda: (_ for _ in ()).throw(RuntimeError("x")), sleep=bad_sleep_cb)

    # 9. BaseException (KeyboardInterrupt / SystemExit) is never swallowed; times=1 runs once
    sleep_mock.reset_mock()
    kb_calls = 0

    def raise_kb() -> None:
        nonlocal kb_calls
        kb_calls += 1
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        await retry(3, raise_kb, sleep=0.1)
    assert kb_calls == 1
    assert sleep_mock.await_count == 0

    with pytest.raises(RuntimeError, match="single-shot"):
        await retry(1, lambda: (_ for _ in ()).throw(RuntimeError("single-shot")), sleep=1.0)
    assert sleep_mock.await_count == 0

    # 10. Default positional parameters are NOT overwritten with attempt number
    def with_default(url: str = "https://default.test") -> str:
        return url

    assert await retry(2, with_default) == "https://default.test"


@pytest.mark.asyncio
async def test_retry_validation_bounds() -> None:
    async def noop() -> int:
        return 1

    for bad_times in (0, -2, 1001):
        with pytest.raises(ValueError):
            await retry(bad_times, noop)

    bad_time_types: tuple[Any, ...] = (True, "3", 1.5, None)
    for bad_t in bad_time_types:
        with pytest.raises(TypeError):
            await retry(bad_t, noop)

    with pytest.raises(ValueError):
        await retry([0.0] * 1000, noop)

    for bad_sleep in (-0.1, math.nan, math.inf):
        with pytest.raises(ValueError):
            await retry(2, noop, sleep=bad_sleep)
        with pytest.raises(ValueError):
            await retry([bad_sleep], noop)

    bad_sleep_types: tuple[Any, ...] = (True, "100")
    for bad_s in bad_sleep_types:
        with pytest.raises(TypeError):
            await retry(2, noop, sleep=bad_s)

    bad_cb: Any = 123
    with pytest.raises(TypeError):
        await retry(2, bad_cb)

    bad_when: Any = "yes"
    with pytest.raises(TypeError):
        await retry(2, noop, when=bad_when)

    async def fail_once() -> None:
        raise RuntimeError("boom")

    with pytest.raises(ValueError):
        await retry(2, fail_once, sleep=lambda _a, _e: -1.0)

    # Reject combining a sleep schedule with a non-zero or callable sleep
    with pytest.raises(ValueError, match="cannot combine"):
        await retry([0.1, 0.2], noop, sleep=0.5)
    with pytest.raises(ValueError, match="cannot combine"):
        await retry([0.1], noop, sleep=lambda _a, _e: 0.1)

    # Reject async when and async sleep callbacks (both coroutine functions and awaitable returns) without RuntimeWarning
    async def async_when(_exc: Exception) -> bool:
        return False

    async def async_sleep(_attempt: int, _exc: Exception) -> float:
        return 0.1

    def sync_returning_when_coro(e: Exception) -> Any:
        return async_when(e)

    def sync_returning_sleep_coro(a: int, e: Exception) -> Any:
        return async_sleep(a, e)

    bad_async_when: Any = async_when
    bad_async_sleep: Any = async_sleep
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        with pytest.raises(TypeError, match="when predicate must be synchronous"):
            await retry(2, fail_once, when=bad_async_when)
        with pytest.raises(TypeError, match="sleep callback must be synchronous"):
            await retry(2, fail_once, sleep=bad_async_sleep)
        with pytest.raises(TypeError, match="when predicate returned an awaitable"):
            await retry(2, fail_once, when=sync_returning_when_coro)
        with pytest.raises(TypeError, match="sleep callback returned an awaitable"):
            await retry(2, fail_once, sleep=sync_returning_sleep_coro)
    assert not [w for w in recorded if issubclass(w.category, RuntimeWarning)]


def test_once_sync_caching_instances_exceptions_and_cleanup() -> None:
    Context.clear()
    try:
        calls = 0

        @once
        def compute() -> int:
            nonlocal calls
            calls += 1
            return calls * 100

        assert compute() == 100
        assert compute() == 100
        assert calls == 1

        # None result is cached without re-executing
        none_calls = 0

        @once
        def returns_none() -> None:
            nonlocal none_calls
            none_calls += 1

        assert returns_none() is None
        assert returns_none() is None
        assert none_calls == 1

        # False, 0, and empty containers are cached accurately (no truthiness check)
        falsy_calls = 0

        @once
        def returns_false() -> bool:
            nonlocal falsy_calls
            falsy_calls += 1
            return False

        @once
        def returns_zero() -> int:
            nonlocal falsy_calls
            falsy_calls += 1
            return 0

        @once
        def returns_empty_list() -> list[int]:
            nonlocal falsy_calls
            falsy_calls += 1
            return []

        assert returns_false() is False
        assert returns_false() is False
        assert returns_zero() == 0
        assert returns_zero() == 0
        assert returns_empty_list() == []
        assert returns_empty_list() == []
        assert falsy_calls == 3

        # Nested @once calls and self-recursive failure do not corrupt cache
        inner_calls = 0
        outer_calls = 0

        @once
        def inner_once() -> int:
            nonlocal inner_calls
            inner_calls += 1
            return 10

        @once
        def outer_once() -> int:
            nonlocal outer_calls
            outer_calls += 1
            return inner_once() + 5

        assert outer_once() == 15
        assert outer_once() == 15
        assert inner_once() == 10
        assert (outer_calls, inner_calls) == (1, 1)

        rec_calls = 0

        @once
        def self_recursive() -> int:
            nonlocal rec_calls
            rec_calls += 1
            if rec_calls <= 5:
                return self_recursive()
            return 99

        # On first invocation rec_calls climbs above 5 so it succeeds; ensure clean entry when raising
        @once
        def infinite_self() -> int:
            return infinite_self()

        with pytest.raises(RecursionError):
            infinite_self()
        assert self_recursive() == 99

        # Per-instance isolation and GC release after Context.clear()
        class _NumberService:
            def __init__(self, base: int) -> None:
                self.base = base
                self.invocations = 0

            @once
            def compute(self) -> list[int]:
                self.invocations += 1
                return [self.base, self.invocations]

        svc_one = _NumberService(10)
        svc_two = _NumberService(20)
        ref_one = weakref.ref(svc_one)

        assert svc_one.compute() == [10, 1]
        assert svc_one.compute() == [10, 1]
        assert svc_two.compute() == [20, 1]
        assert svc_two.compute() == [20, 1]
        assert svc_one.invocations == 1
        assert svc_two.invocations == 1

        # Exceptions are NOT cached
        err_calls = 0

        @once
        def fail_first() -> str:
            nonlocal err_calls
            err_calls += 1
            if err_calls == 1:
                raise ValueError("transient")
            return f"ok-{err_calls}"

        with pytest.raises(ValueError):
            fail_first()
        assert fail_first() == "ok-2"
        assert fail_first() == "ok-2"
        assert err_calls == 2

        # Weakref-backed @once does not pin weak-referenceable instances in memory
        del svc_one
        gc.collect()
        assert ref_one() is None

        # @classmethod works with @once
        class _ClassOnceDemo:
            calls = 0

            @classmethod
            @once
            def label(cls) -> str:
                cls.calls += 1
                return f"{cls.__name__}-{cls.calls}"

        assert _ClassOnceDemo.label() == "_ClassOnceDemo-1"
        assert _ClassOnceDemo.label() == "_ClassOnceDemo-1"
        assert _ClassOnceDemo.calls == 1

        # Context.clear resets memoized values for functions and classmethods
        Context.clear()
        assert compute() == 200
        assert calls == 2
        assert _ClassOnceDemo.label() == "_ClassOnceDemo-2"
    finally:
        Context.clear()


def test_once_rejects_invalid_targets_and_arguments() -> None:
    async def async_fn() -> int:
        return 1

    def with_arg(x: int) -> int:
        return x

    def method_with_arg(self: object, x: int) -> int:
        return x

    def gen_fn() -> Any:
        yield 1

    bad_targets: tuple[Any, ...] = (async_fn, with_arg, method_with_arg, gen_fn, 123, object)
    for target in bad_targets:
        with pytest.raises(TypeError):
            once(target)

    @once
    def zero_arg() -> int:
        return 7

    bad_call: Any = zero_arg
    with pytest.raises(TypeError):
        bad_call(1)
    with pytest.raises(TypeError):
        bad_call(x=1)

    @once
    def returns_awaitable() -> Any:
        async def _inner() -> int:
            return 1

        return _inner()

    Context.clear()
    try:
        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter("always")
            with pytest.raises(TypeError):
                returns_awaitable()
        assert not [w for w in recorded if issubclass(w.category, RuntimeWarning)]
    finally:
        Context.clear()


@pytest.mark.asyncio
async def test_once_async_task_isolation_across_50_concurrent_tasks() -> None:
    Context.clear()
    try:
        counter = 0

        @once
        def task_token() -> int:
            nonlocal counter
            counter += 1
            return counter

        # Populate in parent task first so child tasks inherit ContextVar snapshot
        parent_val = task_token()
        assert parent_val == 1

        async def worker(idx: int) -> tuple[int, int, int]:
            await asyncio.sleep(0)
            first = task_token()
            await asyncio.sleep(0)
            second = task_token()
            return idx, first, second

        results = await asyncio.gather(*(worker(i) for i in range(50)))
        first_values = {first for _, first, _ in results}
        assert len(first_values) == 50
        assert parent_val not in first_values
        for _, first, second in results:
            assert first == second
        assert task_token() == parent_val
    finally:
        Context.clear()


@pytest.mark.asyncio
async def test_once_http_request_cleanup_and_thread_isolation() -> None:
    req_counter = 0

    @once
    def per_request_id() -> int:
        nonlocal req_counter
        req_counter += 1
        return req_counter

    app = Application(auto_discover_providers=False)

    @app.get("/once-check")
    async def once_check(req: Request) -> Response:
        return json_response({"a": per_request_id(), "b": per_request_id()})

    client = TestClient(app)
    r1 = await client.get("/once-check")
    r2 = await client.get("/once-check")
    r1.assert_json({"a": 1, "b": 1})
    r2.assert_json({"a": 2, "b": 2})

    # Thread isolation via contextvars
    thread_counter = 0

    @once
    def per_thread_val() -> int:
        nonlocal thread_counter
        thread_counter += 1
        return thread_counter

    def _run_in_thread(_idx: int) -> tuple[int, int]:
        Context.clear()
        try:
            return per_thread_val(), per_thread_val()
        finally:
            Context.clear()

    with ThreadPoolExecutor(max_workers=4) as pool:
        thread_results = list(pool.map(_run_in_thread, range(8)))

    for first, second in thread_results:
        assert first == second
    assert len({first for first, _ in thread_results}) == 8
