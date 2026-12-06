"""
Concurrent outbound HTTP request pool (``HttpPool``, ``PoolPendingRequest``, ``PooledRequest``).
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import IO, Any, Final, Protocol, overload

from swiftpy.http.client.exceptions import HttpClientException
from swiftpy.http.client.manager import HttpClientManager
from swiftpy.http.client.pending_request import (
    AroundMiddleware,
    BaseRequestBuilder,
    PendingRequest,
    ReadableStream,
    RequestDataPayload,
    RequestMiddleware,
    ResponseMiddleware,
    RetrySleepCallback,
    RetryWhenCallback,
    apply_send_options,
    validate_http_method,
)
from swiftpy.http.client.response import HttpResponse

_MAX_POOL_REQUESTS: Final[int] = 10_000


class _PoolRegistrar(Protocol):
    def _ensure_mutable(self) -> None: ...
    def _next_key(self, explicit_key: str | None) -> int | str: ...
    def _register_entry(self, entry: PooledRequest) -> PooledRequest: ...
    @property
    def _client_manager(self) -> HttpClientManager: ...


class PooledRequest:
    """Immutable descriptor representing a queued request inside an ``HttpPool`` or ``HttpBatch``."""

    __slots__ = ("data", "key", "method", "owner", "pending", "query", "url")

    def __init__(
        self,
        *,
        owner: _PoolRegistrar,
        key: int | str,
        pending: PendingRequest,
        method: str,
        url: str,
        query: Mapping[str, Any] | str | None = None,
        data: Any = None,
    ) -> None:
        self.owner = owner
        self.key = key
        self.pending = pending
        self.method = method
        self.url = url
        self.query = query
        self.data = data

    async def execute(self) -> HttpResponse:
        """Execute this descriptor's underlying ``PendingRequest`` asynchronously."""
        return await self.pending._execute(
            self.method,
            self.url,
            query=self.query,
            data=self.data,
        )


class PoolPendingRequest(BaseRequestBuilder):
    """
    Fluent request builder scoped to an ``HttpPool`` or ``HttpBatch``.

    Terminal HTTP verb methods synchronously register a ``PooledRequest`` descriptor
    rather than returning unawaited coroutines.
    """

    def __init__(
        self,
        *,
        owner: _PoolRegistrar,
        key: str | None = None,
        manager: HttpClientManager | None = None,
    ) -> None:
        super().__init__(manager=manager or owner._client_manager)
        self._owner: _PoolRegistrar = owner
        self._explicit_key: str | None = key

    def _to_pending_request(self) -> PendingRequest:
        req = PendingRequest(manager=self._manager)
        self._copy_config_to(req)
        return req

    def _register(
        self,
        method: str,
        url: str,
        *,
        query: Mapping[str, Any] | str | None = None,
        data: Any = None,
        pending_override: PendingRequest | None = None,
    ) -> PooledRequest:
        self._owner._ensure_mutable()
        assigned_key = self._owner._next_key(self._explicit_key)
        entry = PooledRequest(
            owner=self._owner,
            key=assigned_key,
            pending=pending_override or self._to_pending_request(),
            method=method,
            url=url,
            query=query,
            data=data,
        )
        return self._owner._register_entry(entry)

    def head(
        self,
        url: str,
        query: Mapping[str, Any] | str | None = None,
    ) -> PooledRequest:
        """Register an HTTP HEAD request in the pool/batch."""
        return self._register("HEAD", url, query=query)

    def get(
        self,
        url: str,
        query: Mapping[str, Any] | str | None = None,
    ) -> PooledRequest:
        """Register an HTTP GET request in the pool/batch."""
        return self._register("GET", url, query=query)

    def post(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> PooledRequest:
        """Register an HTTP POST request in the pool/batch."""
        return self._register("POST", url, data=data)

    def put(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> PooledRequest:
        """Register an HTTP PUT request in the pool/batch."""
        return self._register("PUT", url, data=data)

    def patch(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> PooledRequest:
        """Register an HTTP PATCH request in the pool/batch."""
        return self._register("PATCH", url, data=data)

    def delete(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> PooledRequest:
        """Register an HTTP DELETE request in the pool/batch."""
        return self._register("DELETE", url, data=data)

    def send(
        self,
        method: str,
        url: str,
        options: Mapping[str, Any] | None = None,
    ) -> PooledRequest:
        """Register a custom-verb HTTP request in the pool/batch."""
        normalized_method = validate_http_method(method)
        pending = self._to_pending_request()
        if options is None:
            return self._register(normalized_method, url, pending_override=pending)
        if not isinstance(options, Mapping):
            raise TypeError(
                f"send() options must be a Mapping or None, got {type(options).__name__}"
            )
        call_query, call_data = apply_send_options(pending, options)
        return self._register(
            normalized_method,
            url,
            query=call_query,
            data=call_data,
            pending_override=pending,
        )


class _PoolBuilderMixin:
    """Shared request-registration and fluent forwarding surface for ``HttpPool`` and ``HttpBatch``."""

    def __init__(self, *, manager: HttpClientManager | None = None) -> None:
        self._manager: HttpClientManager = (
            manager if manager is not None else HttpClientManager.get_instance()
        )
        self._entries: list[PooledRequest] = []
        self._seen_keys: set[int | str] = set()
        self._next_idx: int = 0

    @property
    def _client_manager(self) -> HttpClientManager:
        return self._manager

    def _ensure_mutable(self) -> None:
        return

    def _next_key(self, explicit_key: str | None) -> int | str:
        if explicit_key is not None:
            if explicit_key in self._seen_keys:
                raise ValueError(f"Duplicate pool/batch request key: {explicit_key!r}")
            return explicit_key
        while self._next_idx in self._seen_keys:
            self._next_idx += 1
        key = self._next_idx
        self._next_idx += 1
        return key

    def _register_entry(self, entry: PooledRequest) -> PooledRequest:
        self._ensure_mutable()
        if entry.key in self._seen_keys:
            raise ValueError(f"Duplicate pool/batch request key: {entry.key!r}")
        if len(self._entries) >= _MAX_POOL_REQUESTS:
            raise RuntimeError(
                f"Exceeded maximum of {_MAX_POOL_REQUESTS} pooled/batched HTTP requests."
            )
        self._seen_keys.add(entry.key)
        self._entries.append(entry)
        return entry

    def _builder(self, key: str | None = None) -> PoolPendingRequest:
        self._ensure_mutable()
        return PoolPendingRequest(owner=self, key=key, manager=self._manager)

    def as_(self, key: str) -> PoolPendingRequest:
        """Assign a string name to the next request in the pool/batch."""
        if not isinstance(key, str) or not key.strip():
            raise ValueError("as_() key must be a non-empty string.")
        return self._builder(key=key)

    def base_url(self, url: str) -> PoolPendingRequest:
        return self._builder().base_url(url)

    def with_url_parameters(self, parameters: Mapping[str, Any]) -> PoolPendingRequest:
        return self._builder().with_url_parameters(parameters)

    def with_query_parameters(self, parameters: Mapping[str, Any]) -> PoolPendingRequest:
        return self._builder().with_query_parameters(parameters)

    def as_json(self) -> PoolPendingRequest:
        return self._builder().as_json()

    def as_form(self) -> PoolPendingRequest:
        return self._builder().as_form()

    def as_multipart(self) -> PoolPendingRequest:
        return self._builder().as_multipart()

    def content_type(self, content_type: str) -> PoolPendingRequest:
        return self._builder().content_type(content_type)

    def with_body(
        self,
        content: bytes | bytearray | str | IO[Any] | ReadableStream,
        content_type: str = "application/json",
    ) -> PoolPendingRequest:
        return self._builder().with_body(content, content_type)

    def attach(
        self,
        name: str,
        contents: bytes | bytearray | str | IO[Any] | ReadableStream,
        filename: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> PoolPendingRequest:
        return self._builder().attach(name, contents, filename, headers)

    def with_headers(self, headers: Mapping[str, str]) -> PoolPendingRequest:
        return self._builder().with_headers(headers)

    def with_header(self, name: str, value: str) -> PoolPendingRequest:
        return self._builder().with_header(name, value)

    def replace_headers(self, headers: Mapping[str, str]) -> PoolPendingRequest:
        return self._builder().replace_headers(headers)

    def accept(self, content_type: str) -> PoolPendingRequest:
        return self._builder().accept(content_type)

    def accept_json(self) -> PoolPendingRequest:
        return self._builder().accept_json()

    def with_basic_auth(self, username: str, password: str) -> PoolPendingRequest:
        return self._builder().with_basic_auth(username, password)

    def with_digest_auth(self, username: str, password: str) -> PoolPendingRequest:
        return self._builder().with_digest_auth(username, password)

    def with_token(self, token: str, token_type: str = "Bearer") -> PoolPendingRequest:
        return self._builder().with_token(token, token_type)

    def timeout(self, seconds: float | None) -> PoolPendingRequest:
        return self._builder().timeout(seconds)

    def connect_timeout(self, seconds: float | None) -> PoolPendingRequest:
        return self._builder().connect_timeout(seconds)

    def retry(
        self,
        times: int | Sequence[float],
        sleep_milliseconds: float | RetrySleepCallback = 0,
        when: RetryWhenCallback | None = None,
        *,
        throw: bool = True,
    ) -> PoolPendingRequest:
        return self._builder().retry(times, sleep_milliseconds, when, throw=throw)

    def truncate_exceptions_at(self, length: int) -> PoolPendingRequest:
        return self._builder().truncate_exceptions_at(length)

    def dont_truncate_exceptions(self) -> PoolPendingRequest:
        return self._builder().dont_truncate_exceptions()

    def with_options(self, options: Mapping[str, Any]) -> PoolPendingRequest:
        return self._builder().with_options(options)

    def with_request_middleware(
        self, middleware: RequestMiddleware
    ) -> PoolPendingRequest:
        return self._builder().with_request_middleware(middleware)

    def with_response_middleware(
        self, middleware: ResponseMiddleware
    ) -> PoolPendingRequest:
        return self._builder().with_response_middleware(middleware)

    @overload
    def with_middleware(self, middleware: RequestMiddleware) -> PoolPendingRequest: ...

    @overload
    def with_middleware(self, middleware: AroundMiddleware) -> PoolPendingRequest: ...

    def with_middleware(self, middleware: Callable[..., Any]) -> PoolPendingRequest:
        return self._builder().with_middleware(middleware)

    def dump(self) -> PoolPendingRequest:
        return self._builder().dump()

    def dd(self) -> PoolPendingRequest:
        return self._builder().dd()

    def head(
        self,
        url: str,
        query: Mapping[str, Any] | str | None = None,
    ) -> PooledRequest:
        return self._builder().head(url, query=query)

    def get(
        self,
        url: str,
        query: Mapping[str, Any] | str | None = None,
    ) -> PooledRequest:
        return self._builder().get(url, query=query)

    def post(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> PooledRequest:
        return self._builder().post(url, data=data)

    def put(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> PooledRequest:
        return self._builder().put(url, data=data)

    def patch(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> PooledRequest:
        return self._builder().patch(url, data=data)

    def delete(
        self,
        url: str,
        data: RequestDataPayload | None = None,
    ) -> PooledRequest:
        return self._builder().delete(url, data=data)

    def request(
        self,
        method: str,
        url: str,
        options: Mapping[str, Any] | None = None,
    ) -> PooledRequest:
        """Register an explicit-method HTTP request in the pool/batch."""
        return self._builder().send(method, url, options=options)


class HttpPool(_PoolBuilderMixin):
    """Builder passed into ``Http.pool(callback)`` for concurrent outbound requests."""

    def send(
        self,
        method: str,
        url: str,
        options: Mapping[str, Any] | None = None,
    ) -> PooledRequest:
        """Register an explicit-method HTTP request in this pool."""
        return self._builder().send(method, url, options=options)


def validate_concurrency(concurrency: object, *, label: str) -> int | None:
    if concurrency is None:
        return None
    if isinstance(concurrency, bool) or not isinstance(concurrency, int):
        raise TypeError(
            f"{label} concurrency must be an int >= 1 or None, got {type(concurrency).__name__}"
        )
    if concurrency < 1:
        raise ValueError(
            f"{label} concurrency must be an int >= 1 or None, got {concurrency!r}"
        )
    return concurrency


def collect_pool_entries(
    owner: _PoolBuilderMixin,
    callback: Callable[[Any], Sequence[PooledRequest] | None],
    *,
    label: str,
) -> list[PooledRequest]:
    """Invoke synchronous builder ``callback(owner)`` and validate registered descriptors."""
    if not callable(callback):
        raise TypeError(f"{label} expects a callable builder, got {type(callback).__name__}")
    raw = callback(owner)
    if inspect.iscoroutine(raw):
        raw.close()
        raise TypeError(
            f"{label} builder callback must be synchronous (do not await inside the builder)."
        )

    if raw is None:
        entries = list(owner._entries)
    elif isinstance(raw, Sequence) and not isinstance(
        raw, (str, bytes, bytearray, memoryview)
    ):
        entries = []
        seen_in_result: set[int | str] = set()
        for item in raw:
            if inspect.iscoroutine(item):
                item.close()
                raise TypeError(
                    f"{label} builder received an unawaited coroutine; configure requests synchronously on the passed builder."
                )
            if not isinstance(item, PooledRequest):
                raise TypeError(
                    f"{label} builder items must be PooledRequest descriptors, got {type(item).__name__}"
                )
            if item.owner is not owner:
                raise ValueError(
                    f"{label} builder returned a PooledRequest belonging to another pool/batch."
                )
            if item.key in seen_in_result:
                raise ValueError(f"Duplicate pool/batch request key: {item.key!r}")
            seen_in_result.add(item.key)
            entries.append(item)
    else:
        raise TypeError(
            f"{label} builder must return a Sequence of requests or None, got {type(raw).__name__}"
        )

    if len(entries) > _MAX_POOL_REQUESTS:
        raise RuntimeError(
            f"Exceeded maximum of {_MAX_POOL_REQUESTS} pooled/batched HTTP requests."
        )
    return entries


async def run_concurrent_requests(
    entries: Sequence[PooledRequest],
    *,
    concurrency: int | None,
    default_concurrency: int,
    on_item_done: Callable[
        [PooledRequest, HttpResponse | HttpClientException], Awaitable[None]
    ]
    | None = None,
    partial_results: dict[int | str, HttpResponse | HttpClientException] | None = None,
) -> dict[int | str, HttpResponse | HttpClientException]:
    """Execute ``entries`` concurrently up to ``concurrency`` in-flight workers."""
    if not entries:
        return {}

    limit = min(
        len(entries),
        concurrency if concurrency is not None else default_concurrency,
    )
    outcomes: list[HttpResponse | HttpClientException | None] = [None] * len(entries)
    cursor = 0

    async def _worker() -> None:
        nonlocal cursor
        while True:
            if cursor >= len(entries):
                return
            pos = cursor
            cursor += 1
            entry = entries[pos]
            outcome: HttpResponse | HttpClientException
            try:
                outcome = await entry.execute()
            except HttpClientException as exc:
                outcome = exc
            outcomes[pos] = outcome
            if partial_results is not None:
                partial_results[entry.key] = outcome
            if on_item_done is not None:
                await on_item_done(entry, outcome)

    tasks = [asyncio.create_task(_worker()) for _ in range(limit)]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    ordered: dict[int | str, HttpResponse | HttpClientException] = {}
    for pos, entry in enumerate(entries):
        item_outcome = outcomes[pos]
        if item_outcome is not None:
            ordered[entry.key] = item_outcome
    return ordered


async def execute_pool(
    callback: Callable[[HttpPool], Sequence[PooledRequest] | None],
    *,
    manager: HttpClientManager,
    concurrency: int | None = None,
) -> dict[int | str, HttpResponse | HttpClientException]:
    """Build and concurrently dispatch an ``HttpPool`` of outbound HTTP requests."""
    validated_concurrency = validate_concurrency(concurrency, label="Http.pool()")
    pool = HttpPool(manager=manager)
    entries = collect_pool_entries(pool, callback, label="Http.pool()")
    return await run_concurrent_requests(
        entries,
        concurrency=validated_concurrency,
        default_concurrency=manager.max_connections,
    )


__all__ = [
    "HttpPool",
    "PoolPendingRequest",
    "PooledRequest",
    "collect_pool_entries",
    "execute_pool",
    "run_concurrent_requests",
    "validate_concurrency",
]
