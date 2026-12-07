from __future__ import annotations

import sys
from importlib.metadata import EntryPoint
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest

from swiftpy import (
    Application,
    Config,
    DiscoveredPackage,
    PackageRegistry,
    ServiceProvider,
)
from swiftpy.core.config import ConfigurationError
from swiftpy.core.packages import (
    ALIAS_ENTRY_POINT_GROUP,
    PROVIDER_ENTRY_POINT_GROUP,
    clear_manifest_cache,
    discover_package_manifests,
    dump_manifest_cache,
    load_provider_class,
    normalize_package_name,
    read_dont_discover,
)


class _FakeDist:
    def __init__(self, name: str, version: str) -> None:
        self.name = name
        self.version = version


class _FakeEntryPoint:
    def __init__(
        self,
        *,
        name: str,
        value: str,
        group: str,
        dist_name: str,
        dist_version: str = "1.0.0",
    ) -> None:
        self.name = name
        self.value = value
        self.group = group
        self.dist = _FakeDist(dist_name, dist_version)


def test_pep503_name_normalization_and_dont_discover_parsing(tmp_path: Path) -> None:
    assert normalize_package_name("Acme_Debug.Bar") == "acme-debug-bar"
    assert normalize_package_name("swiftpy-courier") == "swiftpy-courier"

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n\n[tool.swiftpy]\ndont-discover = ["Acme_Pkg", "other.lib"]\n',
        encoding="utf-8",
    )
    cfg = Config({"app": {"dont_discover": ["Config_Pkg"]}})
    opt_outs = read_dont_discover(tmp_path, cfg, explicit=["ExplicitPkg"])
    assert opt_outs == frozenset({"acme-pkg", "other-lib", "config-pkg", "explicitpkg"})

    (tmp_path / "pyproject.toml").write_text(
        '[tool.swiftpy]\ndont-discover = "bad-string"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigurationError, match="dont-discover"):
        read_dont_discover(tmp_path)


def test_discover_package_manifests_grouping_sorting_and_wildcard(tmp_path: Path) -> None:
    fake_eps = [
        _FakeEntryPoint(
            name="zeta",
            value="zeta_pkg.provider:ZetaProvider",
            group=PROVIDER_ENTRY_POINT_GROUP,
            dist_name="zeta_pkg",
            dist_version="2.1.0",
        ),
        _FakeEntryPoint(
            name="alpha",
            value="alpha_pkg.provider:AlphaProvider",
            group=PROVIDER_ENTRY_POINT_GROUP,
            dist_name="Alpha.Pkg",
            dist_version="0.3.0",
        ),
        _FakeEntryPoint(
            name="AlphaFacade",
            value="alpha_pkg.facade:Alpha",
            group=ALIAS_ENTRY_POINT_GROUP,
            dist_name="Alpha.Pkg",
            dist_version="0.3.0",
        ),
    ]

    def _ep_lookup(*, group: str) -> list[_FakeEntryPoint]:
        return [ep for ep in fake_eps if ep.group == group]

    manifests = discover_package_manifests(
        project_root=tmp_path,
        dont_discover=(),
        entry_points_fn=_ep_lookup,
    )
    assert [m.normalized_name for m in manifests] == ["alpha-pkg", "zeta-pkg"]
    assert manifests[0].aliases == {"AlphaFacade": "alpha_pkg.facade:Alpha"}
    assert manifests[1].providers == ("zeta_pkg.provider:ZetaProvider",)

    # Normalized opt-out matches "alpha-pkg" regardless of case/punctuation
    filtered = discover_package_manifests(
        project_root=tmp_path,
        dont_discover={"alpha-pkg"},
        entry_points_fn=_ep_lookup,
    )
    assert [m.normalized_name for m in filtered] == ["zeta-pkg"]

    # Wildcard opt-out disables all package discovery
    none_found = discover_package_manifests(
        project_root=tmp_path,
        dont_discover={"*"},
        entry_points_fn=_ep_lookup,
    )
    assert none_found == []


def test_manifest_cache_roundtrip_and_corrupt_cache_fallback(tmp_path: Path) -> None:
    root_a = tmp_path / "proj_a"
    root_b = tmp_path / "proj_b"
    cache_file = root_a / "bootstrap" / "cache" / "packages.json"
    pkg = DiscoveredPackage(
        name="courier",
        normalized_name="courier",
        version="1.2.3",
        providers=("courier.provider:CourierProvider",),
        aliases={"Courier": "courier.facade:Courier"},
    )
    try:
        dump_manifest_cache([pkg], cache_path=cache_file)
        assert cache_file.is_file()

        loaded = discover_package_manifests(project_root=root_a)
        assert loaded == [pkg]

        # Separate project root without cache does not inherit root_a's cached manifest
        with patch("swiftpy.core.packages.importlib.metadata.entry_points", return_value=()):
            assert discover_package_manifests(project_root=root_b) == []

        # Opt-out still filters cached manifests
        assert discover_package_manifests(project_root=root_a, dont_discover={"courier"}) == []

        # Corrupt cache gracefully falls back to live entry points
        cache_file.write_text("{not-valid-json", encoding="utf-8")
        with patch("swiftpy.core.packages.importlib.metadata.entry_points", return_value=()):
            fallback = discover_package_manifests(project_root=root_a)
        assert fallback == []
    finally:
        clear_manifest_cache(cache_file)

    assert clear_manifest_cache(cache_file) is False


def test_application_discovers_package_providers_before_app_providers_with_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    pkg_mod_name = "_test_discovered_pkg_mod"
    pkg_mod = ModuleType(pkg_mod_name)

    class _PkgMarker:
        def __init__(self, source: str) -> None:
            self.source = source

    class _PkgFacade:
        @staticmethod
        def ping() -> str:
            return "pong-from-alias"

    class DiscoveredPkgProvider(ServiceProvider):
        def register(self) -> None:
            events.append("pkg:register")
            self.app.config.set("events", [*self.app.config.get("events", []), "pkg:register"])
            self.container.instance(_PkgMarker, _PkgMarker("from-pkg"))

        def boot(self) -> None:
            events.append("pkg:boot")
            self.app.config.set("events", [*self.app.config.get("events", []), "pkg:boot"])

    DiscoveredPkgProvider.__module__ = pkg_mod_name
    _PkgFacade.__module__ = pkg_mod_name
    pkg_mod.DiscoveredPkgProvider = DiscoveredPkgProvider  # type: ignore[attr-defined]
    pkg_mod._PkgFacade = _PkgFacade  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, pkg_mod_name, pkg_mod)

    # Local app/providers directory recording full lifecycle sequence
    providers_dir = tmp_path / "app" / "providers"
    providers_dir.mkdir(parents=True)
    (tmp_path / "app" / "__init__.py").write_text("", encoding="utf-8")
    (providers_dir / "__init__.py").write_text("", encoding="utf-8")
    (providers_dir / "app_service_provider.py").write_text(
        """from __future__ import annotations

from swiftpy import ServiceProvider


class AppServiceProvider(ServiceProvider):
    def register(self) -> None:
        self.app.config.set("events", [*self.app.config.get("events", []), "app:register"])
        self.app.config.set("custom.order", "app-after-pkg")

    def boot(self) -> None:
        self.app.config.set("events", [*self.app.config.get("events", []), "app:boot"])
""",
        encoding="utf-8",
    )

    provider_ep = EntryPoint(
        name="demo",
        value=f"{pkg_mod_name}:DiscoveredPkgProvider",
        group=PROVIDER_ENTRY_POINT_GROUP,
    )
    alias_ep = EntryPoint(
        name="DemoFacade",
        value=f"{pkg_mod_name}:_PkgFacade",
        group=ALIAS_ENTRY_POINT_GROUP,
    )

    def _fake_entry_points(*, group: str) -> list[EntryPoint]:
        if group == PROVIDER_ENTRY_POINT_GROUP:
            return [provider_ep]
        if group == ALIAS_ENTRY_POINT_GROUP:
            return [alias_ep]
        return []

    try:
        with patch(
            "swiftpy.core.packages.importlib.metadata.entry_points",
            side_effect=_fake_entry_points,
        ):
            app_with_pkg = Application(
                config={},
                project_root=tmp_path,
                providers_path=providers_dir,
                auto_discover_providers=True,
            )
            assert app_with_pkg.config.get("events") == ["pkg:register", "app:register"]
            assert app_with_pkg.container.resolve(_PkgMarker).source == "from-pkg"
            assert app_with_pkg.config.get("custom.order") == "app-after-pkg"
            assert app_with_pkg.aliases == {"DemoFacade": f"{pkg_mod_name}:_PkgFacade"}
            resolved_facade = app_with_pkg.resolve_alias("DemoFacade")
            assert resolved_facade is _PkgFacade
            assert resolved_facade.ping() == "pong-from-alias"

            provider_names = [type(p).__name__ for p in app_with_pkg._providers]
            assert provider_names.index("DiscoveredPkgProvider") < provider_names.index(
                "AppServiceProvider"
            )
            app_with_pkg.boot()
            app_with_pkg.boot()  # idempotent single boot
            assert events == ["pkg:register", "pkg:boot"]
            assert app_with_pkg.config.get("events") == [
                "pkg:register",
                "app:register",
                "pkg:boot",
                "app:boot",
            ]

            # auto_discover_providers=False automatically disables package discovery
            isolated_app = Application(
                config={},
                project_root=tmp_path,
                auto_discover_providers=False,
            )
            assert all(
                type(p).__name__ != "DiscoveredPkgProvider" for p in isolated_app._providers
            )
            assert isolated_app.discovered_packages == ()
            assert isolated_app.aliases == {}
            assert isolated_app.package_registry is not app_with_pkg.package_registry
            assert isolated_app.resolve_alias("DemoFacade", strict=False) is None
    finally:
        for mod_key in list(sys.modules):
            if mod_key == "app" or mod_key.startswith("app."):
                sys.modules.pop(mod_key, None)


def test_load_provider_class_rejects_non_provider_and_honors_strict_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_name = "_test_bad_provider_mod"
    bad_mod = ModuleType(mod_name)

    class NotAProvider:
        pass

    NotAProvider.__module__ = mod_name
    bad_mod.NotAProvider = NotAProvider  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, mod_name, bad_mod)

    with pytest.raises(ConfigurationError, match="ServiceProvider"):
        load_provider_class(f"{mod_name}:NotAProvider", base_class=ServiceProvider, strict=True)

    assert (
        load_provider_class(
            f"{mod_name}:NotAProvider",
            base_class=ServiceProvider,
            strict=False,
        )
        is None
    )
    assert (
        load_provider_class(
            "nonexistent_pkg_xyz_123:MissingProvider",
            base_class=ServiceProvider,
            strict=False,
        )
        is None
    )
    assert isinstance(PackageRegistry(), PackageRegistry)
