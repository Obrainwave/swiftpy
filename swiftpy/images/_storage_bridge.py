"""
Acyclic protocol bridge decoupling ``swiftpy.images`` from ``swiftpy.filesystem``.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


class ImageDiskProtocol(Protocol):
    """Minimal storage disk surface used by ``Image`` without importing ``StorageDisk``."""

    name: str

    async def get(self, path: str) -> bytes: ...

    async def put(
        self,
        path: str,
        content: bytes | str,
        visibility: str | None = None,
    ) -> int: ...

    async def size(self, path: str) -> int: ...


@dataclass(frozen=True, slots=True)
class FilesystemBridgeTools:
    """Callbacks registered by ``swiftpy.filesystem.manager`` at import time."""

    disk_resolver: Callable[[str | None], ImageDiskProtocol]
    normalize_path: Callable[[str], str]
    generate_name: Callable[[str | None, str, str | None], str]
    public_visibility: str
    valid_visibilities: frozenset[str]
    traversal_error_type: type[Exception]


_TOOLS: FilesystemBridgeTools | None = None


def register_filesystem_bridge(tools: FilesystemBridgeTools) -> None:
    """Register filesystem helpers into ``swiftpy.images`` without circular imports."""
    global _TOOLS
    _TOOLS = tools


def _ensure_bridge() -> FilesystemBridgeTools:
    if _TOOLS is None:
        mod = importlib.import_module("swiftpy.filesystem.manager")
        ensure_fn = getattr(mod, "_ensure_image_bridge_registered", None)
        if callable(ensure_fn):
            ensure_fn()
    if _TOOLS is None:
        raise RuntimeError(
            "Filesystem bridge failed to initialize; import swiftpy.filesystem.manager."
        )
    return _TOOLS


def resolve_disk(disk: str | None = None) -> ImageDiskProtocol:
    """Resolve a configured storage disk by name or default."""
    return _ensure_bridge().disk_resolver(disk)


def normalize_storage_path(path: str) -> str:
    """Normalize and traversal-validate a relative storage path via ``PathNormalizer``."""
    return _ensure_bridge().normalize_path(path)


def generate_storage_name(extension: str) -> str:
    """Generate a collision-resistant filename with ``extension`` via ``PathNormalizer``."""
    return _ensure_bridge().generate_name(None, "", extension)


def public_visibility_value() -> str:
    """Return the canonical public visibility marker string."""
    return _ensure_bridge().public_visibility


def valid_visibility_values() -> frozenset[str]:
    """Return all accepted storage visibility values."""
    return _ensure_bridge().valid_visibilities


def traversal_error_type() -> type[Exception]:
    """Return the filesystem ``PathTraversalError`` exception class."""
    return _ensure_bridge().traversal_error_type


__all__ = [
    "FilesystemBridgeTools",
    "ImageDiskProtocol",
    "generate_storage_name",
    "normalize_storage_path",
    "public_visibility_value",
    "register_filesystem_bridge",
    "resolve_disk",
    "traversal_error_type",
    "valid_visibility_values",
]
