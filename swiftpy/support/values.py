"""
Value inspection, object literal, and fluent tap helpers for SwiftPY.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Awaitable, Callable, Coroutine, Sized
from types import SimpleNamespace
from typing import Any, overload


def blank(value: object) -> bool:
    """
    Determine whether ``value`` is blank:
    ``None``, whitespace-only strings, or empty ``Sized`` containers.
    Numbers (including ``0``) and booleans (including ``False``) are never blank.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (bool, int, float, complex)):
        return False
    if isinstance(value, Sized):
        return len(value) == 0
    return False


def filled(value: object) -> bool:
    """Determine whether ``value`` is not blank."""
    return not blank(value)


def literal(**kwargs: Any) -> SimpleNamespace:
    """Create a dynamic attribute-accessible object from keyword arguments."""
    return SimpleNamespace(**kwargs)


def _safe_wrap_attrs(target: Callable[..., Any]) -> tuple[str, ...]:
    return tuple(attr for attr in functools.WRAPPER_ASSIGNMENTS if hasattr(target, attr))


class _TapProxy[T]:
    """Method-chaining proxy returned by ``tap(value)`` that always returns ``value``."""

    __slots__ = ("_tap_target",)

    def __init__(self, target: T) -> None:
        self._tap_target = target

    def __getattr__(self, name: str) -> Callable[..., T]:
        attr = getattr(self._tap_target, name)
        if not callable(attr):
            raise TypeError(
                f"tap() proxy can only call methods on {type(self._tap_target).__name__}; "
                f"attribute '{name}' is not callable."
            )

        @functools.wraps(attr, assigned=_safe_wrap_attrs(attr))
        def _proxy_method(*args: Any, **kwargs: Any) -> T:
            result = attr(*args, **kwargs)
            if isinstance(result, Awaitable):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError(
                    f"Method '{name}' returned an awaitable; use atap() for async methods."
                )
            return self._tap_target

        return _proxy_method


class _ATapProxy[T]:
    """Async method-chaining proxy returned by ``atap(value)`` that always returns ``value``."""

    __slots__ = ("_tap_target",)

    def __init__(self, target: T) -> None:
        self._tap_target = target

    def __getattr__(self, name: str) -> Callable[..., Coroutine[Any, Any, T]]:
        attr = getattr(self._tap_target, name)
        if not callable(attr):
            raise TypeError(
                f"atap() proxy can only call methods on {type(self._tap_target).__name__}; "
                f"attribute '{name}' is not callable."
            )

        @functools.wraps(attr, assigned=_safe_wrap_attrs(attr))
        async def _proxy_method(*args: Any, **kwargs: Any) -> T:
            result = attr(*args, **kwargs)
            if isinstance(result, Awaitable):
                await result
            return self._tap_target

        return _proxy_method


@overload
def tap[T](value: T, callback: None = None) -> _TapProxy[T]: ...


@overload
def tap[T](value: T, callback: Callable[[T], Any]) -> T: ...


def tap[T](
    value: T,
    callback: Callable[[T], Any] | None = None,
) -> _TapProxy[T] | T:
    """
    Invoke ``callback(value)`` and return ``value``, or return a method proxy
    whose method calls return ``value``.
    """
    if callback is None:
        return _TapProxy(value)
    if not callable(callback):
        raise TypeError(
            f"tap() callback must be callable or None, got {type(callback).__name__}"
        )
    result = callback(value)
    if isinstance(result, Awaitable):
        if inspect.iscoroutine(result):
            result.close()
        raise TypeError("tap() callback returned an awaitable; use atap() for async callbacks.")
    return value


async def _run_atap[T](value: T, callback: Callable[[T], Any]) -> T:
    result = callback(value)
    if isinstance(result, Awaitable):
        await result
    return value


@overload
def atap[T](value: T, callback: None = None) -> _ATapProxy[T]: ...


@overload
def atap[T](value: T, callback: Callable[[T], Any]) -> Coroutine[Any, Any, T]: ...


def atap[T](
    value: T,
    callback: Callable[[T], Any] | None = None,
) -> _ATapProxy[T] | Coroutine[Any, Any, T]:
    """
    Async variant of ``tap()`` supporting async callbacks and ``await atap(obj).method()``.
    """
    if callback is None:
        return _ATapProxy(value)
    if not callable(callback):
        raise TypeError(
            f"atap() callback must be callable or None, got {type(callback).__name__}"
        )
    return _run_atap(value, callback)


__all__ = [
    "atap",
    "blank",
    "filled",
    "literal",
    "tap",
]
