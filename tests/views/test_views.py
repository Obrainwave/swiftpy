from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest

from swiftpy import (
    Application,
    HtmlString,
    Str,
    View,
    ViewEngine,
    ViewError,
    ViewNotFoundError,
    helpers,
    view,
)
from swiftpy import views as views_pkg
from swiftpy.core.config import Config, ConfigurationError
from swiftpy.core.container import bind_container
from swiftpy.helpers import helper as helper_module
from swiftpy.http.middleware import RequestIdMiddleware, SecurityHeadersMiddleware
from swiftpy.testing.http_client import TestClient
from swiftpy.views import engine as view_engine_module


def test_view_exports_identity() -> None:
    for name in ("View", "ViewEngine", "ViewError", "ViewNotFoundError", "view"):
        assert getattr(views_pkg, name) is getattr(view_engine_module, name)
        assert getattr(helpers, name) is getattr(view_engine_module, name)
        assert getattr(helper_module, name) is getattr(view_engine_module, name)
    assert view is view_engine_module.view
    assert View is view_engine_module.View
    assert ViewEngine is view_engine_module.ViewEngine


@pytest.mark.asyncio
async def test_view_engine_dot_slash_namespace_and_fallback_escaping(
    tmp_path: Path,
) -> None:
    views_dir = tmp_path / "views"
    (views_dir / "auth").mkdir(parents=True)
    (views_dir / "auth" / "login.html").write_text(
        "<h1>{{ title }}</h1><p>{{ user.name }}:{{ missing.key }}</p>",
        encoding="utf-8",
    )

    pkg_dir = tmp_path / "admin_views"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "dashboard.html").write_text(
        "<div data-title=\"{{ title }}\">{{ body }}</div>",
        encoding="utf-8",
    )

    override_dir = tmp_path / "overrides"
    (override_dir / "auth").mkdir(parents=True)
    (override_dir / "auth" / "override.html").write_text("OVERRIDE", encoding="utf-8")

    engine = ViewEngine(views_dir)
    engine.add_path(override_dir, prepend=True)
    engine.add_namespace("admin", pkg_dir)

    assert await engine.exists("auth.login") is True
    assert await engine.exists("auth/login") is True
    assert await engine.exists("auth.login.html") is True
    assert await engine.exists("auth.override") is True
    assert await engine.exists("admin::dashboard") is True
    assert await engine.exists("admin::missing") is False
    assert await engine.exists("unknown::dashboard") is False

    # Force built-in fallback renderer regardless of whether jinja2 is installed
    with (
        patch.object(view_engine_module, "jinja2", None),
        patch.object(view_engine_module, "_jinja_sandbox_env_cls", None),
    ):
        rendered = await engine.render(
            "auth.login",
            {
                "title": "<script>alert(1)</script>",
                "user": SimpleNamespace(name="Ada's \"Account\""),
            },
        )
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
        assert "Ada&#x27;s &quot;Account&quot;:" in rendered

        admin_rendered = await engine.render(
            "admin::dashboard",
            {"title": 'x"y', "body": "ok"},
        )
        assert admin_rendered == '<div data-title="x&quot;y">ok</div>'

        (views_dir / "bad_attr.html").write_text("{{ user._secret }}", encoding="utf-8")
        with pytest.raises(ViewError, match="private or dunder"):
            await engine.render("bad_attr", {"user": SimpleNamespace(_secret="nope")})


@pytest.mark.asyncio
async def test_view_engine_jinja2_path_uses_sandboxed_environment(
    tmp_path: Path,
) -> None:
    views_dir = tmp_path / "views"
    (views_dir / "auth").mkdir(parents=True)
    (views_dir / "auth" / "login.html").write_text("<p>{{ name }}</p>", encoding="utf-8")
    admin_dir = tmp_path / "admin"
    admin_dir.mkdir()
    (admin_dir / "panel.html").write_text("<p>{{ name }}</p>", encoding="utf-8")

    fake_template = MagicMock()
    fake_template.render_async = AsyncMock(return_value="<p>JinjaAda</p>")
    fake_env = MagicMock()
    fake_env.get_template = MagicMock(return_value=fake_template)
    fake_sandbox_cls = MagicMock(return_value=fake_env)
    fake_jinja = MagicMock()

    with (
        patch.object(view_engine_module, "jinja2", fake_jinja),
        patch.object(view_engine_module, "_jinja_sandbox_env_cls", fake_sandbox_cls),
    ):
        engine = ViewEngine(views_dir, namespaces={"admin": admin_dir})
        out = await engine.render("auth.login", {"name": "Ada"})
        assert out == "<p>JinjaAda</p>"
        fake_sandbox_cls.assert_called_once()
        fake_env.get_template.assert_called_with("auth/login.html")

        ns_out = await engine.render("admin::panel", {"name": "Ada"})
        assert ns_out == "<p>JinjaAda</p>"
        fake_env.get_template.assert_called_with("admin::panel.html")


@pytest.mark.asyncio
async def test_view_security_traversal_symlink_escape_and_validation(
    tmp_path: Path,
) -> None:
    views_dir = tmp_path / "views"
    views_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_file = outside / "secret.html"
    secret_file.write_text("TOP SECRET", encoding="utf-8")
    (views_dir / "escape.html").symlink_to(secret_file)

    engine = ViewEngine(views_dir)

    for bad_name in (
        "",
        "   ",
        "../secret",
        "auth/../../secret",
        "%2e%2e/secret",
        "auth..login",
        ".hidden",
        "auth.",
        "/auth/login",
        "auth\\login",
        "auth\x00login",
        "a::b::c",
        "123bad::login",
    ):
        with pytest.raises(ViewError):
            view(bad_name)
        with pytest.raises(ViewError):
            await engine.render(bad_name)

    with pytest.raises(TypeError):
        bad_non_str: Any = 123
        view(bad_non_str)

    with pytest.raises(ViewError, match="traverses outside"):
        await engine.render("escape")

    with pytest.raises(ViewNotFoundError):
        await engine.render("missing.template")

    with pytest.raises(ViewNotFoundError):
        await engine.render("admin::missing")

    with pytest.raises(ConfigurationError):
        ViewEngine(paths=[])


@pytest.mark.asyncio
async def test_view_fluent_builder_and_http_application_integration(
    tmp_path: Path,
) -> None:
    proj_root = tmp_path / "app_proj"
    views_dir = proj_root / "resources" / "views" / "auth"
    views_dir.mkdir(parents=True)
    (views_dir / "login.html").write_text(
        "<html><title>{{ title }}</title><body>{{ heading }}</body></html>",
        encoding="utf-8",
    )

    application = Application(
        auto_discover_providers=False,
        project_root=proj_root,
        config={"views": {"path": "resources/views"}},
    )
    application.middleware([SecurityHeadersMiddleware, RequestIdMiddleware])

    caller_data = {"title": "Initial"}

    @application.get("/login")
    async def login_page() -> View:
        v = view("auth.login", caller_data)
        v.with_data("title", "Sign In").with_data({"heading": "Welcome"}, ignored="x")
        return v

    @application.get("/created")
    async def created_page() -> View:
        return (
            view("auth.login")
            .with_data(title="Created", heading="Done")
            .with_status(201)
            .with_headers({"X-View-Header": "ok"})
        )

    @application.get("/missing")
    async def missing_page() -> View:
        return view("auth.does_not_exist")

    assert caller_data == {"title": "Initial"}

    client = TestClient(application)
    res = await client.get("/login")
    res.assert_ok()
    res.assert_header("content-type", "text/html; charset=utf-8")
    res.assert_header("X-Request-ID")
    assert res.text == "<html><title>Sign In</title><body>Welcome</body></html>"

    res_created = await client.get("/created")
    res_created.assert_status(201)
    res_created.assert_header("X-View-Header", "ok")
    assert "<body>Done</body>" in res_created.text

    res_missing = await client.get("/missing")
    res_missing.assert_server_error()

    # Custom Engine and direct to_response() work standalone
    custom_engine = ViewEngine(views_dir.parent)
    standalone_resp = await view(
        "auth.login",
        {"title": "Direct", "heading": "Hi"},
        engine=custom_engine,
    ).to_response(status_code=202, headers={"Content-Type": "text/html; charset=utf-8"})
    assert standalone_resp.status_code == 202
    assert standalone_resp.content == b"<html><title>Direct</title><body>Hi</body></html>"

    # Container resolves ViewEngine singleton bound to project_root
    with bind_container(application.container):
        resolved_engine = application.container.resolve(ViewEngine)
        assert isinstance(resolved_engine, ViewEngine)
        assert await resolved_engine.exists("auth.login") is True


def test_view_no_circular_imports() -> None:
    for snippet in (
        "import swiftpy.views; import swiftpy.core.application; import swiftpy.mail",
        "import swiftpy.core.application; import swiftpy.views; import swiftpy.helpers.helper",
        "from swiftpy import view, View, ViewEngine, MailMessage; assert view('ok').name == 'ok'",
    ):
        res = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=os.getcwd(),
            check=True,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0


class _BrokenStrValue:
    def __str__(self) -> str:
        raise RuntimeError("unprintable context value")


class _ExplodingAttrUser:
    @property
    def profile(self) -> str:
        raise ValueError("exploding property")


@pytest.mark.asyncio
async def test_view_fallback_falsey_idempotent_multi_app_and_prod_errors(
    tmp_path: Path,
) -> None:
    app_one_views = tmp_path / "app_one" / "views"
    app_two_views = tmp_path / "app_two" / "custom_views"
    app_one_views.mkdir(parents=True)
    app_two_views.mkdir(parents=True)

    (app_one_views / "home.html").write_text(
        "<div data-q=\"{{ q }}\" data-s='{{ s }}'>app=1|count={{ count }}|flag={{ flag }}|empty={{ empty }}|none={{ none }}|nested={{ nested.inner }}</div>",
        encoding="utf-8",
    )
    (app_two_views / "home.html").write_text("<div>app=2|{{ msg }}</div>", encoding="utf-8")
    (app_one_views / "broken.html").write_text("{{ obj }}", encoding="utf-8")
    (app_one_views / "prop_err.html").write_text("{{ user.profile }}", encoding="utf-8")

    # 1. Fallback escaping, falsey/None handling, repeated with_data() identity & idempotent renders
    engine = ViewEngine(app_one_views)
    v = view("home", {"count": 1, "q": "a", "s": "b"}, engine=engine)
    same = v.with_data("count", 0).with_data(
        {"flag": False, "empty": "", "none": None},
        nested={"inner": "<script>1</script>"},
        q='x"y',
        s="o'reilly",
    )
    assert same is v

    with (
        patch.object(view_engine_module, "jinja2", None),
        patch.object(view_engine_module, "_jinja_sandbox_env_cls", None),
    ):
        first_html = await v.render()
        second_html = await v.render()
        assert first_html == second_html
        assert (
            first_html
            == '<div data-q="x&quot;y" data-s=\'o&#x27;reilly\'>app=1|count=0|flag=False|empty=|none=|nested=&lt;script&gt;1&lt;/script&gt;</div>'
        )
        r1 = await v.with_headers({"X-One": "1"}).to_response()
        r2 = await v.to_response(headers={"X-Two": "2"})
        assert "X-Two" not in v.headers
        assert r1.headers["X-One"] == "1"
        assert r2.headers["X-Two"] == "2"

        # Context value errors convert cleanly into ViewError
        with pytest.raises(ViewError, match="Failed to render"):
            await engine.render("broken", {"obj": _BrokenStrValue()})
        with pytest.raises(ViewError, match="Failed to render"):
            await engine.render("prop_err", {"user": _ExplodingAttrUser()})

    # 2. Production mode hides filesystem paths & missing template details from HTTP response
    prod_app = Application(
        auto_discover_providers=False,
        project_root=tmp_path / "app_one",
        config={"app": {"env": "production", "debug": False}},
    )

    @prod_app.get("/missing-secret")
    async def _missing_secret() -> View:
        return view("secret.internal_only")

    prod_client = TestClient(prod_app)
    prod_res = await prod_client.get("/missing-secret")
    prod_res.assert_server_error()
    assert str(tmp_path) not in prod_res.text
    assert "internal_only" not in prod_res.text

    # 3. Multiple Application instances running concurrently maintain isolated ViewEngines
    app_one = Application(
        auto_discover_providers=False,
        project_root=tmp_path / "app_one",
        config={"views": {"path": "views"}},
    )
    app_two = Application(
        auto_discover_providers=False,
        project_root=tmp_path / "app_two",
        config={"views": {"path": "custom_views"}},
    )

    @app_one.get("/who")
    async def _who_one() -> View:
        return view(
            "home",
            {
                "count": 7,
                "flag": True,
                "empty": "",
                "none": None,
                "q": "",
                "s": "",
                "nested": {"inner": "ok"},
            },
        )

    @app_two.get("/who")
    async def _who_two() -> View:
        return view("home", {"msg": "isolated"})

    c1 = TestClient(app_one)
    c2 = TestClient(app_two)
    res_list = await asyncio.gather(
        *(c1.get("/who") for _ in range(5)),
        *(c2.get("/who") for _ in range(5)),
    )
    for idx, res in enumerate(res_list):
        res.assert_ok()
        if idx < 5:
            assert "app=1|count=7" in res.text
            assert "app=2" not in res.text
        else:
            assert res.text == "<div>app=2|isolated</div>"


@pytest.mark.asyncio
async def test_view_real_jinja2_inheritance_includes_namespaces_errors_and_sandbox(
    tmp_path: Path,
) -> None:
    jinja2 = pytest.importorskip("jinja2")
    markupsafe = pytest.importorskip("markupsafe")
    _ = jinja2

    views_dir = tmp_path / "views"
    (views_dir / "layouts").mkdir(parents=True)
    (views_dir / "partials").mkdir(parents=True)
    admin_dir = tmp_path / "admin"
    (admin_dir / "partials").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.html").write_text("SECRET_OUTSIDE", encoding="utf-8")

    (views_dir / "layouts" / "base.html").write_text(
        "<main>{% block content %}{% endblock %}</main>", encoding="utf-8"
    )
    (views_dir / "partials" / "nav.html").write_text(
        "<nav data-user=\"{{ user }}\" data-role='{{ role }}'>{{ raw_trusted }}</nav>",
        encoding="utf-8",
    )
    (admin_dir / "partials" / "badge.html").write_text(
        "<span>{{ badge }}</span>", encoding="utf-8"
    )
    (views_dir / "page.html").write_text(
        '{% extends "layouts/base.html" %}'
        "{% block content %}"
        '{% include "partials/nav.html" %}'
        '{% include "admin::partials/badge.html" %}'
        "<em>{{ missing_var }}</em>"
        "{% endblock %}",
        encoding="utf-8",
    )
    (admin_dir / "panel.html").write_text("ADMIN:{{ title }}", encoding="utf-8")
    (views_dir / "syntax_bad.html").write_text("{{ unclosed", encoding="utf-8")
    (views_dir / "include_missing.html").write_text(
        '{% include "partials/nope.html" %}', encoding="utf-8"
    )
    (views_dir / "runtime_err.html").write_text("{{ 1 / 0 }}", encoding="utf-8")
    (views_dir / "nested_undef.html").write_text("{{ nested.inner }}", encoding="utf-8")
    (views_dir / "sandbox_priv.html").write_text(
        "{{ obj._secret }}|{{ obj.__class__ }}", encoding="utf-8"
    )
    (views_dir / "escape_inc.html").symlink_to(outside / "secret.html")
    (views_dir / "via_symlink_inc.html").write_text(
        '{% include "escape_inc.html" %}', encoding="utf-8"
    )

    engine = ViewEngine(views_dir, namespaces={"admin": admin_dir})

    rendered = await engine.render(
        "page",
        {
            "user": 'Ada"x',
            "role": "a'b",
            "badge": "<b>ok</b>",
            "raw_trusted": markupsafe.Markup("<strong>Trusted</strong>"),
        },
    )
    assert rendered == (
        '<main><nav data-user="Ada&#34;x" data-role=\'a&#39;b\'>'
        "<strong>Trusted</strong></nav><span>&lt;b&gt;ok&lt;/b&gt;</span><em></em></main>"
    )
    assert await engine.render("admin::panel", {"title": "<ok>"}) == "ADMIN:&lt;ok&gt;"

    # Sandbox never leaks private/dunder attributes
    sandbox_out = await engine.render("sandbox_priv", {"obj": SimpleNamespace(_secret="TOP")})
    assert "TOP" not in sandbox_out
    assert "SimpleNamespace" not in sandbox_out

    # Jinja2 errors convert cleanly to ViewError / ViewNotFoundError
    with pytest.raises(ViewError, match="Failed to render"):
        await engine.render("syntax_bad")
    with pytest.raises(ViewNotFoundError, match="not found"):
        await engine.render("include_missing")
    with pytest.raises(ViewError, match="Failed to render"):
        await engine.render("runtime_err")
    with pytest.raises(ViewError, match="Failed to render"):
        await engine.render("nested_undef")
    with pytest.raises(ViewError, match="traverses outside"):
        await engine.render("via_symlink_inc")

    # S2 in real Jinja2: finalize refuses callables, default object reprs, and containers holding them
    class _PlainSvc:
        def secret_fn(self) -> str:
            return "tok"

    (views_dir / "leak_fn.html").write_text("{{ svc.secret_fn }}", encoding="utf-8")
    (views_dir / "leak_obj.html").write_text("{{ svc }}", encoding="utf-8")
    (views_dir / "leak_list.html").write_text("{{ items }}", encoding="utf-8")
    (views_dir / "leak_dict.html").write_text("{{ meta }}", encoding="utf-8")
    (views_dir / "none_val.html").write_text("[{{ val }}]", encoding="utf-8")
    with pytest.raises(ViewError, match="Refusing to render"):
        await engine.render("leak_fn", {"svc": _PlainSvc()})
    with pytest.raises(ViewError, match="Refusing to render"):
        await engine.render("leak_obj", {"svc": _PlainSvc()})
    with pytest.raises(ViewError, match="Refusing to render"):
        await engine.render("leak_list", {"items": [_PlainSvc()]})
    with pytest.raises(ViewError, match="Refusing to render"):
        await engine.render("leak_dict", {"meta": {"fn": _PlainSvc().secret_fn}})
    # C1 parity: explicit None renders as "" in both Jinja2 and fallback
    assert await engine.render("none_val", {"val": None}) == "[]"

    # P1/P2 in real Jinja2: production config disables auto_reload, preloads extends/includes off-loop,
    # and caches templates (1 -> 0 thread hops, 0 event-loop disk reads)
    prod_engine = ViewEngine(
        views_dir,
        config=Config({"app": {"debug": False}}),
        namespaces={"admin": admin_dir},
    )
    assert prod_engine._auto_reload is False
    main_tid = threading.get_ident()
    event_loop_reads: list[str] = []
    orig_get_source = jinja2.FileSystemLoader.get_source

    def _tracking_get_source(self_loader: Any, env_arg: Any, tpl: str) -> Any:
        if threading.get_ident() == main_tid:
            event_loop_reads.append(tpl)
        return orig_get_source(self_loader, env_arg, tpl)

    with patch.object(jinja2.FileSystemLoader, "get_source", _tracking_get_source):
        out_page = await prod_engine.render(
            "page",
            {
                "user": "Ada",
                "role": "admin",
                "badge": "v1",
                "raw_trusted": markupsafe.Markup("<b>ok</b>"),
            },
        )
        assert "<b>ok</b>" in out_page
        assert event_loop_reads == []

    thread_calls = 0
    orig_to_thread = asyncio.to_thread

    async def _counting_to_thread(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        nonlocal thread_calls
        thread_calls += 1
        return await orig_to_thread(fn, *args, **kwargs)

    with patch.object(asyncio, "to_thread", _counting_to_thread):
        assert await prod_engine.render("admin::panel", {"title": "First"}) == "ADMIN:First"
        assert thread_calls == 1
        assert await prod_engine.render("admin::panel", {"title": "Second"}) == "ADMIN:Second"
        assert thread_calls == 1


@pytest.mark.asyncio
async def test_view_fallback_fail_closed_single_eval_scalars_and_thread_caching(
    tmp_path: Path,
) -> None:
    views_dir = tmp_path / "views"
    views_dir.mkdir()
    (views_dir / "gated.html").write_text(
        "{% if admin %}SECRET-PANEL{% endif %}{{ a }}", encoding="utf-8"
    )
    (views_dir / "comment.html").write_text("{# hidden #}{{ a }}", encoding="utf-8")
    (views_dir / "inc.html").write_text('{% include "other.html" %}', encoding="utf-8")
    (views_dir / "expr.html").write_text("{{ a | upper }}", encoding="utf-8")
    (views_dir / "unclosed.html").write_text("{{ a", encoding="utf-8")
    (views_dir / "bad_dots.html").write_text("{{ a..b }}", encoding="utf-8")
    (views_dir / "lead_dot.html").write_text("{{ .a }}", encoding="utf-8")
    (views_dir / "trail_dot.html").write_text("{{ a. }}", encoding="utf-8")
    (views_dir / "prop.html").write_text("{{ user.name }}", encoding="utf-8")
    (views_dir / "scalars.html").write_text(
        "{{ s }}|{{ n }}|{{ f }}|{{ b }}|{{ dec }}|{{ d }}|{{ dt }}|{{ tm }}|{{ uid }}",
        encoding="utf-8",
    )
    (views_dir / "leak_fn.html").write_text("{{ svc.method }}", encoding="utf-8")
    (views_dir / "leak_obj.html").write_text("{{ svc }}", encoding="utf-8")

    class _CountingUser:
        def __init__(self) -> None:
            self.calls = 0

        @property
        def name(self) -> str:
            self.calls += 1
            return "Ada"

    class _Service:
        def method(self) -> str:
            return "tok"

    with (
        patch.object(view_engine_module, "jinja2", None),
        patch.object(view_engine_module, "_jinja_sandbox_env_cls", None),
    ):
        # Development (auto_reload=True): 1 thread hop for resolve + read combined
        dev_engine = ViewEngine(views_dir, config=Config({"app": {"debug": True}}))
        assert dev_engine._auto_reload is True

        for tpl_name in (
            "gated",
            "comment",
            "inc",
            "expr",
            "unclosed",
            "bad_dots",
            "lead_dot",
            "trail_dot",
        ):
            with pytest.raises(ViewError):
                await dev_engine.render(tpl_name, {"admin": False, "a": "ok"})

        with pytest.raises(ViewError, match="not a renderable scalar"):
            await dev_engine.render("leak_fn", {"svc": _Service()})
        with pytest.raises(ViewError, match="not a renderable scalar"):
            await dev_engine.render("leak_obj", {"svc": _Service()})

        counting_user = _CountingUser()
        assert await dev_engine.render("prop", {"user": counting_user}) == "Ada"
        assert counting_user.calls == 1

        sample_uid = UUID("12345678-1234-5678-1234-567812345678")
        assert await dev_engine.render(
            "scalars",
            {
                "s": "hi",
                "n": 7,
                "f": 1.5,
                "b": True,
                "dec": Decimal("2.50"),
                "d": date(2026, 12, 5),
                "dt": datetime(2026, 12, 5, 12, 0, tzinfo=UTC),
                "tm": time(12, 30),
                "uid": sample_uid,
            },
        ) == "hi|7|1.5|True|2.50|2026-12-05|2026-12-05 12:00:00+00:00|12:30:00|12345678-1234-5678-1234-567812345678"

        # String "false" disables auto_reload and caches template across renders (1 -> 0 thread hops)
        prod_engine = ViewEngine(views_dir, config=Config({"app": {"debug": "false"}}))
        assert prod_engine._auto_reload is False
        thread_calls = 0
        orig_to_thread = asyncio.to_thread

        async def _counting_to_thread(fn: Any, /, *args: Any, **kwargs: Any) -> Any:
            nonlocal thread_calls
            thread_calls += 1
            return await orig_to_thread(fn, *args, **kwargs)

        with patch.object(asyncio, "to_thread", _counting_to_thread):
            assert await prod_engine.render("prop", {"user": _CountingUser()}) == "Ada"
            assert thread_calls == 1
            assert await prod_engine.render("prop", {"user": _CountingUser()}) == "Ada"
            assert thread_calls == 1
            other_dir = tmp_path / "other"
            other_dir.mkdir()
            (other_dir / "extra.html").write_text("EXTRA:{{ x }}", encoding="utf-8")
            prod_engine.add_path(other_dir)
            assert await prod_engine.render("extra", {"x": "ok"}) == "EXTRA:ok"
            assert thread_calls == 2

    # F5: Application(debug=False) forwards auto_reload=False to container ViewEngine
    app_prod = Application(auto_discover_providers=False, project_root=tmp_path, debug=False)
    app_dev = Application(auto_discover_providers=False, project_root=tmp_path, debug=True)
    assert app_prod.container.resolve(ViewEngine)._auto_reload is False
    assert app_dev.container.resolve(ViewEngine)._auto_reload is True

    bad_reload: Any = "false"
    with pytest.raises(TypeError, match="auto_reload"):
        ViewEngine(views_dir, auto_reload=bad_reload)


@pytest.mark.asyncio
async def test_view_engine_renders_html_string_unescaped(tmp_path: Path) -> None:
    views_dir = tmp_path / "views"
    views_dir.mkdir(parents=True)
    (views_dir / "rich.html").write_text("<div>{{ body }}</div>", encoding="utf-8")

    engine = ViewEngine(views_dir)
    safe_body = Str.of("<strong>Safe</strong>").to_html_string()
    assert isinstance(safe_body, HtmlString)

    # Plain str remains escaped; HtmlString renders unescaped in built-in fallback
    with (
        patch.object(view_engine_module, "jinja2", None),
        patch.object(view_engine_module, "_jinja_sandbox_env_cls", None),
    ):
        assert await engine.render("rich", {"body": "<b>Escaped</b>"}) == "<div>&lt;b&gt;Escaped&lt;/b&gt;</div>"
        assert await engine.render("rich", {"body": safe_body}) == "<div><strong>Safe</strong></div>"

    # Also verify real Jinja2 SandboxedEnvironment if installed
    if view_engine_module._REAL_JINJA2 is not None:
        jinja_engine = ViewEngine(views_dir)
        assert await jinja_engine.render("rich", {"body": "<b>Escaped</b>"}) == "<div>&lt;b&gt;Escaped&lt;/b&gt;</div>"
        assert await jinja_engine.render("rich", {"body": safe_body}) == "<div><strong>Safe</strong></div>"
