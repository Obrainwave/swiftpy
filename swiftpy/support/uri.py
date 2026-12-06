"""
Immutable stdlib-backed ``Uri`` value object for component inspection and query manipulation.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, Final
from urllib.parse import SplitResult, parse_qsl, quote, urlsplit, urlunsplit

_MAX_QUERY_PARAMS: Final[int] = 1_000
_MAX_QUERY_DEPTH: Final[int] = 8
_MAX_URI_LENGTH: Final[int] = 32_768
_DEFAULT_PORTS: Final[dict[str, int]] = {
    "http": 80,
    "https": 443,
    "ws": 80,
    "wss": 443,
}


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _encode_component(text: str) -> str:
    return quote(text, safe="-._~")


def _parse_bracket_key(raw_key: str) -> tuple[str, list[str]]:
    if "[" not in raw_key:
        return raw_key, []
    first_open = raw_key.find("[")
    root = raw_key[:first_open]
    if not root:
        return raw_key, []

    segments: list[str] = []
    idx = first_open
    n = len(raw_key)
    while idx < n:
        if raw_key[idx] != "[":
            return raw_key, []
        close = raw_key.find("]", idx + 1)
        if close == -1:
            return raw_key, []
        segments.append(raw_key[idx + 1 : close])
        idx = close + 1
        if len(segments) > _MAX_QUERY_DEPTH:
            raise ValueError(
                f"Query parameter nesting depth exceeds maximum of {_MAX_QUERY_DEPTH}."
            )
    return root, segments


def _normalize_parsed_containers(node: Any) -> Any:
    if isinstance(node, dict):
        normalized = {k: _normalize_parsed_containers(v) for k, v in node.items()}
        keys = list(normalized.keys())
        if keys and all(k.isascii() and k.isdigit() for k in keys):
            expected = [str(i) for i in range(len(keys))]
            if sorted(keys, key=int) == expected:
                return [normalized[k] for k in expected]
        return normalized
    if isinstance(node, list):
        return [_normalize_parsed_containers(item) for item in node]
    return node


def _query_conflict(key: str) -> ValueError:
    return ValueError(
        f"Conflicting query parameter forms for key {key!r}: a key cannot be both a scalar/list "
        "and a bracketed nested value."
    )


def _append_pair(
    pairs: list[tuple[str, str]],
    key: str,
    value: str,
    length_budget: list[int],
) -> None:
    if len(pairs) >= _MAX_QUERY_PARAMS:
        raise ValueError(
            f"Encoded query parameter count exceeds maximum of {_MAX_QUERY_PARAMS}."
        )
    if len(key) > _MAX_URI_LENGTH or len(value) > _MAX_URI_LENGTH:
        raise ValueError(
            f"Encoded query exceeds maximum URI length of {_MAX_URI_LENGTH} characters."
        )
    encoded_key = _encode_component(key)
    encoded_val = _encode_component(value)
    added_len = len(encoded_key) + len(encoded_val) + 1 + (1 if pairs else 0)
    if length_budget[0] + added_len > _MAX_URI_LENGTH:
        raise ValueError(
            f"Encoded query exceeds maximum URI length of {_MAX_URI_LENGTH} characters."
        )
    length_budget[0] += added_len
    pairs.append((encoded_key, encoded_val))


def _parse_query_string(raw_query: str) -> dict[str, Any]:
    if not raw_query:
        return {}
    try:
        pairs = parse_qsl(
            raw_query,
            keep_blank_values=True,
            max_num_fields=_MAX_QUERY_PARAMS + 1,
        )
    except ValueError as exc:
        raise ValueError(
            f"Query string parameter count exceeds maximum of {_MAX_QUERY_PARAMS}."
        ) from exc
    if len(pairs) > _MAX_QUERY_PARAMS:
        raise ValueError(
            f"Query string parameter count exceeds maximum of {_MAX_QUERY_PARAMS}."
        )

    root_map: dict[str, Any] = {}
    bracket_roots: set[str] = set()
    plain_roots: set[str] = set()
    for raw_key, raw_val in pairs:
        if not raw_key:
            continue
        base, segments = _parse_bracket_key(raw_key)
        if not segments:
            if base in bracket_roots:
                raise _query_conflict(base)
            plain_roots.add(base)
            if base not in root_map:
                root_map[base] = raw_val
            elif isinstance(root_map[base], dict):
                raise _query_conflict(base)
            elif isinstance(root_map[base], list):
                root_map[base].append(raw_val)
            else:
                root_map[base] = [root_map[base], raw_val]
            continue

        if base in plain_roots:
            raise _query_conflict(base)
        bracket_roots.add(base)
        cur: Any = root_map
        parent_key: str | None = base
        for seg_idx, seg in enumerate(segments):
            is_last = seg_idx == len(segments) - 1
            next_is_list = not is_last and segments[seg_idx + 1] == ""

            if parent_key is None:
                if seg == "":
                    if not isinstance(cur, list):
                        raise _query_conflict(base)
                    if is_last:
                        cur.append(raw_val)
                    elif next_is_list:
                        nested_list: list[Any] = []
                        cur.append(nested_list)
                        cur = nested_list
                    else:
                        nested_dict: dict[str, Any] = {}
                        cur.append(nested_dict)
                        cur = nested_dict
                else:
                    if not isinstance(cur, dict):
                        raise _query_conflict(base)
                    if is_last:
                        if isinstance(cur.get(seg), (dict, list)):
                            raise _query_conflict(f"{base}[{seg}]")
                        cur[seg] = raw_val
                    else:
                        parent_key = seg
                continue

            if not isinstance(cur, dict):
                raise _query_conflict(base)

            if seg == "":
                target_list = cur.get(parent_key)
                if not isinstance(target_list, list):
                    if parent_key in cur:
                        raise _query_conflict(base)
                    fresh_list: list[Any] = []
                    cur[parent_key] = fresh_list
                    target_list = fresh_list
                if is_last:
                    target_list.append(raw_val)
                elif next_is_list:
                    child_list: list[Any] = []
                    target_list.append(child_list)
                    cur = child_list
                    parent_key = None
                else:
                    child_dict: dict[str, Any] = {}
                    target_list.append(child_dict)
                    cur = child_dict
                    parent_key = None
                continue

            if is_last:
                existing_container = cur.get(parent_key)
                if not isinstance(existing_container, dict):
                    if parent_key in cur:
                        raise _query_conflict(base)
                    fresh_container: dict[str, Any] = {}
                    cur[parent_key] = fresh_container
                    existing_container = fresh_container
                if isinstance(existing_container.get(seg), (dict, list)):
                    raise _query_conflict(f"{parent_key}[{seg}]")
                existing_container[seg] = raw_val
            else:
                existing_container = cur.get(parent_key)
                if not isinstance(existing_container, dict):
                    if parent_key in cur:
                        raise _query_conflict(base)
                    fresh_sub_container: dict[str, Any] = {}
                    cur[parent_key] = fresh_sub_container
                    existing_container = fresh_sub_container
                cur = existing_container
                parent_key = seg

    result = _normalize_parsed_containers(root_map)
    return result if isinstance(result, dict) else {}


def _validate_scalar_query_value(val: object, *, key: str) -> str:
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Query parameter '{key}' float value must be finite, got {val!r}.")
        return str(val)
    if isinstance(val, str):
        if _has_control_chars(val):
            raise ValueError(
                f"Query parameter '{key}' value must not contain control characters."
            )
        return val
    if isinstance(val, (bytes, bytearray, memoryview)):
        raise TypeError(
            f"Query parameter '{key}' cannot be raw bytes; pass str instead."
        )
    if isinstance(val, (AbstractSet, Iterator)):
        raise TypeError(
            f"Query parameter '{key}' does not support {type(val).__name__}; convert to list or tuple."
        )
    text = str(val)
    if _has_control_chars(text):
        raise ValueError(
            f"Query parameter '{key}' value must not contain control characters."
        )
    return text


def _encode_nested_value(
    prefix: str,
    val: Any,
    pairs: list[tuple[str, str]],
    seen_ids: set[int],
    depth: int,
    length_budget: list[int],
) -> None:
    if depth > _MAX_QUERY_DEPTH:
        raise ValueError(
            f"Query parameter nesting depth exceeds maximum of {_MAX_QUERY_DEPTH}."
        )
    if val is None:
        return
    if isinstance(val, Mapping):
        obj_id = id(val)
        if obj_id in seen_ids:
            raise ValueError("Circular reference detected in URI query parameters.")
        seen_ids.add(obj_id)
        try:
            for k, v in val.items():
                if not isinstance(k, str):
                    raise TypeError(
                        f"Query parameter nested key must be str, got {type(k).__name__}"
                    )
                if not k:
                    raise ValueError("Query parameter nested key must not be empty.")
                if _has_control_chars(k):
                    raise ValueError(
                        f"Query parameter key {k!r} must not contain control characters."
                    )
                _encode_nested_value(
                    f"{prefix}[{k}]", v, pairs, seen_ids, depth + 1, length_budget
                )
        finally:
            seen_ids.discard(obj_id)
        return

    if isinstance(val, Sequence) and not isinstance(val, (str, bytes, bytearray, memoryview)):
        obj_id = id(val)
        if obj_id in seen_ids:
            raise ValueError("Circular reference detected in URI query parameters.")
        seen_ids.add(obj_id)
        try:
            for idx, item in enumerate(val):
                if item is None:
                    continue
                if isinstance(item, Mapping) or (
                    isinstance(item, Sequence)
                    and not isinstance(item, (str, bytes, bytearray, memoryview))
                ):
                    _encode_nested_value(
                        f"{prefix}[{idx}]", item, pairs, seen_ids, depth + 1, length_budget
                    )
                else:
                    scalar_text = _validate_scalar_query_value(item, key=prefix)
                    _append_pair(pairs, prefix, scalar_text, length_budget)
        finally:
            seen_ids.discard(obj_id)
        return

    scalar_text = _validate_scalar_query_value(val, key=prefix)
    _append_pair(pairs, prefix, scalar_text, length_budget)


def _encode_query_mapping(params: Mapping[str, Any]) -> str:
    pairs: list[tuple[str, str]] = []
    seen_ids: set[int] = set()
    length_budget: list[int] = [0]
    for key, val in params.items():
        if not isinstance(key, str):
            raise TypeError(f"Query parameter key must be str, got {type(key).__name__}")
        if not key:
            raise ValueError("Query parameter key must not be empty.")
        if _has_control_chars(key):
            raise ValueError(
                f"Query parameter key {key!r} must not contain control characters."
            )
        _encode_nested_value(key, val, pairs, seen_ids, 0, length_budget)
        if len(pairs) > _MAX_QUERY_PARAMS:
            raise ValueError(
                f"Encoded query parameter count exceeds maximum of {_MAX_QUERY_PARAMS}."
            )
    return "&".join(f"{k}={v}" for k, v in pairs)


class Uri:
    """
    Immutable value object for inspecting URI components and safely manipulating query parameters.

    Paths are preserved verbatim (no dot-segment or repeated-slash normalization).
    Ports must lie within ``1..65535`` when explicitly specified, and a URI may be at most
    32,768 characters. In ``query_params()``, pairs with an empty key (``?=x``) are ignored,
    repeated keys preserve ordered lists (``?a=1&a=2`` -> ``{'a': ['1', '2']}``), contiguous
    zero-based numeric bracket indices decode to lists (``?x[0]=a&x[1]=b`` -> ``{'x': ['a', 'b']}``),
    sparse/non-contiguous numeric bracket keys remain string-keyed dicts (``?x[100]=a`` -> ``{'x': {'100': 'a'}}``),
    a repeated bracket index keeps the last value, a key used both as a scalar/list and as a
    bracketed nested value (``?a=1&a[b]=2``) raises ``ValueError``, and blank values such as
    ``?name=`` or ``?flag`` decode to ``""``.
    """

    __slots__ = ("_parsed", "_raw")

    def __init__(self, uri: str = "") -> None:
        if not isinstance(uri, str):
            raise TypeError(f"Uri expects a str, got {type(uri).__name__}")
        if _has_control_chars(uri):
            raise ValueError("Uri must not contain control characters.")
        if len(uri) > _MAX_URI_LENGTH:
            raise ValueError(f"Uri exceeds maximum length of {_MAX_URI_LENGTH} characters.")
        try:
            parsed: SplitResult = urlsplit(uri)
            port = parsed.port
        except ValueError as exc:
            raise ValueError(f"Malformed URI {uri!r}: {exc}") from exc
        if port is not None and not (1 <= port <= 65535):
            raise ValueError(f"Uri port must be between 1 and 65535, got {port}.")
        self._raw: str = uri
        self._parsed: SplitResult = parsed

    @classmethod
    def of(cls, uri: str | Uri = "") -> Uri:
        """Construct a ``Uri`` instance from a URI string (or return an existing ``Uri``)."""
        if isinstance(uri, Uri):
            return uri
        return cls(uri)

    def value(self) -> str:
        """Return the underlying URI string."""
        return self._raw

    def __str__(self) -> str:
        return self._raw

    def __repr__(self) -> str:
        return f"Uri({self._raw!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Uri):
            return NotImplemented
        return self._raw == other._raw

    def __hash__(self) -> int:
        return hash((type(self), self._raw))

    def scheme(self) -> str | None:
        """Return the lowercase URI scheme (e.g. ``'https'``) or ``None``."""
        return self._parsed.scheme or None

    def authority(self) -> str | None:
        """Return the authority / netloc component (``[userinfo@]host[:port]``) or ``None``."""
        return self._parsed.netloc or None

    def host(self) -> str | None:
        """Return the lowercase host (without port or IPv6 brackets) or ``None``."""
        return self._parsed.hostname

    def port(self) -> int | None:
        """Return the parsed port number or ``None``."""
        return self._parsed.port

    def origin(self) -> str | None:
        """Return ``scheme://host[:port]`` (excluding userinfo and default ports) or ``None``."""
        sch = self.scheme()
        hst = self.host()
        if not sch or not hst:
            return None
        formatted_host = f"[{hst}]" if ":" in hst else hst
        prt = self.port()
        if prt is not None and _DEFAULT_PORTS.get(sch) != prt:
            return f"{sch}://{formatted_host}:{prt}"
        return f"{sch}://{formatted_host}"

    def path(self) -> str:
        """Return the URI path component (preserving any leading ``'/'``)."""
        return self._parsed.path

    def path_segments(self) -> list[str]:
        """Return non-empty slash-delimited segments of the URI path."""
        return [seg for seg in self._parsed.path.split("/") if seg]

    def query(self) -> str:
        """Return the raw query string (without leading ``'?'``)."""
        return self._parsed.query

    def query_params(self) -> dict[str, Any]:
        """Parse and return the query string parameters as a dictionary."""
        return _parse_query_string(self._parsed.query)

    def fragment(self) -> str | None:
        """Return the fragment component (without leading ``'#'``) or ``None``."""
        return self._parsed.fragment or None

    def _with_query_string(self, query_str: str) -> Uri:
        rebuilt = urlunsplit(
            (
                self._parsed.scheme,
                self._parsed.netloc,
                self._parsed.path,
                query_str,
                self._parsed.fragment,
            )
        )
        return Uri(rebuilt)

    def with_query(self, query: Mapping[str, Any]) -> Uri:
        """Merge ``query`` parameters into existing parameters (overwriting colliding keys)."""
        if not isinstance(query, Mapping):
            raise TypeError(
                f"Uri.with_query() expects a Mapping, got {type(query).__name__}"
            )
        params = self.query_params()
        for key, val in query.items():
            if not isinstance(key, str):
                raise TypeError(
                    f"Query parameter key must be str, got {type(key).__name__}"
                )
            if val is None:
                params.pop(key, None)
            else:
                params[key] = val
        return self._with_query_string(_encode_query_mapping(params))

    def with_query_if_missing(self, query: Mapping[str, Any]) -> Uri:
        """Merge ``query`` parameters only for keys not already present in the URI."""
        if not isinstance(query, Mapping):
            raise TypeError(
                f"Uri.with_query_if_missing() expects a Mapping, got {type(query).__name__}"
            )
        params = self.query_params()
        for key, val in query.items():
            if not isinstance(key, str):
                raise TypeError(
                    f"Query parameter key must be str, got {type(key).__name__}"
                )
            if key not in params and val is not None:
                params[key] = val
        return self._with_query_string(_encode_query_mapping(params))

    def replace_query(self, query: Mapping[str, Any]) -> Uri:
        """Replace the entire query string with ``query``."""
        if not isinstance(query, Mapping):
            raise TypeError(
                f"Uri.replace_query() expects a Mapping, got {type(query).__name__}"
            )
        return self._with_query_string(_encode_query_mapping(query))

    def push_onto_query(self, key: str, value: Any) -> Uri:
        """Append one or more values onto query parameter ``key``, creating a list if absent or scalar."""
        if not isinstance(key, str):
            raise TypeError(
                f"Uri.push_onto_query() key must be str, got {type(key).__name__}"
            )
        if not key or _has_control_chars(key):
            raise ValueError(
                "Uri.push_onto_query() key must be non-empty and free of control characters."
            )

        new_items: list[Any]
        if isinstance(value, Sequence) and not isinstance(
            value, (str, bytes, bytearray, memoryview)
        ):
            new_items = [item for item in value if item is not None]
        elif value is None:
            new_items = []
        else:
            new_items = [value]

        params = self.query_params()
        if key not in params:
            if new_items:
                params[key] = new_items
        else:
            existing = params[key]
            if isinstance(existing, Mapping):
                raise ValueError(
                    f"Cannot push list/scalar values onto nested mapping query key '{key}'."
                )
            if isinstance(existing, list):
                existing.extend(new_items)
            else:
                params[key] = [existing, *new_items]

        return self._with_query_string(_encode_query_mapping(params))

    def without_query(self, keys: str | Sequence[str]) -> Uri:
        """Remove one or multiple parameter keys from the query string."""
        to_remove: tuple[str, ...]
        if isinstance(keys, str):
            to_remove = (keys,)
        elif isinstance(keys, Sequence) and not isinstance(
            keys, (bytes, bytearray, memoryview)
        ):
            for k in keys:
                if not isinstance(k, str):
                    raise TypeError(
                        f"Uri.without_query() keys must be str, got {type(k).__name__}"
                    )
            to_remove = tuple(keys)
        else:
            raise TypeError(
                f"Uri.without_query() expects str or Sequence[str], got {type(keys).__name__}"
            )

        params = self.query_params()
        for k in to_remove:
            params.pop(k, None)
        return self._with_query_string(_encode_query_mapping(params))


__all__ = ["Uri"]
