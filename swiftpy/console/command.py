"""
Base console Command abstraction for SwiftPY and third-party packages.
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import inspect
import os
import re
import sys
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from typing import TYPE_CHECKING, Any, ClassVar, TextIO

if TYPE_CHECKING:
    from swiftpy.core.application import Application
    from swiftpy.core.container import Container

_COMMAND_NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:[:._-][a-z0-9]+)*$")


def _run_coro_sync[T](coro: Coroutine[Any, Any, T]) -> T:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro).result()


class Command(ABC):
    """
    Base class for custom application and package console commands.

    Subclasses define ``name`` (for example ``"courier:install"``) and implement
    ``handle(self, args) -> int | None`` (synchronous or ``async def``).
    """

    name: ClassVar[str]
    description: ClassVar[str] = ""
    help: ClassVar[str] = ""
    needs_app_lifespan: ClassVar[bool] = False

    def __init__(
        self,
        *,
        app: Application | None = None,
        container: Container | None = None,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
        cli_runner: Callable[[Sequence[str]], int] | None = None,
    ) -> None:
        self.app: Application | None = app
        self.container: Container | None = (
            container if container is not None else (app.container if app is not None else None)
        )
        self._stdout = stdout
        self._stderr = stderr
        self._cli_runner = cli_runner

    @classmethod
    def validate_command_name(cls) -> str:
        """Validate and return the command's declared CLI ``name``."""
        raw = getattr(cls, "name", None)
        if not isinstance(raw, str) or not _COMMAND_NAME_RE.fullmatch(raw.strip()):
            raise ValueError(
                f"Invalid command name {raw!r} on {cls.__name__}: "
                "must start with a lowercase letter and contain only [a-z0-9:._-]."
            )
        return raw.strip()

    @classmethod
    def command_description(cls) -> str:
        """Return CLI summary description for help output."""
        return (cls.description or cls.help or "").strip()

    def configure(self, parser: argparse.ArgumentParser) -> None:
        """Optional hook to attach positional arguments and flags to ``parser``."""
        return

    @abstractmethod
    def handle(self, args: argparse.Namespace) -> int | None | Awaitable[int | None]:
        """Execute the command logic synchronously or asynchronously."""

    def _out_stream(self) -> TextIO:
        return self._stdout if self._stdout is not None else sys.stdout

    def _err_stream(self) -> TextIO:
        return self._stderr if self._stderr is not None else sys.stderr

    @staticmethod
    def _paint(text: str, code: str, stream: TextIO) -> str:
        isatty = getattr(stream, "isatty", None)
        if callable(isatty) and isatty() and "NO_COLOR" not in os.environ:
            return f"\033[{code}m{text}\033[0m"
        return text

    def line(self, message: str = "") -> None:
        """Write a plain line to stdout."""
        stream = self._out_stream()
        stream.write(f"{message}\n")

    def info(self, message: str) -> None:
        """Write an informational message to stdout."""
        stream = self._out_stream()
        stream.write(f"{self._paint(message, '32', stream)}\n")

    def warn(self, message: str) -> None:
        """Write a warning message to stdout."""
        stream = self._out_stream()
        stream.write(f"{self._paint(message, '33', stream)}\n")

    def error(self, message: str) -> None:
        """Write an error message to stderr."""
        stream = self._err_stream()
        stream.write(f"{self._paint(message, '31', stream)}\n")

    def call(
        self,
        command: str | type[Command],
        argv: Sequence[str] = (),
    ) -> int:
        """Invoke another registered CLI command synchronously and return its exit code."""
        target = command if isinstance(command, str) else command.validate_command_name()
        if not isinstance(target, str) or not target.strip():
            raise ValueError("Target command name must be a non-empty string.")
        args_list = [target.strip(), *argv]
        if self._cli_runner is not None:
            return self._cli_runner(args_list)
        raise RuntimeError(
            f"Cannot invoke sub-command '{target}': Command was constructed without a CLI runner."
        )

    async def acall(
        self,
        command: str | type[Command],
        argv: Sequence[str] = (),
    ) -> int:
        """Invoke another registered CLI command from an async handler off the loop."""
        return await asyncio.to_thread(self.call, command, list(argv))

    def execute(self, args: argparse.Namespace) -> int:
        """Run ``handle(args)`` (awaiting if async) and normalize the integer exit code."""
        result = self.handle(args)
        resolved: int | None
        if inspect.isawaitable(result):

            async def _await_result() -> int | None:
                raw_value: object = await result
                if raw_value is None:
                    return None
                if isinstance(raw_value, bool) or not isinstance(raw_value, int):
                    raise TypeError(
                        f"Command '{self.validate_command_name()}' handle() must return int or None, "
                        f"got {type(raw_value).__name__}."
                    )
                return raw_value

            resolved = _run_coro_sync(_await_result())
        else:
            resolved = result
        if resolved is None:
            return 0
        if isinstance(resolved, bool) or not isinstance(resolved, int):
            raise TypeError(
                f"Command '{self.validate_command_name()}' handle() must return int or None, "
                f"got {type(resolved).__name__}."
            )
        return resolved


__all__ = ["Command"]
