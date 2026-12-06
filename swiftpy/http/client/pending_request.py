"""
Fluent outbound ``PendingRequest`` builder, retry engine, and middleware execution pipeline.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import logging
import math
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Any, Final, Literal, Protocol, Self, overload

import httpx

from swiftpy.http.client._options import (
    EPHEMERAL_CLIENT_OPTION_KEYS,
    clone_cookie_option,
    normalize_and_validate_options,
    validate_non_negative_seconds,
    validate_outbound_header_name,
    validate_outbound_header_value,
)
from swiftpy.http.client.exceptions import (
    ConnectionException,
    RequestException,
)
from swiftpy.http.client.fake import HttpFake
from swiftpy.http.client.manager import (
    UNSET_TRUNCATION,
    HttpClientManager,
    UnsetTruncation,
    validate_truncation_length,
)
from swiftpy.http.client.request import HttpRequest, redact_url
from swiftpy.http.client.response import HttpResponse
from swiftpy.http.client.uri_template import (
    expand_uri_template,
    join_base_url,
    merge_query_params,
    reject_control_chars,
    validate_url,
)
from swiftpy.http.response import ResponseHeaders
from swiftpy.support.debug import dd as debug_dd
from swiftpy.support.debug import dump as debug_dump
from swiftpy.support.sleep import Sleep

logger = logging.getLogger("swiftpy.http.client")

_UNSET: Final[object] = object()
_MAX_RETRY_ATTEMPTS: Final[int] = 1_000
_METHOD_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
_AUTH_SCHEME_RE: Final[re.Pattern[str]] = re.compile(
    r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$"
)

type RequestDataPayload = Mapping[str, Any] | list[Any] | tuple[Any, ...]
type RetryError = ConnectionException | RequestException
type RetrySleepCallback = (
    Callable[[int, RetryError], float]
    | Callable[[int], float]
    | Callable[[], float]
)
type RetryWhenCallback = (
    Callable[[RetryError, PendingRequest], bool | Awaitable[bool]]
    | Callable[[RetryError], bool | Awaitable[bool]]
    | Callable[[], bool | Awaitable[bool]]
)
type RequestMiddleware = Callable[[HttpRequest], HttpRequest | Awaitable[HttpRequest]]
type ResponseMiddleware = Callable[
    [HttpResponse], HttpResponse | Awaitable[HttpResponse]
]
type AroundMiddleware = Callable[
    [HttpRequest, Callable[[HttpRequest], Awaitable[HttpResponse]]],
    HttpResponse | Awaitable[HttpResponse],
]


class ReadableStream(Protocol):
    """Protocol for synchronous readable file-like objects accepted by ``with_body``/``attach``."""

    def read(self) -> Any: ...


def _read_stream_sync(stream: ReadableStream) -> object:
    return stream.read()


def _is_in_memory_stream(stream: object) -> bool:
    return isinstance(stream, (io.BytesIO, io.StringIO))


def _validate_header_string(value: object, *, label: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a str, got {type(value).__name__}")
    reject_control_chars(value, label=label)
    return value


def _validate_sleep_ms(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(
            f"{label} must be int or float milliseconds, got {type(value).__name__}"
        )
    ms = float(value)
    if not math.isfinite(ms) or ms < 0.0:
        raise ValueError(f"{label} must be finite and >= 0, got {value!r}")
    return ms


def _callable_arity(callback: Callable[..., Any]) -> tuple[int, bool]:
    try:
        sig = inspect.signature(callback)
    except (ValueError, TypeError):
        return (1, False)
    pos = 0
    has_varargs = False
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            pos += 1
        elif param.kind is inspect.Parameter.VAR_POSITIONAL:
            has_varargs = True
    return (pos, has_varargs)


def _make_around_step(
    middleware: Callable[..., Any],
    next_handler: Callable[[HttpRequest], Awaitable[HttpResponse]],
) -> Callable[[HttpRequest], Awaitable[HttpResponse]]:
    async def _step(req: HttpRequest) -> HttpResponse:
        res = middleware(req, next_handler)
        if isinstance(res, Awaitable):
            res = await res
        if not isinstance(res, HttpResponse):
            raise TypeError(
                f"Http middleware must return an HttpResponse, got {type(res).__name__}"
            )
        return res

    return _step


def _normalize_multipart_field_value(value: object) -> bytes:
    if isinstance(value, bool):
        return b"true" if value else b"false"
    if isinstance(value, (int, float)):
        return str(value).encode("utf-8")
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode("utf-8")
    return str(value).encode("utf-8")


async def _materialize_payload_bytes(
    raw_content: bytes | bytearray | str | IO[Any] | ReadableStream,
    *,
    label: str,
) -> bytes:
    if isinstance(raw_content, bytes):
        return raw_content
    if isinstance(raw_content, bytearray):
        return bytes(raw_content)
    if isinstance(raw_content, str):
        return raw_content.encode("utf-8")
    if hasattr(raw_content, "read") and callable(raw_content.read):
        if getattr(raw_content, "closed", False) is True:
            raise ValueError(f"{label} stream is already closed.")
        if _is_in_memory_stream(raw_content):
            data = _read_stream_sync(raw_content)
        else:
            data = await asyncio.to_thread(_read_stream_sync, raw_content)
        if isinstance(data, bytes):
            return data
        if isinstance(data, bytearray):
            return bytes(data)
        if isinstance(data, str):
            return data.encode("utf-8")
        raise TypeError(
            f"{label} stream.read() must return bytes or str, got {type(data).__name__}"
        )
    raise TypeError(
        f"{label} must be bytes, bytearray, str, or a readable stream, got {type(raw_content).__name__}"
    )


def validate_http_method(method: object) -> str:
    """Validate and normalize an HTTP verb string."""
    if not isinstance(method, str) or not _METHOD_TOKEN_RE.match(method.strip()):
        raise ValueError(f"Invalid HTTP method: {method!r}")
    return method.strip().upper()


def apply_send_options(
    builder: BaseRequestBuilder,
    options: Mapping[str, Any],
) -> tuple[Mapping[str, Any] | str | None, Any]:
    """Apply ``send()``-style option keys onto ``builder`` and return ``(query, data)``."""
    extra_opts: dict[str, Any] = {}
    call_query: Mapping[str, Any] | str | None = None
    call_data: Any = None
    deferred_headers: Mapping[str, str] | None = None
    for key, val in options.items():
        if not isinstance(key, str):
            raise TypeError(f"send() option keys must be str, got {type(key).__name__}")
        if key == "query":
            call_query = val
        elif key == "json":
            builder.as_json()
            call_data = val
        elif key in ("form_params", "form"):
            builder.as_form()
            call_data = val
        elif key == "data":
            call_data = val
        elif key == "body":
            resolved_ct = (
                builder._headers.get("content-type")
                or builder._explicit_content_type
                or builder._raw_content_type
                or "application/octet-stream"
            )
            builder.with_body(val, resolved_ct)
        elif key == "headers":
            deferred_headers = val
        else:
            extra_opts[key] = val

    if deferred_headers is not None:
        builder.with_headers(deferred_headers)
    if extra_opts:
        builder.with_options(extra_opts)
    return call_query, call_data


class BaseRequestBuilder:
    """
    Shared fluent configuration state for ``PendingRequest`` and ``PoolPendingRequest``.
    """

    def __init__(self, *, manager: HttpClientManager | None = None) -> None:
        self._manager: HttpClientManager = (
            manager if manager is not None else HttpClientManager.get_instance()
        )
        self._base_url: str | None = None
        self._url_parameters: dict[str, Any] = {}
        self._query_parameters: dict[str, Any] = {}
        self._headers: ResponseHeaders = ResponseHeaders()
        self._body_format: Literal["json", "form", "multipart", "raw"] = "json"
        self._raw_body: bytes | bytearray | str | IO[Any] | ReadableStream | None = None
        self._raw_content_type: str | None = None
        self._auto_content_type: str | None = None
        self._explicit_content_type: str | None = None
        self._attachments: list[
            tuple[
                str,
                bytes | bytearray | str | IO[Any] | ReadableStream,
                str | None,
                dict[str, str] | None,
            ]
        ] = []
        self._auth_spec: tuple[Literal["basic", "digest"], str, str] | None = None
        self._timeout: float | None = None
        self._timeout_set: bool = False
        self._connect_timeout: float | None = None
        self._connect_timeout_set: bool = False
        self._retry_configured: bool = False
        self._retry_max_attempts: int = 1
        self._retry_sleep_schedule: list[float] | None = None
        self._retry_sleep_ms: float | Callable[..., Any] = 0.0
        self._retry_sleep_arity: tuple[int, bool] | None = None
        self._retry_when: Callable[..., Any] | None = None
        self._retry_when_arity: tuple[int, bool] | None = None
        self._retry_throw: bool = True
        self._truncate_exceptions_at: int | None = None
        self._truncate_exceptions_set: bool = False
        self._options: dict[str, Any] = {}
        self._request_middleware: list[Callable[[HttpRequest], Any]] = []
        self._response_middleware: list[Callable[[HttpResponse], Any]] = []
        self._around_middleware: list[Callable[..., Any]] = []
        self._dump: bool = False
        self._dump_and_die: bool = False

    def _copy_config_to(self, target: BaseRequestBuilder) -> None:
        target._base_url = self._base_url
        target._url_parameters = dict(self._url_parameters)
        target._query_parameters = dict(self._query_parameters)
        target._headers = ResponseHeaders(self._headers)
        target._body_format = self._body_format
        target._raw_body = self._raw_body
        target._raw_content_type = self._raw_content_type
        target._auto_content_type = self._auto_content_type
        target._explicit_content_type = self._explicit_content_type
        target._attachments = list(self._attachments)
        target._auth_spec = self._auth_spec
        target._timeout = self._timeout
        target._timeout_set = self._timeout_set
        target._connect_timeout = self._connect_timeout
        target._connect_timeout_set = self._connect_timeout_set
        target._retry_configured = self._retry_configured
        target._retry_max_attempts = self._retry_max_attempts
        target._retry_sleep_schedule = (
            list(self._retry_sleep_schedule)
            if self._retry_sleep_schedule is not None
            else None
        )
        target._retry_sleep_ms = self._retry_sleep_ms
        target._retry_sleep_arity = self._retry_sleep_arity
        target._retry_when = self._retry_when
        target._retry_when_arity = self._retry_when_arity
        target._retry_throw = self._retry_throw
        target._truncate_exceptions_at = self._truncate_exceptions_at
        target._truncate_exceptions_set = self._truncate_exceptions_set
        target._options = dict(self._options)
        target._request_middleware = list(self._request_middleware)
        target._response_middleware = list(self._response_middleware)
        target._around_middleware = list(self._around_middleware)
        target._dump = self._dump
        target._dump_and_die = self._dump_and_die

    def base_url(self, url: str) -> Self:
        """Set the base URL for relative request paths."""
        if not isinstance(url, str):
            raise TypeError(f"base_url() must be a str, got {type(url).__name__}")
        reject_control_chars(url, label="base_url()")
        if "{" not in url and "}" not in url:
            validate_url(url, allow_relative=False)
        self._base_url = url
        return self

    def with_url_parameters(self, parameters: Mapping[str, Any]) -> Self:
        """Define RFC 6570 URI template parameters to expand into the request URL."""
        if not isinstance(parameters, Mapping):
            raise TypeError(
                f"with_url_parameters() expects a Mapping, got {type(parameters).__name__}"
            )
        for key in parameters:
            if not isinstance(key, str) or not key:
                raise ValueError("URI template parameter keys must be non-empty strings.")
            reject_control_chars(key, label="URI template parameter key")
        self._url_parameters.update(parameters)
        return self

    def with_query_parameters(self, parameters: Mapping[str, Any]) -> Self:
        """Attach URL query parameters merged cleanly with inline URL query strings."""
        if not isinstance(parameters, Mapping):
            raise TypeError(
                f"with_query_parameters() expects a Mapping, got {type(parameters).__name__}"
            )
        for key in parameters:
            if not isinstance(key, str) or not key:
                raise ValueError("Query parameter keys must be non-empty strings.")
            reject_control_chars(key, label="Query parameter key")
        self._query_parameters.update(parameters)
        return self

    def _clear_auto_content_type(self) -> None:
        if (
            self._auto_content_type is not None
            and self._headers.get("content-type") == self._auto_content_type
        ):
            del self._headers["content-type"]
        self._auto_content_type = None

    def as_json(self) -> Self:
        """Encode request payloads using ``application/json`` (the default)."""
        self._body_format = "json"
        self._raw_body = None
        self._raw_content_type = None
        self._attachments.clear()
        self._clear_auto_content_type()
        return self

    def as_form(self) -> Self:
        """Encode request payloads using ``application/x-www-form-urlencoded``."""
        self._body_format = "form"
        self._raw_body = None
        self._raw_content_type = None
        self._attachments.clear()
        self._clear_auto_content_type()
        return self

    def as_multipart(self) -> Self:
        """Encode request payloads using ``multipart/form-data``."""
        self._body_format = "multipart"
        self._raw_body = None
        self._raw_content_type = None
        self._clear_auto_content_type()
        return self

    def content_type(self, content_type: str) -> Self:
        """Set an explicit ``Content-Type`` header for the outgoing request."""
        cleaned = _validate_header_string(content_type, label="content_type()")
        if not cleaned.strip():
            raise ValueError("content_type() must not be empty.")
        self._explicit_content_type = cleaned
        self._auto_content_type = None
        self._headers["Content-Type"] = cleaned
        return self

    def with_body(
        self,
        content: bytes | bytearray | str | IO[Any] | ReadableStream,
        content_type: str = "application/json",
    ) -> Self:
        """Provide a raw request body along with its content type."""
        cleaned_ct = _validate_header_string(content_type, label="with_body() content_type")
        if not cleaned_ct.strip():
            raise ValueError("with_body() content_type must not be empty.")
        if not isinstance(content, (bytes, bytearray, str)) and not (
            hasattr(content, "read") and callable(content.read)
        ):
            raise TypeError(
                "with_body() content must be bytes, bytearray, str, or a readable stream, "
                f"got {type(content).__name__}"
            )
        self._body_format = "raw"
        self._raw_body = content
        self._raw_content_type = cleaned_ct
        self._auto_content_type = cleaned_ct
        self._attachments.clear()
        self._headers["Content-Type"] = cleaned_ct
        return self

    def attach(
        self,
        name: str,
        contents: bytes | bytearray | str | IO[Any] | ReadableStream,
        filename: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Self:
        """Attach a file or stream for a ``multipart/form-data`` request."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError("attach() field name must be a non-empty string.")
        reject_control_chars(name, label="attach() field name")

        if not isinstance(contents, (bytes, bytearray, str)) and not (
            hasattr(contents, "read") and callable(contents.read)
        ):
            raise TypeError(
                "attach() contents must be bytes, bytearray, str, or a readable stream, "
                f"got {type(contents).__name__}"
            )

        resolved_filename: str | None = filename
        if resolved_filename is None:
            raw_stream_name = getattr(contents, "name", None)
            if isinstance(raw_stream_name, (str, os.PathLike)):
                resolved_filename = Path(os.fspath(raw_stream_name)).name
        if resolved_filename is not None:
            if not isinstance(resolved_filename, str):
                raise TypeError(
                    f"attach() filename must be str or None, got {type(resolved_filename).__name__}"
                )
            reject_control_chars(resolved_filename, label="attach() filename")
            stripped_name = resolved_filename.replace("\\", "/").rsplit("/", 1)[-1]
            if not stripped_name or stripped_name in (".", ".."):
                raise ValueError(
                    f"attach() filename must be a valid non-empty filename, got {resolved_filename!r}"
                )
            resolved_filename = stripped_name

        validated_headers: dict[str, str] | None = None
        if headers is not None:
            if not isinstance(headers, Mapping):
                raise TypeError(
                    f"attach() headers must be a Mapping or None, got {type(headers).__name__}"
                )
            hdrs = ResponseHeaders()
            for hk, hv in headers.items():
                hdrs[validate_outbound_header_name(hk)] = validate_outbound_header_value(hv)
            validated_headers = dict(hdrs.raw_items())

        self._body_format = "multipart"
        self._raw_body = None
        self._raw_content_type = None
        self._clear_auto_content_type()
        self._attachments.append(
            (name, contents, resolved_filename, validated_headers)
        )
        return self

    def with_headers(self, headers: Mapping[str, str]) -> Self:
        """Merge ``headers`` case-insensitively into existing request headers."""
        if not isinstance(headers, Mapping):
            raise TypeError(
                f"with_headers() expects a Mapping[str, str], got {type(headers).__name__}"
            )
        for k, v in headers.items():
            safe_k = validate_outbound_header_name(k)
            safe_v = validate_outbound_header_value(v)
            lower_k = safe_k.lower()
            if lower_k == "authorization":
                self._auth_spec = None
            elif lower_k == "content-type":
                self._auto_content_type = None
            self._headers[safe_k] = safe_v
        return self

    def with_header(self, name: str, value: str) -> Self:
        """Set or replace a single request header case-insensitively."""
        safe_k = validate_outbound_header_name(name)
        safe_v = validate_outbound_header_value(value)
        lower_k = safe_k.lower()
        if lower_k == "authorization":
            self._auth_spec = None
        elif lower_k == "content-type":
            self._auto_content_type = None
        self._headers[safe_k] = safe_v
        return self

    def replace_headers(self, headers: Mapping[str, str]) -> Self:
        """Replace all previously configured request headers with ``headers``."""
        if not isinstance(headers, Mapping):
            raise TypeError(
                f"replace_headers() expects a Mapping[str, str], got {type(headers).__name__}"
            )
        new_headers = ResponseHeaders()
        for k, v in headers.items():
            new_headers[validate_outbound_header_name(k)] = validate_outbound_header_value(v)
        self._headers = new_headers
        self._auth_spec = None
        self._auto_content_type = None
        return self

    def accept(self, content_type: str) -> Self:
        """Set the ``Accept`` header specifying the expected response media type."""
        cleaned = _validate_header_string(content_type, label="accept()")
        if not cleaned.strip():
            raise ValueError("accept() content_type must not be empty.")
        self._headers["Accept"] = cleaned
        return self

    def accept_json(self) -> Self:
        """Specify ``Accept: application/json`` on the outgoing request."""
        return self.accept("application/json")

    def with_basic_auth(self, username: str, password: str) -> Self:
        """Attach HTTP Basic authentication credentials."""
        if not isinstance(username, str) or not isinstance(password, str):
            raise TypeError("with_basic_auth() username and password must be strings.")
        reject_control_chars(username, label="Basic auth username")
        reject_control_chars(password, label="Basic auth password")
        if ":" in username:
            raise ValueError("Basic auth username must not contain ':'.")
        if "authorization" in self._headers:
            del self._headers["authorization"]
        self._auth_spec = ("basic", username, password)
        return self

    def with_digest_auth(self, username: str, password: str) -> Self:
        """Attach HTTP Digest authentication credentials."""
        if not isinstance(username, str) or not isinstance(password, str):
            raise TypeError("with_digest_auth() username and password must be strings.")
        reject_control_chars(username, label="Digest auth username")
        reject_control_chars(password, label="Digest auth password")
        if "authorization" in self._headers:
            del self._headers["authorization"]
        self._auth_spec = ("digest", username, password)
        return self

    def with_token(self, token: str, token_type: str = "Bearer") -> Self:
        """Attach a bearer (or custom scheme) token via the ``Authorization`` header."""
        cleaned_token = _validate_header_string(token, label="with_token() token")
        cleaned_type = _validate_header_string(token_type, label="with_token() token_type")
        if not cleaned_token.strip():
            raise ValueError("with_token() token must not be empty.")
        if cleaned_token != cleaned_token.strip():
            raise ValueError("with_token() token must not have leading or trailing whitespace.")
        if not cleaned_type.strip() or not _AUTH_SCHEME_RE.match(cleaned_type):
            raise ValueError(
                f"with_token() token_type must be a valid HTTP auth scheme token, got {token_type!r}."
            )
        if cleaned_type.lower() == "bearer" and any(ch.isspace() for ch in cleaned_token):
            raise ValueError("with_token() Bearer token must not contain whitespace.")
        self._auth_spec = None
        self._headers["Authorization"] = f"{cleaned_type} {cleaned_token}"
        return self

    def timeout(self, seconds: float | None) -> Self:
        """Set maximum request timeout in seconds (default 30.0s), or ``None`` to disable."""
        self._timeout = (
            None
            if seconds is None
            else validate_non_negative_seconds(seconds, label="timeout()")
        )
        self._timeout_set = True
        return self

    def connect_timeout(self, seconds: float | None) -> Self:
        """Set maximum TCP connection timeout in seconds (default 10.0s), or ``None`` to disable."""
        self._connect_timeout = (
            None
            if seconds is None
            else validate_non_negative_seconds(seconds, label="connect_timeout()")
        )
        self._connect_timeout_set = True
        return self

    def retry(
        self,
        times: int | Sequence[float],
        sleep_milliseconds: float | RetrySleepCallback = 0,
        when: RetryWhenCallback | None = None,
        *,
        throw: bool = True,
    ) -> Self:
        """
        Automatically retry failed requests (connection errors or 4xx/5xx responses).

        ``times`` may be a total attempt count (1..1000) or a sequence of per-retry
        delays in milliseconds (e.g. ``[100, 200]`` makes up to 3 total attempts).
        ``when`` may be sync or async and receives ``(exc, pending_request)`` (or
        ``(exc)``), allowing in-place token/header mutation on ``pending_request``.
        """
        if not isinstance(throw, bool):
            raise TypeError(f"retry() throw must be bool, got {type(throw).__name__}")
        if isinstance(times, bool):
            raise TypeError("retry() times must be an int or Sequence, not bool.")

        schedule: list[float] | None = None
        if isinstance(times, int):
            if times < 1 or times > _MAX_RETRY_ATTEMPTS:
                raise ValueError(
                    f"retry() times must be between 1 and {_MAX_RETRY_ATTEMPTS}, got {times}"
                )
            max_attempts = times
        elif isinstance(times, Sequence) and not isinstance(
            times, (str, bytes, bytearray, memoryview)
        ):
            if len(times) >= _MAX_RETRY_ATTEMPTS:
                raise ValueError(
                    f"retry() sleep schedule exceeds maximum of {_MAX_RETRY_ATTEMPTS} attempts."
                )
            schedule = [
                _validate_sleep_ms(item, label="retry() sleep schedule item")
                for item in times
            ]
            max_attempts = len(schedule) + 1
        else:
            raise TypeError(
                f"retry() times must be an int or Sequence, got {type(times).__name__}"
            )

        if callable(sleep_milliseconds):
            raw_sleep = inspect.unwrap(sleep_milliseconds)
            if inspect.iscoroutinefunction(sleep_milliseconds) or inspect.iscoroutinefunction(
                raw_sleep
            ):
                raise TypeError(
                    "retry() sleep_milliseconds callback must be synchronous."
                )
            if schedule is not None:
                raise ValueError(
                    "retry() cannot combine a sleep schedule in times with a sleep_milliseconds callable."
                )
            sleep_arg: float | Callable[..., Any] = sleep_milliseconds
        else:
            sleep_ms = _validate_sleep_ms(
                sleep_milliseconds, label="retry() sleep_milliseconds"
            )
            if schedule is not None and sleep_ms != 0.0:
                raise ValueError(
                    "retry() cannot combine a sleep schedule in times with non-zero sleep_milliseconds."
                )
            sleep_arg = sleep_ms

        if when is not None and not callable(when):
            raise TypeError(
                f"retry() when predicate must be callable or None, got {type(when).__name__}"
            )

        self._retry_configured = True
        self._retry_max_attempts = max_attempts
        self._retry_sleep_schedule = schedule
        self._retry_sleep_ms = sleep_arg
        self._retry_sleep_arity = _callable_arity(sleep_arg) if callable(sleep_arg) else None
        self._retry_when = when
        self._retry_when_arity = _callable_arity(when) if when is not None else None
        self._retry_throw = throw
        return self

    def truncate_exceptions_at(self, length: int) -> Self:
        """Override ``RequestException`` message body truncation length for this request."""
        if isinstance(length, bool) or not isinstance(length, int) or length < 1:
            raise ValueError(
                f"truncate_exceptions_at() expects a positive int, got {length!r}"
            )
        self._truncate_exceptions_at = validate_truncation_length(length)
        self._truncate_exceptions_set = True
        return self

    def dont_truncate_exceptions(self) -> Self:
        """Disable ``RequestException`` message body truncation for this request."""
        self._truncate_exceptions_at = None
        self._truncate_exceptions_set = True
        return self

    def with_options(self, options: Mapping[str, Any]) -> Self:
        """Merge validated per-request HTTP client options."""
        validated = normalize_and_validate_options(options)
        self._options.update(validated)
        return self

    def with_request_middleware(self, middleware: RequestMiddleware) -> Self:
        """Attach a sync or async request middleware executed before dispatch."""
        if not callable(middleware):
            raise TypeError(
                f"with_request_middleware() expects callable, got {type(middleware).__name__}"
            )
        self._request_middleware.append(middleware)
        return self

    def with_response_middleware(self, middleware: ResponseMiddleware) -> Self:
        """Attach a sync or async response middleware executed after response receipt."""
        if not callable(middleware):
            raise TypeError(
                f"with_response_middleware() expects callable, got {type(middleware).__name__}"
            )
        self._response_middleware.append(middleware)
        return self

    @overload
    def with_middleware(self, middleware: RequestMiddleware) -> Self: ...

    @overload
    def with_middleware(self, middleware: AroundMiddleware) -> Self: ...

    def with_middleware(
        self,
        middleware: Callable[..., Any],
    ) -> Self:
        """
        Attach a per-request middleware.

        A 2-argument callable ``(request, next_handler)`` wraps transport dispatch;
        a 1-argument callable ``(request)`` runs as a request middleware.
        """
        if not callable(middleware):
            raise TypeError(
                f"with_middleware() expects callable, got {type(middleware).__name__}"
            )
        pos_count, has_varargs = _callable_arity(middleware)
        if has_varargs or pos_count >= 2:
            self._around_middleware.append(middleware)
        else:
            self._request_middleware.append(middleware)
        return self

    def dump(self) -> Self:
        """Dump a credential-redacted snapshot of the outgoing request before sending."""
        self._dump = True
        return self

    def dd(self) -> Self:
        """Dump a redacted snapshot of the outgoing request and halt via ``DumpAndDie``."""
        self._dump_and_die = True
        return self


class PendingRequest(BaseRequestBuilder):
    """
    Fluent builder for configuring and executing asynchronous outbound HTTP requests.

    Fluent configuration methods mutate ``self`` and return ``self``. Every request
    execution operates on an isolated execution clone so shared ``PendingRequest``
    instances are concurrency-safe while ``retry(..., when=...)`` callbacks can mutate
    the in-flight attempt cleanly.
    """

    def clone(self) -> Self:
        """Create an isolated shallow copy of this ``PendingRequest`` configuration."""
        copy = self.__class__(manager=self._manager)
        self._copy_config_to(copy)
        return copy

    async def head(
        self,
        url: str,
        query: Mapping[str, Any] | str | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP HEAD request."""
        return await self._execute("HEAD", url, query=query)

    async def get(
        self,
        url: str,
        query: Mapping[str, Any] | str | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP GET request."""
        return await self._execute("GET", url, query=query)

    async def post(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP POST request."""
        return await self._execute("POST", url, data=data)

    async def put(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP PUT request."""
        return await self._execute("PUT", url, data=data)

    async def patch(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP PATCH request."""
        return await self._execute("PATCH", url, data=data)

    async def delete(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP DELETE request."""
        return await self._execute("DELETE", url, data=data)

    async def send(
        self,
        method: str,
        url: str,
        options: Mapping[str, Any] | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP request with an explicit verb and optional options."""
        normalized_method = validate_http_method(method)
        if options is None:
            return await self._execute(normalized_method, url)
        if not isinstance(options, Mapping):
            raise TypeError(
                f"send() options must be a Mapping or None, got {type(options).__name__}"
            )

        work = self.clone()
        call_query, call_data = apply_send_options(work, options)
        return await work._execute(
            normalized_method,
            url,
            query=call_query,
            data=call_data,
            _already_cloned=True,
        )

    def _resolve_target_url(
        self,
        url: str,
        *,
        call_query: Mapping[str, Any] | str | None,
    ) -> str:
        expanded_url = (
            expand_uri_template(url, self._url_parameters)
            if self._url_parameters
            else url
        )
        expanded_base = (
            expand_uri_template(self._base_url, self._url_parameters)
            if (self._base_url is not None and self._url_parameters)
            else self._base_url
        )
        joined = join_base_url(expanded_base, expanded_url)
        return merge_query_params(
            joined,
            self._query_parameters if self._query_parameters else None,
            call_query,
        )

    def _resolve_timeouts(
        self,
        merged_options: Mapping[str, Any],
    ) -> tuple[httpx.Timeout, float | None]:
        raw_timeout: Any = (
            self._timeout
            if self._timeout_set
            else merged_options.get("timeout", self._manager.default_timeout)
        )
        raw_connect: Any = (
            self._connect_timeout
            if self._connect_timeout_set
            else merged_options.get(
                "connect_timeout", self._manager.default_connect_timeout
            )
        )

        if isinstance(raw_timeout, httpx.Timeout):
            connect_float = (
                float(raw_connect)
                if isinstance(raw_connect, (int, float)) and not isinstance(raw_connect, bool)
                else None
            )
            if self._connect_timeout_set or "connect_timeout" in self._options:
                updated = httpx.Timeout(
                    connect=connect_float,
                    read=raw_timeout.read,
                    write=raw_timeout.write,
                    pool=raw_timeout.pool,
                )
                return updated, connect_float
            return raw_timeout, (
                float(raw_timeout.connect)
                if isinstance(raw_timeout.connect, (int, float))
                else None
            )

        if raw_timeout is None:
            connect_float = (
                float(raw_connect)
                if isinstance(raw_connect, (int, float)) and not isinstance(raw_connect, bool)
                else None
            )
            return httpx.Timeout(None, connect=connect_float), connect_float

        total_float = float(raw_timeout)
        if raw_connect is None:
            connect_float = None
        else:
            raw_connect_float = float(raw_connect)
            if not self._connect_timeout_set and "connect_timeout" not in merged_options:
                connect_float = min(total_float, raw_connect_float)
            else:
                connect_float = raw_connect_float
        return httpx.Timeout(total_float, connect=connect_float), connect_float

    def _build_auth(self) -> tuple[httpx.Auth | None, str | None]:
        if self._auth_spec is None:
            return None, None
        kind, username, password = self._auth_spec
        if kind == "basic":
            # BasicAuth is materialized onto the request header before request middleware runs.
            return None, "BasicAuth"
        return httpx.DigestAuth(username, password), "DigestAuth"

    def _build_httpx_request(
        self,
        *,
        method: str,
        resolved_url: str,
        timeout_obj: httpx.Timeout,
        merged_options: Mapping[str, Any],
        materialized_raw_body: bytes | None,
        materialized_attachments: list[
            tuple[str, tuple[str | None, bytes, str | None, dict[str, str]]]
        ],
        data: Any,
    ) -> HttpRequest:
        headers = ResponseHeaders(self._headers)
        cookies = merged_options.get("cookies")
        is_json = False
        is_form = False
        is_multipart = False
        payload_data: dict[str, Any] | None = (
            dict(data) if isinstance(data, Mapping) else None
        )

        build_kwargs: dict[str, Any] = {
            "extensions": {"timeout": timeout_obj.as_dict()},
        }
        if cookies is not None:
            build_kwargs["cookies"] = clone_cookie_option(cookies)

        if materialized_raw_body is not None:
            if data is not None:
                raise ValueError("Cannot pass request 'data' alongside with_body().")
            build_kwargs["content"] = materialized_raw_body
            if (
                self._raw_content_type is not None
                and "content-type" not in headers
            ):
                headers["Content-Type"] = self._raw_content_type
            media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            is_json = media_type == "application/json" or media_type.endswith("+json")
            is_form = media_type == "application/x-www-form-urlencoded"
        elif self._body_format == "multipart" or materialized_attachments:
            is_multipart = True
            if "content-type" in headers and "boundary=" not in headers["content-type"].lower():
                del headers["content-type"]
            files_list: list[tuple[str, Any]] = []
            for field_name, file_tuple in materialized_attachments:
                fname, fbytes, fctype, fheaders = file_tuple
                if fheaders:
                    files_list.append(
                        (field_name, (fname, fbytes, fctype, fheaders))
                    )
                elif fctype is not None:
                    files_list.append((field_name, (fname, fbytes, fctype)))
                else:
                    files_list.append((field_name, (fname, fbytes)))
            if data is not None:
                if not isinstance(data, Mapping):
                    raise TypeError(
                        f"Multipart request data must be a Mapping, got {type(data).__name__}"
                    )
                if files_list:
                    build_kwargs["data"] = dict(data)
                else:
                    for field_key, field_val in data.items():
                        files_list.append(
                            (str(field_key), (None, _normalize_multipart_field_value(field_val)))
                        )
            if files_list:
                build_kwargs["files"] = files_list
        elif self._body_format == "form":
            is_form = True
            if data is not None:
                if not isinstance(data, Mapping):
                    raise TypeError(
                        f"Form request data must be a Mapping, got {type(data).__name__}"
                    )
                build_kwargs["data"] = dict(data)
            elif "content-type" not in headers:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif data is not None:
            is_json = True
            build_kwargs["json"] = data

        if headers:
            build_kwargs["headers"] = headers.raw_items()

        # Construct httpx.Request directly without eagerly instantiating a shared AsyncClient pool.
        httpx_req = httpx.Request(method, resolved_url, **build_kwargs)
        if self._auth_spec is not None and self._auth_spec[0] == "basic":
            _, username, password = self._auth_spec
            basic_flow = httpx.BasicAuth(username, password).auth_flow(httpx_req)
            httpx_req = next(basic_flow)

        return HttpRequest(
            httpx_req,
            is_json=is_json,
            is_form=is_form,
            is_multipart=is_multipart,
            payload_data=payload_data,
        )

    async def _run_request_middlewares(
        self,
        req: HttpRequest,
    ) -> HttpRequest:
        current = req
        for mw in self._manager.global_request_middlewares():
            res = mw(current)
            if isinstance(res, Awaitable):
                res = await res
            if not isinstance(res, HttpRequest):
                raise TypeError(
                    "Global request middleware must return an HttpRequest, "
                    f"got {type(res).__name__}"
                )
            current = res
        for mw in self._request_middleware:
            res = mw(current)
            if isinstance(res, Awaitable):
                res = await res
            if not isinstance(res, HttpRequest):
                raise TypeError(
                    "Request middleware must return an HttpRequest, "
                    f"got {type(res).__name__}"
                )
            current = res
        return current

    async def _run_response_middlewares(
        self,
        resp: HttpResponse,
    ) -> HttpResponse:
        current = resp
        for mw in self._response_middleware:
            res = mw(current)
            if isinstance(res, Awaitable):
                res = await res
            if not isinstance(res, HttpResponse):
                raise TypeError(
                    "Response middleware must return an HttpResponse, "
                    f"got {type(res).__name__}"
                )
            current = res
        for mw in self._manager.global_response_middlewares():
            res = mw(current)
            if isinstance(res, Awaitable):
                res = await res
            if not isinstance(res, HttpResponse):
                raise TypeError(
                    "Global response middleware must return an HttpResponse, "
                    f"got {type(res).__name__}"
                )
            current = res
        return current

    async def _dispatch_fake_with_auth(
        self,
        fake: HttpFake,
        http_req: HttpRequest,
        *,
        auth_obj: httpx.Auth | None,
        truncation_arg: int | None | Literal[UnsetTruncation.UNSET],
    ) -> HttpResponse:
        if auth_obj is None:
            return await fake.handle(http_req, truncate_exceptions_at=truncation_arg)

        auth_flow = auth_obj.async_auth_flow(http_req.to_httpx())
        try:
            current_httpx_req = await auth_flow.__anext__()
            while True:
                current_req = HttpRequest(
                    current_httpx_req,
                    is_json=http_req.is_json(),
                    is_form=http_req.is_form(),
                    is_multipart=http_req.is_multipart(),
                    payload_data=http_req._payload_data,
                    content_cache=http_req._content_cache,
                )
                http_res = await fake.handle(
                    current_req,
                    truncate_exceptions_at=truncation_arg,
                )
                try:
                    current_httpx_req = await auth_flow.asend(http_res.to_httpx())
                except StopAsyncIteration:
                    return http_res
                except (httpx.RequestError, ValueError) as exc:
                    raise ConnectionException(str(exc), request=current_req) from exc
        finally:
            await auth_flow.aclose()

    async def _dispatch_transport(
        self,
        http_req: HttpRequest,
        *,
        attempt_req: PendingRequest,
        auth_obj: httpx.Auth | None,
        merged_options: Mapping[str, Any],
    ) -> HttpResponse:
        truncation_arg: int | None | Literal[UnsetTruncation.UNSET] = (
            attempt_req._truncate_exceptions_at
            if attempt_req._truncate_exceptions_set
            else UNSET_TRUNCATION
        )
        fake = HttpFake.get_active()
        if fake is not None:
            return await self._dispatch_fake_with_auth(
                fake,
                http_req,
                auth_obj=auth_obj,
                truncation_arg=truncation_arg,
            )

        needs_ephemeral = any(
            k in EPHEMERAL_CLIENT_OPTION_KEYS for k in attempt_req._options
        )
        follow_redirects = merged_options.get(
            "follow_redirects",
            attempt_req._manager.default_follow_redirects,
        )
        send_kwargs: dict[str, Any] = {
            "follow_redirects": follow_redirects,
        }
        if auth_obj is not None:
            send_kwargs["auth"] = auth_obj

        try:
            if needs_ephemeral:
                async with attempt_req._manager.build_ephemeral_client(
                    merged_options
                ) as temp_client:
                    raw_resp = await temp_client.send(
                        http_req.to_httpx(), **send_kwargs
                    )
            else:
                shared_client = attempt_req._manager.get_client()
                with attempt_req._manager._track_client_use(shared_client):
                    raw_resp = await shared_client.send(
                        http_req.to_httpx(), **send_kwargs
                    )
        except httpx.RequestError as exc:
            raise ConnectionException(str(exc), request=http_req) from exc
        except ValueError as exc:
            # httpx.DigestAuth raises raw ValueError when parsing malformed WWW-Authenticate challenges.
            if isinstance(auth_obj, httpx.DigestAuth):
                raise ConnectionException(str(exc), request=http_req) from exc
            raise

        return HttpResponse(
            raw_resp,
            request=http_req,
            truncate_exceptions_at=truncation_arg,
        )

    async def _dispatch_with_around_middleware(
        self,
        http_req: HttpRequest,
        *,
        attempt_req: PendingRequest,
        auth_obj: httpx.Auth | None,
        merged_options: Mapping[str, Any],
    ) -> HttpResponse:
        async def terminal(req: HttpRequest) -> HttpResponse:
            return await self._dispatch_transport(
                req,
                attempt_req=attempt_req,
                auth_obj=auth_obj,
                merged_options=merged_options,
            )

        handler: Callable[[HttpRequest], Awaitable[HttpResponse]] = terminal
        for mw in reversed(attempt_req._around_middleware):
            handler = _make_around_step(mw, handler)

        return await handler(http_req)

    def _compute_retry_delay_ms(
        self,
        attempt: int,
        exc: RetryError,
    ) -> float:
        if self._retry_sleep_schedule is not None:
            return self._retry_sleep_schedule[attempt - 1]
        if callable(self._retry_sleep_ms):
            pos_count, has_varargs = (
                self._retry_sleep_arity
                if self._retry_sleep_arity is not None
                else _callable_arity(self._retry_sleep_ms)
            )
            if has_varargs or pos_count >= 2:
                raw_delay = self._retry_sleep_ms(attempt, exc)
            elif pos_count == 1:
                raw_delay = self._retry_sleep_ms(attempt)
            else:
                raw_delay = self._retry_sleep_ms()
            if isinstance(raw_delay, Awaitable):
                if inspect.iscoroutine(raw_delay):
                    raw_delay.close()
                raise TypeError(
                    "retry() sleep_milliseconds callback returned an awaitable; async sleep callbacks are not supported."
                )
            return _validate_sleep_ms(
                raw_delay, label="retry() sleep_milliseconds callback return value"
            )
        return self._retry_sleep_ms

    async def _evaluate_retry_when(
        self,
        exc: RetryError,
        attempt_req: PendingRequest,
    ) -> bool:
        if self._retry_when is None:
            return True
        pos_count, has_varargs = (
            self._retry_when_arity
            if self._retry_when_arity is not None
            else _callable_arity(self._retry_when)
        )
        if has_varargs or pos_count >= 2:
            res = self._retry_when(exc, attempt_req)
        elif pos_count == 1:
            res = self._retry_when(exc)
        else:
            res = self._retry_when()
        if isinstance(res, Awaitable):
            res = await res
        return bool(res)

    async def _execute(
        self,
        method: str,
        url: str,
        *,
        query: Mapping[str, Any] | str | None = None,
        data: Any = None,
        _already_cloned: bool = False,
    ) -> HttpResponse:
        attempt_req = self if _already_cloned else self.clone()

        # Memoize materialized stream bytes per object reference so retries replay
        # non-rewindable streams cleanly while picking up when()-mutated payloads.
        materialized_cache: dict[int, tuple[object, bytes]] = {}

        async def _get_materialized(
            source: bytes | bytearray | str | IO[Any] | ReadableStream,
            *,
            label: str,
        ) -> bytes:
            sid = id(source)
            cached = materialized_cache.get(sid)
            if cached is not None and cached[0] is source:
                return cached[1]
            raw_bytes = await _materialize_payload_bytes(source, label=label)
            materialized_cache[sid] = (source, raw_bytes)
            return raw_bytes

        max_attempts = attempt_req._retry_max_attempts
        for attempt in range(1, max_attempts + 1):
            materialized_raw_body: bytes | None = None
            if attempt_req._raw_body is not None:
                materialized_raw_body = await _get_materialized(
                    attempt_req._raw_body, label="with_body() content"
                )

            materialized_attachments: list[
                tuple[str, tuple[str | None, bytes, str | None, dict[str, str]]]
            ] = []
            for att_name, att_contents, att_filename, att_headers in attempt_req._attachments:
                att_bytes = await _get_materialized(
                    att_contents, label=f"attach({att_name!r}) contents"
                )
                part_headers = dict(att_headers) if att_headers is not None else {}
                part_ctype: str | None = None
                for hk in list(part_headers):
                    if hk.lower() == "content-type":
                        part_ctype = part_headers.pop(hk)
                materialized_attachments.append(
                    (att_name, (att_filename, att_bytes, part_ctype, part_headers))
                )

            merged_options = attempt_req._manager.global_options()
            merged_options.update(attempt_req._options)

            resolved_url = attempt_req._resolve_target_url(url, call_query=query)
            timeout_obj, connect_float = attempt_req._resolve_timeouts(merged_options)
            auth_obj, auth_label = attempt_req._build_auth()
            http_req = attempt_req._build_httpx_request(
                method=method,
                resolved_url=resolved_url,
                timeout_obj=timeout_obj,
                merged_options=merged_options,
                materialized_raw_body=materialized_raw_body,
                materialized_attachments=materialized_attachments,
                data=data,
            )

            if (
                http_req.is_multipart()
                or attempt_req._dump
                or attempt_req._dump_and_die
                or bool(attempt_req._around_middleware)
                or HttpFake.get_active() is not None
            ):
                await http_req.ensure_read()

            http_req = await attempt_req._run_request_middlewares(http_req)

            if attempt_req._dump_and_die or attempt_req._dump:
                snapshot = http_req.to_debug_dict(
                    auth_type=auth_label,
                    timeout=timeout_obj,
                    connect_timeout=connect_float,
                    options=merged_options,
                )
                if attempt_req._dump_and_die:
                    debug_dd(snapshot)
                debug_dump(snapshot)

            started_ns = time.perf_counter_ns()
            caught_exc: ConnectionException | RequestException | None = None
            http_res: HttpResponse | None = None
            try:
                http_res = await attempt_req._dispatch_with_around_middleware(
                    http_req,
                    attempt_req=attempt_req,
                    auth_obj=auth_obj,
                    merged_options=merged_options,
                )
                http_res = await attempt_req._run_response_middlewares(http_res)
            except ConnectionException as exc:
                caught_exc = exc

            if merged_options.get("debug"):
                elapsed_ms = (time.perf_counter_ns() - started_ns) / 1_000_000.0
                if http_res is not None:
                    logger.debug(
                        "HTTP %s %s -> %d (%.2f ms)",
                        http_req.method(),
                        redact_url(http_req.url()),
                        http_res.status(),
                        elapsed_ms,
                    )
                else:
                    logger.debug(
                        "HTTP %s %s -> connection error (%.2f ms): %s",
                        http_req.method(),
                        redact_url(http_req.url()),
                        elapsed_ms,
                        caught_exc,
                    )

            if not attempt_req._retry_configured:
                if caught_exc is not None:
                    raise caught_exc
                assert http_res is not None
                return http_res

            if caught_exc is None:
                assert http_res is not None
                if not http_res.failed():
                    return http_res
                caught_exc = http_res.to_exception()
                assert caught_exc is not None

            if attempt >= max_attempts:
                if isinstance(caught_exc, RequestException) and not attempt_req._retry_throw:
                    assert http_res is not None
                    return http_res
                raise caught_exc

            should_retry = await attempt_req._evaluate_retry_when(caught_exc, attempt_req)
            if not should_retry:
                if isinstance(caught_exc, RequestException) and not attempt_req._retry_throw:
                    assert http_res is not None
                    return http_res
                raise caught_exc

            delay_ms = attempt_req._compute_retry_delay_ms(attempt, caught_exc)
            if delay_ms > 0.0:
                await Sleep.for_(delay_ms).milliseconds()

        raise AssertionError("unreachable")  # pragma: no cover


__all__ = [
    "AroundMiddleware",
    "BaseRequestBuilder",
    "PendingRequest",
    "ReadableStream",
    "RequestDataPayload",
    "RequestMiddleware",
    "ResponseMiddleware",
    "RetryError",
    "RetrySleepCallback",
    "RetryWhenCallback",
    "apply_send_options",
    "validate_http_method",
]
