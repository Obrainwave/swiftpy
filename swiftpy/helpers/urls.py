"""
URL generation, reverse action routing, asset URLs, and redirect helpers.
"""

from __future__ import annotations

import inspect
import math
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, Final
from urllib.parse import quote, urlencode, urlsplit
from uuid import UUID

from swiftpy.core.config import Config, ConfigurationError
from swiftpy.core.container import get_container
from swiftpy.core.container_exceptions import BindingNotFoundError, ResolutionError
from swiftpy.core.context import Context
from swiftpy.http.request import Request
from swiftpy.http.response import Response, ResponseHeaders
from swiftpy.http.router import Route, Router

_ALLOWED_REDIRECT_STATUSES: Final[frozenset[int]] = frozenset({301, 302, 303, 307, 308})


class UrlGenerationError(ValueError):
    """Raised when a URL, asset path, redirect target, or controller action URL cannot be built."""


def _config() -> Config | None:
    """Return the active container's Config if bound, else None."""
    try:
        c_inst = get_container()
    except RuntimeError:
        return None
    if not c_inst.has(Config):
        return None
    resolved: Config = c_inst.resolve(Config)
    return resolved


def _active_request() -> Request | None:
    """Return the active request from task-scoped Context if present."""
    req = Context.get("request")
    return req if isinstance(req, Request) else None


def _has_control_or_backslash(value: str) -> bool:
    return "\\" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_url_text(value: object, *, name: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str, got {type(value).__name__}")
    if _has_control_or_backslash(value):
        raise UrlGenerationError(
            f"{name} must not contain control characters or backslashes."
        )
    if not allow_empty and not value.strip():
        raise UrlGenerationError(f"{name} must not be empty.")
    return value


def _is_absolute_http_url(value: str) -> bool:
    if any(ch.isspace() for ch in value):
        return False
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme.lower() in {"http", "https"}
        and bool(parsed.netloc)
        and bool(parsed.hostname)
    )


def _apply_absolute_scheme(url: str, *, secure: bool | None) -> str:
    if secure is None:
        return url
    target_scheme = "https" if secure else "http"
    scheme_prefix, sep, rest = url.partition("://")
    if not sep or scheme_prefix.lower() == target_scheme:
        return url
    return f"{target_scheme}://{rest}"


def _parse_configured_origin(raw: object, *, key_name: str) -> tuple[str, str, str]:
    if not isinstance(raw, str):
        raise ConfigurationError(
            f"Configuration '{key_name}' must be a valid HTTP(S) URL string."
        )
    cleaned = raw.strip()
    if not cleaned or _has_control_or_backslash(cleaned) or any(ch.isspace() for ch in cleaned):
        raise ConfigurationError(
            f"Configuration '{key_name}' must be a valid HTTP(S) URL without whitespace or backslashes."
        )
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as exc:
        raise ConfigurationError(
            f"Configuration '{key_name}' is not a valid URL: {exc}"
        ) from exc

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ConfigurationError(
            f"Configuration '{key_name}' must be an absolute http:// or https:// URL."
        )
    if parsed.username is not None or parsed.password is not None:
        raise ConfigurationError(
            f"Configuration '{key_name}' must not embed credentials."
        )
    if parsed.query or parsed.fragment:
        raise ConfigurationError(
            f"Configuration '{key_name}' must not contain query or fragment components."
        )
    base_path = parsed.path.rstrip("/")
    return scheme, parsed.netloc, base_path


def _origin(*, secure: bool | None, is_asset: bool) -> tuple[str, str, str]:
    """
    Resolve (scheme, netloc, base_path) without reading untrusted Host headers.

    Precedence:
      1. ``app.asset_url`` (when ``is_asset=True`` and non-empty)
      2. ``app.url`` (or top-level ``url``)
      3. Active request ASGI ``scope['server']``
      4. Raise ``ConfigurationError``
    """
    cfg = _config()
    req = _active_request()

    if is_asset and cfg is not None:
        raw_asset_url = cfg.get("app.asset_url") if cfg.has("app.asset_url") else cfg.get("asset_url")
        if raw_asset_url is not None and raw_asset_url != "":
            cfg_scheme, netloc, base_path = _parse_configured_origin(
                raw_asset_url, key_name="app.asset_url"
            )
            if secure is True:
                resolved_scheme = "https"
            elif secure is False:
                resolved_scheme = "http"
            else:
                resolved_scheme = cfg_scheme
            return resolved_scheme, netloc, base_path

    if cfg is not None:
        raw_app_url = cfg.get("app.url") if cfg.has("app.url") else cfg.get("url")
        if raw_app_url is not None and raw_app_url != "":
            cfg_scheme, netloc, base_path = _parse_configured_origin(
                raw_app_url, key_name="app.url"
            )
            if secure is True:
                resolved_scheme = "https"
            elif secure is False:
                resolved_scheme = "http"
            else:
                req_scheme = req.scheme.lower() if req is not None else ""
                if cfg_scheme == "https" or req_scheme == "https":
                    resolved_scheme = "https"
                else:
                    resolved_scheme = cfg_scheme
            return resolved_scheme, netloc, base_path

    if req is not None:
        server = req.scope.get("server")
        if isinstance(server, (tuple, list)) and len(server) == 2:
            raw_host, raw_port = server[0], server[1]
            if (
                isinstance(raw_host, str)
                and raw_host.strip()
                and not _has_control_or_backslash(raw_host)
                and not any(ch.isspace() or ch in "/@?#" for ch in raw_host)
            ):
                host = raw_host.strip()
                if ":" in host and not (host.startswith("[") and host.endswith("]")):
                    host = f"[{host}]"
                req_scheme = req.scheme.lower()
                base_req_scheme = req_scheme if req_scheme in {"http", "https"} else "http"
                if secure is True:
                    resolved_scheme = "https"
                elif secure is False:
                    resolved_scheme = "http"
                else:
                    resolved_scheme = base_req_scheme

                netloc = host
                if raw_port is not None:
                    if (
                        isinstance(raw_port, bool)
                        or not isinstance(raw_port, int)
                        or not (1 <= raw_port <= 65535)
                    ):
                        raise ConfigurationError(
                            f"Invalid ASGI scope server port: {raw_port!r}"
                        )
                    is_default_port = (
                        (resolved_scheme == "http" and raw_port == 80)
                        or (resolved_scheme == "https" and raw_port == 443)
                        or (
                            secure is True
                            and base_req_scheme == "http"
                            and raw_port == 80
                        )
                        or (
                            secure is False
                            and base_req_scheme == "https"
                            and raw_port == 443
                        )
                    )
                    if not is_default_port:
                        netloc = f"{host}:{raw_port}"
                return resolved_scheme, netloc, ""

    raise ConfigurationError(
        "Cannot generate absolute URL: configure 'app.url' (APP_URL) or run within an HTTP request with ASGI server metadata."
    )


def _normalize_relative_url_parts(raw_path: str) -> tuple[str, str, str]:
    """Normalize a relative URL path while preserving optional query and fragment."""
    try:
        parsed = urlsplit(raw_path)
    except ValueError as exc:
        raise UrlGenerationError(f"Malformed URL path {raw_path!r}: {exc}") from exc

    # Treat non-http(s) scheme-like prefixes (e.g. 'javascript:...') and '//host'
    # as literal relative path segments rather than authorities or schemes.
    if parsed.scheme or raw_path.startswith("//"):
        path_only = raw_path.lstrip("/")
        quoted_path = quote(path_only, safe="/%:@!$&'()*+,;=~")
        return quoted_path, "", ""

    clean_path = parsed.path.lstrip("/")
    quoted_path = quote(clean_path, safe="/%:@!$&'()*+,;=~") if clean_path else ""
    quoted_query = quote(parsed.query, safe="=&+%:@!$'()*,;/?~") if parsed.query else ""
    quoted_frag = quote(parsed.fragment, safe="%:@!$&'()*+,;=~/?") if parsed.fragment else ""
    return quoted_path, quoted_query, quoted_frag


def _assemble_url(
    scheme: str,
    netloc: str,
    base_path: str,
    rel_path: str,
    query: str = "",
    fragment: str = "",
    *,
    trailing_slash_if_empty: bool = False,
) -> str:
    prefix = f"{scheme}://{netloc}{base_path}"
    if rel_path:
        out = f"{prefix}/{rel_path}"
    elif trailing_slash_if_empty and not base_path:
        out = f"{prefix}/"
    else:
        out = prefix
    if query:
        out = f"{out}?{query}"
    if fragment:
        out = f"{out}#{fragment}"
    return out


def _canonical_handler(fn: Any) -> Any:
    raw = getattr(fn, "__func__", fn)
    return inspect.unwrap(raw)


def _validate_scalar_segment(value: object, *, label: str) -> str:
    if value is None or isinstance(value, bool):
        raise UrlGenerationError(
            f"{label} must be a non-empty str, int, finite float, or UUID (got {type(value).__name__})."
        )
    if isinstance(value, float):
        if not math.isfinite(value):
            raise UrlGenerationError(f"{label} must be a finite float (got {value!r}).")
        text = str(value)
    elif isinstance(value, (str, int, UUID)):
        text = str(value)
    else:
        raise UrlGenerationError(
            f"{label} must be a non-empty str, int, finite float, or UUID (got {type(value).__name__})."
        )
    if not text or _has_control_or_backslash(text):
        raise UrlGenerationError(
            f"{label} must be non-empty and must not contain control characters or backslashes."
        )
    if "/" in text:
        raise UrlGenerationError(f"{label} must not contain '/': {text!r}.")
    return quote(text, safe="")


def _normalize_query_value(value: object, *, key: str) -> Any:
    if isinstance(value, str):
        if _has_control_or_backslash(value):
            raise UrlGenerationError(
                f"Query parameter '{key}' must not contain control characters or backslashes."
            )
        return value
    if isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, memoryview)):
        cleaned: list[Any] = []
        for item in value:
            if item is None:
                continue
            if isinstance(item, str):
                if _has_control_or_backslash(item):
                    raise UrlGenerationError(
                        f"Query parameter '{key}' must not contain control characters or backslashes."
                    )
                cleaned.append(item)
            elif isinstance(item, (int, float, bool)):
                cleaned.append(item)
            else:
                raise UrlGenerationError(
                    f"Unsupported query parameter item type for '{key}': {type(item).__name__}"
                )
        return cleaned
    raise UrlGenerationError(
        f"Unsupported query parameter type for '{key}': {type(value).__name__}"
    )


def find_route_for_handler(
    router: Router,
    target: Any,
    *,
    param_keys: AbstractSet[str] | None = None,
) -> Route:
    """Resolve the best matching non-WebSocket Route for a handler or (Controller, method) pair."""
    target_cls: type[Any] | None = None
    bound_instance: object | None = None

    if isinstance(target, (tuple, list)):
        if len(target) != 2:
            raise TypeError(
                "Action tuple/list target must contain exactly (ControllerClass, method_name)."
            )
        cls_obj, method_name = target[0], target[1]
        if not isinstance(cls_obj, type) or not isinstance(method_name, str):
            raise TypeError(
                "Action tuple/list target must be (type, str)."
            )
        if not method_name.strip() or method_name.startswith("_"):
            raise UrlGenerationError(f"Invalid controller method name: {method_name!r}")
        handler = getattr(cls_obj, method_name, None)
        if handler is None or not callable(handler):
            raise UrlGenerationError(
                f"Controller '{cls_obj.__name__}' has no callable action '{method_name}'."
            )
        target_cls = cls_obj
    elif callable(target) and not isinstance(target, type):
        handler = target
        self_obj = getattr(target, "__self__", None)
        if inspect.ismethod(target) and self_obj is not None and not isinstance(self_obj, type):
            bound_instance = self_obj
            target_cls = type(self_obj)
    else:
        raise TypeError(
            "Action target must be a route handler callable or (ControllerClass, 'method') pair."
        )

    canonical_target = _canonical_handler(handler)

    handler_index = getattr(router, "_http_routes_by_handler", None)
    unhashable_routes = getattr(router, "_unhashable_http_routes", None)
    route_pool: Sequence[Route]
    if isinstance(handler_index, dict):
        try:
            indexed = handler_index.get(canonical_target, ())
        except TypeError:
            indexed = unhashable_routes if isinstance(unhashable_routes, list) else router.routes
        route_pool = indexed
    else:
        route_pool = router.routes

    exact_bound_matches: list[Route] = []
    exact_class_matches: list[Route] = []
    subclass_matches: list[Route] = []
    callable_matches: list[Route] = []

    for route in route_pool:
        if route.is_websocket:
            continue
        if _canonical_handler(route.handler) is not canonical_target:
            continue

        if bound_instance is not None:
            route_self = getattr(route.handler, "__self__", None)
            if inspect.ismethod(route.handler) and route_self is bound_instance:
                exact_bound_matches.append(route)
                continue

        if target_cls is not None:
            route_ctrl = Router._resolve_unbound_controller_class(route)
            route_self = getattr(route.handler, "__self__", None)
            if route_ctrl is target_cls or (
                inspect.ismethod(route.handler) and type(route_self) is target_cls
            ):
                exact_class_matches.append(route)
                continue
            if inspect.ismethod(route.handler) and isinstance(route_self, target_cls):
                subclass_matches.append(route)
                continue

        callable_matches.append(route)

    candidates = (
        exact_bound_matches
        or exact_class_matches
        or subclass_matches
        or callable_matches
    )
    if not candidates:
        raise UrlGenerationError(f"No HTTP route registered for action {target!r}.")

    if param_keys is not None:
        return min(
            candidates,
            key=lambda r: (
                sum(1 for p in r.param_names if p not in param_keys),
                0 if r.method == "GET" else 1,
                -len(r.param_names),
                r.order,
            ),
        )
    return min(candidates, key=lambda r: (0 if r.method == "GET" else 1, r.order))


def asset(path: str, secure: bool | None = None) -> str:
    """Generate a URL for a static asset using ``app.asset_url`` or the application origin."""
    raw = _validate_url_text(path, name="asset path", allow_empty=True)
    if _is_absolute_http_url(raw):
        return _apply_absolute_scheme(raw, secure=secure)

    scheme, netloc, base_path = _origin(secure=secure, is_asset=True)
    rel_path, query, fragment = _normalize_relative_url_parts(raw)
    return _assemble_url(
        scheme,
        netloc,
        base_path,
        rel_path,
        query,
        fragment,
        trailing_slash_if_empty=(raw == "/"),
    )


def secure_asset(path: str) -> str:
    """Generate an HTTPS URL for a static asset."""
    return asset(path, secure=True)


def secure_url(
    path: str,
    parameters: Sequence[str | int | float | UUID] = (),
) -> str:
    """Generate a fully qualified HTTPS URL for a relative path and optional path segments."""
    raw = _validate_url_text(path, name="url path", allow_empty=True)
    if isinstance(parameters, (str, bytes, bytearray, memoryview)) or not isinstance(
        parameters, Sequence
    ):
        raise TypeError(
            f"secure_url() parameters must be a Sequence of str/int/float/UUID, got {type(parameters).__name__}"
        )

    encoded_segments = [
        _validate_scalar_segment(seg, label="URL segment") for seg in parameters
    ]

    if _is_absolute_http_url(raw):
        upgraded = _apply_absolute_scheme(raw, secure=True)
        if not encoded_segments:
            return upgraded
        parsed = urlsplit(upgraded)
        base_part = f"https://{parsed.netloc}{parsed.path.rstrip('/')}"
        suffix = "/".join(encoded_segments)
        out = f"{base_part}/{suffix}"
        if parsed.query:
            out = f"{out}?{parsed.query}"
        if parsed.fragment:
            out = f"{out}#{parsed.fragment}"
        return out

    scheme, netloc, base_path = _origin(secure=True, is_asset=False)
    rel_path, query, fragment = _normalize_relative_url_parts(raw)
    if encoded_segments:
        base_rel = rel_path.rstrip("/")
        joined_segments = "/".join(encoded_segments)
        rel_path = f"{base_rel}/{joined_segments}" if base_rel else joined_segments

    return _assemble_url(
        scheme,
        netloc,
        base_path,
        rel_path,
        query,
        fragment,
        trailing_slash_if_empty=(raw == "/" and not encoded_segments),
    )


def action(
    target: Any,
    parameters: Mapping[str, Any] | None = None,
    *,
    absolute: bool = True,
) -> str:
    """Generate a URL for a registered route handler or ``(Controller, 'method')`` pair."""
    if parameters is not None and not isinstance(parameters, Mapping):
        raise TypeError(
            f"action() parameters must be a Mapping or None, got {type(parameters).__name__}"
        )

    try:
        c_inst = get_container()
    except RuntimeError as exc:
        raise ResolutionError("Application container not bootstrapped") from exc

    if not c_inst.has(Router):
        raise BindingNotFoundError("Router is not registered in the container.")
    router: Router = c_inst.resolve(Router)

    params_dict: dict[str, Any] = dict(parameters) if parameters is not None else {}
    for k in params_dict:
        if not isinstance(k, str) or not k or _has_control_or_backslash(k):
            raise UrlGenerationError(f"Invalid action parameter key: {k!r}")

    route = find_route_for_handler(router, target, param_keys=params_dict.keys())

    path = route.path
    used_keys: set[str] = set()
    for p_name in route.param_names:
        if p_name not in params_dict:
            raise UrlGenerationError(
                f"Missing required route parameter '{p_name}' for route '{route.path}'."
            )
        encoded = _validate_scalar_segment(
            params_dict[p_name], label=f"Route parameter '{p_name}'"
        )
        path = path.replace(f"{{{p_name}}}", encoded)
        used_keys.add(p_name)

    query_pairs: list[tuple[str, Any]] = []
    for k, v in params_dict.items():
        if k in used_keys or v is None:
            continue
        query_pairs.append((k, _normalize_query_value(v, key=k)))

    query_str = urlencode(query_pairs, doseq=True) if query_pairs else ""
    rel_with_query = f"{path}?{query_str}" if query_str else path

    if not absolute:
        return rel_with_query

    scheme, netloc, base_path = _origin(secure=None, is_asset=False)
    return f"{scheme}://{netloc}{base_path}{rel_with_query}"


def redirect(
    to: str,
    status: int = 302,
    headers: (
        Mapping[str, str]
        | Sequence[tuple[str, str]]
        | ResponseHeaders
        | None
    ) = None,
    secure: bool | None = None,
) -> Response:
    """Create an HTTP redirect ``Response`` with a validated ``Location`` header."""
    if (
        isinstance(status, bool)
        or not isinstance(status, int)
        or status not in _ALLOWED_REDIRECT_STATUSES
    ):
        raise ValueError(
            f"Redirect status must be one of {sorted(_ALLOWED_REDIRECT_STATUSES)}, got {status!r}"
        )

    raw_to = _validate_url_text(to, name="redirect target", allow_empty=False)
    if any(ch.isspace() for ch in raw_to):
        raise UrlGenerationError(
            "redirect target must not contain whitespace characters."
        )
    if raw_to.startswith("//"):
        raise UrlGenerationError(
            "Protocol-relative redirect targets ('//...') are not permitted."
        )

    if _is_absolute_http_url(raw_to):
        location = _apply_absolute_scheme(raw_to, secure=secure)
    else:
        try:
            parsed = urlsplit(raw_to)
            _ = parsed.port
        except ValueError as exc:
            raise UrlGenerationError(f"Malformed redirect target {raw_to!r}: {exc}") from exc
        if parsed.scheme:
            if parsed.scheme.lower() in {"http", "https"}:
                raise UrlGenerationError(f"Malformed absolute redirect target {raw_to!r}.")
            raise UrlGenerationError(
                f"Unsupported redirect URI scheme {parsed.scheme!r}."
            )
        if secure is not None:
            scheme, netloc, base_path = _origin(secure=secure, is_asset=False)
            rel_path, query, fragment = _normalize_relative_url_parts(raw_to)
            location = _assemble_url(
                scheme,
                netloc,
                base_path,
                rel_path,
                query,
                fragment,
                trailing_slash_if_empty=(raw_to == "/"),
            )
        else:
            location = raw_to

    response = Response(b"", status_code=status, headers=headers)
    response.headers["Location"] = location
    return response


def to_action(
    target: Any,
    parameters: Mapping[str, Any] | None = None,
    status: int = 302,
    headers: (
        Mapping[str, str]
        | Sequence[tuple[str, str]]
        | ResponseHeaders
        | None
    ) = None,
) -> Response:
    """Generate a redirect ``Response`` targeting a registered controller action."""
    target_url = action(target, parameters, absolute=True)
    return redirect(target_url, status=status, headers=headers)


__all__ = [
    "UrlGenerationError",
    "action",
    "asset",
    "redirect",
    "secure_asset",
    "secure_url",
    "to_action",
]
