from __future__ import annotations

import argparse
from pathlib import Path
from typing import assert_type

from swiftpy import (
    AboutCommand,
    Application,
    Command,
    DiscoveredPackage,
    PackageRegistry,
    PackageTestCase,
    ServiceProvider,
    TranslationError,
    Translator,
    View,
    ViewComponent,
    ViewEngine,
    atrans,
    lang_path,
    public_path,
    resource_path,
    trans,
    view,
    views_path,
)
from swiftpy.core.config import Config
from swiftpy.core.packages import (
    discover_package_manifests,
    normalize_package_name,
    read_dont_discover,
)


class _SampleCmd(Command):
    name = "sample:run"

    def handle(self, args: argparse.Namespace) -> int:
        return 0


class _SampleComponent(ViewComponent):
    def render(self) -> View:
        return view("sample::box")


class _TypedPackageProvider(ServiceProvider):
    def register(self) -> None:
        self.merge_config_from("config/sample.py", "sample")

    def boot(self) -> None:
        _app = assert_type(self.app, Application)
        self.load_routes_from("routes/web.py")
        self.load_migrations_from(["database/migrations"])
        self.load_translations_from("lang", "sample")
        self.load_json_translations_from("lang")
        self.load_views_from("views", "sample")
        self.load_view_components_as("sample", [_SampleComponent])
        self.publishes({"config/sample.py": _app.config_path("sample.py")}, "sample-config")
        self.publishes_migrations(
            {"database/migrations": _app.database_path("migrations")},
            "sample-migrations",
        )
        if _app.running_in_console():
            self.commands([_SampleCmd])
            self.optimizes(optimize="sample:opt", clear="sample:clear")
            self.reloads(["sample:reload"])


class _TypedPkgTest(PackageTestCase):
    def get_package_providers(
        self, app: Application | None = None
    ) -> tuple[type[ServiceProvider], ...]:
        return (_TypedPackageProvider,)


def _verify_v049_packages_static_types(app: Application, cfg: Config) -> None:
    _p1 = assert_type(public_path("vendor/courier"), Path)
    _p2 = assert_type(resource_path("views"), Path)
    _p3 = assert_type(lang_path("vendor/courier"), Path)
    _p4 = assert_type(views_path("vendor/courier"), Path)

    _a1 = assert_type(app.public_path("a"), Path)
    _a2 = assert_type(app.resource_path("a"), Path)
    _a3 = assert_type(app.lang_path("a"), Path)
    _a4 = assert_type(app.views_path("a"), Path)
    _cons = assert_type(app.running_in_console(), bool)
    _cached = assert_type(app.routes_are_cached(), bool)
    _aliases = assert_type(app.aliases, dict[str, str])
    _pkgs = assert_type(app.discovered_packages, tuple[DiscoveredPackage, ...])
    _is_cached = assert_type(cfg.is_cached, bool)

    _tr = assert_type(Translator.get_instance(), Translator)
    _txt = assert_type(trans("courier::messages.welcome", {"name": "Ada"}), str)
    _has = assert_type(_tr.has("courier::messages.welcome"), bool)

    _eng = assert_type(ViewEngine(), ViewEngine)
    _eng.component("sample-alert", _SampleComponent)
    _eng.component_namespace("sample.views.components", "sample")

    _reg = assert_type(PackageRegistry.get_active(), PackageRegistry)
    _resolved_alias = app.resolve_alias("Demo", strict=False)
    _typed_alias = assert_type(app.resolve_alias("Demo", type, strict=False), type | None)
    _paths = assert_type(ServiceProvider.paths_to_publish(), dict[Path, Path])
    _provs = assert_type(ServiceProvider.publishable_providers(), list[str])
    _groups = assert_type(ServiceProvider.publishable_groups(), list[str])

    _norm = assert_type(normalize_package_name("Acme_Pkg"), str)
    _opt = assert_type(read_dont_discover(None, cfg), frozenset[str])
    _mf = assert_type(discover_package_manifests(dont_discover=_opt), list[DiscoveredPackage])

    async def _async_about_cb() -> dict[str, str]:
        return {"Version": "1.0.0"}

    AboutCommand.add("Pkg", {"Version": "1.0.0"})
    AboutCommand.add("AsyncPkg", _async_about_cb)
    _tc = _TypedPkgTest()
    _ = (
        _p1,
        _p2,
        _p3,
        _p4,
        _a1,
        _a2,
        _a3,
        _a4,
        _cons,
        _cached,
        _aliases,
        _resolved_alias,
        _typed_alias,
        atrans,
        _pkgs,
        _is_cached,
        _txt,
        _has,
        _reg,
        _paths,
        _provs,
        _groups,
        _norm,
        _mf,
        _tc,
        TranslationError,
    )


def test_v049_typing_runtime_smoke(tmp_path: Path) -> None:
    app = Application(
        config={},
        auto_discover_providers=False,
        project_root=tmp_path,
    )
    assert app.public_path("x") == tmp_path / "public" / "x"
    assert app.lang_path("en") == tmp_path / "lang" / "en"
    _ = _verify_v049_packages_static_types
