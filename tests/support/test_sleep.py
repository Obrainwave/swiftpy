from __future__ import annotations

import asyncio
import contextvars
from datetime import UTC, date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from swiftpy import Sleep, SleepFake, helpers, support
from swiftpy.helpers import helper as helper_module
from swiftpy.support import sleep as sleep_module


def test_sleep_exports_identity() -> None:
    assert Sleep is sleep_module.Sleep
    assert SleepFake is sleep_module.SleepFake
    assert support.Sleep is Sleep
    assert support.SleepFake is SleepFake
    assert helpers.Sleep is Sleep
    assert helper_module.Sleep is Sleep


@pytest.mark.asyncio
async def test_sleep_all_units_chaining_immutability_and_patched_asyncio_sleep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_delays: list[float] = []

    async def _fake_asyncio_sleep(delay: float) -> None:
        recorded_delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fake_asyncio_sleep)

    await Sleep.for_(5000).microseconds()
    await Sleep.for_(1).microsecond()
    await Sleep.for_(500).milliseconds()
    await Sleep.for_(1).millisecond()
    await Sleep.for_(2).seconds()
    await Sleep.for_(1).second()
    await Sleep.for_(1.5).minutes()
    await Sleep.for_(1).minute()
    await Sleep.for_(2).hours()
    await Sleep.for_(1).hour()
    await Sleep.for_(1).day()
    await Sleep.for_(2).days()
    await Sleep.sleep(2)
    await Sleep.usleep(5000)

    # Combined units and timedelta inputs + immutability check
    base = Sleep.for_(1).second()
    combined = base.and_(10).milliseconds().and_(timedelta(seconds=2))
    assert base.duration == timedelta(seconds=1)
    assert combined.duration == timedelta(seconds=3, milliseconds=10)
    await base
    await combined

    assert recorded_delays == [
        pytest.approx(0.005),
        pytest.approx(0.000001),
        pytest.approx(0.5),
        pytest.approx(0.001),
        pytest.approx(2.0),
        pytest.approx(1.0),
        pytest.approx(90.0),
        pytest.approx(60.0),
        pytest.approx(7200.0),
        pytest.approx(3600.0),
        pytest.approx(86400.0),
        pytest.approx(172800.0),
        pytest.approx(2.0),
        pytest.approx(0.005),
        pytest.approx(1.0),
        pytest.approx(3.01),
    ]


@pytest.mark.asyncio
async def test_sleep_then_while_until_and_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_delays: list[float] = []

    async def _fake_asyncio_sleep(delay: float) -> None:
        recorded_delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fake_asyncio_sleep)

    # .then() sync & async
    assert await Sleep.for_(1).second().then(lambda: 1 + 1) == 2

    async def _async_val() -> str:
        return "done"

    assert await Sleep.for_(50).milliseconds().then(_async_val) == "done"

    # .while_() sync & async predicates
    remaining = 3

    def _keep_sleeping() -> bool:
        nonlocal remaining
        if remaining <= 0:
            return False
        remaining -= 1
        return True

    await Sleep.for_(1).second().while_(_keep_sleeping)
    assert len(recorded_delays) == 5  # 1 + 1 + 3 from while_

    async_checks = 2

    async def _async_pred() -> bool:
        nonlocal async_checks
        if async_checks <= 0:
            return False
        async_checks -= 1
        return True

    res_after_while = await (
        Sleep.for_(250).milliseconds().while_(_async_pred).then(lambda: "finished")
    )
    assert res_after_while == "finished"
    assert len(recorded_delays) == 7

    # .until() with aware future & past datetimes and epoch timestamp
    monkeypatch.setattr("swiftpy.support.sleep.time.time", lambda: 1_000.0)
    await Sleep.until(datetime.fromtimestamp(1_060.0, tz=UTC))
    await Sleep.until(datetime.fromtimestamp(900.0, tz=UTC))  # past -> 0s (no sleep)
    await Sleep.until(1_015.5)
    assert recorded_delays[-2:] == [pytest.approx(60.0), pytest.approx(15.5)]

    # Cancellation during asyncio.sleep propagates untouched
    async def _cancelling_sleep(_delay: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", _cancelling_sleep)
    with pytest.raises(asyncio.CancelledError):
        await Sleep.for_(1).second()


@pytest.mark.asyncio
async def test_sleep_fake_assertions_and_contextvar_isolation() -> None:
    assert Sleep.is_faked() is False

    seen: list[timedelta] = []
    with Sleep.fake(lambda d: seen.append(d)) as fake:
        assert Sleep.is_faked() is True
        await Sleep.for_(1).second()
        await Sleep.for_(500).milliseconds()
        await Sleep.for_(1).second()

        fake.assert_slept(timedelta(seconds=1), times=2)
        fake.assert_slept(0.5, times=1)
        fake.assert_slept(lambda d: d >= timedelta(seconds=1), times=2)
        fake.assert_slept_times(3)
        fake.assert_sequence(
            [
                Sleep.for_(1).second(),
                timedelta(milliseconds=500),
                timedelta(seconds=1),
            ]
        )
        assert seen == [
            timedelta(seconds=1),
            timedelta(milliseconds=500),
            timedelta(seconds=1),
        ]

        fake.reset()
        fake.assert_never_slept()

    assert Sleep.is_faked() is False

    # Async context manager + concurrent ContextVar isolation across 20 tasks
    async def _worker(idx: int) -> list[timedelta]:
        async with Sleep.fake() as task_fake:
            await Sleep.for_(idx + 1).seconds()
            task_fake.assert_slept_times(1)
            return list(task_fake.sequences)

    results = await asyncio.gather(*(_worker(i) for i in range(20)))
    for i, seq in enumerate(results):
        assert seq == [timedelta(seconds=i + 1)]
    assert Sleep.is_faked() is False


@pytest.mark.asyncio
async def test_sleep_validation_errors() -> None:
    with pytest.raises(ValueError, match="unit"):
        await Sleep.for_(1)
    with pytest.raises(ValueError, match="unit"):
        _ = Sleep.for_(1).duration
    with pytest.raises(ValueError, match="unit"):
        Sleep.for_(1).and_(2)
    with pytest.raises(ValueError, match="unit"):
        Sleep.for_(1).then(lambda: 1)
    with pytest.raises(ValueError, match="unit"):
        Sleep.for_(1).while_(lambda: False)
    with pytest.raises(ValueError, match="requires a preceding"):
        Sleep.sleep(1).seconds()
    with pytest.raises(ValueError, match="Cannot combine Sleep.until"):
        Sleep.until(1_000.0).and_(1)
    with pytest.raises(ValueError, match="timezone-aware"):
        Sleep.until(datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC).replace(tzinfo=None))

    bad_numbers: tuple[Any, ...] = (-1, float("nan"), float("inf"), True, "1")
    for bad in bad_numbers:
        with pytest.raises((TypeError, ValueError)):
            Sleep.for_(bad)
        with pytest.raises((TypeError, ValueError)):
            Sleep.sleep(bad)
        with pytest.raises((TypeError, ValueError)):
            Sleep.usleep(bad)

    with pytest.raises(ValueError):
        Sleep.for_(timedelta(seconds=-1))

    bad_cb: Any = 123
    with pytest.raises(TypeError):
        Sleep.for_(1).second().then(bad_cb)
    with pytest.raises(TypeError):
        Sleep.for_(1).second().while_(bad_cb)
    with pytest.raises(TypeError):
        Sleep.fake(bad_cb)


@pytest.mark.asyncio
async def test_sleep_until_timezones_dst_exact_now_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        recorded_delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

    # Negative offset, Africa/Lagos (+01:00), and cross-timezone equal instants
    base_instant = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    monkeypatch.setattr("swiftpy.support.sleep.time.time", lambda: base_instant.timestamp())

    lagos_target = (base_instant + timedelta(seconds=90)).astimezone(ZoneInfo("Africa/Lagos"))
    neg_target = (base_instant + timedelta(seconds=90)).astimezone(timezone(timedelta(hours=-5)))
    ny_target = (base_instant + timedelta(seconds=90)).astimezone(ZoneInfo("America/New_York"))

    s_lagos = Sleep.until(lagos_target)
    s_neg = Sleep.until(neg_target)
    s_ny = Sleep.until(ny_target)
    assert s_lagos.duration == timedelta(seconds=90)
    assert s_neg.duration == timedelta(seconds=90)
    assert s_ny.duration == timedelta(seconds=90)
    await s_lagos
    await s_neg
    await s_ny
    assert recorded_delays == [pytest.approx(90.0), pytest.approx(90.0), pytest.approx(90.0)]

    # DST fall-back fold=0 vs fold=1 in America/New_York represent two distinct UTC instants 1 hour apart
    ny_tz = ZoneInfo("America/New_York")
    fold0 = datetime(2026, 11, 1, 1, 30, 0, fold=0, tzinfo=ny_tz)
    fold1 = datetime(2026, 11, 1, 1, 30, 0, fold=1, tzinfo=ny_tz)
    monkeypatch.setattr("swiftpy.support.sleep.time.time", lambda: fold0.timestamp())
    assert Sleep.until(fold0).duration == timedelta(0)
    assert Sleep.until(fold1).duration == timedelta(hours=1)
    await Sleep.until(fold0.timestamp())  # exactly equal to now -> no sleep
    assert len(recorded_delays) == 3

    # Sub-microsecond duration calls asyncio.sleep while timedelta rounds to 0, and overflow rejects cleanly
    await Sleep.for_(0.1).microseconds()
    assert Sleep.for_(0.1).microseconds().duration == timedelta(0)
    assert recorded_delays[-1] == pytest.approx(1e-7)

    with pytest.raises(ValueError, match="maximum"):
        Sleep.for_(1_000_000_000).days()
    with pytest.raises(ValueError, match="finite|maximum"):
        Sleep.for_(1e305).days()
    with pytest.raises(ValueError, match="maximum"):
        Sleep.sleep(1e308)
    with pytest.raises(ValueError, match="maximum"):
        Sleep.usleep(1e308)
    with pytest.raises(ValueError, match="maximum"):
        Sleep.for_(timedelta(days=999_999_999)).and_(timedelta(days=1))
    with pytest.raises(ValueError, match="maximum"):
        _ = Sleep.until(1e20).duration

    # Invalid until() targets
    for bad_until in (
        float("nan"),
        float("inf"),
        float("-inf"),
        True,
        "2026-01-01T00:00:00Z",
        date(2026, 1, 1),
        SimpleNamespace(timestamp=lambda: 9999.0),
    ):
        bad_val: Any = bad_until
        with pytest.raises((TypeError, ValueError)):
            Sleep.until(bad_val)


@pytest.mark.asyncio
async def test_sleep_while_exceptions_nested_fake_contexts_and_fake_assertions() -> None:
    # Sync and async while_() predicate exceptions propagate immediately
    with Sleep.fake() as fake:
        def _sync_boom() -> bool:
            raise RuntimeError("sync predicate boom")

        with pytest.raises(RuntimeError, match="sync predicate boom"):
            await Sleep.for_(1).second().while_(_sync_boom)
        fake.assert_never_slept()

        checks = 0

        async def _async_boom() -> bool:
            nonlocal checks
            checks += 1
            if checks == 2:
                raise LookupError("async predicate boom")
            return True

        with pytest.raises(LookupError, match="async predicate boom"):
            await Sleep.for_(1).second().while_(_async_boom)
        fake.assert_slept_times(1)

    # Nested Sleep.fake() contexts isolate inner recordings and restore outer fake on exit or error
    with Sleep.fake() as outer:
        await Sleep.for_(1).second()
        with Sleep.fake() as inner:
            await Sleep.for_(2).seconds()
            inner.assert_slept_times(1)
        assert Sleep.is_faked() is True
        await Sleep.for_(3).seconds()
        outer.assert_sequence([timedelta(seconds=1), timedelta(seconds=3)])

        with pytest.raises(ValueError, match="inner error"):
            async with Sleep.fake() as inner_err:
                await Sleep.for_(5).seconds()
                inner_err.assert_slept_times(1)
                raise ValueError("inner error")
        assert Sleep.is_faked() is True
    assert Sleep.is_faked() is False

    # Imperative fake() / restore()
    imp = Sleep.fake()
    assert Sleep.is_faked() is True
    Sleep.restore()
    assert Sleep.is_faked() is False
    imp.assert_never_slept()

    # Fake assertion failures, invalid args, and callback exceptions
    with Sleep.fake() as f:
        await Sleep.for_(1).second()
        with pytest.raises(AssertionError):
            f.assert_slept(2.0, times=1)
        with pytest.raises(AssertionError):
            f.assert_slept_times(2)
        with pytest.raises(AssertionError):
            f.assert_sequence([timedelta(seconds=1), timedelta(seconds=2)])
        for bad_dur in (-1, float("nan"), float("inf"), True, "1"):
            bad_d: Any = bad_dur
            with pytest.raises((TypeError, ValueError)):
                f.assert_slept(bad_d)
        for bad_count in (-1, True, "1"):
            bad_c: Any = bad_count
            with pytest.raises(ValueError):
                f.assert_slept(1.0, times=bad_c)
            with pytest.raises(ValueError):
                f.assert_slept_times(bad_c)
        bad_seq: Any = ["not-duration"]
        with pytest.raises(TypeError, match="timedelta or Sleep"):
            f.assert_sequence(bad_seq)

    def _cb_boom(_d: timedelta) -> None:
        raise RuntimeError("fake cb boom")

    with Sleep.fake(_cb_boom), pytest.raises(RuntimeError, match="fake cb boom"):
        await Sleep.for_(1).second()

    async def _async_cb_boom(_d: timedelta) -> None:
        raise KeyError("async fake cb boom")

    with Sleep.fake(_async_cb_boom), pytest.raises(KeyError, match="async fake cb boom"):
        await Sleep.for_(1).second()


@pytest.mark.asyncio
async def test_sleep_while_zero_delay_yields_and_cross_context_fake_exit_safe() -> None:
    # Zero-delay and faked while_() loops yield on every iteration instead of starving concurrent tasks
    ticks = 0

    async def _heartbeat() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0)
            ticks += 1

    hb = asyncio.create_task(_heartbeat())
    try:
        await asyncio.sleep(0)
        count = 0

        def _pred_zero() -> bool:
            nonlocal count
            count += 1
            return count < 40

        await Sleep.for_(0).seconds().while_(_pred_zero)
        assert count == 40
        assert ticks >= 30

        ticks_before_fake = ticks
        fake_count = 0

        def _pred_fake() -> bool:
            nonlocal fake_count
            fake_count += 1
            return fake_count <= 20

        with Sleep.fake() as fake:
            await Sleep.for_(1).second().while_(_pred_fake)
            fake.assert_slept_times(20)
        assert ticks > ticks_before_fake + 10
    finally:
        hb.cancel()
        with pytest.raises(asyncio.CancelledError):
            await hb

    # Cross-context fake exit falls back cleanly instead of raising ContextVar ValueError
    ctx_enter = contextvars.copy_context()
    ctx_exit = contextvars.copy_context()
    entered = ctx_enter.run(Sleep.fake)
    assert ctx_enter.run(Sleep.is_faked) is True
    ctx_exit.run(lambda: entered.__exit__(None, None, None))
    assert ctx_exit.run(Sleep.is_faked) is False
