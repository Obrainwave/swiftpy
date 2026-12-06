from __future__ import annotations

import warnings
from collections.abc import Coroutine, Generator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from swiftpy import (
    atap,
    atransform,
    blank,
    filled,
    helpers,
    isset,
    literal,
    support,
    tap,
    transform,
)
from swiftpy.database.orm.collection import ModelCollection
from swiftpy.database.orm.model import Model
from swiftpy.helpers import helper as helper_module
from swiftpy.support import values as values_module


class _FakeModel:
    def __init__(self, name: str) -> None:
        self.name = name
        self.saved = False

    def update(self, **fields: Any) -> int:
        for k, v in fields.items():
            setattr(self, k, v)
        return 1

    def count_label(self) -> int:
        return len(self.name)

    def explode(self) -> None:
        raise ValueError("sync method boom")

    async def save(self) -> int:
        self.saved = True
        return 1

    async def touch(self) -> None:
        self.saved = True

    async def explode_async(self) -> None:
        raise RuntimeError("async method boom")


class _SampleItemModel(Model):
    __table__ = "blank_test_items"
    __guarded__: ClassVar[list[str]] = []
    id: int
    name: str


class _SizedBox:
    def __init__(self, size: int) -> None:
        self._size = size

    def __len__(self) -> int:
        return self._size


class _FalsyBoolWithoutLen:
    def __bool__(self) -> bool:
        return False


class _BrokenLen:
    def __len__(self) -> int:
        raise RuntimeError("broken len")


class _CustomAwaitable:
    def __await__(self) -> Generator[None, None, int]:
        if False:
            yield None
        return 7


class _AwaitableMethodHolder:
    def custom_async(self) -> _CustomAwaitable:
        return _CustomAwaitable()


def test_values_helper_exports_identity() -> None:
    for name in ("atap", "atransform", "blank", "filled", "literal", "tap", "transform"):
        fn = getattr(values_module, name)
        assert getattr(support, name) is fn
        assert getattr(helpers, name) is fn
        assert getattr(helper_module, name) is fn
    assert atap is values_module.atap
    assert atransform is values_module.atransform
    assert blank is values_module.blank
    assert filled is values_module.filled
    assert literal is values_module.literal
    assert tap is values_module.tap
    assert transform is values_module.transform


def test_blank_and_filled_matrix() -> None:
    blank_cases: tuple[Any, ...] = (
        "",
        "   ",
        "\t\n",
        None,
        [],
        {},
        set(),
        (),
        b"",
        bytearray(),
        ModelCollection(),
        _SizedBox(0),
    )
    for item in blank_cases:
        assert blank(item) is True
        assert filled(item) is False

    filled_cases: tuple[Any, ...] = (
        0,
        0.0,
        Decimal(0),
        True,
        False,
        "0",
        "SwiftPY",
        [0],
        {"a": None},
        (None,),
        b"\x00",
        object(),
        iter(()),  # iterators/generators are not Sized and must not be consumed
        _SizedBox(3),
        _FalsyBoolWithoutLen(),
        ModelCollection([_SampleItemModel(id=1, name="item")]),
    )
    for item in filled_cases:
        assert blank(item) is False
        assert filled(item) is True

    with pytest.raises(RuntimeError, match="broken len"):
        blank(_BrokenLen())

    def _gen() -> Any:
        yield 1

    gen = _gen()
    assert blank(gen) is False
    assert list(gen) == [1]


def test_literal_creates_namespace_compatible_with_isset() -> None:
    empty_ns = literal()
    assert isinstance(empty_ns, SimpleNamespace)
    assert empty_ns == SimpleNamespace()

    empty_list: list[int] = []
    empty_dict: dict[str, Any] = {}
    obj = literal(
        name="Joe",
        languages=["Python", "SQL"],
        none=None,
        zero=0,
        false=False,
        empty_list=empty_list,
        empty_dict=empty_dict,
        items=[1, 2],
        keys=["a"],
        update="safe-attr",
        nested={"meta": {"tags": ["x"]}},
    )
    assert isinstance(obj, SimpleNamespace)
    assert obj.name == "Joe"
    assert obj.languages == ["Python", "SQL"]
    assert obj.none is None
    assert obj.zero == 0
    assert obj.false is False
    assert obj.empty_list == []
    assert obj.empty_dict == {}
    assert obj.items == [1, 2]
    assert obj.keys == ["a"]
    assert obj.update == "safe-attr"
    assert obj.nested["meta"]["tags"] == ["x"]
    assert isset(obj, "name", "languages", "nested.meta.tags") is True
    assert isset(obj, "none") is False
    assert isset(obj, "missing") is False


def test_tap_sync_and_proxy_behavior() -> None:
    model = _FakeModel("Initial")
    # Callback return value is ignored; original object is returned
    def sync_cb(m: _FakeModel) -> str:
        m.name = "Updated"
        return "ignored-ret"

    returned = tap(model, sync_cb)
    assert returned is model
    assert model.name == "Updated"

    chained = tap(model).update(name="Chained")
    assert chained is model
    assert model.name == "Chained"

    scalar_chained = tap(model).count_label()
    assert scalar_chained is model

    # Exceptions from callback and proxy method propagate
    with pytest.raises(RuntimeError, match="cb boom"):
        tap(model, lambda _m: (_ for _ in ()).throw(RuntimeError("cb boom")))
    with pytest.raises(ValueError, match="sync method boom"):
        tap(model).explode()

    bad_cb: Any = 123
    with pytest.raises(TypeError):
        tap(model, bad_cb)

    with pytest.raises(TypeError):
        _ = tap(model).name

    async def async_cb(m: _FakeModel) -> None:
        m.saved = True

    awaitable_holder = _AwaitableMethodHolder()
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        with pytest.raises(TypeError, match="atap"):
            tap(model, async_cb)
        with pytest.raises(TypeError, match="atap"):
            tap(model).save()
        with pytest.raises(TypeError, match="atap"):
            tap(awaitable_holder).custom_async()
    assert not [w for w in recorded if issubclass(w.category, RuntimeWarning)]


@pytest.mark.asyncio
async def test_atap_async_callback_and_proxy_behavior() -> None:
    model = _FakeModel("Initial")

    async def async_cb(m: _FakeModel) -> int:
        m.name = "AsyncCb"
        return 99

    res1 = await atap(model, async_cb)
    assert res1 is model
    assert model.name == "AsyncCb"

    def atap_sync_cb(m: _FakeModel) -> str:
        m.name = "SyncCb"
        return "ignored"

    res2 = await atap(model, atap_sync_cb)
    assert res2 is model
    assert model.name == "SyncCb"

    res3 = await atap(model).save()
    assert res3 is model
    assert model.saved

    res4 = await atap(model).update(name="ProxySync")
    assert res4 is model
    assert model.name == "ProxySync"

    model.saved = False
    res5 = await atap(model).touch()
    assert res5 is model
    assert model.saved

    async def failing_async_cb(_m: _FakeModel) -> Coroutine[Any, Any, None] | None:
        raise LookupError("async cb boom")

    with pytest.raises(LookupError, match="async cb boom"):
        await atap(model, failing_async_cb)
    with pytest.raises(RuntimeError, match="async method boom"):
        await atap(model).explode_async()

    bad_cb: Any = 123
    with pytest.raises(TypeError):
        atap(model, bad_cb)

    with pytest.raises(TypeError):
        _ = atap(model).name


def test_transform_sync_behavior_and_defaults() -> None:
    def double(v: int) -> int:
        return v * 2

    assert transform(5, double) == 10
    assert transform(0, double) == 0
    assert transform(False, lambda v: int(v) + 1) == 1
    assert transform("swift", lambda s: s.upper()) == "SWIFT"

    # Blank values skip callback and return default (or None)
    calls = 0

    def tracked(v: Any) -> Any:
        nonlocal calls
        calls += 1
        return v

    blank_cases: tuple[Any, ...] = (None, "", "   ", [], {}, set(), (), b"")
    for blank_val in blank_cases:
        assert transform(blank_val, tracked) is None
        assert transform(blank_val, tracked, "The value is blank") == "The value is blank"
    assert calls == 0

    # Callable default: 0-arg and 1-arg both work; type objects are returned uncalled
    assert transform(None, double, lambda: "computed-zero") == "computed-zero"
    assert transform("   ", lambda s: len(s), lambda raw: f"blank:{len(raw or '')}") == "blank:3"
    assert transform(None, double, int) is int

    # Non-callable callback rejected even when value is blank
    bad_cb: Any = "not-callable"
    with pytest.raises(TypeError, match="callable"):
        transform(None, bad_cb)

    # Sync transform rejects awaitables without leaving unawaited coroutine warnings
    async def async_cb(v: int) -> int:
        return v * 2

    async def async_default() -> str:
        return "async-default"

    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        with pytest.raises(TypeError, match="atransform"):
            transform(5, async_cb)
        with pytest.raises(TypeError, match="atransform"):
            transform(None, double, async_default)
    assert not [w for w in recorded if issubclass(w.category, RuntimeWarning)]


@pytest.mark.asyncio
async def test_atransform_async_and_sync_callbacks() -> None:
    async def async_double(v: int) -> int:
        return v * 2

    async def async_default_zero() -> str:
        return "async-zero"

    async def async_default_one(raw: str | None) -> str:
        return f"async:{raw!r}"

    assert await atransform(5, async_double) == 10
    assert await atransform(5, lambda v: v + 1) == 6
    assert await atransform(None, async_double) is None
    assert await atransform(None, async_double, "fallback") == "fallback"
    assert await atransform(None, async_double, lambda: "sync-default") == "sync-default"
    assert await atransform(None, async_double, async_default_zero) == "async-zero"
    assert await atransform("", lambda s: len(s), async_default_one) == "async:''"
    assert await atransform(None, async_double, str) is str

    bad_cb: Any = 42
    with pytest.raises(TypeError, match="callable"):
        await atransform(5, bad_cb)

    # Callback returning None for non-blank input returns None (not default),
    # and callback / default exceptions propagate in both sync & async transform
    for non_blank in (0.0, Decimal(0), [None], b"\x00", _SizedBox(1)):
        assert transform(non_blank, lambda _v: "hit", "fallback") == "hit"
    for extra_blank in ("\t\n", _SizedBox(0)):
        assert transform(extra_blank, lambda _v: "hit", "fallback") == "fallback"

    assert transform(5, lambda _v: None, "fallback") is None

    async def _async_none(_v: int) -> None:
        return None

    assert await atransform(5, _async_none, "fallback") is None

    with pytest.raises(ValueError, match="cb boom"):
        transform(5, lambda _v: (_ for _ in ()).throw(ValueError("cb boom")), "fallback")
    _maybe_int: int | None = None
    with pytest.raises(RuntimeError, match="def boom"):
        transform(_maybe_int, lambda v: v, lambda: (_ for _ in ()).throw(RuntimeError("def boom")))

    async def _async_boom(_v: int) -> int:
        raise LookupError("async cb boom")

    async def _async_def_boom() -> str:
        raise KeyError("async def boom")

    with pytest.raises(LookupError, match="async cb boom"):
        await atransform(5, _async_boom, "fallback")
    with pytest.raises(KeyError, match="async def boom"):
        await atransform(None, _async_boom, _async_def_boom)
