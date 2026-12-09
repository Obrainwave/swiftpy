from __future__ import annotations

import asyncio
import string as py_string
import time
import uuid
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest

from swiftpy import HtmlString, Str, e
from swiftpy.support import _str_ops as str_ops_module


class TestHtmlAndEscaping:
    def test_e_helper_and_html_string(self) -> None:
        assert e("<html>foo</html>") == "&lt;html&gt;foo&lt;/html&gt;"
        assert e("A 'quote' & \"double\"") == "A &#x27;quote&#x27; &amp; &quot;double&quot;"
        assert e("&amp; &lt;b&gt;", double_encode=True) == "&amp;amp; &amp;lt;b&amp;gt;"
        assert e("&amp; &lt;b&gt; & invalid", double_encode=False) == "&amp; &lt;b&gt; &amp; invalid"
        assert e(None) == ""

        safe = HtmlString("<strong>Bold</strong>")
        assert e(safe) == "<strong>Bold</strong>"
        assert safe.__html__() == "<strong>Bold</strong>"
        assert safe.to_html() == "<strong>Bold</strong>"
        assert str(safe) == "<strong>Bold</strong>"
        assert safe.is_not_empty() is True
        assert HtmlString("").is_empty() is True
        assert safe == HtmlString("<strong>Bold</strong>")
        assert safe != HtmlString("<em>Other</em>")
        assert safe != "<strong>Bold</strong>"
        assert repr(safe) == "HtmlString('<strong>Bold</strong>')"
        assert len(safe) == len("<strong>Bold</strong>")
        assert len({safe, HtmlString("<strong>Bold</strong>")}) == 1
        assert e(123) == "123"
        assert e(["a"]) == "[&#x27;a&#x27;]"

        class _CustomHtml:
            def __html__(self) -> str:
                return "<i>custom</i>"

        class _BadHtml:
            def __html__(self) -> int:
                return 42

        assert e(_CustomHtml()) == "<i>custom</i>"
        with pytest.raises(TypeError, match="__html__"):
            e(_BadHtml())
        bad_double_enc: Any = "yes"
        with pytest.raises(TypeError, match="double_encode"):
            e("x", double_encode=bad_double_enc)

        bad_html: Any = 123
        with pytest.raises(TypeError):
            HtmlString(bad_html)


class TestMarkdownAndSecurity:
    def test_markdown_and_inline_markdown(self) -> None:
        assert Str.markdown("# Laravel") == "<h1>Laravel</h1>"
        assert (
            Str.markdown("# Akeem <b>Salau</b>", {"html_input": "strip"})
            == "<h1>Akeem Salau</h1>"
        )
        assert (
            Str.markdown("# Akeem <b>Salau</b>", html_input="escape")
            == "<h1>Akeem &lt;b&gt;Salau&lt;/b&gt;</h1>"
        )
        assert (
            Str.markdown("# Akeem <b>Salau</b>", html_input="allow")
            == "<h1>Akeem <b>Salau</b></h1>"
        )

        # Default XSS protection: strip raw HTML and neutralize unsafe links
        xss_md = Str.markdown('Inject: <script>alert("Hello XSS!");</script>')
        assert xss_md == "<p>Inject: alert(&quot;Hello XSS!&quot;);</p>"

        assert Str.inline_markdown("**Laravel**") == "<strong>Laravel</strong>"
        assert (
            Str.inline_markdown(
                'Inject: <script>alert("Hello XSS!");</script>',
                {"html_input": "strip", "allow_unsafe_links": False},
            )
            == "Inject: alert(&quot;Hello XSS!&quot;);"
        )

        # Blocks unsafe javascript:, data:, and entity-obfuscated links
        unsafe_link = Str.inline_markdown("[click](javascript:alert(1))")
        assert "javascript:" not in unsafe_link
        assert unsafe_link == "<a>click</a>"

        obfuscated = Str.inline_markdown("[click](&#106;avascript:alert(1))")
        assert "javascript" not in obfuscated.lower()
        assert obfuscated == "<a>click</a>"

        vb_img = Str.inline_markdown("![alt](vbscript:msgbox(1))")
        assert "vbscript:" not in vb_img
        assert vb_img == '<img src="" alt="alt" />' or "vbscript" not in vb_img

        bad_html_mode: Any = "invalid"
        with pytest.raises(ValueError, match="html_input"):
            Str.markdown("# Hi", html_input=bad_html_mode)

        # Safe link works cleanly
        safe_link = Str.inline_markdown("[Docs](https://example.com/docs)")
        assert safe_link == '<a href="https://example.com/docs">Docs</a>'

    def test_gfm_blocks_lists_tables_and_code(self) -> None:
        md = (
            "## Summary\n\n"
            "---\n\n"
            "- *One*\n"
            "- ~~Two~~\n\n"
            "1. First\n"
            "2. Second\n\n"
            "> Quoted `code`\n\n"
            "| Name | Role |\n"
            "| :--- | ---: |\n"
            "| Ada | Admin |\n\n"
            "```python\n"
            "x = 1 < 2\n"
            "```"
        )
        rendered = Str.markdown(md)
        assert "<h2>Summary</h2>" in rendered
        assert "<hr />" in rendered
        assert "<ul>\n<li><em>One</em></li>\n<li><del>Two</del></li>\n</ul>" in rendered
        assert "<ol>\n<li>First</li>\n<li>Second</li>\n</ol>" in rendered
        assert "<blockquote>\n<p>Quoted <code>code</code></p>\n</blockquote>" in rendered
        assert "<table>" in rendered
        assert '<th style="text-align: left">Name</th>' in rendered
        assert '<td style="text-align: right">Admin</td>' in rendered
        assert '<pre><code class="language-python">x = 1 &lt; 2\n</code></pre>' in rendered

    def test_markdown_audit_regressions(self) -> None:
        # Strict safe-scheme allowlist when allow_unsafe_links=False (default)
        assert Str.inline_markdown("[x](blob:https://evil.com/1)") == "<a>x</a>"
        assert Str.inline_markdown("[x](ftp://files.example.com/a)") == "<a>x</a>"
        assert Str.inline_markdown("[x](custom+scheme:payload)") == "<a>x</a>"
        assert (
            Str.inline_markdown("[x](mailto:a@b.com)")
            == '<a href="mailto:a@b.com">x</a>'
        )
        assert (
            Str.inline_markdown("[x](tel:+123456789)")
            == '<a href="tel:+123456789">x</a>'
        )
        assert (
            Str.inline_markdown("[x](/relative/path)")
            == '<a href="/relative/path">x</a>'
        )
        assert Str.inline_markdown("[x](#anchor)") == '<a href="#anchor">x</a>'
        assert (
            Str.inline_markdown(
                "[x](blob:https://evil.com/1)", allow_unsafe_links=True
            )
            == '<a href="blob:https://evil.com/1">x</a>'
        )

        # XML-namespaced tags are treated as raw HTML (stripped by default), never autolinks
        assert Str.markdown("<svg:script>") == ""
        assert (
            Str.inline_markdown("<svg:script>alert(1)</svg:script>") == "alert(1)"
        )
        assert (
            Str.inline_markdown("<https://example.com>")
            == '<a href="https://example.com">https://example.com</a>'
        )
        assert (
            Str.inline_markdown("<mailto:user@example.com>")
            == '<a href="mailto:user@example.com">mailto:user@example.com</a>'
        )
        assert (
            Str.inline_markdown("<user@example.com>")
            == '<a href="mailto:user@example.com">user@example.com</a>'
        )

        # CommonMark backtick-fence rules: inline triple backticks & 4-space-indented fence
        assert Str.markdown("```inline code```") == "<p><code>inline code</code></p>"
        fenced_md = "```python\n    ```\nstill_in_code = True\n```"
        assert (
            Str.markdown(fenced_md)
            == '<pre><code class="language-python">    ```\nstill_in_code = True\n</code></pre>'
        )

        # Linear-time inline scanning under pathological adversarial inputs
        adversarial_inputs = (
            "[" * 20_000,
            "*a " * 20_000,
            '<a "' * 10_000,
            "`" + "``" * 10_000,
            "<!--" * 10_000,
            "[a](" + "(" * 100 + "x" + ")" * 100 + ")",
        )
        for payload in adversarial_inputs:
            started = time.perf_counter()
            Str.inline_markdown(payload)
            assert time.perf_counter() - started < 1.0


class TestIdentifiersAndTestFakes:
    def test_random_and_password_generation(self) -> None:
        rand = Str.random(40)
        assert len(rand) == 40
        assert all(ch in (py_string.ascii_letters + py_string.digits) for ch in rand)
        assert Str.random(0) == ""

        default_pw = Str.password()
        assert len(default_pw) == 32
        pw = Str.password(12)
        assert len(pw) == 12
        assert any(ch.isalpha() for ch in pw)
        assert any(ch.isdigit() for ch in pw)
        assert any(not ch.isalnum() for ch in pw)

        letters_only = Str.password(16, letters=True, numbers=False, symbols=False)
        assert len(letters_only) == 16 and letters_only.isalpha()

        with_spaces = Str.password(24, spaces=True)
        assert len(with_spaces) == 24
        assert " " in with_spaces

        # Minimum length matching pool count deterministically draws 1 char from every enabled pool
        exact_four = Str.password(4, letters=True, numbers=True, symbols=True, spaces=True)
        assert len(exact_four) == 4
        assert any(ch.isalpha() for ch in exact_four)
        assert any(ch.isdigit() for ch in exact_four)
        assert " " in exact_four
        assert any(ch != " " and not ch.isalnum() for ch in exact_four)

        with pytest.raises(ValueError, match="character group"):
            Str.password(8, letters=False, numbers=False, symbols=False, spaces=False)

    def test_uuid_ordered_uuid_uuid7_and_ulid(self) -> None:
        u4 = Str.uuid()
        assert isinstance(u4, uuid.UUID)
        assert u4.version == 4
        assert Str.is_uuid(str(u4), version=4) is True

        ordered = [str(Str.ordered_uuid()) for _ in range(200)]
        assert ordered == sorted(ordered)
        assert len(set(ordered)) == 200
        assert all(Str.is_uuid(item, version=4) for item in ordered)

        u7_list = [str(Str.uuid7()) for _ in range(200)]
        assert u7_list == sorted(u7_list)
        assert len(set(u7_list)) == 200
        assert all(Str.is_uuid(item, version=7) for item in u7_list)

        fixed_dt = datetime(2026, 12, 8, 22, 0, 0, tzinfo=UTC)
        u7_at = Str.uuid7(time=fixed_dt)
        assert Str.is_uuid(str(u7_at), version=7) is True
        assert int.from_bytes(u7_at.bytes[:6], "big") == int(fixed_dt.timestamp() * 1000)
        naive_dt = fixed_dt.replace(tzinfo=None)
        with pytest.raises(ValueError, match="timezone-aware"):
            Str.uuid7(time=naive_dt)

        ulids = [Str.ulid() for _ in range(200)]
        assert ulids == sorted(ulids)
        assert len(set(ulids)) == 200
        assert all(Str.is_ulid(item) for item in ulids)

        ulid_at = Str.ulid(time=fixed_dt)
        assert Str.is_ulid(ulid_at) is True
        with pytest.raises(ValueError, match="timezone-aware"):
            Str.ulid(time=naive_dt)

    def test_intra_millisecond_monotonic_id_ordering_and_rollover(self) -> None:
        with str_ops_module._ID_LOCK:
            saved_state = (
                str_ops_module._LAST_ORDERED_MS,
                str_ops_module._LAST_ORDERED_SEQ,
                str_ops_module._LAST_UUID7_MS,
                str_ops_module._LAST_UUID7_SEQ,
                str_ops_module._LAST_ULID_MS,
                str_ops_module._LAST_ULID_RAND,
            )
            str_ops_module._LAST_ORDERED_MS = 0
            str_ops_module._LAST_ORDERED_SEQ = 0
            str_ops_module._LAST_UUID7_MS = 0
            str_ops_module._LAST_UUID7_SEQ = 0
            str_ops_module._LAST_ULID_MS = 0
            str_ops_module._LAST_ULID_RAND = 0

        try:
            frozen_ns = 1_800_000_000_123_000_000
            with patch.object(time, "time_ns", return_value=frozen_ns):
                same_ms_ordered = [str(Str.ordered_uuid()) for _ in range(300)]
                same_ms_uuid7 = [str(Str.uuid7()) for _ in range(4200)]
                same_ms_ulids = [Str.ulid() for _ in range(300)]

            assert same_ms_ordered == sorted(same_ms_ordered)
            assert len(set(same_ms_ordered)) == 300
            assert same_ms_uuid7 == sorted(same_ms_uuid7)
            assert len(set(same_ms_uuid7)) == 4200
            # Generating >4096 UUIDv7 in a single frozen ms overflows 12-bit counter smoothly (+1 ms)
            assert same_ms_uuid7[0][:13] != same_ms_uuid7[-1][:13]
            assert same_ms_ulids == sorted(same_ms_ulids)
            assert len(set(same_ms_ulids)) == 300
        finally:
            with str_ops_module._ID_LOCK:
                (
                    str_ops_module._LAST_ORDERED_MS,
                    str_ops_module._LAST_ORDERED_SEQ,
                    str_ops_module._LAST_UUID7_MS,
                    str_ops_module._LAST_UUID7_SEQ,
                    str_ops_module._LAST_ULID_MS,
                    str_ops_module._LAST_ULID_RAND,
                ) = saved_state

    def test_process_level_test_factories(self) -> None:
        try:
            Str.create_random_strings_using(lambda length: "x" * length)
            assert Str.random(5) == "xxxxx"
            Str.create_random_strings_normally()
            assert len(Str.random(5)) == 5

            fixed_uuid = uuid.UUID("eadbfeac-5258-45c2-bab7-ccb9b5ef74f9")
            Str.create_uuids_using(lambda: fixed_uuid)
            assert Str.uuid() == fixed_uuid
            assert Str.ordered_uuid() == fixed_uuid
            assert Str.uuid7() == fixed_uuid
            Str.create_uuids_normally()
            assert Str.uuid() != fixed_uuid

            fixed_ulid = "01HRDBNHHCKNW2AK4Z29SN82T9"
            Str.create_ulids_using(lambda: fixed_ulid)
            assert Str.ulid() == fixed_ulid
            Str.create_ulids_normally()
            assert Str.ulid() != fixed_ulid
        finally:
            Str.create_random_strings_normally()
            Str.create_uuids_normally()
            Str.create_ulids_normally()

    @pytest.mark.asyncio
    async def test_contextvar_isolated_fakes_under_concurrency(self) -> None:
        barrier = asyncio.Barrier(2)

        async def worker(
            tag: str,
            uid_hex: str,
            ulid_val: str,
        ) -> tuple[str, uuid.UUID, uuid.UUID, uuid.UUID, str]:
            fixed_u = uuid.UUID(uid_hex)
            with (
                Str.fake_random_strings(lambda n: (tag * n)[:n]),
                Str.fake_uuids(lambda: fixed_u),
                Str.fake_ulids(lambda: ulid_val),
            ):
                await barrier.wait()
                return Str.random(6), Str.uuid(), Str.ordered_uuid(), Str.uuid7(), Str.ulid()

        r1, r2 = await asyncio.gather(
            worker("a", "11111111-1111-7111-8111-111111111111", "01GD6R360BP37ZJ17NXB55YV40"),
            worker("b", "22222222-2222-7222-8222-222222222222", "01HRDBNHHCKNW2AK4Z29SN82T9"),
        )
        u1 = uuid.UUID("11111111-1111-7111-8111-111111111111")
        u2 = uuid.UUID("22222222-2222-7222-8222-222222222222")
        assert r1 == ("aaaaaa", u1, u1, u1, "01GD6R360BP37ZJ17NXB55YV40")
        assert r2 == ("bbbbbb", u2, u2, u2, "01HRDBNHHCKNW2AK4Z29SN82T9")

        # Nested overrides, exception unwinding, time_arg forwarding, and ContextVar > global precedence
        dt_seen: list[datetime | None] = []
        try:
            Str.create_random_strings_using(lambda n: "g" * n)
            assert Str.random(3) == "ggg"
            with Str.fake_random_strings(lambda n: "o" * n):
                assert Str.random(3) == "ooo"
                with Str.fake_random_strings(lambda n: "i" * n):
                    assert Str.random(3) == "iii"
                assert Str.random(3) == "ooo"
            assert Str.random(3) == "ggg"

            with (
                pytest.raises(RuntimeError, match="boom"),
                Str.fake_ulids(lambda: "01GD6R360BP37ZJ17NXB55YV40"),
            ):
                assert Str.ulid() == "01GD6R360BP37ZJ17NXB55YV40"
                raise RuntimeError("boom")
            assert Str.ulid() != "01GD6R360BP37ZJ17NXB55YV40"

            fixed_dt = datetime(2026, 12, 8, 22, 0, 0, tzinfo=UTC)

            def _capture_uid_dt(dt: datetime | None) -> uuid.UUID:
                dt_seen.append(dt)
                return u1

            def _capture_ulid_dt(dt: datetime | None) -> str:
                dt_seen.append(dt)
                return "01HRDBNHHCKNW2AK4Z29SN82T9"

            with (
                Str.fake_uuids(_capture_uid_dt),
                Str.fake_ulids(_capture_ulid_dt),
            ):
                assert Str.uuid7(time=fixed_dt) == u1
                assert Str.ulid(time=fixed_dt) == "01HRDBNHHCKNW2AK4Z29SN82T9"
            assert dt_seen == [fixed_dt, fixed_dt]
        finally:
            Str.create_random_strings_normally()
