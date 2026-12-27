"""
Immutable fluent ``Stringable`` value object for chainable string manipulation in SwiftPY.
"""

from __future__ import annotations

import builtins
import posixpath
import re
from collections.abc import Callable, Iterable, Mapping, Sequence, Sized
from typing import Any, Literal, Self, overload

from swiftpy.support._markdown import (
    HtmlInputMode,
    render_inline_markdown,
    render_markdown,
    strip_html_tags,
)
from swiftpy.support._str_ops import (
    MAX_REPEAT_OUTPUT,
    UnslugStyle,
    accepts_optional_positional_count,
    class_basename,
    reject_awaitable_result,
    require_int,
    require_str,
    resolve_regex,
    str_after,
    str_after_last,
    str_apa,
    str_ascii,
    str_before,
    str_before_last,
    str_between,
    str_between_first,
    str_camel,
    str_char_at,
    str_chop_end,
    str_chop_start,
    str_contains,
    str_contains_all,
    str_counted,
    str_deduplicate,
    str_doesnt_contain,
    str_doesnt_end_with,
    str_doesnt_start_with,
    str_ends_with,
    str_excerpt,
    str_finish,
    str_from_base64,
    str_hash,
    str_headline,
    str_initials,
    str_is,
    str_is_ascii,
    str_is_json,
    str_is_match,
    str_is_ulid,
    str_is_url,
    str_is_uuid,
    str_kebab,
    str_lcfirst,
    str_length,
    str_limit,
    str_lower,
    str_ltrim,
    str_mask,
    str_match,
    str_match_all,
    str_pad_both,
    str_pad_left,
    str_pad_right,
    str_plural,
    str_position,
    str_remove,
    str_repeat,
    str_replace,
    str_replace_array,
    str_replace_end,
    str_replace_first,
    str_replace_last,
    str_replace_matches,
    str_replace_start,
    str_rtrim,
    str_scan,
    str_singular,
    str_slug,
    str_snake,
    str_squish,
    str_start,
    str_starts_with,
    str_studly,
    str_substr,
    str_substr_replace,
    str_swap,
    str_take,
    str_title,
    str_to_base64,
    str_transliterate,
    str_trim,
    str_ucfirst,
    str_ucsplit,
    str_ucwords,
    str_unslug,
    str_unwrap,
    str_upper,
    str_word_count,
    str_words,
    str_wrap,
)
from swiftpy.support.crypt import (
    DecryptException,
)
from swiftpy.support.crypt import (
    decrypt as crypt_decrypt,
)
from swiftpy.support.crypt import (
    encrypt as crypt_encrypt,
)
from swiftpy.support.html import HtmlString
from swiftpy.support.uri import Uri

type _WhenCb1 = Callable[[Stringable], Stringable | str | None]
type _WhenCb2 = Callable[[Stringable, Any], Stringable | str | None]


def _coerce_text(value: object, *, method: str) -> str:
    if isinstance(value, Stringable):
        return value._value
    if isinstance(value, str):
        return value
    raise TypeError(
        f"{method}() expects str or Stringable, got {type(value).__name__}."
    )


class Stringable:
    """
    Immutable, concurrency-safe fluent string wrapper providing chainable text operations.

    Every transforming method returns a new ``Stringable`` instance without mutating ``self``.
    Equality is strict ``Stringable``-to-``Stringable``; compare against plain ``str`` using
    ``str(s)``, ``s.value()``, or ``s.exactly(...)``.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str | Stringable = "") -> None:
        if isinstance(value, Stringable):
            self._value: str = value._value
        elif isinstance(value, str):
            self._value = value
        else:
            raise TypeError(
                f"Stringable expects a str or Stringable, got {type(value).__name__}."
            )

    def value(self) -> str:
        """Return the underlying ``str`` value."""
        return self._value

    def to_string(self) -> str:
        """Return the underlying ``str`` value."""
        return self._value

    def __str__(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"Stringable({self._value!r})"

    def __len__(self) -> int:
        return len(self._value)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Stringable):
            return NotImplemented
        return self._value == other._value

    def __hash__(self) -> int:
        return builtins.hash((type(self), self._value))

    # ------------------------------------------------------------------
    # Fluent transformations (return Stringable)
    # ------------------------------------------------------------------

    def after(self, search: str) -> Stringable:
        """Return everything after the first occurrence of ``search``."""
        return Stringable(str_after(self._value, search))

    def after_last(self, search: str) -> Stringable:
        """Return everything after the last occurrence of ``search``."""
        return Stringable(str_after_last(self._value, search))

    def apa(self) -> Stringable:
        """Convert the string to title case following APA style guidelines."""
        return Stringable(str_apa(self._value))

    def append(self, *values: str | Stringable) -> Stringable:
        """Append one or more strings onto the end of the current string."""
        parts = [
            _coerce_text(val, method="Stringable.append") for val in values
        ]
        return Stringable(f"{self._value}{''.join(parts)}")

    def ascii(self, language: str = "en") -> Stringable:
        """Transliterate the string into 7-bit ASCII."""
        return Stringable(str_ascii(self._value, language=language))

    def basename(self, suffix: str = "") -> Stringable:
        """Return the trailing name component of the path-like string."""
        require_str(suffix, name="suffix", method="Stringable.basename")
        cleaned = (
            self._value.rstrip("/") if len(self._value.rstrip("/")) > 0 else self._value
        )
        name = posixpath.basename(cleaned)
        if suffix and name.endswith(suffix):
            name = name[: -len(suffix)]
        return Stringable(name)

    def before(self, search: str) -> Stringable:
        """Return everything before the first occurrence of ``search``."""
        return Stringable(str_before(self._value, search))

    def before_last(self, search: str) -> Stringable:
        """Return everything before the last occurrence of ``search``."""
        return Stringable(str_before_last(self._value, search))

    def between(self, from_: str, to: str) -> Stringable:
        """Return the portion of the string between ``from_`` and ``to``."""
        return Stringable(str_between(self._value, from_, to))

    def between_first(self, from_: str, to: str) -> Stringable:
        """Return the smallest portion of the string between ``from_`` and ``to``."""
        return Stringable(str_between_first(self._value, from_, to))

    def camel(self) -> Stringable:
        """Convert the string to ``camelCase``."""
        return Stringable(str_camel(self._value))

    def chop_start(self, needle: str | Sequence[str]) -> Stringable:
        """Remove the first matching prefix from the start of the string."""
        return Stringable(str_chop_start(self._value, needle))

    def chop_end(self, needle: str | Sequence[str]) -> Stringable:
        """Remove the first matching suffix from the end of the string."""
        return Stringable(str_chop_end(self._value, needle))

    def class_basename(self) -> Stringable:
        """Return the class basename for a qualified class/module path string."""
        return Stringable(class_basename(self._value))

    def counted(self, count: float | Sized) -> Stringable:
        """Prefix the singular/plural form of the string with the formatted ``count``."""
        return Stringable(str_counted(self._value, count))

    def decrypt(self, *, serialize: bool = True) -> Stringable:
        """Decrypt this token using SwiftPY's AES-256-GCM ``crypt.decrypt()`` helper."""
        plain = crypt_decrypt(self._value, serialize=serialize)
        if not isinstance(plain, str):
            raise DecryptException(
                f"Stringable.decrypt() expected decrypted str, got {type(plain).__name__}."
            )
        return Stringable(plain)

    def deduplicate(self, character: str | Sequence[str] = " ") -> Stringable:
        """Replace consecutive occurrences of ``character`` with a single instance."""
        return Stringable(str_deduplicate(self._value, character=character))

    def dirname(self, levels: int = 1) -> Stringable:
        """Return the parent directory path component after ascending ``levels`` levels."""
        lvl = require_int(levels, name="levels", method="Stringable.dirname")
        if lvl < 1:
            raise ValueError("Stringable.dirname() levels must be >= 1.")
        if self._value == "":
            return Stringable("")
        stripped = self._value.rstrip("/")
        curr = stripped if stripped else "/"
        for _ in range(lvl):
            parent = posixpath.dirname(curr)
            if parent == "":
                curr = "."
                break
            curr = parent
        return Stringable(curr)

    def encrypt(self, *, serialize: bool = True) -> Stringable:
        """Encrypt the string using SwiftPY's AES-256-GCM ``crypt.encrypt()`` helper."""
        return Stringable(crypt_encrypt(self._value, serialize=serialize))

    def finish(self, cap: str) -> Stringable:
        """Ensure the string ends with a single instance of ``cap``."""
        return Stringable(str_finish(self._value, cap))

    def from_base64(self, *, strict: bool = False) -> Stringable:
        """Decode a Base64-encoded UTF-8 string."""
        return Stringable(str_from_base64(self._value, strict=strict))

    def hash(self, algorithm: str = "sha256") -> Stringable:
        """Compute the hexadecimal digest of the UTF-8 string using ``algorithm``."""
        return Stringable(str_hash(self._value, algorithm=algorithm))

    def headline(self) -> Stringable:
        """Convert cased, hyphenated, or underscored text into space-delimited title words."""
        return Stringable(str_headline(self._value))

    def initials(self, *, capitalize: bool = False) -> Stringable:
        """Return the whitespace-delimited word initials of the string."""
        return Stringable(str_initials(self._value, capitalize=capitalize))

    def inline_markdown(
        self,
        options: Mapping[str, Any] | None = None,
        *,
        html_input: HtmlInputMode | None = None,
        allow_unsafe_links: bool | None = None,
    ) -> Stringable:
        """Convert GitHub-Flavored Markdown into inline HTML."""
        return Stringable(
            render_inline_markdown(
                self._value,
                options,
                html_input=html_input,
                allow_unsafe_links=allow_unsafe_links,
            )
        )

    def kebab(self) -> Stringable:
        """Convert the string to ``kebab-case``."""
        return Stringable(str_kebab(self._value))

    def lcfirst(self) -> Stringable:
        """Lowercase the first character of the string."""
        return Stringable(str_lcfirst(self._value))

    def limit(
        self,
        limit: int = 100,
        end: str = "...",
        *,
        preserve_words: bool = False,
    ) -> Stringable:
        """Truncate the string to ``limit`` characters, appending ``end``."""
        return Stringable(
            str_limit(self._value, limit, end, preserve_words=preserve_words)
        )

    def lower(self) -> Stringable:
        """Convert the string to lowercase."""
        return Stringable(str_lower(self._value))

    def ltrim(self, charlist: str | None = None) -> Stringable:
        """Strip leading whitespace (including Unicode invisible space) or ``charlist``."""
        return Stringable(str_ltrim(self._value, charlist))

    def markdown(
        self,
        options: Mapping[str, Any] | None = None,
        *,
        html_input: HtmlInputMode | None = None,
        allow_unsafe_links: bool | None = None,
    ) -> Stringable:
        """Convert GitHub-Flavored Markdown into block HTML."""
        return Stringable(
            render_markdown(
                self._value,
                options,
                html_input=html_input,
                allow_unsafe_links=allow_unsafe_links,
            )
        )

    def mask(
        self,
        character: str,
        index: int,
        length: int | None = None,
    ) -> Stringable:
        """Mask a segment of the string with ``character``."""
        return Stringable(str_mask(self._value, character, index, length))

    def match(self, pattern: str | re.Pattern[str]) -> Stringable:
        """Return the portion of the string matching ``pattern`` (first capture group if present)."""
        return Stringable(str_match(pattern, self._value))

    def new_line(self, count: int = 1) -> Stringable:
        """Append ``count`` newline characters to the string."""
        cnt = require_int(count, name="count", method="Stringable.new_line")
        if cnt < 0:
            raise ValueError("Stringable.new_line() count must be non-negative.")
        if len(self._value) + cnt > MAX_REPEAT_OUTPUT:
            raise ValueError(
                f"Stringable.new_line() output exceeds maximum length of {MAX_REPEAT_OUTPUT} characters."
            )
        return Stringable(f"{self._value}{chr(10) * cnt}")

    def pad_both(self, length: int, pad: str = " ") -> Stringable:
        """Pad both sides of the string up to ``length``."""
        return Stringable(str_pad_both(self._value, length, pad))

    def pad_left(self, length: int, pad: str = " ") -> Stringable:
        """Pad the left side of the string up to ``length``."""
        return Stringable(str_pad_left(self._value, length, pad))

    def pad_right(self, length: int, pad: str = " ") -> Stringable:
        """Pad the right side of the string up to ``length``."""
        return Stringable(str_pad_right(self._value, length, pad))

    def pipe(self, callback: Callable[[Stringable], Any]) -> Stringable:
        """Pass ``self`` to ``callback`` and wrap its result in a ``Stringable``."""
        if not callable(callback):
            raise TypeError(
                f"Stringable.pipe() expects a callable, got {type(callback).__name__}."
            )
        res = reject_awaitable_result(callback(self), method="Stringable.pipe")
        if isinstance(res, Stringable):
            return res
        if res is None:
            return Stringable("")
        return Stringable(builtins.str(res))

    def plural(
        self,
        count: float | Sized = 2,
        *,
        prepend_count: bool = False,
    ) -> Stringable:
        """Convert the string to its singular or plural form based on ``count``."""
        return Stringable(
            str_plural(self._value, count, prepend_count=prepend_count)
        )

    def prepend(self, *values: str | Stringable) -> Stringable:
        """Prepend one or more strings onto the beginning of the current string."""
        parts = [
            _coerce_text(val, method="Stringable.prepend") for val in values
        ]
        return Stringable(f"{''.join(parts)}{self._value}")

    def remove(
        self,
        search: str | Sequence[str],
        case_sensitive: bool = True,
    ) -> Stringable:
        """Remove all occurrences of ``search`` from the string."""
        return Stringable(
            str_remove(search, self._value, case_sensitive=case_sensitive)
        )

    def repeat(self, times: int) -> Stringable:
        """Repeat the string ``times`` times."""
        return Stringable(str_repeat(self._value, times))

    def replace(
        self,
        search: str | Sequence[str],
        replace: str | Sequence[str],
        case_sensitive: bool = True,
    ) -> Stringable:
        """Replace occurrences of ``search`` with ``replace``."""
        return Stringable(
            str_replace(search, replace, self._value, case_sensitive=case_sensitive)
        )

    def replace_array(self, search: str, replace: Iterable[str]) -> Stringable:
        """Replace occurrences of ``search`` sequentially from ``replace``."""
        return Stringable(str_replace_array(search, replace, self._value))

    def replace_first(self, search: str, replace: str) -> Stringable:
        """Replace the first occurrence of ``search``."""
        return Stringable(str_replace_first(search, replace, self._value))

    def replace_last(self, search: str, replace: str) -> Stringable:
        """Replace the last occurrence of ``search``."""
        return Stringable(str_replace_last(search, replace, self._value))

    def replace_matches(
        self,
        pattern: str | re.Pattern[str],
        replace: str | Callable[[re.Match[str]], str],
        limit: int = -1,
    ) -> Stringable:
        """Replace portions matching ``pattern`` with ``replace`` or a callback."""
        return Stringable(
            str_replace_matches(pattern, replace, self._value, limit=limit)
        )

    def replace_start(self, search: str, replace: str) -> Stringable:
        """Replace ``search`` at the start of the string if present."""
        return Stringable(str_replace_start(search, replace, self._value))

    def replace_end(self, search: str, replace: str) -> Stringable:
        """Replace ``search`` at the end of the string if present."""
        return Stringable(str_replace_end(search, replace, self._value))

    def rtrim(self, charlist: str | None = None) -> Stringable:
        """Strip trailing whitespace (including Unicode invisible space) or ``charlist``."""
        return Stringable(str_rtrim(self._value, charlist))

    def singular(self) -> Stringable:
        """Convert the string to its singular English form."""
        return Stringable(str_singular(self._value))

    def slug(
        self,
        separator: str = "-",
        language: str = "en",
        dictionary: Mapping[str, str] | None = None,
    ) -> Stringable:
        """Generate a URL-friendly slug from the string."""
        return Stringable(
            str_slug(
                self._value,
                separator=separator,
                language=language,
                dictionary=dictionary,
            )
        )

    def snake(self, delimiter: str = "_") -> Stringable:
        """Convert the string to ``snake_case``."""
        return Stringable(str_snake(self._value, delimiter=delimiter))

    def squish(self) -> Stringable:
        """Trim outer whitespace and collapse internal whitespace runs to single spaces."""
        return Stringable(str_squish(self._value))

    def start(self, prefix: str) -> Stringable:
        """Ensure the string starts with a single instance of ``prefix``."""
        return Stringable(str_start(self._value, prefix))

    def strip_tags(
        self,
        allowed_tags: str | Sequence[str] | None = None,
    ) -> Stringable:
        """Remove HTML tags, optionally preserving ``allowed_tags``."""
        return Stringable(strip_html_tags(self._value, allowed_tags=allowed_tags))

    def studly(self) -> Stringable:
        """Convert the string to ``StudlyCase``."""
        return Stringable(str_studly(self._value))

    def substr(self, start: int, length: int | None = None) -> Stringable:
        """Return a substring starting at ``start`` with optional ``length``."""
        return Stringable(str_substr(self._value, start, length))

    def substr_replace(
        self,
        replace: str,
        offset: int = 0,
        length: int | None = None,
    ) -> Stringable:
        """Replace text within a slice starting at ``offset``."""
        return Stringable(
            str_substr_replace(self._value, replace, offset=offset, length=length)
        )

    def swap(self, replacements: Mapping[str, str]) -> Stringable:
        """Simultaneously swap multiple substrings using ``replacements``."""
        return Stringable(str_swap(replacements, self._value))

    def take(self, limit: int) -> Stringable:
        """Take ``limit`` characters from the start (or end if negative) of the string."""
        return Stringable(str_take(self._value, limit))

    def tap(self, callback: Callable[[Stringable], Any]) -> Self:
        """Invoke ``callback(self)`` for inspection and return ``self``."""
        if not callable(callback):
            raise TypeError(
                f"Stringable.tap() expects a callable, got {type(callback).__name__}."
            )
        reject_awaitable_result(callback(self), method="Stringable.tap")
        return self

    def title(self) -> Stringable:
        """Convert the string to ``Title Case``."""
        return Stringable(str_title(self._value))

    def to_base64(self) -> Stringable:
        """Encode the UTF-8 string as Base64."""
        return Stringable(str_to_base64(self._value))

    def transliterate(self, unknown: str = "?", strict: bool = False) -> Stringable:
        """Transliterate Unicode characters into their closest ASCII equivalents."""
        return Stringable(
            str_transliterate(self._value, unknown=unknown, strict=strict)
        )

    def trim(self, charlist: str | None = None) -> Stringable:
        """Strip whitespace (including Unicode invisible space) or ``charlist`` from both ends."""
        return Stringable(str_trim(self._value, charlist))

    def ucfirst(self) -> Stringable:
        """Capitalize the first character of the string."""
        return Stringable(str_ucfirst(self._value))

    def ucwords(self, separators: str = " \t\r\n\f\v") -> Stringable:
        """Uppercase the first character of each word."""
        return Stringable(str_ucwords(self._value, separators=separators))

    def unslug(
        self,
        separator: str = "-",
        *,
        style: UnslugStyle = "title",
    ) -> Stringable:
        """Convert the delimited slug back into a title-cased or APA-cased string."""
        return Stringable(str_unslug(self._value, separator, style=style))

    def unwrap(self, before: str, after: str | None = None) -> Stringable:
        """Remove ``before`` and ``after`` wrappers from the ends of the string."""
        return Stringable(str_unwrap(self._value, before, after))

    def upper(self) -> Stringable:
        """Convert the string to uppercase."""
        return Stringable(str_upper(self._value))

    def words(self, words: int = 100, end: str = "...") -> Stringable:
        """Limit the number of whitespace-separated words in the string."""
        return Stringable(str_words(self._value, words=words, end=end))

    def wrap(self, before: str, after: str | None = None) -> Stringable:
        """Wrap the string with ``before`` and ``after``."""
        return Stringable(str_wrap(self._value, before, after))

    # ------------------------------------------------------------------
    # Terminal inspections, splitting & value conversions
    # ------------------------------------------------------------------

    def char_at(self, index: int) -> str | None:
        """Return the character at ``index`` or ``None`` if out of bounds."""
        return str_char_at(self._value, index)

    def contains(
        self,
        needles: str | Sequence[str],
        ignore_case: bool = False,
    ) -> bool:
        """Return ``True`` if the string contains any value in ``needles``."""
        return str_contains(self._value, needles, ignore_case=ignore_case)

    def contains_all(
        self,
        needles: Sequence[str],
        ignore_case: bool = False,
    ) -> bool:
        """Return ``True`` if the string contains every value in ``needles``."""
        return str_contains_all(self._value, needles, ignore_case=ignore_case)

    def doesnt_contain(
        self,
        needles: str | Sequence[str],
        ignore_case: bool = False,
    ) -> bool:
        """Return ``True`` if the string contains none of ``needles``."""
        return str_doesnt_contain(self._value, needles, ignore_case=ignore_case)

    def doesnt_end_with(self, needles: str | Sequence[str]) -> bool:
        """Return ``True`` if the string ends with none of ``needles``."""
        return str_doesnt_end_with(self._value, needles)

    def doesnt_start_with(self, needles: str | Sequence[str]) -> bool:
        """Return ``True`` if the string starts with none of ``needles``."""
        return str_doesnt_start_with(self._value, needles)

    def ends_with(self, needles: str | Sequence[str]) -> bool:
        """Return ``True`` if the string ends with any value in ``needles``."""
        return str_ends_with(self._value, needles)

    def exactly(self, value: str | Stringable) -> bool:
        """Return ``True`` when the string equals ``value``."""
        other = _coerce_text(value, method="Stringable.exactly")
        return self._value == other

    def excerpt(
        self,
        phrase: str = "",
        *,
        radius: int = 100,
        omission: str = "...",
    ) -> str | None:
        """Extract an excerpt around the first match of ``phrase`` or ``None`` if missing."""
        return str_excerpt(self._value, phrase, radius=radius, omission=omission)

    def explode(self, delimiter: str, limit: int | None = None) -> list[str]:
        """Split the string on literal ``delimiter``."""
        require_str(delimiter, name="delimiter", method="Stringable.explode")
        if delimiter == "":
            raise ValueError("Stringable.explode() delimiter cannot be empty.")
        if limit is None:
            return self._value.split(delimiter)
        lim = require_int(limit, name="limit", method="Stringable.explode")
        if lim == 0:
            return [self._value]
        if lim > 0:
            return self._value.split(delimiter, lim - 1)
        parts = self._value.split(delimiter)
        return parts[:lim] if -lim < len(parts) else []

    def is_(
        self,
        pattern: str | Sequence[str],
        ignore_case: bool = False,
    ) -> bool:
        """Return ``True`` if the string matches wildcard pattern(s)."""
        return str_is(pattern, self._value, ignore_case=ignore_case)

    def is_ascii(self) -> bool:
        """Return ``True`` if the string contains only 7-bit ASCII characters."""
        return str_is_ascii(self._value)

    def is_blank(self) -> bool:
        """Return ``True`` if the string is empty or whitespace-only."""
        return str_trim(self._value) == ""

    def is_not_blank(self) -> bool:
        """Return ``True`` if the string contains non-whitespace characters."""
        return not self.is_blank()

    def is_empty(self) -> bool:
        """Return ``True`` if the string is empty."""
        return self._value == ""

    def is_not_empty(self) -> bool:
        """Return ``True`` if the string is non-empty."""
        return self._value != ""

    def is_json(self) -> bool:
        """Return ``True`` if the string is valid strict JSON."""
        return str_is_json(self._value)

    def is_match(
        self,
        pattern: str | re.Pattern[str] | Sequence[str | re.Pattern[str]],
    ) -> bool:
        """Return ``True`` if the string matches any regex in ``pattern``."""
        return str_is_match(pattern, self._value)

    def is_ulid(self) -> bool:
        """Return ``True`` if the string is a valid 26-character ULID."""
        return str_is_ulid(self._value)

    def is_url(self, protocols: Sequence[str] | None = None) -> bool:
        """Return ``True`` if the string is a valid URL."""
        return str_is_url(self._value, protocols=protocols)

    def is_uuid(self, version: int | Literal["max"] | None = None) -> bool:
        """Return ``True`` if the string is a valid canonical UUID."""
        return str_is_uuid(self._value, version=version)

    def length(self, encoding: str | None = None) -> int:
        """Return character length (or encoded byte length when ``encoding`` is set)."""
        return str_length(self._value, encoding=encoding)

    def match_all(self, pattern: str | re.Pattern[str]) -> list[str]:
        """Return all regex matches (or first capture groups) in the string."""
        return str_match_all(pattern, self._value)

    def position(self, needle: str, offset: int = 0) -> int | None:
        """Return the index of the first occurrence of ``needle`` or ``None`` if absent."""
        return str_position(self._value, needle, offset=offset)

    def scan(self, format_str: str) -> list[Any]:
        """Parse formatted tokens from the string using ``sscanf``-style specifiers."""
        return str_scan(self._value, format_str)

    def split(
        self,
        pattern: str | re.Pattern[str] | int,
        limit: int = -1,
        flags: int = 0,
    ) -> list[str]:
        """Split the string using a regex ``pattern`` or fixed chunk size ``int``."""
        if isinstance(pattern, bool):
            raise TypeError("Stringable.split() pattern cannot be a bool.")
        if isinstance(pattern, int):
            if pattern < 1:
                raise ValueError("Stringable.split() chunk length must be >= 1.")
            if not self._value:
                return []
            return [
                self._value[idx : idx + pattern]
                for idx in range(0, len(self._value), pattern)
            ]

        compiled = resolve_regex(pattern, method="Stringable.split", flags=flags)
        lim = require_int(limit, name="limit", method="Stringable.split")
        if lim == 0:
            return [self._value]
        maxsplit = 0 if lim < 0 else lim - 1
        return [part for part in compiled.split(self._value, maxsplit=maxsplit) if part != ""]

    def starts_with(self, needles: str | Sequence[str]) -> bool:
        """Return ``True`` if the string starts with any value in ``needles``."""
        return str_starts_with(self._value, needles)

    def test(self, pattern: str | re.Pattern[str]) -> bool:
        """Return ``True`` if the string matches regular expression ``pattern``."""
        return self.is_match(pattern)

    def to_html_string(self) -> HtmlString:
        """Wrap the string in an unescaped ``HtmlString``."""
        return HtmlString(self._value)

    def to_uri(self) -> Uri:
        """Convert the string into an immutable ``Uri`` instance."""
        return Uri.of(self._value)

    def ucsplit(self) -> list[str]:
        """Split the string at uppercase character boundaries."""
        return str_ucsplit(self._value)

    def word_count(self, characters: str | None = None) -> int:
        """Count the number of words in the string."""
        return str_word_count(self._value, characters=characters)

    # ------------------------------------------------------------------
    # Conditional combinators (when*)
    # ------------------------------------------------------------------

    def _invoke_when_branch(
        self,
        fn: Callable[..., Any],
        arg: Any,
        *,
        method: str,
    ) -> Stringable:
        arity = accepts_optional_positional_count(fn)
        res = fn(self, arg) if arity >= 2 else fn(self)
        res = reject_awaitable_result(res, method=method)
        if res is None:
            return self
        if isinstance(res, Stringable):
            return res
        if isinstance(res, str):
            return Stringable(res)
        raise TypeError(
            f"{method}() callback must return Stringable, str, or None, got {type(res).__name__}."
        )

    def _apply_when(
        self,
        matched: bool,
        callback: Callable[..., Any],
        default: Callable[..., Any] | None,
        cond_arg: Any,
        *,
        method: str,
    ) -> Stringable:
        if not callable(callback):
            raise TypeError(
                f"{method}() callback must be callable, got {type(callback).__name__}."
            )
        if default is not None and not callable(default):
            raise TypeError(
                f"{method}() default must be callable or None, got {type(default).__name__}."
            )
        if matched:
            return self._invoke_when_branch(callback, cond_arg, method=method)
        if default is not None:
            return self._invoke_when_branch(default, cond_arg, method=method)
        return self

    @overload
    def when(
        self,
        value: Any,
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when(
        self,
        value: Any,
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when(
        self,
        value: Any,
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when(
        self,
        value: Any,
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when(
        self,
        value: Any,
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` when ``value`` (or ``value(self)``) is truthy."""
        resolved = value
        if callable(value) and not isinstance(value, type):
            resolved = reject_awaitable_result(value(self), method="Stringable.when")
        return self._apply_when(
            bool(resolved),
            callback,
            default,
            resolved,
            method="Stringable.when",
        )

    @overload
    def when_contains(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    @overload
    def when_contains(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb2,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    @overload
    def when_contains(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    @overload
    def when_contains(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb1,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    def when_contains(
        self,
        needles: str | Sequence[str],
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
        *,
        ignore_case: bool = False,
    ) -> Stringable:
        """Execute ``callback`` if the string contains any value in ``needles``."""
        return self._apply_when(
            self.contains(needles, ignore_case=ignore_case),
            callback,
            default,
            needles,
            method="Stringable.when_contains",
        )

    @overload
    def when_contains_all(
        self,
        needles: Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    @overload
    def when_contains_all(
        self,
        needles: Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb2,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    @overload
    def when_contains_all(
        self,
        needles: Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    @overload
    def when_contains_all(
        self,
        needles: Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb1,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    def when_contains_all(
        self,
        needles: Sequence[str],
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
        *,
        ignore_case: bool = False,
    ) -> Stringable:
        """Execute ``callback`` if the string contains all values in ``needles``."""
        return self._apply_when(
            self.contains_all(needles, ignore_case=ignore_case),
            callback,
            default,
            needles,
            method="Stringable.when_contains_all",
        )

    @overload
    def when_doesnt_end_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_doesnt_end_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_doesnt_end_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_doesnt_end_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_doesnt_end_with(
        self,
        needles: str | Sequence[str],
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string ends with none of ``needles``."""
        return self._apply_when(
            self.doesnt_end_with(needles),
            callback,
            default,
            needles,
            method="Stringable.when_doesnt_end_with",
        )

    @overload
    def when_doesnt_start_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_doesnt_start_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_doesnt_start_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_doesnt_start_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_doesnt_start_with(
        self,
        needles: str | Sequence[str],
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string starts with none of ``needles``."""
        return self._apply_when(
            self.doesnt_start_with(needles),
            callback,
            default,
            needles,
            method="Stringable.when_doesnt_start_with",
        )

    @overload
    def when_empty(
        self,
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_empty(
        self,
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_empty(
        self,
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_empty(
        self,
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_empty(
        self,
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string is empty."""
        return self._apply_when(
            self.is_empty(),
            callback,
            default,
            self._value,
            method="Stringable.when_empty",
        )

    @overload
    def when_not_empty(
        self,
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_not_empty(
        self,
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_not_empty(
        self,
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_not_empty(
        self,
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_not_empty(
        self,
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string is not empty."""
        return self._apply_when(
            self.is_not_empty(),
            callback,
            default,
            self._value,
            method="Stringable.when_not_empty",
        )

    @overload
    def when_starts_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_starts_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_starts_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_starts_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_starts_with(
        self,
        needles: str | Sequence[str],
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string starts with any value in ``needles``."""
        return self._apply_when(
            self.starts_with(needles),
            callback,
            default,
            needles,
            method="Stringable.when_starts_with",
        )

    @overload
    def when_ends_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_ends_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_ends_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_ends_with(
        self,
        needles: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_ends_with(
        self,
        needles: str | Sequence[str],
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string ends with any value in ``needles``."""
        return self._apply_when(
            self.ends_with(needles),
            callback,
            default,
            needles,
            method="Stringable.when_ends_with",
        )

    @overload
    def when_exactly(
        self,
        value: str | Stringable,
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_exactly(
        self,
        value: str | Stringable,
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_exactly(
        self,
        value: str | Stringable,
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_exactly(
        self,
        value: str | Stringable,
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_exactly(
        self,
        value: str | Stringable,
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string exactly equals ``value``."""
        return self._apply_when(
            self.exactly(value),
            callback,
            default,
            value,
            method="Stringable.when_exactly",
        )

    @overload
    def when_not_exactly(
        self,
        value: str | Stringable,
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_not_exactly(
        self,
        value: str | Stringable,
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_not_exactly(
        self,
        value: str | Stringable,
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_not_exactly(
        self,
        value: str | Stringable,
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_not_exactly(
        self,
        value: str | Stringable,
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string does not equal ``value``."""
        return self._apply_when(
            not self.exactly(value),
            callback,
            default,
            value,
            method="Stringable.when_not_exactly",
        )

    @overload
    def when_is(
        self,
        pattern: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    @overload
    def when_is(
        self,
        pattern: str | Sequence[str],
        callback: _WhenCb1,
        default: _WhenCb2,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    @overload
    def when_is(
        self,
        pattern: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    @overload
    def when_is(
        self,
        pattern: str | Sequence[str],
        callback: _WhenCb2,
        default: _WhenCb1,
        *,
        ignore_case: bool = False,
    ) -> Stringable: ...

    def when_is(
        self,
        pattern: str | Sequence[str],
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
        *,
        ignore_case: bool = False,
    ) -> Stringable:
        """Execute ``callback`` if the string matches wildcard ``pattern``."""
        return self._apply_when(
            self.is_(pattern, ignore_case=ignore_case),
            callback,
            default,
            pattern,
            method="Stringable.when_is",
        )

    @overload
    def when_is_ascii(
        self,
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_is_ascii(
        self,
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_is_ascii(
        self,
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_is_ascii(
        self,
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_is_ascii(
        self,
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string contains only 7-bit ASCII."""
        return self._apply_when(
            self.is_ascii(),
            callback,
            default,
            self._value,
            method="Stringable.when_is_ascii",
        )

    @overload
    def when_is_ulid(
        self,
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_is_ulid(
        self,
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_is_ulid(
        self,
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_is_ulid(
        self,
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_is_ulid(
        self,
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string is a valid ULID."""
        return self._apply_when(
            self.is_ulid(),
            callback,
            default,
            self._value,
            method="Stringable.when_is_ulid",
        )

    @overload
    def when_is_uuid(
        self,
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
        *,
        version: int | Literal["max"] | None = None,
    ) -> Stringable: ...

    @overload
    def when_is_uuid(
        self,
        callback: _WhenCb1,
        default: _WhenCb2,
        *,
        version: int | Literal["max"] | None = None,
    ) -> Stringable: ...

    @overload
    def when_is_uuid(
        self,
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
        *,
        version: int | Literal["max"] | None = None,
    ) -> Stringable: ...

    @overload
    def when_is_uuid(
        self,
        callback: _WhenCb2,
        default: _WhenCb1,
        *,
        version: int | Literal["max"] | None = None,
    ) -> Stringable: ...

    def when_is_uuid(
        self,
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
        *,
        version: int | Literal["max"] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string is a valid UUID."""
        return self._apply_when(
            self.is_uuid(version=version),
            callback,
            default,
            self._value,
            method="Stringable.when_is_uuid",
        )

    @overload
    def when_test(
        self,
        pattern: str | re.Pattern[str],
        callback: _WhenCb1,
        default: _WhenCb1 | None = None,
    ) -> Stringable: ...

    @overload
    def when_test(
        self,
        pattern: str | re.Pattern[str],
        callback: _WhenCb1,
        default: _WhenCb2,
    ) -> Stringable: ...

    @overload
    def when_test(
        self,
        pattern: str | re.Pattern[str],
        callback: _WhenCb2,
        default: _WhenCb2 | None = None,
    ) -> Stringable: ...

    @overload
    def when_test(
        self,
        pattern: str | re.Pattern[str],
        callback: _WhenCb2,
        default: _WhenCb1,
    ) -> Stringable: ...

    def when_test(
        self,
        pattern: str | re.Pattern[str],
        callback: Callable[..., Stringable | str | None],
        default: Callable[..., Stringable | str | None] | None = None,
    ) -> Stringable:
        """Execute ``callback`` if the string matches regular expression ``pattern``."""
        return self._apply_when(
            self.test(pattern),
            callback,
            default,
            pattern,
            method="Stringable.when_test",
        )


__all__ = ["Stringable"]
