"""
ContextVar-isolated test double (``HttpFake``, ``FakeSequence``) for outbound HTTP requests.
"""

from __future__ import annotations

import inspect
import json
import types
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar, Token
from fnmatch import fnmatchcase
from typing import Any, Literal, Self, overload
from urllib.parse import urlsplit, urlunsplit

import httpx

from swiftpy.http.client.exceptions import ConnectionException
from swiftpy.http.client.manager import UNSET_TRUNCATION, UnsetTruncation
from swiftpy.http.client.request import HttpRequest, redact_url
from swiftpy.http.client.response import HttpResponse
from swiftpy.http.response import ResponseHeaders


def _callable_accepts_two_args(callback: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(callback)
    except (ValueError, TypeError):
        return False
    pos_count = 0
    for param in sig.parameters.values():
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            pos_count += 1
        elif param.kind is inspect.Parameter.VAR_POSITIONAL:
            return True
    return pos_count >= 2


def build_fake_response(
    body: Any = "",
    status: int = 200,
    headers: Mapping[str, str] | ResponseHeaders | None = None,
    *,
    request: HttpRequest | None = None,
    truncate_exceptions_at: int | None | Literal[UnsetTruncation.UNSET] = UNSET_TRUNCATION,
) -> HttpResponse:
    """
    Construct an ``HttpResponse`` test response without performing network I/O.

    ``dict`` and ``list`` bodies are serialized as JSON and automatically receive
    ``Content-Type: application/json`` unless overridden in ``headers``.
    """
    if isinstance(body, HttpResponse):
        effective_trunc = (
            body._truncate_exceptions_at
            if truncate_exceptions_at is UNSET_TRUNCATION
            else truncate_exceptions_at
        )
        if request is None and truncate_exceptions_at is UNSET_TRUNCATION:
            return body
        raw = body.to_httpx()
        merged_hdrs = body.headers()
        httpx_req = request.to_httpx() if request is not None else None
        rebuilt = httpx.Response(
            status_code=raw.status_code,
            headers=merged_hdrs.raw_items(),
            content=raw.content,
            request=httpx_req,
        )
        return HttpResponse(
            rebuilt,
            request=request if request is not None else body.request(),
            truncate_exceptions_at=effective_trunc,
            headers_override=merged_hdrs,
        )

    if isinstance(status, bool) or not isinstance(status, int) or not (100 <= status <= 599):
        raise ValueError(
            f"Http.response() status must be an int between 100 and 599, got {status!r}"
        )

    hdrs = ResponseHeaders(headers)
    if body is None:
        content_bytes = b""
    elif isinstance(body, (dict, list)):
        content_bytes = json.dumps(body).encode("utf-8")
        if "content-type" not in hdrs:
            hdrs["Content-Type"] = "application/json"
    elif isinstance(body, str):
        content_bytes = body.encode("utf-8")
    elif isinstance(body, (bytes, bytearray)):
        content_bytes = bytes(body)
    else:
        raise TypeError(
            f"Unsupported fake response body type: {type(body).__name__}"
        )

    httpx_req = request.to_httpx() if request is not None else None
    raw_resp = httpx.Response(
        status_code=status,
        headers=hdrs.raw_items(),
        content=content_bytes,
        request=httpx_req,
    )
    return HttpResponse(
        raw_resp,
        request=request,
        truncate_exceptions_at=truncate_exceptions_at,
        headers_override=hdrs,
    )


def _normalize_pattern_authority(pattern: str) -> str:
    """Lowercase scheme and host authority portion of a stub pattern without altering path case."""
    if "://" in pattern:
        scheme, rest = pattern.split("://", 1)
        if "/" in rest:
            host, tail = rest.split("/", 1)
            return f"{scheme.lower()}://{host.lower()}/{tail}"
        if "?" in rest:
            host, tail = rest.split("?", 1)
            return f"{scheme.lower()}://{host.lower()}?{tail}"
        return f"{scheme.lower()}://{rest.lower()}"
    if "/" in pattern:
        host, tail = pattern.split("/", 1)
        return f"{host.lower()}/{tail}"
    if "?" in pattern:
        host, tail = pattern.split("?", 1)
        return f"{host.lower()}?{tail}"
    return pattern.lower()


def _match_url_pattern(pattern: str, url: str, url_no_query: str) -> bool:
    if pattern == "*":
        return True
    norm_pattern = _normalize_pattern_authority(pattern)
    if norm_pattern == url:
        return True
    if "://" not in norm_pattern:
        parts = urlsplit(url)
        host_and_rest = f"{parts.netloc}{parts.path}"
        if parts.query:
            host_and_rest = f"{host_and_rest}?{parts.query}"
        host_no_query = f"{parts.netloc}{parts.path}"
        return fnmatchcase(host_and_rest, norm_pattern) or (
            "?" not in norm_pattern and fnmatchcase(host_no_query, norm_pattern)
        )
    return fnmatchcase(url, norm_pattern) or (
        "?" not in norm_pattern and fnmatchcase(url_no_query, norm_pattern)
    )


type FakeResponsePayload = Mapping[str, Any] | list[Any] | str | bytes | bytearray | None
type FakeSequenceItem = (
    HttpResponse
    | Exception
    | Callable[[HttpRequest], Any]
    | FakeResponsePayload
)
type FakeStubValue = (
    HttpResponse
    | FakeSequence
    | Exception
    | Callable[[HttpRequest], Any]
    | FakeResponsePayload
)


class FakeSequence:
    """Ordered sequence of fake HTTP responses/errors for multi-call or retry tests."""

    def __init__(self) -> None:
        self._items: deque[FakeSequenceItem] = deque()
        self._empty_fallback: FakeSequenceItem | None = None

    def push(
        self,
        body: Any = "",
        status: int = 200,
        headers: Mapping[str, str] | ResponseHeaders | None = None,
    ) -> Self:
        """Append a response to the sequence."""
        self._items.append(build_fake_response(body, status=status, headers=headers))
        return self

    def push_status(
        self,
        status: int,
        headers: Mapping[str, str] | ResponseHeaders | None = None,
    ) -> Self:
        """Append an empty-body response with the given status code."""
        self._items.append(build_fake_response("", status=status, headers=headers))
        return self

    def push_connection_error(
        self,
        message: str = "Simulated connection failure",
    ) -> Self:
        """Append a ``ConnectionException`` to be raised when reached."""
        self._items.append(ConnectionException(message))
        return self

    def when_empty(
        self,
        response: FakeSequenceItem,
    ) -> Self:
        """Configure a fallback response/exception once queued items are exhausted."""
        self._empty_fallback = response
        return self

    def _next_entry(self) -> FakeSequenceItem:
        if self._items:
            return self._items.popleft()
        if self._empty_fallback is not None:
            return self._empty_fallback
        raise RuntimeError("FakeSequence has no remaining responses queued.")


class HttpFake:
    """
    Task-local ``ContextVar`` test double intercepting outbound ``Http`` requests.

    Supports pattern-matched stubs, dynamic callable handlers, ``FakeSequence``,
    stray-request blocking, and sync/async context management.
    """

    _active_var: ContextVar[HttpFake | None] = ContextVar(
        "swiftpy_http_fake", default=None
    )

    def __init__(
        self,
        stubs: (
            Mapping[str, FakeStubValue]
            | Callable[[HttpRequest], Any]
            | FakeSequence
            | HttpResponse
            | None
        ) = None,
    ) -> None:
        self._patterns: list[tuple[str, FakeStubValue]] = []
        self._default_handler: FakeStubValue | None = None
        self._prevent_stray: bool = False
        self.recorded: list[tuple[HttpRequest, HttpResponse | Exception]] = []
        self._token: Token[HttpFake | None] | None = None

        if stubs is None:
            self._default_handler = build_fake_response("", status=200)
        elif isinstance(stubs, Mapping):
            for pattern, target in stubs.items():
                if not isinstance(pattern, str) or not pattern:
                    raise ValueError(
                        "Http.fake() stub pattern keys must be non-empty strings."
                    )
                self._patterns.append((pattern, target))
        elif isinstance(stubs, (FakeSequence, HttpResponse)) or callable(stubs):
            self._default_handler = stubs
        else:
            raise TypeError(
                f"Http.fake() stubs must be a Mapping, callable, FakeSequence, HttpResponse, or None, got {type(stubs).__name__}"
            )

    def activate(self) -> Self:
        """Bind this ``HttpFake`` instance into the current task context."""
        self._token = self._active_var.set(self)
        return self

    def restore(self) -> None:
        """Restore the previous fake state in the current task context."""
        if self._token is not None:
            self._active_var.reset(self._token)
            self._token = None
        else:
            self._active_var.set(None)

    @classmethod
    def get_active(cls) -> HttpFake | None:
        """Return the active ``HttpFake`` in the current task context, or ``None``."""
        return cls._active_var.get()

    @classmethod
    def clear(cls) -> None:
        """Clear any active ``HttpFake`` in the current task context."""
        cls._active_var.set(None)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        self.restore()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        self.restore()

    def prevent_stray_requests(self, prevent: bool = True) -> Self:
        """Raise ``RuntimeError`` when an outgoing request matches no registered stub."""
        if not isinstance(prevent, bool):
            raise TypeError(
                f"prevent_stray_requests() expects bool, got {type(prevent).__name__}"
            )
        self._prevent_stray = prevent
        return self

    def reset(self) -> None:
        """Clear all recorded request/response pairs."""
        self.recorded.clear()

    def _resolve_stub(self, url: str) -> FakeStubValue | None:
        parts = urlsplit(url)
        url_no_query = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))

        # Exact URL matches take precedence over wildcard patterns.
        for pattern, target in self._patterns:
            if _normalize_pattern_authority(pattern) == url:
                return target
        for pattern, target in self._patterns:
            if _match_url_pattern(pattern, url, url_no_query):
                return target
        if self._default_handler is not None:
            return self._default_handler
        return None

    async def handle(
        self,
        request: HttpRequest,
        *,
        truncate_exceptions_at: int | None | Literal[UnsetTruncation.UNSET] = UNSET_TRUNCATION,
    ) -> HttpResponse:
        """Resolve and record a faked response (or exception) for ``request``."""
        url = request.url()
        stub = self._resolve_stub(url)
        if stub is None:
            if self._prevent_stray:
                raise RuntimeError(
                    f"Stray HTTP request prevented for unstubbed URL: {redact_url(url)}"
                )
            response = build_fake_response(
                "",
                status=200,
                request=request,
                truncate_exceptions_at=truncate_exceptions_at,
            )
            self.recorded.append((request, response))
            return response

        target: Any = stub
        if isinstance(target, FakeSequence):
            target = target._next_entry()

        if callable(target) and not isinstance(target, HttpResponse):
            result = target(request)
            if isinstance(result, Awaitable):
                target = await result
            else:
                target = result
            if isinstance(target, FakeSequence):
                target = target._next_entry()
                if callable(target) and not isinstance(target, HttpResponse):
                    inner_res = target(request)
                    target = await inner_res if isinstance(inner_res, Awaitable) else inner_res

        if isinstance(target, Exception):
            if isinstance(target, ConnectionException) and target.request is None:
                target = ConnectionException(str(target), request=request)
            self.recorded.append((request, target))
            raise target

        if isinstance(target, HttpResponse):
            response = build_fake_response(
                target,
                request=request,
                truncate_exceptions_at=truncate_exceptions_at,
            )
        elif isinstance(target, Mapping):
            response = build_fake_response(
                dict(target),
                status=200,
                request=request,
                truncate_exceptions_at=truncate_exceptions_at,
            )
        elif isinstance(target, (list, str, bytes, bytearray)) or target is None:
            response = build_fake_response(
                target,
                status=200,
                request=request,
                truncate_exceptions_at=truncate_exceptions_at,
            )
        else:
            raise TypeError(
                f"Http.fake() handler returned unsupported response type: {type(target).__name__}"
            )

        self.recorded.append((request, response))
        return response

    @overload
    def assert_sent(
        self,
        predicate: Callable[[HttpRequest], bool] | None = None,
    ) -> None: ...

    @overload
    def assert_sent(
        self,
        predicate: Callable[[HttpRequest, HttpResponse | Exception], bool],
    ) -> None: ...

    def assert_sent(
        self,
        predicate: Callable[..., bool] | None = None,
    ) -> None:
        """Assert at least one recorded request satisfies ``predicate``."""
        if predicate is None:
            assert self.recorded, "Expected at least one HTTP request, but none were sent."
            return
        if not callable(predicate):
            raise TypeError(
                f"assert_sent() predicate must be callable or None, got {type(predicate).__name__}"
            )
        two_args = _callable_accepts_two_args(predicate)
        matched = any(
            predicate(req, res) if two_args else predicate(req)
            for req, res in self.recorded
        )
        assert matched, "Expected matching HTTP request was not sent."

    @overload
    def assert_not_sent(
        self,
        predicate: Callable[[HttpRequest], bool],
    ) -> None: ...

    @overload
    def assert_not_sent(
        self,
        predicate: Callable[[HttpRequest, HttpResponse | Exception], bool],
    ) -> None: ...

    def assert_not_sent(
        self,
        predicate: Callable[..., bool],
    ) -> None:
        """Assert that no recorded request satisfies ``predicate``."""
        if not callable(predicate):
            raise TypeError(
                f"assert_not_sent() predicate must be callable, got {type(predicate).__name__}"
            )
        two_args = _callable_accepts_two_args(predicate)
        for req, res in self.recorded:
            if two_args:
                if predicate(req, res):
                    raise AssertionError(
                        f"Unexpected HTTP request was sent to {redact_url(req.url())!r}."
                    )
            elif predicate(req):
                raise AssertionError(
                    f"Unexpected HTTP request was sent to {redact_url(req.url())!r}."
                )

    def assert_nothing_sent(self) -> None:
        """Assert that zero outbound requests were recorded."""
        assert not self.recorded, (
            f"Expected zero HTTP requests, but {len(self.recorded)} were sent."
        )

    def assert_sent_count(self, count: int) -> None:
        """Assert that exactly ``count`` outbound requests were recorded."""
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(
                f"assert_sent_count() expects a non-negative int, got {count!r}"
            )
        actual = len(self.recorded)
        assert actual == count, (
            f"Expected {count} HTTP request(s), but {actual} were sent."
        )


__all__ = [
    "FakeResponsePayload",
    "FakeSequence",
    "FakeSequenceItem",
    "FakeStubValue",
    "HttpFake",
    "build_fake_response",
]
