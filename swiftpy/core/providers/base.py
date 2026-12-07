from __future__ import annotations

import hashlib
import importlib
import importlib.util
import inspect
import os
import sys
from abc import ABC
from collections.abc import Mapping, Sequence
from os import PathLike
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

from swiftpy.core.config import Config, ConfigurationError
from swiftpy.core.container import Container
from swiftpy.core.packages import LegacyConsoleCommand, PackageRegistry
from swiftpy.http.router import Router
from swiftpy.translation.translator import Translator
from swiftpy.views.components import ViewComponent, pascal_to_kebab
from swiftpy.views.engine import ViewEngine

if TYPE_CHECKING:
    from swiftpy.console.command import Command
    from swiftpy.core.application import Application


def _detect_package_module_name(target: Path) -> str | None:
    """
    Determine the importable dotted module name for ``target`` if it resides
    inside a Python package reachable on ``sys.path`` or already in ``sys.modules``.
    """
    resolved = target.resolve()
    parts: list[str] = [resolved.stem]
    curr = resolved.parent
    while (curr / "__init__.py").is_file():
        parts.append(curr.name)
        curr = curr.parent
    if len(parts) <= 1:
        return None
    parts.reverse()
    top_pkg = parts[0]
    root_resolved = curr.resolve()

    existing_top = sys.modules.get(top_pkg)
    if existing_top is not None:
        top_file = getattr(existing_top, "__file__", None)
        top_paths = getattr(existing_top, "__path__", None)
        if (top_file and Path(top_file).resolve().is_relative_to(root_resolved / top_pkg)) or (
            top_paths
            and any(Path(p).resolve().is_relative_to(root_resolved / top_pkg) for p in top_paths)
        ):
            return ".".join(parts)

    for entry in sys.path:
        try:
            if Path(entry or ".").resolve() == root_resolved:
                return ".".join(parts)
        except OSError:
            continue
    return None


def _import_route_module(target: Path) -> ModuleType:
    package_mod_name = _detect_package_module_name(target)
    if package_mod_name is not None:
        return importlib.import_module(package_mod_name)

    resolved = target.resolve()
    path_digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:16]
    mod_name = f"_swiftpy_pkg_routes.{resolved.stem}_{path_digest}"
    spec = importlib.util.spec_from_file_location(mod_name, resolved)
    if spec is None or spec.loader is None:
        raise ConfigurationError(f"Cannot load route module '{target}'.")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    return mod


class ServiceProvider(ABC):
    """
    Base service provider connecting application and package subsystems to SwiftPY.
    """

    def __init__(self, container: Container) -> None:
        self.container = container
        self._app: Application | None = None

    def _bind_application(self, app: Application) -> None:
        self._app = app

    def _try_app(self) -> Application | None:
        if self._app is not None:
            return self._app
        for key, singleton in self.container._singletons.items():
            if (
                isinstance(key, type)
                and key.__name__ == "Application"
                and key.__module__ == "swiftpy.core.application"
            ):
                self._bind_application(singleton)
                if self._app is not None:
                    return self._app
        return None

    def _anchor_path(self, raw_path: str | PathLike[str]) -> Path:
        if isinstance(raw_path, (bytes, bytearray, memoryview)):
            raise TypeError("Path must be str or PathLike[str], not bytes.")
        candidate = Path(os.fspath(raw_path))
        if candidate.is_absolute():
            return candidate
        app_inst = self._try_app()
        if app_inst is not None and app_inst.project_root is not None:
            return app_inst.project_root / candidate
        return candidate

    @property
    def app(self) -> Application:
        """Return the active ``Application`` bound to this service provider."""
        bound = self._try_app()
        if bound is not None:
            return bound
        raise RuntimeError(
            f"{type(self).__name__}.app is unavailable because this provider is not bound to an Application."
        )

    def register(self) -> None:
        """Register bindings and configuration merges into the container."""
        return

    def boot(self) -> None:
        """Optional synchronous boot hook executed after all providers register."""
        return

    async def startup(self) -> None:
        """Optional asynchronous startup hook invoked during ASGI lifespan startup."""
        return

    async def shutdown(self) -> None:
        """Optional asynchronous shutdown hook invoked during ASGI lifespan shutdown."""
        return

    def _registry(self) -> PackageRegistry:
        if self.container.has(PackageRegistry):
            return self.container.resolve(PackageRegistry)
        return PackageRegistry.get_active()

    def _translator(self) -> Translator:
        if self.container.has(Translator):
            return self.container.resolve(Translator)
        return Translator.get_instance()

    def _view_engine(self) -> ViewEngine:
        if self.container.has(ViewEngine):
            return self.container.resolve(ViewEngine)
        cfg = self.container.resolve(Config) if self.container.has(Config) else None
        app_inst = self._try_app()
        base_path = app_inst.project_root if app_inst is not None else None
        engine = ViewEngine(config=cfg, base_path=base_path)
        self.container.instance(ViewEngine, engine)
        return engine

    def merge_config_from(
        self,
        path: str | PathLike[str],
        key: str,
        *,
        deep: bool = False,
    ) -> None:
        """Merge default package configuration into the application's ``Config`` under ``key``."""
        cfg = self.container.resolve(Config) if self.container.has(Config) else Config.get_instance()
        cfg.merge_from_file(self._anchor_path(path), key, deep=deep)

    def load_routes_from(
        self,
        path_or_router: str | PathLike[str] | Router,
        *,
        prefix: str = "",
        middleware: list[type[Any]] | None = None,
    ) -> None:
        """
        Load package routes from a ``Router`` or Python route module defining ``router``
        or a ``register(app)`` / ``register_routes(app)`` callable.
        """
        app_inst = self.app
        if app_inst.routes_are_cached():
            return

        if isinstance(path_or_router, Router):
            app_inst.include_router(path_or_router, prefix=prefix, middleware=middleware)
            return

        if isinstance(path_or_router, (bytes, bytearray, memoryview)):
            raise TypeError("load_routes_from() path must be str, PathLike, or Router.")
        target = self._anchor_path(path_or_router)
        if not target.is_file():
            raise FileNotFoundError(f"Package routes file not found: '{target}'.")
        if target.suffix != ".py":
            raise ConfigurationError(
                f"Package routes file '{target}' must be a '.py' Python module."
            )

        mod = _import_route_module(target)
        mod_router = getattr(mod, "router", None)
        if isinstance(mod_router, Router):
            app_inst.include_router(mod_router, prefix=prefix, middleware=middleware)
            return

        register_fn = getattr(mod, "register_routes", None) or getattr(mod, "register", None)
        if callable(register_fn):
            params: list[inspect.Parameter] = []
            try:
                sig = inspect.signature(register_fn)
                params = list(sig.parameters.values())
            except (TypeError, ValueError):
                params = []
            if params and (
                params[0].name == "router" or params[0].annotation is Router
            ):
                sub_router = Router(container=self.container)
                register_fn(sub_router)
                app_inst.include_router(sub_router, prefix=prefix, middleware=middleware)
            else:
                register_fn(app_inst)
                if app_inst._booted:
                    app_inst._compile_routes()
            return

        raise ConfigurationError(
            f"Route module '{target}' must define 'router: Router' or a 'register(app)' callable."
        )

    def load_migrations_from(
        self,
        paths: str | PathLike[str] | Sequence[str | PathLike[str]],
    ) -> None:
        """Register additional package migration directories with the application ``Migrator``."""
        raw_items: Sequence[Any]
        if isinstance(paths, (str, PathLike)):
            raw_items = (paths,)
        elif isinstance(paths, Sequence) and not isinstance(paths, (bytes, bytearray, memoryview)):
            raw_items = paths
        else:
            raise TypeError(
                f"load_migrations_from() paths must be str, PathLike, or Sequence, got {type(paths).__name__}."
            )
        resolved_paths: list[Path] = []
        for item in raw_items:
            if isinstance(item, (bytes, bytearray, memoryview)):
                raise TypeError("Migration path entries must be str or PathLike[str].")
            raw_str = os.fspath(item)
            if not isinstance(raw_str, str) or not raw_str.strip():
                raise ValueError("Migration path entries must be non-empty strings.")
            resolved_paths.append(self._anchor_path(raw_str))
        if resolved_paths:
            self._registry().add_migration_paths(resolved_paths)

    def load_translations_from(
        self,
        path: str | PathLike[str],
        namespace: str,
    ) -> None:
        """Register namespaced package translation catalogs (``namespace::group.key``)."""
        self._translator().add_namespace(namespace, path)

    def load_json_translations_from(self, path: str | PathLike[str]) -> None:
        """Register a directory containing flat ``<locale>.json`` package translations."""
        self._translator().add_json_path(path)

    def load_views_from(
        self,
        path: str | PathLike[str],
        namespace: str,
    ) -> None:
        """
        Register package HTML views under ``namespace`` (``namespace::view``),
        prioritizing application vendor override directories ahead of the package directory.
        """
        engine = self._view_engine()
        engine.add_namespace(namespace, path)

        override_dirs: list[Path] = []
        for view_root in engine.paths:
            cand = view_root / "vendor" / namespace
            if cand not in override_dirs:
                override_dirs.append(cand)
        app_inst = self._try_app()
        if app_inst is not None:
            app_views_override = app_inst.views_path(f"vendor/{namespace}")
            if app_views_override not in override_dirs:
                override_dirs.append(app_views_override)
            resources_override = app_inst.resource_path(f"views/vendor/{namespace}")
            if resources_override not in override_dirs:
                override_dirs.append(resources_override)

        for override_dir in reversed(override_dirs):
            engine.add_namespace(namespace, override_dir, prepend=True)

    def load_view_components_as(
        self,
        prefix: str,
        components: Sequence[type[ViewComponent]] | Mapping[str, type[ViewComponent]],
    ) -> None:
        """Register package ``ViewComponent`` classes prefixed by ``prefix``."""
        clean_prefix = prefix.strip().strip("-")
        engine = self._view_engine()
        if isinstance(components, Mapping):
            for raw_alias, comp_cls in components.items():
                alias = raw_alias.strip()
                full_alias = f"{clean_prefix}-{alias}" if clean_prefix else alias
                engine.component(full_alias, comp_cls)
            return
        if isinstance(components, Sequence) and not isinstance(
            components, (str, bytes, bytearray)
        ):
            for comp_cls in components:
                explicit_alias = getattr(comp_cls, "alias", None)
                suffix = (
                    explicit_alias.strip()
                    if isinstance(explicit_alias, str) and explicit_alias.strip()
                    else pascal_to_kebab(comp_cls.__name__)
                )
                full_alias = f"{clean_prefix}-{suffix}" if clean_prefix else suffix
                engine.component(full_alias, comp_cls)
            return
        raise TypeError(
            f"load_view_components_as() components must be a Sequence or Mapping, got {type(components).__name__}."
        )

    def publishes[K: str | PathLike[str]](
        self,
        paths: Mapping[K, str | PathLike[str]],
        groups: str | Sequence[str] | None = None,
    ) -> None:
        """Register files or directories publishable via ``swiftpy vendor:publish``."""
        self._registry().register_publishes(type(self), paths, groups, is_migration=False)

    def publishes_migrations[K: str | PathLike[str]](
        self,
        paths: Mapping[K, str | PathLike[str]],
        groups: str | Sequence[str] | None = None,
    ) -> None:
        """
        Register package migrations publishable via ``swiftpy vendor:publish``
        with monotonic UTC timestamp rewriting.
        """
        self._registry().register_publishes(type(self), paths, groups, is_migration=True)

    def commands(
        self,
        commands: Sequence[type[Command] | LegacyConsoleCommand],
    ) -> None:
        """Register package console commands with the active CLI registry."""
        self._registry().register_commands(commands)

    def optimizes(
        self,
        optimize: str | type[Command] | None = None,
        clear: str | type[Command] | None = None,
        *,
        key: str | None = None,
    ) -> None:
        """Register commands invoked during ``swiftpy optimize`` and ``swiftpy optimize:clear``."""
        self._registry().register_optimizes(
            type(self), optimize=optimize, clear=clear, key=key
        )

    def reloads(
        self,
        commands: str | type[Command] | Sequence[str | type[Command]],
        *,
        key: str | None = None,
    ) -> None:
        """Register commands invoked during ``swiftpy reload``."""
        self._registry().register_reloads(type(self), commands, key=key)

    @classmethod
    def paths_to_publish(
        cls,
        provider: str | type[ServiceProvider] | None = None,
        group: str | None = None,
    ) -> dict[Path, Path]:
        """Return registered publishable ``{source: destination}`` paths."""
        return PackageRegistry.get_active().paths_to_publish(
            provider=provider, group=group
        )

    @classmethod
    def publishable_providers(cls) -> list[str]:
        """Return identifiers of providers with registered publishable assets."""
        return PackageRegistry.get_active().publishable_providers()

    @classmethod
    def publishable_groups(cls) -> list[str]:
        """Return tag group names registered for publishing."""
        return PackageRegistry.get_active().publishable_groups()


__all__ = ["ServiceProvider"]
