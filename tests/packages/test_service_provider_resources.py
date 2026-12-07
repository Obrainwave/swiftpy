from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from swiftpy import (
    Application,
    Config,
    Request,
    Response,
    Router,
    ServiceProvider,
    json_response,
)
from swiftpy.core.config import ConfigurationError
from swiftpy.testing import PackageTestCase, TestClient
from swiftpy.views import ViewEngine


def test_boot_only_service_provider_without_register_and_app_property(
    tmp_path: Path,
) -> None:
    observed: list[str] = []

    class BootOnlyProvider(ServiceProvider):
        def boot(self) -> None:
            observed.append(str(self.app.lang_path("vendor/demo")))

    app = Application(
        config={},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[BootOnlyProvider],
    )
    app.boot()
    assert observed == [str(tmp_path / "lang" / "vendor" / "demo")]


def test_merge_config_from_precedence_dotenv_cached_skip_and_closure_guard(
    tmp_path: Path,
) -> None:
    pkg_cfg = tmp_path / "pkg_courier.py"
    pkg_cfg.write_text(
        """from __future__ import annotations

from swiftpy.core.config import env

CONFIG = {
    "driver": env("COURIER_DRIVER", "smtp"),
    "retries": 3,
    "nested": {"a": 1, "b": 2},
}
""",
        encoding="utf-8",
    )

    app_cfg_dir = tmp_path / "app_proj" / "config"
    app_cfg_dir.mkdir(parents=True)
    (tmp_path / "app_proj" / ".env").write_text(
        "COURIER_DRIVER=postmark\n", encoding="utf-8"
    )
    (app_cfg_dir / "courier.py").write_text(
        """from __future__ import annotations

CONFIG = {
    "retries": 10,
    "nested": {"a": 99},
}
""",
        encoding="utf-8",
    )

    cfg = Config.load(app_cfg_dir)
    cfg.merge_from_file(pkg_cfg, "courier")
    # App config wins at top level (retries=10), package fills missing top-level key using .env!
    assert cfg.get("courier.driver") == "postmark"
    assert cfg.get("courier.retries") == 10
    # Shallow top-level merge matches documentation contract: nested dict isn't deep-merged unless deep=True
    assert cfg.get("courier.nested") == {"a": 99}

    # Deep merge mode preserves nested keys when requested
    cfg_deep = Config.load(app_cfg_dir)
    cfg_deep.merge_from_file(pkg_cfg, "courier", deep=True)
    assert cfg_deep.get("courier.nested") == {"a": 99, "b": 2}

    # Cached config skips merge_from_file completely
    cache_file = tmp_path / "app_proj" / "bootstrap" / "cache" / "config.json"
    cfg.dump_cache(cache_file)
    cached_cfg = Config.load(app_cfg_dir)
    assert cached_cfg.is_cached is True
    pkg_cfg.write_text('CONFIG = {"only_if_uncached": True}\n', encoding="utf-8")
    cached_cfg.merge_from_file(pkg_cfg, "courier")
    assert cached_cfg.get("courier.only_if_uncached") is None

    # Closures / callables fail cache serialization cleanly
    closure_cfg = Config({"courier": {"hook": lambda x: x}})
    with pytest.raises(ConfigurationError, match="callable/closure"):
        closure_cfg.dump_cache(tmp_path / "bad_cache.json")


@pytest.mark.asyncio
async def test_load_routes_from_file_callable_direct_router_and_relative_imports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Real Python package with relative import inside routes/web.py
    pkg_root = tmp_path / "src"
    pkg_dir = pkg_root / "rel_pkg"
    (pkg_dir / "routes").mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "controllers.py").write_text(
        """from __future__ import annotations

from swiftpy import Request, Response, json_response


async def status(request: Request) -> Response:
    return json_response({"from": "relative-controller"})
""",
        encoding="utf-8",
    )
    (pkg_dir / "routes" / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "routes" / "web.py").write_text(
        """from __future__ import annotations

from swiftpy import Router
from ..controllers import status

router = Router()
router.get("/pkg/status", status)
""",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(pkg_root))

    # 2. Callable register(app) route file
    fn_route_file = tmp_path / "callable_routes.py"
    fn_route_file.write_text(
        """from __future__ import annotations

from swiftpy import Application, Request, Response, json_response


def register(app: Application) -> None:
    @app.get("/pkg/callable")
    async def callable_ep(request: Request) -> Response:
        return json_response({"from": "callable"})
""",
        encoding="utf-8",
    )

    # 3. Direct Router object
    direct_router = Router()

    @direct_router.get("/direct")
    async def direct_ep(request: Request) -> Response:
        return json_response({"from": "direct"})

    class RoutePkgProvider(ServiceProvider):
        def boot(self) -> None:
            self.load_routes_from(pkg_dir / "routes" / "web.py")
            self.load_routes_from(fn_route_file)
            self.load_routes_from(direct_router, prefix="/mounted")

    try:
        app = Application(
            config={},
            auto_discover_providers=False,
            project_root=tmp_path,
            providers=[RoutePkgProvider],
        )
        app.boot()

        async with TestClient(app) as client:
            r1 = await client.get("/pkg/status")
            r1.assert_ok()
            assert r1.json() == {"from": "relative-controller"}

            r2 = await client.get("/pkg/callable")
            r2.assert_ok()
            assert r2.json() == {"from": "callable"}

            r3 = await client.get("/mounted/direct")
            r3.assert_ok()
            assert r3.json() == {"from": "direct"}
    finally:
        for mod_key in (
            "rel_pkg.routes.web",
            "rel_pkg.routes",
            "rel_pkg.controllers",
            "rel_pkg",
        ):
            sys.modules.pop(mod_key, None)


@pytest.mark.asyncio
async def test_load_views_from_vendor_override_priority(tmp_path: Path) -> None:
    pkg_views = tmp_path / "pkg_views"
    pkg_views.mkdir()
    (pkg_views / "dashboard.html").write_text("<p>PKG:{{ user }}</p>", encoding="utf-8")
    (pkg_views / "sidebar.html").write_text("<p>SIDEBAR</p>", encoding="utf-8")

    class ViewPkgProvider(ServiceProvider):
        def boot(self) -> None:
            self.load_views_from(pkg_views, "courier")

    app = Application(
        config={"app": {"debug": True}},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[ViewPkgProvider],
    )
    app.boot()

    engine = app.container.resolve(ViewEngine)
    assert await engine.render("courier::dashboard", {"user": "Ada"}) == "<p>PKG:Ada</p>"
    assert await engine.render("courier::sidebar") == "<p>SIDEBAR</p>"

    # Place custom override in views/vendor/courier/dashboard.html
    vendor_override = app.views_path("vendor/courier")
    vendor_override.mkdir(parents=True)
    (vendor_override / "dashboard.html").write_text(
        "<p>APP:{{ user }}</p>", encoding="utf-8"
    )
    assert await engine.render("courier::dashboard", {"user": "Ada"}) == "<p>APP:Ada</p>"
    # Non-overridden view still falls back to package views
    assert await engine.render("courier::sidebar") == "<p>SIDEBAR</p>"


class TestPackageTestCaseHarness(PackageTestCase):
    class _DemoPkgProvider(ServiceProvider):
        def register(self) -> None:
            self.container.instance(dict, {"ok": True})

        def boot(self) -> None:
            router = Router()

            @router.get("/courier/ping")
            async def ping(request: Request) -> Response:
                return json_response({"env": self.app.config.get("demo.flag")})

            self.load_routes_from(router)

    def get_package_providers(
        self, app: Application | None = None
    ) -> Sequence[type[ServiceProvider]]:
        return (self._DemoPkgProvider,)

    def define_environment(self, app: Application) -> None:
        app.config.set("demo.flag", "enabled")

    def define_routes(self, app: Application) -> None:
        @app.get("/test-hook")
        async def hook(request: Request) -> Response:
            return json_response({"hook": True})

    async def test_package_test_case_isolated_routes_and_env(self) -> None:
        async with self:
            res = await self.get("/courier/ping")
            res.assert_ok()
            assert res.json() == {"env": "enabled"}

            hook_res = await self.get("/test-hook")
            hook_res.assert_ok()
            assert hook_res.json() == {"hook": True}
