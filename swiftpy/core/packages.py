"""
Package discovery, manifest caching, and container-scoped package registry for SwiftPY.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import inspect
import json
import logging
import os
import re
import tempfile
import tomllib
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Generator,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, TypedDict, overload

from swiftpy.core.config import Config, ConfigurationError
from swiftpy.core.container import get_container

if TYPE_CHECKING:
    from swiftpy.console.command import Command

logger = logging.getLogger("swiftpy.core.packages")

DEFAULT_PACKAGES_CACHE_REL: Path = Path("bootstrap") / "cache" / "packages.json"
PROVIDER_ENTRY_POINT_GROUP = "swiftpy.providers"
ALIAS_ENTRY_POINT_GROUP = "swiftpy.aliases"

_DOTTED_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_PEP503_SEP_RE = re.compile(r"[-_.]+")

_running_in_console_var: ContextVar[bool] = ContextVar(
    "_swiftpy_running_in_console", default=False
)


class _DistBucket(TypedDict):
    name: str
    normalized_name: str
    version: str
    providers: list[str]
    aliases: dict[str, str]


class EntryPointsLookup(Protocol):
    """Protocol for entry-point lookup callables compatible with ``importlib.metadata.entry_points``."""

    def __call__(self, *, group: str) -> Iterable[Any]: ...


class LegacyConsoleCommand(Protocol):
    """Protocol for legacy console command classes exposing ``register(subparsers)``."""

    @staticmethod
    def register(subparsers: Any) -> None: ...


@contextmanager
def console_context(enabled: bool = True) -> Generator[None, None, None]:
    """Bind whether the current execution context is running inside the CLI console."""
    token = _running_in_console_var.set(enabled)
    try:
        yield
    finally:
        _running_in_console_var.reset(token)


def is_running_in_console() -> bool:
    """Return True when executing inside a console CLI context."""
    return _running_in_console_var.get()


def normalize_package_name(name: str) -> str:
    """Normalize a Python distribution or package name per PEP 503."""
    return _PEP503_SEP_RE.sub("-", name.strip()).lower().strip("-")


def provider_identifier(provider_cls: type[Any]) -> str:
    """Return a stable ``module:qualname`` identifier for a service provider class."""
    return f"{provider_cls.__module__}:{provider_cls.__qualname__}"


@dataclass(frozen=True, slots=True)
class DiscoveredPackage:
    """Metadata describing an auto-discovered third-party SwiftPY package."""

    name: str
    normalized_name: str
    version: str
    providers: tuple[str, ...]
    aliases: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        """Serialize manifest metadata to a JSON-compatible dictionary."""
        return {
            "name": self.name,
            "normalized_name": self.normalized_name,
            "version": self.version,
            "providers": list(self.providers),
            "aliases": dict(self.aliases),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> DiscoveredPackage:
        """Deserialize a package manifest entry with schema validation."""
        name = raw.get("name")
        version = raw.get("version", "unknown")
        providers = raw.get("providers", [])
        aliases = raw.get("aliases", {})
        if not isinstance(name, str):
            raise TypeError("Manifest entry 'name' must be a str.")
        if not name.strip():
            raise ValueError("Manifest entry missing non-empty 'name'.")
        if not isinstance(version, str):
            raise TypeError("Manifest entry 'version' must be a str.")
        if not isinstance(providers, list):
            raise TypeError("Manifest entry 'providers' must be a list of strings.")
        if not all(isinstance(item, str) and item.strip() for item in providers):
            raise ValueError("Manifest entry 'providers' must contain non-empty strings.")
        if not isinstance(aliases, Mapping):
            raise TypeError("Manifest entry 'aliases' must be a mapping of strings.")
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in aliases.items()):
            raise ValueError("Manifest entry 'aliases' keys and values must be strings.")
        raw_norm = raw.get("normalized_name")
        normalized = (
            raw_norm
            if isinstance(raw_norm, str) and raw_norm.strip()
            else normalize_package_name(name)
        )
        return cls(
            name=name.strip(),
            normalized_name=normalized,
            version=version,
            providers=tuple(item.strip() for item in providers),
            aliases={str(k): str(v) for k, v in aliases.items()},
        )


@dataclass(frozen=True, slots=True)
class PublishEntry:
    """Registered publishable file or directory mapping for ``vendor:publish``."""

    provider_class: type[Any]
    provider_key: str
    source: Path
    destination: Path
    groups: tuple[str, ...]
    is_migration: bool = False


@dataclass(frozen=True, slots=True)
class OptimizeHook:
    """Registered ``optimize`` / ``optimize:clear`` command pair for a package."""

    key: str
    optimize: str | type[Command] | None
    clear: str | type[Command] | None
    provider_key: str


@dataclass(frozen=True, slots=True)
class ReloadHook:
    """Registered ``reload`` command(s) for a package."""

    key: str
    commands: tuple[str | type[Command], ...]
    provider_key: str


@dataclass(frozen=True, slots=True)
class AboutSection:
    """Custom section registered for ``swiftpy about``."""

    section: str
    data: (
        Mapping[str, Any]
        | Callable[[], Mapping[str, Any] | Awaitable[Mapping[str, Any]]]
    )


def _validate_dont_discover_items(
    raw: object,
    *,
    source: str,
) -> set[str]:
    if raw is None:
        return set()
    if isinstance(raw, (str, bytes, bytearray)) or not isinstance(raw, Sequence):
        raise ConfigurationError(
            f"Invalid {source}: expected a sequence of package names, got {type(raw).__name__}."
        )
    result: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ConfigurationError(
                f"Invalid {source} entry {item!r}: expected non-empty string."
            )
        stripped = item.strip()
        if stripped == "*":
            result.add("*")
        else:
            norm = normalize_package_name(stripped)
            if not norm:
                raise ConfigurationError(
                    f"Invalid {source} entry {item!r}: normalizes to empty name."
                )
            result.add(norm)
    return result


def read_dont_discover(
    project_root: Path | None = None,
    config: Config | None = None,
    explicit: Sequence[str] | None = None,
) -> frozenset[str]:
    """
    Collect normalized package opt-out names (or ``'*'``) from ``pyproject.toml``
    ``[tool.swiftpy].dont-discover``, ``config.get('app.dont_discover')``, and ``explicit``.
    """
    ignored: set[str] = set()

    root = project_root.resolve() if project_root is not None else Path.cwd().resolve()
    pyproject_file = root / "pyproject.toml"
    if pyproject_file.is_file():
        try:
            with pyproject_file.open("rb") as handle:
                parsed = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigurationError(
                f"Failed to read package discovery settings from '{pyproject_file}': {exc}"
            ) from exc
        tool_cfg = parsed.get("tool")
        if isinstance(tool_cfg, Mapping):
            swiftpy_cfg = tool_cfg.get("swiftpy")
            if swiftpy_cfg is not None:
                if not isinstance(swiftpy_cfg, Mapping):
                    raise ConfigurationError(
                        f"Invalid [tool.swiftpy] in '{pyproject_file}': expected table."
                    )
                if "dont-discover" in swiftpy_cfg:
                    ignored.update(
                        _validate_dont_discover_items(
                            swiftpy_cfg["dont-discover"],
                            source="[tool.swiftpy].dont-discover",
                        )
                    )
                if "dont_discover" in swiftpy_cfg:
                    ignored.update(
                        _validate_dont_discover_items(
                            swiftpy_cfg["dont_discover"],
                            source="[tool.swiftpy].dont_discover",
                        )
                    )

    if config is not None:
        cfg_opt = config.get("app.dont_discover")
        ignored.update(
            _validate_dont_discover_items(cfg_opt, source="app.dont_discover")
        )

    if explicit is not None:
        ignored.update(
            _validate_dont_discover_items(explicit, source="Application.dont_discover")
        )

    return frozenset(ignored)


def _resolve_manifest_cache_path(
    project_root: Path | None,
    cache_path: str | Path | None = None,
) -> Path:
    if cache_path is not None:
        return Path(cache_path)
    root = project_root.resolve() if project_root is not None else Path.cwd().resolve()
    return root / DEFAULT_PACKAGES_CACHE_REL


def _filter_discovered_packages(
    packages: Sequence[DiscoveredPackage],
    dont_discover: Collection[str],
) -> list[DiscoveredPackage]:
    if "*" in dont_discover:
        return []
    normalized_opt_outs = {
        "*" if item == "*" else normalize_package_name(item) for item in dont_discover
    }
    filtered = [
        pkg
        for pkg in packages
        if pkg.normalized_name not in normalized_opt_outs
        and normalize_package_name(pkg.name) not in normalized_opt_outs
    ]
    filtered.sort(key=lambda p: (p.normalized_name, p.name))
    return filtered


def _load_cached_manifest(
    cache_file: Path,
    *,
    confined_root: Path | None = None,
) -> list[DiscoveredPackage] | None:
    if cache_file.is_symlink():
        logger.warning("Ignoring symlinked package manifest cache %s.", cache_file)
        return None
    if not cache_file.is_file():
        return None
    if confined_root is not None:
        try:
            if not cache_file.resolve().is_relative_to(confined_root.resolve()):
                logger.warning(
                    "Ignoring package manifest cache %s outside root %s.",
                    cache_file,
                    confined_root,
                )
                return None
        except OSError as exc:
            logger.warning("Failed to resolve package manifest cache %s: %s", cache_file, exc)
            return None
    try:
        raw_text = cache_file.read_text(encoding="utf-8")
        payload = json.loads(raw_text)
        if not isinstance(payload, Mapping):
            return None
        if payload.get("version") != 1:
            logger.warning(
                "Ignoring package manifest cache %s with unsupported version %r.",
                cache_file,
                payload.get("version"),
            )
            return None
        raw_packages = payload.get("packages")
        if not isinstance(raw_packages, list):
            return None
        return [
            DiscoveredPackage.from_dict(item)
            for item in raw_packages
            if isinstance(item, Mapping)
        ]
    except (OSError, json.JSONDecodeError, ValueError, TypeError) as exc:
        logger.warning("Failed to load package manifest cache %s: %s", cache_file, exc)
        return None


def discover_package_manifests(
    *,
    project_root: Path | None = None,
    dont_discover: Collection[str] = (),
    ignore_cache: bool = False,
    cache_path: str | Path | None = None,
    entry_points_fn: EntryPointsLookup | None = None,
) -> list[DiscoveredPackage]:
    """
    Discover installed SwiftPY packages via PEP 621 entry points
    (``swiftpy.providers`` and optional ``swiftpy.aliases``) or cached ``packages.json``.
    """
    if "*" in dont_discover:
        return []

    if not ignore_cache and entry_points_fn is None:
        resolved_cache = _resolve_manifest_cache_path(project_root, cache_path)
        confined_root = (
            (project_root.resolve() if project_root is not None else Path.cwd().resolve())
            if cache_path is None
            else None
        )
        cached = _load_cached_manifest(resolved_cache, confined_root=confined_root)
        if cached is not None:
            return _filter_discovered_packages(cached, dont_discover)

    ep_lookup = entry_points_fn or importlib.metadata.entry_points
    provider_eps = ep_lookup(group=PROVIDER_ENTRY_POINT_GROUP)
    alias_eps = ep_lookup(group=ALIAS_ENTRY_POINT_GROUP)

    by_dist: dict[str, _DistBucket] = {}

    def _dist_bucket(ep: Any) -> _DistBucket:
        dist = getattr(ep, "dist", None)
        raw_name = getattr(dist, "name", None)
        dist_name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else str(ep.name)
        norm = normalize_package_name(dist_name)
        raw_ver = getattr(dist, "version", None)
        version = str(raw_ver) if raw_ver is not None else "unknown"
        bucket = by_dist.get(norm)
        if bucket is None:
            new_bucket: _DistBucket = {
                "name": dist_name,
                "normalized_name": norm,
                "version": version,
                "providers": [],
                "aliases": {},
            }
            by_dist[norm] = new_bucket
            return new_bucket
        return bucket

    for ep in provider_eps:
        bucket = _dist_bucket(ep)
        val = str(getattr(ep, "value", "")).strip()
        if val and val not in bucket["providers"]:
            bucket["providers"].append(val)

    for ep in alias_eps:
        bucket = _dist_bucket(ep)
        alias_name = str(getattr(ep, "name", "")).strip()
        alias_target = str(getattr(ep, "value", "")).strip()
        if alias_name and alias_target:
            bucket["aliases"][alias_name] = alias_target

    discovered = [
        DiscoveredPackage(
            name=bucket["name"],
            normalized_name=bucket["normalized_name"],
            version=bucket["version"],
            providers=tuple(bucket["providers"]),
            aliases=dict(bucket["aliases"]),
        )
        for bucket in by_dist.values()
        if bucket["providers"] or bucket["aliases"]
    ]
    return _filter_discovered_packages(discovered, dont_discover)


def dump_manifest_cache(
    packages: Sequence[DiscoveredPackage],
    cache_path: str | Path = DEFAULT_PACKAGES_CACHE_REL,
) -> Path:
    """Atomically persist discovered package manifest metadata to ``bootstrap/cache/packages.json``."""
    target = Path(cache_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "packages": [pkg.to_dict() for pkg in packages],
    }
    serialized = json.dumps(payload, indent=2)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".packages_",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def load_alias_target(
    target: str,
    *,
    strict: bool = True,
) -> Any:
    """
    Import and return a class/facade referenced by a ``module:Attr`` (or ``module.Attr``)
    entry-point string from ``swiftpy.aliases``.
    """
    raw = target.strip()
    if not raw:
        if strict:
            raise ConfigurationError("Empty alias entry point target.")
        logger.warning("Skipping empty alias entry point target.")
        return None
    if ":" in raw:
        module_name, _, attr_path = raw.partition(":")
        if not _DOTTED_IDENT_RE.fullmatch(module_name) or not _DOTTED_IDENT_RE.fullmatch(attr_path):
            if strict:
                raise ConfigurationError(
                    f"Invalid alias target '{target}': malformed module or attribute path."
                )
            logger.warning("Skipping malformed alias target %r.", target)
            return None
        try:
            module = importlib.import_module(module_name)
            obj: object = module
            for part in attr_path.split("."):
                obj = getattr(obj, part)
            return obj
        except Exception as exc:
            if strict:
                raise ConfigurationError(
                    f"Failed to import package alias '{target}': {exc}"
                ) from exc
            logger.warning("Could not import package alias %r: %s", target, exc)
            return None

    if "." not in raw or not _DOTTED_IDENT_RE.fullmatch(raw):
        if strict:
            raise ConfigurationError(
                f"Invalid alias target '{target}': expected 'module:Attr'."
            )
        logger.warning("Skipping invalid alias target %r.", target)
        return None

    parts = raw.split(".")
    last_exc: Exception | None = None
    for split_idx in range(len(parts) - 1, 0, -1):
        mod_candidate = ".".join(parts[:split_idx])
        attr_parts = parts[split_idx:]
        try:
            obj = importlib.import_module(mod_candidate)
            for part in attr_parts:
                obj = getattr(obj, part)
            return obj
        except (ImportError, AttributeError) as exc:
            last_exc = exc
            continue
        except (SyntaxError, RuntimeError, ValueError, TypeError, OSError) as exc:
            if strict:
                raise ConfigurationError(
                    f"Failed to import package alias '{target}': {exc}"
                ) from exc
            logger.warning("Could not import package alias %r: %s", target, exc)
            return None
    if strict:
        raise ConfigurationError(
            f"Failed to import package alias '{target}': {last_exc}"
        ) from last_exc
    logger.warning("Could not import package alias %r: %s", target, last_exc)
    return None


def clear_manifest_cache(
    cache_path: str | Path = DEFAULT_PACKAGES_CACHE_REL,
) -> bool:
    """Remove serialized package manifest cache if present."""
    target = Path(cache_path)
    if target.is_file():
        target.unlink()
        return True
    return False


def _is_service_provider_subclass(
    candidate: object,
    *,
    base_class: type[Any] | None = None,
) -> bool:
    if not isinstance(candidate, type):
        return False
    if inspect.isabstract(candidate):
        return False
    if base_class is not None:
        return issubclass(candidate, base_class) and candidate is not base_class
    for base in candidate.__mro__[1:]:
        if (
            base.__module__ == "swiftpy.core.providers.base"
            and base.__qualname__ == "ServiceProvider"
        ):
            return True
    return False


@overload
def load_provider_class[P](
    target: str,
    *,
    base_class: type[P],
    strict: bool = True,
) -> type[P] | None: ...


@overload
def load_provider_class(
    target: str,
    *,
    base_class: None = None,
    strict: bool = True,
) -> type[Any] | None: ...


def load_provider_class(
    target: str,
    *,
    base_class: type[Any] | None = None,
    strict: bool = True,
) -> type[Any] | None:
    """
    Import and validate a ``module:ClassName`` (or ``module.ClassName``)
    entry-point reference targeting a concrete ``ServiceProvider`` subclass.
    """
    raw = target.strip()
    if not raw:
        if strict:
            raise ConfigurationError("Empty service provider entry point target.")
        logger.warning("Skipping empty service provider entry point target.")
        return None

    if ":" in raw:
        module_name, _, attr_path = raw.partition(":")
    elif "." in raw:
        module_name, _, attr_path = raw.rpartition(".")
    else:
        if strict:
            raise ConfigurationError(
                f"Invalid service provider entry point '{target}': expected 'module:ClassName'."
            )
        logger.warning("Skipping invalid service provider entry point %r.", target)
        return None

    if not _DOTTED_IDENT_RE.fullmatch(module_name) or not _DOTTED_IDENT_RE.fullmatch(attr_path):
        if strict:
            raise ConfigurationError(
                f"Invalid service provider target '{target}': malformed module or attribute path."
            )
        logger.warning("Skipping malformed service provider target %r.", target)
        return None

    try:
        module = importlib.import_module(module_name)
        obj: object = module
        for part in attr_path.split("."):
            obj = getattr(obj, part)
    except Exception as exc:
        if strict:
            raise ConfigurationError(
                f"Failed to import package service provider '{target}': {exc}"
            ) from exc
        logger.warning("Could not import package service provider %r: %s", target, exc)
        return None

    if not isinstance(obj, type) or not _is_service_provider_subclass(obj, base_class=base_class):
        if strict:
            raise ConfigurationError(
                f"Entry point '{target}' must reference a concrete ServiceProvider subclass."
            )
        logger.warning(
            "Skipping entry point %r: not a concrete ServiceProvider subclass.",
            target,
        )
        return None

    return obj


class PackageRegistry:
    """
    Container-scoped registry storing package discovery manifests, publishables,
    console commands, optimize/reload hooks, custom about sections, and extra migration dirs.
    """

    _fallback_instance: ClassVar[PackageRegistry | None] = None

    def __init__(self) -> None:
        self._discovered_packages: list[DiscoveredPackage] = []
        self._aliases: dict[str, str] = {}
        self._resolved_aliases: dict[str, Any] = {}
        self._publish_entries: list[PublishEntry] = []
        self._commands: list[type[Any]] = []
        self._command_keys: set[str] = set()
        self._optimize_hooks: list[OptimizeHook] = []
        self._reload_hooks: list[ReloadHook] = []
        self._about_sections: list[AboutSection] = []
        self._migration_paths: list[Path] = []

    @classmethod
    def get_active(cls) -> PackageRegistry:
        """Resolve active application's ``PackageRegistry`` or standalone fallback."""
        try:
            container = get_container()
            if container.has(cls):
                return container.resolve(cls)
        except RuntimeError:
            pass
        if cls._fallback_instance is None:
            cls._fallback_instance = cls()
        return cls._fallback_instance

    @classmethod
    def reset_fallback(cls) -> None:
        """Reset standalone fallback registry state (primarily for test isolation)."""
        cls._fallback_instance = None

    def set_discovered_packages(self, packages: Sequence[DiscoveredPackage]) -> None:
        self._discovered_packages = list(packages)
        merged_aliases: dict[str, str] = {}
        for pkg in packages:
            merged_aliases.update(pkg.aliases)
        self._aliases = merged_aliases
        self._resolved_aliases.clear()

    @overload
    def resolve_alias[T](
        self,
        name: str,
        expected_type: type[T],
        *,
        strict: Literal[True] = True,
    ) -> T: ...

    @overload
    def resolve_alias[T](
        self,
        name: str,
        expected_type: type[T],
        *,
        strict: bool,
    ) -> T | None: ...

    @overload
    def resolve_alias(
        self,
        name: str,
        expected_type: None = None,
        *,
        strict: bool = True,
    ) -> Any: ...

    def resolve_alias(
        self,
        name: str,
        expected_type: type[Any] | None = None,
        *,
        strict: bool = True,
    ) -> Any:
        """Resolve a registered package alias entry point to its target object."""
        clean_name = name.strip()
        if clean_name in self._resolved_aliases:
            resolved = self._resolved_aliases[clean_name]
        else:
            target = self._aliases.get(clean_name)
            if target is None:
                if strict:
                    raise KeyError(f"Package alias '{name}' is not registered.")
                return None
            resolved = load_alias_target(target, strict=strict)
            if resolved is not None:
                self._resolved_aliases[clean_name] = resolved
        if resolved is None:
            return None
        if expected_type is not None and not isinstance(resolved, expected_type):
            if strict:
                raise TypeError(
                    f"Package alias '{name}' resolved to {type(resolved).__name__}, "
                    f"expected {expected_type.__name__}."
                )
            return None
        return resolved

    def resolve_aliases(self, *, strict: bool = True) -> dict[str, Any]:
        """Resolve all discovered package aliases for this registry."""
        return {
            alias_name: self.resolve_alias(alias_name, strict=strict)
            for alias_name in self._aliases
        }

    @property
    def discovered_packages(self) -> tuple[DiscoveredPackage, ...]:
        return tuple(self._discovered_packages)

    @property
    def aliases(self) -> dict[str, str]:
        return dict(self._aliases)

    def register_publishes[K: str | PathLike[str]](
        self,
        provider_cls: type[Any],
        paths: Mapping[K, str | PathLike[str]],
        groups: str | Sequence[str] | None = None,
        *,
        is_migration: bool = False,
    ) -> None:
        if not isinstance(paths, Mapping):
            raise TypeError(
                f"publishes() paths must be a Mapping, got {type(paths).__name__}."
            )
        if groups is None:
            normalized_groups: tuple[str, ...] = ()
        elif isinstance(groups, str):
            stripped = groups.strip()
            normalized_groups = (stripped,) if stripped else ()
        elif isinstance(groups, Sequence) and not isinstance(groups, (bytes, bytearray)):
            normalized_groups = tuple(
                g.strip() for g in groups if isinstance(g, str) and g.strip()
            )
        else:
            raise TypeError(
                f"publishes() groups must be str, Sequence[str], or None, got {type(groups).__name__}."
            )

        prov_key = provider_identifier(provider_cls)
        for raw_src, raw_dest in paths.items():
            src_path = Path(raw_src)
            dest_path = Path(raw_dest)
            # Replace existing mapping for identical (provider, source, destination) while merging groups
            updated = False
            for idx, existing in enumerate(self._publish_entries):
                if (
                    existing.provider_key == prov_key
                    and existing.source == src_path
                    and existing.destination == dest_path
                ):
                    merged_groups = tuple(
                        dict.fromkeys([*existing.groups, *normalized_groups])
                    )
                    self._publish_entries[idx] = PublishEntry(
                        provider_class=provider_cls,
                        provider_key=prov_key,
                        source=src_path,
                        destination=dest_path,
                        groups=merged_groups,
                        is_migration=existing.is_migration or is_migration,
                    )
                    updated = True
                    break
            if not updated:
                self._publish_entries.append(
                    PublishEntry(
                        provider_class=provider_cls,
                        provider_key=prov_key,
                        source=src_path,
                        destination=dest_path,
                        groups=normalized_groups,
                        is_migration=is_migration,
                    )
                )

    def _matches_provider(
        self,
        entry: PublishEntry,
        provider: str | type[Any],
    ) -> bool:
        if isinstance(provider, type):
            return (
                entry.provider_class is provider
                or entry.provider_key == provider_identifier(provider)
            )
        target = provider.strip()
        if not target:
            return False
        dot_form = f"{entry.provider_class.__module__}.{entry.provider_class.__qualname__}"
        if target in (entry.provider_key, dot_form):
            return True
        if ":" not in target and "." not in target:
            matching_keys = {
                e.provider_key
                for e in self._publish_entries
                if e.provider_class.__name__ == target
            }
            if len(matching_keys) > 1:
                raise ValueError(
                    f"Ambiguous provider name '{target}' matches multiple providers: "
                    f"{', '.join(sorted(matching_keys))}. Pass the full 'module:ClassName' identifier."
                )
            return entry.provider_class.__name__ == target
        return False

    def entries_to_publish(
        self,
        provider: str | type[Any] | None = None,
        group: str | None = None,
    ) -> list[PublishEntry]:
        matched: list[PublishEntry] = []
        for entry in self._publish_entries:
            if provider is not None and not self._matches_provider(entry, provider):
                continue
            if group is not None and group not in entry.groups:
                continue
            matched.append(entry)
        return matched

    def paths_to_publish(
        self,
        provider: str | type[Any] | None = None,
        group: str | None = None,
    ) -> dict[Path, Path]:
        return {
            entry.source: entry.destination
            for entry in self.entries_to_publish(provider=provider, group=group)
        }

    def publishable_providers(self) -> list[str]:
        return list(dict.fromkeys(entry.provider_key for entry in self._publish_entries))

    def publishable_groups(self) -> list[str]:
        return list(
            dict.fromkeys(
                grp
                for entry in self._publish_entries
                for grp in entry.groups
            )
        )

    def register_commands(
        self,
        commands: Sequence[type[Command] | LegacyConsoleCommand],
    ) -> None:
        if isinstance(commands, (str, bytes, bytearray, type)) or not isinstance(
            commands, Sequence
        ):
            raise TypeError(
                f"commands() expects a sequence of Command classes, got {type(commands).__name__}."
            )
        for cmd_cls in commands:
            if not isinstance(cmd_cls, type):
                raise TypeError(
                    f"commands() entries must be classes, got {type(cmd_cls).__name__}."
                )
            if inspect.isabstract(cmd_cls):
                raise TypeError(
                    f"Command class '{cmd_cls.__name__}' cannot be abstract."
                )
            validate_fn = getattr(cmd_cls, "validate_command_name", None)
            has_legacy_register = callable(getattr(cmd_cls, "register", None))
            raw_cmd_name = getattr(cmd_cls, "name", None)
            if callable(getattr(cmd_cls, "handle", None)) and callable(validate_fn):
                try:
                    validate_fn()
                except ValueError as exc:
                    raise ValueError(
                        f"Command class '{cmd_cls.__name__}' has invalid name: {exc}"
                    ) from exc
            elif callable(getattr(cmd_cls, "handle", None)) and isinstance(
                raw_cmd_name, str
            ):
                if not raw_cmd_name.strip():
                    raise ValueError(
                        f"Command class '{cmd_cls.__name__}' must define a non-empty 'name'."
                    )
            elif not has_legacy_register:
                raise TypeError(
                    f"Command class '{cmd_cls.__name__}' must subclass Command (with 'name' and 'handle()') "
                    "or expose a static 'register(subparsers)' method."
                )
            key = f"{cmd_cls.__module__}:{cmd_cls.__qualname__}"
            if key not in self._command_keys:
                self._command_keys.add(key)
                self._commands.append(cmd_cls)

    @property
    def commands(self) -> tuple[type[Any], ...]:
        return tuple(self._commands)

    def register_optimizes(
        self,
        provider_cls: type[Any],
        *,
        optimize: str | type[Command] | None = None,
        clear: str | type[Command] | None = None,
        key: str | None = None,
    ) -> None:
        if optimize is None and clear is None:
            raise ValueError("optimizes() requires at least one of 'optimize' or 'clear'.")
        prov_key = provider_identifier(provider_cls)
        hook_key = key.strip() if isinstance(key, str) and key.strip() else prov_key
        hook = OptimizeHook(
            key=hook_key,
            optimize=optimize,
            clear=clear,
            provider_key=prov_key,
        )
        for idx, existing in enumerate(self._optimize_hooks):
            if existing.key == hook_key:
                self._optimize_hooks[idx] = hook
                return
        self._optimize_hooks.append(hook)

    @property
    def optimize_hooks(self) -> tuple[OptimizeHook, ...]:
        return tuple(self._optimize_hooks)

    def register_reloads(
        self,
        provider_cls: type[Any],
        commands: str | type[Command] | Sequence[str | type[Command]],
        *,
        key: str | None = None,
    ) -> None:
        cmd_tuple: tuple[str | type[Command], ...]
        if isinstance(commands, (str, type)):
            cmd_tuple = (commands,)
        elif isinstance(commands, Sequence) and not isinstance(commands, (bytes, bytearray)):
            cmd_tuple = tuple(commands)
        else:
            raise TypeError(
                f"reloads() expects a command name/class or sequence, got {type(commands).__name__}."
            )
        if not cmd_tuple:
            raise ValueError("reloads() requires at least one command.")
        prov_key = provider_identifier(provider_cls)
        hook_key = key.strip() if isinstance(key, str) and key.strip() else prov_key
        hook = ReloadHook(
            key=hook_key,
            commands=cmd_tuple,
            provider_key=prov_key,
        )
        for idx, existing in enumerate(self._reload_hooks):
            if existing.key == hook_key:
                self._reload_hooks[idx] = hook
                return
        self._reload_hooks.append(hook)

    @property
    def reload_hooks(self) -> tuple[ReloadHook, ...]:
        return tuple(self._reload_hooks)

    def add_about_section(
        self,
        section: str,
        data: Mapping[str, Any]
        | Callable[[], Mapping[str, Any] | Awaitable[Mapping[str, Any]]],
    ) -> None:
        if not isinstance(section, str) or not section.strip():
            raise ValueError("About section name must be a non-empty string.")
        if not isinstance(data, Mapping) and not callable(data):
            raise TypeError(
                f"AboutCommand.add() data must be a Mapping or callable, got {type(data).__name__}."
            )
        clean_section = section.strip()
        entry = AboutSection(section=clean_section, data=data)
        for idx, existing in enumerate(self._about_sections):
            if existing.section == clean_section:
                self._about_sections[idx] = entry
                return
        self._about_sections.append(entry)

    @property
    def about_sections(self) -> tuple[AboutSection, ...]:
        return tuple(self._about_sections)

    def add_migration_paths(self, paths: Sequence[Path]) -> None:
        for path in paths:
            resolved = path.resolve()
            if resolved not in self._migration_paths:
                self._migration_paths.append(resolved)

    @property
    def migration_paths(self) -> tuple[Path, ...]:
        return tuple(self._migration_paths)


__all__ = [
    "ALIAS_ENTRY_POINT_GROUP",
    "DEFAULT_PACKAGES_CACHE_REL",
    "PROVIDER_ENTRY_POINT_GROUP",
    "AboutSection",
    "DiscoveredPackage",
    "EntryPointsLookup",
    "LegacyConsoleCommand",
    "OptimizeHook",
    "PackageRegistry",
    "PublishEntry",
    "ReloadHook",
    "clear_manifest_cache",
    "console_context",
    "discover_package_manifests",
    "dump_manifest_cache",
    "is_running_in_console",
    "load_alias_target",
    "load_provider_class",
    "normalize_package_name",
    "provider_identifier",
    "read_dont_discover",
]
