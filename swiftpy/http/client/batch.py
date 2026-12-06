"""
Concurrent outbound HTTP request batching with lifecycle hooks, counters,
in-progress immutability guards, and post-response ``defer()`` support.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Self

from swiftpy.http.client.exceptions import BatchInProgressException, HttpClientException
from swiftpy.http.client.manager import HttpClientManager
from swiftpy.http.client.pool import (
    PooledRequest,
    _PoolBuilderMixin,
    collect_pool_entries,
    run_concurrent_requests,
    validate_concurrency,
)
from swiftpy.http.client.response import HttpResponse
from swiftpy.support.defer import DeferredCallback, defer

logger = logging.getLogger("swiftpy.http.client")

type BatchBeforeCallback = Callable[[HttpBatch], Any]
type BatchProgressCallback = Callable[[HttpBatch, int | str, HttpResponse], Any]
type BatchCatchCallback = Callable[
    [HttpBatch, int | str, HttpResponse | HttpClientException], Any
]
type BatchResultMap = dict[int | str, HttpResponse | HttpClientException]
type BatchCompletionCallback = Callable[[HttpBatch, BatchResultMap], Any]


async def _invoke_hook(callback: Callable[..., Any], *args: Any) -> None:
    res = callback(*args)
    if isinstance(res, Awaitable):
        await res


class HttpBatch(_PoolBuilderMixin):
    """
    Concurrent HTTP request batch supporting lifecycle hooks (``before``, ``progress``,
    ``then``, ``catch``, ``finally_``), bounded ``concurrency()``, progress inspection,
    and post-response ``defer()``.
    """

    def __init__(
        self,
        callback: Callable[[HttpBatch], Sequence[PooledRequest] | None],
        *,
        manager: HttpClientManager | None = None,
    ) -> None:
        super().__init__(manager=manager)
        self._in_progress: bool = False
        self._finished: bool = False
        self._cancelled: bool = False
        self._terminated: bool = False
        self._deferred: bool = False
        self._concurrency: int | None = None

        self._before_callbacks: list[BatchBeforeCallback] = []
        self._progress_callbacks: list[BatchProgressCallback] = []
        self._catch_callbacks: list[BatchCatchCallback] = []
        self._then_callbacks: list[BatchCompletionCallback] = []
        self._finally_callbacks: list[BatchCompletionCallback] = []

        self._planned_entries: list[PooledRequest] = collect_pool_entries(
            self, callback, label="Http.batch()"
        )
        self._total_requests: int = len(self._planned_entries)
        self._pending_requests: int = len(self._planned_entries)
        self._failed_requests: int = 0

    def _ensure_mutable(self) -> None:
        if self._in_progress or self._finished or self._terminated or self._deferred:
            raise BatchInProgressException(
                "Cannot modify an HttpBatch after send() or defer() has been invoked."
            )

    @property
    def total_requests(self) -> int:
        """Total number of requests assigned to this batch."""
        return self._total_requests

    @property
    def pending_requests(self) -> int:
        """Number of batch requests that have not finished processing yet."""
        return self._pending_requests

    @property
    def failed_requests(self) -> int:
        """Number of batch requests that failed (4xx/5xx or connection error)."""
        return self._failed_requests

    def processed_requests(self) -> int:
        """Number of batch requests processed so far."""
        return self._total_requests - self._pending_requests

    def finished(self) -> bool:
        """Return True once the batch has completed executing without cancellation."""
        return self._finished

    def cancelled(self) -> bool:
        """Return True when batch execution was aborted by ``asyncio.CancelledError``."""
        return self._cancelled

    def has_failures(self) -> bool:
        """Return True when one or more batch requests failed."""
        return self._failed_requests > 0

    def concurrency(self, limit: int | None) -> Self:
        """Limit the maximum number of concurrently in-flight requests in this batch."""
        self._ensure_mutable()
        validated = validate_concurrency(limit, label="HttpBatch.concurrency()")
        self._concurrency = validated
        return self

    def before(self, callback: BatchBeforeCallback) -> Self:
        """Register a sync or async callback invoked before requests begin dispatching."""
        self._ensure_mutable()
        if not callable(callback):
            raise TypeError(
                f"HttpBatch.before() expects callable, got {type(callback).__name__}"
            )
        self._before_callbacks.append(callback)
        return self

    def progress(self, callback: BatchProgressCallback) -> Self:
        """Register a sync or async callback invoked after each successful (< 400) request."""
        self._ensure_mutable()
        if not callable(callback):
            raise TypeError(
                f"HttpBatch.progress() expects callable, got {type(callback).__name__}"
            )
        self._progress_callbacks.append(callback)
        return self

    def catch(self, callback: BatchCatchCallback) -> Self:
        """Register a sync or async callback invoked when a request fails (4xx/5xx or error)."""
        self._ensure_mutable()
        if not callable(callback):
            raise TypeError(
                f"HttpBatch.catch() expects callable, got {type(callback).__name__}"
            )
        self._catch_callbacks.append(callback)
        return self

    def then(self, callback: BatchCompletionCallback) -> Self:
        """Register a sync or async callback invoked if all batch requests succeed."""
        self._ensure_mutable()
        if not callable(callback):
            raise TypeError(
                f"HttpBatch.then() expects callable, got {type(callback).__name__}"
            )
        self._then_callbacks.append(callback)
        return self

    def finally_(self, callback: BatchCompletionCallback) -> Self:
        """Register a sync or async callback invoked when batch execution finishes."""
        self._ensure_mutable()
        if not callable(callback):
            raise TypeError(
                f"HttpBatch.finally_() expects callable, got {type(callback).__name__}"
            )
        self._finally_callbacks.append(callback)
        return self

    async def _run_batch(self) -> BatchResultMap:
        self._in_progress = True
        self._total_requests = len(self._planned_entries)
        self._pending_requests = len(self._planned_entries)
        self._failed_requests = 0

        partial_results: BatchResultMap = {}
        results: BatchResultMap = {}
        cancelled = False
        primary_exc: BaseException | None = None

        async def _on_item_done(
            entry: PooledRequest,
            outcome: HttpResponse | HttpClientException,
        ) -> None:
            self._pending_requests -= 1
            if isinstance(outcome, HttpClientException) or outcome.failed():
                self._failed_requests += 1
                for catch_cb in self._catch_callbacks:
                    await _invoke_hook(catch_cb, self, entry.key, outcome)
            else:
                for progress_cb in self._progress_callbacks:
                    await _invoke_hook(progress_cb, self, entry.key, outcome)

        try:
            for before_cb in self._before_callbacks:
                await _invoke_hook(before_cb, self)

            results = await run_concurrent_requests(
                self._planned_entries,
                concurrency=self._concurrency,
                default_concurrency=self._manager.max_connections,
                on_item_done=_on_item_done,
                partial_results=partial_results,
            )

            self._finished = True
            self._in_progress = False

            if not self.has_failures():
                for then_cb in self._then_callbacks:
                    await _invoke_hook(then_cb, self, results)

            return results
        except asyncio.CancelledError as exc:
            cancelled = True
            self._cancelled = True
            primary_exc = exc
            raise
        except BaseException as exc:
            primary_exc = exc
            raise
        finally:
            self._in_progress = False
            self._terminated = True
            if not cancelled:
                final_payload = results if results or not partial_results else partial_results
                first_finally_exc: BaseException | None = None
                for finally_cb in self._finally_callbacks:
                    try:
                        await _invoke_hook(finally_cb, self, final_payload)
                    except asyncio.CancelledError:
                        self._cancelled = True
                        raise
                    except Exception as fin_exc:
                        if primary_exc is not None:
                            logger.exception(
                                "HttpBatch.finally_() callback failed while propagating primary error",
                                exc_info=fin_exc,
                            )
                        elif first_finally_exc is None:
                            first_finally_exc = fin_exc
                        else:
                            logger.exception(
                                "Subsequent HttpBatch.finally_() callback failed",
                                exc_info=fin_exc,
                            )
                if first_finally_exc is not None and primary_exc is None:
                    raise first_finally_exc

    async def send(self) -> BatchResultMap:
        """Execute all batch requests concurrently and return ordered results."""
        self._ensure_mutable()
        return await self._run_batch()

    def defer(
        self,
        *,
        name: str | None = None,
        always: bool = False,
        timeout: float | None = None,
    ) -> DeferredCallback:
        """
        Schedule this batch to run after the active HTTP response, queue job,
        CLI action, or ``deferred_scope()`` completes.
        """
        self._ensure_mutable()
        handle = defer(
            self._run_batch,
            name=name,
            always=always,
            timeout=timeout,
        )
        self._deferred = True
        return handle


__all__ = [
    "BatchBeforeCallback",
    "BatchCatchCallback",
    "BatchCompletionCallback",
    "BatchProgressCallback",
    "BatchResultMap",
    "HttpBatch",
]
