"""
Console ``optimize`` and ``optimize:clear`` commands invoking core caches and package hooks.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from swiftpy.ai.prompts.loader import PromptLoader
from swiftpy.console.command import Command
from swiftpy.console.loader import (
    invoke_console_hook,
    run_cli_command,
    try_load_project_app,
)
from swiftpy.core.config import Config
from swiftpy.core.packages import (
    PackageRegistry,
    clear_manifest_cache,
    discover_package_manifests,
    dump_manifest_cache,
    read_dont_discover,
)


def _paint(text: str, code: str) -> str:
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        return f"\033[{code}m{text}\033[0m"
    return text


def _command_name_str(target: str | type[Command]) -> str:
    if isinstance(target, str):
        return target.strip()
    return target.validate_command_name()


def _parse_except(raw: str | None) -> set[str]:
    if not raw:
        return set()
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


class OptimizeCommand:
    """Console commands for warming and clearing framework and package optimization caches."""

    @staticmethod
    def register(
        subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
        *,
        cli_runner: Callable[[Sequence[str]], int] | None = None,
    ) -> None:
        opt_parser = subparsers.add_parser(
            "optimize",
            help="Cache configuration, prompts, package manifest, and run package optimize hooks",
        )
        opt_parser.add_argument(
            "--app",
            default=None,
            help="Application ASGI target (defaults to main:app if present)",
        )
        opt_parser.add_argument(
            "--cache-dir",
            default="bootstrap/cache",
            help="Cache directory path (default: 'bootstrap/cache')",
        )
        opt_parser.add_argument(
            "--except",
            dest="except_keys",
            default=None,
            help="Comma-separated optimization steps or package hook keys to skip",
        )
        def _handle_optimize_cmd(parsed: argparse.Namespace) -> None:
            OptimizeCommand.handle_optimize(parsed, cli_runner=cli_runner)

        opt_parser.set_defaults(_handler=_handle_optimize_cmd)

        clear_parser = subparsers.add_parser(
            "optimize:clear",
            help="Remove cached configuration, prompts, package manifest, and run package clear hooks",
        )
        clear_parser.add_argument(
            "--app",
            default=None,
            help="Application ASGI target (defaults to main:app if present)",
        )
        clear_parser.add_argument(
            "--cache-dir",
            default="bootstrap/cache",
            help="Cache directory path (default: 'bootstrap/cache')",
        )
        clear_parser.add_argument(
            "--except",
            dest="except_keys",
            default=None,
            help="Comma-separated optimization steps or package hook keys to skip",
        )
        def _handle_clear_cmd(parsed: argparse.Namespace) -> None:
            OptimizeCommand.handle_clear(parsed, cli_runner=cli_runner)

        clear_parser.set_defaults(_handler=_handle_clear_cmd)

    @classmethod
    def handle_optimize(
        cls,
        args: argparse.Namespace,
        *,
        cli_runner: Callable[[Sequence[str]], int] | None = None,
    ) -> None:
        app = try_load_project_app(getattr(args, "app", None))
        root = (
            app.project_root
            if app is not None and app.project_root is not None
            else Path.cwd()
        )
        raw_cache_dir = Path(getattr(args, "cache_dir", "bootstrap/cache"))
        cache_dir = raw_cache_dir if raw_cache_dir.is_absolute() else (root / raw_cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        excluded = _parse_except(getattr(args, "except_keys", None))

        cfg = app.config if app is not None else Config.load(root / "config", ignore_cache=True)
        registry = app.package_registry if app is not None else PackageRegistry.get_active()
        runner = cli_runner or run_cli_command

        sys.stdout.write("Caching framework bootstrap files...\n")
        if "config" not in excluded:
            cfg.dump_cache(cache_path=cache_dir / "config.json")
            sys.stdout.write(f"  config {_paint('DONE', '32')}\n")
        if "prompts" not in excluded:
            prompts_path = cfg.get("ai.prompts.path", "prompts")
            prompt_dir = Path(str(prompts_path))
            if not prompt_dir.is_absolute():
                prompt_dir = root / prompt_dir
            PromptLoader(base_dir=prompt_dir, config=cfg).dump_cache(
                cache_path=cache_dir / "prompts.json"
            )
            sys.stdout.write(f"  prompts {_paint('DONE', '32')}\n")
        if "packages" not in excluded:
            opt_outs = read_dont_discover(root, cfg)
            manifests = discover_package_manifests(
                project_root=root,
                dont_discover=opt_outs,
                ignore_cache=True,
            )
            registry.set_discovered_packages(manifests)
            dump_manifest_cache(
                manifests,
                cache_path=cache_dir / "packages.json",
            )
            sys.stdout.write(f"  packages {_paint('DONE', '32')}\n")

        for hook in registry.optimize_hooks:
            if hook.optimize is None:
                continue
            cmd_name = _command_name_str(hook.optimize)
            if hook.key.lower() in excluded or cmd_name.lower() in excluded:
                continue
            if cmd_name in {"optimize", "optimize:clear"}:
                raise SystemExit(
                    f"Refusing recursive optimize hook targeting '{cmd_name}'."
                )
            code = invoke_console_hook(
                hook.optimize,
                app=app,
                registry=registry,
                runner=runner,
            )
            if code != 0:
                sys.stderr.write(f"  {cmd_name} {_paint('FAIL', '31')}\n")
                raise SystemExit(code)
            sys.stdout.write(f"  {cmd_name} {_paint('DONE', '32')}\n")

    @classmethod
    def handle_clear(
        cls,
        args: argparse.Namespace,
        *,
        cli_runner: Callable[[Sequence[str]], int] | None = None,
    ) -> None:
        app = try_load_project_app(getattr(args, "app", None))
        root = (
            app.project_root
            if app is not None and app.project_root is not None
            else Path.cwd()
        )
        raw_cache_dir = Path(getattr(args, "cache_dir", "bootstrap/cache"))
        cache_dir = raw_cache_dir if raw_cache_dir.is_absolute() else (root / raw_cache_dir)
        excluded = _parse_except(getattr(args, "except_keys", None))

        registry = app.package_registry if app is not None else PackageRegistry.get_active()
        runner = cli_runner or run_cli_command

        sys.stdout.write("Clearing cached bootstrap files...\n")
        if "config" not in excluded:
            Config.clear_cache(cache_dir / "config.json")
            sys.stdout.write(f"  config {_paint('DONE', '32')}\n")
        if "prompts" not in excluded:
            PromptLoader.clear_compiled_cache(cache_dir / "prompts.json")
            sys.stdout.write(f"  prompts {_paint('DONE', '32')}\n")
        if "packages" not in excluded:
            clear_manifest_cache(cache_dir / "packages.json")
            sys.stdout.write(f"  packages {_paint('DONE', '32')}\n")

        for hook in registry.optimize_hooks:
            if hook.clear is None:
                continue
            cmd_name = _command_name_str(hook.clear)
            if hook.key.lower() in excluded or cmd_name.lower() in excluded:
                continue
            if cmd_name in {"optimize", "optimize:clear"}:
                raise SystemExit(
                    f"Refusing recursive optimize:clear hook targeting '{cmd_name}'."
                )
            code = invoke_console_hook(
                hook.clear,
                app=app,
                registry=registry,
                runner=runner,
            )
            if code != 0:
                sys.stderr.write(f"  {cmd_name} {_paint('FAIL', '31')}\n")
                raise SystemExit(code)
            sys.stdout.write(f"  {cmd_name} {_paint('DONE', '32')}\n")


__all__ = ["OptimizeCommand"]
