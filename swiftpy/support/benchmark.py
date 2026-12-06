"""
Execution-time benchmarking helpers for SwiftPY.
"""

from __future__ import annotations

import inspect
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Final, NoReturn, overload

from swiftpy.support.debug import dd as _debug_dd

_MAX_BENCHMARK_ITERATIONS: Final[int] = 1_000_000


def _validate_iterations(iterations: object) -> int:
    if isinstance(iterations, bool) or not isinstance(iterations, int):
        raise TypeError(
            f"Benchmark iterations must be an int, got {type(iterations).__name__}"
        )
    if iterations < 1 or iterations > _MAX_BENCHMARK_ITERATIONS:
        raise ValueError(
            f"Benchmark iterations must be between 1 and {_MAX_BENCHMARK_ITERATIONS}, got {iterations}"
        )
    return iterations


def _validate_benchmark_mapping[K](
    items: Mapping[K, Callable[[], Any]],
) -> list[tuple[K, Callable[[], Any]]]:
    if not items:
        raise ValueError("Benchmark mapping cannot be empty.")
    validated: list[tuple[K, Callable[[], Any]]] = []
    for key, fn in items.items():
        if not callable(fn):
            raise TypeError(
                f"Benchmark entry '{key!r}' must be callable, got {type(fn).__name__}"
            )
        validated.append((key, fn))
    return validated


def _validate_benchmark_sequence(
    items: Sequence[Callable[[], Any]],
) -> list[Callable[[], Any]]:
    if not items:
        raise ValueError("Benchmark sequence cannot be empty.")
    validated: list[Callable[[], Any]] = []
    for idx, fn in enumerate(items):
        if not callable(fn):
            raise TypeError(
                f"Benchmark entry at index {idx} must be callable, got {type(fn).__name__}"
            )
        validated.append(fn)
    return validated


def _reject_awaitable(result: Any) -> None:
    if isinstance(result, Awaitable):
        if inspect.iscoroutine(result):
            result.close()
        raise TypeError(
            "Benchmark sync methods cannot execute awaitable callbacks; "
            "use measure_async(), value_async(), or dd_async()."
        )


def _measure_sync_callable(callback: Callable[[], Any], iterations: int) -> float:
    total_ns = 0
    for _ in range(iterations):
        start = time.perf_counter_ns()
        result = callback()
        total_ns += time.perf_counter_ns() - start
        _reject_awaitable(result)
    return (total_ns / iterations) / 1_000_000.0


async def _measure_async_callable(callback: Callable[[], Any], iterations: int) -> float:
    total_ns = 0
    for _ in range(iterations):
        start = time.perf_counter_ns()
        res = callback()
        if isinstance(res, Awaitable):
            await res
        total_ns += time.perf_counter_ns() - start
    return (total_ns / iterations) / 1_000_000.0


def _format_benchmark_result(
    measured: float | dict[Any, float] | list[float],
) -> str | dict[Any, str] | list[str]:
    if isinstance(measured, dict):
        return {k: f"{ms:.3f} ms" for k, ms in measured.items()}
    if isinstance(measured, list):
        return [f"{ms:.3f} ms" for ms in measured]
    return f"{measured:.3f} ms"


def _measure_sync_dispatch(
    benchmarkables: (
        Callable[[], Any]
        | Mapping[Any, Callable[[], Any]]
        | Sequence[Callable[[], Any]]
    ),
    iterations: int,
    *,
    method_name: str,
) -> float | dict[Any, float] | list[float]:
    count = _validate_iterations(iterations)
    if callable(benchmarkables):
        return _measure_sync_callable(benchmarkables, count)
    if isinstance(benchmarkables, Mapping):
        pairs = _validate_benchmark_mapping(benchmarkables)
        return {k: _measure_sync_callable(fn, count) for k, fn in pairs}
    if isinstance(benchmarkables, Sequence) and not isinstance(
        benchmarkables, (str, bytes, bytearray, memoryview)
    ):
        funcs = _validate_benchmark_sequence(benchmarkables)
        return [_measure_sync_callable(fn, count) for fn in funcs]
    raise TypeError(
        f"Benchmark.{method_name}() expects a callable, Mapping, or Sequence of callables, "
        f"got {type(benchmarkables).__name__}"
    )


async def _measure_async_dispatch(
    benchmarkables: (
        Callable[[], Any]
        | Mapping[Any, Callable[[], Any]]
        | Sequence[Callable[[], Any]]
    ),
    iterations: int,
    *,
    method_name: str,
) -> float | dict[Any, float] | list[float]:
    count = _validate_iterations(iterations)
    if callable(benchmarkables):
        return await _measure_async_callable(benchmarkables, count)
    if isinstance(benchmarkables, Mapping):
        pairs = _validate_benchmark_mapping(benchmarkables)
        return {k: await _measure_async_callable(fn, count) for k, fn in pairs}
    if isinstance(benchmarkables, Sequence) and not isinstance(
        benchmarkables, (str, bytes, bytearray, memoryview)
    ):
        funcs = _validate_benchmark_sequence(benchmarkables)
        return [await _measure_async_callable(fn, count) for fn in funcs]
    raise TypeError(
        f"Benchmark.{method_name}() expects a callable, Mapping, or Sequence of callables, "
        f"got {type(benchmarkables).__name__}"
    )


class Benchmark:
    """
    Measure average per-iteration execution duration in milliseconds (never total elapsed time
    across iterations) for single callables, named scenario mappings, or sequences of callables.
    """

    @overload
    @classmethod
    def measure(
        cls,
        benchmarkables: Callable[[], Any],
        iterations: int = 1,
    ) -> float: ...

    @overload
    @classmethod
    def measure[K](
        cls,
        benchmarkables: Mapping[K, Callable[[], Any]],
        iterations: int = 1,
    ) -> dict[K, float]: ...

    @overload
    @classmethod
    def measure(
        cls,
        benchmarkables: Sequence[Callable[[], Any]],
        iterations: int = 1,
    ) -> list[float]: ...

    @classmethod
    def measure(
        cls,
        benchmarkables: (
            Callable[[], Any]
            | Mapping[Any, Callable[[], Any]]
            | Sequence[Callable[[], Any]]
        ),
        iterations: int = 1,
    ) -> float | dict[Any, float] | list[float]:
        """Measure synchronous callback(s) over ``iterations`` runs and return average milliseconds."""
        return _measure_sync_dispatch(benchmarkables, iterations, method_name="measure")

    @overload
    @classmethod
    async def measure_async(
        cls,
        benchmarkables: Callable[[], Any],
        iterations: int = 1,
    ) -> float: ...

    @overload
    @classmethod
    async def measure_async[K](
        cls,
        benchmarkables: Mapping[K, Callable[[], Any]],
        iterations: int = 1,
    ) -> dict[K, float]: ...

    @overload
    @classmethod
    async def measure_async(
        cls,
        benchmarkables: Sequence[Callable[[], Any]],
        iterations: int = 1,
    ) -> list[float]: ...

    @classmethod
    async def measure_async(
        cls,
        benchmarkables: (
            Callable[[], Any]
            | Mapping[Any, Callable[[], Any]]
            | Sequence[Callable[[], Any]]
        ),
        iterations: int = 1,
    ) -> float | dict[Any, float] | list[float]:
        """Measure sync or async callback(s) over ``iterations`` runs and return average milliseconds."""
        return await _measure_async_dispatch(
            benchmarkables, iterations, method_name="measure_async"
        )

    @classmethod
    def value[R](cls, callback: Callable[[], R]) -> tuple[R, float]:
        """Execute a synchronous callback once and return ``(result, duration_ms)``."""
        if not callable(callback):
            raise TypeError(
                f"Benchmark.value() callback must be callable, got {type(callback).__name__}"
            )
        start = time.perf_counter_ns()
        result: R = callback()
        elapsed_ms = (time.perf_counter_ns() - start) / 1_000_000.0
        _reject_awaitable(result)
        return result, elapsed_ms

    @overload
    @classmethod
    async def value_async[R](
        cls, callback: Callable[[], Awaitable[R]]
    ) -> tuple[R, float]: ...

    @overload
    @classmethod
    async def value_async[R](cls, callback: Callable[[], R]) -> tuple[R, float]: ...

    @classmethod
    async def value_async[R](
        cls,
        callback: Callable[[], Awaitable[R]] | Callable[[], R],
    ) -> tuple[R, float]:
        """Execute a sync or async callback once and return ``(result, duration_ms)``."""
        if not callable(callback):
            raise TypeError(
                f"Benchmark.value_async() callback must be callable, got {type(callback).__name__}"
            )
        start = time.perf_counter_ns()
        raw = callback()
        result: R = await raw if isinstance(raw, Awaitable) else raw
        elapsed_ms = (time.perf_counter_ns() - start) / 1_000_000.0
        return result, elapsed_ms

    @classmethod
    def dd(
        cls,
        benchmarkables: (
            Callable[[], Any]
            | Mapping[Any, Callable[[], Any]]
            | Sequence[Callable[[], Any]]
        ),
        iterations: int = 1,
    ) -> NoReturn:
        """Measure synchronous callback(s), dump formatted millisecond durations, and halt via ``DumpAndDie``."""
        measured = _measure_sync_dispatch(benchmarkables, iterations, method_name="dd")
        _debug_dd(_format_benchmark_result(measured))

    @classmethod
    async def dd_async(
        cls,
        benchmarkables: (
            Callable[[], Any]
            | Mapping[Any, Callable[[], Any]]
            | Sequence[Callable[[], Any]]
        ),
        iterations: int = 1,
    ) -> NoReturn:
        """Measure sync/async callback(s), dump formatted millisecond durations, and halt via ``DumpAndDie``."""
        measured = await _measure_async_dispatch(
            benchmarkables, iterations, method_name="dd_async"
        )
        _debug_dd(_format_benchmark_result(measured))


__all__ = ["Benchmark"]
