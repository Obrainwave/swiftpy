# Package Development

## Introduction

Packages are the primary way to bundle reusable features, integrations, routes, views, translations, migrations, and console commands for SwiftPY applications.

Some packages are standalone Python libraries that work in any Python project and are added as standard dependencies in `pyproject.toml`. Other packages are built specifically for **SwiftPY**, providing a `ServiceProvider`, configuration files, routes, views, components, translations, migrations, public assets, and CLI commands. This guide covers SwiftPY-specific package development.

```python
from swiftpy import (
    AboutCommand,
    Command,
    PackageTestCase,
    ServiceProvider,
    Translator,
    ViewComponent,
    atrans,
    trans,
)
```

### Facades & Package Testing (`PackageTestCase`)

In application code, resolving services via dependency injection or container-backed facades works seamlessly because the full `Application` kernel is booted. When developing a package in its own repository, use **`PackageTestCase`** (`from swiftpy import PackageTestCase` or `from swiftpy.testing import PackageTestCase`) to boot an isolated test `Application` wired with your package's service providers, temporary `project_root`, environment overrides, and test routes:

```python
from __future__ import annotations

from collections.abc import Sequence

from swiftpy import Application, ServiceProvider
from swiftpy.testing import PackageTestCase

from my_package.service_provider import CourierServiceProvider


class TestCourierPackage(PackageTestCase):
    def get_package_providers(
        self, app: Application | None = None
    ) -> Sequence[type[ServiceProvider]]:
        return (CourierServiceProvider,)

    def define_environment(self, app: Application) -> None:
        app.config.set("courier.driver", "sandbox")

    async def test_package_route_responds(self) -> None:
        async with self:
            res = await self.get("/courier/health")
            res.assert_ok()
```

---

## Creating a Package (`swiftpy package`)

Scaffold a PEP 621 Python package skeleton (`hatchling` + `src/` layout + `py.typed` + `workbench/main.py` + `PackageTestCase` test suite) using the **`swiftpy package`** command:

```bash
swiftpy package swiftpy-courier --with-all
```

Or pick specific resources cleanly via flags (or add `--interactive` / `-i` to answer prompts):

```bash
swiftpy package swiftpy-courier \
    --vendor "Jane Doe" \
    --with-config \
    --with-routes \
    --with-views \
    --with-translations \
    --with-migrations \
    --with-assets \
    --with-commands \
    --with-facade
```

Generated structure:

```text
swiftpy-courier/
├── pyproject.toml                 # Hatchling build, PEP 621 swiftpy.providers entry point, mypy strict, ruff
├── README.md
├── src/swiftpy_courier/
│   ├── __init__.py
│   ├── py.typed                   # PEP 561 static typing marker
│   ├── service_provider.py        # Subclasses ServiceProvider with resource hooks
│   ├── facade.py                  # [--with-facade] container-backed static facade
│   ├── config/swiftpy_courier.py  # [--with-config] CONFIG dict
│   ├── routes/web.py              # [--with-routes] Router module
│   ├── views/                     # [--with-views] HTML templates & components/
│   ├── lang/                      # [--with-translations] JSON translation catalogs
│   ├── database/migrations/       # [--with-migrations] Migration files
│   ├── public/                    # [--with-assets] CSS/JS/image assets
│   └── commands/                  # [--with-commands] Console Command subclass
├── workbench/
│   └── main.py                    # Local SwiftPY app for testing the package live
└── tests/
    ├── conftest.py
    └── test_package.py            # Uses PackageTestCase
```

---

## Package Discovery

SwiftPY discovers installed third-party packages automatically via standard PEP 621 entry points (`importlib.metadata`) declared in your package's `pyproject.toml`:

```toml
[project.entry-points."swiftpy.providers"]
courier = "swiftpy_courier.service_provider:CourierServiceProvider"

[project.entry-points."swiftpy.aliases"]
Courier = "swiftpy_courier.facade:Courier"
```

When an application boots (`Application()`), SwiftPY loads:
1. `FrameworkServiceProvider`
2. Discovered third-party package providers (sorted deterministically by normalized package name)
3. Local application providers under `app/providers/` (`AppServiceProvider` first)
4. Any explicit `providers=[...]` passed to `Application(...)`

This ensures package defaults are registered **before** your application providers, allowing your application to override package bindings, views, or config values cleanly. Discovered aliases can be resolved dynamically with optional runtime type checking via `app.resolve_alias("Courier")` or `app.resolve_alias("Courier", MyFacadeType)`.

### Opting Out of Package Discovery (`dont-discover`)

Application consumers can disable auto-discovery for specific packages (using PEP 503 normalized names) in `pyproject.toml`:

```toml
[tool.swiftpy]
dont-discover = [
    "swiftpy-debugbar",
]
```

Disable discovery for **all** third-party packages with `"*"`:

```toml
[tool.swiftpy]
dont-discover = ["*"]
```

You can also configure opt-outs in `config/app.py` (`"dont_discover": [...]`), via `Application(dont_discover=[...], auto_discover_packages=...)`, and rebuild the manifest cache anytime using:

```bash
swiftpy package:discover
```

---

## Service Providers

A package's `ServiceProvider` (`from swiftpy import ServiceProvider`) connects your package to SwiftPY's container and application lifecycle. All lifecycle methods (`register`, `boot`, `startup`, `shutdown`) have safe defaults—implement only what your package needs:

```python
from __future__ import annotations

from pathlib import Path

from swiftpy import ServiceProvider

PACKAGE_ROOT = Path(__file__).resolve().parent


class CourierServiceProvider(ServiceProvider):
    def register(self) -> None:
        self.merge_config_from(PACKAGE_ROOT / "config" / "courier.py", "courier")

    def boot(self) -> None:
        self.load_routes_from(PACKAGE_ROOT / "routes" / "web.py")
        self.load_views_from(PACKAGE_ROOT / "views", "courier")
        self.load_translations_from(PACKAGE_ROOT / "lang", "courier")
```

Inside any provider method, `self.app` gives access to the bound `Application` (including `self.app.config_path()`, `self.app.database_path()`, `self.app.lang_path()`, `self.app.views_path()`, `self.app.public_path()`, `self.app.resource_path()`, and `self.app.running_in_console()`).

---

## Resources

### Configuration

Allow application users to publish your package's configuration file into their `config/` directory by registering it in `boot()`:

```python
def boot(self) -> None:
    self.publishes(
        {PACKAGE_ROOT / "config" / "courier.py": self.app.config_path("courier.py")},
        "courier-config",
    )
```

Once published (`swiftpy vendor:publish --tag=courier-config`), users read options through `config("courier.option")` or `app.config.get("courier.option")`.

> [!WARNING]
> Do not put functions, lambdas, or closures inside `CONFIG` dictionaries. `Config.dump_cache()` (`swiftpy cache:build` / `swiftpy optimize`) raises `ConfigurationError` when any configuration value is callable because closures cannot be serialized to JSON.

#### Default Package Configuration (`merge_config_from`)

Merge your package's defaults with the user's published config inside `register()` so users only need to specify options they want to override:

```python
def register(self) -> None:
    self.merge_config_from(PACKAGE_ROOT / "config" / "courier.py", "courier")
```

`merge_config_from()` skips automatically when `bootstrap/cache/config.json` is active, evaluates `env()` / `env_bool()` inside the package config file against the application's `.env`, and merges top-level keys (giving application values precedence). Pass `deep=True` if you explicitly want recursive nested dictionary merging.

---

### Routes

Load package routes using `load_routes_from()` inside `boot()`:

```python
def boot(self) -> None:
    self.load_routes_from(PACKAGE_ROOT / "routes" / "web.py")
```

`load_routes_from()` supports:
- A Python module defining `router = Router()` (with optional `prefix="..."` and `middleware=[...]`).
- A Python module defining `def register(app: Application): ...` or `def register_routes(router: Router): ...`.
- A `Router` instance passed directly.

If `app.routes_are_cached()` is `True`, `load_routes_from()` is skipped automatically.

---

### Migrations

Register your package's migration directory using `publishes_migrations()` inside `boot()`:

```python
def boot(self) -> None:
    self.publishes_migrations(
        {PACKAGE_ROOT / "database" / "migrations": self.app.database_path("migrations")},
        "courier-migrations",
    )
```

Because SwiftPY's `Migrator` enforces strict chronological migration ordering (rejecting unapplied migrations with timestamps older than already-applied migrations), `swiftpy vendor:publish` strips source timestamps and stamps published files with strictly monotonic UTC `YYYY_MM_DD_HHMMSS` prefixes newer than all existing migrations in the destination directory. Re-running `vendor:publish` skips already-published migration slugs idempotently unless `--force` is passed.

*(Optional runtime alternative: `self.load_migrations_from(PACKAGE_ROOT / "database" / "migrations")` registers an extra migration directory directly with `swiftpy migrate` when you do not wish to publish migrations into the host app.)*

---

### Language Files & Localization

SwiftPY provides a zero-dependency, async-safe `Translator` (`swiftpy.translation`) registered automatically by `FrameworkServiceProvider` and exposed through `trans()`, `__()`, `trans_choice()`, and async off-loop `atrans()` / `atrans_choice()` (`from swiftpy import __, atrans, atrans_choice, trans, trans_choice`). In production (`app.debug = False`), `Translator` preloads translation catalogs off-loop during application startup and serves both cached hits and negative misses without per-request filesystem `stat()` calls.

#### Namespaced Package Translations

Register your package's `lang/` directory in `boot()`:

```python
def boot(self) -> None:
    self.load_translations_from(PACKAGE_ROOT / "lang", "courier")
```

Given `lang/en/messages.json`:

```json
{
  "welcome": "Welcome to Courier, :name!"
}
```

Retrieve localized strings using the `package::group.key` convention (use `await atrans(...)` / `await translator.aget(...)` inside async handlers when loading uncached JSON catalogs off the event loop):

```python
from swiftpy import atrans, trans

greeting = trans("courier::messages.welcome", {"name": "Ada"})
async_greeting = await atrans("courier::messages.welcome", {"name": "Ada"})
```

#### Flat JSON Translations

Register flat `<locale>.json` files (e.g. `lang/fr.json` with `{"I love programming.": "J'aime programmer."}`):

```python
def boot(self) -> None:
    self.load_json_translations_from(PACKAGE_ROOT / "lang")
```

#### Publishing & Scoping Locales Safely

Allow users to customize package translations in `lang/vendor/<namespace>/`:

```python
def boot(self) -> None:
    self.load_translations_from(PACKAGE_ROOT / "lang", "courier")
    self.publishes(
        {PACKAGE_ROOT / "lang": self.app.lang_path("vendor/courier")},
        "courier-lang",
    )
```

Application files in `lang/vendor/courier/<locale>/<group>.json` automatically take priority over package defaults. For per-request locale overrides in async handlers, always use the `ContextVar`-isolated `with translator.with_locale("fr"):` context manager rather than mutating global defaults.

---

### Views

Register package HTML view templates under a namespace inside `boot()`:

```python
def boot(self) -> None:
    self.load_views_from(PACKAGE_ROOT / "views", "courier")
```

Render package views using the `namespace::template` convention:

```python
from swiftpy import Request, View, view

@app.get("/dashboard")
async def dashboard(request: Request) -> View:
    return view("courier::dashboard", {"title": "Courier"})
```

#### Overriding & Publishing Package Views

`load_views_from()` automatically checks the application's override directories (`views/vendor/courier/` and `resources/views/vendor/courier/`) **before** falling back to the package's `views/` directory. Pair it with `publishes()` so users can export views for customization:

```python
def boot(self) -> None:
    self.load_views_from(PACKAGE_ROOT / "views", "courier")
    self.publishes(
        {PACKAGE_ROOT / "views": self.app.views_path("vendor/courier")},
        "courier-views",
    )
```

---

### View Components

SwiftPY supports class-based, namespace-autoloaded, and anonymous HTML components via `ViewComponent` and `ViewEngine`:

```python
# src/my_package/components/alert.py
from __future__ import annotations

from swiftpy import View, ViewComponent, view


class AlertComponent(ViewComponent):
    def __init__(self, type: str = "info", message: str = "") -> None:
        self.type = type
        self.message = message

    def render(self) -> View:
        return view("courier::components.alert")
```

Register explicit aliases or batch-prefix components in `boot()`:

```python
from swiftpy.views import ViewEngine

def boot(self) -> None:
    engine = self.app.container.resolve(ViewEngine)
    engine.component("package-alert", AlertComponent)
    # Or batch register prefixed aliases (e.g. "courier-alert"):
    self.load_view_components_as("courier", {"alert": AlertComponent})
```

#### Autoloading Component Namespaces

Register a Python package prefix for on-demand component autoloading (restricted strictly beneath the registered prefix):

```python
def boot(self) -> None:
    engine = self.app.container.resolve(ViewEngine)
    engine.component_namespace("nightshade.views.components", "nightshade")
```

Rendering `nightshade::color-picker` resolves `nightshade.views.components.color_picker.ColorPicker` (or `nightshade.views.components.ColorPicker`) automatically, and dotted paths such as `nightshade::forms.date-input` resolve subdirectories cleanly.

#### Anonymous Components & Rendering in Templates

Templates placed inside your package view directory's `components/` folder (for example `views/components/alert.html`) are rendered automatically via `courier::alert` (checking `views/vendor/courier/components/alert.html` first). Inside Jinja2 templates (`[views]` extra), render any component safely with the built-in `component(...)` helper, or render programmatically via `await engine.render_component(...)` (note: returning a `View` from `ViewComponent.render()` preserves HTML autoescaping, whereas returning a raw `str` is treated as trusted HTML that must already escape untrusted values):

```html
{{ component("package-alert", type="warning", message=notice, slot="Extra details") }}
```

---

### `"About"` Console Command

Push package version or driver diagnostics into `swiftpy about` inside `boot()`:

```python
from swiftpy import AboutCommand

def boot(self) -> None:
    AboutCommand.add("Courier", lambda: {"Version": "1.0.0", "Driver": "smtp"})
```

Run `swiftpy about`, filter sections with `--only="Courier"`, or emit machine-readable output with `--json`. Sensitive key names (`secret`, `password`, `token`, `api_key`, etc.) are automatically redacted.

---

## Commands

### Package Console Commands (`Command` & `running_in_console`)

Subclass `Command` (`from swiftpy import Command`) to create synchronous or asynchronous CLI commands:

```python
from __future__ import annotations

import argparse

from swiftpy import Command


class InstallCommand(Command):
    name = "courier:install"
    description = "Publish Courier configuration and run initial setup"

    def configure(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--force", action="store_true")

    def handle(self, args: argparse.Namespace) -> int:
        extra = ["--force"] if getattr(args, "force", False) else []
        self.call("vendor:publish", ["--tag", "courier-config", *extra])
        self.info("Courier installed successfully.")
        return 0
```

Register commands conditionally when running in the CLI console:

```python
def boot(self) -> None:
    if self.app.running_in_console():
        self.commands([InstallCommand])
```

### Optimize Commands (`optimize`, `optimize:clear`)

Register package-specific cache warming and clearing commands to run alongside `swiftpy optimize` and `swiftpy optimize:clear`:

```python
def boot(self) -> None:
    if self.app.running_in_console():
        self.optimizes(
            optimize="courier:optimize",
            clear="courier:clear-optimizations",
        )
```

`swiftpy optimize` writes `bootstrap/cache/config.json`, `prompts.json`, and `packages.json` and runs each registered `optimize` hook; `swiftpy optimize:clear` clears all cached bootstrap files and runs each `clear` hook. Pass `--except config,prompts` to skip specific steps.

### Reload Commands (`reload`)

Register service reload commands to run when `swiftpy reload` is executed:

```python
def boot(self) -> None:
    if self.app.running_in_console():
        self.reloads("courier:reload")
```

---

## Public Assets & Publishing File Groups

Publish JavaScript, CSS, images, configs, views, translations, and migrations using group tags so users can publish categories independently:

```python
def boot(self) -> None:
    self.publishes(
        {PACKAGE_ROOT / "config" / "courier.py": self.app.config_path("courier.py")},
        "courier-config",
    )
    self.publishes(
        {PACKAGE_ROOT / "public": self.app.public_path("vendor/courier")},
        ["public", "courier-assets"],
    )
    self.publishes_migrations(
        {PACKAGE_ROOT / "database" / "migrations": self.app.database_path("migrations")},
        "courier-migrations",
    )
```

Users publish selectively via `swiftpy vendor:publish`:

```bash
# List available providers and tags
swiftpy vendor:publish --list

# Publish a specific tag (overwrite existing assets with --force)
swiftpy vendor:publish --tag=courier-config
swiftpy vendor:publish --tag=public --force

# Publish only files that already exist in the project
swiftpy vendor:publish --tag=courier-assets --existing

# Publish everything registered by a specific provider (or all providers)
swiftpy vendor:publish --provider="swiftpy_courier.service_provider:CourierServiceProvider"
swiftpy vendor:publish --all
```

---

## Important Defaults & Production Safeguards

1. **Multi-Application Isolation:** `PackageRegistry`, `Translator`, and `ViewEngine` are container-scoped singletons per `Application`. Running multiple `Application` instances concurrently in tests or ASGI processes never cross-contaminates publishables, `AboutCommand` sections, view namespaces, or translation catalogs.
2. **Containment & Symlink Hardening:** `swiftpy vendor:publish` and `swiftpy package` reject paths traversing outside `project_root`, refuse symlinks along destination/ancestor chains, exclude `__pycache__`/`.pyc` artifacts, and never overwrite `.env`.
3. **Strict Autoloading Prefix Containment:** `ViewEngine.component_namespace()` validates namespace and module segments strictly, refuses private `_`-prefixed modules, and only returns concrete subclasses of `ViewComponent`.
4. **Concurrency-Safe Localization:** Always use `with translator.with_locale(loc):` inside async request paths so concurrent requests never overwrite each other's active locale.

---

## Next Step

Review the full [Developer CLI & Testing Guide](2026-11-19-cli-and-testing.md) or [Core Kernel, Lifecycle, Config & DI Container](2026-11-15-core-application-di-and-config.md) to integrate your package cleanly with SwiftPY's CLI, DI container, and testing harness.
