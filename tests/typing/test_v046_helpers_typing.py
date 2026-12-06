from __future__ import annotations

from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn, assert_type

import pytest

from swiftpy import (
    Application,
    Benchmark,
    DeferredCallback,
    Response,
    Sleep,
    SleepFake,
    Timebox,
    Uri,
    Validator,
    View,
    ViewEngine,
    ViewError,
    ViewNotFoundError,
    atransform,
    defer,
    deferred_scope,
    transform,
    validator,
    view,
)


def _double(value: int) -> int:
    return value * 2


async def _adouble(value: int) -> int:
    return value * 2


def _bench_dd_sync() -> NoReturn:
    Benchmark.dd(lambda: 1)


async def _bench_dd_async() -> NoReturn:
    await Benchmark.dd_async(_adouble_zero)


async def _adouble_zero() -> int:
    return 2


async def _verify_v046_helpers_static_types() -> None:
    """Static type-checker contract for v0.4.6 miscellaneous helpers and classes."""
    _maybe_int: int | None = None
    assert_type(transform(5, _double), int | None)
    assert_type(transform(_maybe_int, lambda v: str(v), "blank"), str)
    assert_type(transform(5, lambda _v: None, "blank"), str | None)
    assert_type(transform(None, _double, "blank"), int | str)
    assert_type(transform(5, _double, lambda: "fallback"), int | str)
    assert_type(transform(None, _double, int), int | type[int])

    assert_type(await atransform(5, _adouble), int | None)
    assert_type(await atransform(_maybe_int, lambda v: str(v), "blank"), str)
    assert_type(await atransform(None, _double, "fallback"), int | str)
    assert_type(await atransform(5, _adouble, lambda: "fallback"), int | str)

    val_inst = assert_type(
        validator({"name": "Ada"}, {"name": "required"}, {"name.required": "Required."}),
        Validator,
    )
    _ = val_inst

    v_obj = assert_type(view("auth.login", {"title": "Hi"}), View)
    assert_type(v_obj.with_data("sub", "ok").with_status(201).with_headers({"X-A": "1"}), View)
    assert_type(v_obj.with_data({"k": 1}, extra=2), View)
    assert_type(await v_obj.render(), str)
    assert_type(await v_obj.to_response(), Response)
    eng = ViewEngine("views")
    assert_type(await eng.exists("auth.login"), bool)
    assert_type(await eng.render("auth.login"), str)

    assert_type(Benchmark.measure(lambda: 1, iterations=5), float)
    assert_type(
        Benchmark.measure({"a": lambda: 1, "b": lambda: 2}),
        dict[str, float],
    )
    assert_type(Benchmark.measure([lambda: 1]), list[float])
    assert_type(Benchmark.value(lambda: "res"), tuple[str, float])

    assert_type(await Benchmark.measure_async(_adouble_zero, iterations=3), float)
    assert_type(
        await Benchmark.measure_async({"a": _adouble_zero}),
        dict[str, float],
    )
    assert_type(await Benchmark.measure_async([_adouble_zero]), list[float])
    assert_type(await Benchmark.value_async(_adouble_zero), tuple[int, float])
    assert_type(await Benchmark.value_async(lambda: 7), tuple[int, float])

    async with deferred_scope():
        cb_handle = assert_type(defer(lambda: None, name="m").always(), DeferredCallback)
        assert_type(cb_handle.is_always, bool)

    s_void = assert_type(Sleep.for_(1).second().and_(10).milliseconds(), Sleep[None])
    assert_type(s_void.duration, timedelta)
    assert_type(await s_void, None)
    assert_type(await Sleep.for_(1).second().then(lambda: 1 + 1), int)
    assert_type(await Sleep.for_(1).second().then(_adouble_zero), int)
    assert_type(await Sleep.for_(1).second().while_(lambda: False), None)
    assert_type(await Sleep.until(datetime.now(tz=UTC)), None)
    assert_type(await Sleep.sleep(0), None)
    assert_type(await Sleep.usleep(0), None)

    with Sleep.fake() as fake:
        assert_type(fake, SleepFake)
        assert_type(fake.sequences, list[timedelta])

    tb = Timebox()
    assert_type(await tb.call(lambda _b: "ok", microseconds=0), str)
    assert_type(await tb.call(_adouble_zero, microseconds=0), int)
    assert_type(tb.return_early().dont_return_early(), Timebox)

    u = assert_type(Uri("https://example.com:8443/users/1?page=1#top"), Uri)
    assert_type(Uri.of(u), Uri)
    assert_type(u.origin(), str | None)
    assert_type(u.scheme(), str | None)
    assert_type(u.authority(), str | None)
    assert_type(u.host(), str | None)
    assert_type(u.port(), int | None)
    assert_type(u.path(), str)
    assert_type(u.path_segments(), list[str])
    assert_type(u.query(), str)
    assert_type(u.query_params(), dict[str, Any])
    assert_type(u.fragment(), str | None)
    assert_type(
        u.with_query({"sort": "name"})
        .with_query_if_missing({"page": 1})
        .replace_query({"page": 2})
        .push_onto_query("filter", ["active", "pending"])
        .without_query(["page"]),
        Uri,
    )

    if False:
        _bench_dd_sync()
        await _bench_dd_async()
        _unused_awaitable: Awaitable[int] = _adouble_zero()
        _ = (_unused_awaitable, ViewError, ViewNotFoundError, Application)


@pytest.mark.asyncio
async def test_v046_helpers_typing_runtime_smoke(tmp_path: Path) -> None:
    (tmp_path / "home.html").write_text("<p>{{ msg }}</p>", encoding="utf-8")
    assert transform(5, _double) == 10
    assert await atransform(5, _adouble) == 10

    v_res = await validator({"name": "Ada"}, {"name": "required"}).validate()
    assert v_res.passes()

    eng = ViewEngine(tmp_path)
    assert await view("home", {"msg": "hi"}, engine=eng).render() == "<p>hi</p>"

    val, elapsed = Benchmark.value(lambda: 42)
    assert val == 42 and elapsed >= 0.0

    ran: list[str] = []
    async with deferred_scope():
        defer(lambda: ran.append("ok"))
    assert ran == ["ok"]

    with Sleep.fake() as fake:
        assert await Sleep.for_(1).second().then(lambda: "slept") == "slept"
        fake.assert_slept_times(1)

    def _early_ok(box: Timebox) -> str:
        box.return_early()
        return "fast"

    tb = Timebox()
    assert await tb.call(_early_ok, microseconds=0) == "fast"
    assert await Timebox().call(_early_ok, microseconds=100) == "fast"
    uri = Uri("https://example.com/users").push_onto_query("filter", ["a", "b"])
    assert uri.query() == "filter=a&filter=b"
