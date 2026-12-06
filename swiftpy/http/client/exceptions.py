"""
Outbound HTTP client exceptions (isolated from ASGI server HttpException).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from swiftpy.http.client.manager import (
    DEFAULT_TRUNCATE_EXCEPTIONS_AT,
    UNSET_TRUNCATION,
    HttpClientManager,
    UnsetTruncation,
    validate_truncation_length,
)
from swiftpy.http.client.request import redact_sensitive_text

if TYPE_CHECKING:
    from swiftpy.http.client.request import HttpRequest
    from swiftpy.http.client.response import HttpResponse


class HttpClientException(Exception):
    """Base exception for all outbound HTTP client errors."""


class ConnectionException(HttpClientException):
    """Raised when an outbound HTTP connection, DNS lookup, or timeout fails."""

    def __init__(
        self,
        message: str,
        *,
        request: HttpRequest | None = None,
    ) -> None:
        self.request: HttpRequest | None = request
        super().__init__(redact_sensitive_text(message))


class RequestException(HttpClientException):
    """
    Raised when an outbound HTTP request returns a client (4xx) or server (5xx) error
    and ``throw()`` / ``retry()`` triggers exception propagation.
    """

    DEFAULT_TRUNCATE_AT: Final[int] = DEFAULT_TRUNCATE_EXCEPTIONS_AT

    def __init__(
        self,
        response: HttpResponse,
        message: str | None = None,
        *,
        request: HttpRequest | None = None,
        truncate_at: int | None | Literal[UnsetTruncation.UNSET] = UNSET_TRUNCATION,
    ) -> None:
        self.response: HttpResponse = response
        self.request: HttpRequest | None = (
            request if request is not None else response.request()
        )
        resolved_message = (
            self._prepare_message(response, truncate_at=truncate_at)
            if message is None
            else message
        )
        super().__init__(resolved_message)

    @classmethod
    def _prepare_message(
        cls,
        response: HttpResponse,
        *,
        truncate_at: int | None | Literal[UnsetTruncation.UNSET] = UNSET_TRUNCATION,
    ) -> str:
        status = response.status()
        body = redact_sensitive_text(response.body())
        if not body:
            return f"HTTP request returned status code {status}"

        if truncate_at is not UNSET_TRUNCATION:
            limit = validate_truncation_length(truncate_at)
        else:
            limit = HttpClientManager.get_instance().truncation_length()

        if limit is not None and len(body) > limit:
            summary = f"{body[:limit]} (truncated...)"
        else:
            summary = body
        return f"HTTP request returned status code {status}:\n{summary}"

    @classmethod
    def truncate_at(cls, length: int) -> None:
        """Set the global default truncation limit (in characters) for response bodies."""
        if isinstance(length, bool) or not isinstance(length, int) or length < 1:
            raise ValueError(
                f"RequestException.truncate_at() expects a positive int, got {length!r}"
            )
        HttpClientManager.get_instance().set_truncation(length)

    @classmethod
    def dont_truncate(cls) -> None:
        """Disable body truncation in ``RequestException`` messages for the active manager."""
        HttpClientManager.get_instance().set_truncation(None)

    @classmethod
    def reset_truncation(cls) -> None:
        """Restore ``RequestException`` message truncation back to the configured default (120)."""
        HttpClientManager.get_instance().reset_truncation()

    @classmethod
    def truncation_length(cls) -> int | None:
        """Return the active default truncation threshold, or ``None`` if disabled."""
        return HttpClientManager.get_instance().truncation_length()


class BatchInProgressException(HttpClientException):
    """
    Raised when attempting to mutate an ``HttpBatch`` after ``send()`` or ``defer()``
    has already been invoked.
    """


__all__ = [
    "BatchInProgressException",
    "ConnectionException",
    "HttpClientException",
    "RequestException",
]
