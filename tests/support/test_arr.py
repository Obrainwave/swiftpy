from __future__ import annotations

import math
import random
from collections import UserList, deque
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass
from functools import partial
from types import MappingProxyType, SimpleNamespace
from typing import Any, ClassVar

import pytest

from swiftpy import (
    Arr,
    AuthUser,
    BaseSchema,
    HasOne,
    Model,
    ModelCollection,
    Pivot,
    SchemaField,
    helpers,
    support,
)
from swiftpy.support.arr import Arr as DirectArr
from swiftpy.validation.validator import ValidatedData


class _CustomMapping(Mapping[str, Any]):
    def __init__(self, items: dict[str, Any]) -> None:
        self._items = items

    def __getitem__(self, key: str) -> Any:
        return self._items[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._items)

    def __len__(self) -> int:
        return len(self._items)


@dataclass
class _ItemAddress:
    city: str
    _secret: str = "hidden"


class _Profile(Model):
    __table__ = "arr_profiles"
    __guarded__: ClassVar[list[str]] = []
    id: int
    bio: str


class _User(Model):
    __table__ = "arr_users"
    __guarded__: ClassVar[list[str]] = []
    __prevent_lazy_loading__: ClassVar[bool] = True

    id: int
    name: str
    email: str | None = None
    profile = HasOne(_Profile, foreign_key="user_id")


class _Author(Model):
    __table__ = "arr_authors"
    __guarded__: ClassVar[list[str]] = []
    __prevent_lazy_loading__: ClassVar[bool] = True

    id: int
    name: str


class _UncopyableToken:
    def __deepcopy__(self, memo: dict[int, Any]) -> _UncopyableToken:
        raise RuntimeError("deepcopy must not be called on unrelated branches")


class _UserSchema(BaseSchema):
    extra = "allow"
    full_name: str = SchemaField(..., alias="fullName")
    age: int | None = None


class _AsyncCallableObj:
    async def __call__(self, value: Any) -> bool:
        return bool(value)


def test_exports_and_parity() -> None:
    assert Arr is DirectArr
    assert support.Arr is DirectArr
    assert helpers.Arr is DirectArr
    assert helpers.helper.Arr is DirectArr


def test_dict_and_list_accessors() -> None:
    payload: dict[str, Any] = {
        "name": "Joe",
        "languages": ["PHP", "Ruby"],
        "meta": {"role": "admin"},
        "literal.dict": {"ok": True},
        "literal": {"dict": {"ok": False}},
        "nested": [{"items": [1, 2]}],
        "null_val": None,
        "tuple_val": (1, 2),
        "proxy_val": MappingProxyType({"x": 1}),
    }

    assert Arr.list(payload, "languages") == ["PHP", "Ruby"]
    assert Arr.dict(payload, "meta") == {"role": "admin"}
    assert Arr.dict(payload, "literal.dict") == {"ok": True}
    assert Arr.list(payload, "nested.0.items") == [1, 2]
    assert Arr.dict(payload, None) is payload
    assert Arr.list(["a", "b"], None) == ["a", "b"]

    # Defaults are honored only when key is missing, and still type-checked
    assert Arr.dict(payload, "missing.dict", {"fallback": 1}) == {"fallback": 1}
    assert Arr.list(payload, "missing.list", [10, 20]) == [10, 20]

    with pytest.raises(TypeError, match="dict"):
        Arr.dict(payload, "name")
    with pytest.raises(TypeError, match="list"):
        Arr.list(payload, "name")
    with pytest.raises(TypeError, match="dict"):
        Arr.dict(payload, "languages")
    with pytest.raises(TypeError, match="list"):
        Arr.list(payload, "meta")
    with pytest.raises(TypeError, match="dict"):
        Arr.dict(payload, "missing")
    with pytest.raises(TypeError, match="list"):
        Arr.list(payload, "missing")
    with pytest.raises(TypeError, match="dict"):
        Arr.dict(payload, "null_val", {"fallback": 1})
    with pytest.raises(TypeError, match="list"):
        Arr.list(payload, "tuple_val")
    with pytest.raises(TypeError, match="dict"):
        Arr.dict(payload, "proxy_val")
    bad_default: Any = "bad-default"
    with pytest.raises(TypeError, match="dict"):
        Arr.dict(payload, "missing", bad_default)
    with pytest.raises(TypeError, match="list"):
        Arr.list(payload, "missing", bad_default)
    bad_str_container: Any = "not-a-container"
    bad_int_container: Any = 123
    with pytest.raises(TypeError):
        Arr.dict(bad_str_container, "a")
    with pytest.raises(TypeError):
        Arr.list(bad_int_container, "a")


def test_exists_get_has_has_all_and_has_any() -> None:
    data: dict[str, Any] = {
        "name": "John Doe",
        "age": 17,
        "nullable": None,
        "zero": 0,
        "empty": "",
        "flag": False,
        "user.name": "literal",
        "user": {
            "name": "nested",
            "profile": {"email": "john@example.com", "bio": None},
        },
        "items": [{"code": "X1"}, None],
    }

    # exists: direct key / non-negative index only (no dot-notation)
    assert Arr.exists(data, "name") is True
    assert Arr.exists(data, "nullable") is True
    assert Arr.exists(data, "user.name") is True
    assert Arr.exists(data, "user.profile") is False
    assert Arr.exists(data, "salary") is False
    assert Arr.exists(data, ["unhashable"]) is False

    seq = ["a", None, "c"]
    assert Arr.exists(seq, 0) is True
    assert Arr.exists(seq, 1) is True
    assert Arr.exists(seq, 3) is False
    assert Arr.exists(seq, -1) is False
    assert Arr.exists(seq, True) is False
    bad_seq_str: Any = "abc"
    with pytest.raises(TypeError):
        Arr.exists(bad_seq_str, 0)

    # get: dot notation, literal precedence, None preserved, callable default uninvoked
    assert Arr.get(data, "name") == "John Doe"
    assert Arr.get(data, "user.name") == "literal"
    assert Arr.get(data, "user.profile.email") == "john@example.com"
    assert Arr.get(data, "items.0.code") == "X1"
    assert Arr.get(data, "items.1", "fallback") is None
    assert Arr.get(data, "nullable", "fallback") is None
    assert Arr.get(data, "user.profile.bio", "fallback") is None
    assert Arr.get(data, "missing", 0) == 0
    assert Arr.get(data, None) is data
    assert Arr.get("hello", "0", "def") == "def"
    assert Arr.get(None, "a", "def") == "def"
    assert Arr.get(data, "user..profile", "def") == "def"

    def _sentinel_fn() -> str:
        raise AssertionError("default callable must never be called")

    assert Arr.get(data, "missing", _sentinel_fn) is _sentinel_fn

    # has / has_all / has_any
    assert Arr.has(data, "user.profile.email") is True
    assert Arr.has(data, "user.profile.bio") is True
    assert Arr.has(data, ["name", "user.profile.email"]) is True
    assert Arr.has(data, ["name", "user.profile.missing"]) is False
    assert Arr.has(data, []) is False
    assert Arr.has({}, "name") is False
    assert Arr.has("text", "0") is False
    assert Arr.has(seq, [0, "1"]) is True
    assert Arr.has(seq, [0, 5]) is False

    assert Arr.has_all(data, ["name", "age"]) is True
    assert Arr.has_all(data, ["name", "IDE"]) is False
    assert Arr.has_any(data, "user.profile.email") is True
    assert Arr.has_any(data, ["missing", "user.profile.bio"]) is True
    assert Arr.has_any(data, ["missing", "user.profile.missing"]) is False
    assert Arr.has_any(data, []) is False
    assert Arr.has_any({}, ["name"]) is False


def test_set_forget_pull_and_push_mutations() -> None:
    # set
    products: dict[str, Any] = {"products": {"desk": {"price": 100}}}
    ret = Arr.set(products, "products.desk.price", 200)
    assert ret is products
    assert products == {"products": {"desk": {"price": 200}}}

    Arr.set(products, "office.room.chair.stock", 5)
    assert products["office"]["room"]["chair"]["stock"] == 5

    # Replaces non-container intermediate when setting deeper key
    Arr.set(products, "products.desk.price.amount", 250)
    assert products["products"]["desk"]["price"] == {"amount": 250}

    # Nested list traversal in set
    nested_list_dict: dict[str, Any] = {"items": [{"price": 10}, {"price": 20}]}
    Arr.set(nested_list_dict, "items.1.price", 99)
    assert nested_list_dict["items"][1]["price"] == 99

    top_list: list[Any] = [{"name": "a"}, {"name": "b"}]
    assert Arr.set(top_list, 1, {"name": "c"}) is top_list
    assert top_list[1] == {"name": "c"}

    with pytest.raises(ValueError, match="empty path segment"):
        Arr.set(products, "a..b", 1)
    with pytest.raises(ValueError, match="empty path segment"):
        Arr.set(products, ".a", 1)
    with pytest.raises(ValueError, match="empty path segment"):
        Arr.set(products, "a.", 1)
    with pytest.raises(TypeError):
        Arr.set(products, None, 1)
    bad_mapping: Any = MappingProxyType({"a": 1})
    with pytest.raises(TypeError):
        Arr.set(bad_mapping, "a", 2)
    with pytest.raises(IndexError):
        Arr.set(nested_list_dict, "items.9.price", 1)

    # forget
    forgetting: dict[str, Any] = {
        "products": {"desk": {"price": 100}},
        "a.b": "literal",
        "a": {"b": "nested", "c": "keep"},
        "list": ["x", "y", "z", "w"],
    }
    assert Arr.forget(forgetting, "products.desk") is forgetting
    assert forgetting["products"] == {}
    Arr.forget(forgetting, "a.b")
    assert "a.b" not in forgetting
    assert forgetting["a"] == {"b": "nested", "c": "keep"}
    # Descending list index deletion must not shift later sibling indices
    Arr.forget(forgetting, ["list.0", "list.2", "list.0"])
    assert forgetting["list"] == ["y", "w"]

    plain_list = ["zero", "one", "two", "three"]
    Arr.forget(plain_list, [0, 2])
    assert plain_list == ["one", "three"]

    # pull
    pull_data: dict[str, Any] = {
        "name": "Desk",
        "price": 100,
        "meta": {"sku": "D-1", "null_field": None},
        "tags": ["wood", "oak"],
    }
    assert Arr.pull(pull_data, "name") == "Desk"
    assert pull_data["price"] == 100
    assert "name" not in pull_data
    assert Arr.pull(pull_data, "meta.sku") == "D-1"
    assert pull_data["meta"] == {"null_field": None}
    assert Arr.pull(pull_data, "meta.null_field", "fallback") is None
    assert "null_field" not in pull_data["meta"]
    assert Arr.pull(pull_data, "missing.path", "default") == "default"
    assert Arr.pull(pull_data, "tags.0") == "wood"
    assert pull_data["tags"] == ["oak"]

    # push
    pushed: dict[str, Any] = {}
    assert Arr.push(pushed, "office.furniture", "Desk") is pushed
    assert pushed == {"office": {"furniture": ["Desk"]}}
    Arr.push(pushed, "office.furniture", "Chair", "Lamp")
    assert pushed == {"office": {"furniture": ["Desk", "Chair", "Lamp"]}}
    Arr.push(pushed, "office.empty_bucket")
    assert pushed["office"]["empty_bucket"] == []

    list_root: list[str] = ["a"]
    Arr.push(list_root, None, "b", "c")
    assert list_root == ["a", "b", "c"]

    Arr.set(pushed, "office.scalar", 42)
    with pytest.raises(TypeError, match="expected list"):
        Arr.push(pushed, "office.scalar", "x")
    with pytest.raises(TypeError, match="Cannot traverse"):
        Arr.push(pushed, "office.scalar.deep", "x")
    with pytest.raises(ValueError, match="empty path segment"):
        Arr.push(pushed, "office..furniture", "x")


def test_collapse_cross_join_divide_flatten_wrap() -> None:
    # collapse
    assert Arr.collapse([[1, 2, 3], [4, 5, 6], [7, 8, 9]]) == [
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
    ]
    mc_user = _User(id=1, name="A")
    assert Arr.collapse(ModelCollection([mc_user]) for _ in range(1)) == [mc_user]
    assert Arr.collapse([x, x + 1] for x in (1, 3)) == [1, 2, 3, 4]
    assert Arr.collapse([{"a": 1}, {"b": 2, "a": 3}]) == {"a": 3, "b": 2}
    assert Arr.collapse({"g1": [1, 2], "g2": (3, 4)}) == [1, 2, 3, 4]
    assert Arr.collapse({"g1": {"a": 1}, "g2": {"b": 2}}) == {"a": 1, "b": 2}
    assert Arr.collapse(["skip-str", None, 42, [10, 20]]) == [10, 20]
    assert Arr.collapse([]) == []
    assert Arr.collapse({}) == {}
    with pytest.raises(TypeError, match="cannot mix"):
        Arr.collapse([[1, 2], {"a": 1}])

    # cross_join
    assert Arr.cross_join([1, 2], ["a", "b"]) == [
        [1, "a"],
        [1, "b"],
        [2, "a"],
        [2, "b"],
    ]
    assert Arr.cross_join([1, 2], ["a", "b"], ["I", "II"]) == [
        [1, "a", "I"],
        [1, "a", "II"],
        [1, "b", "I"],
        [1, "b", "II"],
        [2, "a", "I"],
        [2, "a", "II"],
        [2, "b", "I"],
        [2, "b", "II"],
    ]
    assert Arr.cross_join({"a": 1, "b": 2}, {"x": 10, "y": 20}) == [
        {"a": 1, "x": 10},
        {"a": 1, "y": 20},
        {"b": 2, "x": 10},
        {"b": 2, "y": 20},
    ]
    # Overlapping dict keys: later mapping overwrites earlier key per combination
    assert Arr.cross_join({"a": 1, "b": 2}, {"a": 99}) == [{"a": 99}, {"b": 2, "a": 99}]
    assert Arr.cross_join() == [[]]
    assert Arr.cross_join([1, 2], []) == []
    assert Arr.cross_join({"a": 1}, {}) == []
    with pytest.raises(TypeError, match="cannot mix"):
        Arr.cross_join([1, 2], {"a": 1})
    bad_cj_str: Any = "ab"
    with pytest.raises(TypeError):
        Arr.cross_join(bad_cj_str, ["x"])

    # divide
    keys, vals = Arr.divide({"name": "Desk", "price": 100})
    assert keys == ["name", "price"]
    assert vals == ["Desk", 100]
    assert Arr.divide({}) == ([], [])
    bad_divide_input: Any = ["a", "b"]
    with pytest.raises(TypeError):
        Arr.divide(bad_divide_input)

    # flatten
    assert Arr.flatten({"name": "Joe", "languages": ["PHP", "Ruby"]}) == [
        "Joe",
        "PHP",
        "Ruby",
    ]
    nested = [[1, 2], [3, [4, 5]]]
    assert Arr.flatten(nested, depth=0) == [[1, 2], [3, [4, 5]]]
    assert Arr.flatten(nested, depth=1) == [1, 2, 3, [4, 5]]
    assert Arr.flatten(nested, depth=2) == [1, 2, 3, 4, 5]
    assert Arr.flatten(nested, depth=math.inf) == [1, 2, 3, 4, 5]
    assert Arr.flatten(["abc", b"xy"]) == ["abc", b"xy"]

    shared = [7, 8]
    assert Arr.flatten([shared, shared]) == [7, 8, 7, 8]

    cyclic_list: list[Any] = [1]
    cyclic_list.append(cyclic_list)
    with pytest.raises(ValueError, match="Circular reference"):
        Arr.flatten(cyclic_list)

    cyclic_dict: dict[str, Any] = {"a": 1}
    cyclic_dict["self"] = cyclic_dict
    with pytest.raises(ValueError, match="Circular reference"):
        Arr.flatten(cyclic_dict)

    with pytest.raises(ValueError):
        Arr.flatten([1], depth=-1)
    with pytest.raises(TypeError):
        Arr.flatten([1], depth=True)

    # wrap
    orig_list = [1, 2]
    assert Arr.wrap("SwiftPY") == ["SwiftPY"]
    assert Arr.wrap(None) == []
    assert Arr.wrap(orig_list) is orig_list
    assert Arr.wrap({"a": 1}) == [{"a": 1}]
    assert Arr.wrap((1, 2)) == [(1, 2)]


def test_only_except_except_values_where_not_null_pluck_select() -> None:
    # only
    record = {"name": "Desk", "price": 100, "orders": 10}
    assert Arr.only(record, ["name", "price"]) == {"name": "Desk", "price": 100}
    assert Arr.only(record, "name") == {"name": "Desk"}
    mixed_keys: list[Any] = [0, 2, 99, -1, True]
    assert Arr.only(["a", "b", "c"], mixed_keys) == ["a", "c"]

    # except_ (pure / copy-on-write)
    assert Arr.except_(record, ["price"]) == {"name": "Desk", "orders": 10}
    assert record == {"name": "Desk", "price": 100, "orders": 10}
    assert Arr.except_(record, "price") == {"name": "Desk", "orders": 10}

    deep_nested: dict[str, Any] = {
        "user": {"name": "Ada", "secret": "xyz"},
        "items": ["a", "b", "c", "d"],
        "untouched": _UncopyableToken(),
    }
    trimmed = Arr.except_(deep_nested, ["user.secret", "items.0", "items.2"])
    assert trimmed["user"] == {"name": "Ada"}
    assert trimmed["items"] == ["b", "d"]
    assert trimmed["untouched"] is deep_nested["untouched"]
    # Original nested containers must be untouched
    assert deep_nested["user"] == {"name": "Ada", "secret": "xyz"}
    assert deep_nested["items"] == ["a", "b", "c", "d"]

    # except_values
    assert Arr.except_values(["foo", "bar", "baz", "qux"], ["foo", "baz"]) == [
        "bar",
        "qux",
    ]
    assert Arr.except_values(["foo", "bar", "baz"], "foo") == ["bar", "baz"]
    assert Arr.except_values({"a": 1, "b": 2, "c": 1}, [1]) == {"b": 2}
    assert Arr.except_values([{"a": 1}, {"b": 2}], {"a": 1}) == [{"b": 2}]
    assert Arr.except_values([0, False, 1, True], [1], strict=True) == [0, False, True]
    assert Arr.except_values([0, False, 1, True], [1], strict=False) == [0, False]

    # where_not_null
    assert Arr.where_not_null([0, None, False, "", [], {}]) == [0, False, "", [], {}]
    assert Arr.where_not_null({"a": 0, "b": None, "c": False, "d": ""}) == {
        "a": 0,
        "c": False,
        "d": "",
    }

    # pluck
    devs = [
        {"developer": {"id": 1, "name": "Taylor"}},
        {"developer": {"id": 2, "name": "Abigail"}},
    ]
    assert Arr.pluck(devs, "developer.name") == ["Taylor", "Abigail"]
    assert Arr.pluck(devs, "developer.name", "developer.id") == {
        1: "Taylor",
        2: "Abigail",
    }
    # Literal dotted key & explicit path sequence & wildcard
    dotted_rows = [{"a.b": "literal", "a": {"b": "nested"}}]
    assert Arr.pluck(dotted_rows, "a.b") == ["literal"]
    assert Arr.pluck(dotted_rows, ["a", "b"]) == ["nested"]
    assert Arr.pluck([{"tags": [{"name": "py"}, {"name": "sql"}]}], "tags.*.name") == [
        ["py", "sql"]
    ]

    # select
    products = [
        {"id": 1, "name": "Desk", "price": 200},
        {"id": 2, "name": "Table"},
        {"id": 3, "name": "Chair", "price": 300},
    ]
    assert Arr.select(products, ["name", "price"]) == [
        {"name": "Desk", "price": 200},
        {"name": "Table"},
        {"name": "Chair", "price": 300},
    ]
    assert Arr.select({"p1": products[0], "p2": products[1]}, "name") == {
        "p1": {"name": "Desk"},
        "p2": {"name": "Table"},
    }


def test_pluck_and_select_with_swiftpy_models_schemas_and_objects() -> None:
    u1 = _User(id=1, name="Alice", email="alice@example.com")
    u2 = _User(id=2, name="Bob", email=None)
    u1._loaded_relations["profile"] = _Profile(id=10, bio="Backend")
    u1._extra_attributes["posts_count"] = 4
    u1._pivots["membership"] = Pivot({"role": "owner"})
    users = ModelCollection([u1, u2])

    assert Arr.pluck(users, "name") == ["Alice", "Bob"]
    assert Arr.pluck(users, "name", "id") == {1: "Alice", 2: "Bob"}
    assert Arr.pluck(users, "profile.bio") == ["Backend", None]
    assert Arr.pluck(users, "posts_count") == [4, None]
    assert Arr.pluck(users, "membership.role") == ["owner", None]
    assert Arr.select(users, ["id", "name"]) == [
        {"id": 1, "name": "Alice"},
        {"id": 2, "name": "Bob"},
    ]

    with pytest.raises(ValueError, match="private or dunder"):
        Arr.pluck(users, "_original")
    with pytest.raises(ValueError, match="private or dunder"):
        Arr.select(users, ["_exists"])

    schema_obj = _UserSchema.validate(
        {"fullName": "Ada Lovelace", "age": 36, "role": "admin"}
    )
    validated_obj = ValidatedData({"id": 7, "meta": ValidatedData({"tier": "pro"})})
    dc_obj = SimpleNamespace(addr=_ItemAddress(city="Lagos"))

    assert Arr.pluck([schema_obj], "fullName") == ["Ada Lovelace"]
    assert Arr.pluck([schema_obj], "role") == ["admin"]
    assert Arr.pluck([validated_obj], "meta.tier") == ["pro"]
    assert Arr.pluck([dc_obj], "addr.city") == ["Lagos"]
    with pytest.raises(ValueError, match="private or dunder"):
        Arr.pluck([dc_obj], "addr._secret")


async def test_predicates_mapping_sorting_slicing_sampling_and_query() -> None:
    # every & some (including short-circuiting)
    calls = 0

    def _track_positive(v: int) -> bool:
        nonlocal calls
        calls += 1
        return v > 0

    empty_ints: list[int] = []
    assert Arr.every([1, 2, 3], lambda i: i > 0) is True
    assert Arr.every([1, -1, 3], _track_positive) is False
    assert calls == 2  # short-circuited before 3rd item
    assert Arr.every(empty_ints, lambda x: False) is True
    assert (
        Arr.every({"a": 2, "b": 4}, lambda v, k: v % 2 == 0 and k in {"a", "b"}) is True
    )

    calls = 0
    assert Arr.some([1, 2, 3], _track_positive) is True
    assert calls == 1  # short-circuited on 1st item
    assert Arr.some([1, 2, 3], lambda i: i > 5) is False
    assert Arr.some(empty_ints, lambda x: True) is False

    # first & last (including true forward index on last)
    assert Arr.first([0, "", False, 1]) == 0
    assert Arr.first([None, 1], default="fallback") is None
    assert Arr.last([1, False, 0, ""]) == ""
    assert Arr.last((x for x in [1, None]), lambda v, k: v is None, "fallback") is None
    assert Arr.first([100, 200, 300], lambda v, k: v >= 150) == 200
    assert Arr.first([100, 200, 300]) == 100
    assert Arr.first(empty_ints, lambda v: v > 0, "fallback") == "fallback"
    assert Arr.first(empty_ints, default="fallback") == "fallback"
    assert Arr.first({"a": 1, "b": 2}, lambda v, k: k == "b") == 2

    seen_indices: list[int] = []

    def _collect_idx(v: int, idx: int) -> bool:
        seen_indices.append(idx)
        return v >= 150

    assert Arr.last([100, 200, 300, 110], _collect_idx) == 300
    assert seen_indices == [3, 2]  # true forward index passed!
    assert Arr.last([100, 200, 300, 110]) == 110
    assert Arr.last([], default="none") == "none"
    assert (
        Arr.last(_CustomMapping({"x": 10, "y": 25, "z": 5}), lambda v, k: v >= 10) == 25
    )
    assert Arr.last((x for x in [1, 20, 3]), lambda v, k: v >= 10 and k == 1) == 20

    # map (including builtins with optional 2nd parameter -> Decision D6!)
    assert Arr.map({"first": "james", "last": "kirk"}, lambda v, k: v.capitalize()) == {
        "first": "James",
        "last": "Kirk",
    }
    assert Arr.map(["1", "2", "3"], int) == [1, 2, 3]
    assert Arr.map([" a ", " b "], str.strip) == ["a", "b"]
    assert Arr.map([1.234, 2.345], round) == [1, 2]
    assert Arr.map([10, 20], lambda v, idx: v + idx) == [10, 21]

    # map_spread
    def _add_pair(even: int, odd: int) -> int:
        return even + odd

    def _mul_xy(x: int, y: int) -> int:
        return x * y

    def _identity_item(x: Any) -> Any:
        return x

    pairs = [[0, 1], [2, 3], [4, 5], [6, 7], [8, 9]]
    assert Arr.map_spread(pairs, _add_pair) == [1, 5, 9, 13, 17]
    assert Arr.map_spread([(1, 2), (3, 4)], lambda a, b: a + b) == [3, 7]
    assert Arr.map_spread({"p1": {"x": 2, "y": 3}}, _mul_xy) == {"p1": 6}
    bad_spread_items: Any = ["not-spreadable"]
    with pytest.raises(TypeError, match="sequence or mapping"):
        Arr.map_spread(bad_spread_items, _identity_item)

    # reject & partition
    assert Arr.reject(
        [100, "200", 300, "400", 500], lambda v, k: isinstance(v, str)
    ) == [
        100,
        300,
        500,
    ]
    assert Arr.reject({"a": 1, "b": 2, "c": 3}, lambda v: v >= 2) == {"a": 1}

    under_three, ge_three = Arr.partition([1, 2, 3, 4, 5, 6], lambda i: i < 3)
    assert under_three == [1, 2]
    assert ge_three == [3, 4, 5, 6]
    even_d, odd_d = Arr.partition({"a": 1, "b": 2, "c": 4}, lambda v, k: v % 2 == 0)
    assert even_d == {"b": 2, "c": 4}
    assert odd_d == {"a": 1}

    # sort & sort_desc (non-mutating, stable)
    furniture = ["Desk", "Table", "Chair"]
    assert Arr.sort(furniture) == ["Chair", "Desk", "Table"]
    assert furniture == ["Desk", "Table", "Chair"]
    assert Arr.sort_desc(furniture) == ["Table", "Desk", "Chair"]

    rows = [
        {"name": "Desk", "n": 1},
        {"name": "Table", "n": 2},
        {"name": "Chair", "n": 1},
    ]
    assert [r["name"] for r in Arr.sort(rows, lambda v: v["name"])] == [
        "Chair",
        "Desk",
        "Table",
    ]
    assert [r["name"] for r in Arr.sort_desc(rows, "name")] == [
        "Table",
        "Desk",
        "Chair",
    ]
    # Stability preserved on ties even in descending sort
    assert [r["name"] for r in Arr.sort_desc(rows, "n")] == ["Table", "Desk", "Chair"]
    assert Arr.sort({"b": 2, "a": 1, "c": 3}) == {"a": 1, "b": 2, "c": 3}
    assert Arr.sort_desc({"b": 2, "a": 1, "c": 3}) == {"c": 3, "b": 2, "a": 1}

    # take (including infinite generator with positive limit!)
    nums = [0, 1, 2, 3, 4, 5]
    assert Arr.take(nums, 3) == [0, 1, 2]
    assert Arr.take(nums, -2) == [4, 5]
    assert Arr.take(nums, 0) == []
    assert Arr.take({"a": 1, "b": 2, "c": 3}, 2) == {"a": 1, "b": 2}
    assert Arr.take({"a": 1, "b": 2, "c": 3}, -2) == {"b": 2, "c": 3}

    def _infinite_counter() -> Iterator[int]:
        n = 0
        while True:
            yield n
            n += 1

    assert Arr.take(_infinite_counter(), 4) == [0, 1, 2, 3]
    bad_limit: Any = True
    with pytest.raises(TypeError):
        Arr.take(nums, bad_limit)

    # random & shuffle (isolated seed, never mutates global random state)
    random.seed(999)
    before_global = random.random()
    random.seed(999)

    sample_src = [1, 2, 3, 4, 5]
    one = Arr.random(sample_src, seed=42)
    assert one in sample_src
    assert Arr.random(sample_src, 1, seed=42) == [Arr.random(sample_src, seed=42)]
    assert Arr.random(sample_src, 2, seed=42) == Arr.random(sample_src, 2, seed=42)
    assert Arr.random(
        {"a": 1, "b": 2, "c": 3}, 2, preserve_keys=True, seed=7
    ) == Arr.random({"a": 1, "b": 2, "c": 3}, 2, preserve_keys=True, seed=7)
    assert Arr.random(sample_src, 0) == []
    assert Arr.random({"a": 1}, 0, preserve_keys=True) == {}

    shuffled = Arr.shuffle(sample_src, seed=42)
    assert sample_src == [1, 2, 3, 4, 5]
    assert sorted(shuffled) == sample_src
    assert Arr.shuffle({"a": 1, "b": 2, "c": 3}, seed=42) == Arr.shuffle(
        {"a": 1, "b": 2, "c": 3}, seed=42
    )

    after_global = random.random()
    assert after_global == before_global

    with pytest.raises(ValueError):
        Arr.random(empty_ints)
    with pytest.raises(ValueError):
        Arr.random([1, 2], 3)
    with pytest.raises(ValueError):
        Arr.random([1, 2], -1)
    bad_rand_num: Any = True
    bad_preserve_flag: Any = True
    with pytest.raises(TypeError):
        Arr.random([1, 2], bad_rand_num)
    with pytest.raises(TypeError):
        Arr.random([1, 2], 1, preserve_keys=bad_preserve_flag)

    # join
    stack = ["Tailwind", "Alpine", "Laravel", "Livewire"]
    assert Arr.join(stack, ", ") == "Tailwind, Alpine, Laravel, Livewire"
    assert Arr.join(stack, ", ", ", and ") == "Tailwind, Alpine, Laravel, and Livewire"
    assert Arr.join(["One"], ", ", ", and ") == "One"
    assert Arr.join([], ", ", ", and ") == ""
    assert Arr.join({"a": 1, "b": 2, "c": 3}, "-", "+") == "1-2+3"

    # query
    assert (
        Arr.query(
            {"name": "Taylor", "order": {"column": "created_at", "direction": "desc"}}
        )
        == "name=Taylor&order%5Bcolumn%5D=created_at&order%5Bdirection%5D=desc"
    )
    assert (
        Arr.query(
            {
                "q": "hello world",
                "flags": [True, False, None, 0, ""],
                "empty": {},
                "skip": None,
            }
        )
        == "q=hello%20world&flags%5B0%5D=1&flags%5B1%5D=0&flags%5B3%5D=0&flags%5B4%5D="
    )
    assert Arr.query({}) == ""
    cyclic_query: dict[str, Any] = {"a": 1}
    cyclic_query["loop"] = cyclic_query
    with pytest.raises(ValueError, match="Circular reference"):
        Arr.query(cyclic_query)

    # Async callbacks rejected everywhere
    async def _async_pred(x: Any) -> bool:
        return bool(x)

    async_partial = partial(_async_pred)
    async_obj = _AsyncCallableObj()
    for bad_cb in (_async_pred, async_partial, async_obj):
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.every([1], bad_cb)
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.some([1], bad_cb)
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.first([1], bad_cb)
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.last([1], bad_cb)
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.map([1], bad_cb)
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.map_spread([[1]], bad_cb)
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.reject([1], bad_cb)
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.partition([1], bad_cb)
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.sort([1], bad_cb)
        with pytest.raises(TypeError, match="async callbacks"):
            Arr.sort_desc([1], bad_cb)


def test_error_paths_and_fallback_branches() -> None:
    # Callback validation errors
    for bad in ("not-callable", 123):
        bad_cb_any: Any = bad
        with pytest.raises(TypeError, match="callable"):
            Arr.every([1], bad_cb_any)

    def _three_arg(a: Any, b: Any, c: Any) -> bool:
        return True

    def _zero_arg() -> bool:
        return True

    bad_three: Any = _three_arg
    bad_zero: Any = _zero_arg
    with pytest.raises(TypeError, match="more than 2"):
        Arr.every([1], bad_three)
    with pytest.raises(TypeError, match="at least 1"):
        Arr.every([1], bad_zero)
    bad_spread_cb: Any = 123
    with pytest.raises(TypeError, match="callable"):
        Arr.map_spread([[1]], bad_spread_cb)

    # Container validation errors on non-iterables & bare strings
    for bad_data in ("abc", b"bytes", 42, None):
        bad_any: Any = bad_data
        with pytest.raises(TypeError):
            Arr.collapse(bad_any)
        with pytest.raises(TypeError):
            Arr.flatten(bad_any)
        with pytest.raises(TypeError):
            Arr.only(bad_any, ["a"])
        with pytest.raises(TypeError):
            Arr.except_(bad_any, ["a"])
        with pytest.raises(TypeError):
            Arr.except_values(bad_any, [1])
        with pytest.raises(TypeError):
            Arr.where_not_null(bad_any)
        with pytest.raises(TypeError):
            Arr.pluck(bad_any, "a")
        with pytest.raises(TypeError):
            Arr.select(bad_any, ["a"])
        with pytest.raises(TypeError):
            Arr.join(bad_any, ",")
        with pytest.raises(TypeError):
            Arr.query(bad_any)

    # Immutable mutation rejection
    for immut in ((1, 2), MappingProxyType({"a": 1}), "abc"):
        immut_any: Any = immut
        with pytest.raises(TypeError):
            Arr.set(immut_any, "a", 1)
        with pytest.raises(TypeError):
            Arr.forget(immut_any, "a")
        with pytest.raises(TypeError):
            Arr.pull(immut_any, "a")
        with pytest.raises(TypeError):
            Arr.push(immut_any, "a", 1)

    # Set / push / forget / pull sequence and nested edge cases
    nested_lists: dict[str, Any] = {"buckets": [["init"], "bad"]}
    Arr.push(nested_lists, "buckets.0", "next")
    assert nested_lists["buckets"][0] == ["init", "next"]
    with pytest.raises(TypeError):
        Arr.push(nested_lists, "buckets.1", "x")
    with pytest.raises(TypeError):
        Arr.push({"a": 1}, None, "x")
    with pytest.raises(TypeError):
        Arr.push([1, 2], True, "x")
    with pytest.raises(IndexError):
        Arr.push([["a"]], 5, "x")
    with pytest.raises(TypeError):
        Arr.push([1, 2], 0, "x")
    with pytest.raises(TypeError):
        Arr.push(nested_lists, "buckets.bad", "x")
    with pytest.raises(IndexError):
        Arr.push(nested_lists, "buckets.9", "x")
    with pytest.raises(TypeError):
        Arr.set([1, 2], "bad", 9)
    with pytest.raises(IndexError):
        Arr.set([1, 2], 9, 9)
    with pytest.raises(TypeError):
        Arr.set([1, 2], True, 9)

    mutable_items: dict[str, Any] = {"items": [{"x": 1}, {"y": 2}], "scalar": 5}
    Arr.forget(
        mutable_items, ["items.0.x", "scalar.missing", "items..0", "missing.path"]
    )
    assert mutable_items["items"][0] == {}

    # Flatten depth validation & edge cases
    bad_str_depth: Any = "1"
    with pytest.raises(ValueError):
        Arr.flatten([1], depth=1.5)
    with pytest.raises(ValueError):
        Arr.flatten([1], depth=-math.inf)
    with pytest.raises(TypeError):
        Arr.flatten([1], depth=bad_str_depth)

    # Pluck edge cases: explicit sequences, nested wildcards, properties & unloaded relations
    class _PropModel(Model):
        __table__ = "arr_prop_models"
        __guarded__: ClassVar[list[str]] = []
        id: int
        first_name: str

        @property
        def display_name(self) -> str:
            return f"User:{self.first_name}"

    pm = _PropModel(id=1, first_name="Ada")
    assert Arr.pluck([pm], "display_name") == ["User:Ada"]
    assert Arr.pluck([pm], "missing_prop") == [None]
    assert Arr.pluck([{"a": {"b": 1}}], 0) == [None]
    assert Arr.pluck([{"groups": [{"tags": [{"k": "v"}]}]}], "groups.*.tags.*.k") == [
        ["v"]
    ]
    with pytest.raises(ValueError):
        Arr.pluck([{"a": 1}], [])
    with pytest.raises(ValueError):
        Arr.pluck([{"a": 1}], "a..b")
    with pytest.raises(TypeError):
        Arr.pluck([{"a": 1}], {"bad": 1})

    # Custom Mapping & generator edge cases for last, take, query, join, sort, random, shuffle
    cm = _CustomMapping({"a": 1, "b": 2})
    assert Arr.last(cm) == 2
    assert Arr.last(_CustomMapping({}), default="empty") == "empty"
    assert Arr.take((x for x in [10, 20, 30, 40]), -2) == [30, 40]
    assert Arr.take({"a": 1}, 0) == {}
    assert Arr.query(["alpha", "beta"]) == "0=alpha&1=beta"
    assert Arr.random([10, 20, 30]) in (10, 20, 30)
    assert Arr.random([10, 20, 30], 2)  # unseeded sample works
    assert sorted(Arr.shuffle([1, 2, 3])) == [1, 2, 3]
    assert Arr.shuffle({"a": 1, "b": 2}) in ({"a": 1, "b": 2}, {"b": 2, "a": 1})

    bad_strict: Any = "yes"
    bad_glue: Any = 1
    bad_sort_cb: Any = 123
    with pytest.raises(TypeError):
        Arr.except_values([1], [1], strict=bad_strict)
    with pytest.raises(TypeError):
        Arr.join(["a"], bad_glue)
    with pytest.raises(TypeError):
        Arr.join(["a"], ",", bad_glue)
    with pytest.raises(TypeError):
        Arr.sort([1], bad_sort_cb)
    with pytest.raises(TypeError):
        Arr.random([1], preserve_keys=bad_strict)


def test_random_sampling_contract() -> None:
    values = [1, 2, 3, 4, 5]
    sampled = Arr.random(values, 3, seed=42)
    assert isinstance(sampled, list)
    assert len(sampled) == 3
    assert len(set(sampled)) == 3
    assert all(value in values for value in sampled)

    # Scalar return when count omitted vs 1-element collection when count=1
    single_val = Arr.random(values, seed=42)
    assert isinstance(single_val, int)
    single_list = Arr.random(values, 1, seed=42)
    assert isinstance(single_list, list)
    assert len(single_list) == 1

    keyed = {"a": 10, "b": 20, "c": 30, "d": 40}
    scalar_from_dict = Arr.random(keyed, seed=42)
    assert isinstance(scalar_from_dict, int)
    assert scalar_from_dict in keyed.values()

    values_from_dict = Arr.random(keyed, 2, seed=42)
    assert isinstance(values_from_dict, list)
    assert len(values_from_dict) == 2
    assert len(set(values_from_dict)) == 2
    assert all(v in keyed.values() for v in values_from_dict)

    preserved = Arr.random(keyed, 2, preserve_keys=True, seed=42)
    assert isinstance(preserved, dict)
    assert len(preserved) == 2
    assert all(key in keyed for key in preserved)
    assert all(keyed[key] == value for key, value in preserved.items())

    preserved_one = Arr.random(keyed, 1, preserve_keys=True, seed=42)
    assert isinstance(preserved_one, dict)
    assert len(preserved_one) == 1


def test_pluck_duplicate_and_none_keys() -> None:
    records = [
        {"id": 1, "name": "Alice"},
        {"id": 1, "name": "Bob"},
        {"id": 2, "name": "Charlie"},
    ]
    assert Arr.pluck(records, "name", "id") == {1: "Bob", 2: "Charlie"}

    # Missing values resolve to None; missing key fields resolve to None key with overwrite
    sparse: list[dict[str, Any]] = [
        {"name": "First"},
        {"id": None, "name": "Second"},
        {"id": 3},
    ]
    assert Arr.pluck(sparse, "name", "id") == {None: "Second", 3: None}
    assert Arr.pluck(sparse, "missing") == [None, None, None]

    # Pluck over mapping-of-mappings input
    mapped_records = {
        "u1": {"id": 10, "profile": {"handle": "ada"}},
        "u2": {"id": 20, "profile": {"handle": "grace"}},
    }
    assert Arr.pluck(mapped_records, "profile.handle", "id") == {
        10: "ada",
        20: "grace",
    }


def test_callback_exceptions_propagate() -> None:
    def broken(value: Any) -> bool:
        raise RuntimeError("Callback failed")

    def broken_spread(a: int, b: int) -> int:
        raise RuntimeError("Callback failed")

    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.every([1, 2], broken)
    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.some([1, 2], broken)
    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.first([1, 2], broken)
    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.last([1, 2], broken)
    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.map([1, 2], broken)
    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.map_spread([(1, 2)], broken_spread)
    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.reject([1, 2], broken)
    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.partition([1, 2], broken)
    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.sort([1, 2], broken)
    with pytest.raises(RuntimeError, match="Callback failed"):
        Arr.sort_desc([1, 2], broken)


def test_nested_mutation_boundaries() -> None:
    # set() with existing empty dict and existing empty list
    empty_dict: dict[str, Any] = {}
    assert Arr.set(empty_dict, "a.b", 1) == {"a": {"b": 1}}

    nested_empty_dict: dict[str, Any] = {"a": {}}
    assert Arr.set(nested_empty_dict, "a.b", 2) == {"a": {"b": 2}}

    empty_list: list[Any] = []
    with pytest.raises(IndexError):
        Arr.set(empty_list, 0, "x")
    with pytest.raises(IndexError):
        Arr.set(empty_list, "0", "x")

    # forget() with missing intermediate path does not mutate container
    forget_src: dict[str, Any] = {"a": 1}
    assert Arr.forget(forget_src, "missing.deep.path") == {"a": 1}

    # pull() with missing path and default=None leaves container untouched
    pull_src: dict[str, Any] = {"a": 1}
    assert Arr.pull(pull_src, "missing.path", None) is None
    assert Arr.pull(pull_src, "missing.path") is None
    assert pull_src == {"a": 1}

    # push() with existing empty list & multiple values on missing nested path
    push_src: dict[str, Any] = {"items": []}
    Arr.push(push_src, "items", "x")
    assert push_src == {"items": ["x"]}
    Arr.push(push_src, "deep.nested.bucket", 1, 2, 3)
    assert push_src["deep"]["nested"]["bucket"] == [1, 2, 3]


def test_map_spread_argument_handling() -> None:
    def _empty_cb() -> str:
        return "empty"

    def _pair_sum(a: int, b: int) -> int:
        return a + b

    def _pair_product(x: int, y: int) -> int:
        return x * y

    empty_seq_list: list[list[int]] = [[], []]
    empty_map_list: list[dict[str, int]] = [{}, {}]
    assert Arr.map_spread(empty_seq_list, _empty_cb) == ["empty", "empty"]
    assert Arr.map_spread(empty_map_list, _empty_cb) == ["empty", "empty"]
    empty_outer_list: list[tuple[int, int]] = []
    empty_outer_dict: dict[str, tuple[int, int]] = {}
    assert Arr.map_spread(empty_outer_list, lambda a, b: a + b) == []
    assert Arr.map_spread(empty_outer_dict, lambda a, b: a + b) == {}

    # Nested tuples & mapping whose values are mappings or tuples
    assert Arr.map_spread([(1, 2), (3, 4)], lambda a, b: a + b) == [3, 7]
    assert Arr.map_spread(
        {"p1": {"x": 2, "y": 3}, "p2": {"x": 4, "y": 5}},
        _pair_product,
    ) == {"p1": 6, "p2": 20}
    assert Arr.map_spread(
        {"p1": (2, 3), "p2": (4, 5)},
        lambda x, y: x * y,
    ) == {"p1": 6, "p2": 20}

    # Incorrect argument counts must strictly raise TypeError (never guessed)
    with pytest.raises(TypeError):
        Arr.map_spread([[1]], _pair_sum)
    with pytest.raises(TypeError):
        Arr.map_spread([[1, 2, 3]], _pair_sum)
    with pytest.raises(TypeError):
        Arr.map_spread([{"x": 1}], _pair_product)
    with pytest.raises(TypeError):
        Arr.map_spread([{"x": 1, "y": 2, "z": 3}], _pair_product)


def test_sorting_edge_cases() -> None:
    empty_list: list[int] = []
    empty_dict: dict[str, int] = {}
    assert Arr.sort(empty_list) == []
    assert Arr.sort_desc(empty_list) == []
    assert Arr.sort(empty_dict) == {}
    assert Arr.sort_desc(empty_dict) == {}

    assert Arr.sort([42]) == [42]
    assert Arr.sort_desc([42]) == [42]
    assert Arr.sort({"only": 42}) == {"only": 42}
    assert Arr.sort_desc({"only": 42}) == {"only": 42}

    # Duplicate keys preserve relative order stably
    dup_items = [{"id": 1, "score": 10}, {"id": 2, "score": 10}, {"id": 3, "score": 5}]
    assert [x["id"] for x in Arr.sort(dup_items, "score")] == [3, 1, 2]
    assert [x["id"] for x in Arr.sort_desc(dup_items, "score")] == [1, 2, 3]

    # Custom mapping input preserves keys sorted by value
    custom_map = _CustomMapping({"b": 2, "a": 1, "c": 3})
    assert list(Arr.sort(custom_map).items()) == [("a", 1), ("b", 2), ("c", 3)]
    assert list(Arr.sort_desc(custom_map).items()) == [("c", 3), ("b", 2), ("a", 1)]

    # None & mixed incomparable values must raise TypeError explicitly
    with pytest.raises(TypeError):
        Arr.sort([None, 1])
    with pytest.raises(TypeError):
        Arr.sort_desc([None, 1])
    with pytest.raises(TypeError):
        Arr.sort([1, "a"])
    with pytest.raises(TypeError):
        Arr.sort({"a": 1, "b": "x"})
    bad_none_rows: list[dict[str, int | None]] = [{"n": None}, {"n": 1}]
    with pytest.raises(TypeError):
        Arr.sort(bad_none_rows, "n")

    # Explicit None-safe sort callback works predictably
    nullable_rows: list[dict[str, int | None]] = [{"n": None}, {"n": 2}, {"n": 1}]
    assert Arr.sort(
        nullable_rows,
        lambda row: (row["n"] is None, row["n"] or 0),
    ) == [{"n": 1}, {"n": 2}, {"n": None}]


class _HiddenAuditUser(Model):
    __table__ = "arr_hidden_audit_users"
    __guarded__: ClassVar[list[str]] = []
    __hidden__: ClassVar[list[str]] = ["password", "remember_token"]
    __prevent_lazy_loading__: ClassVar[bool] = True

    id: int
    name: str
    password: str
    remember_token: str | None = None
    pivot: str = "col_value"


class _CustomUnhashableEqInt:
    def __init__(self, target: int) -> None:
        self.target = target

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, int)
            and not isinstance(other, bool)
            and other == self.target
        )


def test_audit_key_none_and_pull_safety() -> None:
    d = {"a": 1}
    assert Arr.has(d, None) is False
    assert Arr.has_all(d, ["a", None]) is False
    assert Arr.has_any(d, ["missing", None]) is False
    assert Arr.has([1, 2], None) is False

    # Literal None key in a Python dict still resolves cleanly
    d_with_none: dict[Any, Any] = {None: 99, "a": 1}
    assert Arr.has(d_with_none, None) is True
    assert Arr.pull(d_with_none, None) == 99
    assert d_with_none == {"a": 1}
    assert Arr.pull(d_with_none, None, "fallback") == "fallback"
    assert d_with_none == {"a": 1}

    # Tuple keys in pull must NOT be unpacked into unrelated key deletions
    tuple_key_dict: dict[Any, Any] = {(1, 2): "hit", 1: "keep1", 2: "keep2"}
    assert Arr.pull(tuple_key_dict, (1, 2)) == "hit"
    assert tuple_key_dict == {1: "keep1", 2: "keep2"}

    # Pulling an existing key from an immutable nested container must fail loudly
    nested_tuple: dict[str, Any] = {"a": (10, 20)}
    with pytest.raises(TypeError, match="immutable tuple"):
        Arr.pull(nested_tuple, "a.0")
    assert nested_tuple == {"a": (10, 20)}
    assert Arr.pull(nested_tuple, "a.99", "miss") == "miss"

    nested_proxy: dict[str, Any] = {"a": MappingProxyType({"x": 1})}
    with pytest.raises(TypeError, match="immutable mappingproxy"):
        Arr.pull(nested_proxy, "a.x")
    assert Arr.pull(nested_proxy, "a.missing", "miss") == "miss"


def test_audit_except_cow_aliasing_tuples_and_root_lists() -> None:
    # Aliased sub-containers must be isolated per traversal path
    shared = {"x": 1, "y": 2}
    aliased: dict[str, Any] = {"a": shared, "b": shared}
    assert Arr.except_(aliased, ["a.x", "b.y"]) == {"a": {"y": 2}, "b": {"x": 1}}
    assert shared == {"x": 1, "y": 2}

    trimmed_one = Arr.except_(aliased, ["a.x", "b.missing"])
    assert trimmed_one == {"a": {"y": 2}, "b": {"x": 1, "y": 2}}
    assert trimmed_one["b"] is shared

    # Missing leaf under tuple must NOT clone or convert tuple to list
    with_tuple: dict[str, Any] = {"a": {"b": (10, 20)}}
    unchanged = Arr.except_(with_tuple, ["a.b.99"])
    assert unchanged == {"a": {"b": (10, 20)}}
    assert unchanged["a"] is with_tuple["a"]
    assert isinstance(unchanged["a"]["b"], tuple)

    # Removing elements inside nested tuples preserves tuple type and handles deepest-first shifts
    nested_tuples: dict[str, Any] = {"a": ((10, 20), (30, 40))}
    reduced_tuples = Arr.except_(nested_tuples, ["a.0", "a.1.0"])
    assert reduced_tuples == {"a": ((40,),)}
    assert isinstance(reduced_tuples["a"], tuple)
    assert isinstance(reduced_tuples["a"][0], tuple)
    assert nested_tuples == {"a": ((10, 20), (30, 40))}

    # Root sequences support dot-notation paths and digit-string indices non-mutatingly
    list_of_dicts: list[dict[str, int]] = [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
    assert Arr.except_(list_of_dicts, "0.a") == [{"b": 2}, {"a": 3, "b": 4}]
    assert list_of_dicts == [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
    assert Arr.except_(["x", "y", "z"], "1") == ["x", "z"]


def test_audit_set_push_immutable_and_mutable_sequence() -> None:
    # Arr.set must not silently destroy immutable MappingProxyType or tuple intermediates
    d_proxy: dict[str, Any] = {"nested": MappingProxyType({"a": 1, "b": 2})}
    with pytest.raises(TypeError, match="immutable mappingproxy"):
        Arr.set(d_proxy, "nested.a", 99)
    assert dict(d_proxy["nested"]) == {"a": 1, "b": 2}

    d_tuple: dict[str, Any] = {"nested": (10, 20)}
    with pytest.raises(TypeError, match="immutable tuple"):
        Arr.set(d_tuple, "nested.0", 99)
    assert d_tuple["nested"] == (10, 20)

    # Arr.push accepts MutableSequence subclasses such as UserList
    ul_root: UserList[int] = UserList([1, 2])
    assert Arr.push(ul_root, None, 3, 4) is ul_root
    assert list(ul_root) == [1, 2, 3, 4]

    d_ul: dict[str, Any] = {"items": UserList(["a"])}
    Arr.push(d_ul, "items", "b", "c")
    assert list(d_ul["items"]) == ["a", "b", "c"]

    nested_ul: list[Any] = [UserList([10])]
    Arr.push(nested_ul, 0, 20)
    Arr.push(nested_ul, "0", 30)
    assert list(nested_ul[0]) == [10, 20, 30]


def test_audit_security_dos_digits_deep_nesting_and_async_gen() -> None:
    # >4300-digit string indices must not trigger Python's int_max_str_digits ValueError
    huge_digits = "9" * 5000
    assert Arr.get([1, 2], huge_digits, "fallback") == "fallback"
    assert Arr.has([1, 2], huge_digits) is False
    assert Arr.pluck([[1, 2]], huge_digits) == [None]
    arr_copy = [1, 2]
    Arr.forget(arr_copy, huge_digits)
    assert arr_copy == [1, 2]
    with pytest.raises(IndexError):
        Arr.set(arr_copy, huge_digits, 9)
    nested_buckets: list[list[int]] = [[]]
    with pytest.raises(IndexError):
        Arr.push(nested_buckets, huge_digits, 9)
    # Leading zeros for valid small indices still work cleanly
    assert Arr.get([10, 20], "0" * 5000 + "1") == 20

    # Deeply nested acyclic inputs must not crash with RecursionError
    deep_dict: dict[str, Any] = {}
    cur_d = deep_dict
    for _ in range(650):
        nxt_d: dict[str, Any] = {}
        cur_d["a"] = nxt_d
        cur_d = nxt_d
    cur_d["leaf"] = 1
    encoded_deep = Arr.query(deep_dict)
    assert encoded_deep.endswith("%5Bleaf%5D=1")

    deep_list: list[Any] = []
    cur_l = deep_list
    for _ in range(1200):
        nxt_l: list[Any] = []
        cur_l.append(nxt_l)
        cur_l = nxt_l
    cur_l.append(42)
    assert Arr.flatten(deep_list) == [42]

    # Arr.query encodes bytes cleanly without repr() and rejects unordered sets/iterators
    assert Arr.query({"k": b"hello world"}) == "k=hello%20world"
    assert Arr.query({"k": bytearray(b"a/b")}) == "k=a%2Fb"
    with pytest.raises(TypeError, match="does not support set"):
        Arr.query({"tags": {"a", "b"}})
    with pytest.raises(TypeError, match="does not support generator"):
        Arr.query({"nums": (x for x in range(2))})

    # Async generator callbacks must be rejected just like coroutine functions
    async def _async_gen(v: int) -> AsyncIterator[bool]:
        yield v > 0

    class _AsyncGenCallable:
        async def __call__(self, v: int) -> AsyncIterator[bool]:
            yield v > 0

    with pytest.raises(TypeError, match="async callbacks"):
        Arr.every([1], _async_gen)
    with pytest.raises(TypeError, match="async callbacks"):
        Arr.some([1], _AsyncGenCallable())

    # Arr.random preserve_keys=True with number=None must fail loudly
    bad_preserve: Any = True
    with pytest.raises(ValueError, match="requires number"):
        Arr.random({"a": 1, "b": 2}, preserve_keys=bad_preserve)


def test_audit_model_hidden_and_pivot_precedence() -> None:
    u = _HiddenAuditUser(
        id=1,
        name="Alice",
        password="hashed_secret_value",
        remember_token="tok_123",
        pivot="real_column",
    )
    u._pivots["pivot"] = Pivot({"role": "member"})

    # __hidden__ fields must not leak through select, pluck, or sort
    assert Arr.select([u], ["id", "name", "password", "remember_token"]) == [
        {"id": 1, "name": "Alice"}
    ]
    assert Arr.pluck([u], "password") == [None]
    assert Arr.pluck([u], "remember_token") == [None]

    # Explicit make_visible() / make_hidden() parity with Model.to_dict()
    u.make_visible("remember_token")
    u.make_hidden("name")
    assert Arr.select([u], ["id", "name", "remember_token", "password"]) == [
        {"id": 1, "remember_token": "tok_123"}
    ]

    # Declared column "pivot" wins over _pivots["pivot"], matching Model.to_dict()
    assert u.to_dict()["pivot"] == "real_column"
    assert Arr.pluck([u], "pivot") == ["real_column"]

    # AuthUser is a dict subclass and never leaks its internal _model
    auth_user = AuthUser({"id": 1, "name": "Alice"}, model=u)
    assert Arr.select([auth_user], ["id", "model", "password"]) == [{"id": 1}]


def test_audit_reversible_mapping_and_value_tracker_edge_cases() -> None:
    proxy = MappingProxyType({"a": 1, "b": 2, "c": 3, "d": 4})
    assert Arr.last(proxy) == 4
    seen_keys: list[str] = []

    def _track_last(v: int, k: str) -> bool:
        seen_keys.append(k)
        return v == 3

    assert Arr.last(proxy, _track_last) == 3
    assert seen_keys == ["d", "c"]  # short-circuited in reverse via Reversible
    assert Arr.take(proxy, -2) == {"c": 3, "d": 4}

    # Custom unhashable __eq__ still works when non-strict, while builtin dicts stay O(1)
    assert Arr.except_values([1, 2, 3], [_CustomUnhashableEqInt(2)]) == [1, 3]
    assert Arr.except_values([1, 2, 3], [{"a": 1}, [2]], strict=False) == [1, 2, 3]
    assert Arr.only({"a": 1, "b": 2}, ["a", ["unhashable"]]) == {"a": 1}

    def _mul_pair(a: int, b: int) -> int:
        return a * b

    assert Arr.map_spread([deque([2, 3]), deque([4, 5])], _mul_pair) == [6, 20]
