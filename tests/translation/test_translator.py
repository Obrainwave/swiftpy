from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from swiftpy import (
    Application,
    ServiceProvider,
    TranslationError,
    Translator,
    __,
    atrans,
    atrans_choice,
    trans,
    trans_choice,
)
from swiftpy.console.cli import CLI
from swiftpy.core.container import bind_container


def test_translator_namespaced_vendor_override_json_fallback_and_placeholders(
    tmp_path: Path,
) -> None:
    app_lang = tmp_path / "lang"
    pkg_lang = tmp_path / "pkg" / "lang"
    (app_lang / "en").mkdir(parents=True)
    (pkg_lang / "en").mkdir(parents=True)
    (pkg_lang / "fr").mkdir(parents=True)

    (pkg_lang / "en" / "messages.json").write_text(
        '{"welcome": "Hello, :name!", "title": ":Title banner", "missing_fr": "English Fallback"}',
        encoding="utf-8",
    )
    (pkg_lang / "fr" / "messages.json").write_text(
        '{"welcome": "Bonjour, :name!"}',
        encoding="utf-8",
    )
    # Package flat JSON translations
    (pkg_lang / "fr.json").write_text(
        '{"I love programming.": "J\'aime programmer."}',
        encoding="utf-8",
    )
    # App global group
    (app_lang / "en" / "auth.json").write_text(
        '{"failed": "Invalid credentials for :email"}',
        encoding="utf-8",
    )

    class LangProvider(ServiceProvider):
        def boot(self) -> None:
            self.load_translations_from(pkg_lang, "courier")
            self.load_json_translations_from(pkg_lang)

    app = Application(
        config={"app": {"locale": "en", "fallback_locale": "en"}},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[LangProvider],
    )
    app.boot()

    with bind_container(app.container):
        assert trans("courier::messages.welcome", {"name": "Ada"}) == "Hello, Ada!"
        assert trans("courier::messages.title", {"title": "courier"}) == "Courier banner"
        assert (
            trans("auth.failed", {"email": "a@b.test"})
            == "Invalid credentials for a@b.test"
        )
        # Explicit locale + flat JSON + fallback to en
        assert trans("courier::messages.welcome", {"name": "Ada"}, "fr") == "Bonjour, Ada!"
        assert trans("I love programming.", locale="fr") == "J'aime programmer."
        assert trans("courier::messages.missing_fr", locale="fr") == "English Fallback"
        # Missing natural-language sentence returns original string
        assert trans("Hello, Mrs. Smith.") == "Hello, Mrs. Smith."

        # Vendor override in lang/vendor/courier/en/messages.json takes precedence
        override_dir = app.lang_path("vendor/courier/en")
        override_dir.mkdir(parents=True)
        (override_dir / "messages.json").write_text(
            '{"welcome": "Custom override for :NAME"}',
            encoding="utf-8",
        )
        assert trans("courier::messages.welcome", {"name": "Ada"}) == "Custom override for ADA"


@pytest.mark.asyncio
async def test_translator_concurrent_task_locale_isolation(tmp_path: Path) -> None:
    pkg_lang = tmp_path / "lang"
    (pkg_lang / "en").mkdir(parents=True)
    (pkg_lang / "fr").mkdir(parents=True)
    (pkg_lang / "de").mkdir(parents=True)
    (pkg_lang / "en" / "m.json").write_text('{"hi": "hello"}', encoding="utf-8")
    (pkg_lang / "fr" / "m.json").write_text('{"hi": "bonjour"}', encoding="utf-8")
    (pkg_lang / "de" / "m.json").write_text('{"hi": "hallo"}', encoding="utf-8")

    tr = Translator(base_path=tmp_path)
    tr.add_namespace("pkg", pkg_lang)
    await tr.apreload()

    async def worker(loc: str, expected: str) -> str:
        with tr.with_locale(loc):
            await asyncio.sleep(0.01)
            assert tr.locale() == loc
            return tr.get("pkg::m.hi")

    results = await asyncio.gather(
        *(
            [worker("fr", "bonjour"), worker("de", "hallo")]
            * 10
        )
    )
    assert results == ["bonjour", "hallo"] * 10
    assert tr.locale() == "en"


def test_translator_security_rejects_traversal_symlinks_and_bad_locales(
    tmp_path: Path,
) -> None:
    lang_dir = tmp_path / "lang"
    (lang_dir / "en").mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text('{"secret": "leaked"}', encoding="utf-8")
    (lang_dir / "en" / "escape.json").symlink_to(outside)

    tr = Translator(lang_dir=lang_dir)
    for bad_loc in ("", "../etc", "en\\fr", "en\x00"):
        with pytest.raises(TranslationError), tr.with_locale(bad_loc):
            pass

    for bad_key in ("../secret.key", "bad::ns::k", "123bad::m.k", "pkg::../m.k"):
        with pytest.raises(TranslationError):
            tr.get(bad_key)

    with pytest.raises(TranslationError, match="escapes"):
        tr.get("escape.secret")


def test_translator_multiple_namespaces_missing_keys_and_vendor_publishing(
    tmp_path: Path,
) -> None:
    pkg_a_lang = tmp_path / "_pkg_a" / "lang"
    pkg_b_lang = tmp_path / "_pkg_b" / "lang"
    (pkg_a_lang / "en").mkdir(parents=True)
    (pkg_a_lang / "fr").mkdir(parents=True)
    (pkg_b_lang / "en").mkdir(parents=True)
    (tmp_path / "lang" / "fr").mkdir(parents=True)

    (pkg_a_lang / "en" / "ui.json").write_text('{"btn": "Send A"}', encoding="utf-8")
    (pkg_b_lang / "en" / "ui.json").write_text('{"btn": "Send B"}', encoding="utf-8")
    (pkg_a_lang / "fr.json").write_text('{"Package Phrase": "Phrase Paquet"}', encoding="utf-8")
    # App JSON translation overrides flat package JSON translation for the same locale
    (tmp_path / "lang" / "fr.json").write_text(
        '{"Package Phrase": "Phrase App"}', encoding="utf-8"
    )

    class _LangPkgAProvider(ServiceProvider):
        def boot(self) -> None:
            self.load_translations_from(pkg_a_lang, "alpha")
            self.load_json_translations_from(pkg_a_lang)
            self.publishes(
                {pkg_a_lang: self.app.lang_path("vendor/alpha")},
                "alpha-lang",
            )

    class _LangPkgBProvider(ServiceProvider):
        def boot(self) -> None:
            self.load_translations_from(pkg_b_lang, "beta")

    app = Application(
        config={"app": {"locale": "en", "fallback_locale": "en"}},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[_LangPkgAProvider, _LangPkgBProvider],
    )
    app.boot()

    with bind_container(app.container):
        assert trans("alpha::ui.btn") == "Send A"
        assert trans("beta::ui.btn") == "Send B"
        # Missing namespaced key returns key string cleanly without crashing
        assert trans("alpha::ui.missing_key") == "alpha::ui.missing_key"
        assert trans("beta::unknown.section") == "beta::unknown.section"
        # App flat fr.json takes precedence over package flat fr.json
        assert trans("Package Phrase", locale="fr") == "Phrase App"

        # Publishing package language files via vendor:publish + editing published file updates trans()
        assert CLI().run_for_app(app, ["vendor:publish", "--tag", "alpha-lang"]) == 0
        published_ui = app.lang_path("vendor/alpha/en/ui.json")
        assert published_ui.is_file()
        assert json.loads(published_ui.read_text(encoding="utf-8"))["btn"] == "Send A"
        published_ui.write_text('{"btn": "Custom App Button"}', encoding="utf-8")
        app.container.resolve(Translator).clear_cache()
        assert trans("alpha::ui.btn") == "Custom App Button"


@pytest.mark.asyncio
async def test_translator_production_no_stat_caching_aget_and_startup_preload(
    tmp_path: Path,
) -> None:
    pkg_lang = tmp_path / "_pkg" / "lang"
    (pkg_lang / "en").mkdir(parents=True)
    (pkg_lang / "en" / "messages.json").write_text(
        '{"hello": "Hi :name"}', encoding="utf-8"
    )

    class _LangStartupProvider(ServiceProvider):
        def boot(self) -> None:
            self.load_translations_from(pkg_lang, "fast")

    app = Application(
        config={"app": {"debug": False, "locale": "en"}},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[_LangStartupProvider],
    )
    app.boot()
    await app.startup()
    try:
        with bind_container(app.container):
            # Warm negative lookup for non-existent vendor override once
            assert await atrans("fast::messages.hello", {"name": "Ada"}) == "Hi Ada"
            # Subsequent lookups in auto_reload=False mode must not call Path.stat() at all
            with patch.object(Path, "stat", side_effect=AssertionError("unexpected disk stat")):
                assert trans("fast::messages.hello", {"name": "Grace"}) == "Hi Grace"
                assert await atrans("fast::messages.hello", {"name": "Linus"}) == "Hi Linus"
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_translator_choice_trans_choice_and_underscore_alias(
    tmp_path: Path,
) -> None:
    lang_dir = tmp_path / "lang"
    (lang_dir / "en").mkdir(parents=True)
    (lang_dir / "fr").mkdir(parents=True)
    (lang_dir / "en" / "messages.json").write_text(
        json.dumps(
            {
                "welcome": "Welcome to our application",
                "apples": "There is one apple|There are many apples",
                "ranges": "{0} There are none|[1,19] There are some (:count)|[20,*] There are many (:count)",
                "open": "]0,1[ fraction|[1,*] :count whole",
            }
        ),
        encoding="utf-8",
    )
    (lang_dir / "fr" / "messages.json").write_text(
        json.dumps({"apples": "Il y a une pomme|Il y a plusieurs pommes"}),
        encoding="utf-8",
    )

    app = Application(
        config={"app": {"locale": "en", "fallback_locale": "en"}},
        auto_discover_providers=False,
        project_root=tmp_path,
    )
    app.boot()

    with bind_container(app.container):
        assert __("messages.welcome") == "Welcome to our application"
        assert __("messages.missing") == "messages.missing"
        assert __("Welcome to our application") == "Welcome to our application"

        assert trans_choice("messages.apples", 1) == "There is one apple"
        assert trans_choice("messages.apples", 5) == "There are many apples"
        assert trans_choice("messages.apples", 0) == "There are many apples"
        assert trans_choice("messages.apples", -2) == "There are many apples"
        assert trans_choice("messages.apples", 2, locale="fr") == "Il y a plusieurs pommes"

        assert trans_choice("messages.ranges", 0) == "There are none"
        assert trans_choice("messages.ranges", 5) == "There are some (5)"
        assert trans_choice("messages.ranges", 20) == "There are many (20)"
        assert trans_choice("messages.ranges", ["a", "b"]) == "There are some (2)"
        assert trans_choice("messages.ranges", {"a": 1, "b": 2}) == "There are some (2)"
        assert await atrans_choice("messages.apples", 2, locale="fr") == "Il y a plusieurs pommes"

        assert trans_choice("messages.open", 0.5) == "fraction"
        assert trans_choice("messages.open", 1) == "1 whole"

        assert trans_choice("messages.notifications", 3) == "messages.notifications"
        assert await atrans_choice("messages.ranges", 30) == "There are many (30)"

        with pytest.raises(TypeError, match="bool"):
            trans_choice("messages.apples", True)
