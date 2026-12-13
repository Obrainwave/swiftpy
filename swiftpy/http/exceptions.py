from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from typing import NoReturn


def _normalize_exception_headers(
    headers: Mapping[str, str] | None,
) -> dict[str, str] | None:
    if headers is None:
        return None
    if not isinstance(headers, Mapping):
        raise TypeError(
            f"HTTP exception headers must be a Mapping or None, got {type(headers).__name__}"
        )
    normalized: dict[str, str] = {}
    for name, value in headers.items():
        if not isinstance(name, str) or not isinstance(value, str):
            raise TypeError("HTTP exception header names and values must be strings.")
        if not name or not name.strip():
            raise ValueError("HTTP exception header name must not be empty.")
        if "\r" in name or "\n" in name or "\x00" in name:
            raise ValueError(
                "HTTP exception header names and values must not contain CR, LF, or NUL characters."
            )
        if "\r" in value or "\n" in value or "\x00" in value:
            raise ValueError(
                "HTTP exception header names and values must not contain CR, LF, or NUL characters."
            )
        normalized[name] = value
    return normalized


class ShouldntReport:
    """
    Marker mixin instructing ``ExceptionHandler`` not to report subclasses.

    Exceptions inheriting from ``ShouldntReport`` are still rendered into HTTP
    responses normally unless reporting is re-enabled via ``stop_ignoring()``.
    """


class HttpException(Exception):
    """
    Base HTTP exception for request pipeline errors.
    Automatically caught and converted into HTTP responses by Application.
    Subclasses may declare class-level `status_code` and `message` defaults.
    """

    status_code: int = 500
    message: str = "Internal Server Error"

    def __init__(
        self,
        message: str | None = None,
        status_code: int | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        resolved_message = type(self).message if message is None else message
        resolved_status = (
            type(self).status_code if status_code is None else status_code
        )
        self.message: str = resolved_message
        self.status_code: int = resolved_status
        self.headers: dict[str, str] | None = _normalize_exception_headers(headers)
        super().__init__(resolved_message)


class BadRequestError(HttpException):
    """Exception mapped automatically to HTTP 400 Bad Request."""

    status_code: int = 400
    message: str = "Bad Request"

    def __init__(
        self,
        message: str = "Bad Request",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message=message, status_code=400, headers=headers)


class UnauthorizedError(HttpException):
    """Exception mapped automatically to HTTP 401 Unauthorized."""

    status_code: int = 401
    message: str = "Unauthorized"

    def __init__(
        self,
        message: str = "Unauthorized",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message=message, status_code=401, headers=headers)


class ForbiddenError(HttpException):
    """Exception mapped automatically to HTTP 403 Forbidden."""

    status_code: int = 403
    message: str = "Forbidden"

    def __init__(
        self,
        message: str = "Forbidden",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message=message, status_code=403, headers=headers)


class NotFoundError(HttpException):
    """Exception mapped automatically to HTTP 404 Not Found."""

    status_code: int = 404
    message: str = "Not Found"

    def __init__(
        self,
        message: str = "Not Found",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message=message, status_code=404, headers=headers)


class MethodNotAllowedError(HttpException):
    """Exception mapped automatically to HTTP 405 Method Not Allowed."""

    status_code: int = 405
    message: str = "Method Not Allowed"

    def __init__(
        self,
        message: str = "Method Not Allowed",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message=message, status_code=405, headers=headers)


class PayloadTooLargeError(HttpException):
    """Exception mapped automatically to HTTP 413 Payload Too Large."""

    status_code: int = 413
    message: str = "Payload Too Large"

    def __init__(
        self,
        message: str = "Payload Too Large",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message=message, status_code=413, headers=headers)


class ValidationError(HttpException):
    """Exception mapped automatically to HTTP 422 Unprocessable Entity."""

    status_code: int = 422
    message: str = "Validation failed"

    def __init__(
        self,
        errors: dict[str, list[str]] | None = None,
        message: str = "Validation failed",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.errors = errors or {}
        super().__init__(message=message, status_code=422, headers=headers)


class TooManyRequestsError(HttpException):
    """Exception mapped automatically to HTTP 429 Too Many Requests."""

    status_code: int = 429
    message: str = "Too Many Requests"

    def __init__(
        self,
        message: str = "Too Many Requests",
        retry_after: int | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        merged_headers = dict(headers) if headers is not None else {}
        normalized_retry_after = max(0, retry_after) if retry_after is not None else None
        if normalized_retry_after is not None:
            merged_headers.setdefault("Retry-After", str(normalized_retry_after))
        self.retry_after: int | None = normalized_retry_after
        super().__init__(
            message=message,
            status_code=429,
            headers=merged_headers or None,
        )


class InternalServerError(HttpException):
    """Exception mapped automatically to HTTP 500 Internal Server Error."""

    status_code: int = 500
    message: str = "Internal Server Error"

    def __init__(
        self,
        message: str = "Internal Server Error",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message=message, status_code=500, headers=headers)


def _default_reason_phrase(status_code: int) -> str:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return "HTTP Error"


def abort(
    status_code: int,
    message: str | None = None,
    *,
    headers: Mapping[str, str] | None = None,
) -> NoReturn:
    """Immediately abort handling the current HTTP request with a typed HttpException."""
    if isinstance(status_code, bool) or not isinstance(status_code, int) or status_code < 100 or status_code > 599:
        raise ValueError(
            f"HTTP status_code must be an integer between 100 and 599, got {status_code!r}"
        )
    resolved_message = (
        _default_reason_phrase(status_code) if message is None else message
    )
    if status_code == 400:
        raise BadRequestError(message=resolved_message, headers=headers)
    if status_code == 401:
        raise UnauthorizedError(message=resolved_message, headers=headers)
    if status_code == 403:
        raise ForbiddenError(message=resolved_message, headers=headers)
    if status_code == 404:
        raise NotFoundError(message=resolved_message, headers=headers)
    if status_code == 405:
        raise MethodNotAllowedError(message=resolved_message, headers=headers)
    if status_code == 413:
        raise PayloadTooLargeError(message=resolved_message, headers=headers)
    if status_code == 429:
        raise TooManyRequestsError(message=resolved_message, headers=headers)
    if status_code == 500:
        raise InternalServerError(message=resolved_message, headers=headers)
    raise HttpException(
        message=resolved_message,
        status_code=status_code,
        headers=headers,
    )


def abort_if(
    condition: object,
    status_code: int,
    message: str | None = None,
    *,
    headers: Mapping[str, str] | None = None,
) -> None:
    """Abort handling the current HTTP request with ``abort()`` if ``condition`` is truthy."""
    if condition:
        abort(status_code, message=message, headers=headers)


def abort_unless(
    condition: object,
    status_code: int,
    message: str | None = None,
    *,
    headers: Mapping[str, str] | None = None,
) -> None:
    """Abort handling the current HTTP request with ``abort()`` unless ``condition`` is truthy."""
    if not condition:
        abort(status_code, message=message, headers=headers)


class ClientDisconnect(Exception):
    """Raised when the ASGI client disconnects before the request body is fully read."""


__all__ = [
    "BadRequestError",
    "ClientDisconnect",
    "ForbiddenError",
    "HttpException",
    "InternalServerError",
    "MethodNotAllowedError",
    "NotFoundError",
    "PayloadTooLargeError",
    "ShouldntReport",
    "TooManyRequestsError",
    "UnauthorizedError",
    "ValidationError",
    "abort",
    "abort_if",
    "abort_unless",
]
