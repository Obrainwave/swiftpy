"""
Stateless ``Str`` utility facade and string helper functions for SwiftPY.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence, Sized
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, Literal, overload
from uuid import UUID

from swiftpy.support._inflector import (
    pluralize,
    singularize,
    snake_case,
)
from swiftpy.support._markdown import (
    HtmlInputMode,
    render_inline_markdown,
    render_markdown,
)
from swiftpy.support._str_ops import (
    RandomStringFactory,
    UlidFactory,
    UnslugStyle,
    UuidFactory,
    class_basename,
    create_random_strings_normally,
    create_random_strings_using,
    create_ulids_normally,
    create_ulids_using,
    create_uuids_normally,
    create_uuids_using,
    fake_random_strings,
    fake_ulids,
    fake_uuids,
    re_replace_array,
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
    str_ordered_uuid,
    str_pad_both,
    str_pad_left,
    str_pad_right,
    str_password,
    str_plural,
    str_plural_studly,
    str_position,
    str_random,
    str_remove,
    str_repeat,
    str_replace,
    str_replace_array,
    str_replace_end,
    str_replace_first,
    str_replace_last,
    str_replace_matches,
    str_replace_start,
    str_reverse,
    str_rtrim,
    str_singular,
    str_slug,
    str_snake,
    str_squish,
    str_start,
    str_starts_with,
    str_studly,
    str_substr,
    str_substr_count,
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
    str_ulid,
    str_unslug,
    str_unwrap,
    str_upper,
    str_uuid,
    str_uuid7,
    str_word_count,
    str_word_wrap,
    str_words,
    str_wrap,
)
from swiftpy.support.html import HtmlString, e
from swiftpy.support.stringable import Stringable


class Str:
    """
    Stateless Pythonic utility facade for string manipulation, inflection, Markdown rendering,
    secure random generation, UUID/ULID generation, and fluent ``Stringable`` creation.
    """

    @staticmethod
    def of(value: str | Stringable = "") -> Stringable:
        """Create an immutable fluent ``Stringable`` instance from ``value``."""
        return Stringable(value)

    @staticmethod
    def after(subject: str, search: str) -> str:
        """Return everything after the first occurrence of ``search`` in ``subject``."""
        return str_after(subject, search)

    @staticmethod
    def after_last(subject: str, search: str) -> str:
        """Return everything after the last occurrence of ``search`` in ``subject``."""
        return str_after_last(subject, search)

    @staticmethod
    def apa(value: str) -> str:
        """Convert ``value`` to title case following APA guidelines."""
        return str_apa(value)

    @staticmethod
    def ascii(value: str, language: str = "en") -> str:
        """Transliterate ``value`` into a 7-bit ASCII string."""
        return str_ascii(value, language=language)

    @staticmethod
    def before(subject: str, search: str) -> str:
        """Return everything before the first occurrence of ``search`` in ``subject``."""
        return str_before(subject, search)

    @staticmethod
    def before_last(subject: str, search: str) -> str:
        """Return everything before the last occurrence of ``search`` in ``subject``."""
        return str_before_last(subject, search)

    @staticmethod
    def between(subject: str, from_: str, to: str) -> str:
        """Return the portion of ``subject`` between ``from_`` and ``to``."""
        return str_between(subject, from_, to)

    @staticmethod
    def between_first(subject: str, from_: str, to: str) -> str:
        """Return the smallest portion of ``subject`` between ``from_`` and ``to``."""
        return str_between_first(subject, from_, to)

    @staticmethod
    def camel(value: str) -> str:
        """Convert ``value`` to ``camelCase``."""
        return str_camel(value)

    @staticmethod
    def char_at(subject: str, index: int) -> str | None:
        """Return the character at ``index``, or ``None`` if out of bounds."""
        return str_char_at(subject, index)

    @staticmethod
    def chop_start(subject: str, needle: str | Sequence[str]) -> str:
        """Remove the first matching prefix from the start of ``subject``."""
        return str_chop_start(subject, needle)

    @staticmethod
    def chop_end(subject: str, needle: str | Sequence[str]) -> str:
        """Remove the first matching suffix from the end of ``subject``."""
        return str_chop_end(subject, needle)

    @staticmethod
    def contains(
        haystack: str,
        needles: str | Sequence[str],
        ignore_case: bool = False,
    ) -> bool:
        """Determine whether ``haystack`` contains any value in ``needles``."""
        return str_contains(haystack, needles, ignore_case=ignore_case)

    @staticmethod
    def contains_all(
        haystack: str,
        needles: Sequence[str],
        ignore_case: bool = False,
    ) -> bool:
        """Determine whether ``haystack`` contains every value in ``needles``."""
        return str_contains_all(haystack, needles, ignore_case=ignore_case)

    @staticmethod
    def counted(value: str, count: float | Sized) -> str:
        """Convert ``value`` to singular/plural based on ``count`` and prepend formatted count."""
        return str_counted(value, count)

    @staticmethod
    def deduplicate(string: str, character: str | Sequence[str] = " ") -> str:
        """Replace consecutive occurrences of ``character`` with a single instance."""
        return str_deduplicate(string, character=character)

    @staticmethod
    def doesnt_contain(
        haystack: str,
        needles: str | Sequence[str],
        ignore_case: bool = False,
    ) -> bool:
        """Determine whether ``haystack`` does not contain any value in ``needles``."""
        return str_doesnt_contain(haystack, needles, ignore_case=ignore_case)

    @staticmethod
    def doesnt_end_with(haystack: str, needles: str | Sequence[str]) -> bool:
        """Determine whether ``haystack`` does not end with any value in ``needles``."""
        return str_doesnt_end_with(haystack, needles)

    @staticmethod
    def doesnt_start_with(haystack: str, needles: str | Sequence[str]) -> bool:
        """Determine whether ``haystack`` does not begin with any value in ``needles``."""
        return str_doesnt_start_with(haystack, needles)

    @staticmethod
    def ends_with(haystack: str, needles: str | Sequence[str]) -> bool:
        """Determine whether ``haystack`` ends with any value in ``needles``."""
        return str_ends_with(haystack, needles)

    @staticmethod
    def excerpt(
        text: str,
        phrase: str = "",
        *,
        radius: int = 100,
        omission: str = "...",
    ) -> str | None:
        """Extract an excerpt around the first occurrence of ``phrase``, or ``None``."""
        return str_excerpt(text, phrase, radius=radius, omission=omission)

    @staticmethod
    def finish(value: str, cap: str) -> str:
        """Append ``cap`` to ``value`` if ``value`` does not already end with it."""
        return str_finish(value, cap)

    @staticmethod
    def from_base64(string: str, *, strict: bool = False) -> str:
        """Decode a Base64-encoded UTF-8 string."""
        return str_from_base64(string, strict=strict)

    @staticmethod
    def headline(value: str) -> str:
        """Convert cased, hyphenated, or underscored text into space-delimited title words."""
        return str_headline(value)

    @staticmethod
    def initials(value: str, *, capitalize: bool = False) -> str:
        """Return the initials of whitespace-separated words in ``value``."""
        return str_initials(value, capitalize=capitalize)

    @staticmethod
    def inline_markdown(
        string: str,
        options: Mapping[str, Any] | None = None,
        *,
        html_input: HtmlInputMode | None = None,
        allow_unsafe_links: bool | None = None,
    ) -> str:
        """Convert GitHub-Flavored Markdown ``string`` into inline HTML."""
        return render_inline_markdown(
            string,
            options,
            html_input=html_input,
            allow_unsafe_links=allow_unsafe_links,
        )

    @staticmethod
    def is_(
        pattern: str | Sequence[str],
        value: str,
        ignore_case: bool = False,
    ) -> bool:
        """Determine whether ``value`` matches wildcard pattern(s) (``*``)."""
        return str_is(pattern, value, ignore_case=ignore_case)

    @staticmethod
    def is_ascii(value: object) -> bool:
        """Determine whether ``value`` is a 7-bit ASCII string."""
        return str_is_ascii(value)

    @staticmethod
    def is_json(value: object) -> bool:
        """Determine whether ``value`` is valid strict JSON."""
        return str_is_json(value)

    @staticmethod
    def is_match(
        pattern: str | re.Pattern[str] | Sequence[str | re.Pattern[str]],
        value: str,
    ) -> bool:
        """Determine whether ``value`` matches regular expression ``pattern``."""
        return str_is_match(pattern, value)

    @staticmethod
    def is_ulid(value: object) -> bool:
        """Determine whether ``value`` is a valid 26-character ULID."""
        return str_is_ulid(value)

    @staticmethod
    def is_url(value: object, protocols: Sequence[str] | None = None) -> bool:
        """Determine whether ``value`` is a valid URL (optionally restricted to ``protocols``)."""
        return str_is_url(value, protocols=protocols)

    @staticmethod
    def is_uuid(
        value: object,
        version: int | Literal["max"] | None = None,
    ) -> bool:
        """Determine whether ``value`` is a valid canonical UUID."""
        return str_is_uuid(value, version=version)

    @staticmethod
    def kebab(value: str) -> str:
        """Convert ``value`` to ``kebab-case``."""
        return str_kebab(value)

    @staticmethod
    def lcfirst(string: str) -> str:
        """Return ``string`` with its first character lowercased."""
        return str_lcfirst(string)

    @staticmethod
    def length(value: str, encoding: str | None = None) -> int:
        """Return the length of ``value`` (or byte length in ``encoding``)."""
        return str_length(value, encoding=encoding)

    @staticmethod
    def limit(
        value: str,
        limit: int = 100,
        end: str = "...",
        *,
        preserve_words: bool = False,
    ) -> str:
        """Truncate ``value`` to ``limit`` characters and append ``end``."""
        return str_limit(value, limit, end, preserve_words=preserve_words)

    @staticmethod
    def lower(value: str) -> str:
        """Convert ``value`` to lowercase."""
        return str_lower(value)

    @staticmethod
    def ltrim(value: str, charlist: str | None = None) -> str:
        """Strip leading whitespace (including Unicode invisible space) or ``charlist``."""
        return str_ltrim(value, charlist)

    @staticmethod
    def markdown(
        string: str,
        options: Mapping[str, Any] | None = None,
        *,
        html_input: HtmlInputMode | None = None,
        allow_unsafe_links: bool | None = None,
    ) -> str:
        """Convert GitHub-Flavored Markdown ``string`` into HTML."""
        return render_markdown(
            string,
            options,
            html_input=html_input,
            allow_unsafe_links=allow_unsafe_links,
        )

    @staticmethod
    def mask(
        string: str,
        character: str,
        index: int,
        length: int | None = None,
    ) -> str:
        """Mask a portion of ``string`` with ``character``."""
        return str_mask(string, character, index, length)

    @staticmethod
    def match(pattern: str | re.Pattern[str], subject: str) -> str:
        """Return the portion of ``subject`` matching ``pattern``."""
        return str_match(pattern, subject)

    @staticmethod
    def match_all(pattern: str | re.Pattern[str], subject: str) -> list[str]:
        """Return all portions of ``subject`` matching ``pattern``."""
        return str_match_all(pattern, subject)

    @staticmethod
    def ordered_uuid() -> UUID:
        """Generate a timestamp-first sortable UUID (compatible with UUIDv4 layout)."""
        return str_ordered_uuid()

    @staticmethod
    def pad_both(value: str, length: int, pad: str = " ") -> str:
        """Pad both sides of ``value`` with ``pad`` until reaching ``length``."""
        return str_pad_both(value, length, pad)

    @staticmethod
    def pad_left(value: str, length: int, pad: str = " ") -> str:
        """Pad the left side of ``value`` with ``pad`` until reaching ``length``."""
        return str_pad_left(value, length, pad)

    @staticmethod
    def pad_right(value: str, length: int, pad: str = " ") -> str:
        """Pad the right side of ``value`` with ``pad`` until reaching ``length``."""
        return str_pad_right(value, length, pad)

    @staticmethod
    def password(
        length: int = 32,
        *,
        letters: bool = True,
        numbers: bool = True,
        symbols: bool = True,
        spaces: bool = False,
    ) -> str:
        """Generate a cryptographically random password of ``length`` characters."""
        return str_password(
            length,
            letters=letters,
            numbers=numbers,
            symbols=symbols,
            spaces=spaces,
        )

    @staticmethod
    def plural(
        value: str,
        count: float | Sized = 2,
        *,
        prepend_count: bool = False,
    ) -> str:
        """Convert ``value`` to its singular or plural English form based on ``count``."""
        return str_plural(value, count, prepend_count=prepend_count)

    @staticmethod
    def plural_studly(value: str, count: float | Sized = 2) -> str:
        """Convert a StudlyCase word ``value`` to its plural or singular form."""
        return str_plural_studly(value, count)

    @staticmethod
    def position(haystack: str, needle: str, offset: int = 0) -> int | None:
        """Return the position of the first occurrence of ``needle`` in ``haystack``."""
        return str_position(haystack, needle, offset=offset)

    @staticmethod
    def random(length: int = 16) -> str:
        """Generate a cryptographically random alphanumeric string of ``length`` characters."""
        return str_random(length)

    @staticmethod
    def remove(
        search: str | Sequence[str],
        subject: str,
        case_sensitive: bool = True,
    ) -> str:
        """Remove all occurrences of ``search`` from ``subject``."""
        return str_remove(search, subject, case_sensitive=case_sensitive)

    @staticmethod
    def repeat(string: str, times: int) -> str:
        """Repeat ``string`` ``times`` times."""
        return str_repeat(string, times)

    @staticmethod
    def replace(
        search: str | Sequence[str],
        replace: str | Sequence[str],
        subject: str,
        case_sensitive: bool = True,
    ) -> str:
        """Replace occurrences of ``search`` with ``replace`` in ``subject``."""
        return str_replace(search, replace, subject, case_sensitive=case_sensitive)

    @staticmethod
    def replace_array(
        search: str,
        replace: Iterable[str],
        subject: str,
    ) -> str:
        """Replace occurrences of ``search`` sequentially from ``replace``."""
        return str_replace_array(search, replace, subject)

    @staticmethod
    def replace_end(search: str, replace: str, subject: str) -> str:
        """Replace ``search`` at the end of ``subject`` if present."""
        return str_replace_end(search, replace, subject)

    @staticmethod
    def replace_first(search: str, replace: str, subject: str) -> str:
        """Replace the first occurrence of ``search`` in ``subject``."""
        return str_replace_first(search, replace, subject)

    @staticmethod
    def replace_last(search: str, replace: str, subject: str) -> str:
        """Replace the last occurrence of ``search`` in ``subject``."""
        return str_replace_last(search, replace, subject)

    @staticmethod
    def replace_matches(
        pattern: str | re.Pattern[str],
        replace: str | Callable[[re.Match[str]], str],
        subject: str,
        limit: int = -1,
    ) -> str:
        """Replace substrings matching ``pattern`` with ``replace`` or callback."""
        return str_replace_matches(pattern, replace, subject, limit=limit)

    @staticmethod
    def replace_start(search: str, replace: str, subject: str) -> str:
        """Replace ``search`` at the start of ``subject`` if present."""
        return str_replace_start(search, replace, subject)

    @staticmethod
    def reverse(value: str) -> str:
        """Reverse the characters of ``value``."""
        return str_reverse(value)

    @staticmethod
    def rtrim(value: str, charlist: str | None = None) -> str:
        """Strip trailing whitespace (including Unicode invisible space) or ``charlist``."""
        return str_rtrim(value, charlist)

    @staticmethod
    def singular(value: str) -> str:
        """Convert ``value`` to its singular English form."""
        return str_singular(value)

    @staticmethod
    def slug(
        title: str,
        separator: str = "-",
        language: str = "en",
        dictionary: Mapping[str, str] | None = None,
    ) -> str:
        """Generate a URL-friendly slug from ``title``."""
        return str_slug(
            title,
            separator=separator,
            language=language,
            dictionary=dictionary,
        )

    @staticmethod
    def snake(value: str, delimiter: str = "_") -> str:
        """Convert ``value`` to ``snake_case``."""
        return str_snake(value, delimiter=delimiter)

    @staticmethod
    def squish(value: str) -> str:
        """Trim outer whitespace and collapse internal whitespace runs to single spaces."""
        return str_squish(value)

    @staticmethod
    def start(value: str, prefix: str) -> str:
        """Prepend ``prefix`` to ``value`` if ``value`` does not already start with it."""
        return str_start(value, prefix)

    @staticmethod
    def starts_with(haystack: str, needles: str | Sequence[str]) -> bool:
        """Determine whether ``haystack`` starts with any value in ``needles``."""
        return str_starts_with(haystack, needles)

    @staticmethod
    def studly(value: str) -> str:
        """Convert ``value`` to ``StudlyCase``."""
        return str_studly(value)

    @staticmethod
    def substr(string: str, start: int, length: int | None = None) -> str:
        """Return the portion of ``string`` specified by ``start`` and ``length``."""
        return str_substr(string, start, length)

    @staticmethod
    def substr_count(
        haystack: str,
        needle: str,
        offset: int = 0,
        length: int | None = None,
    ) -> int:
        """Count occurrences of ``needle`` in ``haystack`` (optionally bounded)."""
        return str_substr_count(haystack, needle, offset=offset, length=length)

    @staticmethod
    def substr_replace(
        string: str,
        replace: str,
        offset: int = 0,
        length: int | None = None,
    ) -> str:
        """Replace text within a portion of ``string`` starting at ``offset``."""
        return str_substr_replace(string, replace, offset=offset, length=length)

    @staticmethod
    def swap(replacements: Mapping[str, str], subject: str) -> str:
        """Simultaneously replace multiple substrings in ``subject``."""
        return str_swap(replacements, subject)

    @staticmethod
    def take(string: str, limit: int) -> str:
        """Return ``limit`` characters from the beginning (or end if negative) of ``string``."""
        return str_take(string, limit)

    @staticmethod
    def title(value: str) -> str:
        """Convert ``value`` to ``Title Case``."""
        return str_title(value)

    @staticmethod
    def to_base64(string: str) -> str:
        """Convert UTF-8 ``string`` to Base64."""
        return str_to_base64(string)

    @staticmethod
    def transliterate(value: str, unknown: str = "?", strict: bool = False) -> str:
        """Attempt to convert ``value`` into its closest ASCII representation."""
        return str_transliterate(value, unknown=unknown, strict=strict)

    @staticmethod
    def trim(value: str, charlist: str | None = None) -> str:
        """Strip whitespace (including Unicode invisible space) or ``charlist`` from both ends."""
        return str_trim(value, charlist)

    @staticmethod
    def ucfirst(string: str) -> str:
        """Return ``string`` with the first character capitalized."""
        return str_ucfirst(string)

    @staticmethod
    def ucsplit(string: str) -> list[str]:
        """Split ``string`` into segments by uppercase character boundaries."""
        return str_ucsplit(string)

    @staticmethod
    def ucwords(string: str, separators: str = " \t\r\n\f\v") -> str:
        """Convert the first character of each word in ``string`` to uppercase."""
        return str_ucwords(string, separators=separators)

    @staticmethod
    def ulid(time: datetime | None = None) -> str:
        """Generate a 26-character monotonic Crockford Base32 ULID."""
        return str_ulid(time)

    @staticmethod
    def unslug(
        slug: str,
        separator: str = "-",
        *,
        style: UnslugStyle = "title",
    ) -> str:
        """Convert a delimited ``slug`` back into a title-cased or APA-cased string."""
        return str_unslug(slug, separator, style=style)

    @staticmethod
    def unwrap(value: str, before: str, after: str | None = None) -> str:
        """Remove ``before`` and ``after`` wrappers from the ends of ``value``."""
        return str_unwrap(value, before, after)

    @staticmethod
    def upper(value: str) -> str:
        """Convert ``value`` to uppercase."""
        return str_upper(value)

    @staticmethod
    def uuid() -> UUID:
        """Generate a random UUID (version 4)."""
        return str_uuid()

    @staticmethod
    def uuid7(time: datetime | None = None) -> UUID:
        """Generate a time-ordered RFC 9562 UUID (version 7)."""
        return str_uuid7(time)

    @staticmethod
    def word_count(string: str, characters: str | None = None) -> int:
        """Return the number of words contained in ``string``."""
        return str_word_count(string, characters=characters)

    @staticmethod
    def word_wrap(
        string: str,
        characters: int = 75,
        break_: str = "\n",
        cut_long_words: bool = False,
    ) -> str:
        """Wrap ``string`` to ``characters`` width using ``break_`` line breaks."""
        return str_word_wrap(
            string,
            characters=characters,
            break_=break_,
            cut_long_words=cut_long_words,
        )

    @staticmethod
    def words(value: str, words: int = 100, end: str = "...") -> str:
        """Limit the number of words in ``value``, appending ``end`` if truncated."""
        return str_words(value, words=words, end=end)

    @staticmethod
    def wrap(value: str, before: str, after: str | None = None) -> str:
        """Wrap ``value`` with ``before`` and ``after``."""
        return str_wrap(value, before, after)

    # ------------------------------------------------------------------
    # Testing hooks (process-level & ContextVar-isolated)
    # ------------------------------------------------------------------

    @overload
    @staticmethod
    def create_random_strings_using(factory: Callable[[int], str]) -> None: ...

    @overload
    @staticmethod
    def create_random_strings_using(factory: Callable[[], str] | None) -> None: ...

    @staticmethod
    def create_random_strings_using(factory: RandomStringFactory | None) -> None:
        """Register a custom factory for ``Str.random()`` (use ``fake_random_strings()`` in concurrent tests)."""
        create_random_strings_using(factory)

    @staticmethod
    def create_random_strings_normally() -> None:
        """Restore normal CSPRNG generation for ``Str.random()``."""
        create_random_strings_normally()

    @overload
    @staticmethod
    def fake_random_strings(
        factory: Callable[[int], str],
    ) -> AbstractContextManager[None]: ...

    @overload
    @staticmethod
    def fake_random_strings(
        factory: Callable[[], str],
    ) -> AbstractContextManager[None]: ...

    @staticmethod
    def fake_random_strings(
        factory: RandomStringFactory,
    ) -> AbstractContextManager[None]:
        """Task-isolated context manager temporarily overriding ``Str.random()``."""
        return fake_random_strings(factory)

    @overload
    @staticmethod
    def create_uuids_using(
        factory: Callable[[datetime | None], UUID | str],
    ) -> None: ...

    @overload
    @staticmethod
    def create_uuids_using(factory: Callable[[], UUID | str] | None) -> None: ...

    @staticmethod
    def create_uuids_using(factory: UuidFactory | None) -> None:
        """Register a custom factory for ``Str.uuid()`` / ``ordered_uuid()`` / ``uuid7()``."""
        create_uuids_using(factory)

    @staticmethod
    def create_uuids_normally() -> None:
        """Restore normal UUID generation."""
        create_uuids_normally()

    @overload
    @staticmethod
    def fake_uuids(
        factory: Callable[[datetime | None], UUID | str],
    ) -> AbstractContextManager[None]: ...

    @overload
    @staticmethod
    def fake_uuids(
        factory: Callable[[], UUID | str],
    ) -> AbstractContextManager[None]: ...

    @staticmethod
    def fake_uuids(
        factory: UuidFactory,
    ) -> AbstractContextManager[None]:
        """Task-isolated context manager temporarily overriding UUID generation."""
        return fake_uuids(factory)

    @overload
    @staticmethod
    def create_ulids_using(factory: Callable[[datetime | None], str]) -> None: ...

    @overload
    @staticmethod
    def create_ulids_using(factory: Callable[[], str] | None) -> None: ...

    @staticmethod
    def create_ulids_using(factory: UlidFactory | None) -> None:
        """Register a custom factory for ``Str.ulid()``."""
        create_ulids_using(factory)

    @staticmethod
    def create_ulids_normally() -> None:
        """Restore normal ULID generation."""
        create_ulids_normally()

    @overload
    @staticmethod
    def fake_ulids(
        factory: Callable[[datetime | None], str],
    ) -> AbstractContextManager[None]: ...

    @overload
    @staticmethod
    def fake_ulids(
        factory: Callable[[], str],
    ) -> AbstractContextManager[None]: ...

    @staticmethod
    def fake_ulids(factory: UlidFactory) -> AbstractContextManager[None]:
        """Task-isolated context manager temporarily overriding ``Str.ulid()``."""
        return fake_ulids(factory)


@overload
def string(value: None = None) -> type[Str]: ...


@overload
def string(value: str | Stringable) -> Stringable: ...


def string(value: str | Stringable | None = None) -> type[Str] | Stringable:
    """
    Create a fluent ``Stringable`` instance for ``value``, or return the ``Str`` facade
    when called with no arguments.
    """
    if value is None:
        return Str
    return Str.of(value)


__all__ = [
    "HtmlString",
    "Str",
    "Stringable",
    "class_basename",
    "e",
    "pluralize",
    "re_replace_array",
    "singularize",
    "snake_case",
    "string",
]
