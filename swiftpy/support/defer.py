"""
Post-response / post-job deferred callback registration and execution for SwiftPY.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Final, Self

from swiftpy.core.context import Context

logger = logging.getLogger("swiftpy.support.defer")

_DEFERRED_CONTEXT_KEY: Final[str] = "__swiftpy_deferred__"
_MAX_DEFERRED_CALLBACKS: Final[int] = 1_000


def _current_task_or_none() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _validate_timeout(timeout: object, *, label: str) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError(f"{label} timeout must be a positive float or None, got {type(timeout).__name__}")
    sec = float(timeout)
    if not math.isfinite(sec) or sec <= 0.0:
        raise ValueError(f"{label} timeout must be finite and > 0, got {timeout!r}")
    return sec


class DeferredCallback:
    """Handle returned by ``defer()`` allowing ``.always()`` configuration."""

    __slots__ = ("_always", "_callback", "_name", "_timeout")

    def __init__(
        self,
        callback: Callable[[], Any],
        *,
        name: str | None = None,
        always: bool = False,
        timeout: float | None = None,
    ) -> None:
        self._callback = callback
        self._name = name
        self._always = always
        self._timeout = timeout

    @property
    def name(self) -> str | None:
        """Optional deduplication name for this deferred callback."""
        return self._name

    @property
    def timeout(self) -> float | None:
        """Optional per-callback execution timeout in seconds."""
        return self._timeout

    @property
    def is_always(self) -> bool:
        """Return True when this callback runs even on 4xx/5xx responses or failures."""
        return self._always

    def always(self, enabled: bool = True) -> Self:
        """Mark this deferred callback to run regardless of response status or failure."""
        if not isinstance(enabled, bool):
            raise TypeError(
                f"DeferredCallback.always() expects bool, got {type(enabled).__name__}"
            )
        self._always = enabled
        return self


class _DeferredQueue:
    """Task-scoped ordered queue of deferred callbacks."""

    __slots__ = ("entries",)

    def __init__(self) -> None:
        self.entries: list[DeferredCallback] = []

    def add(self, entry: DeferredCallback) -> DeferredCallback:
        if entry.name is not None:
            for idx, existing in enumerate(self.entries):
                if existing.name == entry.name:
                    self.entries[idx] = entry
                    return entry
        if len(self.entries) >= _MAX_DEFERRED_CALLBACKS:
            raise RuntimeError(
                f"Exceeded maximum of {_MAX_DEFERRED_CALLBACKS} deferred callbacks in scope."
            )
        self.entries.append(entry)
        return entry


class _DeferredScopeToken:
    """Internal handle representing an active task-owned deferred execution scope."""

    __slots__ = ("closed", "default_timeout", "owner_task", "previous_entry", "queue")

    def __init__(
        self,
        owner_task: asyncio.Task[Any] | None,
        queue: _DeferredQueue,
        previous_entry: object,
        default_timeout: float | None = None,
    ) -> None:
        self.owner_task = owner_task
        self.queue = queue
        self.previous_entry = previous_entry
        self.default_timeout = default_timeout
        self.closed = False


def enter_deferred_scope(*, timeout: float | None = None) -> _DeferredScopeToken:
    """Open a task-owned deferred callback scope in ``Context``."""
    validated_timeout = _validate_timeout(timeout, label="enter_deferred_scope()")
    cur_task = _current_task_or_none()
    previous = Context.get(_DEFERRED_CONTEXT_KEY)
    prev_same_task = (
        previous
        if (
            isinstance(previous, tuple)
            and len(previous) == 2
            and previous[0] is cur_task
            and isinstance(previous[1], _DeferredQueue)
        )
        else None
    )
    queue = _DeferredQueue()
    Context.set(_DEFERRED_CONTEXT_KEY, (cur_task, queue))
    return _DeferredScopeToken(cur_task, queue, prev_same_task, validated_timeout)


def clear_deferred_scope(token: _DeferredScopeToken) -> None:
    """Discard pending deferred callbacks and restore any enclosing same-task scope."""
    if token.closed:
        return
    token.closed = True
    token.queue.entries.clear()
    Context.set(_DEFERRED_CONTEXT_KEY, token.previous_entry)


async def _await_with_optional_timeout(
    awaitable: Awaitable[Any],
    timeout: float | None,
) -> Any:
    if timeout is not None:
        return await asyncio.wait_for(awaitable, timeout=timeout)
    return await awaitable


async def flush_deferred_scope(
    token: _DeferredScopeToken,
    *,
    succeeded: bool,
) -> None:
    """Execute registered deferred callbacks (or only ``.always()`` ones when ``succeeded=False``)."""
    if token.closed:
        return
    executed_count = 0
    try:
        while token.queue.entries:
            batch = list(token.queue.entries)
            token.queue.entries.clear()
            for entry in batch:
                if executed_count >= _MAX_DEFERRED_CALLBACKS:
                    logger.error(
                        "Deferred callback execution limit (%d) reached; remaining callbacks skipped",
                        _MAX_DEFERRED_CALLBACKS,
                    )
                    return
                if not succeeded and not entry.is_always:
                    continue
                executed_count += 1
                effective_timeout = (
                    entry.timeout if entry.timeout is not None else token.default_timeout
                )
                try:
                    result = entry._callback()
                    if isinstance(result, Awaitable):
                        await _await_with_optional_timeout(result, effective_timeout)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Deferred callback%s failed",
                        f" '{entry.name}'" if entry.name else "",
                    )
    finally:
        clear_deferred_scope(token)


def defer(
    callback: Callable[[], Any],
    *,
    name: str | None = None,
    always: bool = False,
    timeout: float | None = None,
) -> DeferredCallback:
    """
    Register a sync or async zero-argument callback to execute in FIFO registration order
    strictly after the active HTTP response finishes transmitting (without body/disconnect
    errors and status < 400), queue job, CLI action, or nested ``deferred_scope()`` exits.

    Inner nested scopes flush immediately on exit rather than transferring callbacks to parents.
    By default callbacks only execute on success unless ``always=True`` / ``.always()`` is set;
    on ``asyncio.CancelledError``, neither normal nor ``.always()`` callbacks execute.
    """
    if inspect.iscoroutine(callback):
        callback.close()
        raise TypeError(
            "defer() expects a callable function/lambda, not an already-created coroutine."
        )
    if not callable(callback):
        raise TypeError(
            f"defer() callback must be callable, got {type(callback).__name__}"
        )
    if name is not None:
        if not isinstance(name, str):
            raise TypeError(
                f"defer() name must be a str or None, got {type(name).__name__}"
            )
        if not name.strip():
            raise ValueError("defer() name must not be empty.")
    if not isinstance(always, bool):
        raise TypeError(
            f"defer() always flag must be a bool, got {type(always).__name__}"
        )
    validated_timeout = _validate_timeout(timeout, label="defer()")

    cur_task = _current_task_or_none()
    entry = Context.get(_DEFERRED_CONTEXT_KEY)
    if (
        not isinstance(entry, tuple)
        or len(entry) != 2
        or entry[0] is not cur_task
        or not isinstance(entry[1], _DeferredQueue)
    ):
        raise RuntimeError(
            "defer() requires an active HTTP request, queue job, CLI action, or deferred_scope()."
        )

    return entry[1].add(
        DeferredCallback(callback, name=name, always=always, timeout=validated_timeout)
    )


@asynccontextmanager
async def deferred_scope(*, timeout: float | None = None) -> AsyncGenerator[None, None]:
    """
    Async context manager bounding a deferred callback lifecycle outside HTTP/Queue/CLI.
    Flushes normally on clean exit, flushes ``.always()`` callbacks only on ``Exception``,
    and skips execution on ``asyncio.CancelledError``.
    """
    token = enter_deferred_scope(timeout=timeout)
    cancelled = False
    succeeded = True
    try:
        yield
    except asyncio.CancelledError:
        cancelled = True
        raise
    except Exception:
        succeeded = False
        raise
    finally:
        if cancelled:
            clear_deferred_scope(token)
        else:
            await flush_deferred_scope(token, succeeded=succeeded)


__all__ = [
    "DeferredCallback",
    "clear_deferred_scope",
    "defer",
    "deferred_scope",
    "enter_deferred_scope",
    "flush_deferred_scope",
]
