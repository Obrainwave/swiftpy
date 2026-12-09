"""
Template rendering engine and HTTP/Mail ``View`` abstraction for SwiftPY.
"""

from __future__ import annotations

import asyncio
import html
import inspect
import itertools
import os
import re
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from datetime import date, time
from decimal import Decimal
from os import PathLike
from pathlib import Path
from typing import Any, ClassVar, Final, Protocol, Self, overload
from uuid import UUID
from weakref import WeakKeyDictionary

from swiftpy.core.config import Config, ConfigurationError
from swiftpy.core.container import get_container
from swiftpy.filesystem.exceptions import PathTraversalError
from swiftpy.filesystem.paths import PathNormalizer
from swiftpy.http.response import Response, ResponseHeaders
from swiftpy.support.html import HtmlString
from swiftpy.views.components import (
    ViewComponent,
    resolve_component_from_namespace,
    validate_component_alias,
    validate_module_prefix,
)

_NAMESPACE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_VAR_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*\}\}"
)
_EXPRESSION_PATTERN: Final[re.Pattern[str]] = re.compile(r"\{\{.*?\}\}", re.DOTALL)
_CONTROL_TAG_PATTERN: Final[re.Pattern[str]] = re.compile(r"\{%|\{#")
_FALLBACK_SCALAR_TYPES: Final[tuple[type, ...]] = (str, int, float, Decimal, date, time, UUID)
_FALSY_DEBUG_STRINGS: Final[frozenset[str]] = frozenset({"", "0", "false", "no", "off"})
_MAX_TEMPLATE_CACHE_SIZE: Final[int] = 512
_MAX_PRELOAD_TEMPLATES: Final[int] = 64
_MAX_FINALIZE_DEPTH: Final[int] = 4
_MAX_FINALIZE_CONTAINER_ITEMS: Final[int] = 64
_MISSING: Final[object] = object()


class _Jinja2Module(Protocol):
    ChoiceLoader: Any
    FileSystemLoader: Any
    FunctionLoader: Any
    PrefixLoader: Any
    select_autoescape: Any


_jinja_sandbox_env_cls: Callable[..., Any] | None
_jinja_find_referenced_templates: Callable[[Any], Any] | None
jinja2: _Jinja2Module | None
_REAL_JINJA2: object | None
_JINJA_NOT_FOUND_TYPES: tuple[type[BaseException], ...]
_JINJA_ERROR_TYPES: tuple[type[BaseException], ...]
_JINJA_UNDEFINED_TYPES: tuple[type, ...]
try:
    import jinja2 as _jinja2
    from jinja2.exceptions import TemplateError as _JinjaTemplateError
    from jinja2.exceptions import TemplateNotFound as _JinjaTemplateNotFound
    from jinja2.meta import find_referenced_templates as _find_referenced_templates
    from jinja2.sandbox import SandboxedEnvironment as _SandboxedEnvironment

    jinja2 = _jinja2
    _REAL_JINJA2 = _jinja2
    _jinja_sandbox_env_cls = _SandboxedEnvironment
    _jinja_find_referenced_templates = _find_referenced_templates
    _JINJA_NOT_FOUND_TYPES = (_JinjaTemplateNotFound,)
    _JINJA_ERROR_TYPES = (_JinjaTemplateError,)
    _JINJA_UNDEFINED_TYPES = (_jinja2.Undefined,)
except ImportError:
    jinja2 = None
    _REAL_JINJA2 = None
    _jinja_sandbox_env_cls = None
    _jinja_find_referenced_templates = None
    _JINJA_NOT_FOUND_TYPES = ()
    _JINJA_ERROR_TYPES = ()
    _JINJA_UNDEFINED_TYPES = ()

_JINJA_SAFE_SCALAR_TYPES: Final[tuple[type, ...]] = (
    *_FALLBACK_SCALAR_TYPES,
    *_JINJA_UNDEFINED_TYPES,
)

_Markup: type[Any] | None
try:
    from markupsafe import Markup as _ImportedMarkup

    _Markup = _ImportedMarkup
except ImportError:
    _Markup = None


class ViewError(ValueError):
    """Raised when a view name, namespace, status, or template expression is invalid."""


class ViewNotFoundError(ViewError, FileNotFoundError):
    """Raised when a requested view template cannot be found in configured search paths."""


def _has_control_or_backslash(value: str) -> bool:
    return "\\" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_namespace(namespace: str) -> str:
    if not _NAMESPACE_RE.fullmatch(namespace):
        raise ViewError(
            f"Invalid view namespace {namespace!r}: must match ^[A-Za-z][A-Za-z0-9_-]{{0,63}}$."
        )
    return namespace


def _normalize_view_name(name: str) -> tuple[str | None, str]:
    """
    Validate and normalize a dot- or slash-separated view name (with optional ``ns::`` prefix)
    into ``(namespace, relative_html_path)``.
    """
    if not isinstance(name, str):
        raise TypeError(f"View name must be a str, got {type(name).__name__}")
    if not name or name != name.strip() or not name.strip():
        raise ViewError("View name must be a non-empty string without leading or trailing whitespace.")
    if _has_control_or_backslash(name):
        raise ViewError(f"Invalid view name {name!r}: control characters and backslashes are forbidden.")
    if name.count("::") > 1:
        raise ViewError(f"Invalid view name {name!r}: multiple '::' namespace separators.")

    namespace: str | None = None
    template_part = name
    if "::" in name:
        raw_ns, template_part = name.split("::", 1)
        namespace = _validate_namespace(raw_ns)

    if not template_part or template_part != template_part.strip():
        raise ViewError(f"Invalid view name {name!r}: empty template segment.")

    stem = template_part.removesuffix(".html")
    if (
        not stem
        or stem.startswith(("/", "."))
        or stem.endswith(("/", "."))
        or "//" in stem
        or ".." in stem
        or "./" in stem
        or "/." in stem
    ):
        raise ViewError(f"Invalid view name {name!r}: malformed or traversing template path.")

    try:
        # Check traversal/encoded traversal on the original stem before dot -> slash mapping.
        PathNormalizer.normalize(stem)
    except PathTraversalError as exc:
        raise ViewError(str(exc)) from exc

    segments = stem.replace(".", "/").split("/")
    if any(not seg or seg in {".", ".."} for seg in segments):
        raise ViewError(f"Invalid view name {name!r}: empty or traversing path segment.")

    rel_stem = "/".join(segments)
    try:
        clean_rel = PathNormalizer.normalize(rel_stem)
    except PathTraversalError as exc:
        raise ViewError(str(exc)) from exc

    if not clean_rel:
        raise ViewError(f"Invalid view name {name!r}: empty template path.")
    return namespace, f"{clean_rel}.html"


def _coerce_search_paths(
    raw_paths: str | PathLike[str] | Sequence[str | PathLike[str]],
    *,
    anchor: Path,
    source_label: str,
) -> list[Path]:
    items: Sequence[Any]
    if isinstance(raw_paths, (str, PathLike)):
        items = (raw_paths,)
    elif isinstance(raw_paths, Sequence) and not isinstance(
        raw_paths, (bytes, bytearray, memoryview)
    ):
        items = raw_paths
    else:
        raise ConfigurationError(
            f"{source_label} must be a path or sequence of paths, got {type(raw_paths).__name__}."
        )

    resolved_list: list[Path] = []
    for item in items:
        if isinstance(item, (bytes, bytearray, memoryview)):
            raise ConfigurationError(f"{source_label} path items must be strings or PathLike, not bytes.")
        try:
            fspath_val = os.fspath(item)
        except TypeError as exc:
            raise ConfigurationError(
                f"{source_label} path items must be str or PathLike[str], got {type(item).__name__}."
            ) from exc
        if not isinstance(fspath_val, str) or not fspath_val.strip():
            raise ConfigurationError(f"{source_label} path items must be non-empty strings.")
        candidate = Path(fspath_val)
        resolved_list.append(candidate if candidate.is_absolute() else anchor / candidate)

    if not resolved_list:
        raise ConfigurationError(f"{source_label} must contain at least one path.")
    return resolved_list


def _is_debug_disabled(raw_debug: object) -> bool:
    if raw_debug is False:
        return True
    if isinstance(raw_debug, int) and not isinstance(raw_debug, bool):
        return raw_debug == 0
    if isinstance(raw_debug, str):
        return raw_debug.strip().lower() in _FALSY_DEBUG_STRINGS
    return False


def _validate_jinja_output_value(value: Any, *, depth: int = 0) -> None:
    if value is None or isinstance(value, (*_JINJA_SAFE_SCALAR_TYPES, HtmlString)):
        return
    if inspect.isroutine(value) or inspect.isclass(value):
        raise ViewError(
            f"Refusing to render {type(value).__name__} {value!r}; call it or pass a plain value."
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        if depth < _MAX_FINALIZE_DEPTH:
            for item in itertools.islice(value, _MAX_FINALIZE_CONTAINER_ITEMS):
                _validate_jinja_output_value(item, depth=depth + 1)
        return
    if isinstance(value, dict):
        if depth < _MAX_FINALIZE_DEPTH:
            for k, v in itertools.islice(value.items(), _MAX_FINALIZE_CONTAINER_ITEMS):
                _validate_jinja_output_value(k, depth=depth + 1)
                _validate_jinja_output_value(v, depth=depth + 1)
        return
    value_type = type(value)
    if not any(
        "__str__" in cls.__dict__ or "__repr__" in cls.__dict__
        for cls in value_type.__mro__
        if cls is not object
    ):
        raise ViewError(
            f"Refusing to render {value_type.__name__} object with a default repr; "
            "pass a plain value or define __str__()."
        )


def _finalize_template_value(value: Any) -> Any:
    """
    Jinja2 ``finalize`` hook rendering ``None`` as ``""`` (matching the built-in renderer)
    and refusing to print callables or default object reprs (including inside containers).
    """
    if value is None:
        return ""
    _validate_jinja_output_value(value)
    return value


def _render_fallback_string(template_str: str, context: Mapping[str, Any]) -> str:
    """
    Safe HTML-escaping ``{{ nested.var }}`` renderer used when Jinja2 is not installed.

    Fails closed: control tags (``{% %}`` / ``{# #}``) and any ``{{ ... }}`` expression other than a
    plain dotted variable path raise ``ViewError`` instead of being printed verbatim, because
    silently emitting conditional blocks would expose content the template meant to gate.
    Only ``None`` and scalar values (``str``, ``int``, ``float``, ``bool``, ``Decimal``,
    ``date``/``datetime``, ``time``, ``UUID``) are rendered.
    """
    if _CONTROL_TAG_PATTERN.search(template_str):
        raise ViewError(
            "Template uses control tags ('{% ... %}' or '{# ... #}'), which require the optional "
            "Jinja2 dependency (install 'swiftpy-framework[views]'); the built-in renderer only "
            "supports '{{ variable.path }}' substitution."
        )
    for expr in _EXPRESSION_PATTERN.finditer(template_str):
        if _VAR_PATTERN.fullmatch(expr.group(0)) is None:
            raise ViewError(
                f"Unsupported template expression {expr.group(0)!r}: the built-in renderer only "
                "supports '{{ variable.path }}'; install 'swiftpy-framework[views]' for Jinja2."
            )
    if "{{" in _EXPRESSION_PATTERN.sub("", template_str):
        raise ViewError(
            "Malformed template expression: unclosed '{{' tag; install 'swiftpy-framework[views]' for Jinja2."
        )

    def _resolve_nested(path: str) -> Any:
        curr: Any = context
        for part in path.split("."):
            if part.startswith("_"):
                raise ViewError(
                    f"Access to private or dunder template attribute '{part}' is forbidden."
                )
            if isinstance(curr, Mapping):
                if part not in curr:
                    return None
                curr = curr[part]
                continue
            fetched = getattr(curr, part, _MISSING)
            if fetched is _MISSING:
                return None
            curr = fetched
        return curr

    def _replace(match: re.Match[str]) -> str:
        path = match.group(1)
        try:
            val = _resolve_nested(path)
            if val is None:
                return ""
            if isinstance(val, HtmlString):
                return val.to_html()
            if not isinstance(val, _FALLBACK_SCALAR_TYPES):
                raise ViewError(
                    f"Failed to render template variable '{path}': value of type "
                    f"{type(val).__name__} is not a renderable scalar."
                )
            return html.escape(str(val), quote=True)
        except ViewError:
            raise
        except Exception as exc:
            raise ViewError(
                f"Failed to render template variable '{path}': {exc}"
            ) from exc

    return _VAR_PATTERN.sub(_replace, template_str)


def _validate_status_code(status_code: object) -> int:
    if isinstance(status_code, bool) or not isinstance(status_code, int):
        raise TypeError(f"View status_code must be an int, got {type(status_code).__name__}")
    if not (100 <= status_code <= 599):
        raise ViewError(f"View status_code must be between 100 and 599, got {status_code}")
    return status_code


_COMPONENT_ACCEPTS_SLOT_CACHE: WeakKeyDictionary[type[ViewComponent], bool] = (
    WeakKeyDictionary()
)


def _component_accepts_slot(component_cls: type[ViewComponent]) -> bool:
    cached = _COMPONENT_ACCEPTS_SLOT_CACHE.get(component_cls)
    if cached is not None:
        return cached
    if component_cls.__init__ is object.__init__:
        accepts = False
    else:
        try:
            sig = inspect.signature(component_cls.__init__)
            params = sig.parameters
            accepts = "slot" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            accepts = False
    try:
        _COMPONENT_ACCEPTS_SLOT_CACHE[component_cls] = accepts
    except TypeError:
        pass
    return accepts


def _instantiate_component(
    component_cls: type[ViewComponent],
    props: Mapping[str, Any],
    *,
    slot: str = "",
) -> ViewComponent:
    for key in props:
        if not isinstance(key, str) or key.startswith("_"):
            raise ViewError(
                f"Invalid component prop name {key!r}: private or non-string props are forbidden."
            )
    call_kwargs = dict(props)
    if _component_accepts_slot(component_cls) and "slot" not in call_kwargs:
        call_kwargs["slot"] = slot
    try:
        return component_cls(**call_kwargs)
    except TypeError as exc:
        raise ViewError(
            f"Failed to instantiate view component '{component_cls.__name__}': {exc}"
        ) from exc


class ViewEngine:
    """
    Asynchronous HTML view resolver and renderer supporting dot/slash template paths,
    namespaced package templates (``namespace::template``), optional Jinja2 sandboxing,
    and a built-in auto-escaping fallback renderer.
    """

    def __init__(
        self,
        paths: str | PathLike[str] | Sequence[str | PathLike[str]] | None = None,
        *,
        config: Config | None = None,
        base_path: Path | None = None,
        namespaces: Mapping[str, str | PathLike[str] | Sequence[str | PathLike[str]]] | None = None,
        auto_reload: bool | None = None,
    ) -> None:
        anchor = base_path if base_path is not None else Path.cwd()
        self._anchor = anchor

        if paths is not None:
            self._paths: list[Path] = _coerce_search_paths(
                paths, anchor=anchor, source_label="ViewEngine paths"
            )
        else:
            configured_paths = None
            if config is not None:
                if config.has("views.paths"):
                    configured_paths = config.get("views.paths")
                elif config.has("views.path"):
                    configured_paths = config.get("views.path")
            if configured_paths is not None and configured_paths != "":
                self._paths = _coerce_search_paths(
                    configured_paths, anchor=anchor, source_label="views.paths"
                )
            else:
                self._paths = [anchor / "views"]

        self._namespaces: dict[str, list[Path]] = {}
        if namespaces is not None:
            for raw_ns, raw_ns_paths in namespaces.items():
                ns = _validate_namespace(raw_ns)
                self._namespaces[ns] = _coerce_search_paths(
                    raw_ns_paths,
                    anchor=anchor,
                    source_label=f"View namespace '{ns}'",
                )

        if auto_reload is not None:
            if not isinstance(auto_reload, bool):
                raise TypeError(
                    f"ViewEngine auto_reload must be bool or None, got {type(auto_reload).__name__}"
                )
            self._auto_reload = auto_reload
        else:
            debug_flag = config.get("app.debug") if config is not None else None
            # Template mtime checks (one stat per render) only matter while developing.
            self._auto_reload = not _is_debug_disabled(debug_flag)
        self._jinja_env: Any = None
        self._compiled_cache: dict[str, Any] = {}
        self._fallback_cache: dict[str, str] = {}
        self._components: dict[str, type[ViewComponent]] = {}
        self._component_namespaces: dict[str, str] = {}
        self._autoloaded_components: dict[str, type[ViewComponent] | None] = {}

    @property
    def paths(self) -> tuple[Path, ...]:
        """Return the configured default search directories."""
        return tuple(self._paths)

    @property
    def namespaces(self) -> dict[str, tuple[Path, ...]]:
        """Return registered view namespaces mapped to their search directories."""
        return {ns: tuple(dirs) for ns, dirs in self._namespaces.items()}

    def add_path(self, path: str | PathLike[str], *, prepend: bool = False) -> Self:
        """Register an additional default template search directory."""
        coerced = _coerce_search_paths(path, anchor=self._anchor, source_label="View path")
        if prepend:
            for item in reversed(coerced):
                if item not in self._paths:
                    self._paths.insert(0, item)
        else:
            for item in coerced:
                if item not in self._paths:
                    self._paths.append(item)
        self._jinja_env = None
        self._compiled_cache.clear()
        self._fallback_cache.clear()
        return self

    def add_namespace(
        self,
        namespace: str,
        paths: str | PathLike[str] | Sequence[str | PathLike[str]],
        *,
        prepend: bool = False,
    ) -> Self:
        """Register or extend a view namespace (e.g. ``'admin'`` for ``'admin::dashboard'``)."""
        ns = _validate_namespace(namespace)
        coerced = _coerce_search_paths(
            paths, anchor=self._anchor, source_label=f"View namespace '{ns}'"
        )
        existing = self._namespaces.setdefault(ns, [])
        if prepend:
            for item in reversed(coerced):
                if item not in existing:
                    existing.insert(0, item)
        else:
            for item in coerced:
                if item not in existing:
                    existing.append(item)
        self._jinja_env = None
        self._compiled_cache.clear()
        self._fallback_cache.clear()
        return self

    def component(
        self,
        alias: str,
        component_cls: type[ViewComponent],
    ) -> Self:
        """Register a ``ViewComponent`` class under an HTML tag alias (e.g. ``'package-alert'``)."""
        try:
            clean_alias = validate_component_alias(alias)
        except ValueError as exc:
            raise ViewError(str(exc)) from exc
        if (
            not isinstance(component_cls, type)
            or not issubclass(component_cls, ViewComponent)
            or component_cls is ViewComponent
            or inspect.isabstract(component_cls)
        ):
            raise TypeError(
                f"View component '{alias}' must be a concrete ViewComponent subclass."
            )
        self._components[clean_alias] = component_cls
        self._autoloaded_components.pop(clean_alias, None)
        return self

    def component_namespace(
        self,
        module_prefix: str,
        namespace: str,
    ) -> Self:
        """Register a Python package prefix to autoload ``namespace::<component>`` classes."""
        clean_ns = _validate_namespace(namespace)
        try:
            clean_prefix = validate_module_prefix(module_prefix)
        except ValueError as exc:
            raise ViewError(str(exc)) from exc
        self._component_namespaces[clean_ns] = clean_prefix
        stale_keys = [
            k for k in self._autoloaded_components if k.startswith(f"{clean_ns}::")
        ]
        for key in stale_keys:
            self._autoloaded_components.pop(key, None)
        return self

    @property
    def components(self) -> dict[str, type[ViewComponent]]:
        """Return explicitly registered ``ViewComponent`` aliases."""
        return dict(self._components)

    @property
    def component_namespaces(self) -> dict[str, str]:
        """Return registered component autoload namespaces mapped to module prefixes."""
        return dict(self._component_namespaces)

    def clear_caches(self) -> None:
        """Clear compiled/fallback template caches and autoloaded component cache."""
        self._compiled_cache.clear()
        self._fallback_cache.clear()
        self._autoloaded_components.clear()

    def _build_file_loader(
        self,
        search_paths: Sequence[Path],
        env_ref: list[Any],
    ) -> Any:
        if jinja2 is None:
            raise ViewError("Jinja2 is not installed; install 'swiftpy-framework[views]'.")
        raw_paths = [str(p) for p in search_paths]
        fs_loader = jinja2.FileSystemLoader(raw_paths)
        if jinja2 is not _REAL_JINJA2:
            return fs_loader
        resolved_roots = tuple(Path(p).resolve() for p in search_paths)

        def _load_confined(
            template_name: str,
        ) -> tuple[str, str | None, Callable[[], bool] | None] | None:
            try:
                source, filename, uptodate = fs_loader.get_source(
                    env_ref[0], template_name
                )
            except _JINJA_NOT_FOUND_TYPES:
                return None
            if filename is not None:
                resolved_target = Path(filename).resolve()
                if not any(resolved_target.is_relative_to(root) for root in resolved_roots):
                    raise ViewError(
                        f"View '{template_name}' traverses outside configured views directory."
                    )
            return source, filename, uptodate

        return jinja2.FunctionLoader(_load_confined)

    def _get_jinja_env(self) -> Any:
        if jinja2 is None or _jinja_sandbox_env_cls is None:
            return None
        if self._jinja_env is not None:
            return self._jinja_env

        env_ref: list[Any] = [None]
        file_loader = self._build_file_loader(self._paths, env_ref)
        loader: Any = file_loader
        if self._namespaces:
            prefix_map = {
                ns: self._build_file_loader(ns_paths, env_ref)
                for ns, ns_paths in self._namespaces.items()
            }
            prefix_loader = jinja2.PrefixLoader(prefix_map, delimiter="::")
            loader = jinja2.ChoiceLoader([prefix_loader, file_loader])

        created_env = _jinja_sandbox_env_cls(
            loader=loader,
            autoescape=jinja2.select_autoescape(["html", "xml"]),
            enable_async=True,
            auto_reload=self._auto_reload,
            finalize=_finalize_template_value,
        )

        async def _render_component_global(
            comp_name: str,
            props: Mapping[str, Any] | None = None,
            /,
            *,
            slot: str = "",
            **kwargs: Any,
        ) -> Any:
            html_out = await self.render_component(
                comp_name,
                props,
                slot=slot,
                **kwargs,
            )
            return _Markup(html_out) if _Markup is not None else html_out

        created_env.globals["component"] = _render_component_global
        env_ref[0] = created_env
        self._jinja_env = created_env
        return self._jinja_env

    def _resolve_template_sync(
        self,
        raw_name: str,
        namespace: str | None,
        rel_path: str,
    ) -> Path | None:
        roots: Sequence[Path]
        if namespace is not None:
            if namespace not in self._namespaces:
                return None
            roots = self._namespaces[namespace]
        else:
            roots = self._paths

        for root in roots:
            resolved_root = root.resolve()
            candidate = (resolved_root / rel_path).resolve()
            if not candidate.is_relative_to(resolved_root):
                raise ViewError(
                    f"View '{raw_name}' traverses outside configured views directory."
                )
            if candidate.is_file():
                return candidate
        return None

    def _load_template_with_refs_sync(self, env: Any, jinja_key: str) -> Any:
        template = env.get_template(jinja_key)
        if jinja2 is not _REAL_JINJA2 or _jinja_find_referenced_templates is None:
            return template

        loader = getattr(env, "loader", None)
        if loader is None:
            return template

        visited: set[str] = {jinja_key}
        pending: deque[str] = deque([jinja_key])
        while pending and len(visited) < _MAX_PRELOAD_TEMPLATES:
            current = pending.popleft()
            try:
                source, _filename, _uptodate = loader.get_source(env, current)
                ast = env.parse(source)
            except _JINJA_NOT_FOUND_TYPES:
                continue
            for ref in _jinja_find_referenced_templates(ast):
                if (
                    not isinstance(ref, str)
                    or ref in visited
                    or len(visited) >= _MAX_PRELOAD_TEMPLATES
                ):
                    continue
                visited.add(ref)
                try:
                    env.get_template(ref)
                except _JINJA_NOT_FOUND_TYPES:
                    # Missing refs may be conditional or marked 'ignore missing'; let render_async decide.
                    continue
                pending.append(ref)
        return template

    def _resolve_and_read_sync(
        self,
        raw_name: str,
        namespace: str | None,
        rel_path: str,
    ) -> str | None:
        template_path = self._resolve_template_sync(raw_name, namespace, rel_path)
        if template_path is None:
            return None
        return template_path.read_text(encoding="utf-8")

    async def exists(self, name: str) -> bool:
        """Return True when the normalized view template exists inside its allowed search paths."""
        namespace, rel_path = _normalize_view_name(name)
        found = await asyncio.to_thread(
            self._resolve_template_sync, name, namespace, rel_path
        )
        return found is not None

    async def render(
        self,
        name: str,
        data: Mapping[str, Any] | None = None,
    ) -> str:
        """
        Render the named template asynchronously with ``data`` and return HTML text.

        When Jinja2 is installed, renders inside ``SandboxedEnvironment`` with HTML/XML
        autoescaping and ``enable_async=True`` (missing keys render as ``""``, and template
        syntax/sandbox/execution errors raise ``ViewError`` or ``ViewNotFoundError``).
        Otherwise falls back to built-in ``{{ nested.var }}`` HTML/quote-escaped substitution.
        """
        namespace, rel_path = _normalize_view_name(name)
        if data is not None and not isinstance(data, Mapping):
            raise TypeError(
                f"View data must be a Mapping or None, got {type(data).__name__}"
            )
        context: dict[str, Any] = dict(data) if data is not None else {}

        env = self._get_jinja_env()
        if env is not None:
            # The confining Jinja loader resolves and validates the file, so a separate
            # pre-resolution (a second thread hop and filesystem walk) is unnecessary here.
            if namespace is not None and namespace not in self._namespaces:
                raise ViewNotFoundError(f"View [{name}] not found.")
            jinja_key = f"{namespace}::{rel_path}" if namespace is not None else rel_path
            try:
                cached = None if self._auto_reload else self._compiled_cache.get(jinja_key)
                if cached is not None:
                    template = cached
                else:
                    template = await asyncio.to_thread(
                        self._load_template_with_refs_sync, env, jinja_key
                    )
                    if (
                        not self._auto_reload
                        and jinja2 is _REAL_JINJA2
                        and len(self._compiled_cache) < _MAX_TEMPLATE_CACHE_SIZE
                    ):
                        self._compiled_cache[jinja_key] = template
                rendered = await template.render_async(context)
                return str(rendered)
            except asyncio.CancelledError:
                raise
            except ViewError:
                raise
            except _JINJA_NOT_FOUND_TYPES as exc:
                raise ViewNotFoundError(f"View [{name}] not found.") from exc
            except _JINJA_ERROR_TYPES as exc:
                raise ViewError(f"Failed to render view [{name}]: {exc}") from exc
            except Exception as exc:
                raise ViewError(f"Failed to render view [{name}]: {exc}") from exc

        cache_key = f"{namespace or ''}::{rel_path}"
        raw_content: str | None = (
            None if self._auto_reload else self._fallback_cache.get(cache_key)
        )
        if raw_content is None:
            raw_content = await asyncio.to_thread(
                self._resolve_and_read_sync, name, namespace, rel_path
            )
            if raw_content is None:
                raise ViewNotFoundError(f"View [{name}] not found.")
            if not self._auto_reload and len(self._fallback_cache) < _MAX_TEMPLATE_CACHE_SIZE:
                self._fallback_cache[cache_key] = raw_content
        return _render_fallback_string(raw_content, context)

    async def render_component(
        self,
        name: str,
        props: Mapping[str, Any] | None = None,
        *,
        slot: str = "",
        **kwargs: Any,
    ) -> str:
        """
        Render a registered class-based ``ViewComponent``, an autoloaded namespace component,
        or an anonymous template component under ``components/`` (or ``<ns>::components.<name>``).
        """
        try:
            clean_name = validate_component_alias(name)
        except ValueError as exc:
            raise ViewError(str(exc)) from exc

        if props is not None and not isinstance(props, Mapping):
            raise TypeError(
                f"Component props must be a Mapping or None, got {type(props).__name__}."
            )
        merged_props: dict[str, Any] = dict(props) if props is not None else {}
        merged_props.update(kwargs)

        comp_cls: type[ViewComponent] | None = self._components.get(clean_name)
        if comp_cls is None and "::" in clean_name:
            if clean_name in self._autoloaded_components:
                comp_cls = self._autoloaded_components[clean_name]
            else:
                ns, comp_path = clean_name.split("::", 1)
                prefix = self._component_namespaces.get(ns)
                if prefix is not None:
                    try:
                        resolved_cls = await asyncio.to_thread(
                            resolve_component_from_namespace, prefix, comp_path
                        )
                    except ValueError as exc:
                        raise ViewError(str(exc)) from exc
                    if len(self._autoloaded_components) >= _MAX_TEMPLATE_CACHE_SIZE:
                        self._autoloaded_components.clear()
                    if resolved_cls is not None:
                        self._autoloaded_components[clean_name] = resolved_cls
                        comp_cls = resolved_cls
                    elif not self._auto_reload:
                        self._autoloaded_components[clean_name] = None

        if comp_cls is not None:
            effective_slot = (
                str(merged_props["slot"])
                if not slot and "slot" in merged_props and merged_props["slot"] is not None
                else slot
            )
            instance = _instantiate_component(
                comp_cls, merged_props, slot=effective_slot
            )
            result = instance.render()
            if inspect.isawaitable(result):
                result = await result
            if isinstance(result, View):
                view_data: dict[str, Any] = {
                    **instance.data(),
                    "slot": effective_slot,
                    **result.data,
                }
                return await self.render(result.name, view_data)
            if isinstance(result, str):
                return result
            raise ViewError(
                f"ViewComponent '{clean_name}' render() must return View or str, "
                f"got {type(result).__name__}."
            )

        for key in merged_props:
            if not isinstance(key, str) or key.startswith("_"):
                raise ViewError(
                    f"Invalid component prop name {key!r}: private or non-string props are forbidden."
                )

        if "::" in clean_name:
            ns, comp_path = clean_name.split("::", 1)
            template_name = f"{ns}::components.{comp_path}"
        else:
            template_name = f"components.{clean_name}"

        anon_context = dict(merged_props)
        if slot:
            anon_context["slot"] = slot
        else:
            anon_context.setdefault("slot", "")

        try:
            return await self.render(template_name, anon_context)
        except ViewNotFoundError as exc:
            raise ViewNotFoundError(f"View component [{name}] not found.") from exc


def _resolve_active_view_engine() -> ViewEngine:
    try:
        c_inst = get_container()
        if c_inst.has(ViewEngine):
            resolved: ViewEngine = c_inst.resolve(ViewEngine)
            return resolved
        cfg = c_inst.resolve(Config) if c_inst.has(Config) else Config.get_instance()
        return ViewEngine(config=cfg)
    except RuntimeError:
        return ViewEngine(config=Config.get_instance())


class View:
    """
    Lazy, renderable HTML view object returned by ``view()``.
    Can be returned directly from HTTP route handlers, rendered via ``await v.render()``,
    converted via ``await v.to_response()``, or attached to ``MailMessage(view=...)``.
    """

    _is_swiftpy_view: ClassVar[bool] = True

    def __init__(
        self,
        name: str,
        data: Mapping[str, Any] | None = None,
        *,
        status_code: int = 200,
        headers: (
            Mapping[str, str]
            | Sequence[tuple[str, str]]
            | ResponseHeaders
            | None
        ) = None,
        engine: ViewEngine | None = None,
    ) -> None:
        _normalize_view_name(name)
        if data is not None and not isinstance(data, Mapping):
            raise TypeError(
                f"View data must be a Mapping or None, got {type(data).__name__}"
            )
        self._name = name
        self._data: dict[str, Any] = dict(data) if data is not None else {}
        self._status_code = _validate_status_code(status_code)
        self._headers = ResponseHeaders(headers)
        self._engine = engine

    @property
    def name(self) -> str:
        """Template name supplied to ``view()``."""
        return self._name

    @property
    def data(self) -> dict[str, Any]:
        """Shallow copy of the template context mapping."""
        return dict(self._data)

    @property
    def status_code(self) -> int:
        """HTTP status code used when converting this View to a Response."""
        return self._status_code

    @property
    def headers(self) -> ResponseHeaders:
        """Headers attached to the converted HTTP Response."""
        return self._headers

    @overload
    def with_data(self, key: str, value: Any, /) -> Self: ...

    @overload
    def with_data(self, data: Mapping[str, Any], /, **kwargs: Any) -> Self: ...

    @overload
    def with_data(self, /, **kwargs: Any) -> Self: ...

    def with_data(
        self,
        key_or_data: str | Mapping[str, Any] | None = None,
        value: Any = _MISSING,
        /,
        **kwargs: Any,
    ) -> Self:
        """Bind additional template variables fluently onto this ``View``."""
        if isinstance(key_or_data, str):
            if value is _MISSING or kwargs:
                raise TypeError(
                    "with_data(key, value) requires both a string key and a value with no extra keyword arguments."
                )
            self._data[key_or_data] = value
            return self
        if value is not _MISSING:
            raise TypeError(
                "with_data() accepts either (key, value) or a Mapping with optional keyword arguments."
            )
        if key_or_data is not None:
            if not isinstance(key_or_data, Mapping):
                raise TypeError(
                    f"with_data() expected str or Mapping, got {type(key_or_data).__name__}"
                )
            self._data.update(key_or_data)
        if kwargs:
            self._data.update(kwargs)
        return self

    def with_status(self, status_code: int) -> Self:
        """Set the HTTP status code used by ``to_response()``."""
        self._status_code = _validate_status_code(status_code)
        return self

    def with_headers(
        self,
        headers: Mapping[str, str] | Sequence[tuple[str, str]] | ResponseHeaders,
    ) -> Self:
        """Merge additional HTTP response headers onto this ``View``."""
        self._headers.update(headers)
        return self

    async def render(self) -> str:
        """Render the view template to an HTML string."""
        engine = self._engine if self._engine is not None else _resolve_active_view_engine()
        return await engine.render(self._name, self._data)

    async def to_response(
        self,
        *,
        status_code: int | None = None,
        headers: (
            Mapping[str, str]
            | Sequence[tuple[str, str]]
            | ResponseHeaders
            | None
        ) = None,
    ) -> Response:
        """Render the view template and wrap it in an HTML ``Response``."""
        effective_status = (
            _validate_status_code(status_code)
            if status_code is not None
            else self._status_code
        )
        merged_headers = ResponseHeaders(self._headers)
        if headers is not None:
            merged_headers.update(headers)
        if "content-type" not in merged_headers:
            merged_headers["content-type"] = "text/html; charset=utf-8"

        rendered = await self.render()
        return Response(
            content=rendered,
            status_code=effective_status,
            headers=merged_headers,
        )

    def __repr__(self) -> str:
        return f"View(name={self._name!r}, status_code={self._status_code})"


def view(
    template: str,
    data: Mapping[str, Any] | None = None,
    *,
    status_code: int = 200,
    headers: (
        Mapping[str, str]
        | Sequence[tuple[str, str]]
        | ResponseHeaders
        | None
    ) = None,
    engine: ViewEngine | None = None,
) -> View:
    """Retrieve a renderable ``View`` instance for ``template`` (e.g. ``'auth.login'``)."""
    return View(
        template,
        data=data,
        status_code=status_code,
        headers=headers,
        engine=engine,
    )


__all__ = [
    "View",
    "ViewEngine",
    "ViewError",
    "ViewNotFoundError",
    "view",
]
