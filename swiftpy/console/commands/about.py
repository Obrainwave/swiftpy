"""
Console ``about`` command and ``AboutCommand.add()`` extension hook.
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import platform
import re
import sys
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from swiftpy.console.loader import (
    get_framework_version,
    run_coroutine,
    try_load_project_app,
)
from swiftpy.core.config import Config
from swiftpy.core.container import bind_container
from swiftpy.core.packages import PackageRegistry, is_running_in_console
from swiftpy.translation.translator import Translator

if TYPE_CHECKING:
    from swiftpy.core.application import Application

_SENSITIVE_KEY_RE = re.compile(
    r"(password|passphrase|secret|token|pepper|credential|authorization|cookie|"
    r"(?:private|api|access|auth|signing|encryption|app|session)[_\s-]?key|\bdsn\b)",
    re.IGNORECASE,
)
_URL_CREDENTIALS_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)([^/@\s]+)@")


def _scrub_url_credentials(text: str) -> str:
    return _URL_CREDENTIALS_RE.sub(r"\1[REDACTED]@", text)


def _paint(text: str, code: str) -> str:
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        return f"\033[{code}m{text}\033[0m"
    return text


def _sanitize_custom_value(value: Any) -> Any:
    if isinstance(value, str):
        return _scrub_url_credentials(value)
    if isinstance(value, Mapping):
        return _sanitize_custom_mapping(value)
    if isinstance(value, list):
        return [_sanitize_custom_value(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_custom_value(item) for item in value]
    if isinstance(value, set):
        return [_sanitize_custom_value(item) for item in sorted(value, key=str)]
    return value


def _sanitize_custom_mapping(raw: Mapping[str, Any]) -> dict[str, Any]:
    sanitized: dict[str, Any] = {}
    for raw_k, raw_v in raw.items():
        key = raw_k
        if _SENSITIVE_KEY_RE.search(key):
            sanitized[key] = "[REDACTED]"
        else:
            sanitized[key] = _sanitize_custom_value(raw_v)
    return sanitized


def _format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "ENABLED" if value else "DISABLED"
    if value is None or value == "":
        return "-"
    return str(value)


class AboutCommand:
    """Display application environment, driver, cache, and package metadata."""

    @classmethod
    def add(
        cls,
        section: str,
        data: Mapping[str, Any]
        | Callable[[], Mapping[str, Any] | Awaitable[Mapping[str, Any]]],
    ) -> None:
        """
        Register a custom section (or lazy provider callback) to appear in ``swiftpy about``.
        Scoped to the active ``Application`` container when available.
        """
        PackageRegistry.get_active().add_about_section(section, data)

    @classmethod
    def flush_state(cls) -> None:
        """Reset standalone fallback ``AboutCommand`` sections (test hygiene)."""
        PackageRegistry.reset_fallback()

    @staticmethod
    def register(
        subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    ) -> None:
        parser = subparsers.add_parser(
            "about",
            help="Display basic information about your SwiftPY application",
        )
        parser.add_argument(
            "--app",
            default=None,
            help="Application ASGI target (defaults to main:app if present)",
        )
        parser.add_argument(
            "--only",
            default=None,
            help="Comma-separated list of sections to display",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            default=False,
            help="Output application metadata as JSON",
        )
        parser.set_defaults(_handler=AboutCommand.handle)

    @classmethod
    def collect_sections(
        cls,
        app: Application | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Collect all built-in and custom package sections for ``about``."""
        cfg = app.config if app is not None else Config.get_instance()
        root = (
            app.project_root
            if app is not None and app.project_root is not None
            else Path.cwd()
        )
        registry = (
            app.package_registry
            if app is not None
            else PackageRegistry.get_active()
        )
        locale = str(cfg.get("app.locale", "en"))
        if app is not None and app.container.has(Translator):
            locale = app.container.resolve(Translator).locale()

        raw_limiter = cfg.get("cache.limiter")
        if raw_limiter is None:
            rate_limiter_driver = cfg.get("cache.default", "-")
        elif isinstance(raw_limiter, str):
            stripped_limiter = raw_limiter.strip()
            rate_limiter_driver = (
                stripped_limiter if stripped_limiter else cfg.get("cache.default", "-")
            )
        else:
            rate_limiter_driver = f"INVALID ({type(raw_limiter).__name__})"

        cache_root = root / "bootstrap" / "cache"
        sections: dict[str, dict[str, Any]] = {
            "Environment": {
                "Application Name": cfg.get("app.name", app.title if app is not None else "SwiftPY"),
                "SwiftPY Version": get_framework_version(),
                "Python Version": platform.python_version(),
                "Environment": cfg.get("app.env") or cfg.get("env") or "local",
                "Debug Mode": bool(app.debug if app is not None else cfg.get("app.debug", False)),
                "URL": _scrub_url_credentials(str(cfg.get("app.url", "") or "")),
                "Timezone": cfg.get("app.timezone", "UTC"),
                "Locale": locale,
                "Console Mode": (
                    app.running_in_console()
                    if app is not None
                    else is_running_in_console()
                ),
            },
            "Cache": {
                "Config": "CACHED" if (cache_root / "config.json").is_file() else "NOT CACHED",
                "Prompts": "CACHED" if (cache_root / "prompts.json").is_file() else "NOT CACHED",
                "Packages": "CACHED" if (cache_root / "packages.json").is_file() else "NOT CACHED",
            },
            "Drivers": {
                "Database": cfg.get("database.default", "-"),
                "Cache": cfg.get("cache.default", "-"),
                "Rate Limiter": rate_limiter_driver,
                "Queue": cfg.get("queue.default", "-"),
                "Events": cfg.get("events.default", "-"),
                "Filesystem": cfg.get("filesystems.default", "-"),
                "Mail": cfg.get("mail.default", "-"),
                "Logging": cfg.get("logging.default", "-"),
                "Schedule": cfg.get("schedule.driver", "-"),
                "Images": cfg.get("images.driver", "pillow"),
            },
        }

        if registry.discovered_packages:
            sections["Packages"] = {
                pkg.name: pkg.version for pkg in registry.discovered_packages
            }

        for custom in registry.about_sections:
            try:
                raw_data = custom.data() if callable(custom.data) else custom.data
                if inspect.isawaitable(raw_data):

                    async def _await_section_data(awaitable: Any = raw_data) -> Any:
                        return await awaitable

                    raw_data = run_coroutine(_await_section_data())
                if isinstance(raw_data, Mapping):
                    sections[custom.section] = _sanitize_custom_mapping(raw_data)
                else:
                    sections[custom.section] = {"Value": str(raw_data)}
            except Exception as exc:  # noqa: BLE001
                sections[custom.section] = {"Error": f"Failed to collect: {exc}"}

        return sections

    @classmethod
    def handle(cls, args: argparse.Namespace) -> None:
        """Render the ``swiftpy about`` report."""
        app = try_load_project_app(getattr(args, "app", None))
        if app is not None:
            with bind_container(app.container):
                sections = cls.collect_sections(app)
        else:
            sections = cls.collect_sections(None)

        only_raw = getattr(args, "only", None)
        if isinstance(only_raw, str) and only_raw.strip():
            allowed = {
                part.strip().lower()
                for part in only_raw.split(",")
                if part.strip()
            }
            sections = {
                name: entries
                for name, entries in sections.items()
                if name.lower() in allowed
            }

        if getattr(args, "json", False):
            sys.stdout.write(f"{json.dumps(sections, indent=2, default=str)}\n")
            return

        for idx, (section_name, entries) in enumerate(sections.items()):
            if idx > 0:
                sys.stdout.write("\n")
            sys.stdout.write(f"{_paint(section_name, '1;34')}\n")
            for k, v in entries.items():
                sys.stdout.write(f"  {k:<24} {_format_value(v)}\n")


__all__ = ["AboutCommand"]
