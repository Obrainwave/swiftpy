from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import importlib
import inspect
import logging
import sys
import tomllib
from collections.abc import Awaitable, Callable, Coroutine, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as dist_version
from pathlib import Path
from typing import Any

from swiftpy.console.command import Command
from swiftpy.core.application import Application
from swiftpy.core.config import ConfigurationError
from swiftpy.core.container import bind_container
from swiftpy.core.packages import PackageRegistry, console_context
from swiftpy.support.defer import deferred_scope

logger = logging.getLogger("swiftpy.console")
_cli_runner_impl: Callable[[Sequence[str]], int] | None = None
_bound_cli_app_var: ContextVar[Application | None] = ContextVar(
    "_swiftpy_bound_cli_app", default=None
)


@contextmanager
def bind_cli_app(app: Application) -> Generator[None, None, None]:
    """Bind an explicit in-memory ``Application`` for CLI command dispatch."""
    token = _bound_cli_app_var.set(app)
    try:
        yield
    finally:
        _bound_cli_app_var.reset(token)


def get_bound_cli_app() -> Application | None:
    """Return the explicitly bound CLI ``Application``, if any."""
    return _bound_cli_app_var.get()


def set_cli_runner(runner: Callable[[Sequence[str]], int] | None) -> None:
    """Register the CLI dispatcher callback for nested command invocations."""
    global _cli_runner_impl
    _cli_runner_impl = runner


def run_cli_command(argv: Sequence[str]) -> int:
    """Invoke a registered CLI command via the active CLI dispatcher."""
    if _cli_runner_impl is None:
        raise RuntimeError("CLI runner is not registered.")
    return _cli_runner_impl(argv)


def get_framework_version() -> str:
    """Return the installed SwiftPY version, falling back to pyproject.toml."""
    try:
        return dist_version("swiftpy-framework")
    except PackageNotFoundError:
        pyproject_path = Path(__file__).resolve().parents[2] / "pyproject.toml"
        if pyproject_path.is_file():
            try:
                with pyproject_path.open("rb") as handle:
                    data = tomllib.load(handle)
                project = data.get("project")
                if isinstance(project, dict):
                    pkg_version = project.get("version")
                    if isinstance(pkg_version, str) and pkg_version:
                        return pkg_version
            except (OSError, tomllib.TOMLDecodeError):
                pass
        return "unknown"


def ensure_project_in_sys_path(project_root: str | Path | None = None) -> str:
    """Ensure the project root directory is at the front of `sys.path`."""
    root = str(Path.cwd() if project_root is None else Path(project_root))
    if sys.path and sys.path[0] == root:
        return root
    while root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)
    return root


def load_application(target: str = "main:app", *, boot: bool = True) -> Application:
    """Import `module:attribute` from the current project and return the Application."""
    module_name, _, attribute = target.partition(":")
    ensure_project_in_sys_path()
    root = Path.cwd().resolve()
    existing = sys.modules.get(module_name)
    if existing is not None and _project_target_exists(target, root):
        mod_file = getattr(existing, "__file__", None)
        if mod_file is not None:
            try:
                is_local = Path(mod_file).resolve().is_relative_to(root)
            except OSError:
                is_local = False
            if not is_local:
                top_pkg = module_name.split(".", 1)[0]
                for key in list(sys.modules):
                    if key == top_pkg or key.startswith(f"{top_pkg}."):
                        sys.modules.pop(key, None)
    importlib.invalidate_caches()

    with console_context(True):
        module = importlib.import_module(module_name)
        app = getattr(module, attribute or "app")
        if not isinstance(app, Application):
            raise TypeError(f"{target!r} is not a SwiftPY Application")
        if boot and not app._booted:
            app.boot()
        return app


def load_optional_app(
    app_target: str | None,
    *,
    loader: Callable[[str], Application] | None = None,
) -> Application | None:
    """Load the optional ``module:attribute`` application target or exit cleanly on failure."""
    if not app_target:
        return None
    resolve_app = loader or load_application
    try:
        return resolve_app(app_target)
    except (
        ImportError,
        AttributeError,
        TypeError,
        ConfigurationError,
        OSError,
        ValueError,
        RuntimeError,
        SyntaxError,
    ) as exc:
        logger.error("Could not boot application target '%s': %s", app_target, exc)
        raise SystemExit(1) from exc


def _project_target_exists(target: str, project_root: Path | None = None) -> bool:
    root = project_root if project_root is not None else Path.cwd()
    module_name, _, _ = target.partition(":")
    rel_parts = module_name.split(".")
    py_candidate = root.joinpath(*rel_parts[:-1], f"{rel_parts[-1]}.py")
    pkg_candidate = root.joinpath(*rel_parts, "__init__.py")
    return py_candidate.is_file() or pkg_candidate.is_file()


def try_load_project_app(
    app_target: str | None,
    *,
    default_target: str = "main:app",
    loader: Callable[[str], Application] | None = None,
) -> Application | None:
    """
    Load an explicit ``--app`` target (exiting on error) or auto-load ``main:app``
    when present in the working directory, returning ``None`` outside project roots.
    """
    if app_target:
        return load_optional_app(app_target, loader=loader)
    bound = _bound_cli_app_var.get()
    if bound is not None:
        return bound
    if not _project_target_exists(default_target):
        return None
    return load_optional_app(default_target, loader=loader)


def run_coroutine[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run an async coroutine synchronously, safely handling active event loops."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro).result()


def run_app_action(
    action: Callable[[], Awaitable[None]],
    *,
    app: Application | None = None,
    cleanup: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Execute an async CLI action inside optional Application startup/container/shutdown."""

    async def _execute() -> None:
        if app is not None:
            await app.startup()
        try:
            with console_context(True):
                if app is not None:
                    with bind_container(app.container):
                        async with deferred_scope():
                            await action()
                else:
                    async with deferred_scope():
                        await action()
        finally:
            if cleanup is not None:
                await cleanup()
            if app is not None:
                await app.shutdown()

    run_coroutine(_execute())


def invoke_console_hook(
    target: str | type[Command],
    *,
    app: Application | None,
    registry: PackageRegistry,
    runner: Callable[[Sequence[str]], int],
) -> int:
    """Invoke a package optimize/reload hook command, honoring ``needs_app_lifespan``."""
    cmd_name = target.strip() if isinstance(target, str) else target.validate_command_name()
    matched_cls: type[Command] | None = None
    for cmd_cls in registry.commands:
        if (
            isinstance(cmd_cls, type)
            and issubclass(cmd_cls, Command)
            and cmd_cls.validate_command_name() == cmd_name
        ):
            matched_cls = cmd_cls
            break

    if matched_cls is not None:
        inst = matched_cls(
            app=app,
            container=app.container if app is not None else None,
            cli_runner=runner,
        )
        parser = argparse.ArgumentParser(prog=cmd_name)
        inst.configure(parser)
        parsed = parser.parse_args([])
        if matched_cls.needs_app_lifespan:
            exit_code = 0

            async def _lifespan_action() -> None:
                nonlocal exit_code
                raw_res = inst.handle(parsed)
                if inspect.isawaitable(raw_res):
                    raw_res = await raw_res
                if raw_res is None:
                    exit_code = 0
                elif isinstance(raw_res, bool) or not isinstance(raw_res, int):
                    raise TypeError(
                        f"Command '{cmd_name}' handle() must return int or None, "
                        f"got {type(raw_res).__name__}."
                    )
                else:
                    exit_code = raw_res

            if app is not None:
                with bind_cli_app(app):
                    run_app_action(_lifespan_action, app=app)
            else:
                run_app_action(_lifespan_action, app=None)
            return exit_code

        with console_context(True):
            if app is not None:
                with bind_container(app.container), bind_cli_app(app):
                    return inst.execute(parsed)
            return inst.execute(parsed)

    if app is not None:
        with bind_cli_app(app):
            return runner([cmd_name])
    return runner([cmd_name])


__all__ = [
    "bind_cli_app",
    "ensure_project_in_sys_path",
    "get_bound_cli_app",
    "get_framework_version",
    "invoke_console_hook",
    "load_application",
    "load_optional_app",
    "run_app_action",
    "run_cli_command",
    "run_coroutine",
    "set_cli_runner",
    "try_load_project_app",
]
