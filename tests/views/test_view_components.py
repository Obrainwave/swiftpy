from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from swiftpy import (
    Application,
    ServiceProvider,
    View,
    ViewComponent,
    ViewEngine,
    ViewError,
    ViewNotFoundError,
    view,
)
from swiftpy.views import engine as view_engine_module
from swiftpy.views.components import resolve_component_from_namespace


class _AlertComponent(ViewComponent):
    alias = "alert"

    def __init__(self, type: str = "info", message: str = "", slot: str = "") -> None:
        self.type = type
        self.message = message
        self.slot = slot

    def render(self) -> View:
        return view("courier::components.alert_tpl")


class _InlineHtmlComponent(ViewComponent):
    def __init__(self, label: str) -> None:
        self.label = label

    def render(self) -> str:
        return f"<button>{self.label}</button>"


class _AsyncComponent(ViewComponent):
    async def render(self) -> str:
        return "<span>async-component</span>"


@pytest.mark.asyncio
async def test_class_based_autoload_and_anonymous_view_components(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pkg_views = tmp_path / "pkg_views"
    (pkg_views / "components").mkdir(parents=True)
    (pkg_views / "components" / "alert_tpl.html").write_text(
        '<div class="alert-{{ type }}">{{ message }}|{{ slot }}</div>',
        encoding="utf-8",
    )
    (pkg_views / "components" / "badge.html").write_text(
        '<span class="badge">{{ label }}</span>',
        encoding="utf-8",
    )

    # Autoloadable namespace module: fake_nightshade_pkg.views.components.color_picker.ColorPicker
    ns_pkg = ModuleType("fake_nightshade_pkg")
    ns_views = ModuleType("fake_nightshade_pkg.views")
    ns_comps = ModuleType("fake_nightshade_pkg.views.components")
    ns_picker = ModuleType("fake_nightshade_pkg.views.components.color_picker")

    class ColorPicker(ViewComponent):
        def __init__(self, hex_code: str = "#000000") -> None:
            self.hex_code = hex_code

        def render(self) -> str:
            return f'<input type="color" value="{self.hex_code}" />'

    ColorPicker.__module__ = "fake_nightshade_pkg.views.components.color_picker"
    ns_picker.ColorPicker = ColorPicker  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fake_nightshade_pkg", ns_pkg)
    monkeypatch.setitem(sys.modules, "fake_nightshade_pkg.views", ns_views)
    monkeypatch.setitem(sys.modules, "fake_nightshade_pkg.views.components", ns_comps)
    monkeypatch.setitem(
        sys.modules, "fake_nightshade_pkg.views.components.color_picker", ns_picker
    )

    class ComponentPkgProvider(ServiceProvider):
        def boot(self) -> None:
            self.load_views_from(pkg_views, "courier")
            self.load_view_components_as("package", [_AlertComponent])
            engine = self.app.container.resolve(ViewEngine)
            engine.component("inline-btn", _InlineHtmlComponent)
            engine.component("async-badge", _AsyncComponent)
            engine.component_namespace("fake_nightshade_pkg.views.components", "nightshade")

    app = Application(
        config={"app": {"debug": True}},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[ComponentPkgProvider],
    )
    app.boot()
    engine = app.container.resolve(ViewEngine)

    # 1. Class-based component returning View (with automatic XSS escaping in ViewEngine!)
    with (
        patch.object(view_engine_module, "jinja2", None),
        patch.object(view_engine_module, "_jinja_sandbox_env_cls", None),
    ):
        html_alert = await engine.render_component(
            "package-alert",
            {"type": "warning", "message": "<script>bad</script>"},
            slot="Body",
        )
        assert (
            html_alert
            == '<div class="alert-warning">&lt;script&gt;bad&lt;/script&gt;|Body</div>'
        )

        # 2. Inline string & async ViewComponents
        assert (
            await engine.render_component("inline-btn", label="Save")
            == "<button>Save</button>"
        )
        assert await engine.render_component("async-badge") == "<span>async-component</span>"

        # 3. Autoloaded namespace component (<nightshade::color-picker>)
        picker_html = await engine.render_component(
            "nightshade::color-picker", hex_code="#ff0000"
        )
        assert picker_html == '<input type="color" value="#ff0000" />'

        # 4. Anonymous component (courier::badge -> courier::components.badge) + vendor override
        assert (
            await engine.render_component("courier::badge", label="Beta")
            == '<span class="badge">Beta</span>'
        )
        override_dir = app.views_path("vendor/courier/components")
        override_dir.mkdir(parents=True)
        (override_dir / "badge.html").write_text(
            '<strong class="custom">{{ label }}</strong>',
            encoding="utf-8",
        )
        assert (
            await engine.render_component("courier::badge", label="Beta")
            == '<strong class="custom">Beta</strong>'
        )


@pytest.mark.asyncio
async def test_view_component_security_validation_and_jinja_global(
    tmp_path: Path,
) -> None:
    views_dir = tmp_path / "views"
    views_dir.mkdir()
    engine = ViewEngine(views_dir)

    with pytest.raises(ViewError, match="private"):
        await engine.render_component("package-alert", {"_secret": "x"})

    with pytest.raises(ViewError):
        engine.component_namespace("bad..prefix", "demo")

    with pytest.raises(ViewError):
        engine.component_namespace("demo._private", "demo")

    with pytest.raises(ViewNotFoundError):
        await engine.render_component("missing::component")

    # Verify Jinja2 sandboxed environment registers `component` async helper global
    fake_template = MagicMock()
    fake_template.render_async = AsyncMock(return_value="<div>ok</div>")
    captured_globals: dict[str, Any] = {}

    class _FakeEnv:
        def __init__(self, **_kwargs: Any) -> None:
            self.globals = captured_globals

        def get_template(self, _name: str) -> Any:
            return fake_template

    with (
        patch.object(view_engine_module, "jinja2", MagicMock()),
        patch.object(view_engine_module, "_jinja_sandbox_env_cls", _FakeEnv),
    ):
        jinja_engine = ViewEngine(views_dir)
        (views_dir / "home.html").write_text("{{ component('btn', label='Hi') }}", encoding="utf-8")
        jinja_engine.component("btn", _InlineHtmlComponent)
        await jinja_engine.render("home")
        assert "component" in captured_globals
        rendered_comp = await captured_globals["component"]("btn", label="Hi")
        assert str(rendered_comp) == "<button>Hi</button>"

    if view_engine_module._REAL_JINJA2 is not None:
        real_engine = ViewEngine(views_dir)
        real_engine.component("btn", _InlineHtmlComponent)
        real_html = await real_engine.render("home")
        assert real_html == "<button>Hi</button>"


@pytest.mark.asyncio
async def test_view_component_caches_negative_autoload_misses_in_production_mode(
    tmp_path: Path,
) -> None:
    pkg_views = tmp_path / "pkg_views"
    (pkg_views / "components").mkdir(parents=True)
    (pkg_views / "components" / "pill.html").write_text("<span>{{ label }}</span>", encoding="utf-8")

    engine = ViewEngine(tmp_path / "views", auto_reload=False)
    engine.add_namespace("ui", pkg_views)
    engine.component_namespace("nonexistent.ui.components", "ui")

    with (
        patch.object(view_engine_module, "jinja2", None),
        patch.object(view_engine_module, "_jinja_sandbox_env_cls", None),
        patch.object(
            view_engine_module,
            "resolve_component_from_namespace",
            wraps=resolve_component_from_namespace,
        ) as spy_resolve,
    ):
        assert await engine.render_component("ui::pill", label="One") == "<span>One</span>"
        assert await engine.render_component("ui::pill", label="Two") == "<span>Two</span>"
        assert spy_resolve.call_count == 1
