from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from typing import Any, ClassVar, assert_type

from swiftpy import Arr, Model, ModelCollection
from swiftpy.helpers import Arr as HelpersArr
from swiftpy.support import Arr as SupportArr


class _TypedModel(Model):
    __table__ = "typing_arr_models"
    __guarded__: ClassVar[list[str]] = []
    id: int
    name: str


class _CustomIntBag(Iterable[int]):
    def __iter__(self) -> Iterator[int]:
        return iter([1, 2, 3])


def _verify_v043_arr_helpers_static_types() -> None:
    """Static type-checker contract for v0.4.3 Arr dictionary and list helpers."""
    assert Arr is SupportArr
    assert Arr is HelpersArr

    payload: dict[str, Any] = {
        "name": "Joe",
        "languages": ["PHP", "Ruby"],
        "meta": {"a": 1},
    }
    assert_type(Arr.dict(payload, "meta"), dict[Any, Any])
    assert_type(Arr.dict(payload, "missing", {"fallback": 1}), dict[Any, Any])
    assert_type(Arr.list(payload, "languages"), list[Any])
    assert_type(Arr.list(payload, "missing", [1, 2]), list[Any])
    assert_type(Arr.exists(payload, "name"), bool)
    assert_type(Arr.has(payload, ["name", "meta.a"]), bool)
    assert_type(Arr.has_all(payload, ["name"]), bool)
    assert_type(Arr.has_any(payload, ["name", "missing"]), bool)

    # In-place mutators preserve container type
    mut_dict: dict[str, Any] = {"a": 1}
    mut_list: list[int] = [1, 2, 3]
    assert_type(Arr.set(mut_dict, "nested.k", 2), dict[str, Any])
    assert_type(Arr.set(mut_list, 0, 10), list[int])
    assert_type(Arr.forget(mut_dict, "a"), dict[str, Any])
    assert_type(Arr.forget(mut_list, [0]), list[int])
    assert_type(Arr.push(mut_dict, "items", "x"), dict[str, Any])
    assert_type(Arr.push(mut_list, None, 4), list[int])

    # Structural reshaping
    mixed_dict: dict[str, str | int] = {"name": "Desk", "price": 100}
    assert_type(Arr.divide(mixed_dict), tuple[list[str], list[str | int]])
    assert_type(Arr.collapse([[1, 2], [3, 4]]), list[int])
    assert_type(Arr.collapse([{"a": 1}, {"b": 2}]), dict[str, int])
    assert_type(Arr.cross_join([1, 2], [3, 4]), list[list[int]])
    assert_type(Arr.cross_join([1, 2], ["a", "b"]), list[list[int | str]])
    assert_type(
        Arr.cross_join([1, 2], ["a", "b"], [True]), list[list[int | str | bool]]
    )
    assert_type(Arr.cross_join([1], ["a"], [True], [1.5]), list[list[Any]])
    assert_type(Arr.cross_join({"a": 1}, {"b": 2}), list[dict[str, int]])
    assert_type(Arr.cross_join({1: "a"}, {"b": 2}), list[dict[Any, Any]])
    assert_type(Arr.flatten({"a": [1, 2]}), list[Any])
    assert_type(Arr.wrap("SwiftPY"), list[str])
    assert_type(Arr.wrap([1, 2]), list[int])
    assert_type(Arr.wrap({"a": 1}), list[dict[str, int]])
    wrapped_none: list[int] = Arr.wrap(None)
    assert_type(wrapped_none, list[int])
    maybe_int: int | None = 1
    maybe_list: list[int] | None = [1, 2]
    maybe_dict: dict[str, int] | None = {"a": 1}
    assert_type(Arr.wrap(maybe_int), list[int])
    assert_type(Arr.wrap(maybe_list), list[int])
    assert_type(Arr.wrap(maybe_dict), list[dict[str, int]])

    # Filtering & projection
    sample_dict: dict[str, int] = {"a": 1, "b": 2, "c": 3}
    sample_list: list[int] = [1, 2, 3]
    nullable_dict: dict[str, int | None] = {"a": 1, "b": None}
    nullable_list: list[int | None] = [1, None, 2]

    assert_type(Arr.only(sample_dict, ["a"]), dict[str, int])
    assert_type(Arr.only(sample_list, [0]), list[int])
    assert_type(Arr.except_(sample_dict, ["a"]), dict[str, int])
    assert_type(Arr.except_(sample_list, [0]), list[int])
    assert_type(Arr.except_values(sample_dict, [1]), dict[str, int])
    assert_type(Arr.except_values(sample_list, [1]), list[int])
    assert_type(Arr.where_not_null(nullable_dict), dict[str, int])
    assert_type(Arr.where_not_null(nullable_list), list[int])

    records: list[dict[str, Any]] = [{"id": 1, "name": "Taylor"}]
    assert_type(Arr.pluck(records, "name"), list[Any])
    assert_type(Arr.pluck(records, "name", "id"), dict[Any, Any])
    assert_type(Arr.select(records, ["name"]), list[dict[Any, Any]])
    assert_type(Arr.select({"r1": records[0]}, ["name"]), dict[str, dict[Any, Any]])

    # Predicates, mapping, sorting, slicing, sampling, formatting
    assert_type(Arr.every(sample_list, lambda i: i > 0), bool)
    assert_type(Arr.every(sample_dict, lambda v, k: v > 0 and len(k) > 0), bool)
    assert_type(Arr.some(sample_list, lambda i: i > 2), bool)
    assert_type(Arr.some(sample_dict, lambda v, k: v > 2), bool)

    assert_type(Arr.first(sample_list), int | None)
    assert_type(Arr.first(sample_list, default=0), int)
    assert_type(Arr.first(sample_list, lambda v, idx: v > 1, "miss"), int | str)
    assert_type(Arr.first(sample_dict, default=0), int)
    assert_type(Arr.last(sample_list), int | None)
    assert_type(Arr.last(sample_list, default=0), int)
    assert_type(Arr.last(sample_dict, lambda v, k: v > 1, 0), int)

    assert_type(Arr.map({"first": "james"}, lambda v: v.upper()), dict[str, str])
    assert_type(Arr.map({"first": "james"}, lambda v, k: f"{k}:{v}"), dict[str, str])
    assert_type(Arr.map([1, 2, 3], lambda v: str(v)), list[str])
    assert_type(Arr.map([1, 2, 3], lambda v, idx: v + idx), list[int])

    def _sum_pair(a: int, b: int) -> int:
        return a + b

    assert_type(Arr.map_spread([[0, 1], [2, 3]], _sum_pair), list[int])
    assert_type(Arr.map_spread([(0, 1), (2, 3)], lambda a, b: a + b), list[int])
    assert_type(Arr.map_spread({"p1": (1, 2)}, lambda a, b: str(a + b)), dict[str, str])

    assert_type(Arr.reject(sample_list, lambda i: i > 2), list[int])
    assert_type(Arr.reject(sample_dict, lambda v, k: v > 2), dict[str, int])
    assert_type(
        Arr.partition(sample_list, lambda i: i < 3), tuple[list[int], list[int]]
    )
    assert_type(
        Arr.partition(sample_dict, lambda v: v < 3),
        tuple[dict[str, int], dict[str, int]],
    )

    assert_type(Arr.sort(sample_list), list[int])
    assert_type(Arr.sort(sample_dict), dict[str, int])
    assert_type(Arr.sort_desc(sample_list, lambda x: -x), list[int])
    assert_type(Arr.sort_desc(sample_dict, lambda v, k: (v, k)), dict[str, int])
    assert_type(Arr.take(sample_list, 2), list[int])
    assert_type(Arr.take(sample_dict, -1), dict[str, int])

    assert_type(Arr.random(sample_list), int)
    assert_type(Arr.random(sample_list, 2), list[int])
    assert_type(Arr.random(sample_dict), int)
    assert_type(Arr.random(sample_dict, 2), list[int])
    assert_type(Arr.random(sample_dict, 2, preserve_keys=True), dict[str, int])
    assert_type(Arr.shuffle(sample_list), list[int])
    assert_type(Arr.shuffle(sample_dict), dict[str, int])

    assert_type(Arr.join(["a", "b"], ", ", ", and "), str)
    assert_type(Arr.query({"name": "Taylor"}), str)

    # Generators, sets, tuples, values views, typed callbacks, optional defaults, and ModelCollection
    numbers: list[int] = [1, 2, 3]
    assert_type(Arr.wrap(numbers), list[int])
    assert_type(Arr.first(numbers), int | None)
    assert_type(Arr.map(numbers, lambda value: str(value)), list[str])
    assert_type(
        Arr.partition(numbers, lambda value: value > 1), tuple[list[int], list[int]]
    )

    def _gen() -> Iterator[int]:
        return (n for n in numbers)

    assert_type(Arr.every(_gen(), lambda v: v > 0), bool)
    assert_type(Arr.some(_gen(), lambda v: v > 2), bool)
    assert_type(Arr.first(_gen()), int | None)
    assert_type(Arr.first(_gen(), default="none"), int | str)
    assert_type(Arr.last(_gen(), lambda v, idx: v > 1, 0), int)
    assert_type(Arr.map(_gen(), lambda v: float(v)), list[float])
    assert_type(Arr.reject(_gen(), lambda v: v == 2), list[int])
    assert_type(Arr.partition(_gen(), lambda v: v > 1), tuple[list[int], list[int]])
    assert_type(Arr.sort(_gen()), list[int])
    assert_type(Arr.sort_desc(_gen()), list[int])
    assert_type(Arr.take(_gen(), 2), list[int])
    assert_type(Arr.random(_gen()), int)
    assert_type(Arr.random(_gen(), 2), list[int])
    assert_type(Arr.shuffle(_gen()), list[int])

    num_set: set[int] = {1, 2, 3}
    assert_type(Arr.map(num_set, lambda v: str(v)), list[str])
    assert_type(Arr.where_not_null({1, None, 2}), list[int])
    assert_type(Arr.only((10, 20, 30), [0, 2]), list[int])
    assert_type(Arr.except_((10, 20, 30), [1]), list[int])
    assert_type(Arr.map(sample_dict.values(), lambda v: v * 2), list[int])

    def _typed_transform(val: int, key: str) -> str:
        return f"{key}={val}"

    assert_type(Arr.map(sample_dict, _typed_transform), dict[str, str])

    assert_type(Arr.every(_CustomIntBag(), lambda v: v > 0), bool)
    assert_type(Arr.some(_CustomIntBag(), lambda v, i: v > i), bool)
    assert_type(
        Arr.map_spread([(1, 2, 3, 4, 5)], lambda a, b, c, d, e: a + b + c + d + e),
        list[int],
    )
    assert_type(Arr.map_spread([deque([1, 2])], _sum_pair), list[int])

    runtime_preserve: bool = True
    assert_type(
        Arr.random(sample_dict, 1, preserve_keys=runtime_preserve),
        dict[str, int] | list[int],
    )

    model_batch: ModelCollection[_TypedModel] = ModelCollection()
    assert_type(Arr.first(model_batch), _TypedModel | None)
    assert_type(Arr.map(model_batch, lambda m: m.name), list[str])
    assert_type(Arr.sort(model_batch, lambda m: m.id), list[_TypedModel])


def test_v043_arr_helpers_typing_runtime_smoke() -> None:
    _verify_v043_arr_helpers_static_types()
