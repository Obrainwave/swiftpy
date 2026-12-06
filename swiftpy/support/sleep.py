"""
Async-only fluent sleep utility and ContextVar-isolated test double for SwiftPY.
"""

from __future__ import annotations

import asyncio
import math
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Generator, Sequence
from contextvars import ContextVar, Token
from datetime import datetime, timedelta
from types import TracebackType
from typing import Any, ClassVar, Final, Self, overload

_MAX_SLEEP_SECONDS: Final[float] = float(timedelta(days=999_999_999).total_seconds())


def _validate_non_negative_number(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be int or float, got {type(value).__name__}")
    num = float(value)
    if not math.isfinite(num) or num < 0.0:
        raise ValueError(f"{label} must be finite and >= 0, got {value!r}")
    return num


def _validate_finite_number(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be int or float, got {type(value).__name__}")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{label} must be finite, got {value!r}")
    return num


def _validate_sleep_seconds(seconds: float, *, label: str) -> float:
    if not math.isfinite(seconds) or seconds < 0.0:
        raise ValueError(f"{label} must be finite and >= 0, got {seconds!r}")
    if seconds > _MAX_SLEEP_SECONDS:
        raise ValueError(
            f"{label} exceeds maximum supported duration ({_MAX_SLEEP_SECONDS} seconds)."
        )
    return seconds


def _to_timedelta(seconds: float) -> timedelta:
    if not math.isfinite(seconds) or seconds < 0.0 or seconds > _MAX_SLEEP_SECONDS:
        raise ValueError(
            f"Sleep duration exceeds maximum supported timedelta ({_MAX_SLEEP_SECONDS} seconds): {seconds!r}"
        )
    try:
        return timedelta(microseconds=round(seconds * 1_000_000))
    except OverflowError as exc:
        raise ValueError(
            f"Sleep duration exceeds maximum supported timedelta: {seconds!r}"
        ) from exc


class SleepFake:
    """
    ContextVar-isolated test double for ``Sleep`` supporting imperative
    ``Sleep.fake()`` / ``Sleep.restore()`` and sync/async context managers.
    """

    def __init__(
        self,
        callback: Callable[[timedelta], Any] | None = None,
    ) -> None:
        self.sequences: list[timedelta] = []
        self._callback = callback
        self._token: Token[SleepFake | None] | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._restore_token()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._restore_token()

    def _restore_token(self) -> None:
        token, self._token = self._token, None
        if token is None:
            Sleep.restore()
            return
        try:
            Sleep._fake_var.reset(token)
        except ValueError:
            # Exited from a different contextvars.Context than the one that entered (for example
            # test-fixture teardown running in another task); fall back to clearing the fake.
            Sleep.restore()

    async def _record(self, duration: timedelta) -> None:
        self.sequences.append(duration)
        if self._callback is not None:
            res = self._callback(duration)
            if isinstance(res, Awaitable):
                await res

    def assert_slept(
        self,
        expected: Callable[[timedelta], bool] | timedelta | float,
        times: int = 1,
    ) -> None:
        """Assert that ``Sleep`` was invoked ``times`` times matching ``expected``."""
        if isinstance(times, bool) or not isinstance(times, int) or times < 0:
            raise ValueError(f"times must be a non-negative int, got {times!r}")
        if callable(expected):
            matches = [d for d in self.sequences if expected(d)]
        elif isinstance(expected, timedelta):
            matches = [d for d in self.sequences if d == expected]
        else:
            target = _to_timedelta(
                _validate_non_negative_number(expected, label="assert_slept duration")
            )
            matches = [d for d in self.sequences if d == target]
        assert len(matches) == times, (
            f"Expected Sleep matching {expected!r} {times} time(s), "
            f"observed {len(matches)} in {self.sequences!r}."
        )

    def assert_slept_times(self, expected: int) -> None:
        """Assert the exact number of recorded sleep calls."""
        if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
            raise ValueError(f"expected must be a non-negative int, got {expected!r}")
        assert len(self.sequences) == expected, (
            f"Expected Sleep to be called {expected} time(s), "
            f"was called {len(self.sequences)} time(s): {self.sequences!r}."
        )

    def assert_never_slept(self) -> None:
        """Assert that ``Sleep`` was never awaited in this context."""
        self.assert_slept_times(0)

    def assert_sequence(self, expected: Sequence[timedelta | Sleep[Any]]) -> None:
        """Assert the exact ordered sequence of recorded sleep durations."""
        normalized: list[timedelta] = []
        for item in expected:
            if isinstance(item, Sleep):
                normalized.append(item.duration)
            elif isinstance(item, timedelta):
                normalized.append(item)
            else:
                raise TypeError(
                    f"assert_sequence() items must be timedelta or Sleep, got {type(item).__name__}"
                )
        assert self.sequences == normalized, (
            f"Expected sleep sequence {normalized!r}, got {self.sequences!r}."
        )

    def reset(self) -> None:
        """Clear recorded sleep sequences."""
        self.sequences.clear()


class Sleep[R](ABC):
    """
    Immutable, non-blocking async ``Sleep`` fluent builder and awaitable.
    """

    __slots__ = (
        "_duration_seconds",
        "_pending_amount",
        "_until_epoch",
        "_while_callback",
    )

    _fake_var: ClassVar[ContextVar[SleepFake | None]] = ContextVar(
        "swiftpy_sleep_fake", default=None
    )

    def __init__(
        self,
        *,
        duration_seconds: float = 0.0,
        pending_amount: float | None = None,
        until_epoch: float | None = None,
        while_callback: Callable[[], Any] | None = None,
    ) -> None:
        self._duration_seconds = duration_seconds
        self._pending_amount = pending_amount
        self._until_epoch = until_epoch
        self._while_callback = while_callback

    @classmethod
    def fake(
        cls,
        callback: Callable[[timedelta], Any] | None = None,
    ) -> SleepFake:
        """Enable ``Sleep`` faking isolated to the active ``ContextVar``."""
        if callback is not None and not callable(callback):
            raise TypeError(
                f"Sleep.fake() callback must be callable or None, got {type(callback).__name__}"
            )
        fake_instance = SleepFake(callback=callback)
        fake_instance._token = cls._fake_var.set(fake_instance)
        return fake_instance

    @classmethod
    def restore(cls) -> None:
        """Disable ``Sleep`` faking in the active ``ContextVar``."""
        cls._fake_var.set(None)

    @classmethod
    def is_faked(cls) -> bool:
        """Return True if ``Sleep.fake()`` is active in the current ``ContextVar``."""
        return cls._fake_var.get() is not None

    @classmethod
    def for_(cls, duration: float | timedelta) -> Sleep[None]:
        """Begin a fluent sleep duration (chain with ``.seconds()``, ``.milliseconds()``, etc.)."""
        if isinstance(duration, timedelta):
            total_sec = _validate_sleep_seconds(
                duration.total_seconds(), label="Sleep.for_() timedelta"
            )
            return _VoidSleep(duration_seconds=total_sec)
        amount = _validate_non_negative_number(duration, label="Sleep.for_() duration")
        return _VoidSleep(pending_amount=amount)

    @classmethod
    def until(cls, timestamp: datetime | float) -> Sleep[None]:
        """Sleep until a timezone-aware ``datetime`` or finite Unix epoch timestamp."""
        if isinstance(timestamp, datetime):
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError(
                    "Sleep.until() requires a timezone-aware datetime (e.g. swiftpy.now())."
                )
            epoch = timestamp.timestamp()
        else:
            epoch = _validate_finite_number(timestamp, label="Sleep.until() timestamp")
        return _VoidSleep(until_epoch=epoch)

    @classmethod
    def sleep(cls, seconds: float) -> Sleep[None]:
        """Awaitable equivalent of sleeping for ``seconds`` seconds."""
        sec = _validate_sleep_seconds(
            _validate_non_negative_number(seconds, label="Sleep.sleep() seconds"),
            label="Sleep.sleep() seconds",
        )
        return _VoidSleep(duration_seconds=sec)

    @classmethod
    def usleep(cls, microseconds: float) -> Sleep[None]:
        """Awaitable equivalent of sleeping for ``microseconds`` microseconds."""
        us = _validate_non_negative_number(
            microseconds, label="Sleep.usleep() microseconds"
        )
        sec = _validate_sleep_seconds(
            us / 1_000_000.0, label="Sleep.usleep() microseconds"
        )
        return _VoidSleep(duration_seconds=sec)

    @property
    def duration(self) -> timedelta:
        """Configured duration as a ``datetime.timedelta``."""
        if self._pending_amount is not None:
            raise ValueError(
                "Sleep unit was not specified (e.g. call .seconds() or .milliseconds())."
            )
        return _to_timedelta(self._resolve_delay_seconds())

    def _resolve_delay_seconds(self) -> float:
        if self._until_epoch is not None:
            delay = max(0.0, self._until_epoch - time.time())
            if not math.isfinite(delay) or delay > _MAX_SLEEP_SECONDS:
                raise ValueError(
                    f"Sleep.until() delay exceeds maximum supported duration: {delay!r}"
                )
            return delay
        return self._duration_seconds

    @abstractmethod
    def _rebuild(
        self,
        *,
        duration_seconds: float,
        pending_amount: float | None,
        until_epoch: float | None,
        while_callback: Callable[[], Any] | None,
    ) -> Self: ...

    @abstractmethod
    async def _finish(self) -> R: ...

    def _apply_unit(self, multiplier_seconds: float, *, unit_name: str) -> Self:
        if self._pending_amount is None:
            raise ValueError(
                f"Sleep.{unit_name}() requires a preceding Sleep.for_() or .and_() amount."
            )
        new_total = _validate_sleep_seconds(
            self._duration_seconds + (self._pending_amount * multiplier_seconds),
            label=f"Sleep.{unit_name}() total duration",
        )
        return self._rebuild(
            duration_seconds=new_total,
            pending_amount=None,
            until_epoch=self._until_epoch,
            while_callback=self._while_callback,
        )

    def microsecond(self) -> Self:
        """Apply microseconds to the pending sleep amount."""
        return self._apply_unit(1e-6, unit_name="microsecond")

    def microseconds(self) -> Self:
        """Apply microseconds to the pending sleep amount."""
        return self._apply_unit(1e-6, unit_name="microseconds")

    def millisecond(self) -> Self:
        """Apply milliseconds to the pending sleep amount."""
        return self._apply_unit(1e-3, unit_name="millisecond")

    def milliseconds(self) -> Self:
        """Apply milliseconds to the pending sleep amount."""
        return self._apply_unit(1e-3, unit_name="milliseconds")

    def second(self) -> Self:
        """Apply seconds to the pending sleep amount."""
        return self._apply_unit(1.0, unit_name="second")

    def seconds(self) -> Self:
        """Apply seconds to the pending sleep amount."""
        return self._apply_unit(1.0, unit_name="seconds")

    def minute(self) -> Self:
        """Apply minutes to the pending sleep amount."""
        return self._apply_unit(60.0, unit_name="minute")

    def minutes(self) -> Self:
        """Apply minutes to the pending sleep amount."""
        return self._apply_unit(60.0, unit_name="minutes")

    def hour(self) -> Self:
        """Apply hours to the pending sleep amount."""
        return self._apply_unit(3600.0, unit_name="hour")

    def hours(self) -> Self:
        """Apply hours to the pending sleep amount."""
        return self._apply_unit(3600.0, unit_name="hours")

    def day(self) -> Self:
        """Apply days to the pending sleep amount."""
        return self._apply_unit(86400.0, unit_name="day")

    def days(self) -> Self:
        """Apply days to the pending sleep amount."""
        return self._apply_unit(86400.0, unit_name="days")

    def and_(self, duration: float | timedelta) -> Self:
        """Add another duration segment onto this ``Sleep`` instance."""
        if self._pending_amount is not None:
            raise ValueError("Must specify a unit before chaining .and_().")
        if self._until_epoch is not None:
            raise ValueError("Cannot combine Sleep.until() with .and_().")
        if isinstance(duration, timedelta):
            extra = _validate_sleep_seconds(
                duration.total_seconds(), label="Sleep.and_() timedelta"
            )
            combined = _validate_sleep_seconds(
                self._duration_seconds + extra, label="Sleep.and_() total duration"
            )
            return self._rebuild(
                duration_seconds=combined,
                pending_amount=None,
                until_epoch=None,
                while_callback=self._while_callback,
            )
        amount = _validate_non_negative_number(duration, label="Sleep.and_() duration")
        return self._rebuild(
            duration_seconds=self._duration_seconds,
            pending_amount=amount,
            until_epoch=None,
            while_callback=self._while_callback,
        )

    def while_(self, callback: Callable[[], Any]) -> Self:
        """Repeatedly sleep for the configured duration while ``callback()`` returns truthy."""
        if self._pending_amount is not None:
            raise ValueError("Must specify a unit before calling .while_().")
        if not callable(callback):
            raise TypeError(
                f"Sleep.while_() callback must be callable, got {type(callback).__name__}"
            )
        return self._rebuild(
            duration_seconds=self._duration_seconds,
            pending_amount=None,
            until_epoch=self._until_epoch,
            while_callback=callback,
        )

    @overload
    def then[T](self, callback: Callable[[], Awaitable[T]]) -> Sleep[T]: ...

    @overload
    def then[T](self, callback: Callable[[], T]) -> Sleep[T]: ...

    def then[T](
        self,
        callback: Callable[[], Awaitable[T]] | Callable[[], T],
    ) -> Sleep[T]:
        """Return a new ``Sleep`` that invokes ``callback()`` after sleeping and yields its result."""
        if self._pending_amount is not None:
            raise ValueError("Must specify a unit before calling .then().")
        if not callable(callback):
            raise TypeError(
                f"Sleep.then() callback must be callable, got {type(callback).__name__}"
            )
        return _ThenSleep(
            callback,
            duration_seconds=self._duration_seconds,
            until_epoch=self._until_epoch,
            while_callback=self._while_callback,
        )

    async def _sleep_once(self, delay_seconds: float) -> None:
        fake = self._fake_var.get()
        if fake is not None:
            await fake._record(_to_timedelta(delay_seconds))
            return
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)

    async def _execute(self) -> R:
        if self._pending_amount is not None:
            raise ValueError(
                "Sleep unit was not specified (e.g. call .seconds() or .milliseconds())."
            )
        if self._while_callback is not None:
            while True:
                cond = self._while_callback()
                if isinstance(cond, Awaitable):
                    cond = await cond
                if not cond:
                    break
                delay = self._resolve_delay_seconds()
                await self._sleep_once(delay)
                if delay <= 0 or self._fake_var.get() is not None:
                    # Zero-length or faked sleeps never suspend, so yield explicitly to keep
                    # the event loop responsive while the predicate stays truthy.
                    await asyncio.sleep(0)
        else:
            await self._sleep_once(self._resolve_delay_seconds())
        return await self._finish()

    def __await__(self) -> Generator[Any, None, R]:
        return self._execute().__await__()


class _VoidSleep(Sleep[None]):
    """Concrete ``Sleep[None]`` returning ``None`` on await."""

    __slots__ = ()

    def _rebuild(
        self,
        *,
        duration_seconds: float,
        pending_amount: float | None,
        until_epoch: float | None,
        while_callback: Callable[[], Any] | None,
    ) -> Self:
        return type(self)(
            duration_seconds=duration_seconds,
            pending_amount=pending_amount,
            until_epoch=until_epoch,
            while_callback=while_callback,
        )

    async def _finish(self) -> None:
        return None


class _ThenSleep[T](Sleep[T]):
    """Concrete ``Sleep[T]`` invoking a post-sleep callback and returning its result."""

    __slots__ = ("_then_callback",)

    def __init__(
        self,
        then_callback: Callable[[], Awaitable[T]] | Callable[[], T],
        *,
        duration_seconds: float = 0.0,
        pending_amount: float | None = None,
        until_epoch: float | None = None,
        while_callback: Callable[[], Any] | None = None,
    ) -> None:
        super().__init__(
            duration_seconds=duration_seconds,
            pending_amount=pending_amount,
            until_epoch=until_epoch,
            while_callback=while_callback,
        )
        self._then_callback = then_callback

    def _rebuild(
        self,
        *,
        duration_seconds: float,
        pending_amount: float | None,
        until_epoch: float | None,
        while_callback: Callable[[], Any] | None,
    ) -> Self:
        return type(self)(
            self._then_callback,
            duration_seconds=duration_seconds,
            pending_amount=pending_amount,
            until_epoch=until_epoch,
            while_callback=while_callback,
        )

    async def _finish(self) -> T:
        raw = self._then_callback()
        if isinstance(raw, Awaitable):
            res: T = await raw
            return res
        return raw


__all__ = ["Sleep", "SleepFake"]
