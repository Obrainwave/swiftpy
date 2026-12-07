"""
Filesystem path helpers for SwiftPY applications.
"""

from __future__ import annotations

import os
from os import PathLike
from pathlib import Path

from swiftpy.core.application import Application
from swiftpy.core.container import get_container
from swiftpy.filesystem.paths import PathNormalizer


def _project_root() -> Path:
    """Resolve the active Application's project_root, or fall back to Path.cwd()."""
    try:
        container = get_container()
    except RuntimeError:
        return Path.cwd()

    app_inst = container.get_singleton(Application)
    if app_inst is None and container.has(Application):
        app_inst = container.resolve(Application)
    if isinstance(app_inst, Application) and app_inst.project_root is not None:
        return app_inst.project_root
    return Path.cwd()


def _join(root: Path, path: str | PathLike[str]) -> Path:
    """Lexically join a relative path segment onto ``root`` without disk I/O."""
    raw = os.fspath(path)
    if not isinstance(raw, str):
        raise TypeError(
            f"Path helper expected str or PathLike[str], got {type(path).__name__}"
        )
    if not raw:
        return root
    clean_rel = PathNormalizer.normalize(raw)
    if not clean_rel:
        return root
    return root / clean_rel


def base_path(path: str | PathLike[str] = "") -> Path:
    """Return the fully qualified path to the application's root directory."""
    return _join(_project_root(), path)


def app_path(path: str | PathLike[str] = "") -> Path:
    """Return the fully qualified path to the application's ``app`` directory."""
    return _join(_project_root() / "app", path)


def config_path(path: str | PathLike[str] = "") -> Path:
    """Return the fully qualified path to the application's ``config`` directory."""
    return _join(_project_root() / "config", path)


def database_path(path: str | PathLike[str] = "") -> Path:
    """Return the fully qualified path to the application's ``database`` directory."""
    return _join(_project_root() / "database", path)


def storage_path(path: str | PathLike[str] = "") -> Path:
    """Return the fully qualified path to the application's ``storage`` directory."""
    return _join(_project_root() / "storage", path)


def public_path(path: str | PathLike[str] = "") -> Path:
    """Return the fully qualified path to the application's ``public`` directory."""
    return _join(_project_root() / "public", path)


def resource_path(path: str | PathLike[str] = "") -> Path:
    """Return the fully qualified path to the application's ``resources`` directory."""
    return _join(_project_root() / "resources", path)


def lang_path(path: str | PathLike[str] = "") -> Path:
    """Return the fully qualified path to the application's ``lang`` directory."""
    return _join(_project_root() / "lang", path)


def views_path(path: str | PathLike[str] = "") -> Path:
    """Return the fully qualified path to the application's ``views`` directory."""
    return _join(_project_root() / "views", path)


__all__ = [
    "app_path",
    "base_path",
    "config_path",
    "database_path",
    "lang_path",
    "public_path",
    "resource_path",
    "storage_path",
    "views_path",
]
