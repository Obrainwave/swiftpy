"""
Class-level ``Http`` facade for SwiftPY's asynchronous outbound HTTP client.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import IO, TYPE_CHECKING, Any, overload

from swiftpy.http.client.batch import HttpBatch
from swiftpy.http.client.exceptions import HttpClientException
from swiftpy.http.client.fake import (
    FakeSequence,
    FakeStubValue,
    HttpFake,
    build_fake_response,
)
from swiftpy.http.client.manager import HttpClientManager
from swiftpy.http.client.pending_request import (
    AroundMiddleware,
    PendingRequest,
    ReadableStream,
    RequestDataPayload,
    RequestMiddleware,
    ResponseMiddleware,
    RetrySleepCallback,
    RetryWhenCallback,
)
from swiftpy.http.client.pool import HttpPool, PooledRequest, execute_pool
from swiftpy.http.client.request import HttpRequest
from swiftpy.http.client.response import HttpResponse
from swiftpy.http.response import ResponseHeaders


class _HttpFacadeMeta(type):
    """Metaclass enabling registered ``Http.macro(...)`` calls like ``Http.github()``."""

    if not TYPE_CHECKING:

        def __getattr__(cls, name: str) -> Callable[..., Any]:
            macro = HttpClientManager.get_instance().get_macro(name)
            if macro is not None:
                return macro
            raise AttributeError(
                f"type object {cls.__name__!r} has no attribute {name!r}"
            )


class Http(metaclass=_HttpFacadeMeta):
    """
    Static-style asynchronous facade for SwiftPY's outbound HTTP client.

    Backed by the container-scoped ``HttpClientManager`` singleton (connection pool,
    global middleware, global options, macros, and exception truncation settings).
    """

    @classmethod
    def _manager(cls) -> HttpClientManager:
        return HttpClientManager.get_instance()

    @classmethod
    def _pending(cls) -> PendingRequest:
        return PendingRequest(manager=cls._manager())

    @classmethod
    async def aclose(cls) -> None:
        """Close the active ``HttpClientManager`` connection pool(s)."""
        await cls._manager().aclose()

    @classmethod
    def reset_globals(cls) -> None:
        """Clear global middleware, options, macros, and reset exception truncation."""
        cls._manager().reset()

    @classmethod
    async def head(
        cls,
        url: str,
        query: Mapping[str, Any] | str | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP HEAD request."""
        return await cls._pending().head(url, query=query)

    @classmethod
    async def get(
        cls,
        url: str,
        query: Mapping[str, Any] | str | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP GET request."""
        return await cls._pending().get(url, query=query)

    @classmethod
    async def post(
        cls,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP POST request (defaults to JSON body)."""
        return await cls._pending().post(url, data=data)

    @classmethod
    async def put(
        cls,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP PUT request (defaults to JSON body)."""
        return await cls._pending().put(url, data=data)

    @classmethod
    async def patch(
        cls,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP PATCH request (defaults to JSON body)."""
        return await cls._pending().patch(url, data=data)

    @classmethod
    async def delete(
        cls,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP DELETE request."""
        return await cls._pending().delete(url, data=data)

    @classmethod
    async def send(
        cls,
        method: str,
        url: str,
        options: Mapping[str, Any] | None = None,
    ) -> HttpResponse:
        """Issue an asynchronous HTTP request with an explicit method and options."""
        return await cls._pending().send(method, url, options=options)

    @classmethod
    def base_url(cls, url: str) -> PendingRequest:
        """Create a ``PendingRequest`` anchored to ``url``."""
        return cls._pending().base_url(url)

    @classmethod
    def with_url_parameters(cls, parameters: Mapping[str, Any]) -> PendingRequest:
        """Create a ``PendingRequest`` with RFC 6570 URI template parameters."""
        return cls._pending().with_url_parameters(parameters)

    @classmethod
    def with_query_parameters(cls, parameters: Mapping[str, Any]) -> PendingRequest:
        """Create a ``PendingRequest`` with query parameters."""
        return cls._pending().with_query_parameters(parameters)

    @classmethod
    def as_json(cls) -> PendingRequest:
        """Create a ``PendingRequest`` configured to encode bodies as JSON."""
        return cls._pending().as_json()

    @classmethod
    def as_form(cls) -> PendingRequest:
        """Create a ``PendingRequest`` configured to encode bodies as form-urlencoded."""
        return cls._pending().as_form()

    @classmethod
    def as_multipart(cls) -> PendingRequest:
        """Create a ``PendingRequest`` configured to encode bodies as multipart/form-data."""
        return cls._pending().as_multipart()

    @classmethod
    def content_type(cls, content_type: str) -> PendingRequest:
        """Create a ``PendingRequest`` with an explicit ``Content-Type`` header."""
        return cls._pending().content_type(content_type)

    @classmethod
    def with_body(
        cls,
        content: bytes | bytearray | str | IO[Any] | ReadableStream,
        content_type: str = "application/json",
    ) -> PendingRequest:
        """Create a ``PendingRequest`` with a raw request body and content type."""
        return cls._pending().with_body(content, content_type=content_type)

    @classmethod
    def attach(
        cls,
        name: str,
        contents: bytes | bytearray | str | IO[Any] | ReadableStream,
        filename: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> PendingRequest:
        """Create a ``PendingRequest`` with an attached multipart file or stream."""
        return cls._pending().attach(
            name,
            contents,
            filename=filename,
            headers=headers,
        )

    @classmethod
    def with_headers(cls, headers: Mapping[str, str]) -> PendingRequest:
        """Create a ``PendingRequest`` with merged headers."""
        return cls._pending().with_headers(headers)

    @classmethod
    def with_header(cls, name: str, value: str) -> PendingRequest:
        """Create a ``PendingRequest`` with a single header."""
        return cls._pending().with_header(name, value)

    @classmethod
    def replace_headers(cls, headers: Mapping[str, str]) -> PendingRequest:
        """Create a ``PendingRequest`` replacing configured headers with ``headers``."""
        return cls._pending().replace_headers(headers)

    @classmethod
    def accept(cls, content_type: str) -> PendingRequest:
        """Create a ``PendingRequest`` specifying the expected ``Accept`` header."""
        return cls._pending().accept(content_type)

    @classmethod
    def accept_json(cls) -> PendingRequest:
        """Create a ``PendingRequest`` specifying ``Accept: application/json``."""
        return cls._pending().accept_json()

    @classmethod
    def with_basic_auth(cls, username: str, password: str) -> PendingRequest:
        """Create a ``PendingRequest`` with HTTP Basic authentication."""
        return cls._pending().with_basic_auth(username, password)

    @classmethod
    def with_digest_auth(cls, username: str, password: str) -> PendingRequest:
        """Create a ``PendingRequest`` with HTTP Digest authentication."""
        return cls._pending().with_digest_auth(username, password)

    @classmethod
    def with_token(cls, token: str, token_type: str = "Bearer") -> PendingRequest:
        """Create a ``PendingRequest`` with a bearer (or custom) authorization token."""
        return cls._pending().with_token(token, token_type=token_type)

    @classmethod
    def timeout(cls, seconds: float | None) -> PendingRequest:
        """Create a ``PendingRequest`` with a total request timeout in seconds (or ``None``)."""
        return cls._pending().timeout(seconds)

    @classmethod
    def connect_timeout(cls, seconds: float | None) -> PendingRequest:
        """Create a ``PendingRequest`` with a connection timeout in seconds (or ``None``)."""
        return cls._pending().connect_timeout(seconds)

    @classmethod
    def retry(
        cls,
        times: int | Sequence[float],
        sleep_milliseconds: float | RetrySleepCallback = 0,
        when: RetryWhenCallback | None = None,
        *,
        throw: bool = True,
    ) -> PendingRequest:
        """Create a ``PendingRequest`` configured for automatic retries."""
        return cls._pending().retry(
            times,
            sleep_milliseconds=sleep_milliseconds,
            when=when,
            throw=throw,
        )

    @classmethod
    def truncate_exceptions_at(cls, length: int) -> PendingRequest:
        """Create a ``PendingRequest`` overriding ``RequestException`` truncation length."""
        return cls._pending().truncate_exceptions_at(length)

    @classmethod
    def dont_truncate_exceptions(cls) -> PendingRequest:
        """Create a ``PendingRequest`` disabling ``RequestException`` truncation."""
        return cls._pending().dont_truncate_exceptions()

    @classmethod
    def with_options(cls, options: Mapping[str, Any]) -> PendingRequest:
        """Create a ``PendingRequest`` with validated per-request options."""
        return cls._pending().with_options(options)

    @classmethod
    def with_request_middleware(
        cls, middleware: RequestMiddleware
    ) -> PendingRequest:
        """Create a ``PendingRequest`` with a request middleware."""
        return cls._pending().with_request_middleware(middleware)

    @classmethod
    def with_response_middleware(
        cls, middleware: ResponseMiddleware
    ) -> PendingRequest:
        """Create a ``PendingRequest`` with a response middleware."""
        return cls._pending().with_response_middleware(middleware)

    @overload
    @classmethod
    def with_middleware(cls, middleware: RequestMiddleware) -> PendingRequest: ...

    @overload
    @classmethod
    def with_middleware(cls, middleware: AroundMiddleware) -> PendingRequest: ...

    @classmethod
    def with_middleware(cls, middleware: Callable[..., Any]) -> PendingRequest:
        """Create a ``PendingRequest`` with a request or around middleware."""
        return cls._pending().with_middleware(middleware)

    @classmethod
    def dump(cls) -> PendingRequest:
        """Create a ``PendingRequest`` that dumps a redacted snapshot before sending."""
        return cls._pending().dump()

    @classmethod
    def dd(cls) -> PendingRequest:
        """Create a ``PendingRequest`` that dumps a redacted snapshot and halts."""
        return cls._pending().dd()

    @classmethod
    def global_request_middleware(cls, middleware: RequestMiddleware) -> None:
        """Register middleware applied to every outgoing request in this application."""
        cls._manager().add_global_request_middleware(middleware)

    @classmethod
    def global_response_middleware(cls, middleware: ResponseMiddleware) -> None:
        """Register middleware applied to every incoming response in this application."""
        cls._manager().add_global_response_middleware(middleware)

    @classmethod
    def global_options(cls, options: Mapping[str, Any]) -> None:
        """Merge default validated HTTP client options for all outgoing requests."""
        cls._manager().set_global_options(options)

    @classmethod
    async def pool(
        cls,
        callback: Callable[[HttpPool], Sequence[PooledRequest] | None],
        *,
        concurrency: int | None = None,
    ) -> dict[int | str, HttpResponse | HttpClientException]:
        """Dispatch multiple outbound HTTP requests concurrently via an ``HttpPool``."""
        return await execute_pool(
            callback,
            manager=cls._manager(),
            concurrency=concurrency,
        )

    @classmethod
    def batch(
        cls,
        callback: Callable[[HttpBatch], Sequence[PooledRequest] | None],
    ) -> HttpBatch:
        """Create a concurrent ``HttpBatch`` with lifecycle hooks and ``defer()`` support."""
        return HttpBatch(callback, manager=cls._manager())

    @classmethod
    def macro(cls, name: str, callback: Callable[..., Any]) -> None:
        """Register a named reusable HTTP client macro (e.g. ``Http.github()``)."""
        cls._manager().register_macro(name, callback)

    @classmethod
    def has_macro(cls, name: str) -> bool:
        """Return True if a macro named ``name`` is registered on the active manager."""
        return cls._manager().has_macro(name)

    @classmethod
    def flush_macros(cls) -> None:
        """Clear all registered macros on the active manager."""
        cls._manager().flush_macros()

    @classmethod
    def call_macro(cls, name: str, *args: Any, **kwargs: Any) -> Any:
        """Invoke a registered macro explicitly by name."""
        macro = cls._manager().get_macro(name)
        if macro is None:
            raise AttributeError(f"Http macro {name!r} is not registered.")
        return macro(*args, **kwargs)

    @classmethod
    def fake(
        cls,
        stubs: (
            Mapping[str, FakeStubValue]
            | Callable[[HttpRequest], Any]
            | FakeSequence
            | HttpResponse
            | None
        ) = None,
    ) -> HttpFake:
        """Activate a task-local ``HttpFake`` test double in the current context."""
        return HttpFake(stubs).activate()

    @classmethod
    def restore(cls) -> None:
        """Restore real HTTP requests in the current context."""
        HttpFake.clear()

    @classmethod
    def is_faked(cls) -> bool:
        """Return True if ``Http.fake()`` is currently active in this task context."""
        return HttpFake.get_active() is not None

    @classmethod
    def response(
        cls,
        body: Any = "",
        status: int = 200,
        headers: Mapping[str, str] | ResponseHeaders | None = None,
    ) -> HttpResponse:
        """Build an ``HttpResponse`` instance for ``Http.fake()`` stubs."""
        return build_fake_response(body, status=status, headers=headers)

    @classmethod
    def sequence(cls) -> FakeSequence:
        """Create an ordered ``FakeSequence`` for sequential/retry stubbing."""
        return FakeSequence()


__all__ = ["Http"]
