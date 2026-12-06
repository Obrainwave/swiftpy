"""
RFC 6570 URI Template expansion, URL validation, base URL joining, and query merging.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

_MAX_URL_LENGTH: Final[int] = 32_768
_MAX_TEMPLATE_PARAMS: Final[int] = 1_000
_ALLOWED_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})

# RFC 6570 unreserved: ALPHA / DIGIT / "-" / "." / "_" / "~"
_UNRESERVED_SAFE: Final[str] = "-._~"
# RFC 6570 reserved + unreserved: unreserved / gen-delims / sub-delims
_RESERVED_SAFE: Final[str] = "-._~:/?#[]@!$&'()*+,;="

_PCT_TRIPLET_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"(%[0-9A-Fa-f]{2})")
_TEMPLATE_EXPR_RE: Final[re.Pattern[str]] = re.compile(r"\{([^{}]*)\}")
_VARNAME_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:[A-Za-z0-9_]|%[0-9A-Fa-f]{2})(?:[A-Za-z0-9_.]|%[0-9A-Fa-f]{2})*$"
)
_VARSPEC_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?P<name>.+?)(?::(?P<prefix>[1-9][0-9]{0,3})|(?P<explode>\*))?$"
)

_OPERATOR_SPECS: Final[dict[str, tuple[str, str, bool, str, str]]] = {
    # op: (first_prefix, sep, named, ifemp, safe_chars)
    "": ("", ",", False, "", _UNRESERVED_SAFE),
    "+": ("", ",", False, "", _RESERVED_SAFE),
    "#": ("#", ",", False, "", _RESERVED_SAFE),
    ".": (".", ".", False, "", _UNRESERVED_SAFE),
    "/": ("/", "/", False, "", _UNRESERVED_SAFE),
    ";": (";", ";", True, "", _UNRESERVED_SAFE),
    "?": ("?", "&", True, "=", _UNRESERVED_SAFE),
    "&": ("&", "&", True, "=", _UNRESERVED_SAFE),
}


def reject_control_chars(value: str, *, label: str) -> None:
    """Reject ASCII control characters (including CR, LF, and NUL) in ``value``."""
    for ch in value:
        code = ord(ch)
        if code < 0x20 or code == 0x7F:
            raise ValueError(f"{label} must not contain control characters.")


def _encode_template_value(text: str, safe: str) -> str:
    """Percent-encode a scalar template value while preserving allowed RFC 6570 chars."""
    if safe == _RESERVED_SAFE:
        # Preserve already-valid percent triplets when reserved operator '+' or '#' is used.
        parts = _PCT_TRIPLET_SPLIT_RE.split(text)
        return "".join(
            part if idx % 2 == 1 else quote(part, safe=safe)
            for idx, part in enumerate(parts)
        )
    return quote(text, safe=safe)


def _scalar_to_str(val: object, *, label: str) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"{label} float value must be finite, got {val!r}.")
        return str(val)
    if isinstance(val, str):
        reject_control_chars(val, label=label)
        return val
    if isinstance(val, (bytes, bytearray, memoryview)):
        raise TypeError(f"{label} cannot be raw bytes; pass str instead.")
    text = str(val)
    reject_control_chars(text, label=label)
    return text


def _is_composite(val: object) -> bool:
    return isinstance(val, Mapping) or (
        isinstance(val, Sequence) and not isinstance(val, (str, bytes, bytearray, memoryview))
    )


def _format_varspec(
    raw_spec: str,
    parameters: Mapping[str, Any],
    *,
    named: bool,
    ifemp: str,
    safe: str,
    sep: str,
) -> str | None:
    match = _VARSPEC_RE.match(raw_spec)
    if match is None:
        raise ValueError(f"Invalid URI template variable specification: {raw_spec!r}")
    name = match.group("name")
    if not _VARNAME_RE.match(name):
        raise ValueError(f"Invalid URI template variable name: {name!r}")

    prefix_raw = match.group("prefix")
    prefix_len = int(prefix_raw) if prefix_raw is not None else None
    explode = match.group("explode") == "*"

    if name not in parameters:
        return None
    val = parameters[name]
    if val is None:
        return None

    # RFC 6570 §3.2.1: varname already consists only of unreserved chars and valid %XX triplets.
    encoded_name = name

    if isinstance(val, Mapping):
        if prefix_len is not None:
            raise ValueError(
                f"URI template prefix modifier cannot be applied to mapping variable {name!r}."
            )
        pairs: list[tuple[str, str]] = []
        for k, item in val.items():
            if item is None:
                continue
            k_str = _scalar_to_str(k, label=f"URI template mapping key for '{name}'")
            v_str = _scalar_to_str(item, label=f"URI template mapping value for '{name}'")
            pairs.append(
                (
                    _encode_template_value(k_str, safe),
                    _encode_template_value(v_str, safe),
                )
            )
        if not pairs:
            return None
        if explode:
            return sep.join(
                f"{k}{ifemp}" if (named and v == "") else f"{k}={v}" for k, v in pairs
            )
        joined = ",".join(f"{k},{v}" for k, v in pairs)
        return f"{encoded_name}={joined}" if named else joined

    if isinstance(val, Sequence) and not isinstance(
        val, (str, bytes, bytearray, memoryview)
    ):
        if prefix_len is not None:
            raise ValueError(
                f"URI template prefix modifier cannot be applied to list variable {name!r}."
            )
        items: list[str] = []
        for item in val:
            if item is None:
                continue
            item_str = _scalar_to_str(item, label=f"URI template list item for '{name}'")
            items.append(_encode_template_value(item_str, safe))
        if not items:
            return None
        if explode:
            if named:
                return sep.join(
                    f"{encoded_name}{ifemp}" if v == "" else f"{encoded_name}={v}"
                    for v in items
                )
            return sep.join(items)
        joined = ",".join(items)
        return f"{encoded_name}={joined}" if named else joined

    text = _scalar_to_str(val, label=f"URI template parameter '{name}'")
    if prefix_len is not None:
        text = text[:prefix_len]
    encoded = _encode_template_value(text, safe)
    if named:
        return f"{encoded_name}{ifemp}" if encoded == "" else f"{encoded_name}={encoded}"
    return encoded


def expand_uri_template(template: str, parameters: Mapping[str, Any]) -> str:
    """
    Expand an RFC 6570 URI template using ``parameters``.

    Supports Level 1–4 expressions (simple, reserved ``+``, fragment ``#``,
    label ``.``, path ``/``, path parameter ``;``, query ``?``, continuation ``&``,
    prefix ``:n``, and explode ``*``).
    """
    if not isinstance(template, str):
        raise TypeError(f"URL template must be a str, got {type(template).__name__}")
    reject_control_chars(template, label="URL template")
    if len(template) > _MAX_URL_LENGTH:
        raise ValueError(f"URL template exceeds maximum length of {_MAX_URL_LENGTH} characters.")
    if not isinstance(parameters, Mapping):
        raise TypeError(
            f"URL template parameters must be a Mapping, got {type(parameters).__name__}"
        )
    if len(parameters) > _MAX_TEMPLATE_PARAMS:
        raise ValueError(
            f"URI template parameter count exceeds maximum of {_MAX_TEMPLATE_PARAMS}."
        )
    for key in parameters:
        if not isinstance(key, str) or not key:
            raise ValueError("URI template parameter keys must be non-empty strings.")
        reject_control_chars(key, label="URI template parameter key")

    if "{" not in template and "}" not in template:
        return template

    def _replace(match: re.Match[str]) -> str:
        expr = match.group(1)
        if not expr:
            raise ValueError("Empty URI template expression '{}' is invalid.")
        first = expr[0]
        if first in _OPERATOR_SPECS:
            op = first
            varlist = expr[1:]
        elif first in ("=", ",", "!", "@", "|"):
            raise ValueError(f"Unsupported reserved URI template operator {first!r}.")
        else:
            op = ""
            varlist = expr
        if not varlist:
            raise ValueError(f"URI template expression '{{{expr}}}' contains no variables.")

        prefix_char, sep, named, ifemp, safe = _OPERATOR_SPECS[op]
        expanded_items: list[str] = []
        for raw_spec in varlist.split(","):
            if not raw_spec:
                raise ValueError(f"Invalid empty varspec in URI template '{{{expr}}}'.")
            formatted = _format_varspec(
                raw_spec,
                parameters,
                named=named,
                ifemp=ifemp,
                safe=safe,
                sep=sep,
            )
            if formatted is not None:
                expanded_items.append(formatted)
        if not expanded_items:
            return ""
        return f"{prefix_char}{sep.join(expanded_items)}"

    expanded = _TEMPLATE_EXPR_RE.sub(_replace, template)
    if "{" in expanded or "}" in expanded:
        raise ValueError(f"Malformed URI template braces in {template!r}.")
    if len(expanded) > _MAX_URL_LENGTH:
        raise ValueError(
            f"Expanded URL exceeds maximum length of {_MAX_URL_LENGTH} characters."
        )
    return expanded


def validate_url(url: str, *, allow_relative: bool = False) -> str:
    """
    Validate an HTTP(S) URL (or relative path when ``allow_relative=True``).
    Rejects control characters, excessive length, and non-HTTP(S) schemes.
    """
    if not isinstance(url, str):
        raise TypeError(f"URL must be a str, got {type(url).__name__}")
    stripped = url.strip()
    if not stripped and not allow_relative:
        raise ValueError("URL must not be empty.")
    if url != stripped:
        raise ValueError("URL must not contain leading or trailing whitespace.")
    reject_control_chars(url, label="URL")
    if len(url) > _MAX_URL_LENGTH:
        raise ValueError(f"URL exceeds maximum length of {_MAX_URL_LENGTH} characters.")

    if url.startswith("//"):
        raise ValueError("Protocol-relative URLs starting with '//' are not permitted.")

    parts = urlsplit(url)
    if not parts.scheme:
        if allow_relative:
            return url
        raise ValueError(f"URL must include an http:// or https:// scheme, got {url!r}.")

    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise ValueError(
            f"Unsupported URL scheme {parts.scheme!r}; only 'http' and 'https' are allowed."
        )
    if not parts.netloc:
        raise ValueError(f"URL is missing host authority: {url!r}.")
    # Triggers ValueError on invalid port numbers or malformed IPv6 brackets.
    _ = parts.port
    return url


def join_base_url(base_url: str | None, url: str) -> str:
    """
    Resolve ``url`` against an optional ``base_url``, preserving base path prefixes.
    Absolute ``http://`` / ``https://`` URLs override ``base_url``.
    """
    if not isinstance(url, str):
        raise TypeError(f"URL must be a str, got {type(url).__name__}")
    reject_control_chars(url, label="URL")
    if url.startswith("//"):
        raise ValueError("Protocol-relative URLs starting with '//' are not permitted.")

    parts = urlsplit(url)
    if parts.scheme:
        return validate_url(url, allow_relative=False)

    if base_url is None or not base_url.strip():
        return validate_url(url, allow_relative=False)

    validated_base = validate_url(base_url, allow_relative=False)
    base_parts = urlsplit(validated_base)

    rel_path = parts.path
    base_path = base_parts.path

    if url.startswith("?"):
        joined_path = base_path or "/"
        joined_query = parts.query
        joined_fragment = parts.fragment
    elif url.startswith("#"):
        joined_path = base_path or "/"
        joined_query = base_parts.query
        joined_fragment = parts.fragment
    elif not rel_path:
        joined_path = base_path or "/"
        joined_query = parts.query or base_parts.query
        joined_fragment = parts.fragment
    elif rel_path == "/":
        trimmed_base = base_path.rstrip("/")
        joined_path = f"{trimmed_base}/" if trimmed_base else "/"
        joined_query = base_parts.query
        joined_fragment = parts.fragment
    else:
        trimmed_base = base_path.rstrip("/")
        trimmed_rel = rel_path.lstrip("/")
        joined_path = f"{trimmed_base}/{trimmed_rel}" if trimmed_base else f"/{trimmed_rel}"
        joined_query = base_parts.query
        joined_fragment = parts.fragment

    joined = urlunsplit(
        (
            base_parts.scheme,
            base_parts.netloc,
            joined_path,
            joined_query,
            joined_fragment,
        )
    )
    if base_parts.query and parts.query and not url.startswith("?"):
        joined = merge_query_params(joined, parts.query)
    elif not base_parts.query and parts.query and not url.startswith("?") and rel_path:
        joined = urlunsplit(
            (
                base_parts.scheme,
                base_parts.netloc,
                joined_path,
                parts.query,
                joined_fragment,
            )
        )
    return validate_url(joined, allow_relative=False)


def _encode_query_pairs_from_mapping(
    source: Mapping[str, Any],
) -> dict[str, list[str]]:
    encoded: dict[str, list[str]] = {}
    for key, raw_val in source.items():
        if not isinstance(key, str) or not key:
            raise ValueError("Query parameter keys must be non-empty strings.")
        reject_control_chars(key, label="Query parameter key")
        if raw_val is None:
            encoded[key] = []
            continue
        if isinstance(raw_val, Mapping):
            raise TypeError(
                f"Query parameter '{key}' cannot be an arbitrary mapping; pass scalar or sequence values."
            )
        if _is_composite(raw_val):
            vals: list[str] = []
            for item in raw_val:
                if item is None:
                    continue
                vals.append(_scalar_to_str(item, label=f"Query parameter '{key}' item"))
            encoded[key] = vals
        else:
            encoded[key] = [_scalar_to_str(raw_val, label=f"Query parameter '{key}'")]
    return encoded


def merge_query_params(
    url: str,
    *sources: Mapping[str, Any] | str | None,
) -> str:
    """
    Merge inline query parameters on ``url`` with subsequent ``sources``.
    Later sources override matching keys while preserving earlier non-overridden keys.
    """
    active_sources: list[Mapping[str, Any] | str] = []
    for src in sources:
        if src is None:
            continue
        if isinstance(src, str):
            reject_control_chars(src, label="Query string")
            if not src.lstrip("?"):
                continue
            active_sources.append(src)
        elif isinstance(src, Mapping):
            if not src:
                continue
            active_sources.append(src)
        else:
            raise TypeError(
                f"Query parameters must be a Mapping, str, or None, got {type(src).__name__}"
            )
    if not active_sources:
        return url

    parts = urlsplit(url)
    ordered_keys: list[str] = []
    values_by_key: dict[str, list[str]] = {}

    if parts.query:
        for k, v in parse_qsl(parts.query, keep_blank_values=True):
            reject_control_chars(k, label="Query parameter key")
            reject_control_chars(v, label="Query parameter value")
            if k not in values_by_key:
                ordered_keys.append(k)
                values_by_key[k] = []
            values_by_key[k].append(v)

    for src in active_sources:
        if isinstance(src, str):
            reject_control_chars(src, label="Query string")
            parsed_src: dict[str, list[str]] = {}
            for k, v in parse_qsl(src.lstrip("?"), keep_blank_values=True):
                reject_control_chars(k, label="Query parameter key")
                reject_control_chars(v, label="Query parameter value")
                parsed_src.setdefault(k, []).append(v)
        elif isinstance(src, Mapping):
            parsed_src = _encode_query_pairs_from_mapping(src)
        else:
            raise TypeError(
                f"Query parameters must be a Mapping, str, or None, got {type(src).__name__}"
            )
        for k, v_list in parsed_src.items():
            if not v_list:
                values_by_key.pop(k, None)
                if k in ordered_keys:
                    ordered_keys.remove(k)
                continue
            if k not in values_by_key:
                ordered_keys.append(k)
            values_by_key[k] = v_list

    flat_pairs: list[tuple[str, str]] = []
    for k in ordered_keys:
        for v in values_by_key.get(k, ()):
            flat_pairs.append((k, v))

    merged_query = urlencode(flat_pairs, doseq=True)
    result = urlunsplit(
        (parts.scheme, parts.netloc, parts.path, merged_query, parts.fragment)
    )
    if len(result) > _MAX_URL_LENGTH:
        raise ValueError(
            f"Resulting URL exceeds maximum length of {_MAX_URL_LENGTH} characters."
        )
    return result


__all__ = [
    "expand_uri_template",
    "join_base_url",
    "merge_query_params",
    "reject_control_chars",
    "validate_url",
]
