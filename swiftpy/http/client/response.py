"""
Outbound HTTP response wrapper with JSON/object inspection, status predicates,
error callbacks, and conditional exception throwing.
"""

from __future__ import annotations

import builtins
import copy
import inspect
import io
import json
from collections.abc import Awaitable, Callable, Mapping
from types import SimpleNamespace
from typing import Any, Final, Literal, Self, overload

import httpx

from swiftpy.http.client._options import (
    validate_outbound_header_name,
    validate_outbound_header_value,
)
from swiftpy.http.client.exceptions import RequestException
from swiftpy.http.client.manager import (
    UNSET_TRUNCATION,
    UnsetTruncation,
    validate_truncation_length,
)
from swiftpy.http.client.request import HttpRequest, redact_url
from swiftpy.http.response import ResponseHeaders
from swiftpy.support.arr import Arr

_UNSET: Final[object] = object()


def _callable_positional_arity(callback: Callable[..., Any]) -> tuple[int, bool]:
    """Return ``(positional_param_count, has_var_positional)`` for ``callback``."""
    try:
        sig = inspect.signature(callback)
    except (ValueError, TypeError):
        return (1, False)
    count = 0
    has_varargs = False
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            count += 1
        elif param.kind is inspect.Parameter.VAR_POSITIONAL:
            has_varargs = True
    return (count, has_varargs)


def _to_namespace(value: Any) -> Any:
    if isinstance(value, dict):
        return SimpleNamespace(
            **{str(k): _to_namespace(v) for k, v in value.items()}
        )
    if isinstance(value, list):
        return [_to_namespace(item) for item in value]
    return value


def _reject_awaitable_result(result: Any, *, method_name: str) -> None:
    if isinstance(result, Awaitable):
        if inspect.iscoroutine(result):
            result.close()
        raise TypeError(
            f"{method_name} callback returned an awaitable; use a synchronous callback."
        )


class HttpResponse:
    """
    Wrapper around an incoming ``httpx.Response`` providing ergonomic body/JSON
    inspection, status predicates, dict-style JSON indexing, and fluent
    ``throw*`` / ``on_error`` helpers.
    """

    def __init__(
        self,
        httpx_response: httpx.Response,
        *,
        request: HttpRequest | None = None,
        truncate_exceptions_at: int | None | Literal[UnsetTruncation.UNSET] = UNSET_TRUNCATION,
        headers_override: ResponseHeaders | None = None,
    ) -> None:
        self._raw: httpx.Response = httpx_response
        self._request: HttpRequest | None = request
        self._truncate_exceptions_at: int | None | Literal[UnsetTruncation.UNSET] = (
            UNSET_TRUNCATION
            if truncate_exceptions_at is UNSET_TRUNCATION
            else validate_truncation_length(truncate_exceptions_at)
        )
        self._headers: ResponseHeaders = (
            ResponseHeaders(headers_override)
            if headers_override is not None
            else ResponseHeaders(list(httpx_response.headers.multi_items()))
        )
        self._json_cached: Any = _UNSET
        self._object_cached: Any = _UNSET

    def body(self) -> str:
        """Return the decoded response body as a string."""
        return self._raw.text

    def content(self) -> bytes:
        """Return the raw response body bytes."""
        return self._raw.content

    def json(self, key: str | None = None, default: Any = None) -> Any:
        """
        Decode the JSON response body (or look up a dot-notation ``key`` via ``Arr.get``).

        Returns ``None`` (or ``default`` when ``key`` is supplied) for an empty body,
        and raises ``json.JSONDecodeError`` for non-empty malformed JSON payloads.
        """
        if self._json_cached is _UNSET:
            if not self._raw.content:
                self._json_cached = None
            else:
                self._json_cached = json.loads(self._raw.text)

        decoded = self._json_cached
        if key is None:
            return copy.deepcopy(decoded)
        if decoded is None:
            return default
        return copy.deepcopy(Arr.get(decoded, key, default))

    def object(self) -> Any:
        """Return the JSON body mapped recursively to ``SimpleNamespace`` objects."""
        if self._object_cached is _UNSET:
            decoded = self.json()
            self._object_cached = None if decoded is None else _to_namespace(decoded)
        return self._object_cached

    def collect(self, key: str | None = None) -> list[Any]:
        """Return the decoded JSON data (or nested ``key``) wrapped as a ``list``."""
        data = self.json(key)
        return list(Arr.wrap(data))

    def resource(self) -> io.BytesIO:
        """Return a fresh binary ``io.BytesIO`` stream positioned at offset 0."""
        return io.BytesIO(self.content())

    def status(self) -> int:
        """Return the integer HTTP status code."""
        return self._raw.status_code

    def reason(self) -> str:
        """Return the HTTP reason phrase."""
        return self._raw.reason_phrase

    def effective_uri(self) -> str:
        """Return the effective URL (including any followed redirects)."""
        try:
            return str(self._raw.url)
        except RuntimeError:
            return self._request.url() if self._request is not None else ""

    def request(self) -> HttpRequest | None:
        """Return the associated ``HttpRequest``, if available."""
        return self._request

    def successful(self) -> bool:
        """Return True if status code is >= 200 and < 300."""
        code = self.status()
        return 200 <= code < 300

    def redirect(self) -> bool:
        """Return True if status code is >= 300 and < 400."""
        code = self.status()
        return 300 <= code < 400

    def failed(self) -> bool:
        """Return True if status code is >= 400 (client or server error)."""
        return self.status() >= 400

    def client_error(self) -> bool:
        """Return True if status code is >= 400 and < 500."""
        code = self.status()
        return 400 <= code < 500

    def server_error(self) -> bool:
        """Return True if status code is >= 500."""
        return self.status() >= 500

    def ok(self) -> bool:
        """Return True when status code is 200 OK."""
        return self.status() == 200

    def created(self) -> bool:
        """Return True when status code is 201 Created."""
        return self.status() == 201

    def accepted(self) -> bool:
        """Return True when status code is 202 Accepted."""
        return self.status() == 202

    def no_content(self) -> bool:
        """Return True when status code is 204 No Content."""
        return self.status() == 204

    def moved_permanently(self) -> bool:
        """Return True when status code is 301 Moved Permanently."""
        return self.status() == 301

    def found(self) -> bool:
        """Return True when status code is 302 Found."""
        return self.status() == 302

    def bad_request(self) -> bool:
        """Return True when status code is 400 Bad Request."""
        return self.status() == 400

    def unauthorized(self) -> bool:
        """Return True when status code is 401 Unauthorized."""
        return self.status() == 401

    def payment_required(self) -> bool:
        """Return True when status code is 402 Payment Required."""
        return self.status() == 402

    def forbidden(self) -> bool:
        """Return True when status code is 403 Forbidden."""
        return self.status() == 403

    def not_found(self) -> bool:
        """Return True when status code is 404 Not Found."""
        return self.status() == 404

    def request_timeout(self) -> bool:
        """Return True when status code is 408 Request Timeout."""
        return self.status() == 408

    def conflict(self) -> bool:
        """Return True when status code is 409 Conflict."""
        return self.status() == 409

    def unprocessable_entity(self) -> bool:
        """Return True when status code is 422 Unprocessable Entity."""
        return self.status() == 422

    def too_many_requests(self) -> bool:
        """Return True when status code is 429 Too Many Requests."""
        return self.status() == 429

    def header(self, name: str) -> str:
        """Return the case-insensitive value for header ``name``, or ``''`` if absent."""
        if not isinstance(name, str):
            raise TypeError(f"Header name must be a str, got {type(name).__name__}")
        return self._headers.get(name, "")

    def has_header(self, name: str) -> bool:
        """Return True when header ``name`` exists (case-insensitive)."""
        return name in self._headers

    def headers(self) -> ResponseHeaders:
        """Return a defensive copy of ``ResponseHeaders`` (supports ``.getlist()``)."""
        return ResponseHeaders(self._headers)

    def __getitem__(self, key: str | int) -> Any:
        decoded = self.json()
        if decoded is None:
            raise TypeError("Response body is empty and cannot be indexed as JSON.")
        return decoded[key]

    def __contains__(self, key: builtins.object) -> bool:
        if not self._raw.content:
            return False
        try:
            decoded = self.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return False
        if isinstance(decoded, (dict, list)):
            return key in decoded
        return False

    def on_error(self, callback: Callable[[HttpResponse], Any]) -> Self:
        """Execute synchronous ``callback(response)`` immediately if ``failed()`` is True."""
        if not callable(callback):
            raise TypeError(
                f"on_error() callback must be callable, got {type(callback).__name__}"
            )
        if self.failed():
            result = callback(self)
            _reject_awaitable_result(result, method_name="on_error()")
        return self

    async def on_error_async(
        self,
        callback: Callable[[HttpResponse], Any | Awaitable[Any]],
    ) -> Self:
        """Execute sync or async ``callback(response)`` immediately if ``failed()`` is True."""
        if not callable(callback):
            raise TypeError(
                f"on_error_async() callback must be callable, got {type(callback).__name__}"
            )
        if self.failed():
            result = callback(self)
            if isinstance(result, Awaitable):
                await result
        return self

    def to_exception(self) -> RequestException | None:
        """Return a ``RequestException`` if ``failed()`` is True, otherwise ``None``."""
        if not self.failed():
            return None
        if self._truncate_exceptions_at is UNSET_TRUNCATION:
            return RequestException(self, request=self._request)
        return RequestException(
            self,
            request=self._request,
            truncate_at=self._truncate_exceptions_at,
        )

    def _build_forced_exception(self) -> RequestException:
        if self._truncate_exceptions_at is UNSET_TRUNCATION:
            return RequestException(self, request=self._request)
        return RequestException(
            self,
            request=self._request,
            truncate_at=self._truncate_exceptions_at,
        )

    def _invoke_throw_callback(
        self,
        callback: Callable[..., Any],
        exc: RequestException,
    ) -> None:
        pos_count, has_varargs = _callable_positional_arity(callback)
        if has_varargs or pos_count >= 2:
            result = callback(self, exc)
        elif pos_count == 1:
            result = callback(self)
        else:
            result = callback()
        _reject_awaitable_result(result, method_name="throw()")

    @overload
    def throw(self, callback: None = None) -> Self: ...

    @overload
    def throw(
        self, callback: Callable[[HttpResponse, RequestException], Any]
    ) -> Self: ...

    @overload
    def throw(self, callback: Callable[[HttpResponse], Any]) -> Self: ...

    @overload
    def throw(self, callback: Callable[[], Any]) -> Self: ...

    def throw(self, callback: Callable[..., Any] | None = None) -> Self:
        """
        Throw ``RequestException`` if ``failed()`` is True; otherwise return ``self``.
        Optional ``callback(response, exc)`` runs right before raising.
        """
        if callback is not None and not callable(callback):
            raise TypeError(
                f"throw() callback must be callable or None, got {type(callback).__name__}"
            )
        if self.failed():
            exc = self._build_forced_exception()
            if callback is not None:
                self._invoke_throw_callback(callback, exc)
            raise exc
        return self

    def _evaluate_condition(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        *,
        method_name: str,
    ) -> bool:
        if callable(condition):
            result = condition(self)
            _reject_awaitable_result(result, method_name=method_name)
            return result
        return condition

    @overload
    def throw_if(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: None = None,
    ) -> Self: ...

    @overload
    def throw_if(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: Callable[[HttpResponse, RequestException], Any],
    ) -> Self: ...

    @overload
    def throw_if(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: Callable[[HttpResponse], Any],
    ) -> Self: ...

    @overload
    def throw_if(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: Callable[[], Any],
    ) -> Self: ...

    def throw_if(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: Callable[..., Any] | None = None,
    ) -> Self:
        """Throw ``RequestException`` if ``failed()`` and ``condition`` is truthy."""
        if self.failed() and self._evaluate_condition(
            condition, method_name="throw_if()"
        ):
            return self.throw(callback)
        return self

    @overload
    def throw_unless(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: None = None,
    ) -> Self: ...

    @overload
    def throw_unless(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: Callable[[HttpResponse, RequestException], Any],
    ) -> Self: ...

    @overload
    def throw_unless(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: Callable[[HttpResponse], Any],
    ) -> Self: ...

    @overload
    def throw_unless(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: Callable[[], Any],
    ) -> Self: ...

    def throw_unless(
        self,
        condition: bool | Callable[[HttpResponse], bool],
        callback: Callable[..., Any] | None = None,
    ) -> Self:
        """Throw ``RequestException`` if ``failed()`` and ``condition`` is falsy."""
        if self.failed() and not self._evaluate_condition(
            condition, method_name="throw_unless()"
        ):
            return self.throw(callback)
        return self

    def throw_if_status(
        self,
        status_code: int | Callable[[int], bool],
    ) -> Self:
        """Throw ``RequestException`` when ``status()`` matches ``status_code`` (or predicate)."""
        current = self.status()
        if callable(status_code):
            matched = status_code(current)
            _reject_awaitable_result(matched, method_name="throw_if_status()")
            should_throw = matched
        elif isinstance(status_code, bool) or not isinstance(status_code, int):
            raise TypeError(
                f"throw_if_status() expects int or Callable[[int], bool], got {type(status_code).__name__}"
            )
        else:
            should_throw = current == status_code
        if should_throw:
            raise self._build_forced_exception()
        return self

    def throw_unless_status(
        self,
        status_code: int | Callable[[int], bool],
    ) -> Self:
        """Throw ``RequestException`` unless ``status()`` matches ``status_code`` (or predicate)."""
        current = self.status()
        if callable(status_code):
            matched = status_code(current)
            _reject_awaitable_result(matched, method_name="throw_unless_status()")
            matches = matched
        elif isinstance(status_code, bool) or not isinstance(status_code, int):
            raise TypeError(
                f"throw_unless_status() expects int or Callable[[int], bool], got {type(status_code).__name__}"
            )
        else:
            matches = current == status_code
        if not matches:
            raise self._build_forced_exception()
        return self

    def throw_if_server_error(self) -> Self:
        """Throw ``RequestException`` if ``server_error()`` is True (status >= 500)."""
        if self.server_error():
            raise self._build_forced_exception()
        return self

    def throw_if_client_error(self) -> Self:
        """Throw ``RequestException`` if ``client_error()`` is True (400 <= status < 500)."""
        if self.client_error():
            raise self._build_forced_exception()
        return self

    def _clone_with_headers(self, updated_headers: ResponseHeaders) -> Self:
        raw_req: httpx.Request | None
        try:
            raw_req = self._raw.request
        except RuntimeError:
            raw_req = self._request.to_httpx() if self._request is not None else None
        rebuilt = httpx.Response(
            status_code=self._raw.status_code,
            headers=updated_headers.raw_items(),
            content=self._raw.content,
            request=raw_req,
            extensions=dict(self._raw.extensions),
            history=list(self._raw.history),
        )
        return self.__class__(
            rebuilt,
            request=self._request,
            truncate_exceptions_at=self._truncate_exceptions_at,
            headers_override=updated_headers,
        )

    def with_header(self, name: str, value: str) -> Self:
        """Return a new ``HttpResponse`` with header ``name`` set to ``value``."""
        safe_name = validate_outbound_header_name(name)
        safe_value = validate_outbound_header_value(value)
        hdrs = self.headers()
        hdrs[safe_name] = safe_value
        return self._clone_with_headers(hdrs)

    def with_headers(self, headers: Mapping[str, str]) -> Self:
        """Return a new ``HttpResponse`` with ``headers`` merged case-insensitively."""
        if not isinstance(headers, Mapping):
            raise TypeError(
                f"with_headers() expects a Mapping[str, str], got {type(headers).__name__}"
            )
        hdrs = self.headers()
        for k, v in headers.items():
            hdrs[validate_outbound_header_name(k)] = validate_outbound_header_value(v)
        return self._clone_with_headers(hdrs)

    def without_header(self, name: str) -> Self:
        """Return a new ``HttpResponse`` with header ``name`` removed."""
        if not isinstance(name, str):
            raise TypeError(f"Header name must be a str, got {type(name).__name__}")
        hdrs = self.headers()
        if name in hdrs:
            del hdrs[name]
        return self._clone_with_headers(hdrs)

    def to_httpx(self) -> httpx.Response:
        """Return the underlying ``httpx.Response``."""
        return self._raw

    def __repr__(self) -> str:
        uri = redact_url(self.effective_uri())
        return f"HttpResponse(status={self.status()}, url={uri!r})"


__all__ = ["HttpResponse"]
