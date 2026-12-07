from __future__ import annotations

import sys
from importlib.metadata import EntryPoint
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest

from swiftpy import Application, Command, PackageRegistry, ServiceProvider
from swiftpy.core.config import ConfigurationError
from swiftpy.core.packages import ALIAS_ENTRY_POINT_GROUP, PROVIDER_ENTRY_POINT_GROUP


class _OrderMarker:
    def __init__(self, value: str) -> None:
        self.value = value


def test_provider_complete_lifecycle_ordering_single_execution_and_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class _PkgOneCmd(Command):
        name = "pkg1:ping"

        def handle(self, args: object) -> int:
            return 0

    class PkgOneProvider(ServiceProvider):
        def register(self) -> None:
            events.append("pkg1:register")
            self.app.config.set("lifecycle.events", [*self.app.config.get("lifecycle.events", []), "pkg1:register"])
            self.container.instance(_OrderMarker, _OrderMarker("pkg1"))

        def boot(self) -> None:
            events.append("pkg1:boot")
            self.app.config.set("lifecycle.events", [*self.app.config.get("lifecycle.events", []), "pkg1:boot"])
            self.commands([_PkgOneCmd])

    class PkgTwoProvider(ServiceProvider):
        def register(self) -> None:
            events.append("pkg2:register")
            self.app.config.set("lifecycle.events", [*self.app.config.get("lifecycle.events", []), "pkg2:register"])
            # Can read binding registered by PkgOneProvider during register phase
            assert self.container.resolve(_OrderMarker).value == "pkg1"

        def boot(self) -> None:
            events.append("pkg2:boot")
            self.app.config.set("lifecycle.events", [*self.app.config.get("lifecycle.events", []), "pkg2:boot"])

    class ExplicitProvider(ServiceProvider):
        def register(self) -> None:
            events.append("explicit:register")
            self.app.config.set("lifecycle.events", [*self.app.config.get("lifecycle.events", []), "explicit:register"])

        def boot(self) -> None:
            events.append("explicit:boot")
            self.app.config.set("lifecycle.events", [*self.app.config.get("lifecycle.events", []), "explicit:boot"])

    mod_name = "_test_lifecycle_multi_pkgs"
    mod = ModuleType(mod_name)
    PkgOneProvider.__module__ = mod_name
    PkgTwoProvider.__module__ = mod_name
    mod.PkgOneProvider = PkgOneProvider  # type: ignore[attr-defined]
    mod.PkgTwoProvider = PkgTwoProvider  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, mod_name, mod)

    providers_dir = tmp_path / "app" / "providers"
    providers_dir.mkdir(parents=True)
    (tmp_path / "app" / "__init__.py").write_text("", encoding="utf-8")
    (providers_dir / "__init__.py").write_text("", encoding="utf-8")
    (providers_dir / "app_service_provider.py").write_text(
        """from __future__ import annotations

from swiftpy import ServiceProvider


class AppServiceProvider(ServiceProvider):
    def register(self) -> None:
        self.app.config.set("lifecycle.events", [*self.app.config.get("lifecycle.events", []), "app:register"])
        self.app.config.set("lifecycle.seen_app_register", True)

    def boot(self) -> None:
        self.app.config.set("lifecycle.events", [*self.app.config.get("lifecycle.events", []), "app:boot"])
""",
        encoding="utf-8",
    )

    ep1 = EntryPoint(
        name="p1",
        value=f"{mod_name}:PkgOneProvider",
        group=PROVIDER_ENTRY_POINT_GROUP,
    )
    ep2 = EntryPoint(
        name="p2",
        value=f"{mod_name}:PkgTwoProvider",
        group=PROVIDER_ENTRY_POINT_GROUP,
    )

    def _eps(*, group: str) -> list[EntryPoint]:
        return [ep1, ep2] if group == PROVIDER_ENTRY_POINT_GROUP else []

    try:
        with patch(
            "swiftpy.core.packages.importlib.metadata.entry_points",
            side_effect=_eps,
        ):
            app = Application(
                config={},
                project_root=tmp_path,
                providers_path=providers_dir,
                providers=[ExplicitProvider, PkgOneProvider],  # duplicate PkgOneProvider ignored
                auto_discover_providers=True,
            )
            assert app.config.get("lifecycle.events") == [
                "pkg1:register",
                "pkg2:register",
                "app:register",
                "explicit:register",
            ]
            assert app.config.get("lifecycle.seen_app_register") is True

            app.boot()
            app.boot()
            assert app.config.get("lifecycle.events") == [
                "pkg1:register",
                "pkg2:register",
                "app:register",
                "explicit:register",
                "pkg1:boot",
                "pkg2:boot",
                "app:boot",
                "explicit:boot",
            ]
            assert any(c is _PkgOneCmd for c in app.package_registry.commands)

            # Separate app does not inherit PkgOneProvider's container bindings or CLI commands
            app_other = Application(
                config={},
                project_root=tmp_path,
                auto_discover_providers=False,
            )
            app_other.boot()
            assert not app_other.container.has(_OrderMarker)
            assert app_other.package_registry.commands == ()
    finally:
        for mod_key in list(sys.modules):
            if mod_key == "app" or mod_key.startswith("app."):
                sys.modules.pop(mod_key, None)


def test_provider_register_and_boot_failures_and_strict_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _RegisterFailProvider(ServiceProvider):
        def register(self) -> None:
            raise RuntimeError("register exploded")

    class _BootFailProvider(ServiceProvider):
        def boot(self) -> None:
            raise RuntimeError("boot exploded")

    with pytest.raises(RuntimeError, match="register exploded"):
        Application(
            config={},
            auto_discover_providers=False,
            project_root=tmp_path,
            providers=[_RegisterFailProvider],
        )

    app = Application(
        config={},
        auto_discover_providers=False,
        project_root=tmp_path,
        providers=[_BootFailProvider],
    )
    with pytest.raises(RuntimeError, match="boot exploded"):
        app.boot()

    # strict_providers=True rejects broken discovered provider; strict_providers=False skips it
    bad_ep = EntryPoint(
        name="bad",
        value="nonexistent_provider_pkg_999:MissingProvider",
        group=PROVIDER_ENTRY_POINT_GROUP,
    )

    def _bad_eps(*, group: str) -> list[EntryPoint]:
        return [bad_ep] if group == PROVIDER_ENTRY_POINT_GROUP else []

    with patch(
        "swiftpy.core.packages.importlib.metadata.entry_points",
        side_effect=_bad_eps,
    ):
        with pytest.raises(ConfigurationError, match="Failed to import"):
            Application(
                config={},
                project_root=tmp_path,
                auto_discover_providers=False,
                auto_discover_packages=True,
                strict_providers=True,
            )

        lenient_app = Application(
            config={},
            project_root=tmp_path,
            auto_discover_providers=False,
            auto_discover_packages=True,
            strict_providers=False,
        )
        assert [p.normalized_name for p in lenient_app.discovered_packages] == ["bad"]
        lenient_app.boot()


def test_alias_registration_resolution_caching_and_error_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_name = "_test_alias_resolution_mod"
    mod = ModuleType(mod_name)

    class _AlphaFacade:
        @staticmethod
        def label() -> str:
            return "alpha-v1"

    class _Nested:
        class Helper:
            tag = "nested-helper"

    mod._AlphaFacade = _AlphaFacade  # type: ignore[attr-defined]
    mod._Nested = _Nested  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, mod_name, mod)

    ep_alpha = EntryPoint(
        name="Alpha",
        value=f"{mod_name}:_AlphaFacade",
        group=ALIAS_ENTRY_POINT_GROUP,
    )
    ep_colon_nested = EntryPoint(
        name="ColonNestedHelper",
        value=f"{mod_name}:_Nested.Helper",
        group=ALIAS_ENTRY_POINT_GROUP,
    )
    ep_dotted = EntryPoint(
        name="NestedHelper",
        value=f"{mod_name}._Nested.Helper",
        group=ALIAS_ENTRY_POINT_GROUP,
    )
    ep_broken = EntryPoint(
        name="BrokenAlias",
        value=f"{mod_name}:DoesNotExist",
        group=ALIAS_ENTRY_POINT_GROUP,
    )

    def _alias_eps(*, group: str) -> list[EntryPoint]:
        return (
            [ep_alpha, ep_colon_nested, ep_dotted, ep_broken]
            if group == ALIAS_ENTRY_POINT_GROUP
            else []
        )

    with patch(
        "swiftpy.core.packages.importlib.metadata.entry_points",
        side_effect=_alias_eps,
    ):
        app = Application(
            config={},
            project_root=tmp_path,
            auto_discover_providers=False,
            auto_discover_packages=True,
        )

    assert app.resolve_alias("Alpha") is _AlphaFacade
    assert app.resolve_alias("Alpha", type) is _AlphaFacade
    assert app.resolve_alias("Alpha").label() == "alpha-v1"
    with pytest.raises(TypeError, match="expected int"):
        app.resolve_alias("Alpha", int)
    assert app.resolve_alias("Alpha", int, strict=False) is None
    # Cached on repeated lookups
    assert app.resolve_alias("Alpha") is _AlphaFacade
    assert app.resolve_alias("ColonNestedHelper").tag == "nested-helper"
    assert app.resolve_alias("NestedHelper").tag == "nested-helper"

    with pytest.raises(KeyError, match="UnknownAlias"):
        app.resolve_alias("UnknownAlias")
    assert app.resolve_alias("UnknownAlias", strict=False) is None

    with pytest.raises(ConfigurationError, match="Failed to import package alias"):
        app.resolve_alias("BrokenAlias", strict=True)
    assert app.resolve_alias("BrokenAlias", strict=False) is None

    # Independent registry has zero shared resolved alias cache
    fresh_reg = PackageRegistry()
    assert fresh_reg.resolve_alias("Alpha", strict=False) is None
