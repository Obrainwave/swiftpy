"""
Dictionary and list support utilities for SwiftPY.

Provides the ``Arr`` helper facade adapted to Pythonic
``snake_case`` conventions, strict static typing, non-mutating transforms (with
explicit in-place dot-notation mutators), and concurrency-safe execution.
"""

from __future__ import annotations

import builtins
import functools
import inspect
import itertools
import math
import random
from collections import deque
from collections.abc import (
    Callable,
    Iterable,
    Iterator,
    Mapping,
    MutableMapping,
    MutableSequence,
    Reversible,
    Sequence,
    ValuesView,
)
from collections.abc import (
    Set as AbstractSet,
)
from typing import Any, Final, Literal, TypeGuard, overload
from urllib.parse import quote as _url_quote

_MISSING: Final[object] = object()
_STR_BYTES_TYPES: Final[tuple[type[Any], ...]] = (str, bytes, bytearray, memoryview)
_BUILTIN_UNHASHABLE_TYPES: Final[tuple[type[Any], ...]] = (
    builtins.list,
    builtins.dict,
    builtins.set,
)
_PRIMITIVE_ATTR_BLOCKED_TYPES: Final[tuple[type[Any], ...]] = (
    str,
    bytes,
    bytearray,
    memoryview,
    int,
    float,
    bool,
    complex,
)


def _is_non_string_iterable(value: Any) -> TypeGuard[Iterable[Any]]:
    return isinstance(value, Iterable) and not isinstance(value, _STR_BYTES_TYPES)


def _is_non_string_sequence(value: Any) -> TypeGuard[Sequence[Any]]:
    return isinstance(value, Sequence) and not isinstance(value, _STR_BYTES_TYPES)


def _is_mutable_list_like(value: Any) -> TypeGuard[MutableSequence[Any]]:
    return isinstance(value, MutableSequence) and not isinstance(value, bytearray)


def _is_accessible(value: Any) -> bool:
    return isinstance(value, Mapping) or _is_non_string_sequence(value)


def _is_int_index(key: Any) -> TypeGuard[int]:
    return isinstance(key, int) and not isinstance(key, bool)


def _parse_seq_index(
    key: Any,
    length: int,
    *,
    allow_str_digits: bool = False,
) -> int | None:
    if _is_int_index(key):
        return key if 0 <= key < length else None
    if allow_str_digits and isinstance(key, str) and key.isascii() and key.isdigit():
        if length <= 0:
            return None
        stripped = key.lstrip("0") or "0"
        if len(stripped) > len(str(length - 1)):
            return None
        idx = int(stripped)
        return idx if idx < length else None
    return None


def _parse_str_seq_index_for_write(
    segment: str,
    length: int,
    *,
    method: str,
    label: str = "segment",
) -> int:
    if not (segment.isascii() and segment.isdigit()):
        raise TypeError(
            f"Arr.{method}() requires a non-negative integer {label} for list, got {segment!r}."
        )
    stripped = segment.lstrip("0") or "0"
    if length <= 0 or len(stripped) > len(str(length - 1)):
        raise IndexError(f"List index out of range in Arr.{method}().")
    idx = int(stripped)
    if idx >= length:
        raise IndexError(f"List index {idx} out of range in Arr.{method}().")
    return idx


def _require_iterable_or_mapping(data: Any, *, method: str) -> None:
    if isinstance(data, Mapping) or _is_non_string_iterable(data):
        return
    raise TypeError(
        f"Arr.{method}() expects a dict or non-string iterable, got {type(data).__name__}."
    )


def _require_mutable_container(data: Any, *, method: str) -> None:
    if isinstance(data, MutableMapping):
        return
    if isinstance(data, MutableSequence) and not isinstance(data, bytearray):
        return
    raise TypeError(
        f"Arr.{method}() requires a mutable dict or list, got {type(data).__name__}."
    )


def _is_async_callable(callback: Any) -> bool:
    target = callback
    while isinstance(target, functools.partial):
        target = target.func
    if inspect.iscoroutinefunction(target) or inspect.isasyncgenfunction(target):
        return True
    if callable(target):
        call_attr = type(target).__call__
        return bool(
            inspect.iscoroutinefunction(call_attr)
            or inspect.isasyncgenfunction(call_attr)
        )
    return False


def _resolve_callback_arity(callback: Any, *, method: str) -> int:
    if not callable(callback):
        raise TypeError(
            f"Arr.{method}() expects a callable callback, got {type(callback).__name__}."
        )
    if _is_async_callable(callback):
        raise TypeError(
            f"Arr.{method}() does not support async callbacks; use a synchronous callable."
        )
    try:
        sig = inspect.signature(callback)
    except (ValueError, TypeError):
        return 1

    required_positional = 0
    total_positional = 0
    has_var_positional = False
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            total_positional += 1
            if param.default is inspect.Parameter.empty:
                required_positional += 1
        elif param.kind is inspect.Parameter.VAR_POSITIONAL:
            has_var_positional = True

    if required_positional > 2:
        raise TypeError(
            f"Arr.{method}() callback cannot require more than 2 positional arguments."
        )
    if total_positional == 0 and not has_var_positional:
        raise TypeError(
            f"Arr.{method}() callback must accept at least 1 positional argument."
        )
    return 2 if required_positional == 2 else 1


def _invoke_callback(
    callback: Callable[..., Any], arity: int, value: Any, key: Any
) -> Any:
    if arity == 2:
        return callback(value, key)
    return callback(value)


def _normalize_keys_list(keys: Any) -> list[Any]:
    if _is_non_string_iterable(keys):
        return list(keys)
    return [keys]


class _ValueTracker:
    """Tracks seen values in O(1) for hashables with linear fallback for unhashables."""

    def __init__(self, *, strict: bool = False) -> None:
        self._strict = strict
        self._hashed: set[Any] = set()
        self._unhashed: list[Any] = []
        self._has_custom_unhashed = False

    def _token(self, val: Any) -> Any:
        if self._strict:
            return ("strict", type(val), val)
        return val

    def add(self, val: Any) -> bool:
        token = self._token(val)
        try:
            if token in self._hashed:
                return False
            self._hashed.add(token)
            return True
        except TypeError:
            if any(existing == token for existing in self._unhashed):
                return False
            self._unhashed.append(token)
            if type(val) not in _BUILTIN_UNHASHABLE_TYPES:
                self._has_custom_unhashed = True
            return True

    def contains(self, val: Any) -> bool:
        token = self._token(val)
        try:
            if token in self._hashed:
                return True
        except TypeError:
            return any(existing == token for existing in self._unhashed)
        if not self._strict and self._has_custom_unhashed:
            return any(existing == token for existing in self._unhashed)
        return False


def _split_dot_path_for_write(key: str, *, method: str) -> list[str]:
    if "." not in key:
        return [key]
    segments = key.split(".")
    if any(seg == "" for seg in segments):
        raise ValueError(
            f"Invalid dot-notation key {key!r} in Arr.{method}(): empty path segment."
        )
    return segments


def _resolve_container_step(
    current: Any,
    segment: Any,
    *,
    allow_str_digits: bool = True,
) -> Any:
    if isinstance(current, Mapping):
        try:
            if segment in current:
                return current[segment]
        except TypeError:
            return _MISSING
        return _MISSING
    if _is_non_string_sequence(current):
        idx = _parse_seq_index(segment, len(current), allow_str_digits=allow_str_digits)
        if idx is not None:
            return current[idx]
        return _MISSING
    return _MISSING


def _dot_get(data: Any, key: Any) -> Any:
    if not _is_accessible(data):
        return _MISSING

    direct = _resolve_container_step(data, key, allow_str_digits=True)
    if direct is not _MISSING:
        return direct

    if not isinstance(key, str) or "." not in key:
        return _MISSING

    segments = key.split(".")
    if any(seg == "" for seg in segments):
        return _MISSING

    current: Any = data
    for seg in segments:
        current = _resolve_container_step(current, seg, allow_str_digits=True)
        if current is _MISSING:
            return _MISSING
    return current


def _resolve_object_or_container_step(current: Any, segment: Any) -> Any:
    if isinstance(current, Mapping) or _is_non_string_sequence(current):
        return _resolve_container_step(current, segment, allow_str_digits=True)
    if current is None or isinstance(current, _PRIMITIVE_ATTR_BLOCKED_TYPES):
        return _MISSING
    if not isinstance(segment, str):
        return _MISSING
    if segment.startswith("_"):
        raise ValueError(
            f"Access to private or dunder attribute {segment!r} is not allowed."
        )

    cls = type(current)
    if getattr(cls, "_is_swiftpy_model", False) is True:
        base_hidden = set(getattr(cls, "__hidden__", ()) or ())
        temp_hidden = getattr(current, "_temp_hidden", ()) or ()
        temp_visible = getattr(current, "_temp_visible", ()) or ()
        effective_hidden = (base_hidden | set(temp_hidden)) - set(temp_visible)
        if segment in effective_hidden:
            return _MISSING

        loaded = getattr(current, "_loaded_relations", None)
        if isinstance(loaded, Mapping) and segment in loaded:
            return loaded[segment]
        relations_cfg = getattr(current, "__relations_config__", None)
        if isinstance(relations_cfg, Mapping) and segment in relations_cfg:
            return _MISSING
        extra = getattr(current, "_extra_attributes", None)
        if isinstance(extra, Mapping) and segment in extra:
            return extra[segment]
        instance_dict = getattr(current, "__dict__", None)
        if isinstance(instance_dict, Mapping) and segment in instance_dict:
            return instance_dict[segment]
        fields = getattr(current, "__fields__", None)
        if isinstance(fields, Mapping) and segment in fields:
            return getattr(current, segment, _MISSING)
        pivots = getattr(current, "_pivots", None)
        if isinstance(pivots, Mapping) and segment in pivots:
            return pivots[segment]
        static_attr = inspect.getattr_static(cls, segment, _MISSING)
        if isinstance(static_attr, property):
            return getattr(current, segment, _MISSING)
        return _MISSING

    if getattr(cls, "_is_swiftpy_schema", False) is True:
        schema_fields = getattr(cls, "__schema_fields__", None)
        if isinstance(schema_fields, Mapping) and segment in schema_fields:
            return getattr(current, segment, _MISSING)
        schema_aliases = getattr(cls, "__schema_aliases__", None)
        if isinstance(schema_aliases, Mapping) and segment in schema_aliases:
            canonical = schema_aliases[segment]
            return getattr(current, canonical, _MISSING)
        extra_fields = getattr(current, "__extra_fields__", None)
        if isinstance(extra_fields, Mapping) and segment in extra_fields:
            return extra_fields[segment]
        return _MISSING

    instance_dict = getattr(current, "__dict__", None)
    if isinstance(instance_dict, Mapping) and segment in instance_dict:
        return instance_dict[segment]
    val = getattr(current, segment, _MISSING)
    if val is _MISSING:
        return _MISSING
    if inspect.ismethod(val) or inspect.isbuiltin(val) or inspect.isfunction(val):
        return _MISSING
    return val


def _parse_pluck_segments(path: Any, *, method: str) -> tuple[list[Any], str | None]:
    if isinstance(path, str):
        if not path:
            return [path], None
        if "." not in path:
            return [path], None
        segments = path.split(".")
        if any(seg == "" for seg in segments):
            raise ValueError(
                f"Invalid dot-notation key {path!r} in Arr.{method}(): empty path segment."
            )
        return segments, path
    if _is_non_string_sequence(path):
        segs = list(path)
        if not segs:
            raise ValueError(f"Arr.{method}() path sequence cannot be empty.")
        return segs, None
    if _is_int_index(path):
        return [path], None
    raise TypeError(
        f"Arr.{method}() path must be a str, int, or sequence of segments, got {type(path).__name__}."
    )


def _pluck_extract(
    item: Any,
    segments: Sequence[Any],
    *,
    literal_key: str | None = None,
) -> Any:
    if not segments:
        return item

    # Prefer literal key match only when path came from a dot-notation string
    if literal_key is not None and isinstance(item, Mapping):
        try:
            if literal_key in item:
                return item[literal_key]
        except TypeError:
            pass

    current: Any = item
    for idx, seg in enumerate(segments):
        if seg == "*":
            # Check literal "*" key first on Mapping
            if isinstance(current, Mapping) and "*" in current:
                current = current["*"]
                continue
            rest = segments[idx + 1 :]
            if isinstance(current, Mapping):
                values = list(current.values())
            elif _is_non_string_iterable(current):
                values = list(current)
            else:
                return None
            if not rest:
                return values
            if "*" in rest:
                result: list[Any] = []
                for sub in values:
                    extracted = _pluck_extract(sub, rest)
                    if isinstance(extracted, list):
                        result.extend(extracted)
                    else:
                        result.append(extracted)
                return result
            return [_pluck_extract(sub, rest) for sub in values]

        current = _resolve_object_or_container_step(current, seg)
        if current is _MISSING:
            return None
    return current


def _collect_forget_target(
    data: Any,
    key: Any,
    mapping_deletions: list[tuple[MutableMapping[Any, Any], Any]],
    list_deletions: dict[int, tuple[MutableSequence[Any], set[int]]],
) -> None:
    if isinstance(data, MutableMapping):
        try:
            if key in data:
                mapping_deletions.append((data, key))
                return
        except TypeError:
            return
    elif isinstance(data, MutableSequence) and not isinstance(data, bytearray):
        idx = _parse_seq_index(key, len(data), allow_str_digits=True)
        if idx is not None:
            entry = list_deletions.get(id(data))
            if entry is None:
                list_deletions[id(data)] = (data, {idx})
            else:
                entry[1].add(idx)
            return

    if not isinstance(key, str) or "." not in key:
        return

    segments = key.split(".")
    if any(seg == "" for seg in segments):
        return

    current: Any = data
    for seg in segments[:-1]:
        current = _resolve_container_step(current, seg, allow_str_digits=True)
        if current is _MISSING:
            return

    leaf = segments[-1]
    if isinstance(current, MutableMapping):
        if leaf in current:
            mapping_deletions.append((current, leaf))
    elif isinstance(current, MutableSequence) and not isinstance(current, bytearray):
        idx = _parse_seq_index(leaf, len(current), allow_str_digits=True)
        if idx is not None:
            entry = list_deletions.get(id(current))
            if entry is None:
                list_deletions[id(current)] = (current, {idx})
            else:
                entry[1].add(idx)


def _apply_forget(data: Any, keys: Any) -> Any:
    key_list = _normalize_keys_list(keys)
    mapping_deletions: list[tuple[MutableMapping[Any, Any], Any]] = []
    list_deletions: dict[int, tuple[MutableSequence[Any], set[int]]] = {}

    for key in key_list:
        _collect_forget_target(data, key, mapping_deletions, list_deletions)

    for target_map, target_key in mapping_deletions:
        target_map.pop(target_key, None)

    for target_seq, indices in list_deletions.values():
        for idx in sorted(indices, reverse=True):
            if 0 <= idx < len(target_seq):
                del target_seq[idx]
    return data


def _pull_single(
    data: MutableMapping[Any, Any] | MutableSequence[Any],
    key: Any,
    default: Any,
) -> Any:
    if isinstance(data, MutableMapping):
        try:
            exists = key in data
        except TypeError:
            exists = False
        if exists:
            return data.pop(key)
    elif _is_mutable_list_like(data):
        idx = _parse_seq_index(key, len(data), allow_str_digits=True)
        if idx is not None:
            return data.pop(idx)

    if not isinstance(key, str) or "." not in key:
        return default

    segments = key.split(".")
    if any(seg == "" for seg in segments):
        return default

    current: Any = data
    for seg in segments[:-1]:
        current = _resolve_container_step(current, seg, allow_str_digits=True)
        if current is _MISSING:
            return default

    leaf = segments[-1]
    if isinstance(current, MutableMapping):
        if leaf in current:
            return current.pop(leaf)
        return default
    if _is_mutable_list_like(current):
        idx = _parse_seq_index(leaf, len(current), allow_str_digits=True)
        if idx is not None:
            return current.pop(idx)
        return default
    if isinstance(current, Mapping) or _is_non_string_sequence(current):
        existing = _resolve_container_step(current, leaf, allow_str_digits=True)
        if existing is not _MISSING:
            raise TypeError(
                f"Arr.pull() cannot remove key {key!r} from immutable {type(current).__name__}."
            )
    return default


def _cow_forget_many(
    root: Mapping[Any, Any] | Sequence[Any],
    key_list: Sequence[Any],
) -> dict[Any, Any] | list[Any]:
    """
    Non-mutating dot-notation removal across all ``key_list`` entries.

    Pre-validates resolvable paths before cloning, keys clones by traversal
    path tuple (so aliased sub-containers stay isolated), applies list index
    deletions in descending order, and restores nested ``tuple`` containers
    deepest-first so sibling list indices never shift.
    """
    is_root_mapping = isinstance(root, Mapping)
    removals: list[tuple[tuple[Any, ...], Any, Literal["map", "seq"]]] = []

    for key in key_list:
        if is_root_mapping:
            try:
                if key in root:
                    removals.append(((), key, "map"))
                    continue
            except TypeError:
                continue
        else:
            idx = _parse_seq_index(key, len(root), allow_str_digits=True)
            if idx is not None:
                removals.append(((), idx, "seq"))
                continue

        if not isinstance(key, str) or "." not in key:
            continue
        segments = key.split(".")
        if any(seg == "" for seg in segments):
            continue

        orig_cur: Any = root
        path_steps: list[Any] = []
        resolved = True
        for seg in segments[:-1]:
            if isinstance(orig_cur, Mapping):
                try:
                    exists = seg in orig_cur
                except TypeError:
                    exists = False
                if not exists:
                    resolved = False
                    break
                path_steps.append(seg)
                orig_cur = orig_cur[seg]
            elif _is_non_string_sequence(orig_cur):
                idx = _parse_seq_index(seg, len(orig_cur), allow_str_digits=True)
                if idx is None:
                    resolved = False
                    break
                path_steps.append(idx)
                orig_cur = orig_cur[idx]
            else:
                resolved = False
                break

        if not resolved:
            continue

        leaf = segments[-1]
        if isinstance(orig_cur, Mapping):
            try:
                if leaf in orig_cur:
                    removals.append((tuple(path_steps), leaf, "map"))
            except TypeError:
                continue
        elif _is_non_string_sequence(orig_cur):
            idx = _parse_seq_index(leaf, len(orig_cur), allow_str_digits=True)
            if idx is not None:
                removals.append((tuple(path_steps), idx, "seq"))

    cloned_root: dict[Any, Any] | list[Any] = (
        dict(root) if is_root_mapping else list(root)
    )
    if not removals:
        return cloned_root

    cloned_by_path: dict[tuple[Any, ...], Any] = {(): cloned_root}
    tuple_paths: set[tuple[Any, ...]] = set()
    mapping_deletions: list[tuple[MutableMapping[Any, Any], Any]] = []
    list_deletions: dict[tuple[Any, ...], set[int]] = {}

    for parent_path, leaf_key, kind in removals:
        for depth_idx in range(len(parent_path)):
            child_path = parent_path[: depth_idx + 1]
            if child_path in cloned_by_path:
                continue
            parent_clone = cloned_by_path[parent_path[:depth_idx]]
            step = parent_path[depth_idx]
            orig_child = parent_clone[step]
            if isinstance(orig_child, Mapping):
                child_clone: Any = dict(orig_child)
            elif isinstance(orig_child, tuple):
                child_clone = list(orig_child)
                tuple_paths.add(child_path)
            else:
                child_clone = list(orig_child)
            parent_clone[step] = child_clone
            cloned_by_path[child_path] = child_clone

        if kind == "map":
            mapping_deletions.append((cloned_by_path[parent_path], leaf_key))
        else:
            indices = list_deletions.get(parent_path)
            if indices is None:
                list_deletions[parent_path] = {leaf_key}
            else:
                indices.add(leaf_key)

    for target_map, target_key in mapping_deletions:
        target_map.pop(target_key, None)

    all_seq_paths = sorted(
        set(list_deletions.keys()) | tuple_paths,
        key=len,
        reverse=True,
    )
    for seq_path in all_seq_paths:
        target_seq = cloned_by_path[seq_path]
        indices_to_delete = list_deletions.get(seq_path)
        if indices_to_delete:
            for idx in sorted(indices_to_delete, reverse=True):
                if 0 <= idx < len(target_seq):
                    del target_seq[idx]
        if seq_path in tuple_paths:
            parent_clone = cloned_by_path[seq_path[:-1]]
            parent_clone[seq_path[-1]] = tuple(target_seq)

    return cloned_root


def _iter_kv(data: Any) -> Iterator[tuple[Any, Any]]:
    if isinstance(data, Mapping):
        return iter(data.items())
    return enumerate(data)


def _encode_query_component(text: str | bytes) -> str:
    return _url_quote(text, safe="-._~")


def _encode_query_pairs(
    root: Any,
    pairs: list[tuple[str, str]],
) -> None:
    seen_ids: set[int] = set()
    stack: list[tuple[Any, ...]] = [("visit", root, None)]

    while stack:
        frame = stack.pop()
        tag = frame[0]
        if tag == "exit":
            seen_ids.remove(frame[1])
            continue

        if tag == "visit":
            _, obj, prefix = frame
            if isinstance(obj, Mapping):
                obj_id = id(obj)
                if obj_id in seen_ids:
                    raise ValueError("Circular reference detected in Arr.query().")
                seen_ids.add(obj_id)
                stack.append(("exit", obj_id))
                entries = [
                    (
                        str(k) if prefix is None else f"{prefix}[{k}]",
                        v,
                    )
                    for k, v in obj.items()
                    if v is not None
                ]
                for key_str, val in reversed(entries):
                    stack.append(("emit", key_str, val))
            elif _is_non_string_sequence(obj):
                obj_id = id(obj)
                if obj_id in seen_ids:
                    raise ValueError("Circular reference detected in Arr.query().")
                seen_ids.add(obj_id)
                stack.append(("exit", obj_id))
                seq_entries = [
                    (
                        str(idx) if prefix is None else f"{prefix}[{idx}]",
                        v,
                    )
                    for idx, v in enumerate(obj)
                    if v is not None
                ]
                for key_str, val in reversed(seq_entries):
                    stack.append(("emit", key_str, val))
            continue

        _, key_str, val = frame
        if isinstance(val, Mapping) or _is_non_string_sequence(val):
            stack.append(("visit", val, key_str))
        elif isinstance(val, bool):
            pairs.append((_encode_query_component(key_str), "1" if val else "0"))
        elif isinstance(val, (bytes, bytearray, memoryview)):
            pairs.append(
                (
                    _encode_query_component(key_str),
                    _encode_query_component(bytes(val)),
                )
            )
        elif isinstance(val, (AbstractSet, Iterator)):
            raise TypeError(
                f"Arr.query() does not support {type(val).__name__} values; convert to a list or tuple."
            )
        else:
            pairs.append(
                (
                    _encode_query_component(key_str),
                    _encode_query_component(str(val)),
                )
            )


def _flatten_into(
    root: Any,
    depth: float,
    out: list[Any],
) -> None:
    root_id = id(root)
    ancestors: set[int] = {root_id}
    root_iter = iter(root.values() if isinstance(root, Mapping) else root)
    stack: list[tuple[Any, ...]] = [("exit", root_id), ("iter", root_iter, depth)]

    while stack:
        frame = stack.pop()
        if frame[0] == "exit":
            ancestors.remove(frame[1])
            continue

        _, iterator, remaining_depth = frame
        item = next(iterator, _MISSING)
        if item is _MISSING:
            continue
        stack.append(("iter", iterator, remaining_depth))

        if (
            not (isinstance(item, Mapping) or _is_non_string_iterable(item))
            or remaining_depth == 0
        ):
            out.append(item)
            continue

        item_id = id(item)
        if item_id in ancestors:
            raise ValueError("Circular reference detected in Arr.flatten().")
        ancestors.add(item_id)
        stack.append(("exit", item_id))
        sub_iter = iter(item.values() if isinstance(item, Mapping) else item)
        next_depth = (
            remaining_depth if math.isinf(remaining_depth) else remaining_depth - 1
        )
        stack.append(("iter", sub_iter, next_depth))


class Arr:
    """
    Stateless Pythonic helper facade for nested dictionaries and lists.

    Provides dot-notation retrieval/mutation, structural reshaping, filtering,
    predicates, functional mapping, sorting, sampling, and RFC 3986 query
    string encoding without mutating global state or treating ``str``/``bytes``
    as character sequences.
    """

    @classmethod
    def exists(cls, data: Mapping[Any, Any] | Sequence[Any], key: Any) -> bool:
        """
        Return True if ``key`` exists directly at the top level of ``data``.

        Does **not** perform dot-notation splitting (use ``Arr.has()`` for
        nested paths). On sequences, accepts non-negative ``int`` indices only
        (``bool`` and negative indices return ``False``). Returns ``True`` even
        when the stored value is ``None``.
        """
        if not _is_accessible(data):
            raise TypeError(
                f"Arr.exists() expects a Mapping or non-string Sequence, got {type(data).__name__}."
            )
        if isinstance(data, Mapping):
            try:
                return key in data
            except TypeError:
                return False
        return _parse_seq_index(key, len(data), allow_str_digits=False) is not None

    @classmethod
    def get(cls, data: Any, key: Any, default: Any = None) -> Any:
        """
        Retrieve a value from a nested dict/list using dot notation.

        Literal key matches take precedence over dot traversal, and explicit
        ``None`` values are returned as ``None`` rather than falling back to
        ``default``.
        """
        if key is None:
            return data if _is_accessible(data) else default
        val = _dot_get(data, key)
        return default if val is _MISSING else val

    @overload
    @classmethod
    def dict(
        cls,
        data: Mapping[Any, Any] | Sequence[Any],
        key: Any,
    ) -> builtins.dict[Any, Any]: ...

    @overload
    @classmethod
    def dict(
        cls,
        data: Mapping[Any, Any] | Sequence[Any],
        key: Any,
        default: builtins.dict[Any, Any],
    ) -> builtins.dict[Any, Any]: ...

    @classmethod
    def dict(
        cls,
        data: Mapping[Any, Any] | Sequence[Any],
        key: Any,
        default: Any = _MISSING,
    ) -> builtins.dict[Any, Any]:
        """
        Retrieve a ``dict`` value using dot notation, raising ``TypeError`` if missing or non-dict.

        Accepts native ``dict`` instances and ``dict`` subclasses (such as
        ``ValidatedData``). Immutable ``MappingProxyType``, custom non-``dict``
        mappings, ``None``, and missing keys without a valid ``dict`` default
        raise ``TypeError``.
        """
        if not _is_accessible(data):
            raise TypeError(
                f"Arr.dict() expects a Mapping or non-string Sequence, got {type(data).__name__}."
            )
        val = data if key is None else _dot_get(data, key)
        if val is _MISSING:
            if default is _MISSING:
                raise TypeError(
                    f"Value for key {key!r} must be a dict, got missing key."
                )
            val = default
        if not isinstance(val, builtins.dict):
            raise TypeError(
                f"Value for key {key!r} must be a dict, got {type(val).__name__}."
            )
        return val

    @overload
    @classmethod
    def list(
        cls,
        data: Mapping[Any, Any] | Sequence[Any],
        key: Any,
    ) -> builtins.list[Any]: ...

    @overload
    @classmethod
    def list(
        cls,
        data: Mapping[Any, Any] | Sequence[Any],
        key: Any,
        default: builtins.list[Any],
    ) -> builtins.list[Any]: ...

    @classmethod
    def list(
        cls,
        data: Mapping[Any, Any] | Sequence[Any],
        key: Any,
        default: Any = _MISSING,
    ) -> builtins.list[Any]:
        """
        Retrieve a ``list`` value using dot notation, raising ``TypeError`` if missing or non-list.

        Accepts native ``list`` instances and ``list`` subclasses (such as
        ``ModelCollection``). Tuples, sets, ``None``, and missing keys without
        a valid ``list`` default raise ``TypeError``.
        """
        if not _is_accessible(data):
            raise TypeError(
                f"Arr.list() expects a Mapping or non-string Sequence, got {type(data).__name__}."
            )
        val = data if key is None else _dot_get(data, key)
        if val is _MISSING:
            if default is _MISSING:
                raise TypeError(
                    f"Value for key {key!r} must be a list, got missing key."
                )
            val = default
        if not isinstance(val, builtins.list):
            raise TypeError(
                f"Value for key {key!r} must be a list, got {type(val).__name__}."
            )
        return val

    @classmethod
    def has(cls, data: Any, keys: Any) -> bool:
        """
        Return True iff ``data`` is non-empty and **all** given dot-notation keys exist.

        Checks literal keys before dot traversal and treats stored ``None``
        values as existing. Returns ``False`` if ``keys`` is an empty iterable.
        """
        if not _is_accessible(data) or len(data) == 0:
            return False
        key_list = _normalize_keys_list(keys)
        if not key_list:
            return False
        return all(_dot_get(data, k) is not _MISSING for k in key_list)

    @classmethod
    def has_all(cls, data: Any, keys: Any) -> bool:
        """Determine whether all specified dot-notation keys exist in ``data``."""
        return cls.has(data, keys)

    @classmethod
    def has_any(cls, data: Any, keys: Any) -> bool:
        """Return True if at least one specified dot-notation key exists in ``data``."""
        if not _is_accessible(data) or len(data) == 0:
            return False
        key_list = _normalize_keys_list(keys)
        if not key_list:
            return False
        return any(_dot_get(data, k) is not _MISSING for k in key_list)

    @overload
    @classmethod
    def set[D: MutableMapping[Any, Any]](cls, data: D, key: Any, value: Any) -> D: ...

    @overload
    @classmethod
    def set[L: MutableSequence[Any]](cls, data: L, key: Any, value: Any) -> L: ...

    @classmethod
    def set(
        cls,
        data: MutableMapping[Any, Any] | MutableSequence[Any],
        key: Any,
        value: Any,
    ) -> MutableMapping[Any, Any] | MutableSequence[Any]:
        """Set a value inside a mutable dict/list using dot notation, creating intermediate dicts."""
        _require_mutable_container(data, method="set")
        if key is None:
            raise TypeError("Arr.set() requires a non-None key.")

        if not isinstance(key, str):
            if isinstance(data, MutableMapping):
                data[key] = value
                return data
            if isinstance(data, MutableSequence):
                if not _is_int_index(key):
                    raise TypeError(
                        f"Arr.set() requires a non-negative integer index for list, got {type(key).__name__}."
                    )
                if key < 0 or key >= len(data):
                    raise IndexError(f"List index {key} out of range in Arr.set().")
                data[key] = value
                return data

        segments = _split_dot_path_for_write(key, method="set")
        current: Any = data
        for seg in segments[:-1]:
            if isinstance(current, MutableMapping):
                existing = current.get(seg, _MISSING)
                if existing is _MISSING:
                    nxt: builtins.dict[str, Any] = {}
                    current[seg] = nxt
                    current = nxt
                elif isinstance(existing, MutableMapping) or _is_mutable_list_like(
                    existing
                ):
                    current = existing
                elif isinstance(existing, Mapping) or _is_non_string_sequence(existing):
                    raise TypeError(
                        f"Arr.set() cannot traverse into immutable {type(existing).__name__} at segment {seg!r}."
                    )
                else:
                    nxt_scalar: builtins.dict[str, Any] = {}
                    current[seg] = nxt_scalar
                    current = nxt_scalar
            elif _is_mutable_list_like(current):
                idx = _parse_str_seq_index_for_write(
                    seg, len(current), method="set", label="segment"
                )
                existing_item = current[idx]
                if isinstance(existing_item, MutableMapping) or _is_mutable_list_like(
                    existing_item
                ):
                    current = existing_item
                elif isinstance(existing_item, Mapping) or _is_non_string_sequence(
                    existing_item
                ):
                    raise TypeError(
                        f"Arr.set() cannot traverse into immutable {type(existing_item).__name__} at segment {seg!r}."
                    )
                else:
                    nxt_item: builtins.dict[str, Any] = {}
                    current[idx] = nxt_item
                    current = nxt_item
            else:
                raise TypeError(
                    f"Arr.set() cannot traverse into {type(current).__name__}."
                )

        leaf = segments[-1]
        if isinstance(current, MutableMapping):
            current[leaf] = value
            return data
        if _is_mutable_list_like(current):
            leaf_idx = _parse_str_seq_index_for_write(
                leaf, len(current), method="set", label="leaf segment"
            )
            current[leaf_idx] = value
            return data
        raise TypeError(f"Arr.set() cannot assign into {type(current).__name__}.")

    @overload
    @classmethod
    def forget[D: MutableMapping[Any, Any]](cls, data: D, keys: Any) -> D: ...

    @overload
    @classmethod
    def forget[L: MutableSequence[Any]](cls, data: L, keys: Any) -> L: ...

    @classmethod
    def forget(
        cls,
        data: MutableMapping[Any, Any] | MutableSequence[Any],
        keys: Any,
    ) -> MutableMapping[Any, Any] | MutableSequence[Any]:
        """Remove one or more dot-notation keys/indices in place from ``data``."""
        _require_mutable_container(data, method="forget")
        _apply_forget(data, keys)
        return data

    @classmethod
    def pull(
        cls,
        data: MutableMapping[Any, Any] | MutableSequence[Any],
        key: Any,
        default: Any = None,
    ) -> Any:
        """Retrieve and remove a dot-notation key/index in place, or return ``default``."""
        _require_mutable_container(data, method="pull")
        return _pull_single(data, key, default)

    @overload
    @classmethod
    def push[D: MutableMapping[Any, Any]](
        cls, data: D, key: Any, *values: Any
    ) -> D: ...

    @overload
    @classmethod
    def push[L: MutableSequence[Any]](cls, data: L, key: Any, *values: Any) -> L: ...

    @classmethod
    def push(
        cls,
        data: MutableMapping[Any, Any] | MutableSequence[Any],
        key: Any,
        *values: Any,
    ) -> MutableMapping[Any, Any] | MutableSequence[Any]:
        """
        Append value(s) to a list located by dot notation, creating missing
        intermediate dicts and leaf lists as needed.
        """
        _require_mutable_container(data, method="push")
        if key is None:
            if _is_mutable_list_like(data):
                data.extend(values)
                return data
            raise TypeError("Arr.push() with key=None requires a mutable list.")

        if not isinstance(key, str):
            if isinstance(data, MutableMapping):
                existing = data.get(key, _MISSING)
                if existing is _MISSING:
                    data[key] = builtins.list(values)
                elif _is_mutable_list_like(existing):
                    existing.extend(values)
                else:
                    raise TypeError(
                        f"Cannot push to key {key!r}: existing value is {type(existing).__name__}, expected list."
                    )
                return data
            if not _is_int_index(key):
                raise TypeError(
                    f"Arr.push() requires a non-negative integer index for list, got {type(key).__name__}."
                )
            if key < 0 or key >= len(data):
                raise IndexError(f"List index {key} out of range in Arr.push().")
            target_item = data[key]
            if not _is_mutable_list_like(target_item):
                raise TypeError(
                    f"Cannot push to index {key}: existing value is {type(target_item).__name__}, expected list."
                )
            target_item.extend(values)
            return data

        segments = _split_dot_path_for_write(key, method="push")
        current: Any = data
        for seg in segments[:-1]:
            if isinstance(current, MutableMapping):
                existing = current.get(seg, _MISSING)
                if existing is _MISSING:
                    nxt: builtins.dict[str, Any] = {}
                    current[seg] = nxt
                    current = nxt
                elif isinstance(existing, MutableMapping) or _is_mutable_list_like(
                    existing
                ):
                    current = existing
                else:
                    raise TypeError(
                        f"Cannot traverse key {key!r} in Arr.push(): intermediate {seg!r} is {type(existing).__name__}."
                    )
            elif _is_mutable_list_like(current):
                idx = _parse_str_seq_index_for_write(
                    seg, len(current), method="push", label="segment"
                )
                current = current[idx]
            else:
                raise TypeError(
                    f"Arr.push() cannot traverse into {type(current).__name__}."
                )

        leaf = segments[-1]
        if isinstance(current, MutableMapping):
            existing_leaf = current.get(leaf, _MISSING)
            if existing_leaf is _MISSING:
                current[leaf] = builtins.list(values)
            elif _is_mutable_list_like(existing_leaf):
                existing_leaf.extend(values)
            else:
                raise TypeError(
                    f"Cannot push to key {key!r}: existing value is {type(existing_leaf).__name__}, expected list."
                )
            return data

        if _is_mutable_list_like(current):
            leaf_idx = _parse_str_seq_index_for_write(
                leaf, len(current), method="push", label="leaf segment"
            )
            existing_slot = current[leaf_idx]
            if not _is_mutable_list_like(existing_slot):
                raise TypeError(
                    f"Cannot push to key {key!r}: existing value is {type(existing_slot).__name__}, expected list."
                )
            existing_slot.extend(values)
            return data

        raise TypeError(f"Arr.push() cannot push into {type(current).__name__}.")

    @overload
    @classmethod
    def collapse[T](
        cls,
        values: Sequence[Sequence[T] | AbstractSet[T] | Iterator[T] | ValuesView[T]]
        | Iterator[Sequence[T] | AbstractSet[T] | Iterator[T] | ValuesView[T]],
    ) -> builtins.list[T]: ...

    @overload
    @classmethod
    def collapse[K, V](
        cls,
        values: Mapping[Any, Mapping[K, V]],
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def collapse[K, V](
        cls,
        values: Sequence[Mapping[K, V]] | Iterator[Mapping[K, V]],
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def collapse[T](
        cls,
        values: Mapping[
            Any, Sequence[T] | AbstractSet[T] | Iterator[T] | ValuesView[T]
        ],
    ) -> builtins.list[T]: ...

    @overload
    @classmethod
    def collapse(
        cls, values: Iterable[Any]
    ) -> builtins.list[Any] | builtins.dict[Any, Any]: ...

    @classmethod
    def collapse(
        cls, values: Iterable[Any]
    ) -> builtins.list[Any] | builtins.dict[Any, Any]:
        """
        Collapse one level of nested iterables into a ``list`` or mappings into a ``dict``.

        Scalar items (including ``str`` and ``bytes``) are skipped. Mixing
        mappings and non-string iterables in the same call raises ``TypeError``.
        """
        _require_iterable_or_mapping(values, method="collapse")
        is_outer_mapping = isinstance(values, Mapping)
        source = values.values() if isinstance(values, Mapping) else values

        mode: Literal["dict", "list"] | None = None
        dict_out: builtins.dict[Any, Any] = {}
        list_out: builtins.list[Any] = []

        for item in source:
            if isinstance(item, Mapping):
                if mode == "list":
                    raise TypeError(
                        "Arr.collapse() cannot mix mapping and sequence items in the same call."
                    )
                mode = "dict"
                dict_out.update(item)
            elif _is_non_string_iterable(item):
                if mode == "dict":
                    raise TypeError(
                        "Arr.collapse() cannot mix mapping and sequence items in the same call."
                    )
                mode = "list"
                list_out.extend(item)

        if mode == "dict":
            return dict_out
        if mode == "list":
            return list_out
        return {} if is_outer_mapping else []

    @overload
    @classmethod
    def cross_join(cls) -> builtins.list[builtins.list[Any]]: ...

    @overload
    @classmethod
    def cross_join[K, V](
        cls,
        first: Mapping[K, V],
        /,
        *others: Mapping[K, V],
    ) -> builtins.list[builtins.dict[K, V]]: ...

    @overload
    @classmethod
    def cross_join(
        cls,
        first: Mapping[Any, Any],
        /,
        *others: Mapping[Any, Any],
    ) -> builtins.list[builtins.dict[Any, Any]]: ...

    @overload
    @classmethod
    def cross_join[A](
        cls,
        first: Sequence[A] | AbstractSet[A] | Iterator[A] | ValuesView[A],
        /,
    ) -> builtins.list[builtins.list[A]]: ...

    @overload
    @classmethod
    def cross_join[A, B](
        cls,
        first: Sequence[A] | AbstractSet[A] | Iterator[A] | ValuesView[A],
        second: Sequence[B] | AbstractSet[B] | Iterator[B] | ValuesView[B],
        /,
    ) -> builtins.list[builtins.list[A | B]]: ...

    @overload
    @classmethod
    def cross_join[A, B, C](
        cls,
        first: Sequence[A] | AbstractSet[A] | Iterator[A] | ValuesView[A],
        second: Sequence[B] | AbstractSet[B] | Iterator[B] | ValuesView[B],
        third: Sequence[C] | AbstractSet[C] | Iterator[C] | ValuesView[C],
        /,
    ) -> builtins.list[builtins.list[A | B | C]]: ...

    @overload
    @classmethod
    def cross_join(
        cls,
        first: Sequence[Any] | AbstractSet[Any] | Iterator[Any] | ValuesView[Any],
        /,
        *others: Sequence[Any] | AbstractSet[Any] | Iterator[Any] | ValuesView[Any],
    ) -> builtins.list[builtins.list[Any]]: ...

    @overload
    @classmethod
    def cross_join(
        cls,
        first: Iterable[Any],
        /,
        *others: Iterable[Any],
    ) -> builtins.list[builtins.list[Any]] | builtins.list[builtins.dict[Any, Any]]: ...

    @classmethod
    def cross_join(
        cls, *arrays: Any
    ) -> builtins.list[builtins.list[Any]] | builtins.list[builtins.dict[Any, Any]]:
        """
        Return the Cartesian product across sequences (``list[list]``) or mappings (``list[dict]``).

        Mixing mappings and sequences raises ``TypeError``. Passing no arguments
        returns ``[[]]``; any empty container input yields ``[]``.
        """
        if not arrays:
            return [[]]

        all_mappings = True
        all_iterables = True
        for arr in arrays:
            if isinstance(arr, Mapping):
                all_iterables = False
            elif _is_non_string_iterable(arr):
                all_mappings = False
            else:
                raise TypeError(
                    f"Arr.cross_join() expects mappings or non-string iterables, got {type(arr).__name__}."
                )

        if not all_mappings and not all_iterables:
            raise TypeError("Arr.cross_join() cannot mix mappings and sequences.")

        if all_mappings:
            if any(len(m) == 0 for m in arrays):
                return []
            item_groups = [builtins.list(m.items()) for m in arrays]
            result_dicts: builtins.list[builtins.dict[Any, Any]] = []
            for combo in itertools.product(*item_groups):
                merged: builtins.dict[Any, Any] = {}
                for k, v in combo:
                    merged[k] = v
                result_dicts.append(merged)
            return result_dicts

        return [builtins.list(combo) for combo in itertools.product(*arrays)]

    @classmethod
    def divide[K, V](
        cls, data: Mapping[K, V]
    ) -> tuple[builtins.list[K], builtins.list[V]]:
        """Split a mapping into ``(keys_list, values_list)`` preserving insertion order."""
        if not isinstance(data, Mapping):
            raise TypeError(
                f"Arr.divide() expects a Mapping, got {type(data).__name__}."
            )
        return (builtins.list(data.keys()), builtins.list(data.values()))

    @classmethod
    def flatten(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        depth: float | None = None,
    ) -> builtins.list[Any]:
        """
        Flatten nested mappings and non-string iterables up to ``depth`` levels.

        ``depth=None`` or ``math.inf`` flattens completely, ``depth=0`` returns
        top-level values without recursing, and circular references raise
        ``ValueError``. Negative, boolean, or non-infinite float depths raise.
        """
        _require_iterable_or_mapping(data, method="flatten")

        resolved_depth: float
        if depth is None:
            resolved_depth = math.inf
        elif isinstance(depth, bool):
            raise TypeError("Arr.flatten() depth cannot be a bool.")
        elif isinstance(depth, int):
            if depth < 0:
                raise ValueError("Arr.flatten() depth must be non-negative.")
            resolved_depth = depth
        elif isinstance(depth, float):
            if not math.isinf(depth) or depth < 0:
                raise ValueError("Arr.flatten() float depth must be math.inf or None.")
            resolved_depth = math.inf
        else:
            raise TypeError(
                f"Arr.flatten() depth must be int, math.inf, or None, got {type(depth).__name__}."
            )

        result: builtins.list[Any] = []
        _flatten_into(data, resolved_depth, result)
        return result

    @overload
    @classmethod
    def only[K, V](cls, data: Mapping[K, V], keys: Any) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def only[T](cls, data: Sequence[T], keys: Any) -> builtins.list[T]: ...

    @classmethod
    def only(
        cls,
        data: Mapping[Any, Any] | Sequence[Any],
        keys: Any,
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """Return a new dict or list containing only the specified keys/indices."""
        if isinstance(data, Mapping):
            key_set: builtins.set[Any] = builtins.set()
            for key in _normalize_keys_list(keys):
                try:
                    key_set.add(key)
                except TypeError:
                    continue
            if not key_set:
                return {}
            return {k: v for k, v in data.items() if k in key_set}

        if _is_non_string_sequence(data):
            allowed: builtins.set[int] = builtins.set()
            for key in _normalize_keys_list(keys):
                idx = _parse_seq_index(key, len(data), allow_str_digits=False)
                if idx is not None:
                    allowed.add(idx)
            return [v for i, v in enumerate(data) if i in allowed]

        raise TypeError(
            f"Arr.only() expects a Mapping or non-string Sequence, got {type(data).__name__}."
        )

    @overload
    @classmethod
    def except_[K, V](cls, data: Mapping[K, V], keys: Any) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def except_[T](cls, data: Sequence[T], keys: Any) -> builtins.list[T]: ...

    @classmethod
    def except_(
        cls,
        data: Mapping[Any, Any] | Sequence[Any],
        keys: Any,
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """
        Return a new dict or list excluding ``keys`` without mutating ``data``.

        Dot-notation paths use copy-on-write cloning along touched branches and
        remove sibling list indices in descending order.
        """
        if isinstance(data, Mapping):
            key_list = _normalize_keys_list(keys)
            if not key_list:
                return builtins.dict(data)
            has_nested = False
            for k in key_list:
                if isinstance(k, str) and "." in k:
                    try:
                        exists_literal = k in data
                    except TypeError:
                        exists_literal = False
                    if not exists_literal:
                        has_nested = True
                        break
            if not has_nested:
                excluded_keys: builtins.set[Any] = builtins.set()
                for key in key_list:
                    try:
                        excluded_keys.add(key)
                    except TypeError:
                        continue
                if not excluded_keys:
                    return builtins.dict(data)
                return {k: v for k, v in data.items() if k not in excluded_keys}

            return _cow_forget_many(data, key_list)

        if _is_non_string_sequence(data):
            key_list = _normalize_keys_list(keys)
            if not key_list:
                return builtins.list(data)
            if any(isinstance(k, str) and "." in k for k in key_list):
                return _cow_forget_many(data, key_list)
            excluded: builtins.set[int] = builtins.set()
            for key in key_list:
                idx = _parse_seq_index(key, len(data), allow_str_digits=True)
                if idx is not None:
                    excluded.add(idx)
            return [v for i, v in enumerate(data) if i not in excluded]

        raise TypeError(
            f"Arr.except_() expects a Mapping or non-string Sequence, got {type(data).__name__}."
        )

    @overload
    @classmethod
    def except_values[K, V](
        cls,
        data: Mapping[K, V],
        values: Any,
        *,
        strict: bool = False,
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def except_values[T](
        cls,
        data: Sequence[T] | AbstractSet[T] | Iterator[T] | ValuesView[T],
        values: Any,
        *,
        strict: bool = False,
    ) -> builtins.list[T]: ...

    @classmethod
    def except_values(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        values: Any,
        *,
        strict: bool = False,
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """Return a new dict or list with the specified values removed."""
        _require_iterable_or_mapping(data, method="except_values")
        if not isinstance(strict, bool):
            raise TypeError("Arr.except_values() strict parameter must be a bool.")

        excluded_items = (
            values
            if _is_non_string_iterable(values) and not isinstance(values, Mapping)
            else [values]
        )
        tracker = _ValueTracker(strict=strict)
        for item in excluded_items:
            tracker.add(item)

        if isinstance(data, Mapping):
            return {k: v for k, v in data.items() if not tracker.contains(v)}
        return [v for v in data if not tracker.contains(v)]

    @overload
    @classmethod
    def where_not_null[K, V](
        cls, data: Mapping[K, V | None]
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def where_not_null[T](
        cls,
        data: Sequence[T | None]
        | AbstractSet[T | None]
        | Iterator[T | None]
        | ValuesView[T | None],
    ) -> builtins.list[T]: ...

    @classmethod
    def where_not_null(
        cls, data: Mapping[Any, Any] | Iterable[Any]
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """Remove all ``None`` values from a mapping or iterable while keeping falsy scalars."""
        _require_iterable_or_mapping(data, method="where_not_null")
        if isinstance(data, Mapping):
            return {k: v for k, v in data.items() if v is not None}
        return [v for v in data if v is not None]

    @overload
    @classmethod
    def pluck(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        value: Any,
        key: None = None,
    ) -> builtins.list[Any]: ...

    @overload
    @classmethod
    def pluck(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        value: Any,
        key: Any,
    ) -> builtins.dict[Any, Any]: ...

    @classmethod
    def pluck(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        value: Any,
        key: Any = None,
    ) -> builtins.list[Any] | builtins.dict[Any, Any]:
        """
        Extract nested dot-path values into a ``list`` or keyed ``dict``.

        Missing paths resolve to ``None``. When ``key`` is given, later records
        with duplicate keys (including duplicate ``None`` keys) overwrite earlier
        entries. Supports ``*`` wildcards, explicit segment lists, ``Model``,
        ``BaseSchema``, and standard Python objects (blocking ``_``-prefixed
        private attributes).
        """
        _require_iterable_or_mapping(data, method="pluck")
        value_segs, value_literal = _parse_pluck_segments(value, method="pluck")
        key_segs, key_literal = (
            _parse_pluck_segments(key, method="pluck")
            if key is not None
            else (None, None)
        )
        items = data.values() if isinstance(data, Mapping) else data

        if key_segs is None:
            return [
                _pluck_extract(item, value_segs, literal_key=value_literal)
                for item in items
            ]

        out: builtins.dict[Any, Any] = {}
        for item in items:
            item_key = _pluck_extract(item, key_segs, literal_key=key_literal)
            item_val = _pluck_extract(item, value_segs, literal_key=value_literal)
            out[item_key] = item_val
        return out

    @overload
    @classmethod
    def select[K](
        cls, data: Mapping[K, Any], keys: Any
    ) -> builtins.dict[K, builtins.dict[Any, Any]]: ...

    @overload
    @classmethod
    def select(
        cls,
        data: Sequence[Any] | AbstractSet[Any] | Iterator[Any] | ValuesView[Any],
        keys: Any,
    ) -> builtins.list[builtins.dict[Any, Any]]: ...

    @classmethod
    def select(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        keys: Any,
    ) -> (
        builtins.dict[Any, builtins.dict[Any, Any]]
        | builtins.list[builtins.dict[Any, Any]]
    ):
        """Project only the existing specified keys from each item in ``data``."""
        _require_iterable_or_mapping(data, method="select")
        selected_keys = _normalize_keys_list(keys)

        def _project(item: Any) -> builtins.dict[Any, Any]:
            projected: builtins.dict[Any, Any] = {}
            for k in selected_keys:
                val = _resolve_object_or_container_step(item, k)
                if val is not _MISSING:
                    projected[k] = val
            return projected

        if isinstance(data, Mapping):
            return {outer_k: _project(item) for outer_k, item in data.items()}
        return [_project(item) for item in data]

    @overload
    @classmethod
    def wrap[T](cls, value: builtins.list[T] | None) -> builtins.list[T]: ...

    @overload
    @classmethod
    def wrap[T](cls, value: T | None) -> builtins.list[T]: ...

    @classmethod
    def wrap(cls, value: Any) -> builtins.list[Any]:
        """Wrap ``value`` in a list (``None`` -> ``[]``, existing ``list`` returned unchanged)."""
        if value is None:
            return []
        if isinstance(value, builtins.list):
            return value
        return [value]

    @overload
    @classmethod
    def every[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any],
    ) -> bool: ...

    @overload
    @classmethod
    def every[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
    ) -> bool: ...

    @overload
    @classmethod
    def every[V](
        cls,
        data: Iterable[V],
        callback: Callable[[V], Any],
    ) -> bool: ...

    @overload
    @classmethod
    def every[V](
        cls,
        data: Iterable[V],
        callback: Callable[[V, int], Any],
    ) -> bool: ...

    @classmethod
    def every(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any],
    ) -> bool:
        """Return True iff every element in ``data`` passes ``callback``."""
        _require_iterable_or_mapping(data, method="every")
        arity = _resolve_callback_arity(callback, method="every")
        for key, value in _iter_kv(data):
            if not _invoke_callback(callback, arity, value, key):
                return False
        return True

    @overload
    @classmethod
    def some[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any],
    ) -> bool: ...

    @overload
    @classmethod
    def some[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
    ) -> bool: ...

    @overload
    @classmethod
    def some[V](
        cls,
        data: Iterable[V],
        callback: Callable[[V], Any],
    ) -> bool: ...

    @overload
    @classmethod
    def some[V](
        cls,
        data: Iterable[V],
        callback: Callable[[V, int], Any],
    ) -> bool: ...

    @classmethod
    def some(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any],
    ) -> bool:
        """Return True iff at least one element in ``data`` passes ``callback``."""
        _require_iterable_or_mapping(data, method="some")
        arity = _resolve_callback_arity(callback, method="some")
        for key, value in _iter_kv(data):
            if _invoke_callback(callback, arity, value, key):
                return True
        return False

    @overload
    @classmethod
    def first[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V], Any] | None = None,
    ) -> V | None: ...

    @overload
    @classmethod
    def first[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V, int], Any],
    ) -> V | None: ...

    @overload
    @classmethod
    def first[V, D](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        *,
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def first[V, D](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V], Any] | None,
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def first[V, D](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V, int], Any],
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def first[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any] | None = None,
    ) -> V | None: ...

    @overload
    @classmethod
    def first[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
    ) -> V | None: ...

    @overload
    @classmethod
    def first[K, V, D](
        cls,
        data: Mapping[K, V],
        *,
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def first[K, V, D](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any] | None,
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def first[K, V, D](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
        default: D,
    ) -> V | D: ...

    @classmethod
    def first(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any] | None = None,
        default: Any = None,
    ) -> Any:
        """Return the first element matching ``callback`` (or the first value), else ``default``."""
        _require_iterable_or_mapping(data, method="first")
        if callback is None:
            values = data.values() if isinstance(data, Mapping) else data
            return next(iter(values), default)

        arity = _resolve_callback_arity(callback, method="first")
        for key, value in _iter_kv(data):
            if _invoke_callback(callback, arity, value, key):
                return value
        return default

    @overload
    @classmethod
    def last[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V], Any] | None = None,
    ) -> V | None: ...

    @overload
    @classmethod
    def last[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V, int], Any],
    ) -> V | None: ...

    @overload
    @classmethod
    def last[V, D](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        *,
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def last[V, D](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V], Any] | None,
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def last[V, D](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V, int], Any],
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def last[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any] | None = None,
    ) -> V | None: ...

    @overload
    @classmethod
    def last[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
    ) -> V | None: ...

    @overload
    @classmethod
    def last[K, V, D](
        cls,
        data: Mapping[K, V],
        *,
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def last[K, V, D](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any] | None,
        default: D,
    ) -> V | D: ...

    @overload
    @classmethod
    def last[K, V, D](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
        default: D,
    ) -> V | D: ...

    @classmethod
    def last(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any] | None = None,
        default: Any = None,
    ) -> Any:
        """Return the last element matching ``callback`` (or the last value), else ``default``."""
        _require_iterable_or_mapping(data, method="last")
        if callback is None:
            if isinstance(data, Mapping):
                if isinstance(data, Reversible):
                    last_key = next(reversed(data), _MISSING)
                    return default if last_key is _MISSING else data[last_key]
                tail = deque(data.values(), maxlen=1)
                return tail[0] if tail else default
            if _is_non_string_sequence(data):
                return data[-1] if data else default
            tail_iter = deque(data, maxlen=1)
            return tail_iter[0] if tail_iter else default

        arity = _resolve_callback_arity(callback, method="last")
        if _is_non_string_sequence(data):
            for idx in range(len(data) - 1, -1, -1):
                value = data[idx]
                if _invoke_callback(callback, arity, value, idx):
                    return value
            return default

        if isinstance(data, Mapping):
            if isinstance(data, Reversible):
                for k in reversed(data):
                    v = data[k]
                    if _invoke_callback(callback, arity, v, k):
                        return v
                return default
            matched_map: Any = _MISSING
            for k, v in data.items():
                if _invoke_callback(callback, arity, v, k):
                    matched_map = v
            return default if matched_map is _MISSING else matched_map

        matched: Any = _MISSING
        for idx, value in enumerate(data):
            if _invoke_callback(callback, arity, value, idx):
                matched = value
        return default if matched is _MISSING else matched

    @overload
    @classmethod
    def map[K, V, R](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], R],
    ) -> builtins.dict[K, R]: ...

    @overload
    @classmethod
    def map[K, V, R](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], R],
    ) -> builtins.dict[K, R]: ...

    @overload
    @classmethod
    def map[V, R](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V], R],
    ) -> builtins.list[R]: ...

    @overload
    @classmethod
    def map[V, R](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V, int], R],
    ) -> builtins.list[R]: ...

    @classmethod
    def map(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any],
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """Map values using ``callback(value)`` or ``callback(value, key)``, preserving dict keys."""
        _require_iterable_or_mapping(data, method="map")
        arity = _resolve_callback_arity(callback, method="map")
        if isinstance(data, Mapping):
            return {k: _invoke_callback(callback, arity, v, k) for k, v in data.items()}
        return [_invoke_callback(callback, arity, v, idx) for idx, v in enumerate(data)]

    @overload
    @classmethod
    def map_spread[K, R](
        cls, data: Mapping[K, tuple[()]], callback: Callable[[], R]
    ) -> builtins.dict[K, R]: ...

    @overload
    @classmethod
    def map_spread[K, A, R](
        cls, data: Mapping[K, tuple[A]], callback: Callable[[A], R]
    ) -> builtins.dict[K, R]: ...

    @overload
    @classmethod
    def map_spread[K, A, B, R](
        cls, data: Mapping[K, tuple[A, B]], callback: Callable[[A, B], R]
    ) -> builtins.dict[K, R]: ...

    @overload
    @classmethod
    def map_spread[K, A, B, C, R](
        cls, data: Mapping[K, tuple[A, B, C]], callback: Callable[[A, B, C], R]
    ) -> builtins.dict[K, R]: ...

    @overload
    @classmethod
    def map_spread[K, A, B, C, D, R](
        cls, data: Mapping[K, tuple[A, B, C, D]], callback: Callable[[A, B, C, D], R]
    ) -> builtins.dict[K, R]: ...

    @overload
    @classmethod
    def map_spread[K, A, B, C, D, E, R](
        cls,
        data: Mapping[K, tuple[A, B, C, D, E]],
        callback: Callable[[A, B, C, D, E], R],
    ) -> builtins.dict[K, R]: ...

    @overload
    @classmethod
    def map_spread[K, R](
        cls,
        data: Mapping[
            K,
            MutableSequence[Any]
            | Mapping[Any, Any]
            | AbstractSet[Any]
            | Iterator[Any]
            | ValuesView[Any],
        ],
        callback: Callable[..., R],
    ) -> builtins.dict[K, R]: ...

    @overload
    @classmethod
    def map_spread[R](
        cls,
        data: (
            Sequence[tuple[()]]
            | AbstractSet[tuple[()]]
            | Iterator[tuple[()]]
            | ValuesView[tuple[()]]
        ),
        callback: Callable[[], R],
    ) -> builtins.list[R]: ...

    @overload
    @classmethod
    def map_spread[A, R](
        cls,
        data: (
            Sequence[tuple[A]]
            | AbstractSet[tuple[A]]
            | Iterator[tuple[A]]
            | ValuesView[tuple[A]]
        ),
        callback: Callable[[A], R],
    ) -> builtins.list[R]: ...

    @overload
    @classmethod
    def map_spread[A, B, R](
        cls,
        data: (
            Sequence[tuple[A, B]]
            | AbstractSet[tuple[A, B]]
            | Iterator[tuple[A, B]]
            | ValuesView[tuple[A, B]]
        ),
        callback: Callable[[A, B], R],
    ) -> builtins.list[R]: ...

    @overload
    @classmethod
    def map_spread[A, B, C, R](
        cls,
        data: (
            Sequence[tuple[A, B, C]]
            | AbstractSet[tuple[A, B, C]]
            | Iterator[tuple[A, B, C]]
            | ValuesView[tuple[A, B, C]]
        ),
        callback: Callable[[A, B, C], R],
    ) -> builtins.list[R]: ...

    @overload
    @classmethod
    def map_spread[A, B, C, D, R](
        cls,
        data: (
            Sequence[tuple[A, B, C, D]]
            | AbstractSet[tuple[A, B, C, D]]
            | Iterator[tuple[A, B, C, D]]
            | ValuesView[tuple[A, B, C, D]]
        ),
        callback: Callable[[A, B, C, D], R],
    ) -> builtins.list[R]: ...

    @overload
    @classmethod
    def map_spread[A, B, C, D, E, R](
        cls,
        data: (
            Sequence[tuple[A, B, C, D, E]]
            | AbstractSet[tuple[A, B, C, D, E]]
            | Iterator[tuple[A, B, C, D, E]]
            | ValuesView[tuple[A, B, C, D, E]]
        ),
        callback: Callable[[A, B, C, D, E], R],
    ) -> builtins.list[R]: ...

    @overload
    @classmethod
    def map_spread[R](
        cls,
        data: (
            Sequence[
                MutableSequence[Any]
                | Mapping[Any, Any]
                | AbstractSet[Any]
                | Iterator[Any]
                | ValuesView[Any]
            ]
            | AbstractSet[MutableSequence[Any] | AbstractSet[Any]]
            | Iterator[
                MutableSequence[Any]
                | Mapping[Any, Any]
                | AbstractSet[Any]
                | Iterator[Any]
                | ValuesView[Any]
            ]
            | ValuesView[
                MutableSequence[Any]
                | Mapping[Any, Any]
                | AbstractSet[Any]
                | Iterator[Any]
                | ValuesView[Any]
            ]
        ),
        callback: Callable[..., R],
    ) -> builtins.list[R]: ...

    @classmethod
    def map_spread(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any],
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """Unpack each nested sequence (``*item``) or mapping (``**item``) into ``callback``."""
        _require_iterable_or_mapping(data, method="map_spread")
        if not callable(callback):
            raise TypeError(
                f"Arr.map_spread() expects a callable callback, got {type(callback).__name__}."
            )
        if _is_async_callable(callback):
            raise TypeError(
                "Arr.map_spread() does not support async callbacks; use a synchronous callable."
            )

        def _call_spread(chunk: Any) -> Any:
            if isinstance(chunk, Mapping):
                return callback(**chunk)
            if _is_non_string_iterable(chunk):
                return callback(*chunk)
            raise TypeError(
                f"Arr.map_spread() expects each nested item to be a sequence or mapping, got {type(chunk).__name__}."
            )

        if isinstance(data, Mapping):
            return {k: _call_spread(chunk) for k, chunk in data.items()}
        return [_call_spread(chunk) for chunk in data]

    @overload
    @classmethod
    def reject[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any],
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def reject[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def reject[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V], Any],
    ) -> builtins.list[V]: ...

    @overload
    @classmethod
    def reject[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V, int], Any],
    ) -> builtins.list[V]: ...

    @classmethod
    def reject(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any],
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """Return a new dict or list removing items where ``callback`` returns truthy."""
        _require_iterable_or_mapping(data, method="reject")
        arity = _resolve_callback_arity(callback, method="reject")
        if isinstance(data, Mapping):
            return {
                k: v
                for k, v in data.items()
                if not _invoke_callback(callback, arity, v, k)
            }
        return [
            v
            for idx, v in enumerate(data)
            if not _invoke_callback(callback, arity, v, idx)
        ]

    @overload
    @classmethod
    def partition[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any],
    ) -> tuple[builtins.dict[K, V], builtins.dict[K, V]]: ...

    @overload
    @classmethod
    def partition[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
    ) -> tuple[builtins.dict[K, V], builtins.dict[K, V]]: ...

    @overload
    @classmethod
    def partition[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V], Any],
    ) -> tuple[builtins.list[V], builtins.list[V]]: ...

    @overload
    @classmethod
    def partition[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V, int], Any],
    ) -> tuple[builtins.list[V], builtins.list[V]]: ...

    @classmethod
    def partition(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any],
    ) -> (
        tuple[builtins.dict[Any, Any], builtins.dict[Any, Any]]
        | tuple[builtins.list[Any], builtins.list[Any]]
    ):
        """Split ``data`` into ``(passed, failed)`` according to ``callback``."""
        _require_iterable_or_mapping(data, method="partition")
        arity = _resolve_callback_arity(callback, method="partition")
        if isinstance(data, Mapping):
            passed_d: builtins.dict[Any, Any] = {}
            failed_d: builtins.dict[Any, Any] = {}
            for k, v in data.items():
                if _invoke_callback(callback, arity, v, k):
                    passed_d[k] = v
                else:
                    failed_d[k] = v
            return (passed_d, failed_d)

        passed_l: builtins.list[Any] = []
        failed_l: builtins.list[Any] = []
        for idx, v in enumerate(data):
            if _invoke_callback(callback, arity, v, idx):
                passed_l.append(v)
            else:
                failed_l.append(v)
        return (passed_l, failed_l)

    @classmethod
    def _sort_impl(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any] | str | None,
        *,
        reverse: bool,
        method: str,
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        _require_iterable_or_mapping(data, method=method)

        if callback is None:
            if isinstance(data, Mapping):
                return builtins.dict(
                    sorted(data.items(), key=lambda pair: pair[1], reverse=reverse)
                )
            return sorted(data, reverse=reverse)

        if isinstance(callback, str):
            segs, literal = _parse_pluck_segments(callback, method=method)
            if isinstance(data, Mapping):
                return builtins.dict(
                    sorted(
                        data.items(),
                        key=lambda pair: _pluck_extract(
                            pair[1], segs, literal_key=literal
                        ),
                        reverse=reverse,
                    )
                )
            return sorted(
                data,
                key=lambda v: _pluck_extract(v, segs, literal_key=literal),
                reverse=reverse,
            )

        if not callable(callback):
            raise TypeError(
                f"Arr.{method}() callback must be None, a dot-path str, or a callable, got {type(callback).__name__}."
            )

        arity = _resolve_callback_arity(callback, method=method)
        if isinstance(data, Mapping):
            return builtins.dict(
                sorted(
                    data.items(),
                    key=lambda pair: _invoke_callback(
                        callback, arity, pair[1], pair[0]
                    ),
                    reverse=reverse,
                )
            )
        if arity == 2:
            indexed = sorted(
                enumerate(data),
                key=lambda pair: callback(pair[1], pair[0]),
                reverse=reverse,
            )
            return [v for _, v in indexed]
        return sorted(data, key=callback, reverse=reverse)

    @overload
    @classmethod
    def sort[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any] | str | None = None,
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def sort[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def sort[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V], Any] | str | None = None,
    ) -> builtins.list[V]: ...

    @overload
    @classmethod
    def sort[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V, int], Any],
    ) -> builtins.list[V]: ...

    @classmethod
    def sort(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any] | str | None = None,
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """
        Return a new stably value-sorted ``dict`` (preserving keys) or ``list``.

        Raises ``TypeError`` explicitly on incomparable values (such as mixed
        ``int``/``str`` or unguarded ``None`` values).
        """
        return cls._sort_impl(data, callback, reverse=False, method="sort")

    @overload
    @classmethod
    def sort_desc[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V], Any] | str | None = None,
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def sort_desc[K, V](
        cls,
        data: Mapping[K, V],
        callback: Callable[[V, K], Any],
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def sort_desc[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V], Any] | str | None = None,
    ) -> builtins.list[V]: ...

    @overload
    @classmethod
    def sort_desc[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        callback: Callable[[V, int], Any],
    ) -> builtins.list[V]: ...

    @classmethod
    def sort_desc(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        callback: Callable[..., Any] | str | None = None,
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """
        Return a new stably value-sorted ``dict`` (preserving keys) or ``list`` in descending order.

        Raises ``TypeError`` explicitly on incomparable values.
        """
        return cls._sort_impl(data, callback, reverse=True, method="sort_desc")

    @overload
    @classmethod
    def take[K, V](cls, data: Mapping[K, V], limit: int) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def take[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        limit: int,
    ) -> builtins.list[V]: ...

    @classmethod
    def take(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        limit: int,
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """Take ``limit`` items from the start (``limit >= 0``) or end (``limit < 0``)."""
        _require_iterable_or_mapping(data, method="take")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError(
                f"Arr.take() limit must be an int, got {type(limit).__name__}."
            )

        if isinstance(data, Mapping):
            if limit == 0:
                return {}
            if limit > 0:
                return builtins.dict(itertools.islice(data.items(), limit))
            if isinstance(data, Reversible):
                tail_keys = builtins.list(itertools.islice(reversed(data), -limit))
                tail_keys.reverse()
                return {k: data[k] for k in tail_keys}
            return builtins.dict(deque(data.items(), maxlen=-limit))

        if limit == 0:
            return []
        if _is_non_string_sequence(data):
            if limit > 0:
                return builtins.list(data[:limit])
            return builtins.list(data[limit:])
        if limit > 0:
            return builtins.list(itertools.islice(data, limit))
        return builtins.list(deque(data, maxlen=-limit))

    @overload
    @classmethod
    def random[K, V](
        cls,
        data: Mapping[K, V],
        number: None = None,
        *,
        preserve_keys: Literal[False] = False,
        seed: float | str | bytes | bytearray | None = None,
    ) -> V: ...

    @overload
    @classmethod
    def random[K, V](
        cls,
        data: Mapping[K, V],
        number: int,
        *,
        preserve_keys: Literal[True],
        seed: float | str | bytes | bytearray | None = None,
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def random[K, V](
        cls,
        data: Mapping[K, V],
        number: int,
        *,
        preserve_keys: Literal[False] = False,
        seed: float | str | bytes | bytearray | None = None,
    ) -> builtins.list[V]: ...

    @overload
    @classmethod
    def random[K, V](
        cls,
        data: Mapping[K, V],
        number: int,
        *,
        preserve_keys: bool,
        seed: float | str | bytes | bytearray | None = None,
    ) -> builtins.dict[K, V] | builtins.list[V]: ...

    @overload
    @classmethod
    def random[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        number: None = None,
        *,
        preserve_keys: Literal[False] = False,
        seed: float | str | bytes | bytearray | None = None,
    ) -> V: ...

    @overload
    @classmethod
    def random[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        number: int,
        *,
        preserve_keys: Literal[False] = False,
        seed: float | str | bytes | bytearray | None = None,
    ) -> builtins.list[V]: ...

    @classmethod
    def random(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        number: int | None = None,
        *,
        preserve_keys: bool = False,
        seed: float | str | bytes | bytearray | None = None,
    ) -> Any:
        """
        Return a single random value when ``number=None``, or ``number`` unique-position items.

        Always returns a ``list`` (or ``dict`` when ``preserve_keys=True`` on a
        mapping) when ``number`` is provided, even if ``number == 1``. Uses an
        isolated ``random.Random(seed)`` instance when seeded (non-cryptographic PRNG).
        """
        _require_iterable_or_mapping(data, method="random")
        if not isinstance(preserve_keys, bool):
            raise TypeError("Arr.random() preserve_keys must be a bool.")

        if isinstance(data, Mapping):
            is_mapping = True
        else:
            is_mapping = False
            if preserve_keys:
                raise TypeError(
                    "Arr.random() preserve_keys=True is only supported for mappings."
                )

        rng = random.Random(seed) if seed is not None else None
        if number is None:
            if preserve_keys:
                raise ValueError(
                    "Arr.random() preserve_keys=True requires number to be specified."
                )
            values = builtins.list(data.values() if isinstance(data, Mapping) else data)
            if not values:
                raise ValueError("Cannot pick a random item from an empty collection.")
            return rng.choice(values) if rng is not None else random.choice(values)

        if isinstance(number, bool) or not isinstance(number, int):
            raise TypeError(
                f"Arr.random() number must be an int or None, got {type(number).__name__}."
            )
        if number < 0:
            raise ValueError("Arr.random() number must be non-negative.")

        items: builtins.list[Any] = (
            builtins.list(data.items())
            if (isinstance(data, Mapping) and preserve_keys)
            else builtins.list(data.values() if isinstance(data, Mapping) else data)
        )
        if number > len(items):
            raise ValueError(
                f"You requested {number} items, but there are only {len(items)} items available."
            )
        if number == 0:
            if is_mapping and preserve_keys:
                empty_dict: builtins.dict[Any, Any] = {}
                return empty_dict
            empty_list: builtins.list[Any] = []
            return empty_list

        sampled = (
            rng.sample(items, number)
            if rng is not None
            else random.sample(items, number)
        )
        if is_mapping and preserve_keys:
            return builtins.dict(sampled)
        return sampled

    @overload
    @classmethod
    def shuffle[K, V](
        cls,
        data: Mapping[K, V],
        *,
        seed: float | str | bytes | bytearray | None = None,
    ) -> builtins.dict[K, V]: ...

    @overload
    @classmethod
    def shuffle[V](
        cls,
        data: Sequence[V] | AbstractSet[V] | Iterator[V] | ValuesView[V],
        *,
        seed: float | str | bytes | bytearray | None = None,
    ) -> builtins.list[V]: ...

    @classmethod
    def shuffle(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        *,
        seed: float | str | bytes | bytearray | None = None,
    ) -> builtins.dict[Any, Any] | builtins.list[Any]:
        """Return a new randomly shuffled copy of ``data`` without mutating the input."""
        _require_iterable_or_mapping(data, method="shuffle")
        rng = random.Random(seed) if seed is not None else None
        if isinstance(data, Mapping):
            items = builtins.list(data.items())
            if rng is not None:
                rng.shuffle(items)
            else:
                random.shuffle(items)
            return builtins.dict(items)

        out = builtins.list(data)
        if rng is not None:
            rng.shuffle(out)
        else:
            random.shuffle(out)
        return out

    @classmethod
    def join(
        cls,
        data: Mapping[Any, Any] | Iterable[Any],
        glue: str,
        final_glue: str | None = None,
    ) -> str:
        """Join elements as strings using ``glue`` and an optional ``final_glue``."""
        _require_iterable_or_mapping(data, method="join")
        if not isinstance(glue, str):
            raise TypeError(
                f"Arr.join() glue must be a str, got {type(glue).__name__}."
            )
        if final_glue is not None and not isinstance(final_glue, str):
            raise TypeError(
                f"Arr.join() final_glue must be a str or None, got {type(final_glue).__name__}."
            )

        raw = data.values() if isinstance(data, Mapping) else data
        items = [str(v) for v in raw]
        if not items:
            return ""
        if len(items) == 1:
            return items[0]
        if final_glue is None:
            return glue.join(items)
        return f"{glue.join(items[:-1])}{final_glue}{items[-1]}"

    @classmethod
    def query(cls, data: Mapping[Any, Any] | Sequence[Any]) -> str:
        """Encode nested mappings/sequences into an RFC 3986 bracketed query string."""
        if not _is_accessible(data):
            raise TypeError(
                f"Arr.query() expects a Mapping or non-string Sequence, got {type(data).__name__}."
            )
        pairs: builtins.list[tuple[str, str]] = []
        _encode_query_pairs(data, pairs)
        return "&".join(f"{k}={v}" for k, v in pairs)


__all__ = ["Arr"]
