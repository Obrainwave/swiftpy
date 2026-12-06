from __future__ import annotations

import asyncio
from typing import Any

import pytest

from swiftpy import Sleep, Timebox, helpers, support
from swiftpy.helpers import helper as helper_module
from swiftpy.support import timebox as timebox_module


def test_timebox_exports_identity() -> None:
    assert Timebox is timebox_module.Timebox
    assert support.Timebox is Timebox
    assert helpers.Timebox is Timebox
    assert helper_module.Timebox is Timebox


@pytest.mark.asyncio
async def test_timebox_pads_fast_callback_and_skips_when_exceeded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

    # Fast callback (takes 2,000 us out of 10,000 us -> waits 8,000 us = 0.008s)
    ticks = iter([1_000_000, 3_000_000])
    monkeypatch.setattr("swiftpy.support.timebox.time.perf_counter_ns", lambda: next(ticks))

    tb = Timebox()
    res = await tb.call(lambda _box: "ok", microseconds=10_000)
    assert res == "ok"
    assert sleeps == [pytest.approx(0.008)]

    # Callback exceeding fixed duration (takes 15,000 us > 10,000 us -> no extra sleep)
    sleeps.clear()
    ticks2 = iter([0, 15_000_000])
    monkeypatch.setattr("swiftpy.support.timebox.time.perf_counter_ns", lambda: next(ticks2))

    async def _slow_async() -> int:
        return 99

    assert await tb.call(_slow_async, microseconds=10_000) == 99
    assert sleeps == []


@pytest.mark.asyncio
async def test_timebox_return_early_and_dont_return_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr("swiftpy.support.timebox.time.perf_counter_ns", lambda: 0)

    tb = Timebox()

    def _early(box: Timebox) -> str:
        box.return_early()
        return "fast"

    assert await tb.call(_early, microseconds=10_000) == "fast"
    assert sleeps == []

    # Shared Timebox instance was NOT mutated by _early()
    assert await tb.call(lambda _box: "padded", microseconds=10_000) == "padded"
    assert sleeps == [pytest.approx(0.01)]

    # dont_return_early reverses a prior return_early inside callback
    sleeps.clear()

    def _toggled(box: Timebox) -> str:
        box.return_early().dont_return_early()
        return "full-wait"

    assert await tb.call(_toggled, microseconds=5_000) == "full-wait"
    assert sleeps == [pytest.approx(0.005)]


@pytest.mark.asyncio
async def test_timebox_respects_delay_on_exception_ignores_sleep_fake_and_propagates_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    ticks = iter([0, 2_500_000])
    monkeypatch.setattr("swiftpy.support.timebox.time.perf_counter_ns", lambda: next(ticks))

    tb = Timebox()

    class _AuthFailure(ValueError):
        pass

    def _boom(box: Timebox) -> None:
        box.return_early()
        raise _AuthFailure("invalid credentials")

    # Even with Sleep.fake() active and box.return_early(), exceptions wait remaining delay
    with Sleep.fake() as fake:
        with pytest.raises(_AuthFailure, match="invalid credentials"):
            await tb.call(_boom, microseconds=10_000)
        fake.assert_never_slept()

    assert sleeps == [pytest.approx(0.0075)]

    # CancelledError propagates immediately without waiting
    sleeps.clear()
    monkeypatch.setattr("swiftpy.support.timebox.time.perf_counter_ns", lambda: 0)

    async def _cancelled_cb() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await tb.call(_cancelled_cb, microseconds=10_000)
    assert sleeps == []


@pytest.mark.asyncio
async def test_timebox_concurrent_calls_isolate_early_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    orig_sleep = asyncio.sleep

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        await orig_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr("swiftpy.support.timebox.time.perf_counter_ns", lambda: 0)

    shared_box = Timebox()

    async def _task(should_early: bool) -> bool:
        def _run(box: Timebox) -> bool:
            if should_early:
                box.return_early()
            return should_early

        return await shared_box.call(_run, microseconds=10_000)

    results = await asyncio.gather(*(_task(i % 2 == 0) for i in range(20)))
    assert len(results) == 20
    # Exactly the 10 odd tasks waited 10_000 us; the 10 even tasks returned early
    assert len(sleeps) == 10
    assert all(s == pytest.approx(0.01) for s in sleeps)


@pytest.mark.asyncio
async def test_timebox_validation_errors() -> None:
    tb = Timebox()
    bad_cb: Any = "not-callable"
    with pytest.raises(TypeError, match="callable"):
        await tb.call(bad_cb, microseconds=100)

    for bad_us in (True, 1.5, "100"):
        bad_val: Any = bad_us
        with pytest.raises(TypeError):
            await tb.call(lambda: 1, microseconds=bad_val)

    with pytest.raises(ValueError, match="between 0 and"):
        await tb.call(lambda: 1, microseconds=-1)
    with pytest.raises(ValueError, match="between 0 and"):
        await tb.call(lambda: 1, microseconds=86_400_000_001)


@pytest.mark.asyncio
async def test_timebox_zero_exact_boundary_async_cb_signatures_and_sleep_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr("swiftpy.support.timebox.time.perf_counter_ns", lambda: 0)

    tb = Timebox()

    # Zero duration never sleeps
    assert await tb.call(lambda: "zero", microseconds=0) == "zero"
    assert sleeps == []

    # Exact duration match (elapsed == 10_000 us) incurs zero extra sleep
    exact_ticks = iter([1_000_000, 11_000_000])
    monkeypatch.setattr("swiftpy.support.timebox.time.perf_counter_ns", lambda: next(exact_ticks))
    assert await tb.call(lambda _b: "exact", microseconds=10_000) == "exact"
    assert sleeps == []

    # Async callback accepting Timebox argument + repeated call isolation
    monkeypatch.setattr("swiftpy.support.timebox.time.perf_counter_ns", lambda: 0)

    async def _async_early(box: Timebox) -> str:
        box.return_early()
        return "async-early"

    async def _async_toggled(box: Timebox) -> str:
        box.return_early().dont_return_early()
        return "async-wait"

    assert await tb.call(_async_early, microseconds=10_000) == "async-early"
    assert sleeps == []
    assert tb.early_return is False
    assert await tb.call(_async_toggled, microseconds=5_000) == "async-wait"
    assert sleeps == [pytest.approx(0.005)]

    # Callback signature support: *args and optional-arg callbacks both receive Timebox,
    # and invalid required multi-arg callables raise TypeError after delay padding
    sleeps.clear()
    seen_args: list[Any] = []

    def _star_args(*args: Any) -> int:
        seen_args.extend(args)
        return len(args)

    def _optional_box(box: Timebox | None = None) -> bool:
        assert isinstance(box, Timebox)
        box.return_early()
        return True

    async def _async_optional_box(box: Timebox | None = None) -> bool:
        assert isinstance(box, Timebox)
        return True

    assert await tb.call(_star_args, microseconds=1_000) == 1
    assert isinstance(seen_args[0], Timebox)
    assert await tb.call(_optional_box, microseconds=10_000) is True
    assert sleeps == [pytest.approx(0.001)]
    assert await tb.call(_async_optional_box, microseconds=2_000) is True
    assert sleeps[-1] == pytest.approx(0.002)

    def _two_args(a: int, b: int) -> int:
        return a + b

    bad_multi_arg: Any = _two_args
    with pytest.raises(TypeError):
        await tb.call(bad_multi_arg, microseconds=2_000)
    assert sleeps[-1] == pytest.approx(0.002)

    # Non-cancellation asyncio.sleep failure propagates cleanly (both normal and exception paths)
    async def _broken_sleep(_delay: float) -> None:
        raise OSError("clock device failed")

    monkeypatch.setattr(asyncio, "sleep", _broken_sleep)
    with pytest.raises(OSError, match="clock device failed"):
        await tb.call(lambda: "ok", microseconds=5_000)
    with pytest.raises(OSError, match="clock device failed"):
        await tb.call(lambda: (_ for _ in ()).throw(ValueError("cb failed")), microseconds=5_000)
