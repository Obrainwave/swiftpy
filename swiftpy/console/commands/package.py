"""
Console ``package <name>`` skeleton generator and ``package:discover`` manifest builder.
"""

from __future__ import annotations

import argparse
import keyword
import os
import re
import sys
from pathlib import Path

from swiftpy.console.loader import try_load_project_app
from swiftpy.core.config import ConfigurationError
from swiftpy.core.packages import (
    DEFAULT_PACKAGES_CACHE_REL,
    discover_package_manifests,
    dump_manifest_cache,
    read_dont_discover,
)

_PACKAGE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_MODULE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PROVIDER_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def _paint(text: str, code: str) -> str:
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        return f"\033[{code}m{text}\033[0m"
    return text


def _pascal_case(snake_str: str) -> str:
    return "".join(part.capitalize() for part in re.split(r"[^a-zA-Z0-9]+", snake_str) if part)


def _prompt_yes_no(label: str, *, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    raw = input(f"{label} [{hint}]: ").strip().lower()
    if not raw:
        return default
    return raw in {"y", "yes", "1", "true"}


def _validate_safe_path(candidate: Path, base_dir: Path, resolved_base: Path) -> None:
    current = candidate
    while True:
        if current.is_symlink():
            raise SystemExit(f"Refusing to traverse symlink at {current}")
        if current == base_dir or current.parent == current:
            break
        current = current.parent
    if not candidate.resolve().is_relative_to(resolved_base):
        raise SystemExit(f"Destination path escapes package directory: {candidate}")


def _build_pyproject_toml(
    *,
    dist_name: str,
    module_name: str,
    provider_class: str,
    vendor: str,
    with_facade: bool,
) -> str:
    facade_name = _pascal_case(module_name)
    alias_section = ""
    if with_facade:
        alias_section = (
            '\n[project.entry-points."swiftpy.aliases"]\n'
            f'{facade_name} = "{module_name}.facade:{facade_name}"\n'
        )
    return f"""[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{dist_name}"
version = "0.1.0"
description = "SwiftPY extension package {dist_name}"
readme = "README.md"
requires-python = ">=3.12"
authors = [
    {{ name = "{vendor}" }},
]
dependencies = [
    "swiftpy-framework>=0.5.0",
]

[project.entry-points."swiftpy.providers"]
{module_name} = "{module_name}.service_provider:{provider_class}"
{alias_section}
[dependency-groups]
dev = [
    "pytest>=9.1.1",
    "pytest-asyncio>=1.4.0",
    "mypy>=2.3.1",
    "ruff>=0.16.4",
]

[tool.hatch.build.targets.wheel]
packages = ["src/{module_name}"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
pythonpath = ["src"]
testpaths = ["tests"]

[tool.mypy]
strict = true
"""


def _build_service_provider_py(
    *,
    module_name: str,
    provider_class: str,
    with_config: bool,
    with_routes: bool,
    with_views: bool,
    with_translations: bool,
    with_migrations: bool,
    with_assets: bool,
    with_commands: bool,
    with_facade: bool,
) -> str:
    third_party_imports = [
        "from swiftpy.core.providers.base import ServiceProvider",
    ]
    local_imports: list[str] = []
    if with_commands:
        local_imports.append(
            f"from {module_name}.commands.install_command import InstallCommand"
        )
    if with_facade:
        facade_cls = _pascal_case(module_name)
        local_imports.append(f"from {module_name}.facade import {facade_cls}Service")

    import_sections: list[str] = [
        "from __future__ import annotations",
        "from pathlib import Path",
        "\n".join(third_party_imports),
    ]
    if local_imports:
        import_sections.append("\n".join(sorted(local_imports)))
    header = "\n\n".join(import_sections)

    register_lines: list[str] = ["    def register(self) -> None:"]
    has_register = False
    if with_config:
        has_register = True
        register_lines.append(
            f'        self.merge_config_from(PACKAGE_ROOT / "config" / "{module_name}.py", "{module_name}")'
        )
    if with_facade:
        has_register = True
        facade_cls = _pascal_case(module_name)
        register_lines.append(
            f"        self.container.singleton({facade_cls}Service)"
        )
    if not has_register:
        register_lines.append("        pass")

    boot_lines: list[str] = ["    def boot(self) -> None:"]
    has_boot = False
    if with_config:
        has_boot = True
        boot_lines.extend(
            [
                "        self.publishes(",
                f'            {{PACKAGE_ROOT / "config" / "{module_name}.py": self.app.config_path("{module_name}.py")}},',
                f'            "{module_name}-config",',
                "        )",
            ]
        )
    if with_routes:
        has_boot = True
        boot_lines.append(
            '        self.load_routes_from(PACKAGE_ROOT / "routes" / "web.py")'
        )
    if with_views:
        has_boot = True
        boot_lines.extend(
            [
                f'        self.load_views_from(PACKAGE_ROOT / "views", "{module_name}")',
                "        self.publishes(",
                f'            {{PACKAGE_ROOT / "views": self.app.views_path("vendor/{module_name}")}},',
                f'            "{module_name}-views",',
                "        )",
            ]
        )
    if with_translations:
        has_boot = True
        boot_lines.extend(
            [
                f'        self.load_translations_from(PACKAGE_ROOT / "lang", "{module_name}")',
                '        self.load_json_translations_from(PACKAGE_ROOT / "lang")',
                "        self.publishes(",
                f'            {{PACKAGE_ROOT / "lang": self.app.lang_path("vendor/{module_name}")}},',
                f'            "{module_name}-lang",',
                "        )",
            ]
        )
    if with_migrations:
        has_boot = True
        boot_lines.extend(
            [
                "        self.publishes_migrations(",
                '            {PACKAGE_ROOT / "database" / "migrations": self.app.database_path("migrations")},',
                f'            "{module_name}-migrations",',
                "        )",
            ]
        )
    if with_assets:
        has_boot = True
        boot_lines.extend(
            [
                "        self.publishes(",
                f'            {{PACKAGE_ROOT / "public": self.app.public_path("vendor/{module_name}")}},',
                f'            "{module_name}-assets",',
                "        )",
            ]
        )
    if with_commands:
        has_boot = True
        boot_lines.extend(
            [
                "        if self.app.running_in_console():",
                "            self.commands([InstallCommand])",
            ]
        )
    if not has_boot:
        boot_lines.append("        pass")

    reg_block = "\n".join(register_lines)
    boot_block = "\n".join(boot_lines)

    return f"""{header}

PACKAGE_ROOT = Path(__file__).resolve().parent


class {provider_class}(ServiceProvider):
    \"\"\"Service provider integrating {module_name} with SwiftPY applications.\"\"\"

{reg_block}

{boot_block}
"""


def _build_facade_py(module_name: str) -> str:
    facade_cls = _pascal_case(module_name)
    return f"""from __future__ import annotations

from swiftpy.core.container import get_container


class {facade_cls}Service:
    \"\"\"Backing service for the {facade_cls} facade.\"\"\"

    def version(self) -> str:
        return "0.1.0"


class {facade_cls}:
    \"\"\"Container-backed static facade for {module_name}.\"\"\"

    @classmethod
    def service(cls) -> {facade_cls}Service:
        container = get_container()
        if container.has({facade_cls}Service):
            return container.resolve({facade_cls}Service)
        return {facade_cls}Service()

    @classmethod
    def version(cls) -> str:
        return cls.service().version()


__all__ = ["{facade_cls}", "{facade_cls}Service"]
"""


def _build_test_package_py(
    *,
    dist_name: str,
    module_name: str,
    provider_class: str,
    with_config: bool,
    with_routes: bool,
    with_views: bool,
    with_translations: bool,
    with_commands: bool,
    with_facade: bool,
) -> str:
    facade_cls = _pascal_case(module_name)
    swiftpy_symbols = ["ServiceProvider"]
    if with_translations:
        swiftpy_symbols.append("trans")
    swiftpy_imports = [
        f"from swiftpy import {', '.join(swiftpy_symbols)}",
        "from swiftpy.testing import PackageTestCase",
    ]
    if with_views:
        swiftpy_imports.append("from swiftpy.views import ViewEngine")

    local_test_imports: list[str] = []
    if with_facade:
        local_test_imports.append(f"from {module_name}.facade import {facade_cls}")
    local_test_imports.append(f"from {module_name}.service_provider import {provider_class}")
    local_test_imports.sort()

    methods: list[str] = [
        f"""    def test_provider_registered(self) -> None:
        app = self.get_app()
        assert any(isinstance(p, {provider_class}) for p in app._providers)"""
    ]
    if with_config:
        methods.append(
            f"""    def test_default_config_merged(self) -> None:
        app = self.get_app()
        assert app.config.get("{module_name}.enabled") is True"""
        )
    if with_facade:
        methods.append(
            f"""    def test_facade_resolves_service(self) -> None:
        self.get_app()
        assert {facade_cls}.version() == "0.1.0\""""
        )
    if with_translations:
        methods.append(
            f"""    def test_package_translations_loaded(self) -> None:
        self.get_app()
        assert trans("{module_name}::messages.welcome") == "Welcome to {dist_name}!\""""
        )
    if with_views:
        methods.append(
            f"""    async def test_package_views_rendered(self) -> None:
        engine = self.get_app().container.resolve(ViewEngine)
        html = await engine.render("{module_name}::index", {{"title": "{dist_name}"}})
        assert "{dist_name}" in html"""
        )
    if with_routes:
        methods.append(
            f"""    async def test_package_routes_respond(self) -> None:
        async with self:
            res = await self.get("/{module_name}/health")
            res.assert_ok()
            assert res.json()["package"] == "{dist_name}\""""
        )
    if with_commands:
        methods.append(
            f"""    def test_package_command_registered(self) -> None:
        app = self.get_app()
        assert any(
            getattr(cmd, "name", None) == "{module_name}:install"
            for cmd in app.package_registry.commands
        )"""
        )

    methods_block = "\n\n".join(methods)
    console_attr = "\n    running_in_console: bool = True\n" if with_commands else "\n"
    swiftpy_block = "\n".join(swiftpy_imports)
    local_block = "\n".join(local_test_imports)
    return f"""from __future__ import annotations

from collections.abc import Sequence

{swiftpy_block}

{local_block}


class Test{facade_cls}Package(PackageTestCase):{console_attr}    def get_package_providers(self, app: object | None = None) -> Sequence[type[ServiceProvider]]:
        return ({provider_class},)

{methods_block}
"""


class PackageCommand:
    """Console commands for creating SwiftPY packages and building discovery manifests."""

    @staticmethod
    def register(
        subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    ) -> None:
        pkg_parser = subparsers.add_parser(
            "package",
            help="Create a new SwiftPY package skeleton",
        )
        pkg_parser.add_argument(
            "name",
            help="Package directory and distribution name (e.g., my-package)",
        )
        pkg_parser.add_argument("--vendor", default="SwiftPY Developer", help="Author/vendor name")
        pkg_parser.add_argument("--module", default=None, help="Python import package name")
        pkg_parser.add_argument("--provider", default=None, help="ServiceProvider class name")
        pkg_parser.add_argument("--with-config", action="store_true", help="Include config file")
        pkg_parser.add_argument("--with-routes", action="store_true", help="Include route module")
        pkg_parser.add_argument("--with-views", action="store_true", help="Include views and components")
        pkg_parser.add_argument("--with-translations", action="store_true", help="Include lang files")
        pkg_parser.add_argument("--with-migrations", action="store_true", help="Include migrations")
        pkg_parser.add_argument("--with-assets", action="store_true", help="Include public assets")
        pkg_parser.add_argument("--with-commands", action="store_true", help="Include CLI command")
        pkg_parser.add_argument("--with-facade", action="store_true", help="Include facade class")
        pkg_parser.add_argument("--with-all", action="store_true", help="Include all package resources")
        pkg_parser.add_argument(
            "-i",
            "--interactive",
            action="store_true",
            help="Prompt interactively for package options",
        )
        pkg_parser.add_argument("--path", default=None, help="Parent directory (defaults to CWD)")
        pkg_parser.add_argument(
            "--force",
            action="store_true",
            help="Overwrite existing files inside an existing directory",
        )
        pkg_parser.set_defaults(_handler=PackageCommand.handle_create)

        disc_parser = subparsers.add_parser(
            "package:discover",
            help="Rebuild the cached manifest of auto-discovered SwiftPY packages",
        )
        disc_parser.add_argument(
            "--app",
            default=None,
            help="Application ASGI target (defaults to main:app if present)",
        )
        disc_parser.add_argument(
            "--cache-dir",
            default="bootstrap/cache",
            help="Cache directory path (default: 'bootstrap/cache')",
        )
        disc_parser.set_defaults(_handler=PackageCommand.handle_discover)

    @classmethod
    def handle_discover(cls, args: argparse.Namespace) -> None:
        app = try_load_project_app(getattr(args, "app", None))
        root = (
            app.project_root
            if app is not None and app.project_root is not None
            else Path.cwd()
        )
        raw_cache = getattr(args, "cache_dir", None)
        cache_file = (
            (Path(raw_cache) if Path(raw_cache).is_absolute() else root / raw_cache) / "packages.json"
            if raw_cache
            else root / DEFAULT_PACKAGES_CACHE_REL
        )

        try:
            opt_outs = read_dont_discover(
                root,
                app.config if app is not None else None,
            )
        except ConfigurationError as exc:
            sys.stderr.write(f"{_paint('Error:', '31')} {exc}\n")
            raise SystemExit(1) from exc

        manifests = discover_package_manifests(
            project_root=root,
            dont_discover=opt_outs,
            ignore_cache=True,
        )
        dump_manifest_cache(manifests, cache_path=cache_file)

        if not manifests:
            sys.stdout.write("No SwiftPY packages discovered.\n")
            return
        for pkg in manifests:
            sys.stdout.write(
                f"  {_paint('✓', '32')} Discovered Package: {pkg.name} ({pkg.version})\n"
            )

    @classmethod
    def handle_create(cls, args: argparse.Namespace) -> None:
        raw_name = str(args.name).strip()
        if (
            not raw_name
            or "/" in raw_name
            or "\\" in raw_name
            or ".." in raw_name
            or not _PACKAGE_NAME_RE.fullmatch(raw_name)
        ):
            raise SystemExit(
                f"Invalid package name {raw_name!r}. Must start with a letter and contain only [A-Za-z0-9_-]."
            )

        base_parent = Path(args.path) if getattr(args, "path", None) else Path.cwd()
        resolved_base = base_parent.resolve()
        target_dir = base_parent / raw_name
        if target_dir.is_symlink():
            raise SystemExit(
                f"Refusing to scaffold package into symlinked directory at {target_dir}"
            )
        resolved_target = target_dir.resolve()
        if (
            not resolved_target.is_relative_to(resolved_base)
            or resolved_target == resolved_base
        ):
            raise SystemExit(
                f"Invalid package path {raw_name!r}: cannot escape parent directory."
            )

        if (
            target_dir.exists()
            and any(target_dir.iterdir())
            and not getattr(args, "force", False)
        ):
            raise SystemExit(
                f"Directory '{target_dir}' already exists and is not empty. Use --force to overwrite."
            )

        module_name = (
            str(args.module).strip()
            if getattr(args, "module", None)
            else raw_name.replace("-", "_").lower()
        )
        if not _MODULE_NAME_RE.fullmatch(module_name) or keyword.iskeyword(module_name):
            raise SystemExit(
                f"Invalid Python module name {module_name!r}: must be a non-keyword lowercase identifier."
            )

        provider_class = (
            str(args.provider).strip()
            if getattr(args, "provider", None)
            else f"{_pascal_case(module_name)}ServiceProvider"
        )
        if not _PROVIDER_NAME_RE.fullmatch(provider_class) or keyword.iskeyword(provider_class):
            raise SystemExit(f"Invalid ServiceProvider class name {provider_class!r}.")

        with_all = bool(getattr(args, "with_all", False))
        with_config = with_all or bool(getattr(args, "with_config", False))
        with_routes = with_all or bool(getattr(args, "with_routes", False))
        with_views = with_all or bool(getattr(args, "with_views", False))
        with_translations = with_all or bool(getattr(args, "with_translations", False))
        with_migrations = with_all or bool(getattr(args, "with_migrations", False))
        with_assets = with_all or bool(getattr(args, "with_assets", False))
        with_commands = with_all or bool(getattr(args, "with_commands", False))
        with_facade = with_all or bool(getattr(args, "with_facade", False))

        if getattr(args, "interactive", False) and sys.stdin.isatty():
            with_config = _prompt_yes_no("Include configuration file?", default=with_config)
            with_routes = _prompt_yes_no("Include routes?", default=with_routes)
            with_views = _prompt_yes_no("Include views and components?", default=with_views)
            with_translations = _prompt_yes_no("Include translation files?", default=with_translations)
            with_migrations = _prompt_yes_no("Include database migrations?", default=with_migrations)
            with_assets = _prompt_yes_no("Include public assets?", default=with_assets)
            with_commands = _prompt_yes_no("Include console command?", default=with_commands)
            with_facade = _prompt_yes_no("Include facade?", default=with_facade)

        target_dir.mkdir(parents=True, exist_ok=True)
        if target_dir.is_symlink() or target_dir.resolve() != resolved_target:
            raise SystemExit(
                f"Invalid package directory {target_dir}: resolves through a symlink."
            )

        facade_cls = _pascal_case(module_name)
        pkg_prefix = f"src/{module_name}"
        init_exports = [provider_class]
        init_local_imports = [
            f"from {module_name}.service_provider import {provider_class}",
        ]
        if with_facade:
            init_exports.insert(0, facade_cls)
            init_local_imports.append(f"from {module_name}.facade import {facade_cls}")
        init_local_imports.sort()
        init_content = (
            "from __future__ import annotations\n\n"
            + "\n".join(init_local_imports)
            + "\n\n__all__ = ["
            + ", ".join(f'"{name}"' for name in sorted(init_exports))
            + "]\n"
        )

        files: dict[str, str] = {
            ".gitignore": "__pycache__/\n*.py[cod]\n.venv/\ndist/\nbuild/\n.pytest_cache/\n.mypy_cache/\n.ruff_cache/\n",
            "pyproject.toml": _build_pyproject_toml(
                dist_name=raw_name,
                module_name=module_name,
                provider_class=provider_class,
                vendor=str(getattr(args, "vendor", "SwiftPY Developer")),
                with_facade=with_facade,
            ),
            "README.md": f"# {raw_name}\n\nA SwiftPY extension package providing `{provider_class}`.\n",
            f"{pkg_prefix}/__init__.py": init_content,
            f"{pkg_prefix}/py.typed": "",
            f"{pkg_prefix}/service_provider.py": _build_service_provider_py(
                module_name=module_name,
                provider_class=provider_class,
                with_config=with_config,
                with_routes=with_routes,
                with_views=with_views,
                with_translations=with_translations,
                with_migrations=with_migrations,
                with_assets=with_assets,
                with_commands=with_commands,
                with_facade=with_facade,
            ),
            "workbench/main.py": (
                "from __future__ import annotations\n\n"
                "import sys\nfrom pathlib import Path\n\n"
                'sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))\n\n'
                "from swiftpy import Application\n\n"
                f"from {module_name}.service_provider import {provider_class}\n\n"
                f"app = Application(auto_discover_providers=False, providers=[{provider_class}])\n"
                "app.boot()\n"
            ),
            "tests/__init__.py": "",
            "tests/conftest.py": "from __future__ import annotations\n",
            "tests/test_package.py": _build_test_package_py(
                dist_name=raw_name,
                module_name=module_name,
                provider_class=provider_class,
                with_config=with_config,
                with_routes=with_routes,
                with_views=with_views,
                with_translations=with_translations,
                with_commands=with_commands,
                with_facade=with_facade,
            ),
        }

        if with_facade:
            files[f"{pkg_prefix}/facade.py"] = _build_facade_py(module_name)

        if with_config:
            files[f"{pkg_prefix}/config/__init__.py"] = ""
            files[f"{pkg_prefix}/config/{module_name}.py"] = (
                "from __future__ import annotations\n\n"
                "from swiftpy.helpers.helper import env_bool\n\n"
                f'CONFIG = {{\n    "enabled": env_bool("{module_name.upper()}_ENABLED", True),\n}}\n'
            )

        if with_routes:
            files[f"{pkg_prefix}/routes/__init__.py"] = ""
            files[f"{pkg_prefix}/routes/web.py"] = (
                "from __future__ import annotations\n\n"
                "from swiftpy import Request, Response, Router, json_response\n\n"
                "router = Router()\n\n\n"
                f'@router.get("/{module_name}/health")\n'
                "async def health(request: Request) -> Response:\n"
                f'    return json_response({{"package": "{raw_name}", "status": "ok"}})\n'
            )

        if with_views:
            files[f"{pkg_prefix}/views/index.html"] = (
                "<!DOCTYPE html>\n<html><body><h1>{{ title }}</h1></body></html>\n"
            )
            files[f"{pkg_prefix}/views/components/alert.html"] = (
                '<div class="alert">{{ message }}</div>\n'
            )

        if with_translations:
            files[f"{pkg_prefix}/lang/en/messages.json"] = (
                f'{{\n  "welcome": "Welcome to {raw_name}!"\n}}\n'
            )
            files[f"{pkg_prefix}/lang/en.json"] = (
                f'{{\n  "{raw_name}": "{raw_name}"\n}}\n'
            )

        if with_migrations:
            mig_class = f"Create{facade_cls}Table"
            files[f"{pkg_prefix}/database/migrations/__init__.py"] = ""
            files[
                f"{pkg_prefix}/database/migrations/2026_01_01_000000_create_{module_name}_table.py"
            ] = (
                "from __future__ import annotations\n\n"
                "from swiftpy.database.migrations.blueprint import Blueprint\n"
                "from swiftpy.database.migrations.migration import Migration\n"
                "from swiftpy.database.migrations.schema import Schema\n\n\n"
                f"class {mig_class}(Migration):\n"
                "    async def up(self) -> None:\n"
                f'        def _define(table: Blueprint) -> None:\n'
                "            table.id()\n"
                "            table.timestamps()\n\n"
                f'        await Schema.create("{module_name}", _define)\n\n'
                "    async def down(self) -> None:\n"
                f'        await Schema.drop_if_exists("{module_name}")\n'
            )

        if with_assets:
            files[f"{pkg_prefix}/public/app.css"] = (
                f"/* Assets for {raw_name} */\n"
            )

        if with_commands:
            files[f"{pkg_prefix}/commands/__init__.py"] = ""
            files[f"{pkg_prefix}/commands/install_command.py"] = (
                "from __future__ import annotations\n\n"
                "import argparse\n\n"
                "from swiftpy.console.command import Command\n\n\n"
                "class InstallCommand(Command):\n"
                f'    name = "{module_name}:install"\n'
                f'    description = "Install {raw_name} resources"\n\n'
                "    def handle(self, args: argparse.Namespace) -> int:\n"
                f'        self.info("Installed {raw_name}.")\n'
                "        return 0\n"
            )

        for rel_path, content in files.items():
            dest = target_dir / rel_path
            _validate_safe_path(dest, target_dir, resolved_target)
            dest.parent.mkdir(parents=True, exist_ok=True)
            _validate_safe_path(dest, target_dir, resolved_target)
            dest.write_text(content, encoding="utf-8")

        sys.stdout.write(
            f"{_paint('Created SwiftPY package:', '32')} {raw_name} ({target_dir})\n"
        )


__all__ = ["PackageCommand"]
