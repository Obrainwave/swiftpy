"""
Reusable UI ViewComponent base abstraction and safe namespace autoloading helpers.
"""

from __future__ import annotations

import importlib
import inspect
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any, ClassVar, Final

if TYPE_CHECKING:
    from swiftpy.views.engine import View

_COMPONENT_ALIAS_RE: Final[re.Pattern[str]] = re.compile(
    r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
)
_COMPONENT_REF_SEGMENT_RE: Final[re.Pattern[str]] = re.compile(
    r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
)
_MODULE_PREFIX_RE: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$"
)


def kebab_to_pascal(segment: str) -> str:
    """Convert a kebab-case component name such as ``color-picker`` to ``ColorPicker``."""
    return "".join(part.capitalize() for part in segment.split("-") if part)


def pascal_to_kebab(name: str) -> str:
    """Convert a PascalCase class name such as ``AlertBanner`` to ``alert-banner``."""
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", name)
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", s1)
    return s2.replace("_", "-").lower()


def validate_component_alias(alias: object) -> str:
    """Validate an explicit HTML tag alias such as ``package-alert`` or ``courier::alert``."""
    if not isinstance(alias, str):
        raise TypeError(f"Component alias must be a str, got {type(alias).__name__}.")
    cleaned = alias.strip()
    if "::" in cleaned:
        if cleaned.count("::") > 1:
            raise ValueError(f"Invalid component alias {alias!r}: multiple '::' separators.")
        ns, comp = cleaned.split("::", 1)
        if not ns or not _COMPONENT_ALIAS_RE.fullmatch(ns):
            raise ValueError(f"Invalid component namespace {ns!r} in {alias!r}.")
        parts = comp.split(".")
        if not parts or any(not _COMPONENT_REF_SEGMENT_RE.fullmatch(p) for p in parts):
            raise ValueError(f"Invalid component name {comp!r} in {alias!r}.")
        return f"{ns}::{comp}"
    if not cleaned or not _COMPONENT_ALIAS_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid component alias {alias!r}: expected lowercase kebab-case such as 'package-alert'."
        )
    return cleaned


def validate_module_prefix(module_prefix: object) -> str:
    """Validate a Python module prefix for component namespace autoloading."""
    if not isinstance(module_prefix, str):
        raise TypeError(
            f"Component module_prefix must be a str, got {type(module_prefix).__name__}."
        )
    cleaned = module_prefix.strip()
    if not cleaned or not _MODULE_PREFIX_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid component module prefix {module_prefix!r}: expected dotted Python package path."
        )
    parts = cleaned.split(".")
    if any(part.startswith("_") for part in parts):
        raise ValueError(
            f"Component module prefix {module_prefix!r} cannot reference private segments."
        )
    return cleaned


def resolve_component_from_namespace(
    module_prefix: str,
    component_path: str,
) -> type[ViewComponent] | None:
    """
    Resolve a component class from ``module_prefix`` by convention.
    Example: ``nightshade.views.components`` + ``color-picker`` resolves
    ``nightshade.views.components.color_picker.ColorPicker`` or
    ``nightshade.views.components.ColorPicker``.
    """
    prefix = validate_module_prefix(module_prefix)
    segments = component_path.split(".")
    if not segments or any(not _COMPONENT_REF_SEGMENT_RE.fullmatch(seg) for seg in segments):
        raise ValueError(
            f"Invalid namespaced component path {component_path!r}: "
            "segments must be lowercase alphanumeric/hyphen identifiers."
        )

    leaf = segments[-1]
    class_name = kebab_to_pascal(leaf)
    snake_segments = [seg.replace("-", "_") for seg in segments]
    if any(seg.startswith("_") for seg in snake_segments):
        raise ValueError(f"Private component segment forbidden in {component_path!r}.")

    candidate_modules: list[str] = [f"{prefix}.{'.'.join(snake_segments)}"]
    if len(snake_segments) == 1:
        candidate_modules.append(prefix)
    else:
        candidate_modules.append(f"{prefix}.{'.'.join(snake_segments[:-1])}")

    for mod_name in candidate_modules:
        if mod_name != prefix and not mod_name.startswith(f"{prefix}."):
            continue
        try:
            module = importlib.import_module(mod_name)
        except ImportError:
            continue
        candidate = getattr(module, class_name, None)
        if (
            isinstance(candidate, type)
            and issubclass(candidate, ViewComponent)
            and candidate is not ViewComponent
            and not inspect.isabstract(candidate)
        ):
            return candidate
    return None


class ViewComponent(ABC):
    """
    Base class for class-based UI view components.

    Subclasses implement ``render(self)`` returning either a ``View`` or an HTML string.
    Public instance attributes are exposed automatically via ``data()`` when rendering a ``View``.
    """

    alias: ClassVar[str | None] = None

    @abstractmethod
    def render(self) -> View | str | Awaitable[View | str]:
        """
        Render the component to a ``View`` or trusted raw HTML string.

        Returning a ``View`` automatically escapes template variables through ``ViewEngine``.
        Returning a raw ``str`` is treated as trusted HTML inside ``{{ component(...) }}``;
        escape untrusted props explicitly with ``html.escape()`` when returning inline HTML.
        """

    def data(self) -> dict[str, Any]:
        """Return public instance attributes exposed to the rendered component ``View``."""
        return {
            key: value
            for key, value in self.__dict__.items()
            if not key.startswith("_") and not callable(value)
        }


__all__ = [
    "ViewComponent",
    "kebab_to_pascal",
    "pascal_to_kebab",
    "resolve_component_from_namespace",
    "validate_component_alias",
    "validate_module_prefix",
]
