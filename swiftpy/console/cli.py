from __future__ import annotations

import argparse
import inspect
import logging
import sys
import tomllib
from collections.abc import Callable, Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING

from swiftpy.console.command import Command
from swiftpy.console.commands.about import AboutCommand
from swiftpy.console.commands.cache import CacheCommand
from swiftpy.console.commands.make import MakeCommand
from swiftpy.console.commands.migrate import MigrateCommand
from swiftpy.console.commands.new import NewCommand
from swiftpy.console.commands.optimize import OptimizeCommand
from swiftpy.console.commands.package import PackageCommand
from swiftpy.console.commands.queue import QueueCommand
from swiftpy.console.commands.reload import ReloadCommand
from swiftpy.console.commands.schedule import ScheduleCommand
from swiftpy.console.commands.seed import SeedCommand
from swiftpy.console.commands.start import StartCommand
from swiftpy.console.commands.storage import StorageCommand
from swiftpy.console.commands.vendor_publish import VendorPublishCommand
from swiftpy.console.loader import (
    bind_cli_app,
    get_bound_cli_app,
    run_app_action,
    set_cli_runner,
    try_load_project_app,
)
from swiftpy.core.container import bind_container
from swiftpy.core.packages import console_context

if TYPE_CHECKING:
    from swiftpy.core.application import Application

logger = logging.getLogger("swiftpy.console")


def _get_framework_version() -> str:
    """Return the installed SwiftPY version, falling back to pyproject.toml."""
    try:
        return version("swiftpy-framework")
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


class CLI:
    """
    SwiftPY command line entrypoint.

    Responsible for:
    - Parsing arguments
    - Dispatching built-in and dynamically registered package commands
    - Delegating execution inside ``console_context(True)``
    """

    def __init__(self) -> None:
        self.parser = argparse.ArgumentParser(
            prog="swiftpy",
            description="SwiftPY Framework CLI",
        )
        self.parser.add_argument(
            "-v",
            "--version",
            action="version",
            version=f"%(prog)s {_get_framework_version()}",
        )

        self.subparsers = self.parser.add_subparsers(
            dest="command",
            required=True,
        )

        self._builtin_commands: set[str] = set()
        self._registered_dynamic_commands: set[str] = set()
        self._loaded_app: Application | None = None
        self._register_commands()

    def _register_commands(self) -> None:
        """Register all framework commands."""
        NewCommand.register(self.subparsers)
        StartCommand.register(self.subparsers)
        MigrateCommand.register(self.subparsers)
        SeedCommand.register(self.subparsers)
        MakeCommand.register(self.subparsers)
        QueueCommand.register(self.subparsers)
        ScheduleCommand.register(self.subparsers)
        CacheCommand.register(self.subparsers)
        StorageCommand.register(self.subparsers)
        PackageCommand.register(self.subparsers)
        VendorPublishCommand.register(self.subparsers)
        AboutCommand.register(self.subparsers)
        OptimizeCommand.register(self.subparsers, cli_runner=self._run_nested)
        ReloadCommand.register(self.subparsers, cli_runner=self._run_nested)
        self._builtin_commands = set(self.subparsers.choices.keys())

    def _run_nested(self, argv: Sequence[str]) -> int:
        active_app = self._loaded_app if self._loaded_app is not None else get_bound_cli_app()
        if active_app is not None:
            return self.run_for_app(active_app, list(argv))
        return _run_cli_argv(argv)

    def register_app_commands(self, app: Application) -> None:
        """Register package and application commands bound to ``app.package_registry``."""
        self._loaded_app = app

        def _nested(argv: Sequence[str]) -> int:
            return self.run_for_app(app, list(argv))

        for cmd_cls in app.package_registry.commands:
            if isinstance(cmd_cls, type) and issubclass(cmd_cls, Command):
                cmd_name = cmd_cls.validate_command_name()
                if cmd_name in self._builtin_commands:
                    logger.warning(
                        "Skipping custom command '%s': cannot shadow built-in CLI command.",
                        cmd_name,
                    )
                    continue
                if cmd_name in self._registered_dynamic_commands or cmd_name in self.subparsers.choices:
                    continue
                cmd_inst = cmd_cls(
                    app=app,
                    container=app.container,
                    cli_runner=_nested,
                )
                sub = self.subparsers.add_parser(
                    cmd_name,
                    help=cmd_cls.command_description(),
                )
                cmd_inst.configure(sub)
                sub.set_defaults(
                    _handler=self._make_dynamic_handler(cmd_inst, cmd_cls, app)
                )
                self._registered_dynamic_commands.add(cmd_name)
            elif callable(getattr(cmd_cls, "register", None)):
                before = set(self.subparsers.choices.keys())
                cmd_cls.register(self.subparsers)
                added = set(self.subparsers.choices.keys()) - before
                self._registered_dynamic_commands.update(added)

    @staticmethod
    def _make_dynamic_handler(
        cmd_inst: Command,
        cmd_cls: type[Command],
        app: Application,
    ) -> Callable[[argparse.Namespace], None]:
        def _handler(parsed: argparse.Namespace) -> None:
            if cmd_cls.needs_app_lifespan:

                async def _action() -> None:
                    res = cmd_inst.handle(parsed)
                    if inspect.isawaitable(res):
                        res = await res
                    if res is not None and (isinstance(res, bool) or not isinstance(res, int)):
                        raise TypeError(
                            f"Command '{cmd_cls.validate_command_name()}' handle() must return int or None, "
                            f"got {type(res).__name__}."
                        )
                    if isinstance(res, int) and res != 0:
                        raise SystemExit(res)

                run_app_action(_action, app=app)
                return

            with bind_container(app.container):
                code = cmd_inst.execute(parsed)
            if code != 0:
                raise SystemExit(code)

        return _handler

    def _maybe_load_dynamic_commands(self, argv: Sequence[str]) -> None:
        if any(tok in {"-v", "--version"} for tok in argv):
            return
        first_cmd = next((tok for tok in argv if not tok.startswith("-")), None)
        wants_help = any(tok in {"-h", "--help"} for tok in argv)
        if first_cmd is not None and first_cmd in self._builtin_commands:
            return
        if first_cmd is None and not wants_help:
            return
        app = try_load_project_app(None)
        if app is not None:
            self.register_app_commands(app)

    def run_for_app(self, app: Application, args: list[str] | None = None) -> int:
        """Execute a CLI command sequence bound directly to ``app``."""
        argv = list(sys.argv[1:] if args is None else args)
        with console_context(True), bind_container(app.container), bind_cli_app(app):
            self.register_app_commands(app)
            try:
                parsed_args = self.parser.parse_args(argv)
                handler = getattr(parsed_args, "_handler", None)
                if handler is None:
                    self.parser.print_help()
                    return 0
                handler(parsed_args)
            except SystemExit as exc:
                if exc.code is None:
                    return 0
                return exc.code if isinstance(exc.code, int) else 1
            return 0

    def run(self, args: list[str] | None = None) -> None:
        """Parse arguments and dispatch."""
        argv = list(sys.argv[1:] if args is None else args)
        with console_context(True):
            self._maybe_load_dynamic_commands(argv)
            parsed_args = self.parser.parse_args(argv)

            handler = getattr(parsed_args, "_handler", None)

            if handler is None:
                self.parser.print_help()
                return

            handler(parsed_args)


def _run_cli_argv(argv: Sequence[str]) -> int:
    try:
        CLI().run(list(argv))
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 1
    return 0


set_cli_runner(_run_cli_argv)


def main() -> None:
    CLI().run(sys.argv[1:])


if __name__ == "__main__":
    main()
