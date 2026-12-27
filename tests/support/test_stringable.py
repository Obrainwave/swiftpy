from __future__ import annotations

import builtins
import re
from typing import Any

import pytest

import swiftpy
from swiftpy import (
    Application,
    HtmlString,
    Str,
    Stringable,
    Uri,
    decrypt,
    encrypt,
    string,
)
from swiftpy import validation as validation_pkg
from swiftpy.core.container import bind_container


class TestStringableValueSemanticsAndEntryPoints:
    def test_string_helper_and_value_semantics(self) -> None:
        s1 = string("Akeem").append(" Salau")
        assert isinstance(s1, Stringable)
        assert str(s1) == "Akeem Salau"
        assert s1.value() == "Akeem Salau"
        assert s1.to_string() == "Akeem Salau"
        assert len(s1) == 11
        assert string().snake("FooBar") == "foo_bar"

        base = Str.of("hello")
        uppered = base.upper()
        assert base.value() == "hello"  # immutable
        assert uppered.value() == "HELLO"
        assert base == Str.of("hello")
        assert base != uppered
        assert base != "hello"
        assert repr(base) == "Stringable('hello')"
        assert len({base, Str.of("hello")}) == 1

        empty = Str.of("")
        assert empty.value() == ""
        assert empty.is_empty() is True
        assert Str.of(base) == base
        assert string() is Str
        none_arg: Any = None
        string_proxy: Any = string(none_arg)
        assert string_proxy is Str
        assert string("") == empty
        assert builtins.str is str
        assert swiftpy.str_ is validation_pkg.str_

        for invalid in (None, 123, b"bytes"):
            bad_input: Any = invalid
            with pytest.raises(TypeError):
                Str.of(bad_input)
        bad_str_arg: Any = 123
        with pytest.raises(TypeError):
            string(bad_str_arg)


class TestStringableFluentMethods:
    def test_mirrored_fluent_and_terminal_methods(self) -> None:
        assert str(Str.of("This is my name").after("This is")) == " my name"
        assert str(Str.of(r"App\Http\Controllers\Controller").after_last("\\")) == "Controller"
        assert str(Str.of("a nice title uses the correct case").apa()) == "A Nice Title Uses the Correct Case"
        assert str(Str.of("ü").ascii()) == "u"
        assert str(Str.of("This is my name").before("my name")) == "This is "
        assert str(Str.of("This is my name").before_last("is")) == "This "
        assert str(Str.of("This is my name").between("This", "name")) == " is my "
        assert str(Str.of("[a] bc [d]").between_first("[", "]")) == "a"
        assert str(Str.of("foo_bar").camel()) == "fooBar"
        assert Str.of("This is my name.").char_at(6) == "s"
        assert str(Str.of("https://laravel.com").chop_start("https://")) == "laravel.com"
        assert str(Str.of("http://laravel.com").chop_start(["https://", "http://"])) == "laravel.com"
        assert str(Str.of("laravel.com").chop_start(["https://"])) == "laravel.com"
        assert str(Str.of("https://laravel.com").chop_end(".com")) == "https://laravel"
        assert str(Str.of("laravel.com/index.php").chop_end([".html", ".php"])) == "laravel.com/index"
        assert str(Str.of("laravel.com").chop_end([".php"])) == "laravel.com"
        assert str(Str.of("The   Laravel   Framework").deduplicate()) == "The Laravel Framework"
        assert str(Str.of("The---Laravel---Framework").deduplicate("-")) == "The-Laravel-Framework"
        assert str(Str.of("a--__b").deduplicate(["-", "_"])) == "a-_b"
        assert Str.of("This is my name").contains("my") is True
        assert Str.of("This is my name").contains("MY", ignore_case=True) is True
        assert Str.of("This is my name").contains("missing") is False
        assert Str.of("This is my name").contains_all(["my", "name"]) is True
        assert Str.of("This is my name").contains_all(["MY", "NAME"], ignore_case=True) is True
        assert Str.of("This is my name").contains_all(["my", "missing"]) is False
        assert Str.of("This is name").doesnt_contain("my") is True
        assert Str.of("This is MY name").doesnt_contain("my", ignore_case=True) is False
        assert Str.of("This is my name").doesnt_end_with("dog") is True
        assert Str.of("This is my name").doesnt_end_with("name") is False
        assert Str.of("This is my name").doesnt_start_with("That") is True
        assert Str.of("This is my name").doesnt_start_with("This") is False
        assert Str.of("This is my name").ends_with("name") is True
        assert Str.of("This is my name").ends_with("dog") is False
        assert Str.of("This is my name").excerpt("my", radius=3) == "...is my na..."
        assert Str.of("This is my name").excerpt("name", radius=3, omission="(...) ") == "(...) my name"
        assert Str.of("This is my name").excerpt("missing") is None
        assert str(Str.of("this/string").finish("/")) == "this/string/"
        assert str(Str.of("this/string/").finish("/")) == "this/string/"
        assert str(Str.of("TGFyYXZlbA==").from_base64()) == "Laravel"
        assert str(Str.of("Akeem_Salau").headline()) == "Akeem Salau"
        assert str(Str.of("Akeem Salau").initials().upper()) == "AS"
        assert str(Str.of("**Laravel**").inline_markdown()) == "<strong>Laravel</strong>"
        assert Str.of("foobar").is_("foo*") is True
        assert Str.of("foobar").is_("baz*") is False
        assert Str.of("photo.JPG").is_("*.jpg", ignore_case=True) is True
        assert Str.of("Akeem").is_ascii() is True
        assert Str.of("ü").is_ascii() is False
        assert Str.of("[1,2,3]").is_json() is True
        assert Str.of('{first: "John"}').is_json() is False
        assert Str.of("01gd6r360bp37zj17nxb55yv40").is_ulid() is True
        assert Str.of("Akeem").is_ulid() is False
        assert Str.of("http://example.com").is_url() is True
        assert Str.of("http://example.com").is_url(["http", "https"]) is True
        assert Str.of("ftp://example.com").is_url(["http", "https"]) is False
        assert Str.of("Akeem").is_url() is False
        assert Str.of("5ace9ab9-e9cf-4ec6-a19d-5881212a452c").is_uuid() is True
        assert Str.of("5ace9ab9-e9cf-4ec6-a19d-5881212a452c").is_uuid(version=4) is True
        assert Str.of("5ace9ab9-e9cf-4ec6-a19d-5881212a452c").is_uuid(version=1) is False
        assert Str.of("Akeem").is_uuid() is False
        assert str(Str.of("fooBar").kebab()) == "foo-bar"
        assert str(Str.of("Foo Bar").lcfirst()) == "foo Bar"
        assert Str.of("Laravel").length() == 7
        assert Str.of("héllo").length() == 5
        assert Str.of("héllo").length("utf-8") == 6
        assert str(Str.of("The quick brown fox jumps over the lazy dog").limit(20)) == "The quick brown fox..."
        assert str(Str.of("The quick brown fox jumps over the lazy dog").limit(20, " (...)")) == "The quick brown fox (...)"
        assert str(Str.of("The quick brown fox").limit(12, preserve_words=True)) == "The quick..."
        assert str(Str.of("日本語").limit(2)) == "日本..."
        assert str(Str.of("hello").limit(0, "---")) == "---"
        assert str(Str.of("LARAVEL").lower()) == "laravel"
        assert str(Str.of("# Laravel").markdown()) == "<h1>Laravel</h1>"
        assert str(Str.of("Akeem@example.com").mask("*", 4, -4)) == "Akee*********.com"
        assert str(Str.of("Akeem@example.com").mask("*", -15, 3)) == "Ak***@example.com"
        assert str(Str.of("héllo").mask("*", 1, 2)) == "h**lo"
        assert str(Str.of("foo bar").match(r"foo (.*)")) == "bar"
        assert Str.of("bar foo bar").match_all(r"bar") == ["bar", "bar"]
        assert Str.of("foo bar").is_match(r"foo (.*)") is True
        assert Str.of("foo bar").is_match(r"\d+") is False
        assert str(Str.of("James").pad_both(10, "_")) == "__James___"
        assert str(Str.of("James").pad_left(10, "-=")) == "-=-=-James"
        assert str(Str.of("James").pad_right(10, "-")) == "James-----"
        assert str(Str.of("order").counted(1000)) == "1,000 orders"
        assert str(Str.of("car").plural(1000, prepend_count=True)) == "1,000 cars"
        assert Str.of("Hello, World!").position("W") == 7
        assert Str.of("Hello, World!").position("z") is None
        assert str(Str.of("Arkansas is quite beautiful!").remove("quite ")) == "Arkansas is beautiful!"
        assert str(Str.of("Apple Pie").remove(["a", "e"], case_sensitive=False)) == "ppl Pi"
        assert str(Str.of("a").repeat(5)) == "aaaaa"
        assert str(Str.of("Laravel 6.x").replace("6.x", "7.x")) == "Laravel 7.x"
        assert str(Str.of("PHP Framework").replace("php", "SwiftPY", case_sensitive=False)) == "SwiftPY Framework"
        assert str(Str.of("between ? and ?").replace_array("?", ["8:30", "9:00"])) == "between 8:30 and 9:00"
        assert str(Str.of("the quick fox and the dog").replace_first("the", "a")) == "a quick fox and the dog"
        assert str(Str.of("the quick fox and the dog").replace_last("the", "a")) == "the quick fox and a dog"
        assert str(Str.of("(+1) 501-555-1000").replace_matches(r"[^A-Za-z0-9]++", "")) == "15015551000"
        assert str(Str.of("123").replace_matches(r"\d", lambda m: f"[{m[0]}]")) == "[1][2][3]"
        assert str(Str.of("123").replace_matches(r"\d", "X", limit=2)) == "XX3"
        assert str(Str.of("123").replace_matches(r"\d", "X", limit=0)) == "123"
        assert str(Str.of("Hello World").replace_start("Hello", "Laravel")) == "Laravel World"
        assert str(Str.of("Hello World").replace_start("World", "Laravel")) == "Hello World"
        assert str(Str.of("Hello World").replace_end("World", "Laravel")) == "Hello Laravel"
        assert str(Str.of("Hello World").replace_end("Hello", "Laravel")) == "Hello World"
        assert str(Str.of("cars").singular()) == "car"
        assert str(Str.of("Laravel Framework").slug("-")) == "laravel-framework"
        assert str(Str.of("Straße").slug("-", language="de")) == "strasse"
        assert str(Str.of("fooBar").snake()) == "foo_bar"
        assert str(Str.of("    laravel    framework    ").squish()) == "laravel framework"
        assert str(Str.of("this/string").start("/")) == "/this/string"
        assert str(Str.of("/this/string").start("/")) == "/this/string"
        assert Str.of("This is my name").starts_with("This") is True
        assert Str.of("This is my name").starts_with("That") is False
        assert str(Str.of("foo_bar").studly()) == "FooBar"
        assert str(Str.of("Laravel Framework").substr(8, 5)) == "Frame"
        assert str(Str.of("héllo").substr(1, 3)) == "éll"
        assert str(Str.of("The Framework").substr_replace(" Laravel", 3, 0)) == "The Laravel Framework"
        assert str(Str.of("Tacos are great!").swap({"Tacos": "Burritos", "great": "fantastic"})) == "Burritos are fantastic!"
        assert str(Str.of("Build something amazing!").take(5)) == "Build"
        assert str(Str.of("😀abc").take(2)) == "😀a"
        assert str(Str.of("a nice title uses the correct case").title()) == "A Nice Title Uses The Correct Case"
        assert str(Str.of("Laravel").to_base64()) == "TGFyYXZlbA=="
        assert str(Str.of("ⓣⓔⓢⓣ@ⓛⓐⓡⓐⓥⓔⓛ.ⓒⓞⓜ").transliterate()) == "test@laravel.com"
        assert str(Str.of("  Laravel  ").trim()) == "Laravel"
        assert str(Str.of("  Laravel  ").ltrim()) == "Laravel  "
        assert str(Str.of("  Laravel  ").rtrim()) == "  Laravel"
        assert str(Str.of("foo bar").ucfirst()) == "Foo bar"
        assert Str.of("Foo Bar").ucsplit() == ["Foo ", "Bar"]
        assert str(Str.of("laravel framework").ucwords()) == "Laravel Framework"
        assert str(Str.of("-Laravel-").unwrap("-")) == "Laravel"
        assert str(Str.of("laravel").upper()) == "LARAVEL"
        assert Str.of("Hello, world!").word_count() == 2
        assert Str.of("café crème").word_count() == 2
        assert str(Str.of("Perfectly balanced, as all things should be.").words(3, " >>>")) == "Perfectly balanced, as >>>"
        assert str(Str.of("Laravel").wrap('"')) == '"Laravel"'

    def test_stringable_only_composition_and_inspection(self) -> None:
        assert str(Str.of("Akeem").append(" Salau")) == "Akeem Salau"
        assert str(Str.of("Framework").prepend("Laravel ")) == "Laravel Framework"
        assert str(Str.of("Laravel").new_line().append("Framework")) == "Laravel\nFramework"

        assert str(Str.of("/foo/bar/baz").basename()) == "baz"
        assert str(Str.of("/foo/bar/baz.jpg").basename(".jpg")) == "baz"
        assert str(Str.of("/foo/bar/baz").dirname()) == "/foo/bar"
        assert str(Str.of("/foo/bar/baz").dirname(2)) == "/foo"
        assert str(Str.of(r"Foo\Bar\Baz").class_basename()) == "Baz"

        assert Str.of("foo bar baz").explode(" ") == ["foo", "bar", "baz"]
        assert Str.of("foo bar baz").explode(" ", limit=2) == ["foo", "bar baz"]
        assert Str.of("foo bar baz").explode(" ", limit=-1) == ["foo", "bar"]
        assert Str.of("one, two, three").split(r"[\s,]+") == ["one", "two", "three"]
        assert Str.of("Hello").split(2) == ["He", "ll", "o"]
        assert Str.of("filename.jpg").scan(r"%[^.].%s") == ["filename", "jpg"]
        assert Str.of("user:42 score:9.5").scan("user:%d score:%f") == [42, 9.5]

        assert str(Str.of('<a href="https://example.com">Akeem <b>Salau</b></a>').strip_tags()) == "Akeem Salau"
        assert str(Str.of('<a href="https://example.com">Akeem <b>Salau</b></a>').strip_tags("<b>")) == "Akeem <b>Salau</b>"

        assert Str.of("   ").is_blank() is True
        assert Str.of("<p> </p>").strip_tags().is_blank() is True
        assert Str.of("0").is_blank() is False
        assert Str.of("Laravel").is_not_blank() is True
        assert Str.of("  ").trim().is_empty() is True
        assert Str.of("Laravel").trim().is_not_empty() is True
        assert Str.of("Laravel").exactly("Laravel") is True
        assert Str.of("Laravel").exactly("Other") is False
        assert Str.of("Laravel Framework").test(r"Laravel") is True
        assert Str.of("Laravel Framework").test(r"\d+") is False

        seen: list[str] = []
        piped = (
            Str.of("Laravel")
            .append(" Framework")
            .tap(lambda s: seen.append(s.value()))
            .pipe(lambda s: s.lower())
            .prepend("Name: ")
        )
        assert seen == ["Laravel Framework"]
        assert str(piped) == "Name: laravel framework"

        assert (
            str(Str.of("secret").hash())
            == "2bb80d537b1da3e38bd30361aa855686bde0eacd7162fef6a25fe97bf527a25b"
        )
        assert (
            str(Str.of("secret").hash(algorithm="sha256"))
            == "2bb80d537b1da3e38bd30361aa855686bde0eacd7162fef6a25fe97bf527a25b"
        )
        assert str(Str.of("secret").hash("md5")) == "5ebe2294ecd0e0f08eab7690d2a6ee69"
        with pytest.raises(ValueError, match="Unsupported hash algorithm"):
            Str.of("secret").hash("shake_128")

        html_str = Str.of("Nuno Maduro").to_html_string()
        assert isinstance(html_str, HtmlString) and html_str.to_html() == "Nuno Maduro"

        uri = Str.of("https://example.com").to_uri()
        assert isinstance(uri, Uri) and uri.host() == "example.com"

        async def _bad_async(s: Stringable) -> Stringable:
            return s

        async def _bad_async_match(_m: re.Match[str]) -> str:
            return "x"

        with pytest.raises(TypeError, match="async"):
            Str.of("x").pipe(_bad_async)
        with pytest.raises(TypeError, match="async"):
            Str.of("x").tap(_bad_async)
        bad_rm_cb: Any = _bad_async_match
        with pytest.raises(TypeError, match="async"):
            Str.of("1").replace_matches(r"\d", bad_rm_cb)

    def test_encrypt_decrypt_interop_with_crypt(self) -> None:
        app = Application(
            config={"app": {"key": "base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="}},
            auto_discover_providers=False,
        )
        with bind_container(app.container):
            token = Str.of("secret-payload").encrypt()
            assert token.value().startswith("v1.")
            assert str(token.decrypt()) == "secret-payload"
            assert decrypt(str(token)) == "secret-payload"
            assert str(Str.of(encrypt("from-crypt")).decrypt()) == "from-crypt"

    def test_all_16_when_combinators(self) -> None:
        assert str(Str.of("Akeem").when(True, lambda s: s.append(" Salau"))) == "Akeem Salau"
        assert str(Str.of("Akeem").when(False, lambda s: s.append(" X"), lambda s: s.append(" Y"))) == "Akeem Y"
        assert str(Str.of("Akeem").when(True, lambda _s: None)) == "Akeem"

        assert str(Str.of("tony stark").when_contains("tony", lambda s: s.title())) == "Tony Stark"
        assert str(Str.of("tony stark").when_contains(["tony", "hulk"], lambda s: s.title())) == "Tony Stark"
        assert str(Str.of("tony stark").when_contains_all(["tony", "stark"], lambda s: s.title())) == "Tony Stark"
        assert str(Str.of("disney world").when_doesnt_end_with("land", lambda s: s.title())) == "Disney World"
        assert str(Str.of("disney world").when_doesnt_start_with("sea", lambda s: s.title())) == "Disney World"
        assert str(Str.of("  ").trim().when_empty(lambda s: s.prepend("Laravel"))) == "Laravel"
        assert str(Str.of("Framework").when_not_empty(lambda s: s.prepend("Laravel "))) == "Laravel Framework"
        assert str(Str.of("disney world").when_starts_with("disney", lambda s: s.title())) == "Disney World"
        assert str(Str.of("disney world").when_ends_with("world", lambda s: s.title())) == "Disney World"
        assert str(Str.of("laravel").when_exactly("laravel", lambda s: s.title())) == "Laravel"
        assert str(Str.of("framework").when_not_exactly("laravel", lambda s: s.title())) == "Framework"
        assert str(Str.of("foo/bar").when_is("foo/*", lambda s: s.append("/baz"))) == "foo/bar/baz"
        assert str(Str.of("laravel").when_is_ascii(lambda s: s.title())) == "Laravel"
        assert str(Str.of("01gd6r360bp37zj17nxb55yv40").when_is_ulid(lambda s: s.substr(0, 8))) == "01gd6r36"
        assert (
            str(Str.of("a0a2a2d2-0b87-4a18-83f2-2529882be2de").when_is_uuid(lambda s: s.substr(0, 8)))
            == "a0a2a2d2"
        )
        assert str(Str.of("laravel framework").when_test(r"laravel", lambda s: s.title())) == "Laravel Framework"

        # False predicates without defaults keep original; third-arg defaults execute cleanly
        assert str(Str.of("tony stark").when_contains("banner", lambda s: s.upper())) == "tony stark"
        assert (
            str(
                Str.of("tony stark").when_contains(
                    "BANNER",
                    lambda s: s.upper(),
                    lambda s: s.append("!"),
                    ignore_case=True,
                )
            )
            == "tony stark!"
        )
        assert (
            str(
                Str.of("tony stark").when_contains(
                    "TONY",
                    lambda s, _n: s.upper(),
                    ignore_case=True,
                )
            )
            == "TONY STARK"
        )
        assert (
            str(Str.of("tony stark").when_contains_all(["tony", "banner"], lambda s: s.upper(), lambda s: s.prepend("no:")))
            == "no:tony stark"
        )
        assert (
            str(Str.of("disney world").when_starts_with("sea", lambda s: s.upper(), lambda s: s.prepend("other:")))
            == "other:disney world"
        )
        assert (
            str(Str.of("disney world").when_ends_with("land", lambda s: s.upper(), lambda s: s.append("!")))
            == "disney world!"
        )
        assert (
            str(Str.of("disney world").when_doesnt_start_with("disney", lambda s: s.upper(), lambda s: s.append(":ok")))
            == "disney world:ok"
        )
        assert (
            str(Str.of("disney world").when_doesnt_end_with("world", lambda s: s.upper(), lambda s: s.append(":ok")))
            == "disney world:ok"
        )
        assert (
            str(Str.of("non-empty").when_empty(lambda s: s.append("X"), lambda s: s.append("!")))
            == "non-empty!"
        )
        assert (
            str(Str.of("").when_not_empty(lambda s: s.append("X"), lambda s: s.append("was-empty")))
            == "was-empty"
        )
        assert (
            str(Str.of("a").when_exactly("b", lambda s: s.upper(), lambda s: s.append("-diff")))
            == "a-diff"
        )
        assert (
            str(Str.of("same").when_not_exactly("same", lambda s: s.upper(), lambda s: s.append("-same")))
            == "same-same"
        )
        assert (
            str(Str.of("photo.JPG").when_is("*.jpg", lambda s: s.upper(), ignore_case=True))
            == "PHOTO.JPG"
        )
        assert (
            str(Str.of("foo/bar").when_is("baz/*", lambda s: s.upper(), lambda s: s.append("/miss")))
            == "foo/bar/miss"
        )
        assert str(Str.of("ü").when_is_ascii(lambda s: s.upper(), lambda s: s.ascii())) == "u"
        assert (
            str(Str.of("not-ulid").when_is_ulid(lambda s: s.upper(), lambda _s: "fallback-ulid"))
            == "fallback-ulid"
        )
        assert (
            str(
                Str.of("a0a2a2d2-0b87-4a18-83f2-2529882be2de").when_is_uuid(
                    lambda s: s.upper(),
                    lambda s: s.substr(0, 4),
                    version=1,
                )
            )
            == "a0a2"
        )
        assert (
            str(Str.of("abc").when_test(r"\d+", lambda s: s.upper(), lambda s: s.append("-nodigits")))
            == "abc-nodigits"
        )

        # Returning None from when_empty / when_not_empty keeps original unchanged
        def _return_none(_s: Stringable) -> None:
            return None

        assert str(Str.of("").when_empty(_return_none)) == ""
        assert str(Str.of("Framework").when_not_empty(_return_none)) == "Framework"

        def _bad_return(_s: Stringable) -> Any:
            return 123

        bad_when_cb: Any = _bad_return
        with pytest.raises(TypeError, match="Stringable, str, or None"):
            Str.of("x").when(True, bad_when_cb)


class TestStringableAuditRegressions:
    def test_hash_rejects_xof_algorithms_cleanly(self) -> None:
        for algo in ("shake128", "SHAKE128", "shake256", "SHAKE256", "shake_128", "shake_256"):
            with pytest.raises(ValueError, match="Unsupported hash algorithm"):
                Str.of("secret").hash(algo)

    def test_scan_octal_width_and_invalid_format_handling(self) -> None:
        assert Str.of("010").scan("%i") == [8]
        assert Str.of("-010").scan("%i") == [-8]
        assert Str.of("+010").scan("%i") == [8]
        assert Str.of("0x10").scan("%i") == [16]
        assert Str.of("0").scan("%i") == [0]
        assert Str.of("1234").scan("%2x") == [18]
        assert Str.of("12.345").scan("%4f") == [12.3]
        assert Str.of("abcdef").scan("%3[a-z]") == ["abc"]
        assert Str.of("foo bar").scan("%*s %s") == ["bar"]

        with pytest.raises(ValueError, match="must be >= 1"):
            Str.of("abc").scan("%0s")
        with pytest.raises(ValueError, match="Invalid scan"):
            Str.of("abc").scan("%[z-a]")
        with pytest.raises(ValueError, match="width exceeds"):
            Str.of("abc").scan("%999999c")

    def test_dirname_trailing_slash_consistency(self) -> None:
        assert str(Str.of("/foo/bar/").dirname()) == "/foo"
        assert str(Str.of("/foo/bar/").dirname(2)) == "/"
        assert str(Str.of("/").dirname()) == "/"
        assert str(Str.of("///").dirname()) == "/"
        assert str(Str.of("foo/").dirname()) == "."
        assert str(Str.of("").dirname()) == ""

    def test_new_line_enforces_max_repeat_output_bound(self) -> None:
        with pytest.raises(ValueError, match="maximum length"):
            Str.of("a").new_line(10_485_761)

    def test_mixed_arity_when_callbacks_string_none_and_str_uuid_fake(self) -> None:
        assert (
            str(
                Str.of("x").when_contains(
                    "z",
                    lambda s: s.upper(),
                    lambda s, needle: s.append(f":{needle}"),
                )
            )
            == "x:z"
        )
        assert (
            str(
                Str.of("x").when_contains(
                    "x",
                    lambda s, needle: s.append(f"={needle}"),
                    lambda s: s.upper(),
                )
            )
            == "x=x"
        )
        assert string(None) is Str

        fixed = "11111111-1111-7111-8111-111111111111"
        with Str.fake_uuids(lambda: fixed):
            assert str(Str.uuid()) == fixed

    def test_unslug_fluent_chaining_and_immutability(self) -> None:
        original = Str.of("the-art-of-war")
        titled = original.unslug()
        apa_titled = original.unslug(style="apa")

        assert isinstance(titled, Stringable)
        assert isinstance(apa_titled, Stringable)
        assert str(original) == "the-art-of-war"
        assert str(titled) == "The Art Of War"
        assert str(apa_titled) == "The Art of War"
        assert Str.of("Hello World").slug().unslug().value() == "Hello World"
        assert Str.of("my_first_post").unslug("_").to_string() == "My First Post"
        assert Str.of("  foo - bar  ").unslug().value() == "Foo Bar"

        bad_sep: Any = 123
        bad_style: Any = "kebab"
        with pytest.raises(TypeError, match="separator must be a str"):
            Str.of("a-b").unslug(bad_sep)
        with pytest.raises(ValueError, match="separator cannot be empty"):
            Str.of("a-b").unslug("")
        with pytest.raises(ValueError, match="style must be 'title' or 'apa'"):
            Str.of("a-b").unslug(style=bad_style)

