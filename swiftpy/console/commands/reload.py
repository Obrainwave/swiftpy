"""
Console ``reload`` command orchestrating package reload hooks.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence

from swiftpy.console.command import Command
from swiftpy.console.loader import (
    invoke_console_hook,
    run_cli_command,
    try_load_project_app,
)
from swiftpy.core.packages import PackageRegistry


def _paint(text: str, code: str) -> str:
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        return f"\033[{code}m{text}\033[0m"
    return text


def _command_name_str(target: str | type[Command]) -> str:
    if isinstance(target, str):
        return target.strip()
    return target.validate_command_name()


class ReloadCommand:
    """Invoke package reload commands registered via ``ServiceProvider.reloads()``."""

    @staticmethod
    def register(
        subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
        *,
        cli_runner: Callable[[Sequence[str]], int] | None = None,
    ) -> None:
        parser = subparsers.add_parser(
            "reload",
            help="Reload all registered application and package services",
        )
        parser.add_argument(
            "--app",
            default=None,
            help="Application ASGI target (defaults to main:app if present)",
        )
        def _handle_reload_cmd(parsed: argparse.Namespace) -> None:
            ReloadCommand.handle(parsed, cli_runner=cli_runner)

        parser.set_defaults(_handler=_handle_reload_cmd)

    @classmethod
    def handle(
        cls,
        args: argparse.Namespace,
        *,
        cli_runner: Callable[[Sequence[str]], int] | None = None,
    ) -> None:
        app = try_load_project_app(getattr(args, "app", None))
        registry = app.package_registry if app is not None else PackageRegistry.get_active()
        runner = cli_runner or run_cli_command

        hooks = registry.reload_hooks
        if not hooks:
            sys.stdout.write("No reload commands registered.\n")
            return

        sys.stdout.write("Reloading application services...\n")
        for hook in hooks:
            for cmd in hook.commands:
                cmd_name = _command_name_str(cmd)
                if cmd_name == "reload":
                    raise SystemExit("Refusing recursive reload hook targeting 'reload'.")
                code = invoke_console_hook(
                    cmd,
                    app=app,
                    registry=registry,
                    runner=runner,
                )
                if code != 0:
                    sys.stderr.write(f"  {cmd_name} {_paint('FAIL', '31')}\n")
                    raise SystemExit(code)
                sys.stdout.write(f"  {cmd_name} {_paint('DONE', '32')}\n")


__all__ = ["ReloadCommand"]
