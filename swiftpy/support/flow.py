"""
Flow-control, retry, and task-scoped memoization helpers for SwiftPY.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import math
import weakref
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final, overload

from swiftpy.core.context import Context

_MAX_RETRY_ATTEMPTS: Final[int] = 1_000
_MAX_ONCE_ENTRIES: Final[int] = 10_000
_ONCE_CONTEXT_KEY: Final[str] = "__swiftpy_once__"
_MISSING: Final[object] = object()


def _validate_exception_spec(
    exception: Exception | type[Exception] | str,
    args: tuple[object, ...],
) -> None:
    if isinstance(exception, Exception):
        if args:
            raise TypeError(
                "Cannot pass constructor *args when exception is already an Exception instance."
            )
        return
    if isinstance(exception, str):
        if args:
            raise TypeError(
                "Cannot pass constructor *args when exception is a message string."
            )
        return
    if isinstance(exception, type) and issubclass(exception, Exception):
        return
    raise TypeError(
        "exception must be an Exception instance, Exception subclass, or str, "
        f"got {type(exception).__name__}"
    )


def _build_exception(
    exception: Exception | type[Exception] | str,
    args: tuple[object, ...],
) -> Exception:
    if isinstance(exception, Exception):
        return exception
    if isinstance(exception, str):
        return RuntimeError(exception)
    return exception(*args)


def throw_if[T](
    condition: T,
    exception: Exception | type[Exception] | str = RuntimeError,
    *args: object,
) -> T:
    """Throw ``exception`` if ``condition`` is truthy; otherwise return ``condition``."""
    _validate_exception_spec(exception, args)
    if condition:
        raise _build_exception(exception, args)
    return condition


def throw_unless[T](
    condition: T | None,
    exception: Exception | type[Exception] | str = RuntimeError,
    *args: object,
) -> T:
    """Throw ``exception`` unless ``condition`` is truthy; otherwise return ``condition``."""
    _validate_exception_spec(exception, args)
    if not condition:
        raise _build_exception(exception, args)
    return condition


def _validate_sleep_seconds(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be int or float seconds, got {type(value).__name__}")
    sec = float(value)
    if not math.isfinite(sec) or sec < 0:
        raise ValueError(f"{label} must be finite and >= 0, got {value!r}")
    return sec


def _callback_accepts_attempt(callback: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(callback)
    except (ValueError, TypeError):
        return False
    required_positional = 0
    has_var_positional = False
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            if param.default is inspect.Parameter.empty:
                required_positional += 1
        elif param.kind is inspect.Parameter.VAR_POSITIONAL:
            has_var_positional = True
    return required_positional == 1 or (
        required_positional == 0 and has_var_positional
    )


@overload
async def retry[R](
    times: int | Sequence[float],
    callback: Callable[[], Awaitable[R]],
    sleep: float | Callable[[int, Exception], float] = 0,
    when: Callable[[Exception], bool] | None = None,
) -> R: ...


@overload
async def retry[R](
    times: int | Sequence[float],
    callback: Callable[[int], Awaitable[R]],
    sleep: float | Callable[[int, Exception], float] = 0,
    when: Callable[[Exception], bool] | None = None,
) -> R: ...


@overload
async def retry[R](
    times: int | Sequence[float],
    callback: Callable[[], R],
    sleep: float | Callable[[int, Exception], float] = 0,
    when: Callable[[Exception], bool] | None = None,
) -> R: ...


@overload
async def retry[R](
    times: int | Sequence[float],
    callback: Callable[[int], R],
    sleep: float | Callable[[int, Exception], float] = 0,
    when: Callable[[Exception], bool] | None = None,
) -> R: ...


async def retry[R](
    times: int | Sequence[float],
    callback: Callable[[], R | Awaitable[R]] | Callable[[int], R | Awaitable[R]],
    sleep: float | Callable[[int, Exception], float] = 0,
    when: Callable[[Exception], bool] | None = None,
) -> R:
    """
    Execute ``callback`` up to ``times`` attempts (or according to a sleep schedule)
    with non-blocking ``asyncio.sleep`` backoff in seconds.
    """
    if isinstance(times, bool):
        raise TypeError("retry() times must be an int or Sequence[float], not bool")

    sleep_schedule: list[float] | None = None
    if isinstance(times, int):
        if times < 1 or times > _MAX_RETRY_ATTEMPTS:
            raise ValueError(
                f"retry() times must be between 1 and {_MAX_RETRY_ATTEMPTS}, got {times}"
            )
        max_attempts = times
    elif isinstance(times, Sequence) and not isinstance(
        times, (str, bytes, bytearray, memoryview)
    ):
        if len(times) >= _MAX_RETRY_ATTEMPTS:
            raise ValueError(
                f"retry() sleep schedule exceeds maximum of {_MAX_RETRY_ATTEMPTS} attempts."
            )
        sleep_schedule = [
            _validate_sleep_seconds(item, label="retry() sleep schedule item")
            for item in times
        ]
        max_attempts = len(sleep_schedule) + 1
    else:
        raise TypeError(
            f"retry() times must be an int or Sequence[float], got {type(times).__name__}"
        )

    if not callable(callback):
        raise TypeError(f"retry() callback must be callable, got {type(callback).__name__}")

    if when is not None:
        if not callable(when):
            raise TypeError(
                f"retry() when predicate must be callable or None, got {type(when).__name__}"
            )
        raw_when = inspect.unwrap(when)
        if inspect.iscoroutinefunction(when) or inspect.iscoroutinefunction(raw_when):
            raise TypeError(
                "retry() when predicate must be synchronous; async predicates are not supported."
            )

    sleep_fn: Callable[[int, Exception], float] | None = None
    fixed_sleep = 0.0
    if callable(sleep):
        raw_sleep = inspect.unwrap(sleep)
        if inspect.iscoroutinefunction(sleep) or inspect.iscoroutinefunction(raw_sleep):
            raise TypeError(
                "retry() sleep callback must be synchronous; async callbacks are not supported."
            )
        sleep_fn = sleep
    else:
        fixed_sleep = _validate_sleep_seconds(sleep, label="retry() sleep")

    if sleep_schedule is not None and (sleep_fn is not None or fixed_sleep != 0.0):
        raise ValueError(
            "retry() cannot combine a sleep schedule in times with a non-zero or callable sleep argument."
        )

    pass_attempt = _callback_accepts_attempt(callback)
    invoker: Callable[..., R | Awaitable[R]] = callback

    for attempt in range(1, max_attempts + 1):
        try:
            result = invoker(attempt) if pass_attempt else invoker()
            if isinstance(result, Awaitable):
                return await result
            return result
        except Exception as exc:
            if attempt >= max_attempts:
                raise
            if when is not None:
                should_retry = when(exc)
                if isinstance(should_retry, Awaitable):
                    if inspect.iscoroutine(should_retry):
                        should_retry.close()
                    raise TypeError(
                        "retry() when predicate returned an awaitable; async predicates are not supported."
                    ) from None
                if not should_retry:
                    raise
            if sleep_schedule is not None:
                delay = sleep_schedule[attempt - 1]
            elif sleep_fn is not None:
                raw_delay = sleep_fn(attempt, exc)
                if isinstance(raw_delay, Awaitable):
                    if inspect.iscoroutine(raw_delay):
                        raw_delay.close()
                    raise TypeError(
                        "retry() sleep callback returned an awaitable; async callbacks are not supported."
                    ) from None
                delay = _validate_sleep_seconds(
                    raw_delay,
                    label="retry() sleep callback return value",
                )
            else:
                delay = fixed_sleep
            if delay > 0:
                await asyncio.sleep(delay)

    raise AssertionError("unreachable")  # pragma: no cover


def _current_task_or_none() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _get_once_cache() -> dict[tuple[Callable[..., Any], int | None], tuple[object, Any]]:
    cur_task = _current_task_or_none()
    entry = Context.get(_ONCE_CONTEXT_KEY)
    if (
        isinstance(entry, tuple)
        and len(entry) == 2
        and entry[0] is cur_task
        and isinstance(entry[1], dict)
    ):
        existing: dict[tuple[Callable[..., Any], int | None], tuple[object, Any]] = entry[1]
        return existing

    fresh: dict[tuple[Callable[..., Any], int | None], tuple[object, Any]] = {}
    Context.set(_ONCE_CONTEXT_KEY, (cur_task, fresh))
    return fresh


def once[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """
    Decorator caching the return value of a synchronous zero-argument function
    or ``self``-only method per task/request in SwiftPY's ``Context``.
    """
    if not callable(func) or isinstance(func, type):
        raise TypeError(f"@once requires a function or method, got {type(func).__name__}")

    raw_func = inspect.unwrap(func)
    if (
        inspect.iscoroutinefunction(func)
        or inspect.iscoroutinefunction(raw_func)
        or inspect.isasyncgenfunction(func)
        or inspect.isasyncgenfunction(raw_func)
        or inspect.isgeneratorfunction(func)
        or inspect.isgeneratorfunction(raw_func)
    ):
        raise TypeError(
            "@once only supports synchronous zero-argument functions or self-only methods; async functions are not supported."
        )

    try:
        sig = inspect.signature(func)
    except (ValueError, TypeError) as exc:
        raise TypeError(f"@once could not inspect signature of {func!r}") from exc

    params = list(sig.parameters.values())
    if len(params) == 0:
        expected_arity = 0
    elif (
        len(params) == 1
        and params[0].name in {"self", "cls"}
        and params[0].kind
        in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        and params[0].default is inspect.Parameter.empty
    ):
        expected_arity = 1
    else:
        raise TypeError(
            "@once only supports zero-argument functions or methods taking only 'self' or 'cls'."
        )

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        if kwargs or len(args) != expected_arity:
            raise TypeError(
                f"{func.__name__}() takes {expected_arity} positional argument(s) "
                f"and no keyword arguments under @once."
            )

        self_ref: object = args[0] if expected_arity == 1 else None
        cache_key: tuple[Callable[..., Any], int | None] = (
            func,
            id(self_ref) if expected_arity == 1 else None,
        )
        cache = _get_once_cache()
        cached_entry = cache.get(cache_key, _MISSING)
        if cached_entry is not _MISSING and isinstance(cached_entry, tuple):
            stored_owner, stored_value = cached_entry
            owner_matches = (
                expected_arity == 0
                or (
                    isinstance(stored_owner, weakref.ref)
                    and stored_owner() is self_ref
                )
                or (
                    not isinstance(stored_owner, weakref.ref)
                    and stored_owner is self_ref
                )
            )
            if owner_matches:
                cached_value: R = stored_value
                return cached_value

        result = func(*args, **kwargs)
        if isinstance(result, Awaitable):
            if inspect.iscoroutine(result):
                result.close()
            raise TypeError("@once cannot cache awaitable or coroutine results.")

        if cache_key not in cache and len(cache) >= _MAX_ONCE_ENTRIES:
            cache.pop(next(iter(cache)))

        owner_holder: object = None
        if expected_arity == 1:
            try:
                def _evict(dead_ref: weakref.ref[Any]) -> None:
                    existing = cache.get(cache_key)
                    if existing is not None and existing[0] is dead_ref:
                        cache.pop(cache_key, None)

                owner_holder = weakref.ref(self_ref, _evict)
            except TypeError:
                owner_holder = self_ref

        cache[cache_key] = (owner_holder, result)
        return result

    return wrapper


__all__ = [
    "once",
    "retry",
    "throw_if",
    "throw_unless",
]
