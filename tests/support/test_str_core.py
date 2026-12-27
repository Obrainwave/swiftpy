from __future__ import annotations

import re
import time
from typing import Any

import pytest

from swiftpy import (
    Str,
    class_basename,
    pluralize,
    re_replace_array,
    singularize,
    snake_case,
)
from swiftpy.support._str_ops import _slug_allowed_chars_re


class _DemoObject:
    pass


class TestStandaloneHelpers:
    def test_class_basename(self) -> None:
        assert class_basename(r"Foo\Bar\Baz") == "Baz"
        assert class_basename("swiftpy.support.strings.Str") == "Str"
        assert class_basename("app/Models/User") == "User"
        assert class_basename(_DemoObject) == "_DemoObject"
        assert class_basename(_DemoObject()) == "_DemoObject"
        assert class_basename("") == ""

    def test_re_replace_array(self) -> None:
        text = "The event will take place between :start and :end"
        replaced = re_replace_array(r":[a-z_]+", ["8:30", "9:00"], text)
        assert replaced == "The event will take place between 8:30 and 9:00"

        # Literal backslashes in replacements must not be treated as regex backreferences
        assert (
            re_replace_array(re.compile(r"\{x\}"), [r"\1\g<0>", r"\n"], "{x} and {x}")
            == r"\1\g<0> and \n"
        )
        # Fewer replacements than matches leaves remaining matches intact
        assert re_replace_array(r"\?", ["one"], "? + ?") == "one + ?"
        # Empty replacement iterable returns subject untouched
        assert re_replace_array(r"\d+", [], "a 9 b 8") == "a 9 b 8"
        # Single-pass replacement must not re-match earlier replacement text
        assert re_replace_array(r"\d+", ["1", "2"], "a 9 b 8") == "a 1 b 2"
        # Invalid non-str replacement or string passed as replacements rejected
        bad_rep: Any = "123"
        with pytest.raises(TypeError):
            re_replace_array(r"\d", bad_rep, "a 1 b")


class TestSlicingExtractionAndTrimming:
    def test_after_before_between(self) -> None:
        assert Str.after("This is my name", "This is") == " my name"
        assert Str.after("This is my name", "missing") == "This is my name"
        assert Str.after("abc", "") == "abc"

        assert Str.after_last(r"App\Http\Controllers\Controller", "\\") == "Controller"
        assert Str.after_last("plain", "\\") == "plain"

        assert Str.before("This is my name", "my name") == "This is "
        assert Str.before("This is my name", "missing") == "This is my name"
        assert Str.before_last("This is my name", "is") == "This "
        assert Str.before_last("plain", "missing") == "plain"

        assert Str.between("This is my name", "This", "name") == " is my "
        assert Str.between_first("[a] bc [d]", "[", "]") == "a"
        assert Str.between("abc", "", "c") == "abc"
        assert Str.between_first("abc", "a", "") == "abc"

    def test_char_at_substr_and_take(self) -> None:
        assert Str.char_at("This is my name.", 6) == "s"
        assert Str.char_at("abc", -1) == "c"
        assert Str.char_at("abc", 99) is None
        assert Str.char_at("abc", -99) is None
        with pytest.raises(TypeError):
            Str.char_at("abc", True)

        assert Str.substr("The Laravel Framework", 4, 7) == "Laravel"
        assert Str.substr("Laravel Framework", 8) == "Framework"
        assert Str.substr("Laravel Framework", 8, 5) == "Frame"
        assert Str.substr("abcdef", -3, 2) == "de"
        assert Str.substr("abcdef", 1, -1) == "bcde"
        assert Str.substr("abcdef", 99) == ""
        assert Str.substr("abcdef", 2, 0) == ""

        assert Str.take("Build something amazing!", 5) == "Build"
        assert Str.take("Build", -2) == "ld"

        assert Str.substr_count("If you like ice cream, you will like snow cones.", "like") == 2
        assert Str.substr_count("hello world", "o", 5) == 1
        assert Str.substr_count("hello world", "l", 0, 5) == 2
        with pytest.raises(ValueError, match="empty"):
            Str.substr_count("abc", "")

        assert Str.substr_replace("1300", ":", 2) == "13:"
        assert Str.substr_replace("1300", ":", 2, 0) == "13:00"
        assert Str.substr_replace("The Framework", " Laravel", 3, 0) == "The Laravel Framework"
        assert Str.substr_replace("abcdef", "X", -2, 1) == "abcdXf"

    def test_chop_deduplicate_start_finish_wrap_trim_squish(self) -> None:
        assert Str.chop_start("https://laravel.com", "https://") == "laravel.com"
        assert (
            Str.chop_start("http://laravel.com", ["https://", "http://"])
            == "laravel.com"
        )
        assert Str.chop_start("https://https://a", "https://") == "https://a"

        assert Str.chop_end("app/Models/Photograph.php", ".php") == "app/Models/Photograph"
        assert (
            Str.chop_end("laravel.com/index.php", ["/index.html", "/index.php"])
            == "laravel.com"
        )

        assert Str.deduplicate("The   Laravel   Framework") == "The Laravel Framework"
        assert Str.deduplicate("The---Laravel---Framework", "-") == "The-Laravel-Framework"
        assert Str.deduplicate("a--__b", ["-", "_"]) == "a-_b"

        assert Str.finish("this/string", "/") == "this/string/"
        assert Str.finish("this/string/", "/") == "this/string/"
        assert Str.start("this/string", "/") == "/this/string"
        assert Str.start("/this/string", "/") == "/this/string"

        assert Str.wrap("Laravel", '"') == '"Laravel"'
        assert Str.wrap("is", before="This ", after=" Laravel!") == "This is Laravel!"
        assert Str.unwrap("-Laravel-", "-") == "Laravel"
        assert Str.unwrap('{framework: "Laravel"}', "{", "}") == 'framework: "Laravel"'

        # Unicode & invisible whitespace trimming
        assert Str.trim(" foo bar ") == "foo bar"
        assert Str.trim("\ufeff\u200b\u00a0hello\u202f\u00ad") == "hello"
        assert Str.ltrim("  foo bar  ") == "foo bar  "
        assert Str.rtrim("  foo bar  ") == "  foo bar"
        assert Str.trim("/Laravel/", "/") == "Laravel"
        assert Str.squish("    laravel\u00a0\u200b   framework   \n ") == "laravel framework"


class TestSearchPredicatesAndValidation:
    def test_contains_and_starts_ends(self) -> None:
        assert Str.contains("This is my name", "my") is True
        assert Str.contains("This is my name", ["my", "foo"]) is True
        assert Str.contains("This is my name", "MY", ignore_case=True) is True
        assert Str.contains("This is my name", "missing") is False
        assert Str.contains("This is my name", "MISSING", ignore_case=True) is False
        assert Str.contains("This is my name", "") is False

        assert Str.contains_all("This is my name", ["my", "name"]) is True
        assert Str.contains_all("This is my name", ["MY", "NAME"], ignore_case=True) is True
        assert Str.contains_all("This is my name", ["my", "missing"]) is False
        assert Str.contains_all("This is my name", ["my", ""]) is False

        assert Str.doesnt_contain("This is name", "my") is True
        assert Str.doesnt_contain("This is name", ["my", "framework"]) is True
        assert Str.doesnt_contain("This is name", "MY", ignore_case=True) is True
        assert Str.doesnt_contain("This is MY name", "my", ignore_case=True) is False

        assert Str.starts_with("This is my name", "This") is True
        assert Str.starts_with("This is my name", ["This", "That", "There"]) is True
        assert Str.starts_with("This is my name", "that") is False
        assert Str.starts_with("This is my name", "") is False
        assert Str.doesnt_start_with("This is my name", "That") is True
        assert Str.doesnt_start_with("This is my name", ["What", "That"]) is True
        assert Str.doesnt_start_with("This is my name", "This") is False

        assert Str.ends_with("This is my name", "name") is True
        assert Str.ends_with("This is my name", ["name", "foo"]) is True
        assert Str.ends_with("This is my name", ["this", "foo"]) is False
        assert Str.doesnt_end_with("This is my name", "dog") is True
        assert Str.doesnt_end_with("This is my name", ["this", "foo"]) is True
        assert Str.doesnt_end_with("This is my name", ["name", "foo"]) is False

    def test_is_wildcard_ascii_json_url_ulid_uuid(self) -> None:
        assert Str.is_("foo*", "foobar") is True
        assert Str.is_("baz*", "foobar") is False
        assert Str.is_("*.jpg", "photo.JPG", ignore_case=True) is True
        assert Str.is_("*.jpg", "photo.PNG", ignore_case=True) is False
        assert Str.is_(["admin/*", "api/*"], "api/users") is True
        assert Str.is_("a***b", "axxxb") is True

        assert Str.is_ascii("Akeem") is True
        assert Str.is_ascii("ü") is False
        assert Str.is_ascii(123) is False

        assert Str.is_json("[1,2,3]") is True
        assert Str.is_json('{"first": "John", "last": "Doe"}') is True
        assert Str.is_json('{first: "John", last: "Doe"}') is False
        assert Str.is_json("NaN") is False
        assert Str.is_json("") is False

        assert Str.is_url("http://example.com") is True
        assert Str.is_url("https://localhost:8443/v1?x=1#top") is True
        assert Str.is_url("http://[::1]:8080/api") is True
        assert Str.is_url("http://example.com", ["http", "https"]) is True
        assert Str.is_url("ftp://example.com", ["http", "https"]) is False
        assert Str.is_url("laravel") is False
        assert Str.is_url("http://example.com\n") is False
        assert Str.is_url("http://example.com:99999") is False

        assert Str.is_ulid("01gd6r360bp37zj17nxb55yv40") is True
        assert Str.is_ulid("81gd6r360bp37zj17nxb55yv40") is False  # timestamp overflow char '8'
        assert Str.is_ulid("laravel") is False

        v4 = "a0a2a2d2-0b87-4a18-83f2-2529882be2de"
        assert Str.is_uuid(v4) is True
        assert Str.is_uuid(v4, version=4) is True
        assert Str.is_uuid(v4, version=1) is False
        assert Str.is_uuid("00000000-0000-0000-0000-000000000000", version=0) is True
        assert Str.is_uuid("ffffffff-ffff-ffff-ffff-ffffffffffff", version="max") is True
        assert Str.is_uuid("laravel") is False
        with pytest.raises(ValueError, match="version"):
            Str.is_uuid(v4, version=2)

    def test_length_position_word_count(self) -> None:
        assert Str.length("Laravel") == 7
        assert Str.length("héllo") == 5
        assert Str.length("ü") == 1
        assert Str.length("ü", encoding="utf-8") == 2
        assert Str.length("😀") == 1
        assert Str.length("😀", encoding="utf-8") == 4

        assert Str.substr("héllo", 1, 3) == "éll"
        assert Str.take("😀abc", 2) == "😀a"
        assert Str.limit("日本語", 2) == "日本..."

        assert Str.position("Hello, World!", "Hello") == 0
        assert Str.position("Hello, World!", "W") == 7
        assert Str.position("Hello, World!", "z") is None
        assert Str.position("aba", "a", 1) == 2

        assert Str.word_count("Hello, world!") == 2
        assert Str.word_count("It's a test!") == 3
        assert Str.word_count("foo_bar") == 2
        assert Str.word_count("foo@bar baz", characters="@") == 2


class TestReplacementRegexPaddingAndTruncation:
    def test_mask_and_reverse(self) -> None:
        assert Str.mask("Akeem@example.com", "*", 3) == "Ake**************"
        assert Str.mask("Akeem@example.com", "*", -15, 3) == "Ak***@example.com"
        assert Str.mask("Akeem@example.com", "*", 4, -4) == "Akee*********.com"
        assert Str.mask("héllo", "*", 1, 2) == "h**lo"
        assert Str.mask("secret", "", 2) == "secret"
        assert Str.reverse("Hello World") == "dlroW olleH"
        assert Str.reverse("héllo😀") == "😀olléh"

    def test_regex_matching_and_replacements(self) -> None:
        assert Str.match(r"bar", "foo bar") == "bar"
        assert Str.match(r"foo (.*)", "foo bar") == "bar"
        assert Str.match(r"missing", "foo bar") == ""

        assert Str.match_all(r"bar", "bar foo bar") == ["bar", "bar"]
        assert Str.match_all(r"f(\w*)", "bar fun bar fly") == ["un", "ly"]
        assert Str.match_all(r"missing", "foo bar") == []

        assert Str.is_match(r"foo (.*)", "foo bar") is True
        assert Str.is_match(r"foo (.*)", "laravel") is False
        assert Str.is_match([r"alpha", r"foo\s+\w+"], "foo bar") is True

        assert (
            Str.remove("e", "Peter Piper picked a peck of pickled peppers.")
            == "Ptr Pipr pickd a pck of pickld ppprs."
        )
        assert Str.remove(["a", "e"], "Apple Pie", case_sensitive=False) == "ppl Pi"

        assert Str.repeat("a", 5) == "aaaaa"
        with pytest.raises(ValueError, match="non-negative"):
            Str.repeat("a", -1)
        with pytest.raises(ValueError, match="maximum"):
            Str.repeat("a" * 1024, 20_000)

        assert Str.replace("11.x", "12.x", "Laravel 11.x") == "Laravel 12.x"
        assert (
            Str.replace("php", "Laravel", "PHP Framework for Web Artisans", case_sensitive=False)
            == "Laravel Framework for Web Artisans"
        )
        assert Str.replace(["a", "b"], ["1"], "a b c") == "1  c"

        assert (
            Str.replace_array("?", ["8:30", "9:00"], "The event will take place between ? and ?")
            == "The event will take place between 8:30 and 9:00"
        )
        assert Str.replace_array("?", ["what?", "next"], "? then ?") == "what? then next"
        assert (
            Str.replace_first("the", "a", "the quick brown fox jumps over the lazy dog")
            == "a quick brown fox jumps over the lazy dog"
        )
        assert (
            Str.replace_last("the", "a", "the quick brown fox jumps over the lazy dog")
            == "the quick brown fox jumps over a lazy dog"
        )
        assert Str.replace_start("Hello", "Laravel", "Hello World") == "Laravel World"
        assert Str.replace_start("World", "Laravel", "Hello World") == "Hello World"
        assert Str.replace_end("World", "Laravel", "Hello World") == "Hello Laravel"
        assert Str.replace_end("Hello", "Laravel", "Hello World") == "Hello World"

        assert (
            Str.replace_matches(r"[^A-Za-z0-9]++", "", "(+1) 501-555-1000")
            == "15015551000"
        )
        assert (
            Str.replace_matches(r"\d", lambda m: f"[{m[0]}]", "123") == "[1][2][3]"
        )
        assert Str.replace_matches(r"\d", "X", "123", limit=2) == "XX3"
        assert Str.replace_matches(r"\d", "X", "123", limit=0) == "123"

        # Simultaneous swap must not double-replace
        assert Str.swap({"Tacos": "Burritos", "great": "fantastic"}, "Tacos are great!") == "Burritos are fantastic!"
        assert Str.swap({"a": "b", "b": "a"}, "ab") == "ba"

    def test_padding_limit_excerpt_words_word_wrap(self) -> None:
        assert Str.pad_both("James", 10, "_") == "__James___"
        assert Str.pad_both("James", 10) == "  James   "
        assert Str.pad_left("James", 10, "-=") == "-=-=-James"
        assert Str.pad_left("James", 10) == "     James"
        assert Str.pad_right("James", 10, "-") == "James-----"
        assert Str.pad_right("James", 10) == "James     "
        with pytest.raises(ValueError, match="empty"):
            Str.pad_left("a", 5, "")

        assert (
            Str.limit("The quick brown fox jumps over the lazy dog", 20)
            == "The quick brown fox..."
        )
        assert (
            Str.limit("The quick brown fox jumps over the lazy dog", 20, " (...)")
            == "The quick brown fox (...)"
        )
        assert Str.limit("The quick brown fox", 12, preserve_words=True) == "The quick..."

        assert Str.excerpt("This is my name", "my", radius=3) == "...is my na..."
        assert (
            Str.excerpt("This is my name", "name", radius=3, omission="(...) ")
            == "(...) my name"
        )
        assert Str.excerpt("This is my name", "absent") is None

        assert (
            Str.words("Perfectly balanced, as all things should be.", 3, " >>>")
            == "Perfectly balanced, as >>>"
        )
        assert Str.words("One two", 5) == "One two"

        wrapped = Str.word_wrap(
            "The quick brown fox jumped over the lazy dog.",
            characters=20,
            break_="<br />\n",
        )
        assert wrapped == (
            "The quick brown fox<br />\n"
            "jumped over the lazy<br />\n"
            "dog."
        )
        assert Str.word_wrap("Supercalifragilistic", characters=5, cut_long_words=True) == (
            "Super\ncalif\nragil\nistic"
        )
        assert Str.word_wrap("") == ""
        assert Str.word_wrap("alpha\n\nbeta", characters=10) == "alpha\n\nbeta"
        with pytest.raises(ValueError, match=">="):
            Str.word_wrap("hello", characters=0)


class TestCaseInflectionBase64AndTransliteration:
    def test_case_helpers(self) -> None:
        assert Str.camel("foo_bar") == "fooBar"
        assert Str.studly("foo_bar") == "FooBar"
        assert Str.snake("fooBar") == "foo_bar"
        assert Str.snake("fooBar", "-") == "foo-bar"
        assert Str.snake("Foo   Bar") == "foo_bar"
        assert Str.snake("Foo Bar", "-") == "foo-bar"
        assert Str.snake("APIKey") == "api_key"
        assert snake_case("UserProfile") == "user_profile"
        assert Str.kebab("fooBar") == "foo-bar"

        assert Str.headline("steve_jobs") == "Steve Jobs"
        assert Str.headline("EmailNotificationSent") == "Email Notification Sent"
        assert Str.initials("akeem salau") == "as"
        assert Str.initials("akeem salau", capitalize=True) == "AS"
        assert Str.initials("Akeem Salau") == "AS"

        assert Str.apa("Creating A Project") == "Creating a Project"
        assert (
            Str.apa("a nice title uses the correct case")
            == "A Nice Title Uses the Correct Case"
        )
        assert Str.apa("design: a new approach") == "Design: A New Approach"

        assert Str.title("a nice title uses the correct case") == "A Nice Title Uses The Correct Case"
        assert Str.title("don't stop") == "Don't Stop"
        assert Str.lower("LARAVEL") == "laravel"
        assert Str.upper("laravel") == "LARAVEL"
        assert Str.ucfirst("foo bar") == "Foo bar"
        assert Str.lcfirst("Foo Bar") == "foo Bar"
        assert Str.ucsplit("FooBar") == ["Foo", "Bar"]
        assert Str.ucsplit("Foo Bar") == ["Foo ", "Bar"]
        assert Str.ucwords("laravel framework") == "Laravel Framework"

    def test_inflection_transliteration_slug_and_base64(self) -> None:
        assert Str.counted("order", 1) == "1 order"
        assert Str.counted("order", 1000) == "1,000 orders"

        assert Str.plural("car") == "cars"
        assert Str.plural("child") == "children"
        assert Str.plural("child", 2) == "children"
        assert Str.plural("child", 1) == "child"
        assert Str.plural("order", 0) == "orders"
        assert Str.plural("car", -1) == "car"
        assert Str.plural("item", ["a", "b"]) == "items"
        assert Str.plural("criterion") == "criteria"
        assert Str.plural("phenomenon") == "phenomena"
        assert Str.plural("datum") == "data"
        assert Str.plural("car", 1000, prepend_count=True) == "1,000 cars"

        assert Str.plural_studly("VerifiedHuman") == "VerifiedHumans"
        assert Str.plural_studly("UserFeedback") == "UserFeedback"
        assert Str.plural_studly("VerifiedHuman", 1) == "VerifiedHuman"

        assert Str.singular("cars") == "car"
        assert Str.singular("children") == "child"
        assert Str.singular("movies") == "movie"
        assert Str.singular("categories") == "category"
        assert Str.singular("criteria") == "criterion"
        assert Str.singular("phenomena") == "phenomenon"
        assert Str.singular("data") == "data"
        assert pluralize("company") == "companies"
        assert singularize("companies") == "company"

        assert Str.ascii("û") == "u"
        assert Str.ascii("äöüß", language="de") == "aeoeuess"
        assert Str.ascii("łódź", language="pl") == "lodz"
        assert Str.transliterate("ⓣⓔⓢⓣ@ⓛⓐⓡⓐⓥⓔⓛ.ⓒⓞⓜ") == "test@laravel.com"
        assert Str.transliterate("Привет мир") == "Privet mir"
        assert Str.transliterate("αβγ") == "abg"
        assert Str.transliterate("\x00hi", unknown="!", strict=True) == "!hi"
        assert Str.transliterate("Hello 😀", unknown="?") == "Hello ?"

        assert Str.slug("Laravel 5 Framework", "-") == "laravel-5-framework"
        assert Str.slug("user@example", "-") == "user-at-example"
        assert Str.slug("Straße №1", "-", language="de") == "strasse-no1"
        assert Str.slug("hello@world", "_", dictionary={"@": "at"}) == "hello_at_world"
        assert Str.slug("über", "-", language="") == "ber"

        encoded = Str.to_base64("Laravel")
        assert encoded == "TGFyYXZlbA=="
        assert Str.from_base64(encoded) == "Laravel"
        assert Str.from_base64("TGFy YXZl bA==", strict=False) == "Laravel"
        with pytest.raises(ValueError, match="Invalid Base64"):
            Str.from_base64("TGFy YXZl bA==", strict=True)
        with pytest.raises(ValueError, match="Invalid Base64"):
            Str.from_base64("/+4=")  # non-UTF-8 bytes \xff\xee
        with pytest.raises(ValueError, match="Invalid Base64"):
            Str.from_base64("not-valid!!!")


class TestAuditRegressions:
    def test_is_wildcard_linear_time_and_casefold_parity(self) -> None:
        start = time.perf_counter()
        assert Str.is_("*a" * 30 + "b", "a" * 50) is False
        assert time.perf_counter() - start < 0.5

        assert Str.is_("straß*", "STRASSE", ignore_case=True) is True
        assert Str.is_("aba*aba", "aba") is False
        assert Str.is_("aba*aba", "abaaba") is True
        assert Str.is_("a*b*c", "axxxbyyyc") is True
        assert Str.is_("*", "anything") is True
        assert Str.is_("**", "") is True

    def test_is_url_rejects_backslash_authority_confusion(self) -> None:
        assert Str.is_url(r"http://evil.com\@good.com") is False
        assert Str.is_url(r"https://example.com\path") is False

    def test_limit_preserve_words_with_leading_spaces(self) -> None:
        assert Str.limit("   superlongword", 8, preserve_words=True) == "   super..."
        assert Str.limit("   hello world", 10, preserve_words=True) == "   hello..."

    def test_inflection_rejects_non_finite_floats(self) -> None:
        for bad_count in (float("nan"), float("inf"), float("-inf")):
            with pytest.raises(ValueError, match="finite"):
                Str.plural("car", bad_count)
            with pytest.raises(ValueError, match="finite"):
                Str.counted("car", bad_count)

    def test_slug_backslash_separator_single_pass_dict_and_bounded_cache(self) -> None:
        assert Str.slug("hello world", separator="\\") == "hello\\world"
        assert Str.slug("hello   world", separator="\\") == "hello\\world"
        assert (
            Str.slug("a@b", "-", dictionary={"@": "at", "t": "x"}) == "a-at-b"
        )
        assert _slug_allowed_chars_re.cache_info().maxsize == 64


class TestUnslug:
    @pytest.mark.parametrize(
        ("slug", "expected_title", "expected_apa"),
        [
            ("my-first-post", "My First Post", "My First Post"),
            ("the-art-of-war", "The Art Of War", "The Art of War"),
            ("swiftpy-05-framework", "Swiftpy 05 Framework", "Swiftpy 05 Framework"),
            ("--a--b--", "A B", "A B"),
            ("in-the-end", "In The End", "In the End"),
            ("a", "A", "A"),
            ("", "", ""),
        ],
    )
    def test_unslug_basic_and_styles(
        self, slug: str, expected_title: str, expected_apa: str
    ) -> None:
        assert Str.unslug(slug) == expected_title
        assert Str.unslug(slug, style="title") == expected_title
        assert Str.unslug(slug, style="apa") == expected_apa

    def test_unslug_custom_separators_and_edge_cases(self) -> None:
        assert Str.unslug("my_first_post", "_") == "My First Post"
        assert Str.unslug("the_art_of_war", separator="_", style="apa") == "The Art of War"
        assert Str.unslug("a.b.c", separator=".") == "A B C"
        assert Str.unslug("a--b--c", separator="--") == "A B C"
        assert Str.unslug("hello\\world", separator="\\") == "Hello World"
        assert Str.unslug("singleword") == "Singleword"
        assert Str.unslug("----") == ""
        assert Str.unslug("___", separator="_") == ""
        assert Str.unslug("   -   -   ") == ""
        assert Str.unslug("  my-first-post  ") == "My First Post"
        assert Str.unslug("foo - bar") == "Foo Bar"
        assert Str.unslug("my-first-post\n") == "My First Post"
        assert Str.unslug("UPPER-CASE-OF-SLUG", style="apa") == "Upper Case of Slug"
        assert Str.unslug("2nd-edition-of-c++", style="apa") == "2nd Edition of C++"
        assert Str.unslug("café-crème") == "Café Crème"
        assert Str.unslug("straße-für-alle", style="apa") == "Straße Für Alle"
        assert Str.unslug("iphone-15-pro") == "Iphone 15 Pro"
        assert Str.unslug("hello world-foo", "-") == "Hello World Foo"
        assert Str.unslug("snake_case-mixed", "-") == "Snake_Case Mixed"

    def test_unslug_roundtrip_stability_with_slug(self) -> None:
        corpus = [
            "My First Post",
            "The Art of War",
            "SwiftPY 0.5 Framework",
            "user@example",
            "Straße №1",
            "  hello   world  ",
            "iPhone 15 Pro",
            "---",
            "",
        ]
        for raw in corpus:
            for sep in ("-", "_", ".", "--", "\\"):
                slugged = Str.slug(raw, sep)
                unslugged = Str.unslug(slugged, sep)
                assert Str.slug(unslugged, sep) == slugged
                unslugged_apa = Str.unslug(slugged, sep, style="apa")
                assert Str.slug(unslugged_apa, sep) == slugged

    def test_unslug_validation_errors(self) -> None:
        bad_slug: Any = 123
        bad_sep: Any = None
        bad_style: Any = 42
        bad_style_name: Any = "kebab"

        with pytest.raises(TypeError, match="slug must be a str"):
            Str.unslug(bad_slug)
        with pytest.raises(TypeError, match="separator must be a str"):
            Str.unslug("a-b", bad_sep)
        with pytest.raises(ValueError, match="separator cannot be empty"):
            Str.unslug("a-b", "")
        with pytest.raises(TypeError, match="style must be a str"):
            Str.unslug("a-b", style=bad_style)
        with pytest.raises(ValueError, match="style must be 'title' or 'apa'"):
            Str.unslug("a-b", style=bad_style_name)

