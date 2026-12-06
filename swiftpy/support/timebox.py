"""
Fixed-duration timing-attack mitigation utility (``Timebox``) for SwiftPY.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final, Self, overload

_MAX_TIMEBOX_MICROSECONDS: Final[int] = 86_400_000_000  # 24 hours


def _callback_accepts_timebox(callback: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(callback)
    except (ValueError, TypeError):
        return False
    required_positional = 0
    optional_positional = 0
    has_var_positional = False
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            if param.default is inspect.Parameter.empty:
                required_positional += 1
            else:
                optional_positional += 1
        elif param.kind is inspect.Parameter.VAR_POSITIONAL:
            has_var_positional = True
    return required_positional == 1 or (
        required_positional == 0 and (optional_positional >= 1 or has_var_positional)
    )


class Timebox:
    """
    Ensure an async or sync callback takes at least ``microseconds`` microseconds to complete,
    mitigating coarse application-level timing side channels.

    Both one-argument ``Callable[[Timebox], R | Awaitable[R]]`` callbacks (receiving the
    per-invocation ``Timebox`` handle for ``return_early()`` / ``dont_return_early()``) and
    zero-argument ``Callable[[], R | Awaitable[R]]`` callbacks are supported. The handle is passed
    when the callback accepts a positional argument (``def cb(box)``, ``def cb(box=None)``, or
    ``def cb(*args)``).

    Security note: ``Timebox`` reduces obvious timing differences, not hardware or
    microarchitectural constant-time execution; combine it with constant-time primitives
    (such as ``hmac.compare_digest``) for cryptographic comparisons.
    """

    __slots__ = ("_early_return",)

    def __init__(self) -> None:
        self._early_return: bool = False

    @property
    def early_return(self) -> bool:
        """Whether ``return_early()`` has been flagged on this ``Timebox`` handle."""
        return self._early_return

    def return_early(self) -> Self:
        """Indicate that the remainder of the fixed duration may be skipped on normal return."""
        self._early_return = True
        return self

    def dont_return_early(self) -> Self:
        """Require waiting for the remainder of the fixed duration."""
        self._early_return = False
        return self

    async def _usleep(self, microseconds: float) -> None:
        if microseconds > 0:
            await asyncio.sleep(microseconds / 1_000_000.0)

    @overload
    async def call[R](
        self,
        callback: Callable[[Timebox], Awaitable[R]],
        microseconds: int,
    ) -> R: ...

    @overload
    async def call[R](
        self,
        callback: Callable[[], Awaitable[R]],
        microseconds: int,
    ) -> R: ...

    @overload
    async def call[R](
        self,
        callback: Callable[[Timebox], R],
        microseconds: int,
    ) -> R: ...

    @overload
    async def call[R](
        self,
        callback: Callable[[], R],
        microseconds: int,
    ) -> R: ...

    async def call[R](
        self,
        callback: (
            Callable[[Timebox], R | Awaitable[R]]
            | Callable[[], R | Awaitable[R]]
        ),
        microseconds: int,
    ) -> R:
        """
        Execute ``callback`` and wait any remaining portion of ``microseconds``.
        On ``Exception``, always waits the remaining delay before re-raising.
        """
        if not callable(callback):
            raise TypeError(
                f"Timebox.call() callback must be callable, got {type(callback).__name__}"
            )
        if isinstance(microseconds, bool) or not isinstance(microseconds, int):
            raise TypeError(
                f"Timebox.call() microseconds must be an int, got {type(microseconds).__name__}"
            )
        if microseconds < 0 or microseconds > _MAX_TIMEBOX_MICROSECONDS:
            raise ValueError(
                f"Timebox.call() microseconds must be between 0 and {_MAX_TIMEBOX_MICROSECONDS}, got {microseconds}"
            )

        invocation = Timebox()
        invocation._early_return = self._early_return
        pass_timebox = _callback_accepts_timebox(callback)
        invoker: Callable[..., R | Awaitable[R]] = callback

        start_ns = time.perf_counter_ns()
        try:
            raw = invoker(invocation) if pass_timebox else invoker()
            result: R = await raw if isinstance(raw, Awaitable) else raw
        except asyncio.CancelledError:
            raise
        except Exception:
            elapsed_us = (time.perf_counter_ns() - start_ns) / 1_000.0
            remaining_us = float(microseconds) - elapsed_us
            if remaining_us > 0:
                await self._usleep(remaining_us)
            raise

        elapsed_us = (time.perf_counter_ns() - start_ns) / 1_000.0
        remaining_us = float(microseconds) - elapsed_us
        if not invocation.early_return and remaining_us > 0:
            await self._usleep(remaining_us)
        return result


__all__ = ["Timebox"]
