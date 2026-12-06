from __future__ import annotations

import io
import warnings
from collections.abc import Generator
from typing import Any

import pytest

from swiftpy import Application, Benchmark, DumpAndDie, helpers, support
from swiftpy.helpers import helper as helper_module
from swiftpy.support import benchmark as benchmark_module
from swiftpy.testing.http_client import TestClient


def test_benchmark_exports_identity() -> None:
    assert Benchmark is benchmark_module.Benchmark
    assert support.Benchmark is Benchmark
    assert helpers.Benchmark is Benchmark
    assert helper_module.Benchmark is Benchmark


def test_benchmark_sync_measure_and_value(monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter([1_000_000, 3_500_000, 4_000_000, 6_000_000, 6_000_000, 8_000_000])
    monkeypatch.setattr("swiftpy.support.benchmark.time.perf_counter_ns", lambda: next(ticks))

    calls = 0

    def single() -> int:
        nonlocal calls
        calls += 1
        return 42

    ms = Benchmark.measure(single)
    assert calls == 1
    assert ms == pytest.approx(2.5)

    avg_ms = Benchmark.measure(single, iterations=2)
    assert calls == 3
    assert avg_ms == pytest.approx(2.0)

    # Mapping and Sequence scenarios
    ticks2 = iter([0, 1_500_000, 1_500_000, 5_500_000, 5_500_000, 7_500_000])
    monkeypatch.setattr("swiftpy.support.benchmark.time.perf_counter_ns", lambda: next(ticks2))

    scenarios = Benchmark.measure(
        {"Scenario 1": lambda: 1, "Scenario 2": lambda: 2}
    )
    assert scenarios["Scenario 1"] == pytest.approx(1.5)
    assert scenarios["Scenario 2"] == pytest.approx(4.0)

    seq_res = Benchmark.measure([lambda: 1])
    assert len(seq_res) == 1
    assert seq_res[0] == pytest.approx(2.0)

    # Benchmark.value returns (return_value, duration_ms)
    ticks3 = iter([10_000_000, 14_250_000])
    monkeypatch.setattr("swiftpy.support.benchmark.time.perf_counter_ns", lambda: next(ticks3))
    val, val_ms = Benchmark.value(lambda: "count-ok")
    assert val == "count-ok"
    assert val_ms == pytest.approx(4.25)


@pytest.mark.asyncio
async def test_benchmark_async_measure_value_and_dd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticks = iter([0, 2_000_000, 2_000_000, 6_000_000, 6_000_000, 9_000_000])
    monkeypatch.setattr("swiftpy.support.benchmark.time.perf_counter_ns", lambda: next(ticks))

    async def async_count() -> int:
        return 7

    res_map = await Benchmark.measure_async(
        {"Async": async_count, "Sync": lambda: 1},
    )
    assert res_map["Async"] == pytest.approx(2.0)
    assert res_map["Sync"] == pytest.approx(4.0)

    val, val_ms = await Benchmark.value_async(async_count)
    assert val == 7
    assert val_ms == pytest.approx(3.0)


def test_benchmark_dd_formats_and_integrates_with_dump_and_die(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buf = io.StringIO()
    monkeypatch.setattr("swiftpy.support.debug.sys.stderr", buf)
    ticks = iter([0, 500_000, 500_000, 20_500_000])
    monkeypatch.setattr("swiftpy.support.benchmark.time.perf_counter_ns", lambda: next(ticks))

    with pytest.raises(DumpAndDie):
        Benchmark.dd({"Scenario 1": lambda: 1, "Scenario 2": lambda: 2})

    output = buf.getvalue()
    assert "'Scenario 1': '0.500 ms'" in output
    assert "'Scenario 2': '20.000 ms'" in output


@pytest.mark.asyncio
async def test_benchmark_dd_async_never_leaks_to_http_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buf = io.StringIO()
    monkeypatch.setattr("swiftpy.support.debug.sys.stderr", buf)

    app = Application(auto_discover_providers=False, debug=True)

    @app.get("/bench-dd")
    async def bench_dd() -> dict[str, str]:
        await Benchmark.dd_async(lambda: "secret-probe")

    client = TestClient(app)
    resp = await client.get("/bench-dd")
    resp.assert_server_error()
    assert "secret-probe" not in resp.text
    assert "ms" in buf.getvalue()


@pytest.mark.asyncio
async def test_benchmark_validation_and_awaitable_rejection() -> None:
    bad_iters: tuple[Any, ...] = (0, -1, True, 1_000_001)
    for bad_iter in bad_iters:
        with pytest.raises((TypeError, ValueError)):
            Benchmark.measure(lambda: 1, iterations=bad_iter)

    empty_map: dict[str, Any] = {}
    empty_seq: list[Any] = []
    with pytest.raises(ValueError, match="empty"):
        Benchmark.measure(empty_map)
    with pytest.raises(ValueError, match="empty"):
        Benchmark.measure(empty_seq)

    bad_entry: Any = {"ok": "not-callable"}
    with pytest.raises(TypeError, match="callable"):
        Benchmark.measure(bad_entry)
    bad_obj: Any = "not-callable"
    with pytest.raises(TypeError):
        Benchmark.measure(bad_obj)
    with pytest.raises(TypeError):
        Benchmark.value(bad_obj)
    with pytest.raises(TypeError):
        await Benchmark.value_async(bad_obj)

    async def async_fn() -> int:
        return 1

    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        with pytest.raises(TypeError, match="measure_async"):
            Benchmark.measure(async_fn)
        with pytest.raises(TypeError, match="value_async"):
            Benchmark.value(async_fn)
    assert not [w for w in recorded if issubclass(w.category, RuntimeWarning)]


class _IndirectAwaitable:
    def __await__(self) -> Generator[None, None, int]:
        if False:
            yield None
        return 1


@pytest.mark.asyncio
async def test_benchmark_multi_iteration_exceptions_production_and_indirect_awaitable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Multi-iteration sync and async scenario averaging
    ticks_sync = iter(
        [
            0, 1_000_000, 1_000_000, 5_000_000,  # Scenario A: (1 + 4) / 2 = 2.5 ms
            5_000_000, 15_000_000, 15_000_000, 25_000_000,  # Scenario B: (10 + 10) / 2 = 10.0 ms
        ]
    )
    monkeypatch.setattr("swiftpy.support.benchmark.time.perf_counter_ns", lambda: next(ticks_sync))
    sync_multi = Benchmark.measure(
        {"Scenario A": lambda: 1, "Scenario B": lambda: 2},
        iterations=2,
    )
    assert sync_multi["Scenario A"] == pytest.approx(2.5)
    assert sync_multi["Scenario B"] == pytest.approx(10.0)

    ticks_async = iter(
        [
            0, 2_000_000, 2_000_000, 8_000_000,  # async single: (2 + 6) / 2 = 4.0 ms
            0, 1_000_000, 1_000_000, 3_000_000,  # Scenario A async: (1 + 2) / 2 = 1.5 ms
            3_000_000, 9_000_000, 9_000_000, 15_000_000,  # Scenario B async: (6 + 6) / 2 = 6.0 ms
        ]
    )
    monkeypatch.setattr("swiftpy.support.benchmark.time.perf_counter_ns", lambda: next(ticks_async))

    async def _async_work() -> int:
        return 10

    assert await Benchmark.measure_async(_async_work, iterations=2) == pytest.approx(4.0)
    async_multi = await Benchmark.measure_async(
        {"Scenario A": _async_work, "Scenario B": lambda: 2},
        iterations=2,
    )
    assert async_multi["Scenario A"] == pytest.approx(1.5)
    assert async_multi["Scenario B"] == pytest.approx(6.0)
    monkeypatch.undo()

    # measure_async validates empty mapping/sequence, bad iterations, and non-callable entries
    empty_map: dict[str, Any] = {}
    empty_seq: list[Any] = []
    with pytest.raises(ValueError, match="empty"):
        await Benchmark.measure_async(empty_map)
    with pytest.raises(ValueError, match="empty"):
        await Benchmark.measure_async(empty_seq)
    for bad_iter in (0, -2, True, 1_000_001):
        bad_i: Any = bad_iter
        with pytest.raises((TypeError, ValueError)):
            await Benchmark.measure_async(lambda: 1, iterations=bad_i)
    bad_entry: Any = ["not-callable"]
    with pytest.raises(TypeError, match="callable"):
        await Benchmark.measure_async(bad_entry)

    # Failing callbacks in measure(), value(), and value_async() propagate immediately
    calls = 0

    def _flaky() -> int:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ValueError("sync measure boom")
        return calls

    with pytest.raises(ValueError, match="sync measure boom"):
        Benchmark.measure(_flaky, iterations=5)
    assert calls == 2

    def _fail_sync() -> int:
        raise RuntimeError("sync value boom")

    async def _fail_async() -> int:
        raise LookupError("async value boom")

    with pytest.raises(RuntimeError, match="sync value boom"):
        Benchmark.value(_fail_sync)
    with pytest.raises(LookupError, match="async value boom"):
        await Benchmark.value_async(_fail_async)
    with pytest.raises(RuntimeError, match="sync value boom"):
        await Benchmark.value_async(_fail_sync)

    # Indirectly returned coroutine or custom Awaitable rejected cleanly without warnings
    async def _inner_coro() -> int:
        return 1

    with warnings.catch_warnings(record=True) as recorded2:
        warnings.simplefilter("always")
        with pytest.raises(TypeError, match="measure_async"):
            Benchmark.measure(lambda: _inner_coro())
        with pytest.raises(TypeError, match="value_async"):
            Benchmark.value(lambda: _inner_coro())
        with pytest.raises(TypeError, match="measure_async"):
            Benchmark.measure(lambda: _IndirectAwaitable())
        with pytest.raises(TypeError, match="value_async"):
            Benchmark.value(lambda: _IndirectAwaitable())
    assert not [w for w in recorded2 if issubclass(w.category, RuntimeWarning)]

    # Production mode silencing (app.env='production', app.debug=False): Benchmark.dd/dd_async stay silent
    prod_buf = io.StringIO()
    monkeypatch.setattr("swiftpy.support.debug.sys.stderr", prod_buf)
    prod_app = Application(
        auto_discover_providers=False,
        config={"app": {"env": "production", "debug": False}},
    )

    @prod_app.get("/prod-dd")
    async def _prod_dd() -> dict[str, str]:
        await Benchmark.dd_async(lambda: "hidden-timing")

    prod_client = TestClient(prod_app)
    prod_resp = await prod_client.get("/prod-dd")
    prod_resp.assert_server_error()
    assert "hidden-timing" not in prod_resp.text
    assert prod_buf.getvalue() == ""
