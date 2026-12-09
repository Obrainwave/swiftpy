from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, assert_type
from uuid import UUID

from swiftpy import (
    HtmlString,
    Str,
    Stringable,
    Uri,
    __,
    atrans_choice,
    class_basename,
    e,
    pluralize,
    re_replace_array,
    singularize,
    snake_case,
    str_,
    string,
    trans_choice,
)
from swiftpy import helpers as helpers_pkg
from swiftpy import support as support_pkg
from swiftpy import translation as translation_pkg
from swiftpy import validation as validation_pkg


async def _verify_v051_strings_static_types() -> None:
    """Static type-checker contract for v0.5.1 Str, Stringable, HtmlString, and trans_choice."""
    assert Str is support_pkg.Str is helpers_pkg.Str
    assert Stringable is support_pkg.Stringable is helpers_pkg.Stringable
    assert HtmlString is support_pkg.HtmlString is helpers_pkg.HtmlString
    assert str_ is validation_pkg.str_

    # Standalone helpers
    assert_type(e("<b>hi</b>"), str)
    assert_type(e(HtmlString("<b>hi</b>"), double_encode=False), str)
    assert_type(class_basename(r"Foo\Bar\Baz"), str)
    assert_type(re_replace_array(r"\d+", ["1", "2"], "a ? b ?"), str)
    assert_type(snake_case("APIKey"), str)
    assert_type(pluralize("person"), str)
    assert_type(singularize("people"), str)
    assert_type(string(), type[Str])
    assert_type(string(None), type[Str])
    assert_type(string("Akeem"), Stringable)
    assert_type(string().snake("FooBar"), str)

    # Str facade core + identifiers + markdown
    assert_type(Str.of("Akeem"), Stringable)
    assert_type(Str.after("a:b", ":"), str)
    assert_type(Str.after_last("a:b:c", ":"), str)
    assert_type(Str.before("a:b", ":"), str)
    assert_type(Str.before_last("a:b:c", ":"), str)
    assert_type(Str.between("<a>", "<", ">"), str)
    assert_type(Str.between_first("[a][b]", "[", "]"), str)
    assert_type(Str.char_at("abc", 1), str | None)
    assert_type(Str.position("abc", "b"), int | None)
    assert_type(Str.excerpt("hello world", "world"), str | None)
    assert_type(Str.contains("abc", ["a", "b"], ignore_case=True), bool)
    assert_type(Str.is_("foo*", "foobar"), bool)
    assert_type(Str.is_uuid("x", version=4), bool)
    assert_type(Str.match_all(r"\w+", "a b"), list[str])
    assert_type(Str.ucsplit("FooBar"), list[str])
    assert_type(Str.replace_matches(r"\d", lambda m: f"[{m[0]}]", "12"), str)
    assert_type(Str.markdown("# Hi", {"html_input": "strip"}), str)
    assert_type(Str.inline_markdown("**Hi**", allow_unsafe_links=False), str)
    assert_type(Str.random(16), str)
    assert_type(Str.password(24), str)
    assert_type(Str.uuid(), UUID)
    assert_type(Str.ordered_uuid(), UUID)
    assert_type(Str.uuid7(datetime.now(UTC)), UUID)
    assert_type(Str.ulid(datetime.now(UTC)), str)
    with (
        Str.fake_random_strings(lambda n: "a" * n),
        Str.fake_uuids(lambda: UUID("11111111-1111-7111-8111-111111111111")),
        Str.fake_ulids(lambda: "01GD6R360BP37ZJ17NXB55YV40"),
    ):
        assert_type(Str.random(4), str)
    with Str.fake_uuids(lambda: "11111111-1111-7111-8111-111111111111"):
        assert_type(Str.uuid(), UUID)
    with Str.fake_uuids(lambda _dt: "11111111-1111-7111-8111-111111111111"):
        assert_type(Str.uuid7(), UUID)

    # Stringable fluent + terminal + conditional combinators
    fluent = assert_type(
        Str.of("  hello_world  ")
        .trim()
        .headline()
        .append("!")
        .prepend("Say: ")
        .when_contains("Hello", lambda s: s.upper())
        .when_contains(
            "missing",
            lambda s: s.upper(),
            lambda s, needle: s.append(str(needle)),
        )
        .when_contains(
            "Hello",
            lambda s, needle: s.append(str(needle)),
            lambda s: s.lower(),
        )
        .when_empty(lambda s: s.append("fallback")),
        Stringable,
    )
    assert_type(fluent.value(), str)
    assert_type(fluent.to_string(), str)
    assert_type(fluent.explode(" "), list[str])
    assert_type(fluent.split(r"\s+"), list[str])
    assert_type(fluent.scan(r"%s %s"), list[Any])
    assert_type(fluent.length(), int)
    assert_type(fluent.is_blank(), bool)
    assert_type(fluent.to_html_string(), HtmlString)
    assert_type(fluent.to_uri(), Uri)

    # Translation pluralization + __ alias
    assert __ is translation_pkg.__
    assert_type(__("messages.welcome", {"name": "Ada"}), str)
    assert_type(trans_choice("messages.items", 5), str)
    assert_type(await atrans_choice("messages.items", [1, 2, 3]), str)


def test_v051_strings_typing_runtime_smoke() -> None:
    assert Str.of("foo_bar").studly().value() == "FooBar"
    assert string("Akeem").append(" Salau").to_string() == "Akeem Salau"
    assert string().snake("FooBar") == "foo_bar"
    assert str_ is validation_pkg.str_
