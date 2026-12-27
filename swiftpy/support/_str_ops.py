"""
Internal pure-Python string operations, pattern matching, CSPRNG identifiers,
and ContextVar-isolated test fakes shared by ``Str`` and ``Stringable``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import inspect
import ipaddress
import json
import math
import re
import secrets
import textwrap
import threading
import time
import uuid
from collections.abc import (
    Awaitable,
    Callable,
    Generator,
    Iterable,
    Mapping,
    Sequence,
    Sized,
)
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from functools import lru_cache
from typing import Any, Final, Literal
from urllib.parse import urlsplit

from swiftpy.support._inflector import (
    plural_studly as _inflect_plural_studly,
)
from swiftpy.support._inflector import (
    pluralize as _inflect_pluralize,
)
from swiftpy.support._inflector import (
    singularize as _inflect_singularize,
)
from swiftpy.support._inflector import (
    snake_case as _inflect_snake_case,
)
from swiftpy.support._transliterate import (
    to_ascii as _transliterate_ascii,
)
from swiftpy.support._transliterate import (
    transliterate as _transliterate_text,
)
from swiftpy.support.number import Number

MAX_REPEAT_OUTPUT: Final[int] = 10 * 1024 * 1024
_MAX_REPEAT_OUTPUT: Final[int] = MAX_REPEAT_OUTPUT
_MAX_URL_LENGTH: Final[int] = 32_768
_MAX_JSON_LENGTH: Final[int] = 10 * 1024 * 1024
_MAX_WILDCARD_PATTERN_LEN: Final[int] = 4_096
_MAX_SCAN_FORMAT_LEN: Final[int] = 1_024
_MAX_SCAN_WIDTH: Final[int] = 65_536
_ALPHANUM_CHARS: Final[str] = (
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
)
_PASSWORD_LETTERS: Final[str] = (
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
)
_PASSWORD_NUMBERS: Final[str] = "0123456789"
_PASSWORD_SYMBOLS: Final[str] = "~!#$%^&*()-_.,<>?/\\{}[]|:;"
_CROCKFORD_BASE32: Final[str] = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CROCKFORD_BASE32_LOWER: Final[str] = "0123456789abcdefghjkmnpqrstvwxyz"

_INVISIBLE_TRIM_CHARS: Final[frozenset[str]] = frozenset(
    {
        "\u00ad",
        "\u034f",
        "\u061c",
        "\u115f",
        "\u1160",
        "\u17b4",
        "\u17b5",
        "\u180e",
        "\u200b",
        "\u200c",
        "\u200d",
        "\u2060",
        "\ufeff",
    }
)

_APA_MINOR_WORDS: Final[frozenset[str]] = frozenset(
    {
        "a",
        "an",
        "and",
        "as",
        "at",
        "but",
        "by",
        "for",
        "if",
        "in",
        "nor",
        "of",
        "off",
        "on",
        "or",
        "per",
        "so",
        "the",
        "to",
        "up",
        "via",
        "yet",
    }
)

_UUID_CANONICAL_RE: Final[re.Pattern[str]] = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_ULID_RE: Final[re.Pattern[str]] = re.compile(
    r"^[0-7][0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{25}$"
)
_SCHEME_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*$")
_DOMAIN_LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)$"
)
_CLASS_BASENAME_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[./\\]+")
_NON_WORD_CHARS_DEFAULT_RE: Final[re.Pattern[str]] = re.compile(
    r"[^\W_]+(?:['’-][^\W_]+)*"
)
_TITLE_WORD_RE: Final[re.Pattern[str]] = re.compile(
    r"[^\W_]+(?:['’-][^\W_]+)*"
)
_APA_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"(\s+|-|—|--)")
_SEPARATORS_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[\s_-]+")
_ACRONYM_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"([A-Z]+)([A-Z][a-z])")
_SCAN_S_RE: Final[re.Pattern[str]] = re.compile(r"\S+")
_SCAN_D_RE: Final[re.Pattern[str]] = re.compile(r"[+-]?\d+")
_SCAN_U_RE: Final[re.Pattern[str]] = re.compile(r"\d+")
_SCAN_I_RE: Final[re.Pattern[str]] = re.compile(r"[+-]?(?:0[xX][0-9a-fA-F]+|0[0-7]*|\d+)")
_SCAN_X_RE: Final[re.Pattern[str]] = re.compile(r"[+-]?(?:0[xX])?[0-9a-fA-F]+")
_SCAN_O_RE: Final[re.Pattern[str]] = re.compile(r"[+-]?[0-7]+")
_SCAN_F_RE: Final[re.Pattern[str]] = re.compile(
    r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?"
)

# Monotonic timestamp/counter state (lightweight in-memory ID serialization only)
_ID_LOCK: Final[threading.Lock] = threading.Lock()
_LAST_UUID7_MS: int = 0
_LAST_UUID7_SEQ: int = 0
_LAST_ORDERED_MS: int = 0
_LAST_ORDERED_SEQ: int = 0
_LAST_ULID_MS: int = 0
_LAST_ULID_RAND: int = 0

type RandomStringFactory = Callable[[int], str] | Callable[[], str]
type UuidFactory = Callable[[datetime | None], uuid.UUID | str] | Callable[[], uuid.UUID | str]
type UlidFactory = Callable[[datetime | None], str] | Callable[[], str]
type UnslugStyle = Literal["title", "apa"]

# Two-tier test factories: ContextVar override (task-isolated) > process-level factory > CSPRNG
_RANDOM_FACTORY_GLOBAL: RandomStringFactory | None = None
_UUID_FACTORY_GLOBAL: UuidFactory | None = None
_ULID_FACTORY_GLOBAL: UlidFactory | None = None

_RANDOM_FACTORY_VAR: ContextVar[RandomStringFactory | None] = ContextVar(
    "_swiftpy_str_random_factory",
    default=None,
)
_UUID_FACTORY_VAR: ContextVar[UuidFactory | None] = ContextVar(
    "_swiftpy_str_uuid_factory",
    default=None,
)
_ULID_FACTORY_VAR: ContextVar[UlidFactory | None] = ContextVar(
    "_swiftpy_str_ulid_factory",
    default=None,
)


def require_str(value: object, *, name: str = "value", method: str) -> str:
    """Validate that ``value`` is a ``str``."""
    if not isinstance(value, str):
        raise TypeError(
            f"{method}() {name} must be a str, got {type(value).__name__}."
        )
    return value


def require_int(value: object, *, name: str, method: str) -> int:
    """Validate that ``value`` is an ``int`` (explicitly rejecting ``bool``)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(
            f"{method}() {name} must be an int, got {type(value).__name__}."
        )
    return value


def require_bool(value: object, *, name: str, method: str) -> bool:
    """Validate that ``value`` is a ``bool``."""
    if not isinstance(value, bool):
        raise TypeError(
            f"{method}() {name} must be a bool, got {type(value).__name__}."
        )
    return value


def normalize_str_sequence(
    needles: str | Sequence[str],
    *,
    method: str,
    param: str = "needles",
) -> list[str]:
    """Normalize a ``str`` or ``Sequence[str]`` into a validated ``list[str]``."""
    if isinstance(needles, str):
        return [needles]
    if isinstance(needles, Sequence) and not isinstance(
        needles, (bytes, bytearray, memoryview)
    ):
        result: list[str] = []
        for idx, item in enumerate(needles):
            if not isinstance(item, str):
                raise TypeError(
                    f"{method}() {param}[{idx}] must be a str, got {type(item).__name__}."
                )
            result.append(item)
        return result
    raise TypeError(
        f"{method}() {param} must be str or Sequence[str], got {type(needles).__name__}."
    )


def resolve_regex(
    pattern: str | re.Pattern[str],
    *,
    method: str,
    flags: int = 0,
) -> re.Pattern[str]:
    """Compile or return a ``re.Pattern[str]``."""
    if isinstance(pattern, re.Pattern):
        if flags and (pattern.flags & flags) != flags:
            return re.compile(pattern.pattern, pattern.flags | flags)
        return pattern
    if isinstance(pattern, str):
        return re.compile(pattern, flags)
    raise TypeError(
        f"{method}() pattern must be str or re.Pattern, got {type(pattern).__name__}."
    )


def reject_awaitable_result[T](value: T, *, method: str) -> T:
    """Close and reject awaitable results returned from synchronous callbacks."""
    if isinstance(value, Awaitable):
        if inspect.iscoroutine(value):
            value.close()
        raise TypeError(
            f"{method}() does not support async callbacks; pass a synchronous callable."
        )
    return value


def _literal_repl(replacement: str) -> Callable[[re.Match[str]], str]:
    def _repl(_match: re.Match[str]) -> str:
        return replacement

    return _repl


def accepts_optional_positional_count(fn: Callable[..., Any]) -> int:
    """Return max positional args ``fn`` accepts (capped at 2) for callback arity dispatch."""
    if not callable(fn):
        raise TypeError(f"Expected callable, got {type(fn).__name__}.")
    if inspect.iscoroutinefunction(fn):
        raise TypeError("Async coroutine functions are not supported here.")
    try:
        sig = inspect.signature(fn)
    except (ValueError, TypeError):
        return 1

    positional = 0
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            positional += 1
        elif param.kind is inspect.Parameter.VAR_POSITIONAL:
            return 2
    return min(positional, 2)


def _is_trim_char(ch: str) -> bool:
    return ch.isspace() or ch in _INVISIBLE_TRIM_CHARS


def class_basename(target: object) -> str:
    """Return the unqualified class name of a type, object, or qualified name string."""
    if isinstance(target, type):
        return target.__name__
    if isinstance(target, str):
        parts = [seg for seg in _CLASS_BASENAME_SPLIT_RE.split(target.strip()) if seg]
        return parts[-1] if parts else ""
    return type(target).__name__


def re_replace_array(
    pattern: str | re.Pattern[str],
    replacements: Iterable[str],
    subject: str,
) -> str:
    """Replace sequential matches of ``pattern`` in ``subject`` using ``replacements``."""
    compiled = resolve_regex(pattern, method="re_replace_array")
    subj = require_str(subject, name="subject", method="re_replace_array")

    if isinstance(replacements, (str, bytes, bytearray, memoryview, Mapping)) or not isinstance(
        replacements, Iterable
    ):
        raise TypeError(
            f"re_replace_array() replacements must be a non-string Iterable[str], got {type(replacements).__name__}."
        )

    rep_list: list[str] = []
    for idx, item in enumerate(replacements):
        if not isinstance(item, str):
            raise TypeError(
                f"re_replace_array() replacements[{idx}] must be str, got {type(item).__name__}."
            )
        rep_list.append(item)

    if not rep_list:
        return subj
    rep_iter = iter(rep_list)

    def _next_replacement(_match: re.Match[str]) -> str:
        return next(rep_iter)

    return compiled.sub(_next_replacement, subj, count=len(rep_list))


# ---------------------------------------------------------------------------
# Slicing, Extraction, Trimming, Wrapping, Chops
# ---------------------------------------------------------------------------


def str_after(subject: str, search: str) -> str:
    require_str(subject, name="subject", method="Str.after")
    require_str(search, name="search", method="Str.after")
    if search == "":
        return subject
    _head, sep, tail = subject.partition(search)
    return tail if sep else subject


def str_after_last(subject: str, search: str) -> str:
    require_str(subject, name="subject", method="Str.after_last")
    require_str(search, name="search", method="Str.after_last")
    if search == "":
        return subject
    _head, sep, tail = subject.rpartition(search)
    return tail if sep else subject


def str_before(subject: str, search: str) -> str:
    require_str(subject, name="subject", method="Str.before")
    require_str(search, name="search", method="Str.before")
    if search == "":
        return subject
    head, sep, _tail = subject.partition(search)
    return head if sep else subject


def str_before_last(subject: str, search: str) -> str:
    require_str(subject, name="subject", method="Str.before_last")
    require_str(search, name="search", method="Str.before_last")
    if search == "":
        return subject
    head, sep, _tail = subject.rpartition(search)
    return head if sep else subject


def str_between(subject: str, from_: str, to: str) -> str:
    require_str(subject, name="subject", method="Str.between")
    require_str(from_, name="from_", method="Str.between")
    require_str(to, name="to", method="Str.between")
    if from_ == "" or to == "":
        return subject
    return str_before_last(str_after(subject, from_), to)


def str_between_first(subject: str, from_: str, to: str) -> str:
    require_str(subject, name="subject", method="Str.between_first")
    require_str(from_, name="from_", method="Str.between_first")
    require_str(to, name="to", method="Str.between_first")
    if from_ == "" or to == "":
        return subject
    return str_before(str_after(subject, from_), to)


def str_char_at(subject: str, index: int) -> str | None:
    require_str(subject, name="subject", method="Str.char_at")
    idx = require_int(index, name="index", method="Str.char_at")
    n = len(subject)
    if -n <= idx < n:
        return subject[idx]
    return None


def str_chop_start(subject: str, needle: str | Sequence[str]) -> str:
    require_str(subject, name="subject", method="Str.chop_start")
    needles = normalize_str_sequence(needle, method="Str.chop_start", param="needle")
    for item in needles:
        if item and subject.startswith(item):
            return subject[len(item) :]
    return subject


def str_chop_end(subject: str, needle: str | Sequence[str]) -> str:
    require_str(subject, name="subject", method="Str.chop_end")
    needles = normalize_str_sequence(needle, method="Str.chop_end", param="needle")
    for item in needles:
        if item and subject.endswith(item):
            return subject[: -len(item)]
    return subject


def str_deduplicate(string: str, character: str | Sequence[str] = " ") -> str:
    require_str(string, name="string", method="Str.deduplicate")
    chars = normalize_str_sequence(
        character, method="Str.deduplicate", param="character"
    )
    result = string
    for ch in chars:
        if ch:
            result = re.sub(rf"(?:{re.escape(ch)})+", _literal_repl(ch), result)
    return result


def str_finish(value: str, cap: str) -> str:
    require_str(value, name="value", method="Str.finish")
    require_str(cap, name="cap", method="Str.finish")
    if not cap or value.endswith(cap):
        return value
    return f"{value}{cap}"


def str_start(value: str, prefix: str) -> str:
    require_str(value, name="value", method="Str.start")
    require_str(prefix, name="prefix", method="Str.start")
    if not prefix or value.startswith(prefix):
        return value
    return f"{prefix}{value}"


def str_wrap(value: str, before: str, after: str | None = None) -> str:
    require_str(value, name="value", method="Str.wrap")
    require_str(before, name="before", method="Str.wrap")
    suffix = before if after is None else require_str(after, name="after", method="Str.wrap")
    return f"{before}{value}{suffix}"


def str_unwrap(value: str, before: str, after: str | None = None) -> str:
    require_str(value, name="value", method="Str.unwrap")
    require_str(before, name="before", method="Str.unwrap")
    suffix = before if after is None else require_str(after, name="after", method="Str.unwrap")
    result = value[len(before) :] if before and value.startswith(before) else value
    if suffix and result.endswith(suffix):
        result = result[: -len(suffix)]
    return result


def str_ltrim(value: str, charlist: str | None = None) -> str:
    require_str(value, name="value", method="Str.ltrim")
    if charlist is not None:
        chars = require_str(charlist, name="charlist", method="Str.ltrim")
        return value.lstrip(chars)
    start = 0
    n = len(value)
    while start < n and _is_trim_char(value[start]):
        start += 1
    return value[start:]


def str_rtrim(value: str, charlist: str | None = None) -> str:
    require_str(value, name="value", method="Str.rtrim")
    if charlist is not None:
        chars = require_str(charlist, name="charlist", method="Str.rtrim")
        return value.rstrip(chars)
    end = len(value)
    while end > 0 and _is_trim_char(value[end - 1]):
        end -= 1
    return value[:end]


def str_trim(value: str, charlist: str | None = None) -> str:
    require_str(value, name="value", method="Str.trim")
    if charlist is not None:
        chars = require_str(charlist, name="charlist", method="Str.trim")
        return value.strip(chars)
    return str_rtrim(str_ltrim(value))


def str_squish(value: str) -> str:
    require_str(value, name="value", method="Str.squish")
    trimmed = str_trim(value)
    if not trimmed:
        return ""
    out: list[str] = []
    in_space = False
    for ch in trimmed:
        if _is_trim_char(ch):
            if not in_space:
                out.append(" ")
                in_space = True
        else:
            out.append(ch)
            in_space = False
    return "".join(out)


def str_substr(string: str, start: int, length: int | None = None) -> str:
    require_str(string, name="string", method="Str.substr")
    offset = require_int(start, name="start", method="Str.substr")
    sub_len = None if length is None else require_int(length, name="length", method="Str.substr")

    n = len(string)
    idx = max(0, n + offset) if offset < 0 else offset
    if idx >= n:
        return ""
    if sub_len is None:
        return string[idx:]
    if sub_len == 0:
        return ""
    if sub_len > 0:
        return string[idx : idx + sub_len]
    end = n + sub_len
    return string[idx:end] if end > idx else ""


def str_take(string: str, limit: int) -> str:
    require_str(string, name="string", method="Str.take")
    lim = require_int(limit, name="limit", method="Str.take")
    if lim < 0:
        return str_substr(string, lim)
    return str_substr(string, 0, lim)


def str_substr_replace(
    string: str,
    replace: str,
    offset: int = 0,
    length: int | None = None,
) -> str:
    require_str(string, name="string", method="Str.substr_replace")
    require_str(replace, name="replace", method="Str.substr_replace")
    pos = require_int(offset, name="offset", method="Str.substr_replace")
    sub_len = (
        None
        if length is None
        else require_int(length, name="length", method="Str.substr_replace")
    )
    n = len(string)
    start = max(0, n + pos) if pos < 0 else min(n, pos)
    if sub_len is None:
        end = n
    elif sub_len >= 0:
        end = min(n, start + sub_len)
    else:
        end = max(start, n + sub_len)
    return f"{string[:start]}{replace}{string[end:]}"


def str_substr_count(
    haystack: str,
    needle: str,
    offset: int = 0,
    length: int | None = None,
) -> int:
    require_str(haystack, name="haystack", method="Str.substr_count")
    require_str(needle, name="needle", method="Str.substr_count")
    if needle == "":
        raise ValueError("Str.substr_count() needle cannot be empty.")
    pos = require_int(offset, name="offset", method="Str.substr_count")
    sub_len = (
        None
        if length is None
        else require_int(length, name="length", method="Str.substr_count")
    )
    segment = str_substr(haystack, pos, sub_len)
    return segment.count(needle)


# ---------------------------------------------------------------------------
# Search, Predicates & Counting
# ---------------------------------------------------------------------------


def str_contains(
    haystack: str,
    needles: str | Sequence[str],
    ignore_case: bool = False,
) -> bool:
    require_str(haystack, name="haystack", method="Str.contains")
    ignore = require_bool(ignore_case, name="ignore_case", method="Str.contains")
    needle_list = normalize_str_sequence(needles, method="Str.contains")
    source = haystack.casefold() if ignore else haystack
    for item in needle_list:
        if not item:
            continue
        target = item.casefold() if ignore else item
        if target in source:
            return True
    return False


def str_contains_all(
    haystack: str,
    needles: Sequence[str],
    ignore_case: bool = False,
) -> bool:
    require_str(haystack, name="haystack", method="Str.contains_all")
    ignore = require_bool(ignore_case, name="ignore_case", method="Str.contains_all")
    needle_list = normalize_str_sequence(needles, method="Str.contains_all")
    source = haystack.casefold() if ignore else haystack
    for item in needle_list:
        if not item:
            return False
        target = item.casefold() if ignore else item
        if target not in source:
            return False
    return True


def str_doesnt_contain(
    haystack: str,
    needles: str | Sequence[str],
    ignore_case: bool = False,
) -> bool:
    return not str_contains(haystack, needles, ignore_case=ignore_case)


def str_starts_with(haystack: str, needles: str | Sequence[str]) -> bool:
    require_str(haystack, name="haystack", method="Str.starts_with")
    needle_list = normalize_str_sequence(needles, method="Str.starts_with")
    return any(item and haystack.startswith(item) for item in needle_list)


def str_doesnt_start_with(haystack: str, needles: str | Sequence[str]) -> bool:
    return not str_starts_with(haystack, needles)


def str_ends_with(haystack: str, needles: str | Sequence[str]) -> bool:
    require_str(haystack, name="haystack", method="Str.ends_with")
    needle_list = normalize_str_sequence(needles, method="Str.ends_with")
    return any(item and haystack.endswith(item) for item in needle_list)


def str_doesnt_end_with(haystack: str, needles: str | Sequence[str]) -> bool:
    return not str_ends_with(haystack, needles)


def _wildcard_match(pattern: str, value: str) -> bool:
    """Linear-time O(len(pattern) + len(value)) wildcard matcher supporting ``*``."""
    if "*" not in pattern:
        return pattern == value

    parts = pattern.split("*")
    prefix = parts[0]
    if prefix and not value.startswith(prefix):
        return False
    pos = len(prefix)

    suffix = parts[-1]
    end = len(value)
    if suffix:
        if not value.endswith(suffix):
            return False
        end -= len(suffix)
        if end < pos:
            return False

    for chunk in parts[1:-1]:
        if not chunk:
            continue
        found = value.find(chunk, pos, end)
        if found == -1:
            return False
        pos = found + len(chunk)
    return True


def str_is(
    pattern: str | Sequence[str],
    value: str,
    ignore_case: bool = False,
) -> bool:
    require_str(value, name="value", method="Str.is_")
    ignore = require_bool(ignore_case, name="ignore_case", method="Str.is_")
    patterns = normalize_str_sequence(pattern, method="Str.is_", param="pattern")
    val_cmp = value.casefold() if ignore else value

    for pat in patterns:
        if len(pat) > _MAX_WILDCARD_PATTERN_LEN:
            raise ValueError(
                f"Str.is_() pattern exceeds maximum length of {_MAX_WILDCARD_PATTERN_LEN}."
            )
        if not pat:
            if value == "":
                return True
            continue
        pat_cmp = pat.casefold() if ignore else pat
        if _wildcard_match(pat_cmp, val_cmp):
            return True
    return False


def str_is_ascii(value: object) -> bool:
    return isinstance(value, str) and value.isascii()


def _reject_nonstandard_json_const(token: str) -> Any:
    raise ValueError(f"Non-standard JSON constant {token!r} is not valid JSON.")


def str_is_json(value: object) -> bool:
    if not isinstance(value, str) or not value or len(value) > _MAX_JSON_LENGTH:
        return False
    try:
        json.loads(value, parse_constant=_reject_nonstandard_json_const)
        return True
    except (json.JSONDecodeError, RecursionError, ValueError):
        return False


def _is_valid_hostname(hostname: str) -> bool:
    if not hostname or len(hostname) > 253:
        return False
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        pass
    try:
        ascii_host = hostname.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    ascii_host = ascii_host.removesuffix(".")
    if not ascii_host or len(ascii_host) > 253:
        return False
    labels = ascii_host.split(".")
    return all(_DOMAIN_LABEL_RE.fullmatch(label) is not None for label in labels)


def str_is_url(value: object, protocols: Sequence[str] | None = None) -> bool:
    if not isinstance(value, str) or not value or len(value) > _MAX_URL_LENGTH:
        return False
    if any(
        ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() or ch == "\\"
        for ch in value
    ):
        return False
    allowed: set[str] | None = None
    if protocols is not None:
        proto_list = normalize_str_sequence(
            protocols, method="Str.is_url", param="protocols"
        )
        allowed = {p.lower() for p in proto_list}

    try:
        parsed = urlsplit(value)
        port = parsed.port
        hostname = parsed.hostname
    except ValueError:
        return False

    if not parsed.scheme or _SCHEME_RE.fullmatch(parsed.scheme) is None:
        return False
    if allowed is not None and parsed.scheme.lower() not in allowed:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    return hostname is not None and _is_valid_hostname(hostname)


def str_is_ulid(value: object) -> bool:
    return isinstance(value, str) and _ULID_RE.fullmatch(value) is not None


def str_is_uuid(
    value: object,
    version: int | Literal["max"] | None = None,
) -> bool:
    if version is not None and version != "max":
        ver = require_int(version, name="version", method="Str.is_uuid")
        if ver not in (0, 1, 3, 4, 5, 6, 7, 8):
            raise ValueError(
                f"Str.is_uuid() version must be 0, 1, 3, 4, 5, 6, 7, 8, or 'max', got {ver!r}."
            )
    if not isinstance(value, str) or _UUID_CANONICAL_RE.fullmatch(value) is None:
        return False
    if version is None:
        return True
    if version == 0:
        return value == "00000000-0000-0000-0000-000000000000"
    if version == "max":
        return value.lower() == "ffffffff-ffff-ffff-ffff-ffffffffffff"
    return value[14] == str(version) and value[19].lower() in ("8", "9", "a", "b")


def str_length(value: str, encoding: str | None = None) -> int:
    require_str(value, name="value", method="Str.length")
    if encoding is None:
        return len(value)
    enc = require_str(encoding, name="encoding", method="Str.length")
    return len(value.encode(enc))


def str_position(haystack: str, needle: str, offset: int = 0) -> int | None:
    require_str(haystack, name="haystack", method="Str.position")
    require_str(needle, name="needle", method="Str.position")
    off = require_int(offset, name="offset", method="Str.position")
    start = max(0, len(haystack) + off) if off < 0 else off
    pos = haystack.find(needle, start)
    return None if pos == -1 else pos


def str_word_count(string: str, characters: str | None = None) -> int:
    require_str(string, name="string", method="Str.word_count")
    if characters is None:
        return len(_NON_WORD_CHARS_DEFAULT_RE.findall(string))
    extra = require_str(characters, name="characters", method="Str.word_count")
    if not extra:
        return len(_NON_WORD_CHARS_DEFAULT_RE.findall(string))
    escaped_extra = re.escape(extra)
    pattern = re.compile(
        rf"(?:[^\W_]|[{escaped_extra}])+(?:['’-](?:[^\W_]|[{escaped_extra}])+)*"
    )
    return len(pattern.findall(string))


# ---------------------------------------------------------------------------
# Replacement, Regex, Padding & Truncation
# ---------------------------------------------------------------------------


def str_mask(
    string: str,
    character: str,
    index: int,
    length: int | None = None,
) -> str:
    require_str(string, name="string", method="Str.mask")
    require_str(character, name="character", method="Str.mask")
    idx = require_int(index, name="index", method="Str.mask")
    sub_len = None if length is None else require_int(length, name="length", method="Str.mask")
    if character == "" or string == "":
        return string
    mask_char = character[0]
    segment = str_substr(string, idx, sub_len)
    if segment == "":
        return string
    n = len(string)
    start = max(0, n + idx) if idx < 0 else min(n, idx)
    end = start + len(segment)
    return f"{string[:start]}{mask_char * len(segment)}{string[end:]}"


def str_match(pattern: str | re.Pattern[str], subject: str) -> str:
    compiled = resolve_regex(pattern, method="Str.match")
    require_str(subject, name="subject", method="Str.match")
    matched = compiled.search(subject)
    if matched is None:
        return ""
    if matched.lastindex and matched.lastindex >= 1:
        g1 = matched.group(1)
        if g1 is not None:
            return g1
    return matched.group(0)


def str_match_all(pattern: str | re.Pattern[str], subject: str) -> list[str]:
    compiled = resolve_regex(pattern, method="Str.match_all")
    require_str(subject, name="subject", method="Str.match_all")
    matches: list[str] = []
    for m in compiled.finditer(subject):
        if m.lastindex and m.lastindex >= 1 and m.group(1) is not None:
            matches.append(m.group(1))
        else:
            matches.append(m.group(0))
    return matches


def str_is_match(
    pattern: str | re.Pattern[str] | Sequence[str | re.Pattern[str]],
    value: str,
) -> bool:
    require_str(value, name="value", method="Str.is_match")
    if isinstance(pattern, (str, re.Pattern)):
        patterns: list[str | re.Pattern[str]] = [pattern]
    elif isinstance(pattern, Sequence) and not isinstance(
        pattern, (bytes, bytearray, memoryview)
    ):
        patterns = list(pattern)
    else:
        raise TypeError(
            f"Str.is_match() pattern must be str, re.Pattern, or Sequence, got {type(pattern).__name__}."
        )
    for pat in patterns:
        compiled = resolve_regex(pat, method="Str.is_match")
        if compiled.search(value) is not None:
            return True
    return False


def str_replace(
    search: str | Sequence[str],
    replace: str | Sequence[str],
    subject: str,
    case_sensitive: bool = True,
) -> str:
    require_str(subject, name="subject", method="Str.replace")
    sensitive = require_bool(case_sensitive, name="case_sensitive", method="Str.replace")

    if isinstance(search, str):
        if not isinstance(replace, str):
            raise TypeError(
                f"Str.replace() replace must be str when search is str, got {type(replace).__name__}."
            )
        if search == "":
            return subject
        if sensitive:
            return subject.replace(search, replace)
        return re.compile(re.escape(search), re.IGNORECASE).sub(
            _literal_repl(replace), subject
        )

    searches = normalize_str_sequence(search, method="Str.replace", param="search")
    if isinstance(replace, str):
        replaces = [replace] * len(searches)
    else:
        raw_replaces = normalize_str_sequence(
            replace, method="Str.replace", param="replace"
        )
        replaces = [
            raw_replaces[i] if i < len(raw_replaces) else ""
            for i in range(len(searches))
        ]

    result = subject
    for s_item, r_item in zip(searches, replaces, strict=True):
        if s_item == "":
            continue
        if sensitive:
            result = result.replace(s_item, r_item)
        else:
            result = re.compile(re.escape(s_item), re.IGNORECASE).sub(
                _literal_repl(r_item), result
            )
    return result


def str_remove(
    search: str | Sequence[str],
    subject: str,
    case_sensitive: bool = True,
) -> str:
    return str_replace(search, "", subject, case_sensitive=case_sensitive)


def str_repeat(string: str, times: int) -> str:
    require_str(string, name="string", method="Str.repeat")
    count = require_int(times, name="times", method="Str.repeat")
    if count < 0:
        raise ValueError("Str.repeat() times must be non-negative.")
    if len(string) * count > _MAX_REPEAT_OUTPUT:
        raise ValueError(
            f"Str.repeat() output exceeds maximum length of {_MAX_REPEAT_OUTPUT} characters."
        )
    return string * count


def str_replace_array(
    search: str,
    replace: Iterable[str],
    subject: str,
) -> str:
    require_str(search, name="search", method="Str.replace_array")
    require_str(subject, name="subject", method="Str.replace_array")
    if search == "":
        return subject
    return re_replace_array(re.compile(re.escape(search)), replace, subject)


def str_replace_first(search: str, replace: str, subject: str) -> str:
    require_str(search, name="search", method="Str.replace_first")
    require_str(replace, name="replace", method="Str.replace_first")
    require_str(subject, name="subject", method="Str.replace_first")
    if search == "":
        return subject
    head, sep, tail = subject.partition(search)
    return f"{head}{replace}{tail}" if sep else subject


def str_replace_last(search: str, replace: str, subject: str) -> str:
    require_str(search, name="search", method="Str.replace_last")
    require_str(replace, name="replace", method="Str.replace_last")
    require_str(subject, name="subject", method="Str.replace_last")
    if search == "":
        return subject
    head, sep, tail = subject.rpartition(search)
    return f"{head}{replace}{tail}" if sep else subject


def str_replace_start(search: str, replace: str, subject: str) -> str:
    require_str(search, name="search", method="Str.replace_start")
    require_str(replace, name="replace", method="Str.replace_start")
    require_str(subject, name="subject", method="Str.replace_start")
    if search == "" or not subject.startswith(search):
        return subject
    return f"{replace}{subject[len(search) :]}"


def str_replace_end(search: str, replace: str, subject: str) -> str:
    require_str(search, name="search", method="Str.replace_end")
    require_str(replace, name="replace", method="Str.replace_end")
    require_str(subject, name="subject", method="Str.replace_end")
    if search == "" or not subject.endswith(search):
        return subject
    return f"{subject[: -len(search)]}{replace}"


def str_replace_matches(
    pattern: str | re.Pattern[str],
    replace: str | Callable[[re.Match[str]], str],
    subject: str,
    limit: int = -1,
) -> str:
    compiled = resolve_regex(pattern, method="Str.replace_matches")
    require_str(subject, name="subject", method="Str.replace_matches")
    lim = require_int(limit, name="limit", method="Str.replace_matches")
    if lim == 0:
        return subject
    count = max(lim, 0)

    if callable(replace):
        if inspect.iscoroutinefunction(replace):
            raise TypeError(
                "Str.replace_matches() does not support async callbacks."
            )

        def _cb(match_obj: re.Match[str]) -> str:
            res = reject_awaitable_result(
                replace(match_obj), method="Str.replace_matches"
            )
            if not isinstance(res, str):
                raise TypeError(
                    f"Str.replace_matches() callback must return str, got {type(res).__name__}."
                )
            return res

        return compiled.sub(_cb, subject, count=count)

    rep_text = require_str(replace, name="replace", method="Str.replace_matches")
    return compiled.sub(rep_text, subject, count=count)


def str_reverse(value: str) -> str:
    require_str(value, name="value", method="Str.reverse")
    return value[::-1]


def str_swap(replacements: Mapping[str, str], subject: str) -> str:
    if not isinstance(replacements, Mapping):
        raise TypeError(
            f"Str.swap() map must be a Mapping[str, str], got {type(replacements).__name__}."
        )
    require_str(subject, name="subject", method="Str.swap")
    cleaned: dict[str, str] = {}
    for k, v in replacements.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise TypeError("Str.swap() mapping keys and values must both be str.")
        if k:
            cleaned[k] = v
    if not cleaned:
        return subject
    ordered_keys = sorted(cleaned.keys(), key=len, reverse=True)
    regex = re.compile("|".join(re.escape(k) for k in ordered_keys))
    return regex.sub(lambda m: cleaned[m.group(0)], subject)


def _build_pad_filler(pad: str, needed: int) -> str:
    if needed <= 0:
        return ""
    if not pad:
        raise ValueError("Padding string cannot be empty.")
    repeats = (needed // len(pad)) + 1
    return (pad * repeats)[:needed]


def _validate_pad_inputs(
    value: str, length: int, pad: str, *, method: str
) -> tuple[int, str]:
    require_str(value, name="value", method=method)
    target_len = require_int(length, name="length", method=method)
    require_str(pad, name="pad", method=method)
    if target_len < 0:
        raise ValueError(f"{method}() length must be non-negative.")
    if target_len > _MAX_REPEAT_OUTPUT:
        raise ValueError(
            f"{method}() target length exceeds maximum of {_MAX_REPEAT_OUTPUT} characters."
        )
    if not pad:
        raise ValueError(f"{method}() pad string cannot be empty.")
    return target_len, pad


def str_pad_both(value: str, length: int, pad: str = " ") -> str:
    target_len, pad_str = _validate_pad_inputs(value, length, pad, method="Str.pad_both")
    needed = target_len - len(value)
    if needed <= 0:
        return value
    left = needed // 2
    right = needed - left
    return f"{_build_pad_filler(pad_str, left)}{value}{_build_pad_filler(pad_str, right)}"


def str_pad_left(value: str, length: int, pad: str = " ") -> str:
    target_len, pad_str = _validate_pad_inputs(value, length, pad, method="Str.pad_left")
    needed = target_len - len(value)
    if needed <= 0:
        return value
    return f"{_build_pad_filler(pad_str, needed)}{value}"


def str_pad_right(value: str, length: int, pad: str = " ") -> str:
    target_len, pad_str = _validate_pad_inputs(value, length, pad, method="Str.pad_right")
    needed = target_len - len(value)
    if needed <= 0:
        return value
    return f"{value}{_build_pad_filler(pad_str, needed)}"


def str_limit(
    value: str,
    limit: int = 100,
    end: str = "...",
    *,
    preserve_words: bool = False,
) -> str:
    require_str(value, name="value", method="Str.limit")
    lim = require_int(limit, name="limit", method="Str.limit")
    require_str(end, name="end", method="Str.limit")
    preserve = require_bool(preserve_words, name="preserve_words", method="Str.limit")
    if lim < 0:
        raise ValueError("Str.limit() limit must be non-negative.")
    if len(value) <= lim:
        return value
    if lim == 0:
        return end

    prefix = value[:lim]
    if preserve and not value[lim].isspace() and not prefix[-1].isspace():
        ws_idx = max((i for i, ch in enumerate(prefix) if ch.isspace()), default=-1)
        if ws_idx > 0 and prefix[:ws_idx].strip():
            prefix = prefix[:ws_idx]
    return f"{prefix.rstrip()}{end}"


def str_excerpt(
    text: str,
    phrase: str = "",
    *,
    radius: int = 100,
    omission: str = "...",
) -> str | None:
    require_str(text, name="text", method="Str.excerpt")
    require_str(phrase, name="phrase", method="Str.excerpt")
    rad = require_int(radius, name="radius", method="Str.excerpt")
    require_str(omission, name="omission", method="Str.excerpt")
    if rad < 0:
        raise ValueError("Str.excerpt() radius must be non-negative.")

    if phrase == "":
        start_match = 0
        end_match = 0
    else:
        matched = re.search(re.escape(phrase), text, re.IGNORECASE)
        if matched is None:
            return None
        start_match = matched.start()
        end_match = matched.end()

    slice_start = max(0, start_match - rad)
    slice_end = min(len(text), end_match + rad)
    extracted = text[slice_start:slice_end].strip()
    if not extracted and not phrase:
        return ""
    prefix = omission if slice_start > 0 else ""
    suffix = omission if slice_end < len(text) else ""
    return f"{prefix}{extracted}{suffix}"


def str_words(value: str, words: int = 100, end: str = "...") -> str:
    require_str(value, name="value", method="Str.words")
    word_limit = require_int(words, name="words", method="Str.words")
    require_str(end, name="end", method="Str.words")
    if word_limit < 0:
        raise ValueError("Str.words() words must be non-negative.")
    if word_limit == 0:
        return end if value.strip() else value

    iterator = re.finditer(r"\S+", value)
    nth_end = -1
    for idx, m in enumerate(iterator, start=1):
        if idx == word_limit:
            nth_end = m.end()
            # Check if any more non-whitespace words follow
            if next(iterator, None) is None:
                return value
            return f"{value[:nth_end]}{end}"
    return value


def str_word_wrap(
    string: str,
    characters: int = 75,
    break_: str = "\n",
    cut_long_words: bool = False,
) -> str:
    require_str(string, name="string", method="Str.word_wrap")
    width = require_int(characters, name="characters", method="Str.word_wrap")
    require_str(break_, name="break_", method="Str.word_wrap")
    cut = require_bool(cut_long_words, name="cut_long_words", method="Str.word_wrap")
    if width < 1:
        raise ValueError("Str.word_wrap() characters must be >= 1.")
    if not string:
        return ""

    wrapper = textwrap.TextWrapper(
        width=width,
        break_long_words=cut,
        break_on_hyphens=False,
        drop_whitespace=True,
        replace_whitespace=False,
    )
    wrapped_lines: list[str] = []
    for raw_line in string.split("\n"):
        if not raw_line:
            wrapped_lines.append("")
        else:
            wrapped_lines.extend(wrapper.wrap(raw_line) or [""])
    return break_.join(wrapped_lines)


# ---------------------------------------------------------------------------
# Case Conversions, APA, Inflection, Slug, Transliteration, Base64
# ---------------------------------------------------------------------------


def str_lower(value: str) -> str:
    require_str(value, name="value", method="Str.lower")
    return value.lower()


def str_upper(value: str) -> str:
    require_str(value, name="value", method="Str.upper")
    return value.upper()


def str_ucfirst(string: str) -> str:
    require_str(string, name="string", method="Str.ucfirst")
    if not string:
        return string
    return string[0].upper() + string[1:]


def str_lcfirst(string: str) -> str:
    require_str(string, name="string", method="Str.lcfirst")
    if not string:
        return string
    return string[0].lower() + string[1:]


def str_ucsplit(string: str) -> list[str]:
    require_str(string, name="string", method="Str.ucsplit")
    if not string:
        return []
    segments: list[str] = []
    start = 0
    for idx in range(1, len(string)):
        if string[idx].isupper():
            segments.append(string[start:idx])
            start = idx
    segments.append(string[start:])
    return segments


def str_ucwords(string: str, separators: str = " \t\r\n\f\v") -> str:
    require_str(string, name="string", method="Str.ucwords")
    seps = require_str(separators, name="separators", method="Str.ucwords")
    if not string:
        return string
    sep_set = set(seps)
    out: list[str] = []
    cap_next = True
    for ch in string:
        if ch in sep_set:
            out.append(ch)
            cap_next = True
        elif cap_next:
            out.append(ch.upper())
            cap_next = False
        else:
            out.append(ch)
    return "".join(out)


def str_title(value: str) -> str:
    require_str(value, name="value", method="Str.title")
    if not value:
        return value
    return _TITLE_WORD_RE.sub(
        lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(),
        value,
    )


def str_apa(value: str) -> str:
    require_str(value, name="value", method="Str.apa")
    if not value:
        return value

    tokens = _APA_SPLIT_RE.split(value)
    word_indices = [idx for idx, tok in enumerate(tokens) if tok and not _APA_SPLIT_RE.fullmatch(tok)]
    if not word_indices:
        return value

    first_word_pos = word_indices[0]
    last_word_pos = word_indices[-1]
    out = list(tokens)
    force_next_cap = True

    for idx, tok in enumerate(tokens):
        if not tok:
            continue
        if _APA_SPLIT_RE.fullmatch(tok):
            if tok in ("—", "--"):
                force_next_cap = True
            continue

        stripped = tok.strip("\"'()[]{}")
        is_endpoint = idx in (first_word_pos, last_word_pos)
        if not stripped:
            continue

        if is_endpoint or force_next_cap or len(stripped) >= 4 or stripped.lower() not in _APA_MINOR_WORDS:
            out[idx] = _capitalize_preserving_prefix_punct(tok)
        else:
            out[idx] = tok.lower()

        force_next_cap = tok.rstrip("\"'()[]{}").endswith((":", ".", "?", "!"))

    return "".join(out)


def _capitalize_preserving_prefix_punct(token: str) -> str:
    for pos, ch in enumerate(token):
        if ch.isalnum():
            return f"{token[:pos]}{ch.upper()}{token[pos + 1 :].lower()}"
    return token


def str_snake(value: str, delimiter: str = "_") -> str:
    return _inflect_snake_case(value, delimiter=delimiter)


def str_kebab(value: str) -> str:
    return _inflect_snake_case(value, delimiter="-")


def str_studly(value: str) -> str:
    require_str(value, name="value", method="Str.studly")
    if not value:
        return value
    parts = _SEPARATORS_SPLIT_RE.split(value)
    return "".join(str_ucfirst(part) for part in parts if part)


def str_camel(value: str) -> str:
    return str_lcfirst(str_studly(value))


def str_headline(value: str) -> str:
    require_str(value, name="value", method="Str.headline")
    if not value:
        return value
    raw_parts = [part for part in _SEPARATORS_SPLIT_RE.split(value) if part]
    words: list[str] = []
    for part in raw_parts:
        acronym_spaced = _ACRONYM_SPLIT_RE.sub(r"\1 \2", part)
        for sub in acronym_spaced.split(" "):
            if not sub:
                continue
            pieces = str_ucsplit(sub)
            if len(pieces) > 1 and all(len(p) == 1 and p.isupper() for p in pieces):
                # Preserve all-caps acronym runs like 'API' as a single headline word
                words.append(str_title(sub))
            else:
                for piece in pieces:
                    words.append(str_title(piece))
    return " ".join(words)


def str_initials(value: str, *, capitalize: bool = False) -> str:
    require_str(value, name="value", method="Str.initials")
    cap = require_bool(capitalize, name="capitalize", method="Str.initials")
    words = value.split()
    initials = "".join(word[0] for word in words if word)
    return initials.upper() if cap else initials


def _coerce_inflection_count(
    count: float | Sized,
    *,
    method: str,
) -> float:
    if isinstance(count, bool):
        raise TypeError(f"{method}() count cannot be a bool.")
    if isinstance(count, (int, float)):
        if not math.isfinite(count):
            raise ValueError(f"{method}() count must be finite, got {count!r}.")
        return count
    if isinstance(count, (str, bytes, bytearray, memoryview)):
        raise TypeError(
            f"{method}() count must be int, float, or Sized collection, not {type(count).__name__}."
        )
    if isinstance(count, Sized):
        return len(count)
    raise TypeError(
        f"{method}() count must be int, float, or Sized collection, got {type(count).__name__}."
    )


def str_plural(
    value: str,
    count: float | Sized = 2,
    *,
    prepend_count: bool = False,
) -> str:
    require_str(value, name="value", method="Str.plural")
    prepend = require_bool(prepend_count, name="prepend_count", method="Str.plural")
    numeric_count = _coerce_inflection_count(count, method="Str.plural")
    word = _inflect_singularize(value) if abs(numeric_count) == 1 else _inflect_pluralize(value)
    if prepend:
        return f"{Number.format(numeric_count)} {word}"
    return word


def str_counted(value: str, count: float | Sized) -> str:
    require_str(value, name="value", method="Str.counted")
    numeric_count = _coerce_inflection_count(count, method="Str.counted")
    word = _inflect_singularize(value) if abs(numeric_count) == 1 else _inflect_pluralize(value)
    return f"{Number.format(numeric_count)} {word}"


def str_plural_studly(value: str, count: float | Sized = 2) -> str:
    require_str(value, name="value", method="Str.plural_studly")
    numeric_count = _coerce_inflection_count(count, method="Str.plural_studly")
    return _inflect_plural_studly(value, to_plural=abs(numeric_count) != 1)


def str_singular(value: str) -> str:
    return _inflect_singularize(value)


def str_ascii(value: str, language: str = "en") -> str:
    return _transliterate_ascii(value, language=language)


def str_transliterate(
    value: str,
    unknown: str = "?",
    strict: bool = False,
) -> str:
    return _transliterate_text(value, unknown=unknown, strict=strict)


@lru_cache(maxsize=64)
def _slug_allowed_chars_re(sep: str) -> re.Pattern[str]:
    return re.compile(rf"[^{re.escape(sep)}\w\s]+")


def str_slug(
    title: str,
    separator: str = "-",
    language: str = "en",
    dictionary: Mapping[str, str] | None = None,
) -> str:
    require_str(title, name="title", method="Str.slug")
    sep = require_str(separator, name="separator", method="Str.slug")
    lang = require_str(language, name="language", method="Str.slug")

    text = _transliterate_ascii(title, language=lang) if lang else title
    flip = "_" if sep == "-" else "-"
    text = text.replace(flip, sep)

    dict_map: Mapping[str, str] = {"@": "at"} if dictionary is None else dictionary
    if not isinstance(dict_map, Mapping):
        raise TypeError(
            f"Str.slug() dictionary must be a Mapping or None, got {type(dict_map).__name__}."
        )
    cleaned_dict: dict[str, str] = {}
    for k, v in dict_map.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise TypeError("Str.slug() dictionary keys and values must be str.")
        if k:
            cleaned_dict[k] = f"{sep}{v}{sep}"
    if cleaned_dict:
        ordered_keys = sorted(cleaned_dict.keys(), key=len, reverse=True)
        dict_re = re.compile("|".join(re.escape(k) for k in ordered_keys))

        def _dict_repl(m: re.Match[str]) -> str:
            return cleaned_dict[m.group(0)]

        text = dict_re.sub(_dict_repl, text)

    text = text.lower()
    text = _slug_allowed_chars_re(sep).sub("", text).replace(
        "_", sep if sep != "_" else "_"
    )
    # Strip non-ASCII chars if language == ""
    if not lang:
        text = "".join(ch for ch in text if ch.isascii())
    text = re.sub(r"\s+", _literal_repl(sep), text)
    if sep:
        text = re.sub(rf"(?:{re.escape(sep)})+", _literal_repl(sep), text)
        text = text.strip(sep)
    return text


def str_unslug(
    slug: str,
    separator: str = "-",
    *,
    style: UnslugStyle = "title",
) -> str:
    """Convert a delimited slug back into a title-cased or APA-cased string."""
    text = require_str(slug, name="slug", method="Str.unslug")
    sep = require_str(separator, name="separator", method="Str.unslug")
    if not sep:
        raise ValueError("Str.unslug() separator cannot be empty.")

    style_value: object = style
    if not isinstance(style_value, str):
        raise TypeError(
            f"Str.unslug() style must be a str, got {type(style_value).__name__}."
        )
    if style_value not in ("title", "apa"):
        raise ValueError(
            f"Str.unslug() style must be 'title' or 'apa', got {style_value!r}."
        )

    if not text:
        return ""

    words = [word for raw in text.split(sep) if (word := raw.strip())]
    if not words:
        return ""

    if all(word.isascii() and word.isalnum() for word in words):
        if style_value == "apa":
            last_idx = len(words) - 1
            return " ".join(
                word.capitalize()
                if (
                    idx == 0
                    or idx == last_idx
                    or len(word) >= 4
                    or word.lower() not in _APA_MINOR_WORDS
                )
                else word.lower()
                for idx, word in enumerate(words)
            )
        return " ".join(word.capitalize() for word in words)

    joined = " ".join(words)
    return str_apa(joined) if style_value == "apa" else str_title(joined)


def str_to_base64(string: str) -> str:
    require_str(string, name="string", method="Str.to_base64")
    return base64.b64encode(string.encode("utf-8")).decode("ascii")


def str_from_base64(string: str, *, strict: bool = False) -> str:
    require_str(string, name="string", method="Str.from_base64")
    is_strict = require_bool(strict, name="strict", method="Str.from_base64")
    payload = string if is_strict else "".join(string.split())
    try:
        raw = base64.b64decode(payload.encode("ascii"), validate=True)
        return raw.decode("utf-8")
    except (binascii.Error, UnicodeEncodeError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Invalid Base64 UTF-8 string.") from exc


# ---------------------------------------------------------------------------
# Scan (sscanf) & Cryptographic Hash
# ---------------------------------------------------------------------------


def _compile_scanset_re(raw_body: str, *, fmt: str) -> re.Pattern[str]:
    neg = raw_body.startswith("^")
    body = raw_body[1:] if neg else raw_body
    if not body:
        raise ValueError("Empty scanset in scan() format.")
    # Escape backslashes and handle literal ] at start if any
    escaped = body.replace("\\", "\\\\")
    if escaped.startswith("]"):
        escaped = "\\]" + escaped[1:]
    prefix = "^" if neg else ""
    try:
        return re.compile(f"[{prefix}{escaped}]+", re.DOTALL)
    except re.error as exc:
        raise ValueError(f"Invalid scanset in scan() format {fmt!r}: {exc}") from exc


def _parse_int_auto(tok: str) -> int:
    sign = 1
    body = tok
    if body.startswith("+"):
        body = body[1:]
    elif body.startswith("-"):
        sign = -1
        body = body[1:]
    if body.startswith(("0x", "0X")):
        return sign * int(body, 16)
    if len(body) > 1 and body.startswith("0"):
        return sign * int(body, 8)
    return sign * int(body, 10)


def _parse_int_hex(tok: str) -> int:
    return int(tok, 16)


def _parse_int_oct(tok: str) -> int:
    return int(tok, 8)


type _ScanStep = tuple[
    Literal["space", "literal", "chars", "regex"],
    str | re.Pattern[str] | None,
    int | None,
    bool,
    Callable[[str], Any] | None,
]


def _compile_scan_steps(fmt: str) -> list[_ScanStep]:
    if len(fmt) > _MAX_SCAN_FORMAT_LEN:
        raise ValueError(
            f"scan() format exceeds maximum length of {_MAX_SCAN_FORMAT_LEN} characters."
        )
    steps: list[_ScanStep] = []
    idx = 0
    n = len(fmt)

    while idx < n:
        ch = fmt[idx]
        if ch.isspace():
            while idx < n and fmt[idx].isspace():
                idx += 1
            steps.append(("space", None, None, True, None))
            continue

        if ch != "%":
            lit_start = idx
            while idx < n and fmt[idx] != "%" and not fmt[idx].isspace():
                idx += 1
            steps.append(("literal", fmt[lit_start:idx], None, True, None))
            continue

        idx += 1
        if idx < n and fmt[idx] == "%":
            steps.append(("literal", "%", None, True, None))
            idx += 1
            continue

        suppress = False
        if idx < n and fmt[idx] == "*":
            suppress = True
            idx += 1

        width_digits: list[str] = []
        while idx < n and fmt[idx].isdigit():
            width_digits.append(fmt[idx])
            idx += 1
        width = int("".join(width_digits)) if width_digits else None
        if width is not None:
            if width < 1:
                raise ValueError(f"scan() field width must be >= 1, got {width}.")
            if width > _MAX_SCAN_WIDTH:
                raise ValueError(
                    f"scan() field width exceeds maximum of {_MAX_SCAN_WIDTH}."
                )

        if idx >= n:
            raise ValueError(f"Incomplete format specifier in scan() format {fmt!r}.")
        spec = fmt[idx]
        idx += 1

        if spec == "s":
            steps.append(("regex", _SCAN_S_RE, width, suppress, str))
        elif spec == "d":
            steps.append(("regex", _SCAN_D_RE, width, suppress, int))
        elif spec == "u":
            steps.append(("regex", _SCAN_U_RE, width, suppress, int))
        elif spec == "i":
            steps.append(("regex", _SCAN_I_RE, width, suppress, _parse_int_auto))
        elif spec in ("x", "X"):
            steps.append(("regex", _SCAN_X_RE, width, suppress, _parse_int_hex))
        elif spec == "o":
            steps.append(("regex", _SCAN_O_RE, width, suppress, _parse_int_oct))
        elif spec in ("f", "e", "E", "g", "G"):
            steps.append(("regex", _SCAN_F_RE, width, suppress, float))
        elif spec == "c":
            c_count = width if width is not None else 1
            steps.append(("chars", None, c_count, suppress, str))
        elif spec == "[":
            body_start = idx
            if idx < n and fmt[idx] == "^":
                idx += 1
            if idx < n and fmt[idx] == "]":
                idx += 1
            while idx < n and fmt[idx] != "]":
                idx += 1
            if idx >= n or fmt[idx] != "]":
                raise ValueError(f"Unclosed scanset in scan() format {fmt!r}.")
            raw_set = fmt[body_start:idx]
            idx += 1
            compiled_set = _compile_scanset_re(raw_set, fmt=fmt)
            steps.append(("regex", compiled_set, width, suppress, str))
        else:
            raise ValueError(
                f"Unsupported format specifier %{spec} in scan() format {fmt!r}."
            )

    return steps


def str_scan(string: str, format_str: str) -> list[Any]:
    require_str(string, name="string", method="Stringable.scan")
    require_str(format_str, name="format_str", method="Stringable.scan")
    steps = _compile_scan_steps(format_str)
    pos = 0
    n = len(string)
    out: list[Any] = []

    for kind, matcher, width, suppress, conv in steps:
        if kind == "space":
            while pos < n and string[pos].isspace():
                pos += 1
        elif kind == "literal":
            if not isinstance(matcher, str) or not string.startswith(matcher, pos):
                return []
            pos += len(matcher)
        elif kind == "chars":
            c_count = width if width is not None else 1
            endpos = pos + c_count
            if endpos > n:
                return []
            if not suppress:
                out.append(string[pos:endpos])
            pos = endpos
        else:
            if not isinstance(matcher, re.Pattern):
                return []
            endpos = min(n, pos + width) if width is not None else n
            matched = matcher.match(string, pos, endpos)
            if matched is None:
                return []
            pos = matched.end()
            if not suppress and conv is not None:
                out.append(conv(matched.group(0)))

    return out


def str_hash(value: str, algorithm: str = "sha256") -> str:
    require_str(value, name="value", method="Stringable.hash")
    algo = require_str(algorithm, name="algorithm", method="Stringable.hash").strip()
    if not algo:
        raise ValueError(f"Unsupported hash algorithm {algorithm!r}.")
    try:
        hasher = hashlib.new(algo)
    except ValueError as exc:
        raise ValueError(f"Unsupported hash algorithm {algorithm!r}.") from exc
    if hasher.digest_size == 0:
        raise ValueError(f"Unsupported hash algorithm {algorithm!r}.")
    hasher.update(value.encode("utf-8"))
    return hasher.hexdigest()


# ---------------------------------------------------------------------------
# CSPRNG Random Strings, Passwords, UUIDs, ULIDs & ContextVar-Safe Fakes
# ---------------------------------------------------------------------------


def _call_factory_no_or_one_arg[R](
    factory: Callable[..., R],
    arg: Any,
    *,
    method: str,
) -> R:
    arity = accepts_optional_positional_count(factory)
    raw = factory(arg) if arity >= 1 else factory()
    return reject_awaitable_result(raw, method=method)


def str_random(length: int = 16) -> str:
    target_len = require_int(length, name="length", method="Str.random")
    if target_len < 0:
        raise ValueError("Str.random() length must be non-negative.")
    if target_len > _MAX_REPEAT_OUTPUT:
        raise ValueError(
            f"Str.random() length exceeds maximum of {_MAX_REPEAT_OUTPUT} characters."
        )
    factory = _RANDOM_FACTORY_VAR.get() or _RANDOM_FACTORY_GLOBAL
    if factory is not None:
        result = _call_factory_no_or_one_arg(factory, target_len, method="Str.random")
        return require_str(result, name="fake factory result", method="Str.random")
    return "".join(secrets.choice(_ALPHANUM_CHARS) for _ in range(target_len))


def str_password(
    length: int = 32,
    *,
    letters: bool = True,
    numbers: bool = True,
    symbols: bool = True,
    spaces: bool = False,
) -> str:
    target_len = require_int(length, name="length", method="Str.password")
    use_letters = require_bool(letters, name="letters", method="Str.password")
    use_numbers = require_bool(numbers, name="numbers", method="Str.password")
    use_symbols = require_bool(symbols, name="symbols", method="Str.password")
    use_spaces = require_bool(spaces, name="spaces", method="Str.password")

    if target_len < 1:
        raise ValueError("Str.password() length must be >= 1.")
    if target_len > _MAX_REPEAT_OUTPUT:
        raise ValueError(
            f"Str.password() length exceeds maximum of {_MAX_REPEAT_OUTPUT} characters."
        )

    pools: list[str] = []
    if use_letters:
        pools.append(_PASSWORD_LETTERS)
    if use_numbers:
        pools.append(_PASSWORD_NUMBERS)
    if use_symbols:
        pools.append(_PASSWORD_SYMBOLS)
    if use_spaces:
        pools.append(" ")
    if not pools:
        raise ValueError("Str.password() requires at least one character group enabled.")

    combined = "".join(pools)
    chars: list[str] = []
    if target_len >= len(pools):
        for pool in pools:
            chars.append(secrets.choice(pool))
    while len(chars) < target_len:
        chars.append(secrets.choice(combined))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _coerce_uuid_result(raw: object, *, method: str) -> uuid.UUID:
    if isinstance(raw, uuid.UUID):
        return raw
    if isinstance(raw, str):
        return uuid.UUID(raw)
    raise TypeError(
        f"{method}() fake factory must return uuid.UUID or UUID str, got {type(raw).__name__}."
    )


def _datetime_to_unix_ms(dt: datetime | None, *, method: str) -> int:
    if dt is None:
        return time.time_ns() // 1_000_000
    if not isinstance(dt, datetime):
        raise TypeError(f"{method}() time must be datetime or None, got {type(dt).__name__}.")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(
            f"{method}() time must be a timezone-aware datetime (e.g. now())."
        )
    ms = int(dt.timestamp() * 1000)
    if ms < 0 or ms > 0xFFFFFFFFFFFF:
        raise ValueError(f"{method}() timestamp out of 48-bit millisecond range.")
    return ms


def str_uuid() -> uuid.UUID:
    factory = _UUID_FACTORY_VAR.get() or _UUID_FACTORY_GLOBAL
    if factory is not None:
        return _coerce_uuid_result(
            _call_factory_no_or_one_arg(factory, None, method="Str.uuid"),
            method="Str.uuid",
        )
    raw = bytearray(secrets.token_bytes(16))
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return uuid.UUID(bytes=bytes(raw))


def str_ordered_uuid() -> uuid.UUID:
    global _LAST_ORDERED_MS, _LAST_ORDERED_SEQ
    factory = _UUID_FACTORY_VAR.get() or _UUID_FACTORY_GLOBAL
    if factory is not None:
        return _coerce_uuid_result(
            _call_factory_no_or_one_arg(factory, None, method="Str.ordered_uuid"),
            method="Str.ordered_uuid",
        )
    with _ID_LOCK:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _LAST_ORDERED_MS:
            _LAST_ORDERED_MS = now_ms
            _LAST_ORDERED_SEQ = secrets.randbits(12)
        else:
            _LAST_ORDERED_SEQ += 1
            if _LAST_ORDERED_SEQ > 0xFFF:
                _LAST_ORDERED_MS += 1
                _LAST_ORDERED_SEQ = 0
        ts_ms = _LAST_ORDERED_MS
        seq = _LAST_ORDERED_SEQ

    rand_b = secrets.randbits(62)
    value_int = (
        ((ts_ms & 0xFFFFFFFFFFFF) << 80)
        | (0x4 << 76)
        | ((seq & 0xFFF) << 64)
        | (0b10 << 62)
        | rand_b
    )
    return uuid.UUID(int=value_int)


def str_uuid7(time_arg: datetime | None = None) -> uuid.UUID:
    global _LAST_UUID7_MS, _LAST_UUID7_SEQ
    factory = _UUID_FACTORY_VAR.get() or _UUID_FACTORY_GLOBAL
    if factory is not None:
        return _coerce_uuid_result(
            _call_factory_no_or_one_arg(factory, time_arg, method="Str.uuid7"),
            method="Str.uuid7",
        )

    explicit = time_arg is not None
    ts_ms = _datetime_to_unix_ms(time_arg, method="Str.uuid7")
    if explicit:
        rand_a = secrets.randbits(12)
    else:
        with _ID_LOCK:
            if ts_ms > _LAST_UUID7_MS:
                _LAST_UUID7_MS = ts_ms
                _LAST_UUID7_SEQ = secrets.randbits(12)
            else:
                _LAST_UUID7_SEQ += 1
                if _LAST_UUID7_SEQ > 0xFFF:
                    _LAST_UUID7_MS += 1
                    _LAST_UUID7_SEQ = 0
            ts_ms = _LAST_UUID7_MS
            rand_a = _LAST_UUID7_SEQ

    rand_b = secrets.randbits(62)
    value_int = (
        ((ts_ms & 0xFFFFFFFFFFFF) << 80)
        | (0x7 << 76)
        | ((rand_a & 0xFFF) << 64)
        | (0b10 << 62)
        | rand_b
    )
    return uuid.UUID(int=value_int)


def _encode_ulid(ts_ms: int, rand_80: int) -> str:
    chars = ["0"] * 26
    t = ts_ms
    for pos in range(9, -1, -1):
        chars[pos] = _CROCKFORD_BASE32_LOWER[t & 0x1F]
        t >>= 5
    r = rand_80
    for pos in range(25, 9, -1):
        chars[pos] = _CROCKFORD_BASE32_LOWER[r & 0x1F]
        r >>= 5
    return "".join(chars)


def str_ulid(time_arg: datetime | None = None) -> str:
    global _LAST_ULID_MS, _LAST_ULID_RAND
    factory = _ULID_FACTORY_VAR.get() or _ULID_FACTORY_GLOBAL
    if factory is not None:
        raw = _call_factory_no_or_one_arg(factory, time_arg, method="Str.ulid")
        return require_str(raw, name="fake factory result", method="Str.ulid")

    explicit = time_arg is not None
    ts_ms = _datetime_to_unix_ms(time_arg, method="Str.ulid")
    if explicit:
        rand_80 = secrets.randbits(80)
        return _encode_ulid(ts_ms, rand_80)

    with _ID_LOCK:
        if ts_ms > _LAST_ULID_MS:
            _LAST_ULID_MS = ts_ms
            _LAST_ULID_RAND = secrets.randbits(80)
        else:
            _LAST_ULID_RAND += 1
            if _LAST_ULID_RAND >= (1 << 80):
                _LAST_ULID_MS += 1
                _LAST_ULID_RAND = 0
        return _encode_ulid(_LAST_ULID_MS, _LAST_ULID_RAND)


def create_random_strings_using(factory: RandomStringFactory | None) -> None:
    global _RANDOM_FACTORY_GLOBAL
    if factory is not None and not callable(factory):
        raise TypeError("create_random_strings_using() expects a callable or None.")
    _RANDOM_FACTORY_GLOBAL = factory


def create_random_strings_normally() -> None:
    global _RANDOM_FACTORY_GLOBAL
    _RANDOM_FACTORY_GLOBAL = None


@contextmanager
def fake_random_strings(factory: RandomStringFactory) -> Generator[None, None, None]:
    if not callable(factory):
        raise TypeError("fake_random_strings() expects a callable.")
    token = _RANDOM_FACTORY_VAR.set(factory)
    try:
        yield
    finally:
        _RANDOM_FACTORY_VAR.reset(token)


def create_uuids_using(factory: UuidFactory | None) -> None:
    global _UUID_FACTORY_GLOBAL
    if factory is not None and not callable(factory):
        raise TypeError("create_uuids_using() expects a callable or None.")
    _UUID_FACTORY_GLOBAL = factory


def create_uuids_normally() -> None:
    global _UUID_FACTORY_GLOBAL
    _UUID_FACTORY_GLOBAL = None


@contextmanager
def fake_uuids(factory: UuidFactory) -> Generator[None, None, None]:
    if not callable(factory):
        raise TypeError("fake_uuids() expects a callable.")
    token = _UUID_FACTORY_VAR.set(factory)
    try:
        yield
    finally:
        _UUID_FACTORY_VAR.reset(token)


def create_ulids_using(factory: UlidFactory | None) -> None:
    global _ULID_FACTORY_GLOBAL
    if factory is not None and not callable(factory):
        raise TypeError("create_ulids_using() expects a callable or None.")
    _ULID_FACTORY_GLOBAL = factory


def create_ulids_normally() -> None:
    global _ULID_FACTORY_GLOBAL
    _ULID_FACTORY_GLOBAL = None


@contextmanager
def fake_ulids(factory: UlidFactory) -> Generator[None, None, None]:
    if not callable(factory):
        raise TypeError("fake_ulids() expects a callable.")
    token = _ULID_FACTORY_VAR.set(factory)
    try:
        yield
    finally:
        _ULID_FACTORY_VAR.reset(token)
