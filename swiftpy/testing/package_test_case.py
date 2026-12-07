"""
Isolated package testing harness (``PackageTestCase``) for SwiftPY extension packages.
"""

from __future__ import annotations

import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from swiftpy.console.cli import CLI
from swiftpy.console.loader import bind_cli_app
from swiftpy.core.application import Application
from swiftpy.core.container import bind_container
from swiftpy.core.packages import console_context
from swiftpy.core.providers.base import ServiceProvider
from swiftpy.testing.test_case import TestCase


class PackageTestCase(TestCase):
    """
    Base test case for developing and testing SwiftPY packages in isolation.

    Boots a clean ``Application`` with ``auto_discover_providers=False`` and
    ``auto_discover_packages=False``, an isolated temporary ``project_root``
    (unless ``get_project_root()`` is overridden), and hooks for package providers,
    environment configuration, and test routes.
    """

    __test__ = False
    running_in_console: bool = False
    _temp_dir: tempfile.TemporaryDirectory[str] | None = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "__test__" not in cls.__dict__:
            cls.__test__ = not cls.__name__.startswith("_")

    def setup_method(self) -> None:
        """Reset application and temporary directory state before each test method."""
        self.reset()

    def teardown_method(self) -> None:
        """Clean up temporary directory and container state after each test method."""
        self.reset()

    def get_package_providers(
        self, app: Application | None = None
    ) -> Sequence[type[ServiceProvider]]:
        """Return service provider classes registered by the package under test."""
        return ()

    def get_environment_config(self) -> dict[str, Any]:
        """Return initial configuration dictionary passed to ``Application(config=...)``."""
        return {}

    def define_environment(self, app: Application) -> None:
        """Customize application configuration or bindings before package providers register."""
        return

    def define_routes(self, app: Application) -> None:
        """Register test-only routes after package providers are registered."""
        return

    def get_project_root(self) -> Path | None:
        """Return an explicit project root directory, or None to use a temporary directory."""
        return None

    def create_app(self) -> Application:
        """Create and boot an isolated ``Application`` wired with package providers."""
        explicit_root = self.get_project_root()
        if explicit_root is None:
            if self._temp_dir is None:
                self._temp_dir = tempfile.TemporaryDirectory(prefix="swiftpy_pkg_test_")
            project_root: Path = Path(self._temp_dir.name)
        else:
            project_root = Path(explicit_root)

        app = Application(
            config=self.get_environment_config(),
            auto_discover_providers=False,
            auto_discover_packages=False,
            project_root=project_root,
            running_in_console=self.running_in_console,
        )
        self.define_environment(app)

        for provider_cls in self.get_package_providers(app):
            if not any(isinstance(p, provider_cls) for p in app._providers):
                app.register(provider_cls)

        self.define_routes(app)
        app.boot()
        return app

    async def shutdown(self) -> None:
        await super().shutdown()
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def reset(self) -> None:
        super().reset()
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def run_command(self, argv: Sequence[str]) -> int:
        """Execute a built-in or package CLI command against this test application."""
        app = self.get_app()
        cli = CLI()
        with bind_container(app.container), bind_cli_app(app), console_context(True):
            return cli.run_for_app(app, list(argv))


__all__ = ["PackageTestCase"]
