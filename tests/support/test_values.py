from __future__ import annotations

import warnings
from collections.abc import Coroutine, Generator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from swiftpy import (
    atap,
    blank,
    filled,
    helpers,
    isset,
    literal,
    support,
    tap,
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
    for name in ("atap", "blank", "filled", "literal", "tap"):
        fn = getattr(values_module, name)
        assert getattr(support, name) is fn
        assert getattr(helpers, name) is fn
        assert getattr(helper_module, name) is fn
    assert atap is values_module.atap
    assert blank is values_module.blank
    assert filled is values_module.filled
    assert literal is values_module.literal
    assert tap is values_module.tap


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
