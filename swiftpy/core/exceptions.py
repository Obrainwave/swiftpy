"""
Centralized application exception handling, reporting, throttling, and response
rendering for SwiftPY.
"""

from __future__ import annotations

import ast
import asyncio
import builtins
import concurrent.futures
import hashlib
import inspect
import logging
import traceback
import types
import weakref
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Final,
    Literal,
    Optional,
    Self,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    overload,
)

from swiftpy.auth.exceptions import AuthenticationError
from swiftpy.cache.rate_limiter import Limit, RateLimiter, RateLimiterManager, Unlimited
from swiftpy.core._error_pages import (
    CustomErrorEngineCache,
    create_builtin_error_engine,
    render_html_error_response,
)
from swiftpy.core.container import Container, get_container
from swiftpy.core.container_exceptions import CircularDependencyError, ResolutionError
from swiftpy.core.context import Context
from swiftpy.database.exceptions import ModelNotFoundError, RecordNotFoundError
from swiftpy.filesystem.exceptions import FileValidationError
from swiftpy.http.exceptions import (
    BadRequestError,
    ClientDisconnect,
    ForbiddenError,
    HttpException,
    InternalServerError,
    MethodNotAllowedError,
    NotFoundError,
    PayloadTooLargeError,
    ShouldntReport,
    TooManyRequestsError,
    UnauthorizedError,
    ValidationError,
    abort,
    abort_if,
    abort_unless,
)
from swiftpy.http.response import Response, json_response, unprocessable
from swiftpy.logging.channels import parse_log_level
from swiftpy.logging.manager import _sanitize_context, _serialize_context
from swiftpy.support.debug import DumpAndDie
from swiftpy.support.lottery import Lottery
from swiftpy.validation.exceptions import ValidationException
from swiftpy.views.engine import View, ViewEngine

if TYPE_CHECKING:
    from swiftpy.http.request import Request

logger = logging.getLogger("swiftpy.core.exceptions")

_MAX_FALLBACK_DEDUP_SIZE: Final[int] = 1024
_MAX_BACKGROUND_REPORT_TASKS: Final[int] = 256
_MAX_EXC_METHOD_CACHE_SIZE: Final[int] = 256
_UNRESOLVED: Final[object] = object()

DEFAULT_INTERNAL_DONT_REPORT: Final[tuple[type[Exception], ...]] = (
    NotFoundError,
    ModelNotFoundError,
    RecordNotFoundError,
    UnauthorizedError,
    AuthenticationError,
    ForbiddenError,
    MethodNotAllowedError,
    ValidationError,
    ValidationException,
    FileValidationError,
    TooManyRequestsError,
    DumpAndDie,
    ClientDisconnect,
)


def _extract_closure_locals(func: Callable[..., Any]) -> dict[str, Any]:
    raw_func = getattr(func, "__func__", func)
    code = getattr(raw_func, "__code__", None)
    closure = getattr(raw_func, "__closure__", None)
    if code is None or not closure:
        return {}
    localns: dict[str, Any] = {}
    for name, cell in zip(code.co_freevars, closure, strict=False):
        try:
            localns[name] = cell.cell_contents
        except ValueError:
            continue
    return localns


def _capture_caller_locals() -> dict[str, Any]:
    frame = inspect.currentframe()
    cur = frame.f_back if frame is not None else None
    try:
        while cur is not None and cur.f_globals.get("__name__") == __name__:
            cur = cur.f_back
        return dict(cur.f_locals) if cur is not None else {}
    finally:
        cur = None
        del frame


def _close_awaitable(obj: Any) -> None:
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        close_fn()


def _safe_resolve_ast_node(
    node: ast.AST,
    namespace: Mapping[str, Any],
) -> Any:
    if isinstance(node, ast.Name):
        if node.id in namespace:
            return namespace[node.id]
        return getattr(builtins, node.id, _UNRESOLVED)
    if isinstance(node, ast.Constant):
        if node.value is None:
            return type(None)
        return _UNRESOLVED
    if isinstance(node, ast.Attribute):
        if node.attr.startswith("_"):
            return _UNRESOLVED
        base = _safe_resolve_ast_node(node.value, namespace)
        if base is _UNRESOLVED:
            return _UNRESOLVED
        return getattr(base, node.attr, _UNRESOLVED)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _safe_resolve_ast_node(node.left, namespace)
        right = _safe_resolve_ast_node(node.right, namespace)
        if left is _UNRESOLVED or right is _UNRESOLVED:
            return _UNRESOLVED
        try:
            return left | right
        except TypeError:
            return _UNRESOLVED
    if isinstance(node, ast.Subscript):
        base = _safe_resolve_ast_node(node.value, namespace)
        if base is Annotated:
            if isinstance(node.slice, ast.Tuple) and node.slice.elts:
                return _safe_resolve_ast_node(node.slice.elts[0], namespace)
            return _safe_resolve_ast_node(node.slice, namespace)
        if base is Optional:
            inner = _safe_resolve_ast_node(node.slice, namespace)
            if inner is _UNRESOLVED:
                return _UNRESOLVED
            try:
                return inner | None
            except TypeError:
                return _UNRESOLVED
        if base is Union:
            elts = (
                node.slice.elts
                if isinstance(node.slice, ast.Tuple)
                else [node.slice]
            )
            acc: Any = _UNRESOLVED
            for elt in elts:
                resolved_elt = _safe_resolve_ast_node(elt, namespace)
                if resolved_elt is _UNRESOLVED:
                    return _UNRESOLVED
                if acc is _UNRESOLVED:
                    acc = resolved_elt
                else:
                    try:
                        acc = acc | resolved_elt
                    except TypeError:
                        return _UNRESOLVED
            return acc
    return _UNRESOLVED


def _resolve_annotation_str(
    expr: str,
    namespace: Mapping[str, Any],
) -> Any:
    cleaned = expr.strip()
    if not cleaned:
        return expr
    if cleaned in namespace:
        return namespace[cleaned]
    try:
        parsed = ast.parse(cleaned, mode="eval")
    except SyntaxError:
        return expr
    resolved = _safe_resolve_ast_node(parsed.body, namespace)
    return expr if resolved is _UNRESOLVED else resolved


def _safe_get_type_hints(
    func: Callable[..., Any],
    *,
    extra_locals: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    localns: dict[str, Any] = {}
    if extra_locals:
        localns.update(extra_locals)
    localns.update(_extract_closure_locals(func))
    try:
        return get_type_hints(func, localns=localns or None)
    except (AttributeError, NameError, TypeError, ValueError):
        return {}


def _resolve_annotation_fallback(
    func: Callable[..., Any],
    param: inspect.Parameter,
    hints: Mapping[str, Any],
    *,
    extra_locals: Mapping[str, Any] | None = None,
) -> Any:
    if param.name in hints:
        return hints[param.name]
    ann = param.annotation
    if isinstance(ann, str):
        raw_func = getattr(func, "__func__", func)
        globs = getattr(raw_func, "__globals__", None)
        namespace: dict[str, Any] = {}
        if isinstance(globs, Mapping):
            namespace.update(globs)
        if extra_locals:
            namespace.update(extra_locals)
        namespace.update(_extract_closure_locals(func))
        return _resolve_annotation_str(ann, namespace)
    return ann


def _is_request_annotation(hint: Any) -> bool:
    if hint is inspect.Parameter.empty:
        return False
    if isinstance(hint, str):
        base = hint.split("[", 1)[0].split("|", 1)[0].strip().rsplit(".", 1)[-1]
        return base in {"Request", "HttpRequest"}
    origin = get_origin(hint)
    if origin is Annotated:
        args = get_args(hint)
        return _is_request_annotation(args[0]) if args else False
    if origin in (Union, types.UnionType):
        return any(
            _is_request_annotation(arg)
            for arg in get_args(hint)
            if arg is not type(None)
        )
    return getattr(hint, "__name__", "") in {"Request", "HttpRequest"}


def _is_request_param(name: str, hint: Any) -> bool:
    return name.lower() in {"request", "req"} or _is_request_annotation(hint)


def _extract_exception_types(annotation: Any) -> tuple[type[Exception], ...]:
    if (
        annotation is inspect.Parameter.empty
        or annotation is Any
        or annotation is object
    ):
        return ()
    if isinstance(annotation, type):
        if issubclass(annotation, Exception):
            return (annotation,)
        if annotation is BaseException:
            return (Exception,)
        return ()
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        return _extract_exception_types(args[0]) if args else ()
    if origin in (Union, types.UnionType):
        collected: list[type[Exception]] = []
        for arg in get_args(annotation):
            if arg is type(None):
                continue
            for exc_cls in _extract_exception_types(arg):
                if exc_cls not in collected:
                    collected.append(exc_cls)
        return tuple(collected)
    return ()


def _normalize_exception_type_arg(
    exc_types: object,
    *,
    method_name: str,
) -> tuple[type[Exception], ...]:
    items: Iterable[Any]
    if isinstance(exc_types, type):
        items = (exc_types,)
    elif isinstance(exc_types, (str, bytes)) or not isinstance(exc_types, Iterable):
        raise TypeError(
            f"{method_name}() expects an Exception class or iterable of Exception classes, "
            f"got {type(exc_types).__name__}."
        )
    else:
        items = exc_types

    normalized: list[type[Exception]] = []
    for item in items:
        if not isinstance(item, type) or not issubclass(item, Exception):
            raise TypeError(
                f"{method_name}() entries must be Exception subclasses, got {item!r}."
            )
        if item not in normalized:
            normalized.append(item)
    return tuple(normalized)


def _infer_exception_handler_order(
    handler: Callable[..., Any],
    *,
    exception_type: type[Exception] | None = None,
) -> tuple[str, str]:
    """Resolve the supported (request, exc) or (exc, request) convention."""
    try:
        sig = inspect.signature(handler)
    except (ValueError, TypeError) as exc:
        raise TypeError(f"Invalid exception handler signature for {handler!r}") from exc

    params = list(sig.parameters.values())
    if len(params) != 2:
        raise TypeError(
            "Exception handlers must accept exactly two parameters: (request, exc) or (exc, request)."
        )

    caller_locals = _capture_caller_locals()
    hints = _safe_get_type_hints(handler, extra_locals=caller_locals)

    first_name = params[0].name.lower()
    second_name = params[1].name.lower()
    first_hint = _resolve_annotation_fallback(
        handler, params[0], hints, extra_locals=caller_locals
    )
    second_hint = _resolve_annotation_fallback(
        handler, params[1], hints, extra_locals=caller_locals
    )

    request_like = _is_request_param(first_name, first_hint)
    exception_like = first_name in {"exc", "error"} or (
        exception_type is not None
        and isinstance(first_hint, type)
        and issubclass(first_hint, BaseException)
        and issubclass(first_hint, exception_type)
    )
    second_request_like = _is_request_param(second_name, second_hint)
    second_exception_like = second_name in {"exc", "error"} or (
        exception_type is not None
        and isinstance(second_hint, type)
        and issubclass(second_hint, BaseException)
        and issubclass(second_hint, exception_type)
    )

    if request_like and second_exception_like:
        return "request_first", "request_first"
    if exception_like and second_request_like:
        return "exception_first", "exception_first"

    if first_name in {"request", "req"} and second_name in {"exc", "error"}:
        return "request_first", "request_first"
    if first_name in {"exc", "error"} and second_name in {"request", "req"}:
        return "exception_first", "exception_first"

    if request_like and second_request_like:
        raise TypeError(
            "Ambiguous exception handler signature: both parameters appear to be Request-like. "
            "Use (request, exc) or (exc, request) with explicit annotations."
        )
    if exception_like and second_exception_like:
        raise TypeError(
            "Ambiguous exception handler signature: both parameters appear to be exception-like. "
            "Use (request, exc) or (exc, request) with explicit annotations."
        )

    raise TypeError(
        "Unsupported exception handler signature; expected (request, exc) or (exc, request)."
    )


def _is_response_annotation(hint: Any) -> bool:
    if hint is inspect.Parameter.empty:
        return False
    if isinstance(hint, str):
        base = hint.split("[", 1)[0].split("|", 1)[0].strip().rsplit(".", 1)[-1]
        return base == "Response"
    origin = get_origin(hint)
    if origin is Annotated:
        args = get_args(hint)
        return _is_response_annotation(args[0]) if args else False
    if origin in (Union, types.UnionType):
        return any(
            _is_response_annotation(arg)
            for arg in get_args(hint)
            if arg is not type(None)
        )
    return hint is Response or getattr(hint, "__name__", "") == "Response"


def _is_response_param(name: str, hint: Any) -> bool:
    return name.lower() in {"response", "resp", "res"} or _is_response_annotation(hint)


def _has_concrete_di_annotation(hint: Any) -> bool:
    return (
        hint is not inspect.Parameter.empty
        and hint is not Any
        and hint is not object
    )


@dataclass(frozen=True, slots=True)
class _ParamBinding:
    name: str
    annotation: Any
    default: Any
    is_request: bool


@dataclass(frozen=True, slots=True)
class _BoundSlot:
    name: str
    kind: Literal["exc", "request", "response", "di"]
    param_kind: inspect._ParameterKind
    binding: _ParamBinding | None = None


@dataclass(slots=True)
class _RenderEntry:
    target_types: tuple[type[Exception], ...]
    handler: Callable[..., Any]
    slots: tuple[_BoundSlot, ...]


@dataclass(frozen=True, slots=True)
class _RespondEntry:
    handler: Callable[..., Any]
    slots: tuple[_BoundSlot, ...]


class ReportableHandler:
    """
    Wrapper returned by ``ExceptionHandler.report()`` allowing callers to stop
    further reporting propagation via ``.stop()``.
    """

    __slots__ = (
        "_extra_params",
        "_handler",
        "_should_stop",
        "_takes_exc",
        "_target_types",
    )

    def __init__(
        self,
        handler: Callable[..., Any],
        target_types: tuple[type[Exception], ...],
        *,
        takes_exc: bool,
        extra_params: tuple[_ParamBinding, ...],
    ) -> None:
        self._handler = handler
        self._target_types = target_types
        self._takes_exc = takes_exc
        self._extra_params = extra_params
        self._should_stop: bool = False

    @property
    def target_types(self) -> tuple[type[Exception], ...]:
        """Exception classes matched by this reporting handler."""
        return self._target_types

    @property
    def should_stop(self) -> bool:
        """Whether propagation to subsequent reporters and default logs is halted."""
        return self._should_stop

    def stop(self) -> Self:
        """Stop propagation to downstream reporters and default application logging."""
        self._should_stop = True
        return self


def _inspect_param_bindings(
    func: Callable[..., Any],
    params: list[inspect.Parameter],
    hints: Mapping[str, Any],
    *,
    extra_locals: Mapping[str, Any] | None = None,
) -> tuple[_ParamBinding, ...]:
    bindings: list[_ParamBinding] = []
    for param in params:
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        ann = _resolve_annotation_fallback(
            func, param, hints, extra_locals=extra_locals
        )
        bindings.append(
            _ParamBinding(
                name=param.name,
                annotation=ann,
                default=param.default,
                is_request=_is_request_param(param.name, ann),
            )
        )
    return tuple(bindings)


def _resolve_di_kwargs(
    bindings: tuple[_ParamBinding, ...],
    *,
    container: Container | None,
    request: Request | None,
    callable_name: str,
) -> dict[str, Any]:
    resolved: dict[str, Any] = {}
    for binding in bindings:
        if binding.is_request:
            if request is not None:
                resolved[binding.name] = request
                continue
            if binding.default is not inspect.Parameter.empty:
                resolved[binding.name] = binding.default
                continue
            resolved[binding.name] = None
            continue

        if (
            container is not None
            and binding.annotation is not inspect.Parameter.empty
        ):
            try:
                resolved[binding.name] = container.resolve(binding.annotation)
                continue
            except CircularDependencyError:
                raise
            except (ResolutionError, TypeError):
                if binding.default is not inspect.Parameter.empty:
                    resolved[binding.name] = binding.default
                    continue

        if binding.default is not inspect.Parameter.empty:
            resolved[binding.name] = binding.default
            continue

        raise ResolutionError(
            f"Cannot resolve parameter '{binding.name}' "
            f"of type '{binding.annotation}' for callable '{callable_name}'."
        )
    return resolved


def _invoke_bound_slots(
    handler: Callable[..., Any],
    slots: tuple[_BoundSlot, ...],
    *,
    values: Mapping[str, Any],
    container: Container | None,
    request: Request | None,
    callable_name: str,
) -> Any:
    di_bindings = tuple(slot.binding for slot in slots if slot.binding is not None)
    di_kwargs = (
        _resolve_di_kwargs(
            di_bindings,
            container=container,
            request=request,
            callable_name=callable_name,
        )
        if di_bindings
        else {}
    )
    pos_args: list[Any] = []
    kw_args: dict[str, Any] = {}
    for slot in slots:
        val = di_kwargs[slot.name] if slot.kind == "di" else values[slot.kind]
        if slot.param_kind is inspect.Parameter.KEYWORD_ONLY:
            kw_args[slot.name] = val
        else:
            pos_args.append(val)
    return handler(*pos_args, **kw_args)


def _infer_render_entry(
    handler: Callable[..., Any],
    *,
    explicit_types: tuple[type[Exception], ...] | None,
) -> _RenderEntry:
    try:
        sig = inspect.signature(handler)
    except (ValueError, TypeError) as exc:
        raise TypeError(f"Invalid render handler signature for {handler!r}") from exc

    params = [
        p
        for p in sig.parameters.values()
        if p.kind
        not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]
    caller_locals = _capture_caller_locals()
    hints = _safe_get_type_hints(handler, extra_locals=caller_locals)

    if not params:
        if not explicit_types:
            raise TypeError(
                "exceptions.render() handler with 0 parameters requires an explicit exception type."
            )
        return _RenderEntry(
            target_types=explicit_types,
            handler=handler,
            slots=(),
        )

    resolved_anns = [
        _resolve_annotation_fallback(handler, p, hints, extra_locals=caller_locals)
        for p in params
    ]
    kinds: list[Literal["exc", "request", "di"] | None] = [None] * len(params)
    inferred_exc_types: list[type[Exception]] = []
    req_count = 0
    exc_typed_count = 0

    for idx, (param, ann) in enumerate(zip(params, resolved_anns, strict=True)):
        if _is_request_param(param.name, ann):
            kinds[idx] = "request"
            req_count += 1
        else:
            exc_types = _extract_exception_types(ann)
            if exc_types:
                kinds[idx] = "exc"
                exc_typed_count += 1
                for cls in exc_types:
                    if cls not in inferred_exc_types:
                        inferred_exc_types.append(cls)

    if req_count > 1:
        raise TypeError(
            "Ambiguous render handler signature: multiple parameters appear to be Request-like."
        )
    if explicit_types is None and exc_typed_count > 1:
        raise TypeError(
            "Ambiguous render handler signature: multiple parameters appear to be exception types."
        )

    has_exc = exc_typed_count > 0
    has_req = req_count > 0

    for idx, (param, ann) in enumerate(zip(params, resolved_anns, strict=True)):
        if kinds[idx] is not None:
            continue
        if not has_exc and (
            param.name.lower() in {"exc", "error", "e"}
            or not _has_concrete_di_annotation(ann)
        ):
            kinds[idx] = "exc"
            has_exc = True
        elif not has_req and not _has_concrete_di_annotation(ann):
            kinds[idx] = "request"
            has_req = True
        else:
            kinds[idx] = "di"

    if not explicit_types and not has_exc:
        raise TypeError(
            "exceptions.render() handler without an exception parameter requires an explicit exception type."
        )

    slots: list[_BoundSlot] = []
    for param, ann, slot_kind in zip(params, resolved_anns, kinds, strict=True):
        assert slot_kind is not None
        binding = (
            _ParamBinding(
                name=param.name,
                annotation=ann,
                default=param.default,
                is_request=False,
            )
            if slot_kind == "di"
            else None
        )
        slots.append(
            _BoundSlot(
                name=param.name,
                kind=slot_kind,
                param_kind=param.kind,
                binding=binding,
            )
        )

    targets = explicit_types or tuple(inferred_exc_types) or (Exception,)
    return _RenderEntry(
        target_types=targets,
        handler=handler,
        slots=tuple(slots),
    )


def _infer_respond_entry(handler: Callable[..., Any]) -> _RespondEntry:
    try:
        sig = inspect.signature(handler)
    except (ValueError, TypeError) as exc:
        raise TypeError(f"Invalid respond handler signature for {handler!r}") from exc

    params = [
        p
        for p in sig.parameters.values()
        if p.kind
        not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    ]
    if not params:
        raise TypeError(
            "exceptions.respond() callback must accept at least one parameter (response)."
        )

    caller_locals = _capture_caller_locals()
    hints = _safe_get_type_hints(handler, extra_locals=caller_locals)
    resolved_anns = [
        _resolve_annotation_fallback(handler, p, hints, extra_locals=caller_locals)
        for p in params
    ]
    kinds: list[Literal["exc", "request", "response", "di"] | None] = [None] * len(
        params
    )
    has_resp = False
    has_exc = False
    has_req = False

    for idx, (param, ann) in enumerate(zip(params, resolved_anns, strict=True)):
        if not has_resp and _is_response_param(param.name, ann):
            kinds[idx] = "response"
            has_resp = True
        elif not has_req and _is_request_param(param.name, ann):
            kinds[idx] = "request"
            has_req = True
        elif not has_exc and (
            _extract_exception_types(ann)
            or param.name.lower() in {"exc", "error", "e"}
        ):
            kinds[idx] = "exc"
            has_exc = True

    for idx, (param, ann) in enumerate(zip(params, resolved_anns, strict=True)):
        if kinds[idx] is not None:
            continue
        if _has_concrete_di_annotation(ann):
            kinds[idx] = "di"
        elif not has_resp:
            kinds[idx] = "response"
            has_resp = True
        elif not has_exc:
            kinds[idx] = "exc"
            has_exc = True
        elif not has_req:
            kinds[idx] = "request"
            has_req = True
        else:
            kinds[idx] = "di"

    slots: list[_BoundSlot] = []
    for param, ann, slot_kind in zip(params, resolved_anns, kinds, strict=True):
        assert slot_kind is not None
        binding = (
            _ParamBinding(
                name=param.name,
                annotation=ann,
                default=param.default,
                is_request=False,
            )
            if slot_kind == "di"
            else None
        )
        slots.append(
            _BoundSlot(
                name=param.name,
                kind=slot_kind,
                param_kind=param.kind,
                binding=binding,
            )
        )

    return _RespondEntry(
        handler=handler,
        slots=tuple(slots),
    )


def _extract_mapping_user_id(
    mapping: Mapping[str, Any],
    *,
    prefer_user_id_key: bool,
) -> Any:
    if prefer_user_id_key:
        uid = mapping.get("user_id")
        if uid is not None:
            return uid
    raw_id = mapping.get("id")
    if raw_id is not None:
        return raw_id
    raw_sub = mapping.get("sub")
    if raw_sub is not None:
        return raw_sub
    return None


def _resolve_context_user_id() -> Any:
    if Context.get("__swiftpy_logged_out__"):
        return None
    prefer_user_id = Context.get("__swiftpy_auth_guard__") == "api_key"
    user_model = Context.get("__swiftpy_current_user_model__")
    if user_model is not None:
        pk_name = getattr(user_model, "__primary_key__", "id")
        pk_val = getattr(user_model, pk_name, None)
        if pk_val is not None:
            return pk_val
    user_dict = Context.get("__swiftpy_current_user__")
    if isinstance(user_dict, Mapping):
        resolved = _extract_mapping_user_id(
            user_dict, prefer_user_id_key=prefer_user_id
        )
        if resolved is not None:
            return resolved
    auth_user = Context.get("auth.user")
    if isinstance(auth_user, Mapping):
        return _extract_mapping_user_id(
            auth_user, prefer_user_id_key=prefer_user_id
        )
    if auth_user is not None:
        pk_val = getattr(auth_user, getattr(auth_user, "__primary_key__", "id"), None)
        if pk_val is not None:
            return pk_val
    return None


def _hash_throttle_key(exc: Exception, limit: Limit) -> str:
    cls = type(exc)
    base = f"exc:{cls.__module__}.{cls.__qualname__}"
    raw = f"{base}:{limit.key}" if limit.key else base
    digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()
    return f"exc_throttle:{digest}"


def _callable_display_name(func: Callable[..., Any]) -> str:
    return getattr(func, "__qualname__", getattr(func, "__name__", repr(func)))


class ExceptionHandler:
    """
    Centralized application exception handler.

    Manages custom exception reporting callbacks, deduplication, log levels,
    ignored exception rules, sampling/rate-limit throttling, contextual logging,
    custom JSON/HTML rendering, and response post-processing.
    """

    def __init__(
        self,
        debug: bool = False,
        *,
        container: Container | None = None,
    ) -> None:
        self.debug: bool = debug
        self._container: Container | None = container
        self._custom_handlers: dict[
            type[Exception], tuple[Callable[..., Any], str]
        ] = {}
        self._report_callbacks: list[ReportableHandler] = []
        self._render_callbacks: list[_RenderEntry] = []
        self._context_callbacks: list[Callable[[], Any]] = []
        self._levels: dict[type[Exception], int] = {}
        self._internal_dont_report: set[type[Exception]] = set(
            DEFAULT_INTERNAL_DONT_REPORT
        )
        self._dont_report: set[type[Exception]] = set()
        self._stop_ignoring_types: set[type[Exception]] = set()
        self._dont_report_when_callbacks: list[Callable[[Exception], Any]] = []
        self._throttle_callbacks: list[Callable[[Exception], Any]] = []
        self._json_when_callbacks: list[Callable[[Request, Exception], Any]] = []
        self._respond_callbacks: list[_RespondEntry] = []
        self._deduplicate: bool = False
        self._reported_weak: weakref.WeakSet[BaseException] = weakref.WeakSet()
        self._reported_fallback: OrderedDict[int, BaseException] = OrderedDict()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._threadsafe_futures: set[concurrent.futures.Future[Any]] = set()
        self._main_loop: asyncio.AbstractEventLoop | None = None
        self._builtin_error_engine: ViewEngine | None = None
        self._custom_engine_cache: CustomErrorEngineCache = CustomErrorEngineCache()
        self._exc_method_cache: OrderedDict[
            tuple[type[Exception], str, Any],
            tuple[bool, tuple[_ParamBinding, ...]],
        ] = OrderedDict()

    def _bind_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._main_loop = loop

    def _error_engine(self) -> ViewEngine:
        if self._builtin_error_engine is None:
            self._builtin_error_engine = create_builtin_error_engine()
        return self._builtin_error_engine

    def _get_exc_method_plan(
        self,
        exc: Exception,
        method_name: str,
        bound_fn: Callable[..., Any],
    ) -> tuple[bool, tuple[_ParamBinding, ...]]:
        raw_fn = getattr(bound_fn, "__func__", bound_fn)
        cache_key = (type(exc), method_name, raw_fn)
        cached = self._exc_method_cache.get(cache_key)
        if cached is not None:
            self._exc_method_cache.move_to_end(cache_key)
            return cached

        sig = inspect.signature(bound_fn)
        params = [
            p
            for p in sig.parameters.values()
            if p.kind
            not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        ]
        if not params:
            plan: tuple[bool, tuple[_ParamBinding, ...]] = (False, ())
        else:
            hints = _safe_get_type_hints(bound_fn)
            if method_name == "render":
                p0 = params[0]
                ann0 = _resolve_annotation_fallback(bound_fn, p0, hints)
                if _is_request_param(p0.name, ann0):
                    plan = (True, _inspect_param_bindings(bound_fn, params[1:], hints))
                else:
                    plan = (False, _inspect_param_bindings(bound_fn, params, hints))
            else:
                plan = (False, _inspect_param_bindings(bound_fn, params, hints))

        self._exc_method_cache[cache_key] = plan
        if len(self._exc_method_cache) > _MAX_EXC_METHOD_CACHE_SIZE:
            self._exc_method_cache.popitem(last=False)
        return plan

    # ------------------------------------------------------------------
    # Configuration API
    # ------------------------------------------------------------------

    def register(
        self,
        exc_type: type[Exception],
        handler: Callable[..., Any],
    ) -> None:
        """Register a custom 2-arg handler for a specific exception class."""
        order = _infer_exception_handler_order(handler, exception_type=exc_type)
        self._custom_handlers[exc_type] = (handler, order[0])

    def __call__(
        self,
        exc_type: type[Exception],
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator to register a custom exception handler."""

        def decorator(handler: Callable[..., Any]) -> Callable[..., Any]:
            self.register(exc_type, handler)
            return handler

        return decorator

    @overload
    def report(self, handler: Callable[..., Any], /) -> ReportableHandler: ...

    @overload
    def report(
        self,
        exc_type: type[Exception] | Iterable[type[Exception]],
        handler: Callable[..., Any],
        /,
    ) -> ReportableHandler: ...

    def report(
        self,
        exc_type_or_handler: Callable[..., Any] | type[Exception] | Iterable[type[Exception]],
        handler: Callable[..., Any] | None = None,
        /,
    ) -> ReportableHandler:
        """
        Register a custom reporting callback for exceptions matching its type annotation
        (or explicit ``exc_type``). Returns a :class:`ReportableHandler` supporting ``.stop()``.
        """
        explicit_types: tuple[type[Exception], ...] | None = None
        if handler is None:
            if not callable(exc_type_or_handler) or isinstance(
                exc_type_or_handler, type
            ):
                raise TypeError(
                    "exceptions.report(handler) requires a callable reporting callback."
                )
            resolved_handler = exc_type_or_handler
        else:
            if not callable(handler):
                raise TypeError(
                    "exceptions.report(exc_type, handler) requires a callable callback."
                )
            resolved_handler = handler
            explicit_types = _normalize_exception_type_arg(
                exc_type_or_handler, method_name="exceptions.report"
            )

        sig = inspect.signature(resolved_handler)
        params = [
            p
            for p in sig.parameters.values()
            if p.kind
            not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        ]
        caller_locals = _capture_caller_locals()
        hints = _safe_get_type_hints(resolved_handler, extra_locals=caller_locals)
        if not params:
            entry = ReportableHandler(
                resolved_handler,
                explicit_types or (Exception,),
                takes_exc=False,
                extra_params=(),
            )
        else:
            p0 = params[0]
            ann0 = _resolve_annotation_fallback(
                resolved_handler, p0, hints, extra_locals=caller_locals
            )
            inferred_types = _extract_exception_types(ann0)
            target_types = explicit_types or inferred_types or (Exception,)
            extra_bindings = _inspect_param_bindings(
                resolved_handler, params[1:], hints, extra_locals=caller_locals
            )
            entry = ReportableHandler(
                resolved_handler,
                target_types,
                takes_exc=True,
                extra_params=extra_bindings,
            )

        self._report_callbacks.append(entry)
        return entry

    def context(
        self,
        callback: Callable[[], Mapping[str, Any] | Awaitable[Mapping[str, Any]]],
    ) -> Self:
        """Register a callback providing global contextual data for reported exception logs."""
        if not callable(callback):
            raise TypeError(
                f"exceptions.context() callback must be callable, got {type(callback).__name__}."
            )
        self._context_callbacks.append(callback)
        return self

    def dont_report_duplicates(self) -> Self:
        """Ensure a single exception instance is reported at most once."""
        self._deduplicate = True
        return self

    def level(self, exc_type: type[Exception], level: int | str) -> Self:
        """Configure the log level used when reporting ``exc_type`` (and subclasses)."""
        if not isinstance(exc_type, type) or not issubclass(exc_type, Exception):
            raise TypeError(
                f"exceptions.level() exc_type must be an Exception subclass, got {exc_type!r}."
            )
        numeric_level = parse_log_level(level)
        self._levels[exc_type] = numeric_level
        return self

    def dont_report(
        self,
        exc_types: type[Exception] | Iterable[type[Exception]],
    ) -> Self:
        """Prevent exceptions of the given type(s) from being reported."""
        types_tuple = _normalize_exception_type_arg(
            exc_types, method_name="exceptions.dont_report"
        )
        for exc_cls in types_tuple:
            self._dont_report.add(exc_cls)
            self._stop_ignoring_types = {
                cls
                for cls in self._stop_ignoring_types
                if not issubclass(cls, exc_cls)
            }
        return self

    def dont_report_when(
        self,
        predicate: Callable[[Exception], bool | Awaitable[bool]],
    ) -> Self:
        """Register a predicate returning ``True`` when an exception should not be reported."""
        if not callable(predicate):
            raise TypeError(
                f"exceptions.dont_report_when() predicate must be callable, got {type(predicate).__name__}."
            )
        self._dont_report_when_callbacks.append(predicate)
        return self

    def stop_ignoring(
        self,
        exc_types: type[Exception] | Iterable[type[Exception]],
    ) -> Self:
        """Remove ``exc_types`` (and their subclasses) from ignored exception sets."""
        types_tuple = _normalize_exception_type_arg(
            exc_types, method_name="exceptions.stop_ignoring"
        )
        for exc_cls in types_tuple:
            self._stop_ignoring_types.add(exc_cls)
            self._internal_dont_report = {
                cls
                for cls in self._internal_dont_report
                if not issubclass(cls, exc_cls)
            }
            self._dont_report = {
                cls for cls in self._dont_report if not issubclass(cls, exc_cls)
            }
        return self

    @overload
    def render(self, handler: Callable[..., Any], /) -> Self: ...

    @overload
    def render(
        self,
        exc_type: type[Exception] | Iterable[type[Exception]],
        handler: Callable[..., Any],
        /,
    ) -> Self: ...

    def render(
        self,
        exc_type_or_handler: Callable[..., Any] | type[Exception] | Iterable[type[Exception]],
        handler: Callable[..., Any] | None = None,
        /,
    ) -> Self:
        """
        Register a custom exception rendering callback inferred from type hints
        (or explicit ``exc_type``). Returning ``None`` or ``False`` falls through
        to default framework rendering.
        """
        explicit_types: tuple[type[Exception], ...] | None = None
        if handler is None:
            if not callable(exc_type_or_handler) or isinstance(
                exc_type_or_handler, type
            ):
                raise TypeError(
                    "exceptions.render(handler) requires a callable rendering callback."
                )
            resolved_handler = exc_type_or_handler
        else:
            if not callable(handler):
                raise TypeError(
                    "exceptions.render(exc_type, handler) requires a callable callback."
                )
            resolved_handler = handler
            explicit_types = _normalize_exception_type_arg(
                exc_type_or_handler, method_name="exceptions.render"
            )

        entry = _infer_render_entry(
            resolved_handler, explicit_types=explicit_types
        )
        self._render_callbacks.append(entry)
        return self

    def should_render_json_when(
        self,
        predicate: Callable[
            [Request, Exception], bool | None | Awaitable[bool | None]
        ],
    ) -> Self:
        """Customize whether unhandled/default exceptions render as JSON or HTML."""
        if not callable(predicate):
            raise TypeError(
                "exceptions.should_render_json_when() predicate must be callable."
            )
        self._json_when_callbacks.append(predicate)
        return self

    def respond(self, callback: Callable[..., Any]) -> Self:
        """Register a post-processing callback to customize rendered exception responses."""
        if not callable(callback):
            raise TypeError(
                f"exceptions.respond() callback must be callable, got {type(callback).__name__}."
            )
        self._respond_callbacks.append(_infer_respond_entry(callback))
        return self

    def throttle(
        self,
        callback: Callable[
            [Exception],
            Lottery | Limit | None | Awaitable[Lottery | Limit | None],
        ],
    ) -> Self:
        """Register a sampling (``Lottery``) or rate-limiting (``Limit``) callback for reporting."""
        if not callable(callback):
            raise TypeError(
                f"exceptions.throttle() callback must be callable, got {type(callback).__name__}."
            )
        self._throttle_callbacks.append(callback)
        return self

    # ------------------------------------------------------------------
    # Ignore & Deduplication Helpers
    # ------------------------------------------------------------------

    def _is_ignored_by_type(self, exc: Exception) -> bool:
        for cls in type(exc).__mro__:
            if cls in self._dont_report or cls in self._internal_dont_report:
                return True
            if cls in self._stop_ignoring_types:
                return False
        if isinstance(exc, ShouldntReport):
            return not (
                self._stop_ignoring_types
                and issubclass(type(exc), tuple(self._stop_ignoring_types))
            )
        return False

    def _is_already_reported(self, exc: BaseException) -> bool:
        if self._reported_fallback.get(id(exc)) is exc:
            return True
        return exc in self._reported_weak

    def _mark_reported(self, exc: BaseException) -> None:
        try:
            self._reported_weak.add(exc)
        except TypeError:
            obj_id = id(exc)
            self._reported_fallback[obj_id] = exc
            self._reported_fallback.move_to_end(obj_id)
            if len(self._reported_fallback) > _MAX_FALLBACK_DEDUP_SIZE:
                self._reported_fallback.popitem(last=False)

    def should_report(self, exc: Exception) -> bool:
        """
        Synchronously evaluate type-based ignore rules and synchronous
        ``dont_report_when`` predicates for ``exc``.
        """
        if self._is_ignored_by_type(exc):
            return False
        for pred in self._dont_report_when_callbacks:
            try:
                res = pred(exc)
            except Exception:
                logger.exception(
                    "Exception in dont_report_when predicate %s",
                    _callable_display_name(pred),
                )
                continue
            if inspect.isawaitable(res):
                close = getattr(res, "close", None)
                if callable(close):
                    close()
                raise TypeError(
                    "should_report() encountered an async dont_report_when predicate; "
                    "await ashould_report() instead."
                )
            if res:
                return False
        return True

    async def ashould_report(self, exc: Exception) -> bool:
        """Asynchronously evaluate whether ``exc`` should be reported."""
        if self._is_ignored_by_type(exc):
            return False
        for pred in self._dont_report_when_callbacks:
            try:
                res = pred(exc)
                if inspect.isawaitable(res):
                    res = await res
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Exception in dont_report_when predicate %s",
                    _callable_display_name(pred),
                )
                continue
            if res:
                return False
        return True

    # ------------------------------------------------------------------
    # Context & Log Emission
    # ------------------------------------------------------------------

    def _collect_context_sync(self, exc: Exception) -> dict[str, Any]:
        ctx: dict[str, Any] = {}
        user_id = _resolve_context_user_id()
        if user_id is not None:
            ctx["user_id"] = user_id

        for cb in self._context_callbacks:
            try:
                res = cb()
                if inspect.isawaitable(res):
                    close = getattr(res, "close", None)
                    if callable(close):
                        close()
                    continue
                if isinstance(res, Mapping):
                    ctx.update(res)
            except Exception:
                logger.exception(
                    "Exception in global log context callback %s",
                    _callable_display_name(cb),
                )

        exc_ctx_fn = getattr(exc, "context", None)
        if callable(exc_ctx_fn):
            try:
                res = exc_ctx_fn()
                if inspect.isawaitable(res):
                    close = getattr(res, "close", None)
                    if callable(close):
                        close()
                elif isinstance(res, Mapping):
                    ctx.update(res)
            except Exception:
                logger.exception(
                    "Exception in %s.context()", type(exc).__name__
                )
        return ctx

    async def _collect_context_async(self, exc: Exception) -> dict[str, Any]:
        ctx: dict[str, Any] = {}
        user_id = _resolve_context_user_id()
        if user_id is not None:
            ctx["user_id"] = user_id

        for cb in self._context_callbacks:
            try:
                res = cb()
                if inspect.isawaitable(res):
                    res = await res
                if isinstance(res, Mapping):
                    ctx.update(res)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Exception in global log context callback %s",
                    _callable_display_name(cb),
                )

        exc_ctx_fn = getattr(exc, "context", None)
        if callable(exc_ctx_fn):
            try:
                res = exc_ctx_fn()
                if inspect.isawaitable(res):
                    res = await res
                if isinstance(res, Mapping):
                    ctx.update(res)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Exception in %s.context()", type(exc).__name__
                )
        return ctx

    def _resolve_log_level(self, exc: Exception) -> int | None:
        for cls in type(exc).__mro__:
            if cls in self._levels:
                return self._levels[cls]
        return None

    def _emit_default_log(
        self,
        exc: Exception,
        *,
        request: Request | None,
        raw_context: Mapping[str, Any],
    ) -> None:
        req_method = request.method if request is not None else "-"
        req_path = request.path if request is not None else "-"
        custom_level = self._resolve_log_level(exc)

        exc_info_val: Any = None
        if isinstance(exc, (ModelNotFoundError, RecordNotFoundError)):
            level = custom_level if custom_level is not None else logging.INFO
            base_msg = f"HTTP 404 {req_method} {req_path}: {exc.message}"
        elif isinstance(exc, HttpException):
            default_level = (
                logging.ERROR if exc.status_code >= 500 else logging.INFO
            )
            level = custom_level if custom_level is not None else default_level
            base_msg = (
                f"HTTP {exc.status_code} {req_method} {req_path}: {exc.message}"
            )
        else:
            level = custom_level if custom_level is not None else logging.ERROR
            if request is not None:
                base_msg = "Unhandled exception during request processing"
            else:
                detail = str(exc).strip()
                base_msg = (
                    f"{type(exc).__name__}: {detail}"
                    if detail
                    else type(exc).__name__
                )
            exc_info_val = (type(exc), exc, exc.__traceback__)

        if raw_context:
            sanitized_ctx = _sanitize_context(raw_context)
            payload = f"{base_msg} {_serialize_context(sanitized_ctx)}"
            logger.log(
                level,
                payload,
                exc_info=exc_info_val,
                extra={"swiftpy_context": sanitized_ctx},
            )
        else:
            logger.log(level, base_msg, exc_info=exc_info_val)

    # ------------------------------------------------------------------
    # Throttling & Reporting Execution
    # ------------------------------------------------------------------

    async def _check_limit_async(self, exc: Exception, limit: Limit) -> bool:
        if limit.is_unlimited:
            return False
        hashed_key = _hash_throttle_key(exc, limit)
        try:
            if (
                self._container is not None
                and self._container.has(RateLimiterManager)
            ):
                limiter = self._container.resolve(RateLimiterManager)
                allowed = await limiter.attempt(
                    hashed_key,
                    limit.max_attempts,
                    lambda: True,
                    decay_seconds=limit.decay_seconds,
                )
            else:
                allowed = await RateLimiter.attempt(
                    hashed_key,
                    limit.max_attempts,
                    lambda: True,
                    decay_seconds=limit.decay_seconds,
                )
            return not allowed
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "Exception throttling failed open due to rate-limiter backend error",
                exc_info=True,
            )
            return False

    async def _should_throttle_async(
        self,
        exc: Exception,
        *,
        start_index: int = 0,
        pending_decision: Awaitable[Any] | None = None,
    ) -> bool:
        if pending_decision is not None:
            try:
                res = await pending_decision
                if res is not None:
                    decision = self._evaluate_throttle_result_sync_or_none(res)
                    if decision is not None:
                        return decision
                    if isinstance(res, Limit):
                        return await self._check_limit_async(exc, res)
                    logger.warning(
                        "Ignoring unsupported throttle result type %s",
                        type(res).__name__,
                    )
                    return False
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Exception in throttle callback")
                return False

        for cb in self._throttle_callbacks[start_index:]:
            try:
                res = cb(exc)
                if inspect.isawaitable(res):
                    res = await res
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Exception in throttle callback %s",
                    _callable_display_name(cb),
                )
                return False
            if res is None:
                continue
            if isinstance(res, Unlimited):
                return False
            if isinstance(res, Lottery):
                return not bool(res.choose())
            if isinstance(res, Limit):
                return await self._check_limit_async(exc, res)
            logger.warning(
                "Ignoring unsupported throttle result type %s",
                type(res).__name__,
            )
            return False
        return False

    @staticmethod
    def _evaluate_throttle_result_sync_or_none(res: Any) -> bool | None:
        if isinstance(res, Unlimited):
            return False
        if isinstance(res, Lottery):
            return not bool(res.choose())
        return None

    def _invoke_report_entry(
        self,
        entry: ReportableHandler,
        exc: Exception,
        request: Request | None,
    ) -> Any:
        kwargs = _resolve_di_kwargs(
            entry._extra_params,
            container=self._container,
            request=request,
            callable_name=_callable_display_name(entry._handler),
        )
        if entry._takes_exc:
            return entry._handler(exc, **kwargs)
        return entry._handler(**kwargs)

    def _invoke_exc_report_method(
        self,
        exc: Exception,
        exc_report_fn: Callable[..., Any],
        request: Request | None,
    ) -> Any:
        _leading_req, bindings = self._get_exc_method_plan(exc, "report", exc_report_fn)
        if not bindings:
            return exc_report_fn()
        kwargs = _resolve_di_kwargs(
            bindings,
            container=self._container,
            request=request,
            callable_name=_callable_display_name(exc_report_fn),
        )
        return exc_report_fn(**kwargs)

    async def report_exception(
        self,
        exc: Exception,
        *,
        request: Request | None = None,
    ) -> None:
        """
        Execute the full asynchronous reporting pipeline for ``exc``:
        ignore rules, deduplication, throttling, custom ``report`` callbacks,
        exception ``report()`` method, context enrichment, and default logging.
        """
        self._main_loop = asyncio.get_running_loop()
        if not await self.ashould_report(exc):
            return

        if self._deduplicate:
            if self._is_already_reported(exc):
                return
            self._mark_reported(exc)

        await self._report_after_dedup_async(exc, request=request)

    async def _report_after_dedup_async(
        self,
        exc: Exception,
        *,
        request: Request | None = None,
        throttle_index: int = 0,
        pending_throttle: Awaitable[Any] | None = None,
        pending_limit: Limit | None = None,
        report_index: int = 0,
        pending_report_awaitable: Awaitable[Any] | None = None,
        pending_report_entry: ReportableHandler | None = None,
        skip_report_callbacks: bool = False,
        pending_exc_report_awaitable: Awaitable[Any] | None = None,
    ) -> None:
        if pending_limit is not None:
            if await self._check_limit_async(exc, pending_limit):
                return
        elif (
            pending_throttle is not None or self._throttle_callbacks[throttle_index:]
        ) and await self._should_throttle_async(
            exc,
            start_index=throttle_index,
            pending_decision=pending_throttle,
        ):
            return

        if not skip_report_callbacks:
            if pending_report_awaitable is not None and pending_report_entry is not None:
                try:
                    res = await pending_report_awaitable
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Exception in reporting callback %s",
                        _callable_display_name(pending_report_entry._handler),
                    )
                else:
                    if pending_report_entry.should_stop or res is False:
                        return

            for entry in self._report_callbacks[report_index:]:
                if not isinstance(exc, entry.target_types):
                    continue
                try:
                    res = self._invoke_report_entry(entry, exc, request)
                    if inspect.isawaitable(res):
                        res = await res
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Exception in reporting callback %s",
                        _callable_display_name(entry._handler),
                    )
                    continue
                if entry.should_stop or res is False:
                    return

        if pending_exc_report_awaitable is not None:
            try:
                res = await pending_exc_report_awaitable
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Exception in %s.report()", type(exc).__name__)
            else:
                if res is not False:
                    return
        else:
            exc_report_fn = getattr(exc, "report", None)
            if callable(exc_report_fn):
                try:
                    res = self._invoke_exc_report_method(exc, exc_report_fn, request)
                    if inspect.isawaitable(res):
                        res = await res
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Exception in %s.report()", type(exc).__name__)
                else:
                    if res is not False:
                        return

        raw_context = await self._collect_context_async(exc)
        self._emit_default_log(exc, request=request, raw_context=raw_context)

    def _schedule_or_run_coro(
        self,
        coro: Any,
        *,
        pending_awaitable: Any = None,
    ) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            main_loop = self._main_loop
            if main_loop is not None and main_loop.is_running():
                if (
                    len(self._background_tasks) + len(self._threadsafe_futures)
                    >= _MAX_BACKGROUND_REPORT_TASKS
                ):
                    _close_awaitable(coro)
                    _close_awaitable(pending_awaitable)
                    logger.warning(
                        "Dropping background exception report: reached cap of %d pending tasks.",
                        _MAX_BACKGROUND_REPORT_TASKS,
                    )
                    return
                future = asyncio.run_coroutine_threadsafe(coro, main_loop)
                self._threadsafe_futures.add(future)

                def _on_future_done(done_fut: concurrent.futures.Future[Any]) -> None:
                    self._threadsafe_futures.discard(done_fut)
                    if done_fut.cancelled():
                        return
                    fut_exc = done_fut.exception()
                    if fut_exc is not None:
                        logger.exception(
                            "Background threadsafe report task failed",
                            exc_info=fut_exc,
                        )

                future.add_done_callback(_on_future_done)
                return

            asyncio.run(coro)
            return

        self._main_loop = loop
        if (
            len(self._background_tasks) + len(self._threadsafe_futures)
            >= _MAX_BACKGROUND_REPORT_TASKS
        ):
            _close_awaitable(coro)
            _close_awaitable(pending_awaitable)
            logger.warning(
                "Dropping background exception report: reached cap of %d pending tasks.",
                _MAX_BACKGROUND_REPORT_TASKS,
            )
            return

        task = loop.create_task(coro)
        self._background_tasks.add(task)

        def _on_done(done_task: asyncio.Task[Any]) -> None:
            self._background_tasks.discard(done_task)
            if done_task.cancelled():
                return
            exc = done_task.exception()
            if exc is not None:
                logger.exception("Background report task failed", exc_info=exc)

        task.add_done_callback(_on_done)

    def report_sync(
        self,
        exc: Exception,
        *,
        request: Request | None = None,
    ) -> None:
        """
        Execute reporting synchronously when possible, seamlessly offloading async
        predicates/callbacks/limit-throttles to a tracked task when needed.
        """
        if self._is_ignored_by_type(exc):
            return

        for idx, pred in enumerate(self._dont_report_when_callbacks):
            try:
                res = pred(exc)
            except Exception:
                logger.exception(
                    "Exception in dont_report_when predicate %s",
                    _callable_display_name(pred),
                )
                continue
            if inspect.isawaitable(res):
                self._schedule_or_run_coro(
                    self._finish_from_async_ignore(
                        exc,
                        request=request,
                        first_awaitable=res,
                        next_pred_index=idx + 1,
                    ),
                    pending_awaitable=res,
                )
                return
            if res:
                return

        if self._deduplicate:
            if self._is_already_reported(exc):
                return
            self._mark_reported(exc)

        for idx, cb in enumerate(self._throttle_callbacks):
            try:
                res = cb(exc)
            except Exception:
                logger.exception(
                    "Exception in throttle callback %s",
                    _callable_display_name(cb),
                )
                break
            if inspect.isawaitable(res):
                self._schedule_or_run_coro(
                    self._report_after_dedup_async(
                        exc,
                        request=request,
                        throttle_index=idx + 1,
                        pending_throttle=res,
                    ),
                    pending_awaitable=res,
                )
                return
            if res is None:
                continue
            if isinstance(res, Unlimited):
                break
            if isinstance(res, Lottery):
                if not bool(res.choose()):
                    return
                break
            if isinstance(res, Limit):
                self._schedule_or_run_coro(
                    self._report_after_dedup_async(
                        exc,
                        request=request,
                        pending_limit=res,
                    )
                )
                return
            logger.warning(
                "Ignoring unsupported throttle result type %s",
                type(res).__name__,
            )
            break

        for idx, entry in enumerate(self._report_callbacks):
            if not isinstance(exc, entry.target_types):
                continue
            try:
                res = self._invoke_report_entry(entry, exc, request)
            except Exception:
                logger.exception(
                    "Exception in reporting callback %s",
                    _callable_display_name(entry._handler),
                )
                continue
            if inspect.isawaitable(res):
                self._schedule_or_run_coro(
                    self._report_after_dedup_async(
                        exc,
                        request=request,
                        throttle_index=len(self._throttle_callbacks),
                        report_index=idx + 1,
                        pending_report_awaitable=res,
                        pending_report_entry=entry,
                    ),
                    pending_awaitable=res,
                )
                return
            if entry.should_stop or res is False:
                return

        exc_report_fn = getattr(exc, "report", None)
        if callable(exc_report_fn):
            try:
                res = self._invoke_exc_report_method(exc, exc_report_fn, request)
            except Exception:
                logger.exception("Exception in %s.report()", type(exc).__name__)
            else:
                if inspect.isawaitable(res):
                    self._schedule_or_run_coro(
                        self._report_after_dedup_async(
                            exc,
                            request=request,
                            throttle_index=len(self._throttle_callbacks),
                            skip_report_callbacks=True,
                            pending_exc_report_awaitable=res,
                        ),
                        pending_awaitable=res,
                    )
                    return
                if res is not False:
                    return

        if self._has_async_context_hooks(exc):
            self._schedule_or_run_coro(self._log_with_async_context(exc, request=request))
            return

        raw_context = self._collect_context_sync(exc)
        self._emit_default_log(exc, request=request, raw_context=raw_context)

    def _has_async_context_hooks(self, exc: Exception) -> bool:
        for cb in self._context_callbacks:
            if inspect.iscoroutinefunction(cb):
                return True
        exc_ctx_fn = getattr(exc, "context", None)
        return callable(exc_ctx_fn) and inspect.iscoroutinefunction(exc_ctx_fn)

    async def _log_with_async_context(
        self,
        exc: Exception,
        *,
        request: Request | None = None,
    ) -> None:
        raw_context = await self._collect_context_async(exc)
        self._emit_default_log(exc, request=request, raw_context=raw_context)

    async def _finish_from_async_ignore(
        self,
        exc: Exception,
        *,
        request: Request | None,
        first_awaitable: Awaitable[Any],
        next_pred_index: int,
    ) -> None:
        try:
            first_res = await first_awaitable
            if first_res:
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Exception in dont_report_when predicate")

        for pred in self._dont_report_when_callbacks[next_pred_index:]:
            try:
                res = pred(exc)
                if inspect.isawaitable(res):
                    res = await res
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Exception in dont_report_when predicate %s",
                    _callable_display_name(pred),
                )
                continue
            if res:
                return

        if self._deduplicate:
            if self._is_already_reported(exc):
                return
            self._mark_reported(exc)

        await self._report_after_dedup_async(exc, request=request)

    async def aclose(self) -> None:
        """Await any pending background reporting tasks spawned by ``report()``."""
        pending_tasks = list(self._background_tasks)
        pending_futures = list(self._threadsafe_futures)
        if not pending_tasks and not pending_futures:
            return
        awaitables: list[Awaitable[Any]] = list(pending_tasks)
        for fut in pending_futures:
            awaitables.append(asyncio.wrap_future(fut))
        try:
            await asyncio.wait_for(
                asyncio.gather(*awaitables, return_exceptions=True),
                timeout=5.0,
            )
        except TimeoutError:
            for task in pending_tasks:
                if not task.done():
                    task.cancel()
            for fut in pending_futures:
                if not fut.done():
                    fut.cancel()
            await asyncio.gather(*awaitables, return_exceptions=True)
        finally:
            self._background_tasks.clear()
            self._threadsafe_futures.clear()

    # ------------------------------------------------------------------
    # Rendering & Response Customization
    # ------------------------------------------------------------------

    async def _convert_handler_result(
        self,
        result: Any,
        *,
        allow_fallthrough: bool,
        default_status: int = 200,
    ) -> Response | None:
        if allow_fallthrough and (result is None or result is False):
            return None
        if isinstance(result, Response):
            return result
        if isinstance(result, View):
            status_override = (
                default_status
                if result._status_code == 200 and default_status != 200
                else None
            )
            return await result.to_response(status_code=status_override)
        return json_response(result, status_code=default_status)

    async def _invoke_render_entry(
        self,
        entry: _RenderEntry,
        exc: Exception,
        request: Request | None,
    ) -> Response | None:
        res = _invoke_bound_slots(
            entry.handler,
            entry.slots,
            values={"exc": exc, "request": request},
            container=self._container,
            request=request,
            callable_name=_callable_display_name(entry.handler),
        )
        if inspect.isawaitable(res):
            res = await res
        default_status = exc.status_code if isinstance(exc, HttpException) else 500
        return await self._convert_handler_result(
            res, allow_fallthrough=True, default_status=default_status
        )

    async def _should_render_json(
        self,
        request: Request | None,
        exc: Exception,
    ) -> bool:
        if request is None:
            return True
        for pred in reversed(self._json_when_callbacks):
            res = pred(request, exc)
            if inspect.isawaitable(res):
                res = await res
            if res is not None:
                return bool(res)
        if request.expects_json():
            return True
        return not request.prefers_html()

    async def _render_exception(
        self,
        exc: Exception,
        request: Request | None,
    ) -> Response:
        is_dump_and_die = getattr(exc, "_is_dump_and_die", False) is True

        # 1. Custom handlers and exceptions.render() callbacks selected by MRO specificity.
        for cls in type(exc).__mro__:
            if not issubclass(cls, Exception):
                continue
            if is_dump_and_die and not self.debug and cls is not type(exc):
                continue

            for entry in self._render_callbacks:
                if cls not in entry.target_types:
                    continue
                try:
                    rendered = await self._invoke_render_entry(entry, exc, request)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Custom render callback %s raised an unhandled error",
                        _callable_display_name(entry.handler),
                    )
                    return json_response(
                        {"detail": "Internal Server Error"},
                        status_code=500,
                    )
                if rendered is not None:
                    return rendered

            custom_entry = self._custom_handlers.get(cls)
            if custom_entry is not None:
                handler, order_mode = custom_entry
                try:
                    if order_mode == "request_first":
                        res = handler(request, exc)
                    else:
                        res = handler(exc, request)
                    if inspect.isawaitable(res):
                        res = await res
                    converted = await self._convert_handler_result(
                        res, allow_fallthrough=False, default_status=200
                    )
                    assert converted is not None
                    return converted
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Custom exception handler for %s raised an unhandled error",
                        cls.__name__,
                    )
                    return json_response(
                        {"detail": "Internal Server Error"},
                        status_code=500,
                    )

        # 2. Renderable exception method `exc.render(request)` (guarding non-debug DumpAndDie).
        if not (is_dump_and_die and not self.debug):
            exc_render_fn = getattr(exc, "render", None)
            if callable(exc_render_fn):
                try:
                    leading_req, bindings = self._get_exc_method_plan(
                        exc, "render", exc_render_fn
                    )
                    if not leading_req and not bindings:
                        res = exc_render_fn()
                    elif leading_req:
                        extra_kwargs = _resolve_di_kwargs(
                            bindings,
                            container=self._container,
                            request=request,
                            callable_name=f"{type(exc).__name__}.render",
                        )
                        res = exc_render_fn(request, **extra_kwargs)
                    else:
                        di_kwargs = _resolve_di_kwargs(
                            bindings,
                            container=self._container,
                            request=request,
                            callable_name=f"{type(exc).__name__}.render",
                        )
                        res = exc_render_fn(**di_kwargs)
                    if inspect.isawaitable(res):
                        res = await res
                    default_status = (
                        exc.status_code if isinstance(exc, HttpException) else 500
                    )
                    converted = await self._convert_handler_result(
                        res, allow_fallthrough=True, default_status=default_status
                    )
                    if converted is not None:
                        return converted
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "%s.render() raised an unhandled error",
                        type(exc).__name__,
                    )
                    return json_response(
                        {"detail": "Internal Server Error"},
                        status_code=500,
                    )

        use_json = await self._should_render_json(request, exc)

        # 3. Database Record / Model Not Found errors automatically map to HTTP 404.
        if isinstance(exc, (ModelNotFoundError, RecordNotFoundError)):
            if not use_json:
                return await render_html_error_response(
                    exc,
                    status_code=404,
                    message=exc.message,
                    debug=self.debug,
                    container=self._container,
                    builtin_engine=self._error_engine(),
                    custom_engine_cache=self._custom_engine_cache,
                )
            return json_response({"detail": exc.message}, status_code=404)

        # 4. Framework validation errors map to HTTP 422.
        if isinstance(exc, (ValidationError, ValidationException, FileValidationError)):
            headers = exc.headers or {}
            if not use_json:
                return await render_html_error_response(
                    exc,
                    status_code=422,
                    message=exc.message,
                    headers=headers or None,
                    debug=self.debug,
                    container=self._container,
                    builtin_engine=self._error_engine(),
                    custom_engine_cache=self._custom_engine_cache,
                )
            if isinstance(exc, ValidationException) and exc.is_single:
                resp = json_response(exc.to_dict(), status_code=422)
            else:
                resp = unprocessable(exc.errors)
            if headers:
                resp.headers.update(headers)
            return resp

        # 5. HTTP Exceptions (HttpException, NotFoundError, UnauthorizedError, etc.).
        if isinstance(exc, HttpException):
            headers = exc.headers or {}
            if not use_json:
                return await render_html_error_response(
                    exc,
                    status_code=exc.status_code,
                    message=exc.message,
                    headers=headers or None,
                    debug=self.debug,
                    container=self._container,
                    builtin_engine=self._error_engine(),
                    custom_engine_cache=self._custom_engine_cache,
                )
            detail = (
                "Internal Server Error"
                if (not self.debug and exc.status_code >= 500)
                else exc.message
            )
            resp = json_response({"detail": detail}, status_code=exc.status_code)
            if headers:
                resp.headers.update(headers)
            return resp

        # 6. Unhandled server exceptions.
        if not use_json:
            return await render_html_error_response(
                exc,
                status_code=500,
                message=str(exc) or "Internal Server Error",
                debug=self.debug,
                container=self._container,
                builtin_engine=self._error_engine(),
                custom_engine_cache=self._custom_engine_cache,
            )

        if self.debug:
            tb = traceback.format_exception(type(exc), exc, exc.__traceback__)
            return json_response(
                {
                    "error": "Internal Server Error",
                    "exception": exc.__class__.__name__,
                    "message": str(exc),
                    "traceback": tb,
                },
                status_code=500,
            )

        return json_response({"detail": "Internal Server Error"}, status_code=500)

    async def _apply_respond_callbacks(
        self,
        response: Response,
        exc: Exception,
        request: Request | None,
    ) -> Response:
        current = response
        for entry in self._respond_callbacks:
            try:
                res = _invoke_bound_slots(
                    entry.handler,
                    entry.slots,
                    values={"response": current, "exc": exc, "request": request},
                    container=self._container,
                    request=request,
                    callable_name=_callable_display_name(entry.handler),
                )
                if inspect.isawaitable(res):
                    res = await res
                if isinstance(res, Response):
                    current = res
                elif isinstance(res, View):
                    status_override = (
                        current.status_code
                        if res._status_code == 200 and current.status_code != 200
                        else None
                    )
                    current = await res.to_response(status_code=status_override)
                elif res is not None:
                    current = json_response(res, status_code=current.status_code)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Exception in respond callback %s",
                    _callable_display_name(entry.handler),
                )
                return json_response(
                    {"detail": "Internal Server Error"},
                    status_code=500,
                )
        return current

    async def handle(
        self,
        exc: Exception,
        request: Request | None = None,
    ) -> Response:
        """Process, report, and render an exception into a typed HTTP ``Response``."""
        self._main_loop = asyncio.get_running_loop()
        try:
            await self.report_exception(exc, request=request)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Exception reporting pipeline failed")

        response = await self._render_exception(exc, request)
        if self._respond_callbacks:
            response = await self._apply_respond_callbacks(response, exc, request)
        return response


def _resolve_active_exception_handler() -> ExceptionHandler:
    try:
        c_inst = get_container()
    except RuntimeError:
        return ExceptionHandler()
    if c_inst.has(ExceptionHandler):
        resolved = c_inst.resolve(ExceptionHandler)
        if isinstance(resolved, ExceptionHandler):
            return resolved
    return ExceptionHandler(container=c_inst)


def _resolve_active_request() -> Request | None:
    raw_req: Any = Context.get("request")
    if (
        raw_req is not None
        and getattr(type(raw_req), "_is_swiftpy_request", False) is True
    ):
        req: Request = raw_req
        return req
    return None


def report(exc: Exception | str) -> None:
    """
    Report an exception (or message) through the active ``ExceptionHandler``
    without aborting or rendering an HTTP error response.
    """
    exc_obj = RuntimeError(exc) if isinstance(exc, str) else exc
    if not isinstance(exc_obj, Exception):
        raise TypeError(
            f"report() expected an Exception or str, got {type(exc).__name__}."
        )
    handler = _resolve_active_exception_handler()
    handler.report_sync(exc_obj, request=_resolve_active_request())


async def areport(exc: Exception | str) -> None:
    """
    Asynchronously report an exception (or message) through the active
    ``ExceptionHandler`` without rendering an HTTP error response.
    """
    exc_obj = RuntimeError(exc) if isinstance(exc, str) else exc
    if not isinstance(exc_obj, Exception):
        raise TypeError(
            f"areport() expected an Exception or str, got {type(exc).__name__}."
        )
    handler = _resolve_active_exception_handler()
    await handler.report_exception(exc_obj, request=_resolve_active_request())


__all__ = [
    "BadRequestError",
    "ClientDisconnect",
    "ExceptionHandler",
    "ForbiddenError",
    "HttpException",
    "InternalServerError",
    "MethodNotAllowedError",
    "NotFoundError",
    "PayloadTooLargeError",
    "ReportableHandler",
    "ShouldntReport",
    "TooManyRequestsError",
    "UnauthorizedError",
    "ValidationError",
    "abort",
    "abort_if",
    "abort_unless",
    "areport",
    "report",
]
